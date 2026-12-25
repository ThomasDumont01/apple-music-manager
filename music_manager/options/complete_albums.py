"""Complete albums — import missing tracks from identified albums (§8)."""

import functools
from collections.abc import Callable
from dataclasses import dataclass, field

from music_manager.core.config import Paths
from music_manager.core.models import PendingTrack
from music_manager.pipeline.dedup import is_duplicate, remove_failed
from music_manager.pipeline.executor import run_import_pipeline
from music_manager.services.albums import Albums
from music_manager.services.resolver import (
    build_track,
    fetch_album_with_cover,
    get_album_tracklist,
    is_unwanted_collection_album,
    prefetch_albums,
)
from music_manager.services.tracks import Tracks

# ── Result type ──────────────────────────────────────────────────────────────


@dataclass
class CompleteResult:
    """Summary of album completion."""

    albums_complete: int = 0
    tracks_imported: int = 0
    pending: list[PendingTrack] = field(default_factory=list)


# ── Entry point ──────────────────────────────────────────────────────────────


def find_incomplete_albums(
    tracks_store: Tracks,
    albums_store: Albums,
) -> list[dict]:
    """Find albums with missing tracks. Returns list of {album_id, title,
    artist, local, total, missing}."""
    tracks = tracks_store.all()

    # Group identified tracks by album_id (exclude failed)
    albums: dict[int, list[dict]] = {}
    for entry in tracks.values():
        album_id = entry.get("album_id")
        if not album_id or not entry.get("deezer_id"):
            continue
        if entry.get("status") == "failed":
            continue
        albums.setdefault(album_id, []).append(entry)

    # Fetch every uncached album in one parallel batch (then all cache hits)
    uncached = [
        album_id for album_id in albums if "_tracklist" not in (albums_store.get(album_id) or {})
    ]
    if uncached:
        prefetch_albums(uncached, albums_store, on_progress=None)

    incomplete = []
    for album_id, entries in albums.items():
        album_data = fetch_album_with_cover(album_id, albums_store)
        if not album_data:
            continue
        if is_unwanted_collection_album(
            str(album_data.get("title") or ""), str(album_data.get("artist") or "")
        ):
            continue

        total = album_data.get("total_tracks", 0)
        if not total:
            continue

        # Count truly missing tracks using dedup (accounts for cross-album ISRCs)
        tracklist = get_album_tracklist(album_id, albums_store)
        if not tracklist:
            continue

        missing_count = 0
        for dz_track in tracklist:
            isrc = dz_track.get("isrc", "")
            title = dz_track.get("title", "")
            artist = dz_track.get("artist", {}).get("name", "")
            if not is_duplicate(isrc, title, artist, tracks_store):
                missing_count += 1

        if missing_count == 0:
            continue

        incomplete.append(
            {
                "album_id": album_id,
                "title": album_data.get("title", ""),
                "artist": album_data.get("artist", ""),
                "local": total - missing_count,
                "total": total,
            }
        )

    def _sort_cmp(a: dict, b: dict) -> int:
        ta, tb = a.get("title", ""), b.get("title", "")
        da, db = ta[:1].isdigit(), tb[:1].isdigit()
        if da != db:
            return 1 if da else -1
        return _apple_cmp(ta, tb)

    incomplete.sort(key=functools.cmp_to_key(_sort_cmp))
    return incomplete


def complete_album(
    album_id: int,
    paths: Paths,
    tracks_store: Tracks,
    albums_store: Albums,
    on_progress: Callable[[int, int], None] | None = None,
    preferences_path: str = "",
    should_cancel: Callable[[], bool] | None = None,
) -> CompleteResult:
    """Import missing tracks for one album."""
    result = CompleteResult()

    # Get album data + tracklist (cached in albums_store)
    album_data = fetch_album_with_cover(album_id, albums_store)
    if is_unwanted_collection_album(
        str((album_data or {}).get("title") or ""),
        str((album_data or {}).get("artist") or ""),
    ):
        return result
    deezer_tracks = get_album_tracklist(album_id, albums_store)
    if not deezer_tracks:
        return result

    # Check if user refused cover for this album → use existing cover instead
    _override_cover_from_refusals(
        album_id,
        album_data or {},
        tracks_store,
        paths,
        preferences_path,
    )

    # Filter to only missing tracks
    missing = []
    for dz_track in deezer_tracks:
        isrc = dz_track.get("isrc", "")
        title = dz_track.get("title", "")
        artist = dz_track.get("artist", {}).get("name", "")

        if is_duplicate(isrc, title, artist, tracks_store):
            continue
        missing.append(dz_track)

    if not missing:
        return result

    # Log each missing track before pipeline starts
    from music_manager.core.logger import log_event  # noqa: PLC0415

    album_title = (album_data or {}).get("title", "")
    missing_titles = [m.get("title", "") for m in missing]
    log_event(
        "complete_missing_tracks",
        album_id=album_id,
        album=album_title,
        count=len(missing),
        tracks=missing_titles,
    )

    # Remove previously failed imports before pipeline
    for dz_track in missing:
        isrc = dz_track.get("isrc", "")
        title = dz_track.get("title", "")
        artist = dz_track.get("artist", {}).get("name", "")
        remove_failed(isrc, title, artist, tracks_store)

    # Build Track objects for the pipeline
    tracks_for_pipeline = [(build_track(dz, album_data or {}), "", "", "") for dz in missing]

    # Run parallel import pipeline
    batch = run_import_pipeline(
        tracks_for_pipeline,
        paths,
        tracks_store,
        albums_store,
        on_progress=on_progress,
        should_cancel=should_cancel,
    )

    result.tracks_imported = batch.imported
    result.pending = batch.pending

    if result.tracks_imported > 0:
        result.albums_complete += 1

    return result


# ── Private Functions ────────────────────────────────────────────────────────

_ARTICLE_PREFIXES = ("a ", "an ", "the ", "le ", "la ", "les ", "un ", "une ", "de ")


def _strip_article(title: str) -> str:
    """Strip leading article for sort (same behavior as Apple Music)."""
    lower = title.lower()
    for art in _ARTICLE_PREFIXES:
        if lower.startswith(art):
            return title[len(art) :]
    if lower.startswith("l\u2019") or lower.startswith("l'"):
        return title[2:]
    return title


def _apple_cmp(a: str, b: str) -> int:
    """Compare two strings using macOS localized sort + article stripping (Apple Music order)."""
    from Foundation import NSString  # type: ignore[import-untyped]  # noqa: PLC0415

    ns_a = NSString.alloc().initWithString_(_strip_article(a))
    ns_b = NSString.alloc().initWithString_(_strip_article(b))
    return ns_a.localizedStandardCompare_(ns_b)


def _override_cover_from_refusals(
    album_id: int,
    album_data: dict,
    tracks_store: Tracks,
    paths: Paths,
    preferences_path: str,
) -> None:
    """If user refused cover fix for this album, skip cover download.

    New tracks will inherit the album cover from Apple Music automatically
    (Apple Music assigns the album's existing cover to new tracks in the same album).
    """
    if not preferences_path:
        return

    from music_manager.core.io import load_json  # noqa: PLC0415

    prefs = load_json(preferences_path)
    raw = prefs.get("refusals")
    refusals: dict = raw if isinstance(raw, dict) else {}
    if not refusals:
        return

    # Find if any track of this album has a cover refusal
    for apple_id, entry in tracks_store.all().items():
        if entry.get("album_id") != album_id:
            continue
        if f"{apple_id}:cover" in refusals:
            # User prefers existing cover → don't embed Deezer/iTunes cover
            album_data["cover_url"] = ""
            return
