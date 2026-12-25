"""Tests for pipeline/discovery.py — classification, candidates, plan, guarded apply."""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from music_manager.core.config import Paths
from music_manager.core.models import LibraryEntry, Track
from music_manager.core.profile import ArtistProfile, GenreProfile, build_profile
from music_manager.pipeline import discovery
from music_manager.pipeline.discovery import (
    DiscoveryContext,
    DiscoveryPlan,
    PlannedTrack,
    allocate_size,
    apply_plan,
    classify_active,
    collect_candidates,
    diversify,
    filter_candidates,
    interleave,
    plan_refresh,
    record_imported,
    refresh,
    replay_pending_trash,
    trim_removals,
)
from music_manager.services.albums import Albums
from music_manager.services.apple import UserPlaylist
from music_manager.services.discovery_store import DiscoveryStore
from music_manager.services.tracks import Tracks

NOW = datetime(2026, 12, 25, 12, 0, tzinfo=UTC)
PL_DISC = "AAAA00000000AAAA"  # our "Découverte" playlist
OTHER_PL = "BBBB00000000BBBB"
D1 = "D100000000000001"  # discovery track on trial
D2 = "D200000000000002"
_APPLE = "music_manager.services.apple"
_DZ = "music_manager.services.deezer_discovery"


# ── Fixtures ────────────────────────────────────────────────────────────────


def _played(days_ago: float) -> str:
    return (NOW - timedelta(days=days_ago)).strftime("%Y-%m-%d %H:%M:%S +0000")


@pytest.fixture(autouse=True)
def _no_fan_lookups():
    """Seed fan counts are a Deezer GET: never real in unit tests."""
    with patch(f"{_DZ}.artist_fans", return_value=0):
        yield


@pytest.fixture
def env(tmp_path: Path):
    root = tmp_path / "music"
    (root / ".data").mkdir(parents=True)
    paths = Paths(str(root))
    media = tmp_path / "Media"
    media.mkdir()
    tracks = Tracks(paths.tracks_path)
    # A listened Rock library: 12 tracks, artist Muse (deezer artist 705).
    for index in range(12):
        tracks.add(
            f"{index:016X}",
            {
                "title": f"Song {index}",
                "artist": "Muse",
                "genre": "Rock",
                "isrc": f"GBAAA{index:07d}",
                "deezer_id": 5000 + index,
                "artist_id": 705,
                "play_count": 10 + index,
                "last_played": _played(3),
                "origin": "imported",
            },
        )
    tracks.save()
    store = DiscoveryStore(paths.discovery_path)
    return paths, tracks, Albums(paths.albums_path), store, media


def _add_trial(
    env,
    apple_id: str,
    *,
    origin: str = "discovery",
    isrc: str = "FRZZZ0000001",
    artist_key: str = "radiohead",
    file_name: str = "t.m4a",
) -> str:
    _paths, tracks, _albums, store, media = env
    file_path = media / file_name
    file_path.write_bytes(b"audio")
    tracks.add(
        apple_id,
        {
            "title": "Trial",
            "artist": "Radiohead",
            "genre": "Rock",
            "isrc": isrc,
            "origin": origin,
            "file_path": str(file_path),
        },
    )
    store.add_active(
        apple_id,
        {
            "isrc": isrc,
            "deezer_id": 77,
            "genre": "Rock",
            "artist_key": artist_key,
            "title": "Trial",
            "artist": "Radiohead",
        },
    )
    store.set_playlist_id(PL_DISC)
    return str(file_path)


def _ctx(
    env, *, favorites=frozenset(), playlists=None, library=None, trusted=True, catalog=None
) -> DiscoveryContext:
    _paths, tracks, albums, store, _media = env
    if playlists is None:
        playlists = [UserPlaylist(PL_DISC, "Découverte", "", list(store.active()))]
    if library is None:
        library = {
            apple_id: LibraryEntry(
                apple_id=apple_id,
                title="",
                artist="",
                album="",
                file_path=str(entry.get("file_path") or ""),
            )
            for apple_id, entry in tracks.all().items()
        }
    return DiscoveryContext(
        tracks_store=tracks,
        albums_store=albums,
        store=store,
        library=library,
        favorites=None if favorites is None else set(favorites),
        playlists=playlists,
        profile=build_profile(tracks.all(), NOW),
        catalog=catalog,
        now=NOW,
        skip_index={},
        library_trusted=trusted,
        should_cancel=lambda: False,
    )


def _top(artist_id: int, name: str, start: int, count: int = 5, album_base: int = 0) -> dict:
    return {
        "data": [
            {
                "id": start + offset,
                "title": f"{name} hit {offset}",
                "duration": 200,
                "rank": 1000 - offset,
                "artist": {"id": artist_id, "name": name},
                "album": {"id": album_base + start + offset, "title": f"{name} LP {offset}"},
            }
            for offset in range(count)
        ]
    }


def _fake_resolve(genre: str = "Rock"):
    def _resolve(deezer_id: int, _albums, **_kwargs) -> Track:
        return Track(
            isrc=f"usx{deezer_id:09d}",
            title=f"T{deezer_id}",
            artist="Neighbor",
            album=f"LP{deezer_id}",
            genre=genre,
            deezer_id=deezer_id,
        )

    return _resolve


# ── classify_active ─────────────────────────────────────────────────────────


def test_classify_liked_playlist_vanished_removable() -> None:
    active = {name: {"isrc": name, "genre": "Rock"} for name in ("LIKED", "PL", "GONE", "REJ")}
    tracks = {name: {"origin": "discovery"} for name in ("LIKED", "PL", "REJ")}
    result = classify_active(active, tracks, {"LIKED"}, {"PL"}, True, now=NOW)
    assert [item["apple_id"] for item in result.adopted] == ["LIKED", "PL"]
    assert [item["apple_id"] for item in result.vanished] == ["GONE"]
    assert [item["apple_id"] for item in result.removable] == ["REJ"]


def test_classify_unknown_favorites_or_playlists_never_removable() -> None:
    active = {"REJ": {"isrc": "X"}}
    tracks = {"REJ": {"origin": "discovery"}}
    assert classify_active(active, tracks, None, set(), True, now=NOW).undecided
    assert classify_active(active, tracks, set(), None, True, now=NOW).undecided
    assert not classify_active(active, tracks, None, None, True, now=NOW).removable


def test_classify_untrusted_scan_keeps_missing_tracks_undecided() -> None:
    result = classify_active({"GONE": {"isrc": "X"}}, {}, set(), set(), False, now=NOW)
    assert result.vanished == [] and len(result.undecided) == 1


def test_classify_non_discovery_origin_is_adopted_not_removed() -> None:
    result = classify_active({"A": {}}, {"A": {"origin": "imported"}}, set(), set(), True, now=NOW)
    assert result.removable == [] and result.adopted[0]["why"] == "origin"


def test_classify_empty() -> None:
    result = classify_active({}, {}, set(), set(), True, now=NOW)
    assert not (result.adopted or result.removable or result.vanished or result.undecided)


# ── filter_candidates / diversify ───────────────────────────────────────────


def _cand(deezer_id: int, artist: str = "Neighbor", album: int = 0, **extra) -> dict:
    base = {
        "deezer_id": deezer_id,
        "title": f"Song {deezer_id}",
        "artist": artist,
        "artist_key": artist.lower(),
        "album_id": album or deezer_id,
        "album_title": f"Album {deezer_id}",
        "duration": 200,
        "weight": 1.0,
        "rank": 1,
        "source": "related",
    }
    base.update(extra)
    return base


def test_filter_drops_owned_history_banned_versions_durations(env) -> None:
    _paths, tracks, _albums, _store, _media = env
    pool = [
        _cand(1),
        _cand(5000),  # owned deezer id
        _cand(2),  # in history
        _cand(3, artist="Banned"),
        _cand(4, title="Song 4 (Live at Wembley)"),
        _cand(6, title="Track - Remix"),
        _cand(7, album_title="Greatest Hits"),
        _cand(8, duration=60),
        _cand(9, duration=700),
        _cand(10, title="Song 3", artist="Muse"),  # owned by title+artist
        _cand(11, title="Live Forever"),  # "live" in the title itself is fine
        _cand(1),  # duplicate id
        _cand(12, album_title="Live at Pompeii"),
        _cand(13, title="Karaoke Night [Karaoke Version]"),
    ]
    kept = filter_candidates(
        pool,
        tracks_store=tracks,
        owned_deezer_ids={5000},
        history_deezer_ids={2},
        banned={"banned"},
    )
    assert [item["deezer_id"] for item in kept] == [1, 11]


