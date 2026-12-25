"""`python -m music_manager discovery-refresh [--dry-run] [--detach] …`.

Rotates the single "Découverte" playlist: adopted tracks stay, rejected
ones are removed (never more than the new arrivals), new tracks are imported. Same coordination as
``import-isrcs`` (CLAUDE.md "Import widget"): shared widget lock and
``widget_status.json`` (``"kind": "discovery"``), ``run_id`` echo,
cancellation via ``import-cancel``, detached worker inheriting the lock.

``--dry-run`` is read-only: no lock, no status file, no log, no save, no
Apple Music write — it prints the plan as JSON on stdout.
"""

import argparse
import os
import sys
import uuid
from datetime import UTC, datetime

from music_manager.cli._worker import (
    LOCK_FD_FLAG,
    augment_path,
    check_cancel,
    clear_cancel_flag,
    configure_youtube,
    emit,
    now_iso,
    parse_lock_fd,
    register_callbacks,
    report_blocked,
    run_guarded,
    start_detached,
    take_worker_lock,
    unregister_callbacks,
    write_status,
)
from music_manager.cli.failures import clear_failures, record_failures
from music_manager.cli.lock import clear_stale_lock, is_locked
from music_manager.core.checks import check_yt_dlp_fresh, yt_dlp_update_hint
from music_manager.core.config import Paths, load_config
from music_manager.core.logger import init_logger, log_event

# ── Constants ────────────────────────────────────────────────────────────────

KIND = "discovery"

EXIT_OK = 0
EXIT_USAGE = 2
EXIT_BUSY = 3
EXIT_INVALID = 4


# ── Entry point ──────────────────────────────────────────────────────────────


def main(args: list[str]) -> int:
    """CLI entry. Returns the exit code."""
    augment_path()
    parser = argparse.ArgumentParser(prog="music_manager discovery-refresh")
    parser.add_argument("--dry-run", action="store_true", help="print the plan, change nothing")
    parser.add_argument("--detach", action="store_true", help="run in background")
    parser.add_argument("--run-id", default="", help="identifier echoed in widget_status.json")
    parser.add_argument(
        "--force", action="store_true", help="ignore the cooldown of recent import failures"
    )
    parser.add_argument(
        "--size", type=int, default=0, help="tracks in the playlist (saved setting)"
    )
    parser.add_argument(LOCK_FD_FLAG, default="", help=argparse.SUPPRESS)
    parsed = parser.parse_args(args)

    run_id = (parsed.run_id or "").strip() or uuid.uuid4().hex[:12]
    if parsed.size < 0 or parsed.size > 200:
        emit({"status": "error", "reason": "invalid_size", "run_id": run_id})
        return EXIT_INVALID

    config = load_config()
    data_root = str(config.get("data_root") or "")
    if not data_root or not os.path.isdir(data_root):
        emit({"status": "error", "reason": "no_data_root", "run_id": run_id})
        return EXIT_USAGE
    paths = Paths(data_root)

    if parsed.dry_run:
        return _dry_run(paths, config, run_id, parsed.force, parsed.size)

    lock_fd = parse_lock_fd(parsed.lock_fd)
    clear_stale_lock(paths.ui_lock_path)
    clear_stale_lock(paths.widget_lock_path)
    if is_locked(paths.ui_lock_path):
        _report_blocked(paths, "ui_running", run_id)
        return EXIT_USAGE
    if lock_fd is None and is_locked(paths.widget_lock_path):
        _report_blocked(paths, "widget_busy", run_id)
        return EXIT_BUSY

    if parsed.detach:
        cmd = _detached_command(run_id, parsed.force, parsed.size)
        refusal = start_detached(paths, KIND, run_id, cmd, 0)
        if refusal:
            _report_blocked(paths, refusal, run_id)
            return EXIT_BUSY if refusal == "widget_busy" else EXIT_USAGE
        emit({"status": "started", "run_id": run_id, "kind": KIND})
        return EXIT_OK

    refusal = take_worker_lock(paths, lock_fd)
    if refusal:
        _report_blocked(paths, refusal, run_id)
        return EXIT_BUSY if refusal == "widget_busy" else EXIT_USAGE
    if lock_fd is None:
        clear_cancel_flag(paths)

    live_status: dict = {}

    def _body() -> int:
        init_logger(paths.logs_path)
        return _run_refresh(
            paths,
            config,
            run_id,
            force=parsed.force,
            size=parsed.size,
            live_status=live_status,
        )

    code = run_guarded(paths, KIND, run_id, live_status, _body)
    emit({"status": "finished", "run_id": run_id, "kind": KIND})
    return code


# ── Worker ───────────────────────────────────────────────────────────────────


