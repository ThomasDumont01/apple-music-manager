"""`python -m music_manager import-isrcs ISRC1,ISRC2,... [--detach]`.

Drives the Music Manager import pipeline from a list of ISRCs picked in
the Übersicht widget. Progress is persisted to ``widget_status.json`` so
the widget can poll without keeping a process handle.

Every invocation carries a ``run_id``: the widget can then tell its own run
apart from the leftovers of the previous one. Without it, the first poll of a
new import read the *previous* run's finished status, concluded the import was
over and stopped polling while the worker was still starting up.

Concurrency rules:
- If the Textual UI holds ``~/.config/music_manager/.ui.lock``, this CLI
  refuses to run (exit code 2). The user must close the UI first.
- Two widget imports can't overlap: the second one fails with exit 3 and
  leaves the running import's status file untouched.
- ``--detach`` re-spawns the worker in a new session so the widget's
  subprocess returns instantly while the import runs in background. The
  parent prints ``{"status": "started", "run_id": ...}`` on stdout.
"""

import argparse
import os
import re
import subprocess  # noqa: F401 — tests patch import_cmd.subprocess.Popen
import sys
import time
import uuid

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
from music_manager.cli.failures import (
    clear_failures,
    load_failures,
    recent_permanent_failures,
    record_failures,
    retag_failures,
)
from music_manager.cli.lock import clear_stale_lock, is_locked
from music_manager.core.checks import check_yt_dlp_fresh, yt_dlp_update_hint
from music_manager.core.config import Paths, load_config
from music_manager.core.logger import init_logger, log_event
from music_manager.pipeline.batch_import import BatchItem, import_batch
from music_manager.services.albums import Albums
from music_manager.services.apple import (
    add_to_playlist,
    apple_ids_exist_checked,
    set_playlist_artwork,
)
from music_manager.services.resolver import configure as configure_resolver
from music_manager.services.resolver import resolve_by_id, resolve_by_isrc
from music_manager.services.tracks import Tracks

# ── Constants ────────────────────────────────────────────────────────────────

PLAYLIST_ADD_FAILED = "playlist_add_failed"
_ISRC_RE = re.compile(r"^[A-Z0-9]{12}$")
_DEEZER_ID_RE = re.compile(r"^[1-9][0-9]{0,18}$")

KIND = "import"

EXIT_OK = 0
EXIT_USAGE = 2  # also used for "blocked by UI lock" (visible in status file)
EXIT_BUSY = 3
EXIT_INVALID = 4


# ── Entry point ──────────────────────────────────────────────────────────────