def test_filter_orders_by_weight() -> None:
    tracks = MagicMock(get_by_title_artist=lambda *_a: None)
    pool = [_cand(1, weight=0.5), _cand(2, weight=3.0), _cand(3, weight=1.0)]
    kept = filter_candidates(
        pool, tracks_store=tracks, owned_deezer_ids=set(), history_deezer_ids=set(), banned=set()
    )
    assert [item["deezer_id"] for item in kept] == [2, 3, 1]


def test_diversify_caps_artist_album_seed_and_spreads() -> None:
    candidates = [
        _cand(1, artist="A"),
        _cand(2, artist="A"),
        _cand(3, artist="A"),  # 3rd A dropped
        _cand(4, artist="B", album=99),
        _cand(5, artist="C", album=99),  # same album
        _cand(6, artist="S", source="seed"),
        _cand(7, artist="T", source="seed"),
        _cand(8, artist="U", source="seed"),
        _cand(9, artist="D"),
        _cand(10, artist="E"),
    ]
    picked = diversify(
        candidates, 15, max_per_artist=2, max_seed=2, artist_counts={}
    )  # 10 slots → max 2 seed tracks
    ids = [item["deezer_id"] for item in picked]
    assert 3 not in ids and 5 not in ids and 8 not in ids
    assert sum(1 for item in picked if item["source"] == "seed") == 2
    keys = [item["artist_key"] for item in picked]
    assert all(left != right for left, right in zip(keys, keys[1:], strict=False))


def test_diversify_empty_and_zero() -> None:
    assert diversify([], 5, max_per_artist=2, max_seed=1, artist_counts={}) == []
    assert diversify([_cand(1)], 0, max_per_artist=2, max_seed=1, artist_counts={}) == []


# ── plan_refresh ────────────────────────────────────────────────────────────


def _deezer_patches(related_payload=None):
    related = related_payload or {
        "data": [
            {"id": 900, "name": "Radiohead"},
            {"id": 901, "name": "Placebo"},
            {"id": 705, "name": "Muse"},
        ]
    }
    tops = {
        705: _top(705, "Muse", 5000),
        900: _top(900, "Radiohead", 100),
        901: _top(901, "Placebo", 200),
    }
    return (
        patch(f"{_DZ}.artist_related", side_effect=lambda artist_id, limit: related["data"]),
        patch(f"{_DZ}.artist_top", side_effect=lambda artist_id, limit: tops[artist_id]["data"]),
        patch(f"{_DZ}.artist_id_for_track", return_value=705),
    )


def test_plan_picks_related_artists_with_matching_album_genre(env) -> None:
    rel, top, aid = _deezer_patches()
    with (
        rel,
        top,
        aid,
        patch.object(discovery, "resolve_by_id", side_effect=_fake_resolve()),
        patch(f"{_APPLE}.user_playlist_named_exists", return_value=False),
    ):
        plan = plan_refresh(_ctx(env), size=12, max_imports=15)
    assert plan.eligible_genres == ["Rock"]
    assert len(plan.to_import) == 4  # 2 neighbours × 2 (size 12 → ≤ 2 per artist)
    assert all(item.genre == "Rock" for item in plan.to_import)
    assert all(item.artist_key in {"radiohead", "placebo"} for item in plan.to_import)
    assert all(item.isrc == item.isrc.upper() for item in plan.to_import)
    assert len({item.isrc for item in plan.to_import}) == 4
    assert all(item.reason == {"kind": "related", "seeds": ["Muse"]} for item in plan.to_import)


def test_plan_rejects_album_genre_mismatch(env) -> None:
    rel, top, aid = _deezer_patches()
    with (
        rel,
        top,
        aid,
        patch.object(discovery, "resolve_by_id", side_effect=_fake_resolve("Pop")),
        patch(f"{_APPLE}.user_playlist_named_exists", return_value=False),
    ):
        plan = plan_refresh(_ctx(env), size=4, max_imports=15)
    assert plan.to_import == []


def test_plan_never_reproposes_history_or_owned_isrc(env) -> None:
    _paths, tracks, _albums, store, _media = env
    store.add_history("USX000000100", "removed", {"deezer_id": 100}, NOW)
    store.add_history("USX000000101", "adopted", {}, NOW)  # ISRC only
    tracks.add("00000000000000EE", {"isrc": "USX000000102", "title": "x", "artist": "y"})
    rel, top, aid = _deezer_patches()
    with (
        rel,
        top,
        aid,
        patch.object(discovery, "resolve_by_id", side_effect=_fake_resolve()),
        patch(f"{_APPLE}.user_playlist_named_exists", return_value=False),
    ):
        plan = plan_refresh(_ctx(env), size=10, max_imports=15)
    isrcs = {item.isrc for item in plan.to_import}
    assert not isrcs & {"USX000000100", "USX000000101", "USX000000102"}


def test_plan_uses_cached_pool_and_artist_ids(env) -> None:
    rel, top, aid = _deezer_patches()
    with (
        rel as mock_rel,
        top,
        aid as mock_aid,
        patch.object(discovery, "resolve_by_id", side_effect=_fake_resolve()),
        patch(f"{_APPLE}.user_playlist_named_exists", return_value=False),
    ):
        plan_refresh(_ctx(env), size=2, max_imports=15)
        calls = mock_rel.call_count
        plan_refresh(_ctx(env), size=2, max_imports=15)
        assert mock_rel.call_count == calls  # pool reused, no new related call
    mock_aid.assert_not_called()  # artist_id already known from tracks.json


def test_plan_budget_round_robin_and_cap(env) -> None:
    rel, top, aid = _deezer_patches()
    with (
        rel,
        top,
        aid,
        patch.object(discovery, "resolve_by_id", side_effect=_fake_resolve()),
        patch(f"{_APPLE}.user_playlist_named_exists", return_value=False),
    ):
        plan = plan_refresh(_ctx(env), size=12, max_imports=3)
    assert len(plan.to_import) == 3


def test_plan_unknown_genre_in_catalog_skipped(env) -> None:
    with patch(f"{_APPLE}.user_playlist_named_exists", return_value=False):
        plan = plan_refresh(_ctx(env, catalog={"Pop": 132}), size=4, max_imports=15)
    assert plan.eligible_genres == []


def test_plan_has_no_side_effects(env) -> None:
    """Dry run: plan touches neither Apple Music nor any file."""
    paths, _tracks, _albums, _store, _media = env
    _add_trial(env, D1)
    before = Path(paths.tracks_path).read_text()
    rel, top, aid = _deezer_patches()
    mutating = [
        "delete_tracks",
        "trash_file",
        "rebuild_playlist_by_id",
        "create_user_playlist",
    ]
    patches = [patch(f"{_APPLE}.{name}") for name in mutating]
    mocks = [patcher.start() for patcher in patches]
    try:
        with rel, top, aid, patch.object(discovery, "resolve_by_id", side_effect=_fake_resolve()):
            plan = plan_refresh(_ctx(env), size=3, max_imports=3)
    finally:
        for patcher in patches:
            patcher.stop()
    assert plan.to_remove  # it WOULD remove D1 …
    for mock in mocks:
        mock.assert_not_called()  # … but did nothing
    assert Path(paths.tracks_path).read_text() == before
    assert not Path(paths.discovery_path).exists()


# ── apply_plan: security of deletions ───────────────────────────────────────


