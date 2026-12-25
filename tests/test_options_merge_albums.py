"""Tests for detection and application of single-to-album merges."""

from pathlib import Path
from unittest.mock import patch

from music_manager.core.config import Paths
from music_manager.options.merge_albums import (
    AlbumMergeCandidate,
    find_album_merge_scan,
    merge_album_candidates,
)
from music_manager.options.modify_track import ModifyResult
from music_manager.services.albums import Albums
from music_manager.services.tracks import Tracks

_PATCH = "music_manager.options.merge_albums"


def _paths(tmp_path: Path) -> Paths:
    return Paths(str(tmp_path))


def _stores(tmp_path: Path) -> tuple[Tracks, Albums]:
    tracks = Tracks(str(tmp_path / "tracks.json"))
    albums = Albums(str(tmp_path / "albums.json"))
    albums.put(
        1,
        {
            "id": 1,
            "title": "Colors (Single)",
            "artist": "Halsey",
            "total_tracks": 1,
            "_tracklist": [{"id": 101, "title": "Colors", "isrc": "US-COLORS"}],
        },
    )
    albums.put(
        2,
        {
            "id": 2,
            "title": "Badlands",
            "artist": "Halsey",
            "total_tracks": 3,
            "_tracklist": [
                {"id": 201, "title": "Castle", "isrc": "US-CASTLE"},
                {"id": 202, "title": "Drive", "isrc": "US-DRIVE"},
                {"id": 203, "title": "Colors", "isrc": "US-COLORS"},
            ],
        },
    )
    tracks.add(
        "SINGLE",
        {
            "title": "Colors",
            "artist": "Halsey",
            "album": "Colors (Single)",
            "isrc": "US-COLORS",
            "deezer_id": 101,
            "album_id": 1,
        },
    )
    tracks.add(
        "CASTLE",
        {
            "title": "Castle",
            "artist": "Halsey",
            "album": "Badlands",
            "isrc": "US-CASTLE",
            "deezer_id": 201,
            "album_id": 2,
        },
    )
    tracks.add(
        "DRIVE",
        {
            "title": "Drive",
            "artist": "Halsey",
            "album": "Badlands",
            "isrc": "US-DRIVE",
            "deezer_id": 202,
            "album_id": 2,
        },
    )
    return tracks, albums


def test_finds_single_that_belongs_to_partial_full_album(tmp_path: Path) -> None:
    tracks, albums = _stores(tmp_path)

    candidates = find_album_merge_scan(tracks, albums).candidates

    assert len(candidates) == 1
    candidate = candidates[0]
    assert candidate.apple_id == "SINGLE"
    assert candidate.source_album == "Colors (Single)"
    assert candidate.target_album_id == 2
    assert candidate.target_album == "Badlands"
    assert candidate.target_local == 2
    assert candidate.target_total == 3


def test_finds_track_from_large_release_when_only_one_track_is_local(tmp_path: Path) -> None:
    tracks, albums = _stores(tmp_path)
    albums.put(
        3,
        {
            "id": 3,
            "title": "Badlands (Anniversary Edition)",
            "artist": "Halsey",
            "total_tracks": 22,
            "_tracklist": [
                {"id": 301, "title": "Colors", "isrc": "US-COLORS"},
                {"id": 302, "title": "Drive", "isrc": "US-DRIVE"},
                {"id": 303, "title": "Castle", "isrc": "US-CASTLE"},
            ],
        },
    )
    tracks.add(
        "EP_COLORS",
        {
            "title": "Colors",
            "artist": "Halsey",
            "album": "Badlands (Anniversary Edition)",
            "isrc": "US-COLORS",
            "deezer_id": 301,
            "album_id": 3,
        },
    )

    candidates = find_album_merge_scan(tracks, albums).candidates

    candidate = next(item for item in candidates if item.apple_id == "EP_COLORS")
    assert candidate.source_album == "Badlands (Anniversary Edition)"
    assert candidate.target_album_id == 2


