"""Batch import — sequential import of resolved Deezer tracks, crash-safe.

Shared by the widget CLI (``import-isrcs``) and the discovery refresh. The
caller owns the live ``status`` dict (written to ``widget_status.json`` via
``write_status``) and injects how a track is resolved and how an existing
Apple Music ID is checked, so each entry point keeps its own policy.
"""

import os
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from music_manager.core.config import Paths
from music_manager.core.logger import log_event
from music_manager.core.models import Track
from music_manager.services.albums import Albums
from music_manager.services.resolver import DeezerUnavailableError
from music_manager.services.tracks import Tracks

# ── Constants ────────────────────────────────────────────────────────────────

REASON_NOT_ON_DEEZER = "not_on_deezer"
REASON_DEEZER_UNAVAILABLE = "deezer_unavailable"
REASON_FILE_MISSING = "apple_file_missing"
# status["import_phase"] while Apple Music copies the file in: it can't be
# interrupted, so a cancel only takes effect once Apple Music is done.
IMPORT_PHASE_APPLE = "importing_apple"


# ── Entry point ──────────────────────────────────────────────────────────────


@dataclass
class BatchItem:
    """One track to import. ``deezer_id`` 0 = resolve from the ISRC alone."""

    isrc: str
    deezer_id: int
    origin: str  # stored on the track once imported ("imported" / "discovery")


@dataclass
class BatchResult:
    """What a batch produced, for persistence by the caller."""

    new_failures: list[dict] = field(default_factory=list)
    imported_isrcs: list[str] = field(default_factory=list)
    imported: dict[str, str] = field(default_factory=dict)  # ISRC → apple_id
    cancelled: bool = False


def import_batch(
    items: list[BatchItem],
    *,
    paths: Paths,
    tracks_store: Tracks,
    albums_store: Albums,
    status: dict,
    write_status: Callable[[dict], None],
    resolve: Callable[[BatchItem], Track | None],
    is_alive: Callable[[str], bool],
    should_cancel: Callable[[], bool],
    skip_index: dict[str, dict],
    on_imported: Callable[[BatchItem, Track], None],
) -> BatchResult:
    """Import ``items`` one by one, updating ``status`` after every step.

    ``status`` must carry ``current``, ``current_title``, ``completed``,
    ``failed`` and ``skipped``; ``import_phase`` is set to
    ``IMPORT_PHASE_APPLE`` during each Apple Music import ("" otherwise).
    ``on_imported`` runs after each successful new import (e.g. discovery
    records it at once — crash safety). Stores are saved after each item.
    The audio left behind by a blocked track is discarded (no review screen
    here).
    Temporary covers are the caller's to clean (``cleanup_covers``) once it
    is done with ``paths.tmp_dir`` — e.g. after setting a playlist cover.
    """
    from music_manager.pipeline.importer import (  # noqa: PLC0415
        discard_pending,
        import_resolved_track,
    )

    result = BatchResult()
    for index, item in enumerate(items, start=1):
        if should_cancel():
            result.cancelled = True
            break
        isrc = item.isrc.upper()
        status["current"] = index
        status["current_title"] = ""
        write_status(status)

        recent = skip_index.get(isrc)
        if recent:
            status["skipped"].append(
                {
                    "isrc": isrc,
                    "reason": "recently_failed",
                    "detail": str(recent.get("detail") or recent.get("reason") or ""),
                    "title": str(recent.get("title") or ""),
                    "artist": str(recent.get("artist") or ""),
                }
            )
            log_event("widget_import_skip_recent", isrc=isrc)
            write_status(status)
            continue

        # Already imported → reuse its apple_id, no Deezer/yt-dlp round trip.
        existing = tracks_store.get_by_isrc(isrc)
        if existing and existing.get("apple_id"):
            apple_id = str(existing["apple_id"])
            # tracks.json can be ahead of reality: the user may have deleted
            # the track from Apple Music.
            if is_alive(apple_id):
                title = str(existing.get("title", ""))
                status["completed"].append({"isrc": isrc, "apple_id": apple_id, "title": title})
                status["current_title"] = f"{existing.get('artist', '')} — {title}".strip(" —")
                log_event("widget_import_skip_existing", isrc=isrc, apple_id=apple_id)
                write_status(status)
                continue
            log_event("widget_import_stale_apple_id", isrc=isrc, apple_id=apple_id)

        try:
            track = resolve(item)
        except DeezerUnavailableError:
            track = None
            deezer_down = True
        else:
            deezer_down = False
        if track is None:
            reason = REASON_DEEZER_UNAVAILABLE if deezer_down else unresolved_reason()
            _record_failure(status, result, isrc, reason, reason)
            log_event("widget_import_failed", isrc=isrc, reason=reason)
            write_status(status)
            continue

        status["current_title"] = f"{track.artist} — {track.title}"
        write_status(status)

        def _apple_phase() -> None:
            status["import_phase"] = IMPORT_PHASE_APPLE
            write_status(status)

        try:
            pending = import_resolved_track(
                track, paths, tracks_store, albums_store, on_apple_import=_apple_phase
            )
        except Exception as exc:  # noqa: BLE001
            status["import_phase"] = ""
            _record_failure(
                status, result, isrc, "import_error", str(exc)[:120], track.title, track.artist
            )
            log_event("widget_import_failed", isrc=isrc, reason=str(exc)[:200])
            write_status(status)
            continue

        status["import_phase"] = ""
        if pending is None and track.apple_id:
            usable = _finish_import(item, track, tracks_store, status, result)
            # Crash safety: the store knows the track before the caller records it.
            tracks_store.save()
            if usable or item.origin != "imported":
                # A discovery track whose file is missing still goes on trial,
                # so the next refresh removes the dead entry instead of losing it.
                on_imported(item, track)
        else:
            reason = pending.reason if pending else "no_apple_id"
            detail = (pending.detail if pending else "") or reason
            discard_pending(pending)
            _record_failure(status, result, isrc, reason, detail, track.title, track.artist)
            log_event("widget_import_failed", isrc=isrc, reason=reason, detail=detail)

        # Crash safety after each item — never lose progress mid-run.
        tracks_store.save()
        albums_store.save()
        write_status(status)
    return result


