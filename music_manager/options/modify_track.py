"""Modify track / album — search library, change edition, cover, metadata.

Used by §11 Modify Track in the menu. All operations work on tracks
already in the library (tracks.json + Apple Music).
"""

from collections.abc import Callable
from dataclasses import dataclass, field

from music_manager.core.config import Paths
from music_manager.core.logger import log_event
from music_manager.core.models import PendingTrack, Track
from music_manager.core.normalize import clean_isrc, normalize
from music_manager.services.albums import Albums
from music_manager.services.tracks import Tracks

# ── Constants ────────────────────────────────────────────────────────────────

_MAX_TRACKS = 10
_MAX_ALBUMS = 5

# ── Result types ─────────────────────────────────────────────────────────────


@dataclass
class TrackMatch:
    """A track found in library search."""

    apple_id: str
    title: str
    artist: str
    album: str
    isrc: str
    deezer_id: int


@dataclass
class AlbumMatch:
    """An album found in library search."""

    album_title: str
    artist: str
    track_count: int
    tracks: list[TrackMatch] = field(default_factory=list)


@dataclass
class ModifyResult:
    """Result of a modify operation."""

    success: bool = False
    error: str = ""
    unmatched: list[TrackMatch] = field(default_factory=list)
    # Set when a download was refused for review (e.g. duration_suspect).
    pending: PendingTrack | None = None


# ── Entry point: search ──────────────────────────────────────────────────────


def search_library(
    query: str,
    tracks_store: Tracks,
) -> tuple[list[TrackMatch], list[AlbumMatch]]:
    """Filter tracks_store by query. Returns (tracks, albums).

    Scoring (tracks): title starts > title contains > artist starts > artist contains.
    Albums: album name contains query.
    Min 2 characters.
    """
    if len(query) < 2:
        return [], []

    norm_query = normalize(query)
    scored: list[tuple[int, str, dict]] = []
    albums: dict[str, list[tuple[str, dict]]] = {}

    for apple_id, entry in tracks_store.all().items():
        # Only identified tracks
        if not entry.get("deezer_id"):
            continue

        norm_title = normalize(entry.get("title", ""))
        norm_artist = normalize(entry.get("artist", ""))
        album_name = entry.get("album", "")

        # Track scoring
        if norm_title.startswith(norm_query):
            scored.append((0, apple_id, entry))
        elif norm_query in norm_title:
            scored.append((1, apple_id, entry))
        elif norm_artist.startswith(norm_query):
            scored.append((2, apple_id, entry))
        elif norm_query in norm_artist:
            scored.append((3, apple_id, entry))

        # Album grouping
        if album_name and norm_query in normalize(album_name):
            albums.setdefault(album_name, []).append((apple_id, entry))

    # Build track results
    scored.sort(key=lambda x: (x[0], x[2].get("title", "")))
    tracks = [
        TrackMatch(
            apple_id=aid,
            title=e.get("title", ""),
            artist=e.get("artist", ""),
            album=e.get("album", ""),
            isrc=e.get("isrc", ""),
            deezer_id=e.get("deezer_id", 0),
        )
        for _, aid, e in scored[:_MAX_TRACKS]
    ]

    # Build album results
    album_list = []
    for alb_title, entries in sorted(albums.items())[:_MAX_ALBUMS]:
        first = entries[0][1]
        album_list.append(
            AlbumMatch(
                album_title=alb_title,
                artist=first.get("artist", ""),
                track_count=len(entries),
                tracks=[
                    TrackMatch(
                        apple_id=aid,
                        title=e.get("title", ""),
                        artist=e.get("artist", ""),
                        album=alb_title,
                        isrc=e.get("isrc", ""),
                        deezer_id=e.get("deezer_id", 0),
                    )
                    for aid, e in entries
                ],
            )
        )

    return tracks, album_list


# ── Track actions ────────────────────────────────────────────────────────────


