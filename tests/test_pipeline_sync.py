"""Tests for pipeline/sync.py — library ↔ tracks store synchronisation."""

from pathlib import Path

from music_manager.core.models import LibraryEntry
from music_manager.pipeline.sync import SyncResult, sync_library
from music_manager.services.albums import Albums
from music_manager.services.tracks import Tracks


def _entry(apple_id: str, **fields) -> LibraryEntry:
    base = {"title": "Song", "artist": "Art", "album": "Al"}
    base.update(fields)
    return LibraryEntry(apple_id=apple_id, **base)


def _assert_indexes_consistent(tracks: Tracks) -> None:
    for apple_id, entry in tracks.all().items():
        isrc = str(entry.get("isrc") or "")
        if isrc:
            found = tracks.get_by_isrc(isrc)
            assert found is not None and found is entry, apple_id


def test_adds_new_tracks_as_baseline_with_stats(tmp_path: Path) -> None:
    tracks = Tracks(str(tmp_path / "t.json"))
    library = {"AP1": _entry("AP1", isrc="usab12345678", play_count=3, skip_count=2)}

    result = sync_library(library, tracks, None, persist=True, loved_known=True)

    assert result == SyncResult(added=1, removed=0)
    entry = tracks.get_by_apple_id("AP1")
    assert entry is not None
    assert entry["origin"] == "baseline"
    assert entry["status"] is None
    assert entry["skip_count"] == 2
    assert tracks.get_by_isrc("USAB12345678") is entry  # mixed-case ISRC indexed
    _assert_indexes_consistent(tracks)


def test_removes_tracks_missing_from_library(tmp_path: Path) -> None:
    tracks = Tracks(str(tmp_path / "t.json"))
    tracks.add("GONE", {"title": "Gone", "artist": "A", "isrc": "XX0000000001"})

    result = sync_library({"KEPT": _entry("KEPT")}, tracks, None, persist=True, loved_known=True)

    assert result.removed == 1
    assert result.removed_ids == ["GONE"]
    assert tracks.get_by_isrc("XX0000000001") is None
    assert list(tracks.all()) == ["KEPT"]


def test_updates_stats_including_skip_count_without_touching_enrichment(
    tmp_path: Path,
) -> None:
    tracks = Tracks(str(tmp_path / "t.json"))
    tracks.add(
        "AP1",
        {"title": "Song", "artist": "Art", "isrc": "X1", "deezer_id": 9, "skip_count": 0},
    )
    library = {
        "AP1": _entry(
            "AP1",
            loved=True,
            play_count=17,
            skip_count=6,
            last_played="2026-09-06 09:41:56 +0000",
            file_path="/new/x.m4a",
        )
    }

    sync_library(library, tracks, None, persist=True, loved_known=True)

    entry = tracks.all()["AP1"]
    assert entry["skip_count"] == 6
    assert entry["loved"] is True
    assert entry["play_count"] == 17
    assert entry["file_path"] == "/new/x.m4a"
    assert entry["deezer_id"] == 9
    assert (tmp_path / "t.json").exists()  # saved


def test_empty_file_path_never_overwrites(tmp_path: Path) -> None:
    tracks = Tracks(str(tmp_path / "t.json"))
    tracks.add("AP1", {"title": "Song", "artist": "Art", "file_path": "/keep.m4a"})
    sync_library(
        {"AP1": _entry("AP1", file_path="")}, tracks, None, persist=True, loved_known=True
    )
    assert tracks.all()["AP1"]["file_path"] == "/keep.m4a"


def test_cleans_orphan_albums(tmp_path: Path) -> None:
    tracks = Tracks(str(tmp_path / "t.json"))
    tracks.add("AP1", {"title": "Song", "artist": "Art", "album_id": 10})
    albums = Albums(str(tmp_path / "a.json"))
    albums.put(10, {"title": "Kept"})
    albums.put(20, {"title": "Orphan"})

    sync_library({"AP1": _entry("AP1")}, tracks, albums, persist=True, loved_known=True)

    assert albums.get(10) is not None
    assert albums.get(20) is None