def unresolved_reason() -> str:
    """Why a Deezer lookup came back empty: genuinely absent, or Deezer down.

    An outage (breaker open, network error, quota) must not be recorded as
    the permanent "not_on_deezer", or valid tracks get a cooldown for nothing.
    Prefers the resolver's own probe when it exposes one; otherwise reads the
    breaker counter (> 0 = the last Deezer call failed without settling).
    """
    from music_manager.services import resolver  # noqa: PLC0415

    probe = getattr(resolver, "deezer_unavailable", None)
    if callable(probe):
        return REASON_DEEZER_UNAVAILABLE if probe() else REASON_NOT_ON_DEEZER
    failures = getattr(resolver, "_consecutive_failures", 0)
    return REASON_DEEZER_UNAVAILABLE if failures else REASON_NOT_ON_DEEZER


# ── Private Functions ────────────────────────────────────────────────────────


def _finish_import(
    item: BatchItem, track: Track, tracks_store: Tracks, status: dict, result: BatchResult
) -> bool:
    """Record a successful import (origin, location sanity check). True if usable."""
    isrc = item.isrc.upper()
    apple_id = track.apple_id
    if item.origin != "imported":
        tracks_store.update(apple_id, {"origin": item.origin})
    missing = _file_missing_after_import(apple_id)
    if missing:
        # Music did not copy the file into its media folder and the importer
        # already removed the download: the track points to nothing.
        _record_failure(
            status, result, isrc, REASON_FILE_MISSING, missing, track.title, track.artist
        )
        log_event("widget_import_failed", isrc=isrc, reason=REASON_FILE_MISSING, path=missing)
        return False
    status["completed"].append({"isrc": isrc, "apple_id": apple_id, "title": track.title})
    result.imported_isrcs.append(isrc)
    result.imported[isrc] = apple_id
    log_event("widget_import_done", isrc=isrc, apple_id=apple_id, origin=item.origin)
    return True


def _file_missing_after_import(apple_id: str) -> str:
    """Path Apple Music points to when that file does not exist, else ""."""
    from music_manager.services.apple import (  # noqa: PLC0415
        is_valid_apple_id,
        track_location,
    )

    if not isinstance(apple_id, str) or not is_valid_apple_id(apple_id.upper()):
        return ""
    from music_manager.pipeline.importer import imported_location  # noqa: PLC0415

    known, location = imported_location(apple_id)
    if not known:  # the importer did not look it up (one AppleScript call per import)
        try:
            location = track_location(apple_id)
        except Exception:  # noqa: BLE001
            return ""
    if location and not os.path.exists(location):
        return location
    return ""


def _record_failure(
    status: dict,
    result: BatchResult,
    isrc: str,
    reason: str,
    detail: str,
    title: str = "",
    artist: str = "",
) -> None:
    """Append a failure to both the live status and the persistent sink."""
    entry = {"isrc": isrc, "reason": reason, "detail": detail, "title": title, "artist": artist}
    status["failed"].append(entry)
    result.new_failures.append({**entry, "at": time.time()})
