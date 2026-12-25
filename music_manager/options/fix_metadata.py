"""Fix metadata — correct identified tracks against Deezer data (§5).

Only works on tracks with a deezer_id. Detects divergences field by field,
groups by album, and applies user-selected corrections.
"""

import os
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from music_manager.core.io import load_json, save_json
from music_manager.core.logger import log_event
from music_manager.core.models import LibraryEntry
from music_manager.pipeline.convert import convert_to_m4a, replace_with_converted
from music_manager.services.albums import Albums
from music_manager.services.apple import (
    Apple,
    refresh_tracks,
    set_artwork_batch,
    track_location,
    update_tracks_batch,
)
from music_manager.services.resolver import (
    fetch_album_with_cover,
    get_album_tracklist,
    prefetch_albums,
)
from music_manager.services.tagger import get_cover_dimensions, write_cover
from music_manager.services.tracks import Tracks

_EMPTY_ENTRY = LibraryEntry(apple_id="", title="", artist="", album="")

# ── Result types ─────────────────────────────────────────────────────────────


@dataclass
class Divergence:
    """A single field divergence on a track."""

    apple_id: str
    field_name: str
    local_value: str
    deezer_value: str


@dataclass
class AlbumDivergences:
    """All divergences for one album."""

    album_title: str
    artist: str
    track_count: int
    divergences: list[Divergence] = field(default_factory=list)
    cover_url: str = ""


# ── Entry point ──────────────────────────────────────────────────────────────