def _apply(
    env,
    plan: DiscoveryPlan,
    *,
    favorites=frozenset(),
    playlists=None,
    ctx=None,
    alive_after=frozenset(),
    media_root=None,
    imports=None,
    overrides=None,
):
    context = ctx or _ctx(env)
    fresh_playlists = (
        playlists if playlists is not None else [UserPlaylist(PL_DISC, "Découverte", "", [D1, D2])]
    )
    mocks = {
        "get_favorited_ids": patch(
            f"{_APPLE}.get_favorited_ids",
            return_value=None if favorites is None else set(favorites),
        ),
        "list_user_playlists": patch(
            f"{_APPLE}.list_user_playlists", return_value=fresh_playlists
        ),
        "delete_tracks": patch(f"{_APPLE}.delete_tracks", return_value=1),
        "apple_ids_exist_checked": patch(
            f"{_APPLE}.apple_ids_exist_checked", return_value=(True, set(alive_after))
        ),
        "media_folder_path": patch(
            f"{_APPLE}.media_folder_path", return_value=str(media_root or env[4])
        ),
        "trash_file": patch(f"{_APPLE}.trash_file", return_value=True),
        "track_location": patch(f"{_APPLE}.track_location", return_value=None),
        "user_playlist_named_exists": patch(
            f"{_APPLE}.user_playlist_named_exists", return_value=False
        ),
        "create_user_playlist": patch(
            f"{_APPLE}.create_user_playlist", return_value="EEEE00000000EEEE"
        ),
        "rebuild_playlist_by_id": patch(f"{_APPLE}.rebuild_playlist_by_id", return_value=0),
    }
    for name, kwargs in (overrides or {}).items():
        mocks[name] = patch(f"{_APPLE}.{name}", **kwargs)
    started = {name: patcher.start() for name, patcher in mocks.items()}
    try:
        summary = apply_plan(
            plan,
            context,
            # Default: every planned track arrives (so rotation frees its slot).
            import_tracks=imports or (lambda planned: {item.isrc: "9" * 16 for item in planned}),
            should_cancel=lambda: False,
            on_phase=lambda _n: None,
        )
    finally:
        for patcher in mocks.values():
            patcher.stop()
    return summary, started


def _replacement(isrc: str = "USNEW0000001", genre: str = "Rock") -> PlannedTrack:
    return PlannedTrack(
        genre=genre,
        isrc=isrc,
        deezer_id=1,
        title="New",
        artist="Placebo",
        artist_key="placebo",
        album="LP",
        source="related",
    )


def _plan_removing(apple_id: str, *, allowed: bool = True) -> DiscoveryPlan:
    return DiscoveryPlan(
        playlist_id=PL_DISC,
        eligible_genres=["Rock"],
        to_import=[_replacement()],
        to_remove=[
            {
                "apple_id": apple_id,
                "isrc": "FRZZZ0000001",
                "artist_key": "radiohead",
                "genre": "Rock",
            }
        ],
        deletions_allowed=allowed,
    )


def test_apply_removes_rejected_track_and_trashes_file(env) -> None:
    _paths, tracks, _albums, store, media = env
    file_path = _add_trial(env, D1)
    summary, mocks = _apply(env, _plan_removing(D1))
    assert summary["removed"] == 1
    mocks["delete_tracks"].assert_called_once_with([D1])
    mocks["trash_file"].assert_called_once_with(file_path, str(media))
    assert tracks.get_by_apple_id(D1) is None
    assert tracks.get_by_isrc("FRZZZ0000001") is None  # index consistent
    assert not store.is_active(D1)
    assert store.history_status("FRZZZ0000001") == "removed"


def test_security_fresh_favorites_unavailable_aborts_all_deletions(env) -> None:
    _add_trial(env, D1)
    summary, mocks = _apply(env, _plan_removing(D1), favorites=None)
    assert summary["removed"] == 0
    mocks["delete_tracks"].assert_not_called()
    mocks["trash_file"].assert_not_called()
    assert env[3].is_active(D1)


def test_security_fresh_playlists_unavailable_aborts(env) -> None:
    _add_trial(env, D1)
    with patch(f"{_APPLE}.list_user_playlists", return_value=None):
        plan = _plan_removing(D1)
        context = _ctx(env)
        mocks_delete = patch(f"{_APPLE}.delete_tracks").start()
        patch(f"{_APPLE}.get_favorited_ids", return_value=set()).start()
        try:
            removed, _late = discovery._delete_removable(plan, context)
        finally:
            patch.stopall()
    assert removed == 0
    mocks_delete.assert_not_called()


def test_security_liked_since_plan_is_adopted_not_deleted(env) -> None:
    _add_trial(env, D1)
    summary, mocks = _apply(env, _plan_removing(D1), favorites={D1})
    mocks["delete_tracks"].assert_not_called()
    assert summary["adopted"] == 1
    assert env[1].get_by_apple_id(D1)["origin"] == "imported"
    assert env[3].history_status("FRZZZ0000001") == "adopted"


def test_security_added_to_other_playlist_since_plan_not_deleted(env) -> None:
    _add_trial(env, D1)
    playlists = [UserPlaylist(OTHER_PL, "Mes favoris", "", [D1])]
    _summary, mocks = _apply(env, _plan_removing(D1), playlists=playlists)
    mocks["delete_tracks"].assert_not_called()


def test_security_same_name_playlist_other_id_counts_as_other(env) -> None:
    """A user playlist named like ours but with another ID is NOT ours: its tracks are adopted."""
    _add_trial(env, D1)
    playlists = [
        UserPlaylist(PL_DISC, "Découverte", "", [D1]),
        UserPlaylist(OTHER_PL, "Découverte", "", [D1]),
    ]
    _summary, mocks = _apply(env, _plan_removing(D1), playlists=playlists)
    mocks["delete_tracks"].assert_not_called()


def test_security_non_discovery_origin_never_deleted(env) -> None:
    _add_trial(env, D1, origin="imported")
    _summary, mocks = _apply(env, _plan_removing(D1))
    mocks["delete_tracks"].assert_not_called()
    assert env[1].get_by_apple_id(D1) is not None


def test_security_not_active_never_deleted(env) -> None:
    _add_trial(env, D1)
    env[3].remove_active(D1)
    _summary, mocks = _apply(env, _plan_removing(D1))
    mocks["delete_tracks"].assert_not_called()


def test_security_deletions_not_allowed_by_plan(env) -> None:
    _add_trial(env, D1)
    _summary, mocks = _apply(env, _plan_removing(D1, allowed=False))
    mocks["delete_tracks"].assert_not_called()
    mocks["get_favorited_ids"].assert_not_called()


def test_security_baseline_library_track_never_deleted(env) -> None:
    """A user track (baseline) slipped into to_remove is refused by the guards."""
    _summary, mocks = _apply(env, _plan_removing("0000000000000001"))
    mocks["delete_tracks"].assert_not_called()
    assert env[1].get_by_apple_id("0000000000000001") is not None


def test_security_track_still_in_apple_music_not_trashed(env) -> None:
    _add_trial(env, D1)
    summary, mocks = _apply(env, _plan_removing(D1), alive_after={D1})
    mocks["trash_file"].assert_not_called()
    assert summary["removed"] == 0
    assert env[3].is_active(D1)  # retried next time


def test_security_unconfirmed_deletion_trashes_nothing(env) -> None:
    _add_trial(env, D1)
    with patch(f"{_APPLE}.apple_ids_exist_checked", return_value=(False, set())):
        plan = _plan_removing(D1)
        context = _ctx(env)
        patch(f"{_APPLE}.get_favorited_ids", return_value=set()).start()
        patch(f"{_APPLE}.list_user_playlists", return_value=[]).start()
        patch(f"{_APPLE}.delete_tracks", return_value=1).start()
        trash = patch(f"{_APPLE}.trash_file").start()
        try:
            removed, _late = discovery._delete_removable(plan, context)
        finally:
            patch.stopall()
    assert removed == 0
    trash.assert_not_called()


def test_security_location_mismatch_not_trashed(env) -> None:
    """Store path ≠ path the scan reported → never trash (could be another file)."""
    _add_trial(env, D1)
    library = {
        D1: LibraryEntry(
            apple_id=D1, title="", artist="", album="", file_path=str(env[4] / "other.m4a")
        )
    }
    _summary, mocks = _apply(env, _plan_removing(D1), ctx=_ctx(env, library=library))
    mocks["delete_tracks"].assert_called_once()
    mocks["trash_file"].assert_not_called()


def test_security_unknown_media_folder_not_trashed(env) -> None:
    _add_trial(env, D1)
    with patch(f"{_APPLE}.media_folder_path", return_value=None):
        removed = None
        plan = _plan_removing(D1)
        context = _ctx(env)
        patch(f"{_APPLE}.get_favorited_ids", return_value=set()).start()
        patch(f"{_APPLE}.list_user_playlists", return_value=[]).start()
        patch(f"{_APPLE}.delete_tracks", return_value=1).start()
        patch(f"{_APPLE}.apple_ids_exist_checked", return_value=(True, set())).start()
        trash = patch(f"{_APPLE}.trash_file").start()
        try:
            removed, _late = discovery._delete_removable(plan, context)
        finally:
            patch.stopall()
    assert removed == 1
    trash.assert_not_called()