def test_empty_everything_is_noop(tmp_path: Path) -> None:
    tracks = Tracks(str(tmp_path / "t.json"))
    albums = Albums(str(tmp_path / "a.json"))
    assert sync_library({}, tracks, albums, persist=True, loved_known=True) == SyncResult(
        added=0, removed=0
    )


# ── Mass-delete guard (security) ────────────────────────────────────────────


def _store_with(tmp_path: Path, count: int) -> Tracks:
    tracks = Tracks(str(tmp_path / "t.json"))
    for index in range(count):
        tracks.add(f"AP{index}", {"title": f"S{index}", "artist": "A", "isrc": f"XX{index:010d}"})
    tracks.save()
    return tracks


def test_empty_scan_never_wipes_the_store(tmp_path: Path) -> None:
    """A scan returning 0 tracks (ITLibrary hiccup) must not delete everything."""
    tracks = _store_with(tmp_path, 3)
    result = sync_library({}, tracks, None, persist=True, loved_known=True)
    assert result.removal_blocked is True
    assert result.removed == 0
    assert len(tracks.all()) == 3
    assert tracks.get_by_isrc("XX0000000001") is not None


def test_large_removal_blocked(tmp_path: Path) -> None:
    """> 20 % of the store AND > 50 tracks → refuse, flag it."""
    tracks = _store_with(tmp_path, 200)
    library = {f"AP{index}": _entry(f"AP{index}") for index in range(140)}  # 60 gone (30 %)
    result = sync_library(library, tracks, None, persist=True, loved_known=True)
    assert result.removal_blocked is True
    assert len(tracks.all()) == 200


def test_many_but_small_share_removal_allowed(tmp_path: Path) -> None:
    tracks = _store_with(tmp_path, 1000)
    library = {f"AP{index}": _entry(f"AP{index}") for index in range(940)}  # 60 gone (6 %)
    result = sync_library(library, tracks, None, persist=True, loved_known=True)
    assert result.removal_blocked is False
    assert result.removed == 60


def test_big_share_but_few_tracks_allowed(tmp_path: Path) -> None:
    tracks = _store_with(tmp_path, 10)
    library = {f"AP{index}": _entry(f"AP{index}") for index in range(5)}  # 50 %, 5 tracks
    result = sync_library(library, tracks, None, persist=True, loved_known=True)
    assert result.removal_blocked is False
    assert result.removed == 5
    _assert_indexes_consistent(tracks)


def test_backup_written_before_any_removal(tmp_path: Path) -> None:
    tracks = _store_with(tmp_path, 4)
    before = (tmp_path / "t.json").read_text()
    sync_library({"AP0": _entry("AP0")}, tracks, None, persist=True, loved_known=True)
    assert (tmp_path / "t.json.bak").read_text() == before


def test_no_backup_when_nothing_removed(tmp_path: Path) -> None:
    tracks = _store_with(tmp_path, 2)
    sync_library(
        {"AP0": _entry("AP0"), "AP1": _entry("AP1")}, tracks, None, persist=True, loved_known=True
    )
    assert not (tmp_path / "t.json.bak").exists()


def test_persist_false_writes_nothing(tmp_path: Path) -> None:
    """Dry runs: the store changes in memory only — no file touched."""
    tracks = _store_with(tmp_path, 3)
    albums = Albums(str(tmp_path / "a.json"))
    albums.put(99, {"title": "Orphan"})
    before = (tmp_path / "t.json").read_text()
    sync_library(
        {"AP0": _entry("AP0", play_count=9)}, tracks, albums, persist=False, loved_known=True
    )
    assert (tmp_path / "t.json").read_text() == before
    assert not (tmp_path / "t.json.bak").exists()
    assert not (tmp_path / "a.json").exists()
    assert albums.get(99) is not None


def test_unknown_favorites_never_overwrite_loved(tmp_path) -> None:
    """Regression: likes unreadable → scan says loved=False everywhere → must not clobber."""
    tracks = Tracks(str(tmp_path / "tracks.json"))
    tracks.add("AP1", {"title": "t", "artist": "a", "loved": True, "play_count": 1})
    sync_library(
        {"AP1": _entry("AP1", play_count=4)}, tracks, None, persist=False, loved_known=False
    )
    assert tracks.get_by_apple_id("AP1")["loved"] is True
    assert tracks.get_by_apple_id("AP1")["play_count"] == 4
    sync_library({"AP1": _entry("AP1")}, tracks, None, persist=False, loved_known=True)
    assert tracks.get_by_apple_id("AP1")["loved"] is False