def main(args: list[str]) -> int:
    augment_path()
    parser = argparse.ArgumentParser(prog="music_manager import-isrcs")
    parser.add_argument(
        "isrcs",
        help="comma-separated ISRC list (e.g. FRABC1234567,USUM71916175)",
    )
    parser.add_argument(
        "--deezer-ids",
        default="",
        help="optional comma-separated Deezer track ids, aligned with the ISRC list; "
        "preserves the edition selected in the widget",
    )
    parser.add_argument(
        "--detach",
        action="store_true",
        help="spawn the import worker in background and return immediately",
    )
    parser.add_argument(
        "--playlist-name",
        default="",
        help="if set, batch all successfully imported tracks into this "
        "Apple Music playlist (creates it if missing)",
    )
    parser.add_argument(
        "--playlist-cover-url",
        default="",
        help="optional cover image URL — downloaded and applied as the "
        "Apple Music playlist artwork (best-effort)",
    )
    parser.add_argument(
        "--run-id",
        default="",
        help="identifier echoed in widget_status.json so the caller can tell "
        "its own run apart from a previous one (generated when omitted)",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="retry ISRCs that failed recently instead of skipping them",
    )
    parser.add_argument(
        "--retry",
        action="store_true",
        help="retry of earlier failures: each track without --playlist-name "
        "goes back to the playlist recorded with its failure",
    )
    parser.add_argument(LOCK_FD_FLAG, default="", help=argparse.SUPPRESS)
    parsed = parser.parse_args(args)

    isrcs = _parse_isrcs(parsed.isrcs)
    deezer_ids = _parse_deezer_ids(parsed.deezer_ids, parsed.isrcs)
    if not isrcs:
        _emit({"status": "error", "reason": "no_valid_isrc"})
        sys.stderr.write("No valid ISRC provided.\n")
        return EXIT_INVALID

    playlist_name = (parsed.playlist_name or "").strip()
    playlist_cover_url = (parsed.playlist_cover_url or "").strip()
    run_id = (parsed.run_id or "").strip() or uuid.uuid4().hex[:12]

    config = load_config()
    data_root = str(config.get("data_root") or "")
    if not data_root or not os.path.isdir(data_root):
        _emit({"status": "error", "reason": "no_data_root"})
        sys.stderr.write("Music Manager data root not configured.\n")
        return EXIT_USAGE
    paths = Paths(data_root)
    lock_fd = parse_lock_fd(parsed.lock_fd)

    # A lock orphaned by a crash must not outlive the crash.
    clear_stale_lock(paths.ui_lock_path)
    clear_stale_lock(paths.widget_lock_path)

    if is_locked(paths.ui_lock_path):
        _report_blocked(paths, "ui_running", isrcs, run_id)
        sys.stderr.write("Music Manager UI is running — close it first.\n")
        return EXIT_USAGE

    if lock_fd is None and is_locked(paths.widget_lock_path):
        _report_blocked(paths, "widget_busy", isrcs, run_id)
        sys.stderr.write("Another widget import is already running.\n")
        return EXIT_BUSY

    if parsed.detach:
        cmd = _detached_command(
            parsed.isrcs,
            playlist_name,
            playlist_cover_url,
            run_id,
            parsed.force,
            parsed.deezer_ids,
            retry=parsed.retry,
        )
        refusal = start_detached(paths, KIND, run_id, cmd, len(isrcs))
        if refusal:
            _report_blocked(paths, refusal, isrcs, run_id)
            return EXIT_BUSY if refusal == "widget_busy" else EXIT_USAGE
        _emit({"status": "started", "run_id": run_id, "total": len(isrcs)})
        return EXIT_OK

    refusal = take_worker_lock(paths, lock_fd)
    if refusal:
        _report_blocked(paths, refusal, isrcs, run_id)
        sys.stderr.write(f"Import refused: {refusal}.\n")
        return EXIT_BUSY if refusal == "widget_busy" else EXIT_USAGE

    if lock_fd is None:
        # Foreground run: no parent cleared a stale flag for us.
        clear_cancel_flag(paths)

    live_status: dict = {}

    def _body() -> int:
        init_logger(paths.logs_path)
        return _run_import(
            paths,
            isrcs,
            playlist_name,
            playlist_cover_url,
            run_id,
            force=parsed.force,
            retry=parsed.retry,
            deezer_ids=deezer_ids,
            live_status=live_status,
        )

    code = run_guarded(paths, KIND, run_id, live_status, _body)
    _emit({"status": "finished", "run_id": run_id})
    return code


# ── Worker ───────────────────────────────────────────────────────────────────


