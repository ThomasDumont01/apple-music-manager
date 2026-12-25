"""Tests for pipeline/swap.py — replace a track without losing anything.

Apple Music is a FakeMusic (tests/conftest.py): the real library is never touched.
"""

from pathlib import Path

import pytest

from music_manager.pipeline.swap import (
    ERROR_IMPORT_FAILED,
    ERROR_PLAYLIST_REWRITE_FAILED,
    ERROR_PLAYLISTS_UNREADABLE,
    PLAY_COUNT_OFFSET,
    finish_swap,
    swap_playlist_ids,
    swap_track,
)
from music_manager.services.apple import PlaylistInfo
from music_manager.services.tracks import Tracks

_NEW_ENTRY = {"title": "Été", "artist": "Zaz & Co", "isrc": "FRAB01234567"}


@pytest.fixture()
def store(tmp_path: Path) -> Tracks:
    return Tracks(str(tmp_path / "tracks.json"))


@pytest.fixture()
def disc(tmp_path: Path) -> str:
    return str(tmp_path / "discovery.json")


@pytest.fixture()
def new_file(tmp_path: Path) -> str:
    path = tmp_path / "new.m4a"
    path.write_bytes(b"audio")
    return str(path)


def _old_track(fake_music, store: Tracks, **stats) -> str:
    old_id = fake_music.add_track(title="Été")
    store.add(old_id, {"title": "Été", "artist": "Zaz & Co", "isrc": "frab01234567", **stats})
    return old_id


def _assert_indexes(store: Tracks) -> None:
    for apple_id, entry in store.all().items():
        if entry.get("isrc"):
            assert store.get_by_isrc(entry["isrc"]) is not None, apple_id


# ── swap_track ───────────────────────────────────────────────────────────────


def test_swap_keeps_positions_in_every_playlist(disc, fake_music, store, new_file) -> None:
    old_id = _old_track(fake_music, store)
    other = fake_music.add_track(title="Other")
    fake_music.add_playlist("Mix", [other, old_id, other, old_id])
    fake_music.add_playlist("Mix", [old_id])  # same name, other playlist
    fake_music.add_playlist("Untouched", [other])

    result = swap_track(old_id, new_file, _NEW_ENTRY, store, disc)

    assert result.ok and result.old_deleted
    new_id = result.new_apple_id
    lists = [ids for _, ids in fake_music.playlists.values()]
    assert lists == [[other, new_id, other, new_id], [new_id], [other]]
    assert old_id not in fake_music.library
    assert store.get_by_apple_id(old_id) is None
    assert store.get_by_apple_id(new_id)["apple_id"] == new_id  # type: ignore[index]
    assert store.get_by_isrc("FRAB01234567")["apple_id"] == new_id  # type: ignore[index]
    _assert_indexes(store)


def test_swap_carries_likes_and_plays(disc, fake_music, store, new_file) -> None:
    old_id = _old_track(
        fake_music,
        store,
        loved=True,
        play_count=7,
        skip_count=2,
        last_played="2024-05-01 10:00:00 +0000",
        added_date="2020-01-01",
    )

    result = swap_track(old_id, new_file, _NEW_ENTRY, store, disc)

    entry = store.get_by_apple_id(result.new_apple_id)
    assert entry is not None
    assert entry["loved"] is True
    assert entry["play_count"] == 7
    assert entry[PLAY_COUNT_OFFSET] == 7
    assert entry["skip_count"] == 2
    assert entry["skip_count_offset"] == 2  # sync adds it to Music's fresh count
    assert entry["last_played"] == "2024-05-01 10:00:00 +0000"
    assert entry["added_date"] == "2020-01-01"
    assert result.new_apple_id in fake_music.favorited


def test_swap_twice_never_double_counts_plays(disc, fake_music, store, new_file) -> None:
    """Store play_count already includes the previous offset."""
    old_id = _old_track(fake_music, store, play_count=10, **{PLAY_COUNT_OFFSET: 7})

    result = swap_track(old_id, new_file, _NEW_ENTRY, store, disc)

    entry = store.get_by_apple_id(result.new_apple_id)
    assert entry is not None
    assert entry["play_count"] == 10
    assert entry[PLAY_COUNT_OFFSET] == 10