def change_edition(
    old_apple_id: str,
    deezer_id: int,
    paths: Paths,
    tracks_store: Tracks,
    albums_store: Albums,
    on_status: Callable[[str], None] | None = None,
) -> ModifyResult:
    """Replace track with a different Deezer edition.

    Downloads new audio via YouTube, imports it, swaps it into the old
    track's playlists (likes + plays carried over), then deletes the old one.
    Any failure leaves the old track as it was.
    """
    from music_manager.pipeline.importer import (  # noqa: PLC0415
        cleanup_covers,
        discard_pending,
        import_resolved_track,
    )
    from music_manager.pipeline.swap import finish_swap  # noqa: PLC0415
    from music_manager.services.apple import read_playlists  # noqa: PLC0415
    from music_manager.services.resolver import resolve_by_id  # noqa: PLC0415

    if on_status:
        on_status("resolving")

    track = resolve_by_id(deezer_id, albums_store)
    if not track:
        return ModifyResult(error="deezer_resolve_failed")

    playlists = read_playlists()  # before anything: unreadable → nothing touched
    if playlists is None:
        return ModifyResult(error="playlists_unreadable")

    if on_status:
        on_status("importing")

    try:
        pending = import_resolved_track(track, paths, tracks_store, albums_store)
        if pending:
            discard_pending(pending)  # no review step here: never leak the download
            return ModifyResult(error=pending.reason, pending=pending)

        if on_status:
            on_status("deleting_old")
        swap = finish_swap(
            old_apple_id, track.apple_id, playlists, tracks_store, paths.discovery_path
        )
    finally:
        cleanup_covers(paths.tmp_dir)
    tracks_store.save()
    if not swap.ok:
        return ModifyResult(error=swap.error)
    return ModifyResult(success=True)


def redownload_audio(
    apple_id: str,
    tracks_store: Tracks,
    albums_store: Albums,
    paths: Paths,
    on_status: Callable[[str], None] | None = None,
) -> ModifyResult:
    """Re-download audio from YouTube with same ISRC. Replaces file in Apple Music.

    Uses stored ISRC directly (no Deezer API call when the entry is
    complete). Candidates are tried in order (a blocked video falls back to
    the next); a download whose length doesn't match the track is refused —
    error "duration_suspect" with the PendingTrack — so a good file is never
    replaced by a wrong one. Playlists, likes and plays survive the swap.
    """
    from music_manager.pipeline.importer import (  # noqa: PLC0415
        discard_pending,
        download_first_usable,
        is_duration_suspect,
        make_pending,
        search_candidates,
    )

    entry = tracks_store.all().get(apple_id)
    if not entry:
        return ModifyResult(error="track_not_found")

    isrc = clean_isrc(entry.get("isrc"))
    if not isrc:  # missing or malformed: never sent to a Deezer URL
        return ModifyResult(error="no_isrc")

    # Build Track: use stored data, enrich from Deezer if incomplete
    deezer_id = entry.get("deezer_id", 0) or 0
    if deezer_id and entry.get("album_id"):
        track = Track.from_dict(entry)
    else:
        # Resolve from Deezer via ISRC (single API call)
        from music_manager.services.resolver import (  # noqa: PLC0415
            build_track,
            deezer_get,
            fetch_album_with_cover,
        )

        if on_status:
            on_status("resolving")

        data = deezer_get(f"/track/isrc:{isrc}")
        if data and "error" not in data:
            album_id = data.get("album", {}).get("id", 0)
            album_data = fetch_album_with_cover(album_id, albums_store)
            track = build_track(data, album_data)
        else:
            track = Track.from_dict(entry)
    track.isrc = isrc

    if on_status:
        on_status("downloading")

    candidates, _ = search_candidates(track)
    if not candidates:
        return ModifyResult(error="youtube_failed")

    dl_path, actual_duration, used_index, _ = download_first_usable(candidates, paths.tmp_dir)
    if dl_path is None:
        return ModifyResult(error="youtube_download_failed")

    if is_duration_suspect(actual_duration, track.duration):
        pending = make_pending(
            track,
            "duration_suspect",
            track.title,
            track.artist,
            track.album,
            dl_path=dl_path,
            actual_duration=actual_duration,
            youtube_candidates=[
                candidate for index, candidate in enumerate(candidates) if index != used_index
            ],
        )
        discard_pending(pending)  # the modify screen has no listening step
        log_event("redownload_duration_suspect", apple_id=apple_id, actual=actual_duration)
        return ModifyResult(error="duration_suspect", pending=pending)

    if on_status:
        on_status("importing")
    return _replace_with_download(apple_id, track, dl_path, tracks_store, albums_store, paths)


