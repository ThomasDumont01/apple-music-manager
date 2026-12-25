"""MP3 → M4A conversion — the single implementation (explicit flag needs M4A).

Two steps so the slow part can run in parallel:
1. convert_to_m4a()          — ffmpeg + tags, thread-safe (one call per track)
2. replace_with_converted()  — Apple Music swap for a whole batch, sequential:
   one playlist read, imports, one refresh, one rebuild per affected
   playlist (by persistent ID), one delete.

Safety rules: the old track is deleted only once the new one is imported
AND every playlist holding it was rewritten; if playlists can't be read
nothing happens; tracks.json mirrors what Apple Music confirmed.
"""

import os
import subprocess  # nosec B404
import tempfile

from mutagen.mp3 import MP3
from mutagen.mp4 import MP4, MP4Cover

from music_manager.core.logger import log_event
from music_manager.services.apple import (
    PlaylistInfo,
    delete_tracks_detailed,
    import_file,
    read_playlists,
    rebuild_playlist_by_pid,
    refresh_tracks,
)
from music_manager.services.tracks import Tracks

# ── Constants ────────────────────────────────────────────────────────────────

_FFMPEG_TIMEOUT = 120  # seconds per track
_AAC_BITRATE = "256k"

# Store field → MP4 atom (text values, written only when non-empty)
_TEXT_ATOMS = {
    "title": "\xa9nam",
    "artist": "\xa9ART",
    "album": "\xa9alb",
    "genre": "\xa9gen",
    "album_artist": "aART",
}

# ── Entry point ──────────────────────────────────────────────────────────────


def convert_to_m4a(mp3_path: str, apple_id: str, is_explicit: bool, tracks_store: Tracks) -> str:
    """Convert an MP3 to a temporary M4A with metadata + explicit flag.

    ffmpeg already copies the MP3 tags; store values override them only when
    known (a missing entry never blanks a tag). The MP3 cover is carried over.
    Returns the temp M4A path (caller owns it). Raises RuntimeError on ffmpeg
    failure — the temp file is removed first. Thread-safe.
    """
    file_descriptor, tmp_m4a = tempfile.mkstemp(suffix=".m4a")
    os.close(file_descriptor)
    try:
        subprocess.run(  # nosec B603 B607
            [
                "ffmpeg",
                "-i",
                mp3_path,
                "-c:a",
                "aac",
                "-b:a",
                _AAC_BITRATE,
                "-vn",
                tmp_m4a,
                "-y",
            ],
            capture_output=True,
            timeout=_FFMPEG_TIMEOUT,
            check=True,
        )
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError) as exc:
        _remove(tmp_m4a)
        raise RuntimeError(f"ffmpeg conversion failed: {mp3_path}") from exc

    try:
        m4a = MP4(tmp_m4a)
        _write_store_tags(m4a, tracks_store.get_by_apple_id(apple_id) or {})
        m4a["rtng"] = [1 if is_explicit else 0]
        _copy_mp3_cover(mp3_path, m4a)
        m4a.save()
    except Exception as exc:
        _remove(tmp_m4a)
        raise RuntimeError(f"tagging converted file failed: {mp3_path}") from exc
    return tmp_m4a


def replace_with_converted(
    conversions: list[tuple[str, str]], tracks_store: Tracks
) -> dict[str, str]:
    """Swap old tracks for their converted M4A in Apple Music + store.

    ``conversions``: [(old_apple_id, tmp_m4a_path), ...]. Temp files are
    always removed. Returns {old_apple_id: new_apple_id} for every swap whose
    playlists were all rewritten (the new track exists in Apple Music and in
    the store). The old track leaves Apple Music/store only when its delete
    is confirmed. A failed playlist rewrite keeps the old track and rolls the
    new import back (playlists already rewritten get the old id back first).
    """
    if not conversions:
        return {}

    playlists = read_playlists()
    if playlists is None:
        log_event("convert_aborted", reason="playlists_unreadable", count=len(conversions))
        for _, tmp_m4a in conversions:
            _remove(tmp_m4a)
        return {}

    # Import new BEFORE touching old (import failure → old untouched)
    imported: dict[str, str] = {}
    known_ids = set(tracks_store.all())
    for old_id, tmp_m4a in conversions:
        try:
            imported[old_id] = import_file(
                tmp_m4a, exclude_ids=known_ids | {old_id, *imported.values()}
            )
        except RuntimeError as exc:
            log_event("convert_import_failed", apple_id=old_id, error=str(exc)[:200])
        finally:
            _remove(tmp_m4a)
    if not imported:
        return {}

    refresh_tracks(list(imported.values()))

    for old_id, new_id in imported.items():
        entry = dict(tracks_store.get_by_apple_id(old_id) or {})
        entry["apple_id"] = new_id
        entry["file_path"] = ""  # synced from the next library scan
        tracks_store.add(new_id, entry)

    failed_olds, restore_failed = _rebuild_playlists(playlists, imported)

    # Failed swap → the old stays, the new import is rolled back (no duplicate)
    # unless a playlist still holds the new id only (deleting it would lose it).
    rollback = [imported[old_id] for old_id in imported if old_id in failed_olds]
    rollback = [new_id for new_id in rollback if new_id not in restore_failed]
    to_delete = [old_id for old_id in imported if old_id not in failed_olds] + rollback
    deleted = (delete_tracks_detailed(to_delete) if to_delete else set()) or set()
    for apple_id in deleted:
        tracks_store.remove(apple_id)

    kept = [old_id for old_id in imported if old_id not in failed_olds and old_id not in deleted]
    if kept:
        log_event("convert_old_kept", apple_ids=kept)
    duplicates = [new_id for new_id in imported.values() if new_id in restore_failed]
    duplicates += [new_id for new_id in rollback if new_id not in deleted]
    if duplicates:
        log_event("convert_duplicate_left", apple_ids=duplicates)

    result = {old_id: new_id for old_id, new_id in imported.items() if old_id not in failed_olds}
    log_event("mp3_to_m4a_batch", converted=len(result), total=len(conversions))
    return result