# ── Swapped tracks keep their history (pipeline/swap play_count_offset) ─────


def test_play_count_offset_added_to_scanned_count(tmp_path: Path) -> None:
    """A replaced file starts at 0 plays in Apple Music: the old plays stay counted."""
    tracks = Tracks(str(tmp_path / "t.json"))
    tracks.add(
        "AP1",
        {
            "title": "Song",
            "play_count": 12,
            "play_count_offset": 12,
            "last_played": "2024-05-01 10:00:00 +0000",
        },
    )
    library = {"AP1": _entry("AP1", play_count=2, last_played="")}

    sync_library(library, tracks, None, persist=False, loved_known=True)

    entry = tracks.get_by_apple_id("AP1")
    assert entry is not None
    assert entry["play_count"] == 14
    assert entry["last_played"] == "2024-05-01 10:00:00 +0000"  # never played since: kept


def test_play_count_offset_newer_play_date_wins(tmp_path: Path) -> None:
    tracks = Tracks(str(tmp_path / "t.json"))
    tracks.add("AP1", {"title": "Song", "play_count_offset": 3, "last_played": "2024-01-01"})
    library = {"AP1": _entry("AP1", play_count=1, last_played="2025-02-02")}

    sync_library(library, tracks, None, persist=False, loved_known=True)

    entry = tracks.get_by_apple_id("AP1")
    assert entry is not None
    assert entry["play_count"] == 4
    assert entry["last_played"] == "2025-02-02"


def test_malformed_play_count_offset_ignored(tmp_path: Path) -> None:
    tracks = Tracks(str(tmp_path / "t.json"))
    tracks.add("AP1", {"title": "Song", "play_count_offset": "abc"})
    library = {"AP1": _entry("AP1", play_count=5)}

    sync_library(library, tracks, None, persist=False, loved_known=True)

    assert tracks.get_by_apple_id("AP1")["play_count"] == 5  # type: ignore[index]


def test_skip_count_offset_added_and_added_date_kept(tmp_path: Path) -> None:
    """Swapped file: old skips still counted, original added date kept."""
    tracks = Tracks(str(tmp_path / "t.json"))
    tracks.add(
        "AP1",
        {
            "title": "Été",
            "skip_count": 4,
            "skip_count_offset": 4,
            "added_date": "2019-03-03 08:00:00 +0000",
        },
    )
    library = {"AP1": _entry("AP1", skip_count=1, added_date="2026-12-25 10:00:00 +0000")}

    sync_library(library, tracks, None, persist=False, loved_known=True)

    entry = tracks.get_by_apple_id("AP1")
    assert entry is not None
    assert entry["skip_count"] == 5
    assert entry["added_date"] == "2019-03-03 08:00:00 +0000"


def test_play_offset_alone_keeps_added_date(tmp_path: Path) -> None:
    tracks = Tracks(str(tmp_path / "t.json"))
    tracks.add("AP1", {"title": "S", "play_count_offset": 2, "added_date": "2018-01-01"})
    library = {"AP1": _entry("AP1", play_count=0, added_date="2026-12-25")}

    sync_library(library, tracks, None, persist=False, loved_known=True)

    entry = tracks.get_by_apple_id("AP1")
    assert entry is not None
    assert entry["added_date"] == "2018-01-01"
    assert entry["skip_count"] == 0  # no skip offset: plain scan value


def test_no_offset_added_date_follows_scan(tmp_path: Path) -> None:
    tracks = Tracks(str(tmp_path / "t.json"))
    tracks.add("AP1", {"title": "S", "added_date": "2018-01-01"})
    library = {"AP1": _entry("AP1", added_date="2020-05-05")}

    sync_library(library, tracks, None, persist=False, loved_known=True)

    assert tracks.get_by_apple_id("AP1")["added_date"] == "2020-05-05"  # type: ignore[index]
