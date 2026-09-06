"""Reset every known album cover in the Apple Music library.

The operation deliberately uses the album linked by Deezer, rather than a
title search.  That makes it safe to run in bulk: a track without a reliable
``album_id`` is reported as skipped instead of receiving a guessed cover.
"""

import os
import tempfile
from collections.abc import Callable
from dataclasses import dataclass

from music_manager.core.normalize import normalize
from music_manager.services.albums import Albums
from music_manager.services.apple import Apple, set_artwork_batch
from music_manager.services.resolver import download_cover_file, fetch_album_with_cover
from music_manager.services.tagger import write_cover
from music_manager.services.tracks import Tracks


@dataclass
class CoverResetResult:
    """Outcome of a bulk cover reset."""

    albums_updated: int = 0
    tracks_updated: int = 0
    tracks_skipped: int = 0
    albums_failed: int = 0


def reset_all_covers(
    tracks_store: Tracks,
    albums_store: Albums,
    apple_store: Apple | None = None,
    on_progress: Callable[[int, int, str], None] | None = None,
) -> CoverResetResult:
    """Apply the linked HD cover to every track with a verified Deezer album.

    One cover is downloaded per album, embedded in every available audio file,
    then applied to Apple Music in one AppleScript batch.  Entries not linked
    to a Deezer album are never guessed at and are counted as skipped.
    """
    result = CoverResetResult()
    library = apple_store.get_all() if apple_store else {}
    by_album: dict[int, list[str]] = {}

    for apple_id, entry in tracks_store.all().items():
        album_id = _as_positive_int(entry.get("album_id"))
        if not album_id:
            result.tracks_skipped += 1
            continue
        if apple_store and apple_id not in library:
            # The track was removed from Apple Music since the last scan.
            result.tracks_skipped += 1
            continue
        by_album.setdefault(album_id, []).append(apple_id)

    album_groups = sorted(
        by_album.items(),
        key=lambda item: _album_sort_key(item[0], item[1], tracks_store, albums_store),
    )
    total = len(album_groups)
    for current, (album_id, apple_ids) in enumerate(album_groups, start=1):
        album_title = ""
        try:
            album_data = fetch_album_with_cover(album_id, albums_store)
            album_title = str(album_data.get("title") or "")
            cover_url = str(album_data.get("cover_url") or "")
            if not cover_url:
                result.albums_failed += 1
                continue

            with tempfile.TemporaryDirectory(prefix="music-manager-cover-") as tmp_dir:
                cover_path = download_cover_file(cover_url, tmp_dir, f"cover_{album_id}")
                if not cover_path:
                    result.albums_failed += 1
                    continue

                for apple_id in apple_ids:
                    entry = tracks_store.get_by_apple_id(apple_id) or {}
                    library_entry = library.get(apple_id)
                    file_path = entry.get("file_path") or (
                        library_entry.file_path if library_entry else ""
                    )
                    if file_path and os.path.isfile(file_path):
                        write_cover(file_path, cover_path)

                set_artwork_batch(apple_ids, cover_path)
                for apple_id in apple_ids:
                    tracks_store.update(apple_id, {"cover_url": cover_url})
                    library_entry = library.get(apple_id)
                    if library_entry:
                        library_entry.has_artwork = True
                result.albums_updated += 1
                result.tracks_updated += len(apple_ids)
        except Exception:  # noqa: BLE001
            # A bad file or a failed AppleScript must not stop the rest of the
            # library from being reset.
            result.albums_failed += 1
        finally:
            if on_progress:
                on_progress(current, total, album_title)

    tracks_store.save()
    albums_store.save()
    return result


def _as_positive_int(value: object) -> int:
    """Return a positive integer album ID, accepting legacy string values."""
    try:
        album_id = int(str(value or ""))
    except (TypeError, ValueError):
        return 0
    return album_id if album_id > 0 else 0


def _album_sort_key(
    album_id: int,
    apple_ids: list[str],
    tracks_store: Tracks,
    albums_store: Albums,
) -> tuple[str, str, int]:
    """Sort bulk updates by artist, then album title, before their Deezer ID."""
    cached_album = albums_store.get(album_id) or {}
    first_entry = tracks_store.get_by_apple_id(apple_ids[0]) or {}
    artist = cached_album.get("artist") or first_entry.get("album_artist") or first_entry.get(
        "artist", ""
    )
    title = cached_album.get("title") or first_entry.get("album", "")
    return (normalize(str(artist)), normalize(str(title)), album_id)
