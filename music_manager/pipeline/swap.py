"""Track swap — replace one Apple Music track by a new file, losing nothing.

Shared by every "replace this track" action (re-download, manual YouTube
URL, edition change). Same safety rules as pipeline/convert.py:

1. playlists unreadable → abort before touching anything
2. import the new file first (failure → old untouched)
3. put the new id at the old id's position in every playlist holding it
   (by persistent ID); any failure → playlists restored, new import rolled back
4. carry likes + usage stats over (store; like written to Apple Music too)
5. delete the old track last; tracks.json mirrors what Apple Music confirmed

Apple Music's play count can't be set from outside: the old plays are kept
in the store as ``play_count_offset`` / ``skip_count_offset`` (pipeline/sync
adds them to the counts each scan reports, and keeps the original added
date), so listening history survives the swap.

Découverte: a swap is a user action on the track, so a track on trial counts
as adopted. Its trial record follows the new apple_id
(``DiscoveryStore.rekey_apple_id``) and the new entry keeps origin
"imported": the next refresh adopts it (history "adopted") instead of
seeing the old id vanish (removed + artist strike).
"""

from dataclasses import dataclass

from music_manager.core.logger import log_event
from music_manager.services.apple import (
    PlaylistInfo,
    delete_tracks_detailed,
    import_file,
    read_playlists,
    rebuild_playlist_by_pid,
    set_favorited,
)
from music_manager.services.discovery_store import DiscoveryStore
from music_manager.services.tracks import Tracks

# ── Constants ────────────────────────────────────────────────────────────────

PLAY_COUNT_OFFSET = "play_count_offset"
SKIP_COUNT_OFFSET = "skip_count_offset"

# Usage stats carried from the old store entry to the new one.
_CARRIED_STATS = ("loved", "last_played", "added_date")

# A swapped discovery track is adopted (same value as pipeline/discovery).
_ORIGIN_ADOPTED = "imported"

ERROR_PLAYLISTS_UNREADABLE = "playlists_unreadable"
ERROR_IMPORT_FAILED = "import_failed"
ERROR_PLAYLIST_REWRITE_FAILED = "playlist_rewrite_failed"

# ── Entry point ──────────────────────────────────────────────────────────────


@dataclass
class SwapResult:
    """Outcome of a swap.

    ``new_apple_id`` is set only when the new track is in place (playlists
    rewritten). ``old_deleted`` False on success = Apple Music refused the
    delete: the old track stays (library + store), nothing is lost.
    """

    new_apple_id: str = ""
    error: str = ""
    old_deleted: bool = False

    @property
    def ok(self) -> bool:
        """True when the new track replaced the old one in every playlist."""
        return bool(self.new_apple_id) and not self.error


def swap_track(
    old_apple_id: str,
    new_file: str,
    new_entry: dict,
    tracks_store: Tracks,
    discovery_path: str,
) -> SwapResult:
    """Import ``new_file`` in place of ``old_apple_id`` (see module docstring).

    ``new_entry`` is the store entry of the new track (its apple_id is set
    here). The caller owns ``new_file`` (removes it afterwards).
    """
    playlists = read_playlists()
    if playlists is None:
        log_event("swap_aborted", apple_id=old_apple_id, reason=ERROR_PLAYLISTS_UNREADABLE)
        return SwapResult(error=ERROR_PLAYLISTS_UNREADABLE)

    try:
        new_apple_id = import_file(new_file, exclude_ids={old_apple_id, *tracks_store.all()})
    except RuntimeError as exc:
        log_event("swap_import_failed", apple_id=old_apple_id, error=str(exc)[:200])
        return SwapResult(error=ERROR_IMPORT_FAILED)

    tracks_store.add(new_apple_id, {**new_entry, "apple_id": new_apple_id})
    return finish_swap(old_apple_id, new_apple_id, playlists, tracks_store, discovery_path)