def find_all_divergences(
    tracks_store: Tracks,
    albums_store: Albums,
    apple_store: Apple,
    preferences_path: str,
    on_fetch: Callable[[int, int], None] | None = None,
) -> list[AlbumDivergences]:
    """Detect metadata divergences for all identified tracks, grouped by album.

    Filters out already-refused corrections and ignored albums.
    """
    import time as _time  # noqa: PLC0415

    from music_manager.core.logger import log_event  # noqa: PLC0415

    _t_start = _time.perf_counter()
    preferences = load_json(preferences_path)
    raw_ignored = preferences.get("ignored_albums", [])
    ignored_albums: set[str] = (
        {str(title) for title in raw_ignored} if isinstance(raw_ignored, list) else set()
    )
    raw_refusals = preferences.get("refusals", {})
    refusals: dict = raw_refusals if isinstance(raw_refusals, dict) else {}

    library = apple_store.get_all()
    tracks = tracks_store.all()

    # Silent fix: normalize string types + write missing ISRCs to MP3 files
    _auto_fix_store(tracks, tracks_store, library)

    # Group identified tracks by album_id (only tracks with deezer_id + album_id)
    album_tracks: dict[int, list[tuple[str, dict]]] = {}
    for apple_id, entry in tracks.items():
        deezer_id = entry.get("deezer_id")
        album_id = entry.get("album_id")
        if not deezer_id or not album_id:
            continue
        album_tracks.setdefault(album_id, []).append((apple_id, entry))

    # Process album by album
    albums_divs: dict[int, AlbumDivergences] = {}

    # Prefetch uncached albums in parallel (Deezer + iTunes API)
    # Albums the user ignored (by their local title) cost no API call
    uncached = [
        album_id
        for album_id, entries in album_tracks.items()
        if "_tracklist" not in (albums_store.get(album_id) or {})
        and not all(entry.get("album", "") in ignored_albums for _, entry in entries)
    ]

    if uncached:
        prefetch_albums(uncached, albums_store, on_fetch)

    for album_id, entries_list in album_tracks.items():
        album_data = fetch_album_with_cover(album_id, albums_store)
        if not album_data:
            continue

        album_title = album_data.get("title", "")
        if album_title in ignored_albums:
            continue

        # Deezer tracks for this album (all pages, cached in albums_store)
        cached_tracks = get_album_tracklist(album_id, albums_store)
        if not cached_tracks:
            continue
        deezer_tracks = {item.get("id"): item for item in cached_tracks}

        album_group = AlbumDivergences(
            album_title=album_title,
            artist=album_data.get("artist", ""),
            track_count=len(entries_list),
            cover_url=album_data.get("cover_url", ""),
        )

        for apple_id, entry in entries_list:
            lib_entry = library.get(apple_id)
            if not lib_entry:
                continue

            deezer_id = entry.get("deezer_id")
            track_data = deezer_tracks.get(deezer_id, {})
            if not track_data:
                continue

            comparisons = [
                ("title", lib_entry.title, track_data.get("title", "")),
                ("artist", lib_entry.artist, track_data.get("artist", {}).get("name", "")),
                ("album", lib_entry.album, album_title),
                ("genre", lib_entry.genre, album_data.get("genre", "")),
                ("year", lib_entry.year, album_data.get("year", "")),
                (
                    "track_number",
                    str(lib_entry.track_number or ""),
                    str(track_data.get("track_position") or ""),
                ),
                (
                    "disk_number",
                    str(lib_entry.disk_number or ""),
                    str(track_data.get("disk_number") or ""),
                ),
                (
                    "total_tracks",
                    str(lib_entry.total_tracks or ""),
                    str(album_data.get("total_tracks") or ""),
                ),
                ("album_artist", lib_entry.album_artist, album_data.get("album_artist", "")),
                (
                    "explicit",
                    str(lib_entry.explicit),
                    str(track_data.get("explicit_lyrics", False)),
                ),
            ]

            for field_name, local_val, deezer_val in comparisons:
                if not deezer_val or local_val == deezer_val:
                    continue
                refusal_key = f"{apple_id}:{field_name}"
                if refusals.get(refusal_key) == deezer_val:
                    continue
                album_group.divergences.append(
                    Divergence(apple_id, field_name, str(local_val), str(deezer_val))
                )

        # Add a cover divergence if any track lacks artwork or has a bad
        # embedded image.  This used to inspect only the first track's file,
        # which missed a lone low-resolution/wrong cover inside an album.
        if album_group.cover_url:
            remote_dimensions: tuple[int, int] | None = None
            for apple_id, entry in entries_list:
                lib_entry = library.get(apple_id, _EMPTY_ENTRY)
                cover_local = ""
                needs_cover = not lib_entry.has_artwork

                if not needs_cover:
                    # Prefer tracks.json's path (synced at launch) over the
                    # Apple cache.  A moved/deleted file cannot be inspected.
                    cover_fp = entry.get("file_path") or lib_entry.file_path
                    if cover_fp and not os.path.isfile(cover_fp):
                        cover_fp = ""
                    cw, ch = get_cover_dimensions(cover_fp) if cover_fp else (0, 0)
                    if cw == 0 and cover_fp:
                        needs_cover = True  # unreadable embedded artwork
                    elif cw < 1000 or ch < 1000 or cw != ch:
                        if remote_dimensions is None:
                            from music_manager.services.resolver import (  # noqa: PLC0415
                                get_remote_cover_dimensions,
                            )

                            remote_dimensions = get_remote_cover_dimensions(album_group.cover_url)
                        rw, rh = remote_dimensions
                        if rw > 0 and (rw * rh > cw * ch or (rw == rh and cw != ch)):
                            needs_cover = True
                            cover_local = f"{cw}x{ch}"

                if not needs_cover:
                    continue
                refusal_key = f"{apple_id}:cover"
                if refusals.get(refusal_key) == album_group.cover_url:
                    continue
                album_group.divergences.append(
                    Divergence(apple_id, "cover", cover_local, album_group.cover_url)
                )
                break  # One album-level reset repairs every track in the album.

        if album_group.divergences:
            albums_divs[album_id] = album_group

    # Persist album cache to disk (fetched albums stay cached for next run)
    albums_store.save()

    result = list(albums_divs.values())
    total_divs = sum(len(a.divergences) for a in result)
    log_event(
        "fix_scan",
        duration_ms=int((_time.perf_counter() - _t_start) * 1000),
        albums_scanned=len(album_tracks),
        divergences=total_divs,
        albums_with_issues=len(result),
    )
    return result