def test_artist_banned_after_two_removals_end_to_end(env) -> None:
    _add_trial(env, D1, isrc="FRZZZ0000001")
    _apply(env, _plan_removing(D1))
    _add_trial(env, D2, isrc="FRZZZ0000002", file_name="t2.m4a")
    plan = _plan_removing(D2)
    plan.to_remove[0]["isrc"] = "FRZZZ0000002"
    _apply(env, plan)
    assert "radiohead" in env[3].banned_artists()


def test_vanished_track_recorded_removed(env) -> None:
    _paths, _tracks, _albums, store, _media = env
    store.add_active(D2, {"isrc": "FRYYY0000001", "artist_key": "placebo", "genre": "Rock"})
    plan = DiscoveryPlan(
        playlist_id=PL_DISC,
        eligible_genres=["Rock"],
        vanished=[{"apple_id": D2, "isrc": "FRYYY0000001", "artist_key": "placebo"}],
    )
    summary, mocks = _apply(env, plan)
    assert summary["vanished"] == 1
    assert store.history_status("FRYYY0000001") == "removed"
    mocks["delete_tracks"].assert_not_called()


def test_blocked_plan_touches_nothing(env) -> None:
    plan = DiscoveryPlan(playlist_id="", eligible_genres=[], blocked_reason="name_collision")
    summary, mocks = _apply(env, plan)
    assert summary["blocked_reason"] == "name_collision"
    for mock in mocks.values():
        mock.assert_not_called()


# ── apply_plan: playlists ───────────────────────────────────────────────────


def test_playlist_rebuilt_by_stored_id_with_active_tracks(env) -> None:
    _add_trial(env, D1)
    plan = DiscoveryPlan(playlist_id=PL_DISC, eligible_genres=["Rock"])
    summary, mocks = _apply(env, plan)
    mocks["rebuild_playlist_by_id"].assert_called_once_with(PL_DISC, [D1], {D1})
    mocks["create_user_playlist"].assert_not_called()
    mocks["user_playlist_named_exists"].assert_not_called()
    assert summary["genre_counts"] == {"Rock": 1}


def test_missing_stored_playlist_recreated(env) -> None:
    _add_trial(env, D1)
    plan = DiscoveryPlan(playlist_id=PL_DISC, eligible_genres=["Rock"])
    _summary, mocks = _apply(env, plan, playlists=[UserPlaylist(OTHER_PL, "Chill", "", [])])
    mocks["create_user_playlist"].assert_called_once_with("Découverte")
    mocks["rebuild_playlist_by_id"].assert_called_once_with("EEEE00000000EEEE", [D1], {D1})
    assert env[3].playlist_id() == "EEEE00000000EEEE"


def test_security_never_creates_next_to_same_name_user_playlist(env) -> None:
    _add_trial(env, D1)
    plan = DiscoveryPlan(playlist_id=PL_DISC, eligible_genres=["Rock"])
    playlists = [UserPlaylist(OTHER_PL, "Découverte", "", [])]  # the user's own
    with patch(f"{_APPLE}.user_playlist_named_exists", return_value=True):
        context = _ctx(env)
        for name, value in {
            "list_user_playlists": playlists,
            "create_user_playlist": "EEEE00000000EEEE",
            "rebuild_playlist_by_id": 1,
        }.items():
            patch(f"{_APPLE}.{name}", return_value=value).start()
        try:
            assert discovery._rebuild_playlist(context) is None
            apple = discovery.apple_service
            apple.create_user_playlist.assert_not_called()  # type: ignore[attr-defined]
            apple.rebuild_playlist_by_id.assert_not_called()  # type: ignore[attr-defined]
        finally:
            patch.stopall()
    assert plan.playlist_id == PL_DISC


def test_plan_name_collision_without_stored_id_blocks(env) -> None:
    with patch(f"{_APPLE}.user_playlist_named_exists", return_value=True):
        plan = plan_refresh(_ctx(env, playlists=[]), size=6, max_imports=30)
    assert plan.blocked_reason == "name_collision"
    assert plan.to_import == [] and plan.to_remove == []


def test_plan_name_check_unanswerable_blocks(env) -> None:
    with patch(f"{_APPLE}.user_playlist_named_exists", return_value=None):
        plan = plan_refresh(_ctx(env, playlists=[]), size=6, max_imports=30)
    assert plan.blocked_reason == "apple_music_unavailable"


def test_imports_go_through_callback_and_rebuild(env) -> None:
    _paths, _tracks, _albums, store, _media = env
    planned = PlannedTrack(
        "Rock", "USX000000100", 100, "T", "Radiohead", "radiohead", "LP", "related"
    )
    plan = DiscoveryPlan(playlist_id=PL_DISC, eligible_genres=["Rock"], to_import=[planned])

    def _imports(items):
        discovery.record_imported(store, items[0], D2, NOW)
        return {"USX000000100": D2}

    summary, mocks = _apply(env, plan, imports=_imports)
    assert summary["imported"] == 1
    assert store.active()[D2]["genre"] == "Rock"
    assert mocks["rebuild_playlist_by_id"].call_args[0][1] == [D2]


# ── refresh (orchestrator) ──────────────────────────────────────────────────


def _refresh(env, *, dry_run: bool, import_side_effect=None):
    paths, tracks, albums, store, _media = env
    status = {"current": 0, "current_title": "", "completed": [], "failed": [], "skipped": []}
    rel, top, aid = _deezer_patches()
    apple_patches = {
        "get_favorited_ids": set(),
        "list_user_playlists": [],
        "user_playlist_named_exists": False,
        "create_user_playlist": PL_DISC,
        "rebuild_playlist_by_id": 2,
        "apple_ids_exist_checked": (True, set()),
        "media_folder_path": None,
        "track_location": None,
    }
    started = {
        name: patch(f"{_APPLE}.{name}", return_value=value).start()
        for name, value in apple_patches.items()
    }
    patch(f"{_DZ}.genre_catalog", return_value={"Rock": 152}).start()
    importer = patch(
        "music_manager.pipeline.importer.import_resolved_track", side_effect=import_side_effect
    ).start()
    try:
        with rel, top, aid, patch.object(discovery, "resolve_by_id", side_effect=_fake_resolve()):
            outcome = refresh(
                paths=paths,
                tracks_store=tracks,
                albums_store=albums,
                store=store,
                library={},
                library_trusted=True,
                now=NOW,
                dry_run=dry_run,
                force=False,
                size=2,
                max_imports=2,
                status=status,
                write_status=lambda _s: None,
                should_cancel=lambda: False,
            )
    finally:
        patch.stopall()
    return outcome, status, started, importer


def test_refresh_dry_run_imports_nothing(env) -> None:
    outcome, status, started, importer = _refresh(env, dry_run=True)
    assert outcome.summary is None
    assert len(outcome.plan.to_import) == 2
    assert status["plan"]["to_import"] == 2
    importer.assert_not_called()
    started["create_user_playlist"].assert_not_called()
    started["rebuild_playlist_by_id"].assert_not_called()
    assert not Path(env[0].discovery_path).exists()


def test_refresh_end_to_end_imports_as_discovery_and_builds_playlist(env) -> None:
    counter = iter(["D300000000000003", "D400000000000004"])

    def _import(track, _paths, tracks, _albums, **_kwargs):
        track.apple_id = next(counter)
        tracks.add(track.apple_id, {**track.to_dict(), "origin": "imported"})
        return None

    outcome, _status, started, _importer = _refresh(env, dry_run=False, import_side_effect=_import)
    _paths, tracks, _albums, store, _media = env
    assert outcome.summary is not None and outcome.summary["imported"] == 2
    assert set(store.active()) == {"D300000000000003", "D400000000000004"}
    for apple_id in store.active():
        assert tracks.get_by_apple_id(apple_id)["origin"] == "discovery"
    started["create_user_playlist"].assert_called_once_with("Découverte")
    assert store.playlist_id() == PL_DISC
    assert store.last_run()["imported"] == 2
    # Persisted (crash safety): a fresh store sees the trial tracks.
    assert set(DiscoveryStore(env[0].discovery_path).active()) == set(store.active())


def test_refresh_permanent_failure_never_retried(env) -> None:
    from music_manager.core.models import PendingTrack  # noqa: PLC0415

    def _fail(track, *_args, **_kwargs):
        return PendingTrack(reason="youtube_failed", detail="youtube_not_found", track=track)

    outcome, _status, _started, _importer = _refresh(env, dry_run=False, import_side_effect=_fail)
    store = env[3]
    assert outcome.new_failures
    for failure in outcome.new_failures:
        assert store.history_status(failure["isrc"]) == "failed"