def _run_refresh(
    paths: Paths,
    config: dict,
    run_id: str,
    *,
    force: bool,
    size: int,
    live_status: dict,
) -> int:
    """Scan → sync → plan → apply, with the status file kept up to date."""
    from music_manager.pipeline.importer import cleanup_covers  # noqa: PLC0415

    _configure_services(paths, config, dry_run=False)
    version, age_days, stale = check_yt_dlp_fresh()
    status = live_status
    status.update(
        {
            "status": "running",
            "kind": KIND,
            "run_id": run_id,
            "worker_pid": os.getpid(),
            "started_at": now_iso(),
            "phase": "scan",
            "current": 0,
            "total": 0,
            "completed": [],
            "failed": [],
            "skipped": [],
            "current_title": "",
            "cancellable": True,
            "yt_dlp_version": version,
            "yt_dlp_stale": stale,
            "yt_dlp_update_cmd": yt_dlp_update_hint() if stale else "",
            "waiting_seconds": 0,
            "waiting_reason": "",
        }
    )
    _write(paths, status)
    log_event("discovery_start", run_id=run_id, yt_dlp_version=version, yt_dlp_age_days=age_days)
    if stale:
        log_event("yt_dlp_stale", version=version, age_days=age_days)

    register_callbacks(paths, status)
    try:
        outcome = _execute(paths, status, force=force, size=size, dry_run=False)
    finally:
        unregister_callbacks()
        cleanup_covers(paths.tmp_dir)

    record_failures(paths.widget_failures_path, outcome.new_failures)
    if outcome.imported_isrcs:
        clear_failures(paths.widget_failures_path, outcome.imported_isrcs)

    cancelled = bool(status.get("cancelled")) or bool((outcome.summary or {}).get("cancelled"))
    status.update(
        {
            "status": "cancelled" if cancelled else "done",
            "phase": "done",
            "summary": outcome.summary,
            "finished_at": now_iso(),
            "current_title": "",
            "waiting_seconds": 0,
            "waiting_reason": "",
        }
    )
    _write(paths, status)
    clear_cancel_flag(paths)
    log_event("discovery_end", run_id=run_id, **(outcome.summary or {}))
    return EXIT_OK


def _dry_run(paths: Paths, config: dict, run_id: str, force: bool, size: int) -> int:
    """Plan only. Guaranteed read-only (no lock, no status, no log, no save)."""
    from music_manager.pipeline.discovery import plan_counts  # noqa: PLC0415

    _configure_services(paths, config, dry_run=True)
    status: dict = {"completed": [], "failed": [], "skipped": [], "current": 0}
    outcome = _execute(paths, status, force=force, size=size, dry_run=True)
    emit(
        {
            "status": "dry_run",
            "kind": KIND,
            "run_id": run_id,
            "counts": plan_counts(outcome.plan),
            "plan": outcome.plan.summary(),
        }
    )
    return EXIT_OK


def _execute(paths: Paths, status: dict, *, force: bool, size: int, dry_run: bool):
    """Scan + sync + refresh. ``dry_run`` keeps everything in memory."""
    from music_manager.pipeline.discovery import refresh  # noqa: PLC0415
    from music_manager.pipeline.sync import sync_library  # noqa: PLC0415
    from music_manager.services import apple as apple_service  # noqa: PLC0415
    from music_manager.services.albums import Albums  # noqa: PLC0415
    from music_manager.services.apple import Apple  # noqa: PLC0415
    from music_manager.services.discovery_store import DiscoveryStore  # noqa: PLC0415
    from music_manager.services.tracks import Tracks  # noqa: PLC0415

    library = Apple().scan()
    tracks_store = Tracks(paths.tracks_path)
    albums_store = Albums(paths.albums_path)
    sync = sync_library(
        library,
        tracks_store,
        albums_store,
        persist=not dry_run,
        loved_known=apple_service.last_scan_favorites() is not None,
    )
    store = DiscoveryStore(paths.discovery_path)
    if size and not dry_run:
        store.update_settings({"size": size})
        store.save()
    settings = store.settings()

    def _status_writer(payload: dict) -> None:
        if not dry_run:
            _write(paths, payload)

    return refresh(
        paths=paths,
        tracks_store=tracks_store,
        albums_store=albums_store,
        store=store,
        library=library,
        library_trusted=not sync.removal_blocked,
        now=datetime.now(UTC),
        dry_run=dry_run,
        force=force,
        size=size or settings["size"],
        max_imports=settings["max_imports_per_run"],
        status=status,
        write_status=_status_writer,
        should_cancel=lambda: (not dry_run) and check_cancel(paths),
    )


# ── Private Functions ────────────────────────────────────────────────────────


def _configure_services(paths: Paths, config: dict, *, dry_run: bool) -> None:
    """Resolver language + YouTube settings (``__main__`` skips them for CLI)."""
    from music_manager.services.resolver import configure  # noqa: PLC0415

    configure(str(config.get("language") or "fr"))
    if not dry_run:
        configure_youtube(paths, config)


def _report_blocked(paths: Paths, reason: str, run_id: str) -> None:
    report_blocked(paths, reason, run_id, {"kind": KIND})


def _detached_command(run_id: str, force: bool, size: int) -> list[str]:
    cmd = [sys.executable, "-m", "music_manager", "discovery-refresh", f"--run-id={run_id}"]
    if force:
        cmd.append("--force")
    if size:
        cmd.append(f"--size={size}")
    return cmd


def _write(paths: Paths, status: dict) -> None:
    write_status(paths.widget_status_path, status)