def test_swap_unliked_track_does_not_like_new(disc, fake_music, store, new_file) -> None:
    old_id = _old_track(fake_music, store, loved=False, play_count=0)
    result = swap_track(old_id, new_file, _NEW_ENTRY, store, disc)
    assert fake_music.favorited == set()
    assert PLAY_COUNT_OFFSET not in store.get_by_apple_id(result.new_apple_id)  # type: ignore[operator]


def test_swap_like_write_failure_still_swaps(disc, fake_music, store, new_file) -> None:
    """Like can't be written to Apple Music → logged, the swap itself succeeds."""
    old_id = _old_track(fake_music, store, loved=True)
    fake_music.fail.add("set_favorited")
    result = swap_track(old_id, new_file, _NEW_ENTRY, store, disc)
    assert result.ok
    assert store.get_by_apple_id(result.new_apple_id)["loved"] is True  # type: ignore[index]


def test_swap_playlists_unreadable_touches_nothing(disc, fake_music, store, new_file) -> None:
    old_id = _old_track(fake_music, store)
    fake_music.fail.add("read_playlists")

    result = swap_track(old_id, new_file, _NEW_ENTRY, store, disc)

    assert result.error == ERROR_PLAYLISTS_UNREADABLE
    assert not result.ok
    assert "import_file" not in fake_music.calls
    assert list(fake_music.library) == [old_id]
    assert list(store.all()) == [old_id]


def test_swap_import_failure_keeps_old(disc, fake_music, store, new_file) -> None:
    old_id = _old_track(fake_music, store)
    fake_music.add_playlist("Mix", [old_id])
    fake_music.fail.add("import_file")

    result = swap_track(old_id, new_file, _NEW_ENTRY, store, disc)

    assert result.error == ERROR_IMPORT_FAILED
    assert fake_music.playlist("Mix") == [old_id]
    assert list(store.all()) == [old_id]


def test_swap_second_playlist_failure_restores_first_and_rolls_back(
    disc, fake_music, store, new_file
) -> None:
    """Security: playlist 2 can't be rewritten → playlist 1 restored, new import deleted."""
    old_id = _old_track(fake_music, store)
    fake_music.add_playlist("A", [old_id])
    pid_b = fake_music.add_playlist("B", [old_id])
    real_rebuild = fake_music.rebuild_playlist_by_pid
    attempts: list[str] = []

    def _fail_b(playlist_pid: str, apple_ids: list[str]) -> bool:
        attempts.append(playlist_pid)
        return False if playlist_pid == pid_b else real_rebuild(playlist_pid, apple_ids)

    playlists = fake_music.read_playlists()
    store_before = dict(store.all())
    import music_manager.pipeline.swap as swap_module  # noqa: PLC0415

    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setattr(swap_module, "rebuild_playlist_by_pid", _fail_b)
        monkeypatch.setattr(swap_module, "read_playlists", fake_music.read_playlists)
        new_id = fake_music.import_file(new_file, exclude_ids=set())
        store.add(new_id, dict(_NEW_ENTRY))
        result = finish_swap(old_id, new_id, playlists, store, disc)

    assert result.error == ERROR_PLAYLIST_REWRITE_FAILED
    assert fake_music.playlist("A") == [old_id]
    assert fake_music.playlist("B") == [old_id]
    assert list(fake_music.library) == [old_id]  # no duplicate left
    assert store.all() == store_before
    assert playlists[0].track_ids == [old_id]  # caller's snapshot untouched


def test_swap_restore_failure_keeps_new_track(disc, fake_music, store, new_file) -> None:
    """Security: a playlist stuck on the new id → the new track is NOT deleted."""
    old_id = _old_track(fake_music, store)
    fake_music.add_playlist("A", [old_id])
    pid_b = fake_music.add_playlist("B", [old_id])
    real_rebuild = fake_music.rebuild_playlist_by_pid
    calls = {"A": 0}

    def _stuck(playlist_pid: str, apple_ids: list[str]) -> bool:
        if playlist_pid == pid_b:
            return False
        calls["A"] += 1
        return real_rebuild(playlist_pid, apple_ids) if calls["A"] == 1 else False

    import music_manager.pipeline.swap as swap_module  # noqa: PLC0415

    playlists = fake_music.read_playlists()
    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setattr(swap_module, "rebuild_playlist_by_pid", _stuck)
        new_id = fake_music.import_file(new_file, exclude_ids=set())
        store.add(new_id, dict(_NEW_ENTRY))
        result = finish_swap(old_id, new_id, playlists, store, disc)

    assert not result.ok
    assert new_id in fake_music.library  # still referenced by playlist A
    assert old_id in fake_music.library
    assert store.get_by_apple_id(new_id) is not None
    assert store.get_by_apple_id(old_id) is not None


