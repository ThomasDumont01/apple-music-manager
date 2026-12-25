"""Tests for services/deezer_discovery.py — thin wrappers over resolver.deezer_get."""

import json
from pathlib import Path
from unittest.mock import patch

import pytest

from music_manager.services import deezer_discovery
from music_manager.services.deezer_discovery import (
    artist_id_for_track,
    artist_related,
    artist_top,
    genre_catalog,
)

_DATA = Path(__file__).parent / "data"
_GET = "music_manager.services.deezer_discovery.deezer_get"


def _load(name: str) -> dict:
    return json.loads((_DATA / name).read_text(encoding="utf-8"))


def test_artist_related_parses_fixture() -> None:
    with patch(_GET, return_value=_load("deezer_artist_related.json")) as mock_get:
        related = artist_related(27, limit=3)
    mock_get.assert_called_once_with("/artist/27/related?limit=3")
    assert [artist["id"] for artist in related] == [6404, 2049, 76]
    assert related[0]["name"] == "Justice"


def test_artist_top_parses_fixture() -> None:
    with patch(_GET, return_value=_load("deezer_artist_top.json")) as mock_get:
        top = artist_top(27, limit=3)
    mock_get.assert_called_once_with("/artist/27/top?limit=3")
    assert len(top) == 3
    assert top[0]["album"]["id"] == 6575789


@pytest.mark.parametrize("payload", [None, {}, {"error": {"code": 800}}, {"data": "bad"}])
def test_wrappers_return_empty_on_bad_payload(payload) -> None:
    with patch(_GET, return_value=payload):
        assert artist_related(27, limit=5) == []
        assert artist_top(27, limit=5) == []
        assert artist_id_for_track(42) == 0


def test_invalid_ids_never_call_deezer() -> None:
    with patch(_GET) as mock_get:
        assert artist_related(0, limit=5) == []
        assert artist_top(-1, limit=5) == []
        assert artist_id_for_track(0) == 0
    mock_get.assert_not_called()


def test_artist_id_for_track() -> None:
    with patch(_GET, return_value={"id": 42, "artist": {"id": 27, "name": "Daft Punk"}}):
        assert artist_id_for_track(42) == 27
    with patch(_GET, return_value={"id": 42, "artist": {"id": "x"}}):
        assert artist_id_for_track(42) == 0


def test_list_items_filters_non_dicts() -> None:
    with patch(_GET, return_value={"data": [{"id": 1}, "junk", None, {"id": 2}]}):
        assert [item["id"] for item in artist_related(5, limit=5)] == [1, 2]


def test_genre_catalog() -> None:
    payload = {
        "data": [
            {"id": 0, "name": "Tous"},
            {"id": 152, "name": "Rock"},
            {"id": 173, "name": "Films/Jeux vidéo"},
        ]
    }
    with patch(_GET, return_value=payload):
        assert genre_catalog() == {"Rock": 152, "Films/Jeux vidéo": 173}
    with patch(_GET, return_value=None):
        assert genre_catalog() is None


def test_module_uses_resolver_deezer_get() -> None:
    """All calls go through the resolver (cache, rate limit, circuit breaker)."""
    from music_manager.services import resolver  # noqa: PLC0415

    assert deezer_discovery.deezer_get is resolver.deezer_get


@pytest.mark.integration
def test_real_deezer_artist_related() -> None:
    """Real Deezer: /artist/27/related answers with related artists."""
    related = artist_related(27, limit=5)
    assert related
    assert all(isinstance(artist.get("id"), int) for artist in related)


def test_artist_fans_reads_nb_fan() -> None:
    with patch(_GET, return_value={"id": 27, "nb_fan": 4200000}) as mock_get:
        assert deezer_discovery.artist_fans(27) == 4200000
    mock_get.assert_called_once_with("/artist/27")


@pytest.mark.parametrize("payload", [None, {}, {"error": {}}, {"nb_fan": "x"}, {"nb_fan": -3}])
def test_artist_fans_zero_on_bad_payload(payload) -> None:
    with patch(_GET, return_value=payload):
        assert deezer_discovery.artist_fans(27) == 0


def test_artist_fans_invalid_id_never_calls() -> None:
    with patch(_GET) as mock_get:
        assert deezer_discovery.artist_fans(0) == 0
    mock_get.assert_not_called()