# ── Private Functions ────────────────────────────────────────────────────────


def _rebuild_playlists(
    playlists: list[PlaylistInfo], imported: dict[str, str]
) -> tuple[set[str], set[str]]:
    """Put new ids in place of old ones, each affected playlist rewritten once.

    Returns (old ids whose swap failed, new ids that couldn't be taken back
    out of an already rewritten playlist).
    """
    failed_olds: set[str] = set()
    rewritten: list[PlaylistInfo] = []
    for info in playlists:
        affected = [track_id for track_id in info.track_ids if track_id in imported]
        if not affected:
            continue
        new_ids = [imported.get(track_id, track_id) for track_id in info.track_ids]
        if rebuild_playlist_by_pid(info.pid, new_ids):
            rewritten.append(info)
        else:
            log_event("convert_playlist_restore_failed", playlist=info.name, pid=info.pid)
            failed_olds.update(affected)

    restore_failed: set[str] = set()
    if not failed_olds:
        return failed_olds, restore_failed
    for info in rewritten:
        if not any(track_id in failed_olds for track_id in info.track_ids):
            continue
        restored = [
            track_id if track_id in failed_olds else imported.get(track_id, track_id)
            for track_id in info.track_ids
        ]
        if not rebuild_playlist_by_pid(info.pid, restored):
            log_event("convert_playlist_rollback_failed", playlist=info.name, pid=info.pid)
            restore_failed.update(
                imported[track_id] for track_id in info.track_ids if track_id in failed_olds
            )
    return failed_olds, restore_failed


def _write_store_tags(m4a: MP4, entry: dict) -> None:
    """Write known store metadata (non-empty values only)."""
    for field_name, atom in _TEXT_ATOMS.items():
        value = entry.get(field_name)
        if value:
            m4a[atom] = [str(value)]
    release_date = entry.get("release_date") or ""
    if release_date:
        m4a["\xa9day"] = [str(release_date)[:4]]
    track_number = entry.get("track_number")
    if track_number:
        m4a["trkn"] = [(int(track_number), int(entry.get("total_tracks") or 0))]
    disk_number = entry.get("disk_number")
    if disk_number:
        m4a["disk"] = [(int(disk_number), int(entry.get("total_discs") or 0))]
    isrc = (entry.get("isrc") or "").upper()
    if isrc:
        m4a["----:com.apple.iTunes:ISRC"] = [isrc.encode("utf-8")]


def _copy_mp3_cover(mp3_path: str, m4a: MP4) -> None:
    """Carry the MP3 embedded cover (APIC) over to the M4A (best-effort)."""
    try:
        mp3 = MP3(mp3_path)
    except Exception:  # noqa: BLE001
        return
    if not mp3.tags:
        return
    for key in mp3.tags:
        if key.startswith("APIC"):
            picture = mp3.tags[key]
            image_format = MP4Cover.FORMAT_PNG if "png" in picture.mime else MP4Cover.FORMAT_JPEG
            m4a["covr"] = [MP4Cover(picture.data, imageformat=image_format)]
            return


def _remove(path: str) -> None:
    """Delete a temp file, ignoring absence."""
    try:
        os.unlink(path)
    except OSError:
        pass