# ── Relevance (era, popularity, consensus, filters, diversity, reasons) ─────


def test_filter_rejects_seasonal_and_box_sets() -> None:
    """Regression (dry run): "Chanson pour Noël", "Pandora's Box" box set."""
    tracks = MagicMock(get_by_title_artist=lambda *_a: None)
    pool = [
        _cand(1, title="Chanson pour Noël"),
        _cand(2, title="Last Christmas"),
        _cand(3, album_title="Pandora's Box"),
        _cand(4, album_title="Le Coffret 3 CD"),
        _cand(5, album_title="L'intégrale"),
        _cand(6, album_title="The Complete Studio Recordings"),
        _cand(7, album_title="Feliz Navidad Hits"),
        _cand(8, album_title="Weihnachtslieder"),
        _cand(9, album_title="Essentials"),
        _cand(10, title="Pandora's Box"),  # a song title is not a box set
        _cand(11, title="Boxer", album_title="Boxer"),  # word boundary
    ]
    kept = filter_candidates(
        pool, tracks_store=tracks, owned_deezer_ids=set(), history_deezer_ids=set(), banned=set()
    )
    assert sorted(item["deezer_id"] for item in kept) == [10, 11]


def test_filter_ranks_consensus_before_fallback() -> None:
    tracks = MagicMock(get_by_title_artist=lambda *_a: None)
    pool = [_cand(1, weight=9.0, fallback=True), _cand(2, weight=1.0, fallback=False)]
    kept = filter_candidates(
        pool, tracks_store=tracks, owned_deezer_ids=set(), history_deezer_ids=set(), banned=set()
    )
    assert [item["deezer_id"] for item in kept] == [2, 1]


def test_diversify_one_per_artist_in_small_playlists() -> None:
    candidates = [_cand(1, artist="A"), _cand(2, artist="A"), _cand(3, artist="B")]
    assert [
        item["deezer_id"]
        for item in diversify(candidates, 3, max_per_artist=1, max_seed=1, artist_counts={})
    ] == [1, 3]
    assert len(diversify(candidates, 3, max_per_artist=2, max_seed=1, artist_counts={})) == 3


def test_diversify_never_two_seed_tracks_in_a_row() -> None:
    candidates = [
        _cand(1, artist="S1", source="seed"),
        _cand(2, artist="S2", source="seed"),
        _cand(3, artist="N1"),
        _cand(4, artist="N2"),
    ]
    picked = diversify(
        candidates, 4, max_per_artist=2, max_seed=2, artist_counts={}
    )  # 10 slots → 2 seed tracks allowed
    sources = [item["source"] for item in picked]
    assert sources.count("seed") == 2
    assert all(not (a == b == "seed") for a, b in zip(sources, sources[1:], strict=False))


def test_trim_removals_oldest_first_never_shrinks() -> None:
    removable = [
        {"apple_id": "NEW", "genre": "Rock", "added_at": "2026-12-20"},
        {"apple_id": "OLD", "genre": "Rock", "added_at": "2026-11-01"},
        {"apple_id": "MID", "genre": "Rock", "added_at": "2026-12-01"},
        {"apple_id": "J1", "genre": "Jazz", "added_at": "2026-12-01"},
    ]
    to_remove, deferred = trim_removals(removable, 3, ["Rock"])
    # Non-eligible genre first, then oldest; never more than the arrivals.
    assert [item["apple_id"] for item in to_remove] == ["J1", "OLD", "MID"]
    assert [item["apple_id"] for item in deferred] == ["NEW"]
    assert trim_removals(removable[:1], 0, ["Rock"]) == ([], removable[:1])
    assert trim_removals([], 3, ["Rock"]) == ([], [])


def test_plan_without_replacement_keeps_trial_tracks(env) -> None:
    """Budget/pool exhausted → nothing to replace → no trial track leaves."""
    _add_trial(env, D1)
    with (
        patch(f"{_DZ}.artist_related", return_value=[]),
        patch(f"{_DZ}.artist_top", return_value=[]),
        patch(f"{_DZ}.artist_fans", return_value=0),
        patch(f"{_APPLE}.user_playlist_named_exists", return_value=False),
    ):
        plan = plan_refresh(_ctx(env), size=6, max_imports=30)
    assert plan.to_remove == []
    assert [item["apple_id"] for item in plan.deferred] == [D1]


def test_security_failed_import_removes_nothing(env) -> None:
    """Replacement planned but import failed → the trial track stays (no shrink)."""
    file_path = _add_trial(env, D1)
    summary, mocks = _apply(env, _plan_removing(D1), imports=lambda _planned: {})
    mocks["delete_tracks"].assert_not_called()
    assert summary["removed"] == 0
    assert summary["kept_for_rotation"] == 1
    assert env[3].is_active(D1)
    assert Path(file_path).exists()


def _genre_with_seeds(count: int) -> GenreProfile:
    artists = [
        ArtistProfile(
            key=f"seed {index}", name=f"Seed {index}", score=10.0 - index, artist_id=100 + index
        )
        for index in range(count)
    ]
    return GenreProfile(name="Rock", artists=artists)


def _related_map(mapping: dict[int, list[tuple[int, str, int]]]):
    def _related(artist_id, limit):
        return [
            {"id": nid, "name": name, "nb_fan": fans}
            for nid, name, fans in mapping.get(artist_id, [])
        ]

    return _related


def test_collect_consensus_required_from_four_seeds(env) -> None:
    store = env[3]
    mapping = {
        100: [(1, "Both", 1000), (2, "Lonely", 1000)],
        101: [(1, "Both", 1000)],
        102: [],
        103: [],
    }
    with (
        patch(f"{_DZ}.artist_related", side_effect=_related_map(mapping)),
        patch(
            f"{_DZ}.artist_top",
            side_effect=lambda aid, limit: _top(aid, f"A{aid}", aid * 10, 1)["data"],
        ),
        patch(f"{_DZ}.artist_fans", return_value=1000),
    ):
        pool = collect_candidates(_genre_with_seeds(4), store, set(), set())
    related = {item["artist_id"]: item for item in pool if item["source"] == "related"}
    assert related[1]["fallback"] is False
    assert related[1]["seeds"] == ["Seed 0", "Seed 1"]
    assert related[2]["fallback"] is True
    assert related[2]["weight"] < related[1]["weight"]
    seed_items = [item for item in pool if item["source"] == "seed"]
    assert seed_items and all(
        item["seeds"] == [f"Seed {item['artist_id'] - 100}"] for item in seed_items
    )


def test_collect_single_seed_neighbours_fine_below_four_seeds(env) -> None:
    mapping = {100: [(2, "Lonely", 1000)], 101: [], 102: []}
    with (
        patch(f"{_DZ}.artist_related", side_effect=_related_map(mapping)),
        patch(
            f"{_DZ}.artist_top",
            side_effect=lambda aid, limit: _top(aid, f"A{aid}", aid * 10, 1)["data"],
        ),
        patch(f"{_DZ}.artist_fans", return_value=1000),
    ):
        pool = collect_candidates(_genre_with_seeds(3), env[3], set(), set())
    assert [item["fallback"] for item in pool if item["source"] == "related"] == [False]


def test_collect_drops_neighbours_out_of_popularity_band(env) -> None:
    store = env[3]
    mapping = {
        100: [
            (1, "Obscure", 10),
            (2, "Megastar", 50_000_000),
            (3, "Peer", 80_000),
            (4, "Unknown", 0),
        ]
    }
    with (
        patch(f"{_DZ}.artist_related", side_effect=_related_map(mapping)),
        patch(
            f"{_DZ}.artist_top",
            side_effect=lambda aid, limit: _top(aid, f"A{aid}", aid * 10, 1)["data"],
        ),
        patch(f"{_DZ}.artist_fans", return_value=100_000) as mock_fans,
    ):
        pool = collect_candidates(_genre_with_seeds(1), store, set(), set())
        collect_candidates(_genre_with_seeds(1), store, set(), set())
    kept = {item["artist_id"] for item in pool if item["source"] == "related"}
    assert kept == {3, 4}
    assert mock_fans.call_count == 1  # seed fans cached in the store
    assert store.artist_fans(3) == 80_000


def _era_env(env) -> None:
    """Make the Rock library a 2010s one."""
    tracks = env[1]
    for index, apple_id in enumerate(list(tracks.all())):
        year = 2010 + index % 10
        tracks.update(apple_id, {"year": str(year), "isrc": f"GBAAA{year % 100:02d}{index:05d}"})