def _run_import(
    paths: Paths,
    isrcs: list[str],
    playlist_name: str,
    playlist_cover_url: str,
    run_id: str,
    *,
    force: bool,
    retry: bool,
    deezer_ids: list[int],
    live_status: dict,
) -> int:
    """Sequential import of every ISRC, with crash-safe status updates.

    ``deezer_ids`` is supplied by the widget for tracks chosen from a search
    result. An ISRC identifies the recording, not one unique album edition;
    retaining the selected track id prevents Deezer's ISRC endpoint from
    silently swapping the chosen album for another release. ``live_status``
    is filled in place so a crash can still be reported with its progress.
    """
    config = load_config()
    configure_resolver(str(config.get("language") or "fr"))
    _configure_youtube(paths, config)

    tracks_store = Tracks(paths.tracks_path)
    albums_store = Albums(paths.albums_path)

    version, age_days, stale = check_yt_dlp_fresh()
    status = live_status
    status.update(
        {
            "status": "running",
            "kind": KIND,
            "run_id": run_id,
            "worker_pid": os.getpid(),
            "started_at": _now_iso(),
            "current": 0,
            "total": len(isrcs),
            "completed": [],
            "failed": [],
            "skipped": [],
            "current_title": "",
            "playlist_name": playlist_name,
            "playlist_added": 0,
            "cancellable": True,
            # A stale yt-dlp is the most common cause of a batch of
            # "youtube_blocked" failures; the user can fix it in one command.
            "yt_dlp_version": version,
            "yt_dlp_stale": stale,
            "yt_dlp_update_cmd": yt_dlp_update_hint() if stale else "",
            "waiting_seconds": 0,
            "waiting_reason": "",
        }
    )
    _write_status(paths.widget_status_path, status)
    log_event(
        "widget_import_start",
        run_id=run_id,
        total=len(isrcs),
        playlist=playlist_name or None,
        yt_dlp_version=version,
        yt_dlp_age_days=age_days,
    )
    if stale:
        log_event("yt_dlp_stale", version=version, age_days=age_days)

    _register_callbacks(paths, status)

    skip_index = {} if force else recent_permanent_failures(paths.widget_failures_path)
    # A retry from the widget carries no playlist: each track goes back to the
    # playlist it was meant for when it first failed. Only on an explicit
    # retry — a plain import without playlist never touches a playlist.
    recorded_playlists = _recorded_playlists(paths.widget_failures_path, isrcs) if retry else {}
    unplaced: list[dict] = []
    items = [
        BatchItem(
            isrc=isrc,
            deezer_id=deezer_ids[index] if index < len(deezer_ids) else 0,
            origin="imported",
        )
        for index, isrc in enumerate(isrcs)
    ]

    from music_manager.pipeline.importer import cleanup_covers  # noqa: PLC0415

    try:
        result = import_batch(
            items,
            paths=paths,
            tracks_store=tracks_store,
            albums_store=albums_store,
            status=status,
            write_status=lambda payload: _write_status(paths.widget_status_path, payload),
            resolve=lambda item: _resolve_widget_track(item.isrc, item.deezer_id, albums_store),
            is_alive=_apple_id_alive,
            should_cancel=lambda: _check_cancel(paths),
            skip_index=skip_index,
            on_imported=lambda _item, _track: None,
        )

        # Batch-add successful tracks into their playlist (one AppleScript
        # call per playlist, idempotent). On cancel, partial progress is kept.
        groups = _playlist_groups(status["completed"], playlist_name, recorded_playlists)
        for target, entries in groups.items():
            try:
                added = add_to_playlist(target, [entry["apple_id"] for entry in entries])
            except Exception as exc:  # noqa: BLE001
                log_event("widget_playlist_add_failed", playlist=target, reason=str(exc)[:200])
                added = None
            if added is None:
                unplaced.extend(_unplaced_failure(entry, target) for entry in entries)
            else:
                status["playlist_added"] += added
        if playlist_name and playlist_name in groups and playlist_cover_url:
            _try_set_playlist_cover(playlist_name, playlist_cover_url, paths.tmp_dir)
    finally:
        _unregister_callbacks()
        # After the playlist cover: it is downloaded into tmp_dir too.
        cleanup_covers(paths.tmp_dir)

    for failure in result.new_failures:
        target = playlist_name or recorded_playlists.get(str(failure.get("isrc") or ""), "")
        if target:
            failure["playlist"] = target
    record_failures(paths.widget_failures_path, result.new_failures)
    # Imported but not in their playlist: their failure (and its playlist)
    # stays, so "Réessayer" can still put them where they belong.
    status["failed"].extend({k: v for k, v in item.items() if k != "at"} for item in unplaced)
    unplaced_isrcs = {item["isrc"] for item in unplaced}
    record_failures(paths.widget_failures_path, unplaced)
    placed = [isrc for isrc in result.imported_isrcs if isrc.upper() not in unplaced_isrcs]
    if placed:
        clear_failures(paths.widget_failures_path, placed)
    if playlist_name:
        # Skipped as "recently failed": their next retry belongs here now.
        retag_failures(
            paths.widget_failures_path,
            [entry["isrc"] for entry in status["skipped"] if entry.get("isrc")],
            playlist_name,
        )

    status["status"] = "cancelled" if result.cancelled else "done"
    status["finished_at"] = _now_iso()
    status["current_title"] = ""
    status["waiting_seconds"] = 0
    status["waiting_reason"] = ""
    _write_status(paths.widget_status_path, status)
    _clear_cancel_flag(paths)
    log_event(
        "widget_import_end",
        run_id=run_id,
        completed=len(status["completed"]),
        failed=len(status["failed"]),
        skipped=len(status["skipped"]),
        playlist_added=status["playlist_added"],
        cancelled=result.cancelled,
    )
    return EXIT_OK