def apply_corrections(
    corrections: list[Divergence],
    tracks_store: Tracks,
    apple_store: Apple | None = None,
    cover_url: str = "",
    cover_entries: list[str] | None = None,
) -> tuple[int, list[tuple[str, bool]]]:
    """Apply metadata + cover corrections immediately. Queue explicit for later.

    Returns (count applied, explicit_queue) where explicit_queue is
    [(apple_id, is_explicit), ...] to be passed to apply_explicit_batch().
    """
    count = 0
    has_cover = False

    # Separate corrections by type
    by_track: dict[str, dict[str, str]] = {}
    explicit_queue: list[tuple[str, bool]] = []
    for correction in corrections:
        if correction.field_name == "cover":
            has_cover = True
            continue
        if correction.field_name == "explicit":
            explicit_queue.append((correction.apple_id, correction.deezer_value == "True"))
            continue
        by_track.setdefault(correction.apple_id, {})[correction.field_name] = (
            correction.deezer_value
        )

    # Apply metadata fields — batch AppleScript for all tracks at once
    if by_track:
        apple_batch: dict[str, dict] = {}
        for apple_id, fields in by_track.items():
            apple_fields = {}
            for field_name, value in fields.items():
                apple_value = _to_apple_value(field_name, value)
                if apple_value:
                    apple_fields.update(apple_value)
            if apple_fields:
                apple_batch[apple_id] = apple_fields
                # Convert int fields before storing (fields has str values from Divergence)
                store_fields = {k: int(v) if k in _INT_FIELDS else v for k, v in fields.items()}
                tracks_store.update(apple_id, store_fields)
                if apple_store:
                    lib = apple_store.get_all()
                    entry = lib.get(apple_id)
                    if entry:
                        for field_name, value in fields.items():
                            if hasattr(entry, field_name):
                                typed_val = int(value) if field_name in _INT_FIELDS else value
                                setattr(entry, field_name, typed_val)
                count += len(apple_fields)
        if apple_batch:
            update_tracks_batch(apple_batch)

    # Cover update: only if "cover" was in selected corrections
    if has_cover and cover_url and cover_entries:
        import tempfile  # noqa: PLC0415

        from music_manager.services.resolver import download_cover_file  # noqa: PLC0415

        with tempfile.TemporaryDirectory(prefix="mm_fix_cover_") as tmp_dir:
            tmp_path = download_cover_file(cover_url, tmp_dir, "cover_fix")
            if not tmp_path:
                from music_manager.core.logger import log_event  # noqa: PLC0415

                log_event("fix_cover_download_failed", cover_url=cover_url)
            try:
                if not tmp_path:
                    raise FileNotFoundError("cover download failed")
                # Write cover to audio files via mutagen (M4A + MP3)
                for apple_id in cover_entries:
                    entry = tracks_store.get_by_apple_id(apple_id)
                    file_path = entry.get("file_path", "") if entry else ""
                    if not file_path and apple_store:
                        lib_e = apple_store.get_all().get(apple_id)
                        file_path = lib_e.file_path if lib_e else ""
                    if file_path and os.path.isfile(file_path):
                        write_cover(file_path, tmp_path)
                    if apple_store:
                        lib_e = apple_store.get_all().get(apple_id)
                        if lib_e:
                            lib_e.has_artwork = True
                # Set artwork in Apple Music — batch single call
                set_artwork_batch(cover_entries, tmp_path)
                count += 1  # counted only after successful application
            except Exception as exc:  # noqa: BLE001
                from music_manager.core.logger import log_event  # noqa: PLC0415

                log_event("fix_cover_failed", cover_url=cover_url, error=str(exc))
            # TemporaryDirectory removes the cover and the folder itself

    tracks_store.save()
    return count, explicit_queue