def _resolve_with_dates(dates: dict[int, str], albums: dict[int, str] | None = None):
    def _resolve(deezer_id: int, _albums, **_kwargs) -> Track:
        return Track(
            isrc=f"usaaa15{deezer_id:05d}",
            title=f"T{deezer_id}",
            artist="Neighbor",
            album=(albums or {}).get(deezer_id, f"LP{deezer_id}"),
            genre="Rock",
            deezer_id=deezer_id,
            release_date=dates.get(deezer_id, "2015-01-01"),
        )

    return _resolve


def test_plan_rejects_tracks_far_from_user_era(env) -> None:
    """Regression (dry run): Pop → 1950s chanson for a 2010s listener."""
    _era_env(env)
    rel, top, aid = _deezer_patches()
    old = {deezer_id: "1958-01-01" for deezer_id in range(100, 105)}  # all Radiohead "1958"
    with (
        rel,
        top,
        aid,
        patch(f"{_DZ}.artist_fans", return_value=0),
        patch.object(discovery, "resolve_by_id", side_effect=_resolve_with_dates(old)),
        patch(f"{_APPLE}.user_playlist_named_exists", return_value=False),
    ):
        plan = plan_refresh(_ctx(env), size=6, max_imports=30)
    assert plan.to_import
    assert all(item.artist_key == "placebo" for item in plan.to_import)
    assert all(item.year == 2015 for item in plan.to_import)


def test_plan_prefers_original_album_over_deluxe(env) -> None:
    rel, top, aid = _deezer_patches()
    albums = {deezer_id: "OK Computer (Deluxe Remastered)" for deezer_id in range(100, 105)}
    albums[7777] = "OK Computer"
    editions = [
        {"deezer_id": 6666, "album": "OK Computer OKNOTOK 1997 2017 (Remastered)"},
        {"deezer_id": 7777, "album": "OK Computer", "album_artist": "Radiohead"},
    ]
    with (
        rel,
        top,
        aid,
        patch(f"{_DZ}.artist_fans", return_value=0),
        patch.object(discovery, "resolve_by_id", side_effect=_resolve_with_dates({}, albums)),
        patch.object(discovery, "search_editions", return_value=editions) as mock_editions,
        patch(f"{_APPLE}.user_playlist_named_exists", return_value=False),
    ):
        plan = plan_refresh(_ctx(env), size=6, max_imports=30)
    radiohead = [item for item in plan.to_import if item.artist_key == "radiohead"]
    assert radiohead and radiohead[0].album == "OK Computer"
    assert mock_editions.called
    assert all("Deluxe" not in item.album for item in plan.to_import)


def test_deluxe_kept_when_no_original_exists(env) -> None:
    rel, top, aid = _deezer_patches()
    albums = {deezer_id: "Only Deluxe (Deluxe Edition)" for deezer_id in range(100, 105)}
    with (
        rel,
        top,
        aid,
        patch(f"{_DZ}.artist_fans", return_value=0),
        patch.object(discovery, "resolve_by_id", side_effect=_resolve_with_dates({}, albums)),
        patch.object(discovery, "search_editions", return_value=[]),
        patch(f"{_APPLE}.user_playlist_named_exists", return_value=False),
    ):
        plan = plan_refresh(_ctx(env), size=6, max_imports=30)
    assert any(item.album == "Only Deluxe (Deluxe Edition)" for item in plan.to_import)


def test_reason_in_dry_run_summary_and_stored_on_import(env) -> None:
    store = env[3]
    planned = PlannedTrack(
        genre="Rock",
        isrc="USX000000001",
        deezer_id=1,
        title="T",
        artist="Placebo",
        artist_key="placebo",
        album="LP",
        source="related",
        reason={"kind": "related", "seeds": ["Muse", "Radiohead"]},
        year=2001,
    )
    summary = DiscoveryPlan(
        playlist_id="", eligible_genres=["Rock"], to_import=[planned]
    ).summary()
    assert summary["to_import"][0]["reason"] == {"kind": "related", "seeds": ["Muse", "Radiohead"]}
    assert summary["to_import"][0]["year"] == 2001
    record_imported(store, planned, "ABCDEF0123456789", NOW)
    reloaded = DiscoveryStore(env[0].discovery_path)
    assert reloaded.active()["ABCDEF0123456789"]["reason"]["seeds"] == ["Muse", "Radiohead"]


def test_filter_rejects_french_christmas_titles_and_gold_compilations() -> None:
    """Regression (dry run 2): Dalida "Vive le vent", Bécaud "20 chansons d'or"."""
    tracks = MagicMock(get_by_title_artist=lambda *_a: None)
    pool = [
        _cand(1, title="Vive le vent"),
        _cand(2, title="Petit Papa Noël"),
        _cand(3, title="Jingle Bells"),
        _cand(4, album_title="20 chansons d'or"),
        _cand(5, album_title="Ses plus belles chansons"),
        _cand(7, album_title="Ses Grands Succès"),
        _cand(6, title="Le vent nous portera"),
    ]
    kept = filter_candidates(
        pool, tracks_store=tracks, owned_deezer_ids=set(), history_deezer_ids=set(), banned=set()
    )
    assert [item["deezer_id"] for item in kept] == [6]


def test_collect_drops_neighbour_tracks_credited_to_seed_or_owned_artist(env) -> None:
    """Regression (dry run 2): Junkie XL's top track credited to seed Hans Zimmer."""
    mapping = {100: [(1, "Junkie XL", 0)]}

    def _tops(artist_id, limit):
        data = _top(artist_id, "Junkie XL", 10, 3)["data"]
        data[0]["artist"] = {"id": 100, "name": "Seed 0"}  # seed
        data[1]["artist"] = {"id": 55, "name": "Owned Star"}  # owned elsewhere
        return data

    with (
        patch(f"{_DZ}.artist_related", side_effect=_related_map(mapping)),
        patch(f"{_DZ}.artist_top", side_effect=_tops),
    ):
        pool = collect_candidates(_genre_with_seeds(1), env[3], {"owned star"}, set())
    related = [item for item in pool if item["source"] == "related"]
    assert [item["artist_key"] for item in related] == ["junkie xl"]


def test_plan_rejects_resolved_remix_title(env) -> None:
    """Regression (dry run 2): "Moves Like Jagger (Remix)" — title only known once resolved."""
    rel, top, aid = _deezer_patches()

    def _resolve(deezer_id: int, _albums, **_kwargs) -> Track:
        return Track(
            isrc=f"usx{deezer_id:09d}",
            title=f"T{deezer_id} (Remix)" if deezer_id < 200 else f"T{deezer_id}",
            artist="Neighbor",
            album=f"LP{deezer_id}",
            genre="Rock",
            deezer_id=deezer_id,
        )

    with (
        rel,
        top,
        aid,
        patch.object(discovery, "resolve_by_id", side_effect=_resolve),
        patch(f"{_APPLE}.user_playlist_named_exists", return_value=False),
    ):
        plan = plan_refresh(_ctx(env), size=6, max_imports=30)
    assert plan.to_import
    assert all("Remix" not in item.title for item in plan.to_import)


def test_plan_survives_deezer_outage_during_resolution(env) -> None:
    from music_manager.services.resolver import DeezerUnavailableError  # noqa: PLC0415

    rel, top, aid = _deezer_patches()
    with (
        rel,
        top,
        aid,
        patch.object(discovery, "resolve_by_id", side_effect=DeezerUnavailableError("down")),
        patch(f"{_APPLE}.user_playlist_named_exists", return_value=False),
    ):
        plan = plan_refresh(_ctx(env), size=6, max_imports=30)
    assert plan.to_import == []


# ── Single playlist: size split, interleave, global caps, missing playlist ──


def test_allocate_size_largest_remainder_and_min_one() -> None:
    assert allocate_size({"Pop": 6.0, "Rock": 3.0, "Jazz": 1.0}, 30) == {
        "Pop": 17,
        "Rock": 9,
        "Jazz": 4,
    }
    assert sum(allocate_size({"A": 1.0, "B": 1.0, "C": 1.0}, 10).values()) == 10
    assert allocate_size({"Pop": 9.0, "Rock": 0.1}, 2) == {"Pop": 1, "Rock": 1}  # min 1
    assert allocate_size({"Pop": 9.0, "Rock": 5.0, "Jazz": 1.0}, 2) == {
        "Pop": 1,
        "Rock": 1,
        "Jazz": 0,
    }
    assert allocate_size({}, 30) == {}
    assert allocate_size({"Pop": 1.0}, 0) == {"Pop": 0}
    assert allocate_size({"Pop": 0.0, "Rock": 0.0}, 4) == {"Pop": 2, "Rock": 2}