def test_does_not_offer_track_from_source_with_more_than_three_local_tracks(
    tmp_path: Path,
) -> None:
    tracks, albums = _stores(tmp_path)
    albums.put(
        3,
        {
            "id": 3,
            "title": "Badlands (Anniversary Edition)",
            "artist": "Halsey",
            "total_tracks": 22,
        },
    )
    tracks.add(
        "LONG_EP_COLORS",
        {
            "title": "Colors",
            "artist": "Halsey",
            "album": "Badlands (Anniversary Edition)",
            "isrc": "US-COLORS",
            "deezer_id": 301,
            "album_id": 3,
        },
    )
    for index in range(1, 4):
        tracks.add(
            f"LONG_EP_FILLER_{index}",
            {
                "title": f"Filler {index}",
                "artist": "Halsey",
                "album": "Badlands (Anniversary Edition)",
                "isrc": f"US-FILLER-{index}",
                "deezer_id": 301 + index,
                "album_id": 3,
            },
        )

    with patch(f"{_PATCH}.get_album_tracklist", return_value=[]):
        candidates = find_album_merge_scan(tracks, albums).candidates

    assert all(item.apple_id != "LONG_EP_COLORS" for item in candidates)


def test_excludes_compilation_as_merge_target(tmp_path: Path) -> None:
    tracks, albums = _stores(tmp_path)
    albums.put(
        3,
        {
            "id": 3,
            "title": "Colors (Single)",
            "artist": "Halsey",
            "total_tracks": 1,
            "_tracklist": [{"id": 301, "title": "Colors", "isrc": "US-COMPILATION"}],
        },
    )
    albums.put(
        4,
        {
            "id": 4,
            "title": "Summer Hits",
            "artist": "Various Artists",
            "total_tracks": 20,
            "_tracklist": [{"id": 401, "title": "Colors", "isrc": "US-COMPILATION"}],
        },
    )
    tracks.add(
        "COMPILATION_SOURCE",
        {
            "title": "Colors",
            "artist": "Halsey",
            "album": "Colors (Single)",
            "isrc": "US-COMPILATION",
            "deezer_id": 301,
            "album_id": 3,
        },
    )
    for index in range(2):
        tracks.add(
            f"COMPILATION_TARGET_{index}",
            {
                "title": f"Hit {index}",
                "artist": "Various Artists",
                "album": "Summer Hits",
                "isrc": f"US-HIT-{index}",
                "deezer_id": 402 + index,
                "album_id": 4,
            },
        )

    scan = find_album_merge_scan(tracks, albums)

    assert all(item.apple_id != "COMPILATION_SOURCE" for item in scan.candidates)


def test_lists_unanchored_exact_edition_as_manual_choice(tmp_path: Path) -> None:
    tracks, albums = _stores(tmp_path)
    albums.put(
        3,
        {
            "id": 3,
            "title": "Colors (Single)",
            "artist": "Halsey",
            "total_tracks": 1,
            "_tracklist": [{"id": 301, "title": "Colors", "isrc": "US-REVIEW"}],
        },
    )
    albums.put(
        4,
        {
            "id": 4,
            "title": "Badlands (Deluxe Edition)",
            "artist": "Halsey",
            "total_tracks": 20,
            "_tracklist": [{"id": 401, "title": "Colors", "isrc": "US-REVIEW"}],
        },
    )
    tracks.add(
        "REVIEW_SOURCE",
        {
            "title": "Colors",
            "artist": "Halsey",
            "album": "Colors (Single)",
            "isrc": "US-REVIEW",
            "deezer_id": 301,
            "album_id": 3,
        },
    )
    tracks.add(
        "REVIEW_TARGET",
        {
            "title": "Castle",
            "artist": "Halsey",
            "album": "Badlands (Deluxe Edition)",
            "isrc": "US-CASTLE-REVIEW",
            "deezer_id": 402,
            "album_id": 4,
        },
    )

    scan = find_album_merge_scan(tracks, albums)

    assert [item.apple_id for item in scan.verified if item.apple_id == "REVIEW_SOURCE"] == []
    assert [item.apple_id for item in scan.review] == ["REVIEW_SOURCE"]


