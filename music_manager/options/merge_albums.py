"""Detect safe album merges and related editions in the local library.

An actionable merge always requires an exact ISRC match.  Verified suggestions
have an established target album in the library; ambiguous editions and related
albums are clearly separated so they cannot be applied accidentally.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Literal

from music_manager.core.config import Paths
from music_manager.core.normalize import first_artist, is_match, normalize, prepare_title
from music_manager.options.modify_track import ModifyResult, TrackMatch, change_album_edition
from music_manager.services.albums import Albums
from music_manager.services.resolver import (
    fetch_album_with_cover,
    get_album_tracklist,
    is_unwanted_collection_album,
)
from music_manager.services.tracks import Tracks

_MAX_SOURCE_LOCAL_TRACKS = 3
_COMPILATION_ARTISTS = frozenset(
    {
        "various artists",
        "various",
        "compilations",
        "compilation",
        "multi-interpretes",
        "multi interpretes",
        "varios artistas",
        "artisti vari",
        "verschiedene interpreten",
        "original soundtrack",
        "original motion picture soundtrack",
        "bande originale",
        "ost",
    }
)
_EDITION_SUFFIX_RE = re.compile(
    r"\b(?:deluxe|special|extended|anniversary|edition|remaster(?:ed)?|expanded|bonus)\b.*$"
)

MergeKind = Literal["verified", "review"]


@dataclass(frozen=True)
class AlbumMergeCandidate:
    """One track that can join a known multi-track album edition."""

    apple_id: str
    title: str
    artist: str
    isrc: str
    deezer_id: int
    source_album_id: int
    source_album: str
    target_album_id: int
    target_album: str
    target_artist: str
    target_local: int
    target_total: int
    kind: MergeKind = "verified"


@dataclass(frozen=True)
class RelatedAlbumEdition:
    """Two close editions that need manual review, never an automatic merge."""

    source_album: str
    source_artist: str
    source_local: int
    source_total: int
    target_album: str
    target_artist: str
    target_local: int
    target_total: int


@dataclass
class AlbumMergeScan:
    """Categorized album-edition scan results for the merge review UI."""

    verified: list[AlbumMergeCandidate] = field(default_factory=list)
    review: list[AlbumMergeCandidate] = field(default_factory=list)
    related_editions: list[RelatedAlbumEdition] = field(default_factory=list)

    @property
    def candidates(self) -> list[AlbumMergeCandidate]:
        """Return every actionable candidate, verified ones first."""
        return [*self.verified, *self.review]


@dataclass
class AlbumMergeResult:
    """Outcome of applying selected album merge candidates."""

    merged: int = 0
    failed: int = 0


def find_album_merge_candidates(
    tracks_store: Tracks,
    albums_store: Albums,
    on_progress: Callable[[int, int, str], None] | None = None,
) -> list[AlbumMergeCandidate]:
    """Return actionable merge candidates from a categorized library scan."""
    return find_album_merge_scan(tracks_store, albums_store, on_progress).candidates


def find_album_merge_scan(
    tracks_store: Tracks,
    albums_store: Albums,
    on_progress: Callable[[int, int, str], None] | None = None,
) -> AlbumMergeScan:
    """Find verified merges, manual edition choices, and related editions.

    A source can contain up to three *local* tracks regardless of the remote
    album's size.  This allows a lone track from a large anniversary or deluxe
    release to join an established original album.  Every action still needs
    an exact ISRC match and never targets a compilation.
    """
    groups = _identified_album_groups(tracks_store)
    if not groups:
        return AlbumMergeScan()

    albums: dict[int, _AlbumInfo] = {}
    album_ids = sorted(groups)
    for current, album_id in enumerate(album_ids, start=1):
        entries = groups[album_id]
        album_data = fetch_album_with_cover(album_id, albums_store)
        title = str(album_data.get("title") or entries[0][1].get("album") or "")
        if on_progress:
            on_progress(current, len(album_ids), title)
        total_tracks = _as_positive_int(album_data.get("total_tracks"))
        if not total_tracks:
            total_tracks = _as_positive_int(entries[0][1].get("total_tracks"))
        albums[album_id] = _AlbumInfo(
            album_id=album_id,
            title=title,
            artist=str(album_data.get("artist") or entries[0][1].get("album_artist") or ""),
            total_tracks=total_tracks,
            entries=entries,
        )

    # ISRC → possible target albums.  The exact remote tracklist is the proof
    # that a recording belongs to a target edition.  A target that already has
    # the ISRC locally is a duplicate, not an album merge.
    targets_by_isrc: dict[str, list[_AlbumInfo]] = {}
    for album in albums.values():
        if album.total_tracks <= 1:
            continue
        local_isrcs = {_isrc(entry) for _, entry in album.entries} - {""}
        for track in get_album_tracklist(album.album_id, albums_store):
            isrc = _isrc(track)
            if isrc and isrc not in local_isrcs:
                targets_by_isrc.setdefault(isrc, []).append(album)

    verified: list[AlbumMergeCandidate] = []
    review: list[AlbumMergeCandidate] = []
    candidate_pairs: set[frozenset[int]] = set()
    for source in albums.values():
        if not 0 < len(source.entries) <= _MAX_SOURCE_LOCAL_TRACKS:
            continue
        for apple_id, entry in source.entries:
            isrc = _isrc(entry)
            if not isrc:
                continue
            targets = [
                target
                for target in targets_by_isrc.get(isrc, [])
                if target != source and _is_preferred_target(entry, target)
            ]
            if not targets:
                continue
            anchored = [target for target in targets if len(target.entries) >= 2]
            if anchored:
                target = min(anchored, key=_target_sort_key)
                verified.append(_make_candidate(apple_id, entry, source, target, "verified"))
                candidate_pairs.add(frozenset({source.album_id, target.album_id}))
                continue
            review_targets = [
                target for target in targets if _is_manual_review_target(source, target)
            ]
            for target in sorted(review_targets, key=_target_sort_key):
                review.append(_make_candidate(apple_id, entry, source, target, "review"))
                candidate_pairs.add(frozenset({source.album_id, target.album_id}))

    return AlbumMergeScan(
        verified=_sort_candidates(verified),
        review=_sort_candidates(review),
        related_editions=_find_related_editions(list(albums.values()), candidate_pairs),
    )


def merge_album_candidates(
    candidates: list[AlbumMergeCandidate],
    paths: Paths,
    tracks_store: Tracks,
    albums_store: Albums,
    on_progress: Callable[[int, int, str], None] | None = None,
) -> AlbumMergeResult:
    """Move selected tracks to their verified target album edition."""
    result = AlbumMergeResult()
    total = len(candidates)
    for current, candidate in enumerate(candidates, start=1):
        if on_progress:
            on_progress(current, total, candidate.title)
        track = TrackMatch(
            apple_id=candidate.apple_id,
            title=candidate.title,
            artist=candidate.artist,
            album=candidate.source_album,
            isrc=candidate.isrc,
            deezer_id=candidate.deezer_id,
        )
        try:
            operation: ModifyResult = change_album_edition(
                [track],
                candidate.target_album_id,
                paths,
                tracks_store,
                albums_store,
            )
            if operation.success and not operation.unmatched:
                result.merged += 1
            else:
                result.failed += 1
        except Exception:  # noqa: BLE001
            result.failed += 1
    tracks_store.save()
    albums_store.save()
    return result


@dataclass(frozen=True)
class _AlbumInfo:
    """Local tracks and canonical Deezer metadata for an album."""

    album_id: int
    title: str
    artist: str
    total_tracks: int
    entries: list[tuple[str, dict]]


def _identified_album_groups(tracks_store: Tracks) -> dict[int, list[tuple[str, dict]]]:
    """Group live, identified library tracks by their Deezer album ID."""
    groups: dict[int, list[tuple[str, dict]]] = {}
    for apple_id, entry in tracks_store.all().items():
        album_id = _as_positive_int(entry.get("album_id"))
        if not album_id or not entry.get("deezer_id") or entry.get("status") == "failed":
            continue
        groups.setdefault(album_id, []).append((apple_id, entry))
    return groups


def _as_positive_int(value: object) -> int:
    """Convert legacy string IDs to a positive integer, otherwise return zero."""
    try:
        converted = int(str(value or ""))
    except (TypeError, ValueError):
        return 0
    return converted if converted > 0 else 0


def _isrc(data: dict) -> str:
    """Return a normalized ISRC from a store entry or Deezer track object."""
    return str(data.get("isrc") or "").strip().upper()


def _is_preferred_target(entry: dict, target: _AlbumInfo) -> bool:
    """Return whether an exact-ISRC target is a safe album edition choice."""
    track_artist = str(entry.get("artist") or "")
    if not track_artist or is_unwanted_collection_album(target.title, target.artist):
        return False
    return is_match(first_artist(track_artist), first_artist(target.artist), "artist")


def _is_compilation_artist(artist: str) -> bool:
    """Return whether an album artist identifies a multi-artist compilation."""
    return normalize(artist) in _COMPILATION_ARTISTS


def _make_candidate(
    apple_id: str,
    entry: dict,
    source: _AlbumInfo,
    target: _AlbumInfo,
    kind: MergeKind,
) -> AlbumMergeCandidate:
    """Build one display-ready merge candidate from verified store metadata."""
    return AlbumMergeCandidate(
        apple_id=apple_id,
        title=str(entry.get("title") or ""),
        artist=str(entry.get("artist") or ""),
        isrc=_isrc(entry),
        deezer_id=_as_positive_int(entry.get("deezer_id")),
        source_album_id=source.album_id,
        source_album=source.title,
        target_album_id=target.album_id,
        target_album=target.title,
        target_artist=target.artist,
        target_local=len(target.entries),
        target_total=target.total_tracks,
        kind=kind,
    )


def _target_sort_key(album: _AlbumInfo) -> tuple[int, str, str, int]:
    """Prefer an album already most present in the local library."""
    return (-len(album.entries), normalize(album.artist), normalize(album.title), album.album_id)


def _sort_candidates(candidates: list[AlbumMergeCandidate]) -> list[AlbumMergeCandidate]:
    """Return deterministic candidate ordering for repeatable review screens."""
    return sorted(
        candidates,
        key=lambda item: (
            normalize(item.target_artist),
            normalize(item.target_album),
            normalize(item.title),
            item.apple_id,
        ),
    )


def _find_related_editions(
    albums: list[_AlbumInfo],
    candidate_pairs: set[frozenset[int]],
) -> list[RelatedAlbumEdition]:
    """Find close local album editions that have no actionable merge candidate."""
    related: list[RelatedAlbumEdition] = []
    ordered = sorted(albums, key=lambda album: (normalize(album.artist), normalize(album.title)))
    for index, source in enumerate(ordered):
        source_base = _edition_base_title(source.title)
        if not source_base or _is_compilation_artist(source.artist):
            continue
        for target in ordered[index + 1 :]:
            if frozenset({source.album_id, target.album_id}) in candidate_pairs:
                continue
            if _is_compilation_artist(target.artist) or not _same_album_artist(source, target):
                continue
            if source_base != _edition_base_title(target.title):
                continue
            related.append(
                RelatedAlbumEdition(
                    source_album=source.title,
                    source_artist=source.artist,
                    source_local=len(source.entries),
                    source_total=source.total_tracks,
                    target_album=target.title,
                    target_artist=target.artist,
                    target_local=len(target.entries),
                    target_total=target.total_tracks,
                )
            )
    return related


def _same_album_artist(source: _AlbumInfo, target: _AlbumInfo) -> bool:
    """Return whether two album editions belong to the same primary artist."""
    if not source.artist or not target.artist:
        return False
    return is_match(first_artist(source.artist), first_artist(target.artist), "artist")


def _is_manual_review_target(source: _AlbumInfo, target: _AlbumInfo) -> bool:
    """Keep unanchored choices limited to plausible alternate album editions."""
    if source.total_tracks <= _MAX_SOURCE_LOCAL_TRACKS:
        return True
    return _same_album_artist(source, target) and _edition_base_title(
        source.title
    ) == _edition_base_title(target.title)


def _edition_base_title(title: str) -> str:
    """Remove common edition suffixes before comparing album identities."""
    base = _EDITION_SUFFIX_RE.sub("", prepare_title(title)).strip()
    return base