# ── Private Functions ────────────────────────────────────────────────────────


def _recorded_playlists(failures_path: str, isrcs: list[str]) -> dict[str, str]:
    """ISRC → playlist recorded when that ISRC last failed (only for ``isrcs``)."""
    wanted = set(isrcs)
    recorded: dict[str, str] = {}
    for entry in load_failures(failures_path):
        isrc = str(entry.get("isrc") or "").upper()
        playlist = entry.get("playlist")
        if isrc in wanted and isinstance(playlist, str) and playlist.strip():
            recorded[isrc] = playlist.strip()
    return recorded


def _playlist_groups(
    completed: list[dict], playlist_name: str, recorded_playlists: dict[str, str]
) -> dict[str, list[dict]]:
    """Playlist → completed entries (with apple_id) to add, in import order.

    An explicit ``playlist_name`` wins; otherwise a track goes back to the
    playlist recorded with its earlier failure. Tracks with neither are left out.
    """
    groups: dict[str, list[dict]] = {}
    for entry in completed:
        if not entry.get("apple_id"):
            continue
        isrc = str(entry.get("isrc") or "").upper()
        target = playlist_name or recorded_playlists.get(isrc, "")
        if target:
            groups.setdefault(target, []).append(entry)
    return groups


def _unplaced_failure(entry: dict, playlist: str) -> dict:
    """Failure record for a track imported but not added to ``playlist``."""
    return {
        "isrc": str(entry.get("isrc") or "").upper(),
        "reason": PLAYLIST_ADD_FAILED,
        "detail": PLAYLIST_ADD_FAILED,
        "title": str(entry.get("title") or ""),
        "artist": "",
        "playlist": playlist,
        "at": time.time(),
    }


def _apple_id_alive(apple_id: str) -> bool:
    """Return True if ``apple_id`` still exists in Apple Music.

    AppleScript being unavailable (Music not running, automation denied) must
    not turn every already-imported track into a re-download, so an
    unanswerable query is treated as "assume alive".
    """
    try:
        answered, alive = apple_ids_exist_checked([apple_id])
    except Exception:  # noqa: BLE001
        return True
    return apple_id in alive if answered else True


def _parse_isrcs(raw: str) -> list[str]:
    """Validate + dedupe the comma-separated ISRC list. Anti-injection."""
    seen: set[str] = set()
    isrcs: list[str] = []
    for token in (raw or "").split(","):
        candidate = token.strip().upper()
        if not _ISRC_RE.match(candidate):
            continue
        if candidate in seen:
            continue
        seen.add(candidate)
        isrcs.append(candidate)
    return isrcs