def test_excludes_unanchored_exact_match_between_unrelated_large_albums(tmp_path: Path) -> None:
    tracks, albums = _stores(tmp_path)
    albums.put(
        3,
        {
            "id": 3,
            "title": "Another Album",
            "artist": "Halsey",
            "total_tracks": 22,
            "_tracklist": [{"id": 301, "title": "Colors", "isrc": "US-UNRELATED"}],
        },
    )
    albums.put(
        4,
        {
            "id": 4,
            "title": "Badlands (Deluxe Edition)",
            "artist": "Halsey",
            "total_tracks": 20,
            "_tracklist": [{"id": 401, "title": "Colors", "isrc": "US-UNRELATED"}],
        },
    )
    tracks.add(
        "UNRELATED_SOURCE",
        {
            "title": "Colors",
            "artist": "Halsey",
            "album": "Another Album",
            "isrc": "US-UNRELATED",
            "deezer_id": 301,
            "album_id": 3,
        },
    )
    tracks.add(
        "UNRELATED_TARGET",
        {
            "title": "Castle",
            "artist": "Halsey",
            "album": "Badlands (Deluxe Edition)",
            "isrc": "US-CASTLE-UNRELATED",
            "deezer_id": 402,
            "album_id": 4,
        },
    )

    scan = find_album_merge_scan(tracks, albums)

    assert all(item.apple_id != "UNRELATED_SOURCE" for item in scan.review)


def test_lists_related_editions_without_a_merge_action(tmp_path: Path) -> None:
    tracks, albums = _stores(tmp_path)
    albums.put(
        3,
        {
            "id": 3,
            "title": "Soundtrack",
            "artist": "Halsey",
            "total_tracks": 10,
            "_tracklist": [{"id": 301, "title": "Track A", "isrc": "US-RELATED-A"}],
        },
    )
    albums.put(
        4,
        {
            "id": 4,
            "title": "Soundtrack (Deluxe Edition)",
            "artist": "Halsey",
            "total_tracks": 15,
            "_tracklist": [{"id": 401, "title": "Track B", "isrc": "US-RELATED-B"}],
        },
    )
    tracks.add(
        "RELATED_STANDARD",
        {
            "title": "Track A",
            "artist": "Halsey",
            "album": "Soundtrack",
            "isrc": "US-RELATED-A",
            "deezer_id": 301,
            "album_id": 3,
        },
    )
    tracks.add(
        "RELATED_DELUXE",
        {
            "title": "Track B",
            "artist": "Halsey",
            "album": "Soundtrack (Deluxe Edition)",
            "isrc": "US-RELATED-B",
            "deezer_id": 401,
            "album_id": 4,
        },
    )

    scan = find_album_merge_scan(tracks, albums)

    assert len(scan.related_editions) == 1
    assert scan.related_editions[0].source_album == "Soundtrack"
    assert scan.related_editions[0].target_album == "Soundtrack (Deluxe Edition)"


def test_does_not_offer_merge_when_target_already_has_same_recording(tmp_path: Path) -> None:
    tracks, albums = _stores(tmp_path)
    tracks.add(
        "COLORS_ALBUM",
        {
            "title": "Colors",
            "artist": "Halsey",
            "album": "Badlands",
            "isrc": "US-COLORS",
            "deezer_id": 203,
            "album_id": 2,
        },
    )

    assert find_album_merge_scan(tracks, albums).candidates == []


@patch(f"{_PATCH}.change_album_edition", return_value=ModifyResult(success=True))
def test_apply_merges_each_selected_candidate(mock_change, tmp_path: Path) -> None:
    tracks, albums = _stores(tmp_path)
    candidate = AlbumMergeCandidate(
        apple_id="SINGLE",
        title="Colors",
        artist="Halsey",
        isrc="US-COLORS",
        deezer_id=101,
        source_album_id=1,
        source_album="Colors (Single)",
        target_album_id=2,
        target_album="Badlands",
        target_artist="Halsey",
        target_local=2,
        target_total=3,
    )

    result = merge_album_candidates([candidate], _paths(tmp_path), tracks, albums)

    assert result.merged == 1
    assert result.failed == 0
    assert mock_change.call_args.args[1] == 2
    track = mock_change.call_args.args[0][0]
    assert track.apple_id == "SINGLE"
    assert track.isrc == "US-COLORS"
