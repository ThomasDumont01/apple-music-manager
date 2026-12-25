"""Shared plumbing of the detached widget workers (import-isrcs, discovery-refresh).

Status file, cancel flag, lock handover to the detached child, crash
reporting. Both workers share ``widget_lock_path`` and
``widget_status.json``: only one background job runs at a time and the
widget polls a single place (``"kind"`` tells them apart).
"""

import json
import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable
from datetime import datetime

from music_manager.cli.lock import (
    acquire_lock,
    adopt_lock,
    handover_lock,
    is_locked,
    release_lock,
)
from music_manager.cli.status import read_status
from music_manager.core.config import Paths

# ── Constants ────────────────────────────────────────────────────────────────

# Übersicht spawns widget commands with a minimal PATH (/usr/bin:/bin).
# ``~/.local/bin`` first: `uv tool` / `pipx` yt-dlp beats a lagging brew one.
PATH_AUGMENT = (
    os.path.join(os.path.expanduser("~"), ".local", "bin"),
    "/opt/homebrew/bin",
    "/opt/local/bin",
    "/usr/local/bin",
)

LOCK_FD_FLAG = "--lock-fd"


# ── Entry point ──────────────────────────────────────────────────────────────


def write_status(path: str, payload: dict) -> None:
    """Atomic write of ``widget_status.json``."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as file:
        json.dump(payload, file, ensure_ascii=False)
    os.replace(tmp, path)


def emit(payload: dict) -> None:
    """Write a single JSON line on stdout for the widget to parse."""
    sys.stdout.write(json.dumps(payload, ensure_ascii=False))


def now_iso() -> str:
    """Local timestamp with offset — same clock as logs.jsonl, unambiguous in JS."""
    return datetime.now().astimezone().isoformat(timespec="seconds")


def check_cancel(paths: Paths) -> bool:
    """Return True if the cancel flag has been set by ``import-cancel``."""
    return os.path.isfile(paths.widget_cancel_path)


def clear_cancel_flag(paths: Paths) -> None:
    """Remove the cancel flag. Never raises."""
    try:
        os.remove(paths.widget_cancel_path)
    except OSError:
        pass


def augment_path() -> None:
    """Prepend standard Homebrew/MacPorts/usr-local dirs to PATH if missing."""
    current = os.environ.get("PATH", "")
    parts = current.split(":") if current else []
    seen = set(parts)
    added = [entry for entry in PATH_AUGMENT if entry not in seen]
    if added:
        os.environ["PATH"] = ":".join([*added, *parts])


def report_blocked(paths: Paths, reason: str, run_id: str, extra: dict) -> None:
    """Tell the caller it was refused without disturbing a running job.

    The status file is only rewritten when no run is in progress; the
    refusal always carries the caller's ``run_id`` so the widget can match it.
    """
    emit({"status": "blocked", "reason": reason, "run_id": run_id})
    current = read_status(paths.widget_status_path)
    # Another run in progress is never disturbed; our own "starting" (written
    # before a refused spawn) must be replaced, or the widget waits forever.
    if current.get("status") in ("running", "starting") and current.get("run_id") != run_id:
        return
    write_status(
        paths.widget_status_path,
        {"status": "blocked", "reason": reason, "run_id": run_id, "at": now_iso(), **extra},
    )


def take_worker_lock(paths: Paths, lock_fd: int | None) -> str | None:
    """Own the widget lock (adopt the parent's descriptor, else acquire it).

    Returns None on success, else the refusal reason. The UI lock is
    re-checked *after* taking ours — the UI does the mirror — so the two can
    never both proceed.
    """
    owned = (lock_fd is not None and adopt_lock(paths.widget_lock_path, lock_fd)) or (
        acquire_lock(paths.widget_lock_path)
    )
    if not owned:
        return "widget_busy"
    if is_locked(paths.ui_lock_path):
        release_lock(paths.widget_lock_path)
        return "ui_running"
    return None


def start_detached(paths: Paths, kind: str, run_id: str, cmd: list[str], total: int) -> str | None:
    """Acquire the lock, then hand it to a detached worker running ``cmd``.

    The parent only reports "started" once it holds the lock: the child
    inherits the very descriptor, so it can never lose a race for it during
    its cold start. The stale cancel flag is cleared here, before the spawn,
    so a cancel sent during the cold start is not wiped by the worker.
    Returns None once spawned, else the refusal reason.
    """
    if not acquire_lock(paths.widget_lock_path):
        return "widget_busy"
    if is_locked(paths.ui_lock_path):
        release_lock(paths.widget_lock_path)
        return "ui_running"
    clear_cancel_flag(paths)
    write_status(
        paths.widget_status_path,
        {
            "status": "starting",
            "kind": kind,
            "run_id": run_id,
            "started_at": now_iso(),
            "current": 0,
            "total": total,
        },
    )
    fd = handover_lock(paths.widget_lock_path)
    if fd is None:
        return "widget_busy"
    try:
        subprocess.Popen(  # noqa: S603
            [*cmd, f"{LOCK_FD_FLAG}={fd}"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            start_new_session=True,
            close_fds=True,
            pass_fds=(fd,),
        )
    except OSError as exc:
        write_status(
            paths.widget_status_path,
            {"status": "error", "kind": kind, "run_id": run_id, "error": str(exc)[:200]},
        )
        raise
    finally:
        os.close(fd)
    return None


def run_guarded(
    paths: Paths, kind: str, run_id: str, status_ref: dict, body: Callable[[], int]
) -> int:
    """Run ``body`` with the lock held; any crash leaves an "error" status.

    SIGTERM is turned into SystemExit so a killed worker still reports.
    ``status_ref`` is the live status dict (may be empty until the body
    fills it). The lock is always released.
    """
    previous = signal.getsignal(signal.SIGTERM)

    def _on_sigterm(_signum, _frame) -> None:
        raise SystemExit(143)

    try:
        signal.signal(signal.SIGTERM, _on_sigterm)
    except ValueError:
        previous = None  # not the main thread (tests): no handler swap
    try:
        return body()
    except BaseException as exc:
        failed = {
            **status_ref,
            "status": "error",
            "kind": kind,
            "run_id": run_id,
            "worker_pid": os.getpid(),
            "error": f"{type(exc).__name__}: {exc}"[:300],
            "finished_at": now_iso(),
        }
        try:
            write_status(paths.widget_status_path, failed)
        except OSError:
            pass
        raise
    finally:
        if previous is not None:
            try:
                signal.signal(signal.SIGTERM, previous)
            except ValueError:
                pass
        release_lock(paths.widget_lock_path)


def configure_youtube(paths: Paths, config: dict) -> None:
    """Apply the YouTube settings the Textual UI applies at launch.

    ``__main__`` dispatches CLI sub-commands *before* it configures services,
    so the widget worker used to run with cookies disabled no matter what
    ``config.json`` said — every age-gated track failed here while the same
    track imported fine from the UI.
    """
    from music_manager.services.youtube import (  # noqa: PLC0415
        set_state_path,
        set_use_cookies,
    )

    set_state_path(paths.youtube_state_path)
    if config.get("youtube_cookies"):
        set_use_cookies(True)


def register_callbacks(paths: Paths, status: dict) -> None:
    """Wire the throttle callbacks the Textual UI wires for its own imports.

    Without them a rate-limit backoff blocked the worker for up to 30 minutes
    with a frozen progress bar and an unresponsive cancel button.
    """
    from music_manager.services.youtube import (  # noqa: PLC0415
        set_cancel_check,
        set_rate_limit_callback,
    )

    def _on_rate_limit(seconds: int, reason: str) -> None:
        status["waiting_seconds"] = seconds
        status["waiting_reason"] = reason[:200]
        status["waiting_until"] = time.time() + seconds
        write_status(paths.widget_status_path, status)

    set_rate_limit_callback(_on_rate_limit)
    set_cancel_check(lambda: check_cancel(paths))


def unregister_callbacks() -> None:
    """Drop the callbacks so nothing keeps writing to a finished run."""
    from music_manager.services.youtube import (  # noqa: PLC0415
        set_cancel_check,
        set_rate_limit_callback,
    )

    set_rate_limit_callback(None)
    set_cancel_check(None)



def parse_lock_fd(raw: str) -> int | None:
    """``--lock-fd`` value → int, None when absent or malformed."""
    return int(raw) if raw.isdigit() else None