def replace_audio_url(
    apple_id: str,
    youtube_url: str,
    tracks_store: Tracks,
    albums_store: Albums,
    paths: Paths,
    on_status: Callable[[str], None] | None = None,
) -> ModifyResult:
    """Replace audio with a manual YouTube URL. Keeps same metadata.

    The user picked this video: no duration check. Playlists, likes and
    plays survive the swap; any failure leaves the old track as it was.
    """
    from music_manager.services.resolver import (  # noqa: PLC0415
        build_track,
        deezer_get,
        fetch_album_with_cover,
    )
    from music_manager.services.youtube import download_track  # noqa: PLC0415

    entry = tracks_store.all().get(apple_id)
    if not entry:
        return ModifyResult(error="track_not_found")

    if on_status:
        on_status("resolving")

    # Build Track: stored data or resolve via ISRC (single API call)
    deezer_id = entry.get("deezer_id", 0) or 0
    isrc = clean_isrc(entry.get("isrc"))
    if deezer_id and entry.get("album_id"):
        track = Track.from_dict(entry)
    else:
        data = deezer_get(f"/track/isrc:{isrc}") if isrc else None
        if not data or "error" in data:
            data = deezer_get(f"/track/{deezer_id}") if deezer_id else None
        if not data or "error" in data:
            return ModifyResult(error="deezer_resolve_failed")
        album_id = data.get("album", {}).get("id", 0)
        album_data = fetch_album_with_cover(album_id, albums_store)
        track = build_track(data, album_data)

    if on_status:
        on_status("downloading")

    try:
        dl_path, _ = download_track(youtube_url, paths.tmp_dir)
    except RuntimeError:
        return ModifyResult(error="youtube_download_failed")

    if on_status:
        on_status("importing")
    return _replace_with_download(apple_id, track, dl_path, tracks_store, albums_store, paths)


def change_cover_track(
    apple_id: str,
    cover_url: str,
    tracks_store: Tracks,
    paths: Paths,
) -> ModifyResult:
    """Change cover art on a single track."""
    from music_manager.services.apple import set_artwork  # noqa: PLC0415
    from music_manager.services.resolver import download_cover_file  # noqa: PLC0415

    cover_path = download_cover_file(cover_url, paths.tmp_dir, f"cover_modify_{apple_id}")
    if not cover_path:
        return ModifyResult(error="cover_download_failed")

    artwork_set = set_artwork(apple_id, cover_path)

    import os  # noqa: PLC0415

    try:
        os.remove(cover_path)
    except OSError:
        pass

    if not artwork_set:
        return ModifyResult(error="apple_artwork_failed")
    return ModifyResult(success=True)


def edit_metadata_track(
    apple_id: str,
    fields: dict,
    tracks_store: Tracks,
) -> ModifyResult:
    """Update metadata fields on a track in Apple Music + tracks.json."""
    from music_manager.services.apple import update_track  # noqa: PLC0415

    if not fields:
        return ModifyResult(error="no_fields")

    # Verify track exists before updating
    entry = tracks_store.all().get(apple_id)
    if not entry:
        return ModifyResult(error="track_not_found")

    if not update_track(apple_id, fields):
        return ModifyResult(error="apple_update_failed")

    # Update tracks.json via store (sets dirty flag + re-indexes)
    tracks_store.update(apple_id, fields)

    return ModifyResult(success=True)


