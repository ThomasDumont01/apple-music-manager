"""Tests for services/discovery_store.py — discovery state (.data/discovery.json)."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from music_manager.core.config import Paths
from music_manager.services.discovery_store import (
    DEFAULT_SETTINGS,
    POOL_TTL_DAYS,
    DiscoveryStore,
)

NOW = datetime(2026, 12, 25, tzinfo=UTC)
_A1 = "1111111111111111"
_A2 = "2222222222222222"


@pytest.fixture
def store(tmp_path: Path) -> DiscoveryStore:
    return DiscoveryStore(str(tmp_path / "discovery.json"))


def test_paths_discovery_path(tmp_path: Path) -> None:
    assert Paths(str(tmp_path)).discovery_path == str(tmp_path / ".data" / "discovery.json")


def test_empty_store_defaults(store: DiscoveryStore) -> None:
    assert store.active() == {}
    assert store.playlist_id() == ""
    assert store.banned_artists() == set()
    assert store.settings() == DEFAULT_SETTINGS
    assert store.history_status("X") is None
    assert store.artist_id("muse") is None
    assert store.pool("Rock", NOW) is None


def test_active_defensive_copies_and_uppercase(store: DiscoveryStore) -> None:
    store.add_active(_A1.lower(), {"isrc": "frabc1234567", "genre": "Rock"})
    snapshot = store.active()
    snapshot[_A1]["genre"] = "MUTATED"
    snapshot["X"] = {}
    assert store.active()[_A1]["genre"] == "Rock"
    assert store.active()[_A1]["isrc"] == "FRABC1234567"
    assert store.is_active(_A1.lower())
    store.remove_active(_A1)
    assert store.active() == {}
    store.remove_active("NOPE")  # no-op


def test_history_isrc_upper_and_deezer_index(store: DiscoveryStore) -> None:
    store.add_history("usum71916175", "removed", {"deezer_id": 42, "artist_key": "muse"}, NOW)
    assert store.history_status("USUM71916175") == "removed"
    assert store.history_status("usum71916175") == "removed"
    assert 42 in store.history_deezer_ids()
    with pytest.raises(ValueError):
        store.add_history("X", "bogus", {}, NOW)
    with pytest.raises(ValueError):
        store.add_history("", "removed", {}, NOW)


def test_history_never_downgrades_adopted(store: DiscoveryStore) -> None:
    store.add_history("ISRC00000001", "adopted", {}, NOW)
    store.add_history("ISRC00000001", "removed", {}, NOW)
    assert store.history_status("ISRC00000001") == "adopted"


def test_artist_banned_after_two_removals(store: DiscoveryStore) -> None:
    assert store.record_removal("muse") is False
    assert "muse" not in store.banned_artists()
    assert store.record_removal("muse") is True
    assert "muse" in store.banned_artists()
    assert store.record_removal("") is False  # empty key never banned


def test_pool_ttl(store: DiscoveryStore) -> None:
    store.set_pool("Rock", [{"deezer_id": 1}], NOW)
    assert store.pool("Rock", NOW + timedelta(days=POOL_TTL_DAYS - 1)) == [{"deezer_id": 1}]
    assert store.pool("Rock", NOW + timedelta(days=POOL_TTL_DAYS + 1)) is None
    assert store.pool_age_days("Rock", NOW + timedelta(days=2)) == pytest.approx(2.0)
    copy = store.pool("Rock", NOW)
    assert copy is not None
    copy.append({"deezer_id": 2})
    assert len(store.pool("Rock", NOW) or []) == 1


def test_artist_ids_cache_includes_zero(store: DiscoveryStore) -> None:
    store.set_artist_id("muse", 27)
    store.set_artist_id("unknown", 0)
    assert store.artist_id("muse") == 27
    assert store.artist_id("unknown") == 0  # known-unknown: no new lookup


def test_settings_validation(store: DiscoveryStore) -> None:
    store.update_settings({"size": 5, "max_imports_per_run": 3, "junk": 1})
    assert store.settings() == {**DEFAULT_SETTINGS, "size": 5, "max_imports_per_run": 3}
    with pytest.raises(ValueError):
        store.update_settings({"size": 0})
    with pytest.raises(ValueError):
        store.update_settings({"max_imports_per_run": "ten"})
    with pytest.raises(ValueError):
        store.update_settings({"size": 500})
    assert "per_genre" not in store.update_settings({"per_genre": 5})  # old key: ignored


def test_playlist_id_validated_and_persisted(tmp_path: Path) -> None:
    path = tmp_path / "discovery.json"
    store = DiscoveryStore(str(path))
    store.set_playlist_id("aaaaaaaaaaaaaaaa")
    assert store.playlist_id() == "AAAAAAAAAAAAAAAA"
    with pytest.raises(ValueError):
        store.set_playlist_id("Découverte")
    store.save()
    assert DiscoveryStore(str(path)).playlist_id() == "AAAAAAAAAAAAAAAA"


def test_tampered_playlist_id_ignored(tmp_path: Path) -> None:
    path = tmp_path / "discovery.json"
    path.write_text(json.dumps({"playlist_id": 'x" & do shell script "rm'}))
    assert DiscoveryStore(str(path)).playlist_id() == ""


def test_save_roundtrip_and_dirty(tmp_path: Path) -> None:
    path = tmp_path / "discovery.json"
    store = DiscoveryStore(str(path))
    store.save()
    assert not path.exists()  # nothing changed → no write
    store.add_active(_A1, {"isrc": "FRABC1234567"})
    store.add_history("FRABC1234567", "adopted", {}, NOW)
    store.record_removal("muse")
    store.set_last_run({"imported": 1})
    store.save()
    reloaded = DiscoveryStore(str(path))
    assert reloaded.is_active(_A1)
    assert reloaded.history_status("FRABC1234567") == "adopted"
    assert reloaded.last_run() == {"imported": 1}
    assert json.loads(path.read_text())["version"] == 1


def test_corrupt_or_wrong_shapes_load_as_empty(tmp_path: Path) -> None:
    path = tmp_path / "discovery.json"
    path.write_text(json.dumps({"active": "nope", "history": [1], "banned_artists": "x"}))
    store = DiscoveryStore(str(path))
    assert store.active() == {}
    assert store.banned_artists() == set()
    assert store.history_status("X") is None


def test_artist_fans_cache_roundtrip(tmp_path) -> None:
    path = str(tmp_path / "discovery.json")
    store = DiscoveryStore(path)
    assert store.artist_fans(27) is None
    store.set_artist_fans(27, 825279)
    store.set_artist_fans(0, 5)  # invalid id ignored
    store.set_artist_fans(-1, 5)
    store.save()
    reloaded = DiscoveryStore(path)
    assert reloaded.artist_fans(27) == 825279
    assert reloaded.artist_fans(0) is None


def test_default_size_thirty_and_thirty_imports_per_run(tmp_path) -> None:
    store = DiscoveryStore(str(tmp_path / "discovery.json"))
    assert store.settings() == {"size": 30, "max_imports_per_run": 30}


def test_rekey_apple_id_moves_active_and_history_and_saves(tmp_path: Path) -> None:
    path = str(tmp_path / "discovery.json")
    store = DiscoveryStore(path)
    store.add_active("aaaa00000000aaaa", {"isrc": "fr1", "artist_key": "zaz"})
    store.add_history("FR2", "adopted", {"apple_id": "AAAA00000000AAAA"}, datetime.now(UTC))
    store.save()

    assert store.rekey_apple_id("AAAA00000000AAAA", "bbbb00000000bbbb") is True

    reloaded = DiscoveryStore(path)  # saved
    assert reloaded.active() == {"BBBB00000000BBBB": {"isrc": "FR1", "artist_key": "zaz"}}
    assert reloaded.history_apple_ids() == {"BBBB00000000BBBB"}


def test_rekey_apple_id_unknown_or_same_is_a_no_op(tmp_path: Path) -> None:
    path = tmp_path / "discovery.json"
    store = DiscoveryStore(str(path))
    assert store.rekey_apple_id("AAAA00000000AAAA", "BBBB00000000BBBB") is False
    assert store.rekey_apple_id("", "BBBB00000000BBBB") is False
    store.add_active("AAAA00000000AAAA", {"isrc": "FR1"})
    assert store.rekey_apple_id("AAAA00000000AAAA", "aaaa00000000aaaa") is False
    assert store.is_active("AAAA00000000AAAA")
    assert not path.exists()  # nothing moved → nothing written