def _planned(genre: str, artist: str, source: str = "related") -> PlannedTrack:
    return PlannedTrack(
        genre=genre,
        isrc=f"X{genre}{artist}",
        deezer_id=1,
        title="t",
        artist=artist,
        artist_key=artist,
        album="a",
        source=source,
    )


def test_interleave_weighted_round_robin_no_adjacent_artist_or_seed() -> None:
    by_genre = {
        "Pop": [
            _planned("Pop", "a"),
            _planned("Pop", "b"),
            _planned("Pop", "c", "seed"),
            _planned("Pop", "d"),
        ],
        "Rock": [_planned("Rock", "e", "seed"), _planned("Rock", "f")],
        "Jazz": [],
    }
    ordered = interleave(by_genre)
    assert len(ordered) == 6
    genres = [item.genre for item in ordered]
    assert genres.count("Pop") == 4 and genres.count("Rock") == 2
    assert "Rock" in genres[:3]  # interleaved, not appended
    for left, right in zip(ordered, ordered[1:], strict=False):
        assert left.artist_key != right.artist_key
        assert not (left.source == right.source == "seed")
    assert interleave({}) == []


def test_global_artist_cap_counts_tracks_already_on_trial() -> None:
    candidates = [_cand(1, artist="A"), _cand(2, artist="B")]
    picked = diversify(candidates, 2, max_per_artist=1, max_seed=0, artist_counts={"a": 1})
    assert [item["deezer_id"] for item in picked] == [2]


def test_plan_size_split_over_genres(env) -> None:
    rel, top, aid = _deezer_patches()
    with (
        rel,
        top,
        aid,
        patch.object(discovery, "resolve_by_id", side_effect=_fake_resolve()),
        patch(f"{_APPLE}.user_playlist_named_exists", return_value=False),
    ):
        plan = plan_refresh(_ctx(env), size=12, max_imports=30)
    assert plan.genre_slots == {"Rock": 12}
    assert [item.position for item in plan.to_import] == list(range(len(plan.to_import)))


def test_security_missing_stored_playlist_removes_nothing(env) -> None:
    """User deleted "Découverte": can't tell kept from ignored → no deletion, recreate."""
    _add_trial(env, D1)
    rel, top, aid = _deezer_patches()
    with (
        rel,
        top,
        aid,
        patch.object(discovery, "resolve_by_id", side_effect=_fake_resolve()),
        patch(f"{_APPLE}.user_playlist_named_exists", return_value=False),
    ):
        plan = plan_refresh(
            _ctx(env, playlists=[UserPlaylist(OTHER_PL, "Chill", "", [])]),
            size=12,
            max_imports=30,
        )
    assert plan.to_remove == []
    assert [item["apple_id"] for item in plan.undecided] == [D1]
    assert plan.deletions_allowed is False
    assert "playlist_missing" in plan.warnings
    assert plan.blocked_reason == ""


def test_security_recheck_ignores_our_own_playlist(env) -> None:
    """Regression: "Découverte" itself must not count as "another playlist" in the re-check."""
    _add_trial(env, D1)
    playlists = [UserPlaylist(PL_DISC, "Découverte", "", [D1])]
    summary, mocks = _apply(env, _plan_removing(D1), playlists=playlists)
    mocks["delete_tracks"].assert_called_once()
    assert summary["removed"] == 1


# ── Critic fixes: minimum trial, deletion journal, managed rebuild ──────────


def test_classify_unheard_young_track_kept() -> None:
    active = {"NEW": {"added_at": (NOW - timedelta(days=2)).isoformat()}}
    tracks = {"NEW": {"origin": "discovery", "play_count": 0, "skip_count": 0}}
    result = classify_active(active, tracks, set(), set(), True, now=NOW)
    assert result.removable == []
    assert result.undecided[0]["why"] == "trial_too_short"


def test_classify_young_but_heard_or_old_is_removable() -> None:
    young = (NOW - timedelta(days=2)).isoformat()
    old = (NOW - timedelta(days=6)).isoformat()
    active = {
        "HEARD": {"added_at": young},
        "SKIPPED": {"added_at": young},
        "OLD": {"added_at": old},
    }
    tracks = {
        "HEARD": {"origin": "discovery", "play_count": 1},
        "SKIPPED": {"origin": "discovery", "skip_count": 1},
        "OLD": {"origin": "discovery"},
    }
    result = classify_active(active, tracks, set(), set(), True, now=NOW)
    assert sorted(item["apple_id"] for item in result.removable) == ["HEARD", "OLD", "SKIPPED"]


def test_security_crash_after_music_delete_is_replayed(env) -> None:
    """Crash between delete_tracks and our saves: next run trashes + records, once."""
    _paths, tracks, _albums, store, media = env
    file_path = _add_trial(env, D1)
    store.set_pending_trash(
        D1, {"file_path": file_path, "item": {"isrc": "FRZZZ0000001", "artist_key": "radiohead"}}
    )
    tracks.remove(D1)  # the next scan no longer has it
    context = _ctx(env)
    context.library.pop(D1, None)
    with (
        patch(f"{_APPLE}.media_folder_path", return_value=str(media)),
        patch(f"{_APPLE}.trash_file", return_value=True) as trash,
    ):
        assert replay_pending_trash(context) == 1
        assert replay_pending_trash(context) == 0
    trash.assert_called_once_with(file_path, str(media))
    assert store.history_status("FRZZZ0000001") == "removed"
    assert not store.is_active(D1)
    assert store.pending_trash() == {}
    assert DiscoveryStore(env[0].discovery_path).pending_trash() == {}  # saved


def test_security_replay_never_trashes_track_still_in_library(env) -> None:
    _paths, _tracks, _albums, store, media = env
    file_path = _add_trial(env, D1)
    store.set_pending_trash(D1, {"file_path": file_path, "item": {}})
    with patch(f"{_APPLE}.trash_file") as trash:
        assert replay_pending_trash(_ctx(env)) == 0
    trash.assert_not_called()
    assert store.is_active(D1)
    assert store.pending_trash() == {}


def test_security_replay_skips_file_shared_with_another_track(env) -> None:
    _paths, tracks, _albums, store, media = env
    file_path = _add_trial(env, D1)
    store.set_pending_trash(D1, {"file_path": file_path, "item": {}})
    context = _ctx(env)
    context.library.pop(D1, None)
    context.library["0000000000000ABC"] = LibraryEntry(
        apple_id="0000000000000ABC", title="", artist="", album="", file_path=file_path
    )
    with (
        patch(f"{_APPLE}.media_folder_path", return_value=str(media)),
        patch(f"{_APPLE}.trash_file") as trash,
    ):
        replay_pending_trash(context)
    trash.assert_not_called()


def test_journal_written_before_music_delete(env) -> None:
    _add_trial(env, D1)
    journal_at_delete: list[dict] = []

    def _delete(_ids):
        journal_at_delete.append(DiscoveryStore(env[0].discovery_path).pending_trash())
        return 1

    _apply(env, _plan_removing(D1), overrides={"delete_tracks": {"side_effect": _delete}})
    assert D1 in journal_at_delete[0]
    assert env[3].pending_trash() == {}


def test_security_unconfirmed_delete_keeps_journal(env) -> None:
    _add_trial(env, D1)
    _summary, mocks = _apply(
        env,
        _plan_removing(D1),
        overrides={"apple_ids_exist_checked": {"return_value": (False, set())}},
    )
    assert D1 in env[3].pending_trash()
    mocks["trash_file"].assert_not_called()


def test_security_track_still_located_not_trashed(env) -> None:
    file_path = _add_trial(env, D1)
    _summary, mocks = _apply(
        env, _plan_removing(D1), overrides={"track_location": {"return_value": file_path}}
    )
    mocks["trash_file"].assert_not_called()


def test_rebuild_passes_managed_ids_active_and_history(env) -> None:
    _paths, _tracks, _albums, store, _media = env
    _add_trial(env, D1)
    store.add_history("FRYYY0000009", "adopted", {"apple_id": D2}, NOW)
    _summary, mocks = _apply(env, DiscoveryPlan(playlist_id=PL_DISC, eligible_genres=["Rock"]))
    assert mocks["rebuild_playlist_by_id"].call_args[0][2] == {D1, D2}