def apply_explicit_batch(
    explicit_queue: list[tuple[str, bool]],
    tracks_store: Tracks,
    apple_store: Apple | None = None,
    on_progress: Callable[[int, int], None] | None = None,
) -> list[Divergence]:
    """Apply all queued explicit corrections. Returns list of applied Divergences.

    M4A: rtng + refresh (fast, sequential).
    MP3: ffmpeg conversion in parallel, then Apple Music ops sequential.
    """
    applied: list[Divergence] = []
    done = 0
    total = len(explicit_queue)

    # Resolve file paths and split by format
    m4a_items: list[tuple[str, str, bool]] = []  # (apple_id, file_path, is_explicit)
    mp3_items: list[tuple[str, str, bool]] = []

    for apple_id, is_explicit in explicit_queue:
        file_path = _current_file_path(apple_id, tracks_store, apple_store)
        if not file_path:
            log_event("explicit_file_not_found", apple_id=apple_id)
            continue
        if file_path.lower().endswith(".m4a"):
            m4a_items.append((apple_id, file_path, is_explicit))
        else:
            mp3_items.append((apple_id, file_path, is_explicit))

    # Phase 1: M4A fixes — rtng tag per file, then ONE Apple Music refresh
    refreshed_ids: list[str] = []
    for apple_id, file_path, is_explicit in m4a_items:
        done += 1
        if on_progress:
            on_progress(done, total)
        try:
            _apply_explicit_m4a(apple_id, file_path, is_explicit)
        except Exception as exc:  # noqa: BLE001
            log_event("explicit_m4a_failed", apple_id=apple_id, error=str(exc))
            continue
        refreshed_ids.append(apple_id)
        tracks_store.update(apple_id, {"explicit": is_explicit})
        applied.append(Divergence(apple_id, "explicit", "", str(is_explicit)))
        _set_library_explicit(apple_store, apple_id, is_explicit)
    if refreshed_ids:
        refresh_tracks(refreshed_ids)

    # Phase 2: MP3 → M4A — ffmpeg in parallel, then one batched Apple Music swap
    conversions: list[tuple[str, str]] = []
    explicit_by_id: dict[str, bool] = {}
    if mp3_items:
        workers = min(_FFMPEG_WORKERS, len(mp3_items))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = [
                (
                    apple_id,
                    is_explicit,
                    pool.submit(convert_to_m4a, path, apple_id, is_explicit, tracks_store),
                )
                for apple_id, path, is_explicit in mp3_items
            ]
            for apple_id, is_explicit, future in futures:
                done += 1
                if on_progress:
                    on_progress(done, total)
                try:
                    conversions.append((apple_id, future.result()))
                    explicit_by_id[apple_id] = is_explicit
                except Exception as exc:  # noqa: BLE001
                    log_event("explicit_convert_failed", apple_id=apple_id, error=str(exc))

    for old_id, new_id in replace_with_converted(conversions, tracks_store).items():
        is_explicit = explicit_by_id[old_id]
        if apple_store is not None:
            old_deleted = tracks_store.get_by_apple_id(old_id) is None
            apple_store.record_conversion(old_id, new_id, old_deleted=old_deleted)
        tracks_store.update(new_id, {"explicit": is_explicit})
        applied.append(Divergence(new_id, "explicit", "", str(is_explicit)))
        _set_library_explicit(apple_store, new_id, is_explicit)

    tracks_store.save()
    return applied


def save_refusals(
    refused: list[Divergence],
    preferences_path: str,
) -> None:
    """Save refused corrections to preferences.json."""
    preferences = load_json(preferences_path)
    raw = preferences.get("refusals")
    refusals: dict = raw if isinstance(raw, dict) else {}
    for divergence in refused:
        key = f"{divergence.apple_id}:{divergence.field_name}"
        refusals[key] = divergence.deezer_value
    preferences["refusals"] = refusals
    save_json(preferences_path, preferences)


def ignore_album(album_title: str, preferences_path: str) -> None:
    """Mark an album as permanently ignored."""
    preferences = load_json(preferences_path)
    raw = preferences.get("ignored_albums")
    ignored: list = raw if isinstance(raw, list) else []
    if album_title not in ignored:
        ignored.append(album_title)
    preferences["ignored_albums"] = ignored
    save_json(preferences_path, preferences)


_INT_FIELDS = {"track_number", "total_tracks", "disk_number", "year"}

_FFMPEG_WORKERS = 4