def _parse_deezer_ids(raw: str, raw_isrcs: str) -> list[int]:
    """Return safe, position-aligned Deezer ids, or zero for an absent id.

    IDs remain optional to preserve the public ``import-isrcs`` command for
    scripts and older widget copies. Invalid or missing values are never
    shifted onto a different ISRC, including when an invalid ISRC is present
    in the raw input: they simply fall back to the safe ISRC lookup for that
    position.
    """
    id_tokens = (raw or "").split(",")
    seen: set[str] = set()
    ids: list[int] = []
    for index, raw_isrc in enumerate((raw_isrcs or "").split(",")):
        isrc = raw_isrc.strip().upper()
        if not _ISRC_RE.match(isrc) or isrc in seen:
            continue
        seen.add(isrc)
        token = id_tokens[index].strip() if index < len(id_tokens) else ""
        ids.append(int(token) if _DEEZER_ID_RE.fullmatch(token) else 0)
    return ids


def _resolve_widget_track(isrc: str, deezer_id: int, albums_store: Albums):
    """Resolve the exact search result, falling back safely to its ISRC.

    The id arrives from Deezer search data, but it is still verified against
    the requested ISRC before use. That check prevents a stale or malformed
    widget payload from importing an unrelated song.
    """
    if deezer_id:
        selected = resolve_by_id(deezer_id, albums_store)
        if selected and selected.isrc.upper() == isrc.upper():
            return selected
    return resolve_by_isrc(isrc, albums_store)


def _try_set_playlist_cover(playlist_name: str, cover_url: str, tmp_dir: str) -> None:
    """Best-effort: download a cover URL and apply it as playlist artwork.

    Logs the outcome for observability. Failures (Deezer down, AppleScript
    quirk, etc.) never escalate — the playlist content is already in place.
    """
    try:
        from music_manager.services.resolver import download_cover_file  # noqa: PLC0415
    except Exception as exc:  # noqa: BLE001
        log_event(
            "widget_playlist_cover_failed",
            playlist=playlist_name,
            stage="import",
            reason=str(exc)[:200],
        )
        return
    path = download_cover_file(cover_url, tmp_dir, name="playlist_cover")
    if not path:
        log_event(
            "widget_playlist_cover_failed",
            playlist=playlist_name,
            stage="download",
        )
        return
    try:
        ok, error = set_playlist_artwork(playlist_name, path)
    except Exception as exc:  # noqa: BLE001
        log_event(
            "widget_playlist_cover_failed",
            playlist=playlist_name,
            stage="applescript",
            reason=str(exc)[:200],
        )
        return
    log_event(
        "widget_playlist_cover_set" if ok else "widget_playlist_cover_failed",
        playlist=playlist_name,
        stage="applescript",
        **({} if ok else {"reason": error[:200]}),
    )


def _report_blocked(paths: Paths, reason: str, isrcs: list[str], run_id: str) -> None:
    """Refusal on stdout + status file (only if no run is in progress)."""
    report_blocked(paths, reason, run_id, {"isrcs": isrcs, "kind": KIND})


def _detached_command(
    raw_isrcs: str,
    playlist_name: str,
    playlist_cover_url: str,
    run_id: str,
    force: bool,
    deezer_ids: str,
    *,
    retry: bool,
) -> list[str]:
    """Worker command line. ``--opt=value`` so a value starting with "-" is never
    taken for an option; the positional list goes after ``--`` for the same reason."""
    cmd = [sys.executable, "-m", "music_manager", "import-isrcs"]
    if playlist_name:
        cmd.append(f"--playlist-name={playlist_name}")
    if playlist_cover_url:
        cmd.append(f"--playlist-cover-url={playlist_cover_url}")
    if run_id:
        cmd.extend(["--run-id", run_id])
    if deezer_ids:
        cmd.extend(["--deezer-ids", deezer_ids])
    if force:
        cmd.append("--force")
    if retry:
        cmd.append("--retry")
    return cmd + ["--", raw_isrcs]


_emit = emit
_configure_youtube = configure_youtube
_register_callbacks = register_callbacks
_unregister_callbacks = unregister_callbacks
_now_iso = now_iso
_check_cancel = check_cancel
_clear_cancel_flag = clear_cancel_flag


def _write_status(path: str, payload: dict) -> None:
    """Atomic write of ``widget_status.json``."""
    write_status(path, payload)