def test_vanished_after_replay_not_struck_twice(env) -> None:
    _paths, _tracks, _albums, store, _media = env
    store.add_active(D2, {"isrc": "FRYYY0000001", "artist_key": "placebo", "genre": "Rock"})
    item = {"apple_id": D2, "isrc": "FRYYY0000001", "artist_key": "placebo"}
    store.remove_active(D2)  # already settled by the replay
    plan = DiscoveryPlan(playlist_id=PL_DISC, eligible_genres=["Rock"], vanished=[item])
    _apply(env, plan)
    assert "placebo" not in store.banned_artists()
    assert store._data["removals"].get("placebo") is None


def test_original_year_capped_by_isrc_regression_reissue_dates() -> None:
    """Deezer gives the reissue date (Sam Cooke 2008); the ISRC says 1964."""
    from music_manager.core.profile import isrc_reference_year, release_year  # noqa: PLC0415

    assert release_year({"release_date": "2008-01-01", "isrc": "USRC16400001"}, NOW) == 1964
    assert release_year({"release_date": "1999-01-01", "isrc": "FRUM72500001"}, NOW) == 1999
    assert release_year({"isrc": "GBUM71506001"}, NOW) == 2015
    assert isrc_reference_year("bad", NOW) is None
    assert isrc_reference_year("FRUM7XX00001", NOW) is None
    assert isrc_reference_year("USRC12700001", NOW) == 2027


def test_finalize_rejects_short_single_edited_versions(env) -> None:
    rel, top, aid = _deezer_patches()

    def _resolve(deezer_id: int, _albums, **_kwargs) -> Track:
        suffix = {
            100: " (Short Version)",
            101: " (Single Version)",
            102: " (Edited)",
            200: " (Radio Edit)",
        }.get(deezer_id, "")
        return Track(
            isrc=f"usaaa15{deezer_id:05d}",
            title=f"T{deezer_id}{suffix}",
            artist="Neighbor",
            album=f"LP{deezer_id}",
            genre="Rock",
            deezer_id=deezer_id,
        )

    with (
        rel,
        top,
        aid,
        patch.object(discovery, "resolve_by_id", side_effect=_resolve),
        patch(f"{_APPLE}.user_playlist_named_exists", return_value=False),
    ):
        plan = plan_refresh(_ctx(env), size=30, max_imports=30)
    titles = [item.title for item in plan.to_import]
    assert not any(("Short" in t) or ("Single Version" in t) or ("Edited" in t) for t in titles)
    assert any("Radio Edit" in t for t in titles)


def test_rejections_cached_in_pool_not_resolved_again(env) -> None:
    rel, top, aid = _deezer_patches()
    with (
        rel,
        top,
        aid,
        patch.object(discovery, "resolve_by_id", side_effect=_fake_resolve("Pop")) as resolve,
        patch(f"{_APPLE}.user_playlist_named_exists", return_value=False),
    ):
        plan_refresh(_ctx(env), size=6, max_imports=30)
        first = {call.args[0] for call in resolve.call_args_list}
        resolve.reset_mock()
        plan_refresh(_ctx(env), size=6, max_imports=30)
        second = {call.args[0] for call in resolve.call_args_list}
    assert first
    assert not first & second  # genre-mismatch verdicts remembered, never re-resolved


def test_seeds_filed_mostly_elsewhere_are_skipped(env) -> None:
    """Regression (dry run): Basil Poledouris (film composer) as a Pop seed."""
    genre = _genre_with_seeds(2)
    genre.artists[0].main_genre = "Films/Jeux vidéo"
    genre.artists[1].main_genre = "Rock"
    seen: list[int] = []

    def _related(artist_id, limit):
        seen.append(artist_id)
        return []

    with (
        patch(f"{_DZ}.artist_related", side_effect=_related),
        patch(f"{_DZ}.artist_top", return_value=[]),
    ):
        collect_candidates(genre, env[3], set(), set())
    assert seen == [101]


def test_neighbour_far_bigger_than_top_recent_seed_dropped(env) -> None:
    genre = _genre_with_seeds(1)
    genre.artists[0].recent_score = 5.0
    mapping = {100: [(1, "Peer", 150_000), (2, "Big", 400_000)]}
    with (
        patch(f"{_DZ}.artist_related", side_effect=_related_map(mapping)),
        patch(
            f"{_DZ}.artist_top",
            side_effect=lambda aid, limit: _top(aid, f"A{aid}", aid * 10, 1)["data"],
        ),
        patch(f"{_DZ}.artist_fans", return_value=100_000),
    ):
        pool = collect_candidates(genre, env[3], set(), set())
    assert {item["artist_id"] for item in pool if item["source"] == "related"} == {1}


def test_plan_cancelled_between_genres(env) -> None:
    context = _ctx(env)
    context.should_cancel = lambda: True
    with patch(f"{_APPLE}.user_playlist_named_exists", return_value=False):
        plan = plan_refresh(context, size=12, max_imports=30)
    assert plan.to_import == [] and "cancelled" in plan.warnings
    assert plan.to_remove == []  # nothing arrives → nothing leaves


def test_refresh_uses_scan_favorites_and_caches_catalog(env) -> None:
    with patch(f"{_APPLE}.last_scan_favorites", return_value=set()):
        outcome, _status, started, _importer = _refresh(env, dry_run=False)
    started["get_favorited_ids"].assert_not_called()  # nothing to delete → no second call
    assert env[3].genre_catalog(NOW) == {"Rock": 152}
    assert outcome.summary is not None


def test_french_remaster_title_tries_original_edition(env) -> None:
    from music_manager.core.normalize import normalize  # noqa: PLC0415
    from music_manager.pipeline.discovery import _REMASTER_TITLE_RE  # noqa: PLC0415

    assert _REMASTER_TITLE_RE.search(normalize("La plus belle nuit (Remasterisé en 2017)"))
    assert _REMASTER_TITLE_RE.search(normalize("Hush (2014 Remaster)"))
    assert not _REMASTER_TITLE_RE.search(normalize("Master of Puppets"))


# ── Swap (modify) of a track on trial ───────────────────────────────────────


def test_chain_redownload_of_trial_track_is_adopted_not_removed(env, fake_music) -> None:
    """Discovery track → re-download (swap, new apple_id) → refresh.

    Regression: the trial stayed keyed by the old id, the refresh saw it
    vanish → "removed" + artist strike, and the new id was never settled.
    """
    from music_manager.options.modify_track import redownload_audio  # noqa: PLC0415

    paths, tracks, albums, store, media = env
    old_id = fake_music.add_track(title="Trial")
    _add_trial(env, old_id)
    tracks.update(old_id, {"deezer_id": 77, "album_id": 9, "duration": 200, "album": "LP"})
    fake_music.add_playlist("Découverte", [old_id])
    store.save()
    download = media / "dl.m4a"

    def _fake_download(_url, _output_dir):
        download.write_bytes(b"audio")
        return str(download), 200

    with (
        patch("music_manager.pipeline.importer.download_cover", return_value=""),
        patch(
            "music_manager.pipeline.importer.search_by_isrc_detailed",
            return_value=([{"url": "u"}], ""),
        ),
        patch("music_manager.pipeline.importer.download_track", side_effect=_fake_download),
        patch("music_manager.services.tagger.tag_audio_file", return_value=True),
    ):
        result = redownload_audio(old_id, tracks, albums, paths)
    assert result.success is True
    (new_id,) = fake_music.library

    fresh = DiscoveryStore(paths.discovery_path)  # what the next refresh loads
    assert not fresh.is_active(old_id)
    assert fresh.is_active(new_id)
    assert tracks.get_by_apple_id(new_id)["origin"] == "imported"  # type: ignore[index]

    classification = classify_active(fresh.active(), tracks.all(), set(), set(), True, now=NOW)
    assert classification.vanished == []
    assert [item["apple_id"] for item in classification.adopted] == [new_id]

    plan = DiscoveryPlan(
        playlist_id=PL_DISC,
        eligible_genres=["Rock"],
        adopted=classification.adopted,
        vanished=classification.vanished,
    )
    env_fresh = (paths, tracks, albums, fresh, media)
    summary, mocks = _apply(env_fresh, plan)
    assert summary["removed"] == 0
    assert summary["adopted"] == 1
    mocks["delete_tracks"].assert_not_called()
    assert fresh.active() == {}  # settled, not stuck on trial
    assert fresh.history_status("FRZZZ0000001") == "adopted"
    assert fresh.banned_artists() == set()
    assert "radiohead" not in fresh._data["removals"]