# ── Private Functions ────────────────────────────────────────────────────────


def _current_file_path(apple_id: str, tracks_store: Tracks, apple_store: Apple | None) -> str:
    """Path of the file behind ``apple_id`` right now ("" if none exists).

    Apple Music renames files when metadata changes: after the metadata
    batch of the same review, the stored path (and the scan cache) point to
    a file that is gone. Music is then asked for the real location, which is
    written back to the store.
    """
    entry = tracks_store.get_by_apple_id(apple_id)
    file_path = str(entry.get("file_path") or "") if entry else ""
    if file_path and os.path.isfile(file_path):
        return file_path
    location = track_location(apple_id) or ""
    if location and os.path.isfile(location):
        if entry is not None:
            tracks_store.update(apple_id, {"file_path": location})
        if apple_store is not None:
            lib_entry = apple_store.get_all().get(apple_id)
            if lib_entry is not None:
                lib_entry.file_path = location
        return location
    if apple_store is not None:
        lib_entry = apple_store.get_all().get(apple_id)
        cached = lib_entry.file_path if lib_entry else ""
        if cached and os.path.isfile(cached):
            return cached
    return ""


def _to_apple_value(field_name: str, value: str) -> dict:
    """Convert a field name + value to an Apple Music update dict."""
    int_fields = _INT_FIELDS
    if field_name in int_fields:
        try:
            return {field_name: int(value)}
        except ValueError:
            return {}
    return {field_name: value}


def _apply_explicit_m4a(apple_id: str, file_path: str, is_explicit: bool) -> None:
    """Write the explicit flag (rtng) into an M4A file.

    Apple Music only notices after a refresh (batched by the caller).
    ``apple_id`` identifies the track in logs/mocks; the file is the target.
    """
    from mutagen.mp4 import MP4  # noqa: PLC0415

    audio = MP4(file_path)
    audio["rtng"] = [1 if is_explicit else 0]
    audio.save()


def _set_library_explicit(apple_store: Apple | None, apple_id: str, is_explicit: bool) -> None:
    """Mirror the explicit flag in the in-memory library cache, if loaded."""
    if apple_store is None:
        return
    library_entry = apple_store.get_all().get(apple_id)
    if library_entry:
        library_entry.explicit = is_explicit


def _auto_fix_store(
    tracks: dict[str, dict],
    tracks_store: Tracks,
    library: dict,
) -> None:
    """Silent one-time fix: normalize types + write missing ISRCs to MP3 files.

    Runs at the start of find_all_divergences. Fixes data issues from
    earlier versions without user interaction.
    """
    from music_manager.services.tagger import strip_youtube_tags, write_isrc  # noqa: PLC0415

    _INT_FIELDS = (
        "track_number",
        "total_tracks",
        "disk_number",
        "total_discs",
        "deezer_id",
        "album_id",
    )
    fixed_types = 0
    fixed_isrc = 0

    for apple_id, entry in tracks.items():
        updates: dict = {}

        # Fix string → int for numeric fields
        for fld in _INT_FIELDS:
            val = entry.get(fld)
            if isinstance(val, str) and val:
                try:
                    updates[fld] = int(val)
                except ValueError:
                    pass

        if updates:
            tracks_store.update(apple_id, updates)
            fixed_types += 1

        # MP3-specific fixes
        lib_entry = library.get(apple_id)
        if not lib_entry:
            continue
        fp = entry.get("file_path") or lib_entry.file_path
        if not fp or not fp.lower().endswith(".mp3") or not os.path.isfile(fp):
            continue

        # Strip YouTube tags that cause album splits
        strip_youtube_tags(fp)

        # Write missing ISRC to MP3 files
        isrc = entry.get("isrc", "")
        if isrc and not lib_entry.isrc:
            if write_isrc(fp, isrc):
                fixed_isrc += 1

    if fixed_types or fixed_isrc:
        tracks_store.save()
        from music_manager.core.logger import log_event  # noqa: PLC0415

        log_event("auto_fix_store", fixed_types=fixed_types, fixed_isrc=fixed_isrc)