def finish_swap(
    old_apple_id: str,
    new_apple_id: str,
    playlists: list[PlaylistInfo],
    tracks_store: Tracks,
    discovery_path: str,
) -> SwapResult:
    """Steps 3-5 for a new track already imported and present in the store.

    ``playlists`` must have been read BEFORE the import. It is updated in
    place on success, so a caller swapping several tracks reads it once.
    ``discovery_path``: discovery.json, whose trial record follows the swap.
    """
    if new_apple_id == old_apple_id:
        # Apple Music replaced the item in place: nothing to move or delete.
        return SwapResult(new_apple_id=new_apple_id)

    old_entry = dict(tracks_store.get_by_apple_id(old_apple_id) or {})
    if not swap_playlist_ids(playlists, old_apple_id, new_apple_id):
        _rollback(new_apple_id, tracks_store)
        return SwapResult(error=ERROR_PLAYLIST_REWRITE_FAILED)

    _carry_stats(old_entry, new_apple_id, tracks_store)
    if DiscoveryStore(discovery_path).rekey_apple_id(old_apple_id, new_apple_id):
        tracks_store.update(new_apple_id, {"origin": _ORIGIN_ADOPTED})
        log_event("discovery_swap_followed", old_apple_id=old_apple_id, new_apple_id=new_apple_id)

    deleted = delete_tracks_detailed([old_apple_id]) or set()
    old_deleted = old_apple_id in deleted
    if old_deleted:
        tracks_store.remove(old_apple_id)
    else:
        log_event("swap_old_kept", old_apple_id=old_apple_id, new_apple_id=new_apple_id)
    log_event("track_swapped", old_apple_id=old_apple_id, new_apple_id=new_apple_id)
    return SwapResult(new_apple_id=new_apple_id, old_deleted=old_deleted)


def swap_playlist_ids(playlists: list[PlaylistInfo], old_apple_id: str, new_apple_id: str) -> bool:
    """Put ``new_apple_id`` at each position of ``old_apple_id`` in every playlist.

    All or nothing: on a failed rewrite, playlists already rewritten get the
    old id back. Returns True when every affected playlist was rewritten
    (``playlists`` then updated in place). False = playlists as they were,
    except when a restore failed too — logged, and the new id must then not
    be deleted (``_rollback`` checks membership through a fresh read).
    """
    rewritten: list[PlaylistInfo] = []
    for info in playlists:
        if old_apple_id not in info.track_ids:
            continue
        new_ids = _replaced(info.track_ids, old_apple_id, new_apple_id)
        if not rebuild_playlist_by_pid(info.pid, new_ids):
            log_event("swap_playlist_failed", playlist=info.name, pid=info.pid)
            for done in rewritten:
                if not rebuild_playlist_by_pid(done.pid, done.track_ids):
                    log_event("swap_playlist_restore_failed", playlist=done.name, pid=done.pid)
            return False
        rewritten.append(info)

    for info in rewritten:
        info.track_ids[:] = _replaced(info.track_ids, old_apple_id, new_apple_id)
    return True


# ── Private Functions ────────────────────────────────────────────────────────


def _carry_stats(old_entry: dict, new_apple_id: str, tracks_store: Tracks) -> None:
    """Copy likes + usage stats of the old entry onto the new one."""
    updates: dict = {key: old_entry[key] for key in _CARRIED_STATS if key in old_entry}
    plays = _as_int(old_entry.get("play_count"))  # store total (already includes any offset)
    if plays:
        updates["play_count"] = plays
        updates[PLAY_COUNT_OFFSET] = plays
    skips = _as_int(old_entry.get("skip_count"))  # same rule as plays
    if skips:
        updates["skip_count"] = skips
        updates[SKIP_COUNT_OFFSET] = skips
    if updates:
        tracks_store.update(new_apple_id, updates)
    if old_entry.get("loved") and not set_favorited(new_apple_id):
        log_event("swap_like_not_copied", apple_id=new_apple_id)


def _rollback(new_apple_id: str, tracks_store: Tracks) -> None:
    """Take a failed swap's new import back out (old track untouched).

    Kept when a playlist still references it after a failed restore —
    deleting it would empty that playlist slot.
    """
    playlists = read_playlists()
    if playlists is None or any(new_apple_id in info.track_ids for info in playlists):
        log_event("swap_duplicate_left", apple_id=new_apple_id)
        return
    deleted = delete_tracks_detailed([new_apple_id]) or set()
    if new_apple_id in deleted:
        tracks_store.remove(new_apple_id)
    else:
        log_event("swap_duplicate_left", apple_id=new_apple_id)


def _replaced(track_ids: list[str], old_apple_id: str, new_apple_id: str) -> list[str]:
    """``track_ids`` with every ``old_apple_id`` replaced (order kept)."""
    return [new_apple_id if track_id == old_apple_id else track_id for track_id in track_ids]


def _as_int(value: object) -> int:
    """Best-effort int (stats may be missing or malformed in old stores)."""
    try:
        return int(value or 0)  # type: ignore[call-overload]
    except (TypeError, ValueError):
        return 0