# ── Album actions ────────────────────────────────────────────────────────────


def change_album_edition(
    album_tracks: list[TrackMatch],
    new_album_id: int,
    paths: Paths,
    tracks_store: Tracks,
    albums_store: Albums,
    on_progress: Callable[[int, int, str], None] | None = None,
) -> ModifyResult:
    """Replace all tracks with the same song from a different album edition.

    Matches by title. Skips tracks that already have the same ISRC.
    """
    from music_manager.core.normalize import normalize, prepare_title  # noqa: PLC0415
    from music_manager.pipeline.importer import (  # noqa: PLC0415
        cleanup_covers,
        discard_pending,
        import_resolved_track,
    )
    from music_manager.pipeline.swap import finish_swap  # noqa: PLC0415
    from music_manager.services.apple import PlaylistInfo, read_playlists  # noqa: PLC0415
    from music_manager.services.resolver import (  # noqa: PLC0415
        build_track,
        deezer_get,
        fetch_album_with_cover,
        get_album_tracklist,
    )

    # Fetch new album data + tracklist (once, outside the loop)
    album_data = fetch_album_with_cover(new_album_id, albums_store)
    tracklist = get_album_tracklist(new_album_id, albums_store)
    if not tracklist:
        return ModifyResult(error="album_tracklist_empty")

    # Pre-build ISRC + title indexes.  ISRC is the strongest match and is
    # used by the album-merge tool when moving a single into a full album.
    dz_by_norm: dict[str, dict] = {}
    dz_by_prep: dict[str, dict] = {}
    dz_by_isrc: dict[str, dict] = {}
    for dz_trk in tracklist:
        dz_title = dz_trk.get("title", "")
        dz_by_norm[normalize(dz_title)] = dz_trk
        dz_by_prep[prepare_title(dz_title)] = dz_trk
        dz_isrc = (dz_trk.get("isrc") or "").upper()
        if dz_isrc:
            dz_by_isrc[dz_isrc] = dz_trk

    # Match local tracks to new album tracks by title
    total = len(album_tracks)
    imported = 0
    skipped = 0
    unmatched: list[TrackMatch] = []
    metadata_only_ids: list[str] = []
    # Read once, on the first real replacement (metadata-only changes don't
    # need them); finish_swap keeps the list current after each swap.
    playlists: list[PlaylistInfo] | None = None
    playlists_read = False

    for i, local in enumerate(album_tracks):
        if on_progress:
            on_progress(i, total, local.title)

        # Match: ISRC → exact normalize → prepare_title → startswith
        # (Deezer subtitle).  The ISRC path lets a single be moved even when
        # that edition spells its title differently on the full album.
        norm_local = normalize(local.title)
        dz_match = dz_by_isrc.get((local.isrc or "").upper())
        if not dz_match:
            dz_match = dz_by_norm.get(norm_local)
        if not dz_match:
            dz_match = dz_by_prep.get(prepare_title(local.title))
        if not dz_match:
            # Fallback: local title is prefix of Deezer title (handles unclosed parens)
            for dz_norm, dz_trk in dz_by_norm.items():
                if dz_norm.startswith(norm_local) and len(norm_local) >= 5:
                    dz_match = dz_trk
                    break
        if not dz_match:
            unmatched.append(local)
            continue

        # Fetch full track data (need ISRC for comparison)
        dz_id = dz_match.get("id", 0)
        full = deezer_get(f"/track/{dz_id}")
        if not full or "error" in full:
            skipped += 1
            continue

        # Same ISRC → same recording, update album metadata in store + Apple Music
        if full.get("isrc", "").upper() == (local.isrc or "").upper():
            from music_manager.services.apple import update_tracks_batch  # noqa: PLC0415

            updates = {
                "title": full.get("title", ""),
                "artist": full.get("artist", {}).get("name", ""),
                "deezer_id": full.get("id", 0),
                "album": album_data.get("title", ""),
                "album_id": new_album_id,
                "album_artist": album_data.get("album_artist", ""),
                "genre": album_data.get("genre", ""),
                "release_date": album_data.get("release_date", ""),
                "track_number": full.get("track_position"),
                "total_tracks": album_data.get("total_tracks"),
                "disk_number": full.get("disk_number", 1),
                "total_discs": album_data.get("total_discs", 0),
                "cover_url": album_data.get("cover_url", ""),
            }
            tracks_store.update(local.apple_id, updates)
            # Update Apple Music metadata too
            apple_fields: dict = {}
            if updates.get("title"):
                apple_fields["title"] = updates["title"]
            if updates.get("artist"):
                apple_fields["artist"] = updates["artist"]
            if updates.get("album"):
                apple_fields["album"] = updates["album"]
            if updates.get("album_artist"):
                apple_fields["album_artist"] = updates["album_artist"]
            if updates.get("genre"):
                apple_fields["genre"] = updates["genre"]
            if updates.get("release_date"):
                apple_fields["year"] = str(updates["release_date"])[:4]
            if updates.get("track_number") is not None:
                apple_fields["track_number"] = int(updates["track_number"])
            if updates.get("disk_number") is not None:
                apple_fields["disk_number"] = int(updates["disk_number"])
            if updates.get("total_tracks") is not None:
                apple_fields["total_tracks"] = int(updates["total_tracks"])
            if apple_fields and not update_tracks_batch({local.apple_id: apple_fields}):
                log_event("edition_metadata_apple_failed", apple_id=local.apple_id)
            metadata_only_ids.append(local.apple_id)
            skipped += 1
            continue

        # Different ISRC → swap: import the replacement, move it into the
        # original's playlists, then delete the original. Any failure keeps
        # the original (playlists unreadable → nothing imported at all).
        if not playlists_read:
            playlists = read_playlists()
            playlists_read = True
        if playlists is None:
            log_event("edition_swap_skipped", apple_id=local.apple_id, reason="playlists")
            skipped += 1
            continue
        track = build_track(full, album_data)
        pending = import_resolved_track(track, paths, tracks_store, albums_store)
        if pending:
            discard_pending(pending)  # duration_suspect holds a download: never leak it
            skipped += 1
            continue

        if finish_swap(
            local.apple_id, track.apple_id, playlists, tracks_store, paths.discovery_path
        ).ok:
            imported += 1
        else:
            skipped += 1

    _apply_edition_cover(metadata_only_ids, album_data, tracks_store, paths)
    cleanup_covers(paths.tmp_dir)
    tracks_store.save()

    if on_progress:
        on_progress(total, total, "")

    if imported == 0 and skipped == total and not unmatched:
        return ModifyResult(success=True)

    return ModifyResult(success=True, unmatched=unmatched)


