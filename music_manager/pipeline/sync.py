"""Library sync — align tracks.json with a fresh Apple Music scan.

Shared by the Textual UI (launch) and the CLI (discovery refresh) so both
see the same store: new library tracks become ``baseline`` entries, tracks
gone from Apple Music are dropped, file paths and usage stats are refreshed,
and albums no track references anymore are purged from the cache.
"""

import os
import shutil
import time
from dataclasses import dataclass, field

from music_manager.core.logger import log_event
from music_manager.core.models import LibraryEntry
from music_manager.services.albums import Albums
from music_manager.services.tracks import Tracks

# ── Constants ────────────────────────────────────────────────────────────────

# Apple renames files on metadata changes; stats change as the user listens.
_STAT_FIELDS = ("loved", "play_count", "skip_count", "last_played", "added_date")

# Plays of a replaced file (pipeline/swap): Apple Music's count can't be set,
# so the store adds them to what each scan reports.
_PLAY_COUNT_OFFSET = "play_count_offset"
_SKIP_COUNT_OFFSET = "skip_count_offset"

# A scan that loses this much of the library is far likelier to be a broken
# scan than a user who really deleted it: removals are refused, flagged.
MASS_DELETE_SHARE = 0.20
MASS_DELETE_MIN_COUNT = 50


# ── Entry point ──────────────────────────────────────────────────────────────


@dataclass
class SyncResult:
    """Outcome of a sync: counts + the apple_ids dropped from the store.

    ``removal_blocked``: the scan looked broken (empty, or too many tracks
    gone) so nothing was removed — the UI should tell the user.
    """

    added: int
    removed: int
    removed_ids: list[str] = field(default_factory=list, compare=False)
    removal_blocked: bool = field(default=False, compare=False)


def sync_library(
    library: dict[str, LibraryEntry],
    tracks: Tracks,
    albums: Albums | None,
    *,
    persist: bool,
    loved_known: bool,
) -> SyncResult:
    """Sync ``tracks`` with ``library`` (scan result). Albums optional.

    ``persist`` False = in-memory only (dry runs): nothing is written — no
    save, no backup, no album purge. ``loved_known`` False = the scan could
    not read likes (every ``loved`` is False by default): keep the stored ones.
    """
    started = time.monotonic()
    library_ids = set(library.keys())
    tracked_ids = set(tracks.all().keys())

    for apple_id in library_ids - tracked_ids:
        entry_dict = library[apple_id].to_dict()
        entry_dict["origin"] = "baseline"
        entry_dict["status"] = None
        tracks.add(apple_id, entry_dict)

    missing_ids = sorted(tracked_ids - library_ids)
    removal_blocked = _looks_like_broken_scan(len(library_ids), len(tracked_ids), len(missing_ids))
    removed_ids = [] if removal_blocked else missing_ids
    if removal_blocked:
        log_event("sync_removal_blocked", library=len(library_ids), missing=len(missing_ids))
    elif removed_ids and persist:
        _backup_store(tracks)
    for apple_id in removed_ids:
        tracks.remove(apple_id)

    for apple_id in tracked_ids & library_ids:
        _refresh_entry(library[apple_id], tracks, apple_id, loved_known=loved_known)

    if persist:
        tracks.save()
        if albums is not None:
            cleanup_orphan_albums(tracks, albums)

    added = len(library_ids - tracked_ids)
    duration_ms = int((time.monotonic() - started) * 1000)
    log_event("auto_sync", added=added, removed=len(removed_ids), duration_ms=duration_ms)
    return SyncResult(
        added=added,
        removed=len(removed_ids),
        removed_ids=removed_ids,
        removal_blocked=removal_blocked,
    )


def cleanup_orphan_albums(tracks: Tracks, albums: Albums) -> int:
    """Remove albums no track references anymore. Returns the count removed."""
    used_album_ids = {
        str(entry.get("album_id", 0)) for entry in tracks.all().values() if entry.get("album_id")
    }
    removed = 0
    for album_id in list(albums.all().keys()):
        if album_id not in used_album_ids:
            albums.remove(album_id)
            removed += 1
    if removed:
        albums.save()
    return removed


# ── Private Functions ────────────────────────────────────────────────────────


def _looks_like_broken_scan(library_count: int, store_count: int, missing_count: int) -> bool:
    """Empty scan over a non-empty store, or a mass disappearance."""
    if not missing_count:
        return False
    if library_count == 0:
        return True
    return (
        missing_count > MASS_DELETE_MIN_COUNT and missing_count > MASS_DELETE_SHARE * store_count
    )


def _backup_store(tracks: Tracks) -> None:
    """Copy tracks.json to tracks.json.bak before removing anything."""
    path = tracks._path  # noqa: SLF001 — store path, read-only use
    if not os.path.isfile(path):
        return
    try:
        shutil.copy2(path, f"{path}.bak")
    except OSError as exc:
        log_event("sync_backup_failed", error=str(exc)[:200])


def _refresh_entry(
    lib_entry: LibraryEntry, tracks: Tracks, apple_id: str, *, loved_known: bool
) -> None:
    """Copy file_path + usage stats from the scan onto the stored entry."""
    stored = tracks.all().get(apple_id)
    if not stored:
        return
    if lib_entry.file_path and stored.get("file_path") != lib_entry.file_path:
        stored["file_path"] = lib_entry.file_path
        tracks.mark_dirty()
    # Swapped track (pipeline/swap): Music counts from 0 on the new file.
    offsets = {
        "play_count": _as_int(stored.get(_PLAY_COUNT_OFFSET)),
        "skip_count": _as_int(stored.get(_SKIP_COUNT_OFFSET)),
    }
    swapped = any(offsets.values())
    for stat in _STAT_FIELDS:
        if stat == "loved" and not loved_known:
            continue
        lib_value = getattr(lib_entry, stat)
        if offsets.get(stat):
            lib_value = _as_int(lib_value) + offsets[stat]
        elif swapped and stat == "added_date" and stored.get(stat):
            continue  # the new file's "added" date is the swap, not the real one
        elif swapped and stat == "last_played" and not lib_value:
            continue  # swapped file never played yet: keep the old history
        if stored.get(stat) != lib_value:
            stored[stat] = lib_value
            tracks.mark_dirty()


def _as_int(value: object) -> int:
    """Best-effort int (stats may be missing or malformed in old stores)."""
    try:
        return int(value or 0)  # type: ignore[call-overload]
    except (TypeError, ValueError):
        return 0
