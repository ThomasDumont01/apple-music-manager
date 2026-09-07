"""Ranking and safety tests for the edition pickers."""

from unittest.mock import patch

from music_manager.services.resolver import (
    is_unwanted_collection_album,
    search_album_editions,
    search_editions,
)


def test_track_editions_filter_other_artists_and_demote_compilations() -> None:
    """A cover must not look like an edition; 80s collections come last."""
    payload = {
        "data": [
            {
                "id": 1,
                "title": "Song",
                "isrc": "USAAA0000001",
                "artist": {"name": "Artist"},
                "album": {"id": 10, "title": "80s Hits"},
            },
            {
                "id": 2,
                "title": "Song",
                "isrc": "USAAA0000002",
                "artist": {"name": "Artist"},
                "album": {"id": 20, "title": "Artist Album"},
            },
            {
                "id": 3,
                "title": "Song",
                "isrc": "USAAA0000003",
                "artist": {"name": "Cover Band"},
                "album": {"id": 30, "title": "Covers"},
            },
        ]
    }
    with patch("music_manager.services.resolver.deezer_get", return_value=payload):
        results = search_editions("Song", "Artist")

    assert [item["deezer_id"] for item in results] == [2, 1]


def test_collection_classifier_rejects_greatest_songs() -> None:
    assert is_unwanted_collection_album("The 50 Greatest Songs", "Artist")
    assert is_unwanted_collection_album("Collections", "Artist")


def test_album_editions_reject_various_artists() -> None:
    """A compilation sharing an album title cannot replace an artist album."""
    payload = {
        "data": [
            {
                "id": 1,
                "title": "Album",
                "artist": {"name": "Artist"},
                "nb_tracks": 10,
            },
            {
                "id": 2,
                "title": "Album",
                "artist": {"name": "Various Artists"},
                "nb_tracks": 35,
            },
        ]
    }

    def fake_get(endpoint: str):
        if endpoint.startswith("/search/album"):
            return payload
        if endpoint == "/album/1":
            return {"release_date": "2001-01-01"}
        return None

    with patch("music_manager.services.resolver.deezer_get", side_effect=fake_get):
        results = search_album_editions("Album", "Artist")

    assert [item["album_id"] for item in results] == [1]