def _replace_with_download(
    old_apple_id: str,
    track: Track,
    dl_path: str,
    tracks_store: Tracks,
    albums_store: Albums,
    paths: Paths,
) -> ModifyResult:
    """Tag ``dl_path`` with ``track`` and swap it in for ``old_apple_id``.

    The download and the cover are always cleaned up (the download is kept
    only when Apple Music references it in place).
    """
    from datetime import datetime  # noqa: PLC0415

    from music_manager.pipeline.importer import (  # noqa: PLC0415
        discard_imported_download,
        download_cover,
    )
    from music_manager.pipeline.swap import swap_track  # noqa: PLC0415
    from music_manager.services.tagger import tag_audio_file  # noqa: PLC0415

    cover_path = ""
    swap_ok = False
    new_apple_id = ""
    error = "import_failed"
    try:
        cover_path = download_cover(track, paths, albums_store)
        if not tag_audio_file(dl_path, track, cover_path=cover_path):
            log_event("tag_failed", title=track.title, artist=track.artist, path=dl_path)
        track.status = "done"
        track.origin = "imported"
        track.imported_at = datetime.now().isoformat(timespec="seconds")
        swap = swap_track(
            old_apple_id, dl_path, track.to_dict(), tracks_store, paths.discovery_path
        )
        swap_ok, new_apple_id, error = swap.ok, swap.new_apple_id, swap.error
        if swap_ok:
            tracks_store.save()
    finally:
        if swap_ok:
            discard_imported_download(new_apple_id, dl_path)
        else:
            _remove_file(dl_path)
        _remove_file(cover_path)
    if not swap_ok:
        return ModifyResult(error=error)
    return ModifyResult(success=True)