def test_swap_old_delete_refused_keeps_both(disc, fake_music, store, new_file) -> None:
    old_id = _old_track(fake_music, store)
    fake_music.fail.add("delete_tracks_detailed")

    result = swap_track(old_id, new_file, _NEW_ENTRY, store, disc)

    assert result.ok and not result.old_deleted
    assert store.get_by_apple_id(old_id) is not None
    assert store.get_by_apple_id(result.new_apple_id) is not None


def test_swap_same_id_is_a_no_op(disc, fake_music, store) -> None:
    old_id = _old_track(fake_music, store)
    result = finish_swap(old_id, old_id, [], store, disc)
    assert result.ok and not result.old_deleted
    assert old_id in fake_music.library
    assert "delete_tracks_detailed" not in fake_music.calls


def test_finish_swap_updates_snapshot_for_next_swap(disc, fake_music, store, tmp_path) -> None:
    """Several swaps on one playlist read: each sees the previous one's result."""
    first = _old_track(fake_music, store)
    second = fake_music.add_track(title="B")
    store.add(second, {"title": "B", "artist": "X"})
    fake_music.add_playlist("Album", [first, second])
    playlists = fake_music.read_playlists()

    new_first = fake_music.import_file("/a", exclude_ids=set())
    store.add(new_first, {"title": "Été"})
    assert finish_swap(first, new_first, playlists, store, disc).ok
    new_second = fake_music.import_file("/b", exclude_ids=set())
    store.add(new_second, {"title": "B"})
    assert finish_swap(second, new_second, playlists, store, disc).ok

    assert fake_music.playlist("Album") == [new_first, new_second]


# ── swap_playlist_ids ────────────────────────────────────────────────────────


def test_swap_playlist_ids_no_affected_playlist_is_true(fake_music) -> None:
    playlists = [PlaylistInfo("F000000000000001", "X", "", ["AAAAAAAAAAAAAAA1"])]
    assert swap_playlist_ids(playlists, "BBBBBBBBBBBBBBB1", "CCCCCCCCCCCCCCC1") is True
    assert "rebuild_playlist_by_pid" not in fake_music.calls


def test_swap_of_trial_track_follows_discovery(disc, fake_music, store, new_file) -> None:
    """Swapped Découverte track: trial record follows the new id, origin "imported"."""
    from music_manager.services.discovery_store import DiscoveryStore  # noqa: PLC0415

    old_id = _old_track(fake_music, store, origin="discovery")
    trial = DiscoveryStore(disc)
    trial.add_active(old_id, {"isrc": "FRAB01234567", "artist_key": "zaz"})
    trial.save()

    result = swap_track(old_id, new_file, {**_NEW_ENTRY, "origin": "discovery"}, store, disc)

    assert result.ok
    reloaded = DiscoveryStore(disc)
    assert list(reloaded.active()) == [result.new_apple_id]
    assert store.get_by_apple_id(result.new_apple_id)["origin"] == "imported"  # type: ignore[index]


def test_failed_swap_leaves_discovery_untouched(disc, fake_music, store, new_file) -> None:
    from music_manager.services.discovery_store import DiscoveryStore  # noqa: PLC0415

    old_id = _old_track(fake_music, store, origin="discovery")
    fake_music.add_playlist("Découverte", [old_id])
    trial = DiscoveryStore(disc)
    trial.add_active(old_id, {"isrc": "FRAB01234567"})
    trial.save()
    fake_music.fail.add("rebuild_playlist_by_pid")

    assert not swap_track(old_id, new_file, _NEW_ENTRY, store, disc).ok
    assert list(DiscoveryStore(disc).active()) == [old_id]
