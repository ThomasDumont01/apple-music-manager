"""Import tracks from CSV — orchestrates §6 of the SPEC.

Loads CSV, checks for duplicates, resolves via Deezer, imports via
import_resolved_track(). Collects PendingTracks for unresolved rows.
"""

import os
from collections.abc import Callable
from dataclasses import dataclass, field

from music_manager.core.config import Paths, ignored_track_key, load_ignored_tracks
from music_manager.core.io import load_csv, save_csv
from music_manager.core.logger import log_event
from music_manager.core.models import PendingTrack
from music_manager.pipeline.dedup import find_apple_id, is_duplicate, remove_failed
from music_manager.pipeline.importer import cleanup_covers, import_resolved_track
from music_manager.services.albums import Albums
from music_manager.services.apple import add_to_playlist
from music_manager.services.resolver import resolve
from music_manager.services.tracks import Tracks

# Re-exported for callers importing them from here (UI import screen).
__all__ = ["ImportResult", "find_apple_id", "process_csv", "remove_failed"]

# ── Result type ──────────────────────────────────────────────────────────────


@dataclass
class ImportResult:
    """Summary of a CSV import run."""

    imported: int = 0
    skipped: int = 0
    failed: int = 0
    pending: list[PendingTrack] = field(default_factory=list)
    playlist_added: int = 0
    playlist_already: int = 0


# ── Entry point ──────────────────────────────────────────────────────────────


def process_csv(
    csv_path: str,
    paths: Paths,
    tracks_store: Tracks,
    albums_store: Albums,
    on_row: Callable[[int, int, str, str, str], None] | None = None,
) -> ImportResult:
    """Process a CSV file: dedup → resolve → import. Returns ImportResult.

    on_row(index, total, title, artist, status) is called after each row.
    Status: "skipped", "done", or PendingTrack.reason.
    """
    result = ImportResult()

    rows = load_csv(csv_path)
    if not rows:
        return result

    # ── Load ignored tracks ──────────────────────────────
    ignored_tracks = load_ignored_tracks(paths.preferences_path)

    # ── Live Apple Music library ─────────────────────────
    # tracks.json can be ahead of reality: a track the user deleted from Apple
    # Music is still recorded here, and dedup would then skip the very row
    # meant to bring it back. Read the library once (iTunesLibrary, ~0.5s for
    # a few thousand tracks) rather than per row.
    live_apple_ids = _live_apple_ids()

    # ── Detect playlist mode ─────────────────────────────
    is_playlist = os.path.dirname(os.path.abspath(csv_path)) == os.path.abspath(
        paths.playlists_dir
    )
    playlist_name = ""
    if is_playlist:
        playlist_name = os.path.splitext(os.path.basename(csv_path))[0]

    # ── Process each row ─────────────────────────────────
    total = len(rows)
    rows_to_keep: list[dict] = []
    playlist_ids: list[str] = []  # collect apple_ids for batch playlist add

    for idx, row in enumerate(rows):
        title = row.get("title", "")
        artist = row.get("artist", "")
        album = row.get("album", "")
        isrc = (row.get("isrc", "") or "").upper()

        # Ignored check
        if ignored_track_key(title, artist) in ignored_tracks:
            result.skipped += 1
            if on_row:
                on_row(idx, total, title, artist, "skipped")
            continue

        # Dedup check
        if is_duplicate(isrc, title, artist, tracks_store, live_apple_ids):
            result.skipped += 1
            if on_row:
                on_row(idx, total, title, artist, "skipped")
            # Playlist: collect apple_id for batch add later
            if playlist_name:
                apple_id = find_apple_id(isrc, title, artist, tracks_store)
                if apple_id:
                    playlist_ids.append(apple_id)
                else:
                    log_event(
                        "playlist_missing_apple_id",
                        title=title,
                        artist=artist,
                        reason="duplicate_but_no_apple_id",
                    )
            continue

        # Check for failed status → remove and retry
        remove_failed(isrc, title, artist, tracks_store)

        # Resolve via Deezer
        resolution = resolve(title, artist, album, isrc, albums_store)

        if resolution.status != "resolved" or resolution.track is None:
            pending = PendingTrack(
                reason=resolution.status,
                csv_title=title,
                csv_artist=artist,
                csv_album=album,
                track=resolution.track,
                album_mismatch=resolution.album_mismatch,
                candidates=resolution.candidates,
            )
            result.pending.append(pending)
            rows_to_keep.append(row)
            if on_row:
                on_row(idx, total, title, artist, resolution.status)
            continue

        # Import resolved track
        pending = import_resolved_track(
            resolution.track,
            paths,
            tracks_store,
            albums_store,
            csv_title=title,
            csv_artist=artist,
            csv_album=album,
        )

        if pending:
            result.pending.append(pending)
            rows_to_keep.append(row)
            if on_row:
                on_row(idx, total, title, artist, pending.reason)
        else:
            result.imported += 1
            if on_row:
                on_row(idx, total, title, artist, "done")
            # Playlist: collect apple_id
            if playlist_name and resolution.track.apple_id:
                playlist_ids.append(resolution.track.apple_id)

    # ── Playlist: batch add all tracks in one AppleScript call ──
    if playlist_name and playlist_ids:
        result.playlist_added = add_to_playlist(playlist_name, playlist_ids) or 0
        result.playlist_already = len(playlist_ids) - result.playlist_added

    # ── Save stores (batched, not per-track — crash safety) ────────
    tracks_store.save()
    albums_store.save()

    # ── Cleanup cached covers ───────────────────────────
    cleanup_covers(paths.tmp_dir)

    # ── Save CSV (remove imported rows — playlists keep all rows) ─
    if not is_playlist:
        save_csv(csv_path, rows_to_keep)

    log_event(
        "import_csv",
        csv=csv_path,
        imported=result.imported,
        skipped=result.skipped,
        pending=len(result.pending),
    )

    return result


# ── Private Functions ────────────────────────────────────────────────────────


def _live_apple_ids() -> set[str] | None:
    """Return the persistent IDs currently in Apple Music, or None if unknown.

    None means "couldn't read the library" — callers must then fall back to
    trusting the store, never assume every track is gone.
    """
    from music_manager.services.apple import Apple  # noqa: PLC0415

    try:
        library = Apple().scan()
    except Exception as exc:  # noqa: BLE001
        log_event("library_scan_failed", stage="import_csv", reason=str(exc)[:200])
        return None
    return set(library) if library else None