def _remove_file(path: str) -> None:
    """Delete a temp file, ignoring absence."""
    import os  # noqa: PLC0415

    if path:
        try:
            os.remove(path)
        except OSError:
            pass


def _apply_edition_cover(
    apple_ids: list[str],
    album_data: dict,
    tracks_store: Tracks,
    paths: Paths,
) -> None:
    """Give metadata-only edition changes the target album's cover too."""
    cover_url = album_data.get("cover_url", "")
    if not apple_ids or not cover_url:
        return

    from music_manager.services.apple import set_artwork_batch  # noqa: PLC0415
    from music_manager.services.resolver import download_cover_file  # noqa: PLC0415
    from music_manager.services.tagger import write_cover  # noqa: PLC0415

    cover_path = download_cover_file(cover_url, paths.tmp_dir, "cover_edition_change")
    if not cover_path:
        return
    import os  # noqa: PLC0415

    try:
        for apple_id in apple_ids:
            entry = tracks_store.get_by_apple_id(apple_id) or {}
            file_path = entry.get("file_path", "")
            if file_path and os.path.isfile(file_path):
                write_cover(file_path, cover_path)
        if not set_artwork_batch(apple_ids, cover_path):
            log_event("edition_cover_apple_failed", count=len(apple_ids))
    finally:
        try:
            os.unlink(cover_path)
        except OSError:
            pass


def change_cover_album(
    album_tracks: list[TrackMatch],
    cover_url: str,
    paths: Paths,
    on_progress: Callable[[int, int], None] | None = None,
) -> ModifyResult:
    """Change cover art on all tracks in an album (one AppleScript call)."""
    from music_manager.services.apple import set_artwork_batch  # noqa: PLC0415
    from music_manager.services.resolver import download_cover_file  # noqa: PLC0415

    cover_path = download_cover_file(cover_url, paths.tmp_dir, "cover_album_modify")
    if not cover_path:
        return ModifyResult(error="cover_download_failed")

    total = len(album_tracks)
    if on_progress:
        on_progress(0, total)
    artwork_set = set_artwork_batch([track.apple_id for track in album_tracks], cover_path)

    if on_progress:
        on_progress(total, total)

    import os  # noqa: PLC0415

    try:
        os.remove(cover_path)
    except OSError:
        pass

    if not artwork_set:
        return ModifyResult(error="apple_artwork_failed")
    return ModifyResult(success=True)


def edit_metadata_album(
    album_tracks: list[TrackMatch],
    fields: dict,
    tracks_store: Tracks,
) -> ModifyResult:
    """Update metadata fields on all tracks in an album (one AppleScript call)."""
    from music_manager.services.apple import update_tracks_batch  # noqa: PLC0415

    if not fields:
        return ModifyResult(error="no_fields")

    if not update_tracks_batch({track.apple_id: dict(fields) for track in album_tracks}):
        return ModifyResult(error="apple_update_failed")
    for track in album_tracks:
        tracks_store.update(track.apple_id, dict(fields))

    return ModifyResult(success=True)


# ── Cover search ─────────────────────────────────────────────────────────────


def search_covers(album_title: str, artist: str) -> list[dict]:
    """Search iTunes for album covers matching album + artist.

    Returns list of dicts: {url, thumbnail, year, track_count, artist, album}.
    Delegates to resolver.search_itunes_covers().
    """
    from music_manager.services.resolver import search_itunes_covers  # noqa: PLC0415

    return search_itunes_covers(album_title, artist)
