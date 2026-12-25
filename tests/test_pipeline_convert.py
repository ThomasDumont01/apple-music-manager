"""Tests for pipeline/convert.py — MP3 → M4A replacement (single implementation).

Every Apple Music call is mocked: the real library is never touched.
"""

import subprocess
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from music_manager.pipeline.convert import convert_to_m4a, replace_with_converted
from music_manager.services.apple import PlaylistInfo
from music_manager.services.tracks import Tracks

# ── Constants ────────────────────────────────────────────────────────────────

_CV = "music_manager.pipeline.convert"
_OLD1 = "AAAAAAAAAAAAAAA1"
_OLD2 = "AAAAAAAAAAAAAAA2"
_NEW1 = "BBBBBBBBBBBBBBB1"
_NEW2 = "BBBBBBBBBBBBBBB2"
_OTHER = "CCCCCCCCCCCCCCC1"
_PID1 = "1111111111111111"
_PID2 = "2222222222222222"
_PID3 = "3333333333333333"


@pytest.fixture()
def store(tmp_path: Path) -> Tracks:
    tracks = Tracks(str(tmp_path / "tracks.json"))
    tracks.add(
        _OLD1,
        {
            "apple_id": _OLD1,
            "title": "Été",
            "artist": "Zaz",
            "isrc": "frab01234567",
            "file_path": "/music/a.mp3",
        },
    )
    tracks.add(_OLD2, {"apple_id": _OLD2, "title": "Song", "artist": "Band", "isrc": "X2"})
    return tracks


def _tmp_files(tmp_path: Path, count: int) -> list[str]:
    paths = []
    for index in range(count):
        path = tmp_path / f"conv{index}.m4a"
        path.write_bytes(b"m4a")
        paths.append(str(path))
    return paths


# ── replace_with_converted ───────────────────────────────────────────────────


def test_replace_reindexes_store_and_rebuilds_playlists(store: Tracks, tmp_path: Path) -> None:
    """Full path: import → refresh → playlists rebuilt (new id same spot) → delete old."""
    tmp1, tmp2 = _tmp_files(tmp_path, 2)
    playlists = [
        PlaylistInfo(_PID1, "Mix", "", [_OTHER, _OLD1, _OLD2]),
        PlaylistInfo(_PID2, "Mix", "Folder", [_OLD1]),
        PlaylistInfo(_PID3, "Untouched", "", [_OTHER]),
    ]
    with (
        patch(f"{_CV}.read_playlists", return_value=playlists),
        patch(f"{_CV}.import_file", side_effect=[_NEW1, _NEW2]),
        patch(f"{_CV}.refresh_tracks", return_value=True) as mock_refresh,
        patch(f"{_CV}.rebuild_playlist_by_pid", return_value=True) as mock_rebuild,
        patch(f"{_CV}.delete_tracks_detailed", return_value={_OLD1, _OLD2}) as mock_delete,
    ):
        mapping = replace_with_converted([(_OLD1, tmp1), (_OLD2, tmp2)], store)

    assert mapping == {_OLD1: _NEW1, _OLD2: _NEW2}
    mock_refresh.assert_called_once_with([_NEW1, _NEW2])
    assert mock_rebuild.call_count == 2  # each affected playlist once
    mock_rebuild.assert_any_call(_PID1, [_OTHER, _NEW1, _NEW2])
    mock_rebuild.assert_any_call(_PID2, [_NEW1])
    mock_delete.assert_called_once_with([_OLD1, _OLD2])
    # Store: old gone, new indexed (ISRC + title/artist), apple_id field updated
    assert store.get_by_apple_id(_OLD1) is None
    new_entry = store.get_by_apple_id(_NEW1)
    assert new_entry is not None
    assert new_entry["apple_id"] == _NEW1
    assert new_entry["file_path"] == ""
    assert store.key_for_isrc("FRAB01234567") == _NEW1
    assert store.get_by_title_artist("ete", "zaz") is new_entry
    # Temporary files removed
    assert not Path(tmp1).exists() and not Path(tmp2).exists()


def test_replace_aborts_when_playlists_unreadable(store: Tracks, tmp_path: Path) -> None:
    """Security: membership unknown → no import, no delete, store untouched."""
    (tmp1,) = _tmp_files(tmp_path, 1)
    with (
        patch(f"{_CV}.read_playlists", return_value=None),
        patch(f"{_CV}.import_file") as mock_import,
        patch(f"{_CV}.delete_tracks_detailed") as mock_delete,
    ):
        assert replace_with_converted([(_OLD1, tmp1)], store) == {}

    mock_import.assert_not_called()
    mock_delete.assert_not_called()
    assert store.get_by_apple_id(_OLD1) is not None
    assert not Path(tmp1).exists()


def test_replace_import_failure_leaves_old_untouched(store: Tracks, tmp_path: Path) -> None:
    (tmp1,) = _tmp_files(tmp_path, 1)
    with (
        patch(f"{_CV}.read_playlists", return_value=[PlaylistInfo(_PID1, "Mix", "", [_OLD1])]),
        patch(f"{_CV}.import_file", side_effect=RuntimeError("refused")),
        patch(f"{_CV}.refresh_tracks", return_value=True),
        patch(f"{_CV}.rebuild_playlist_by_pid") as mock_rebuild,
        patch(f"{_CV}.delete_tracks_detailed") as mock_delete,
    ):
        assert replace_with_converted([(_OLD1, tmp1)], store) == {}

    mock_rebuild.assert_not_called()
    mock_delete.assert_not_called()
    assert store.get_by_apple_id(_OLD1) is not None
    assert not Path(tmp1).exists()


def test_replace_delete_failure_keeps_old_in_store(store: Tracks, tmp_path: Path) -> None:
    """Delete refused → old still in Apple Music → still in store (and new too)."""
    (tmp1,) = _tmp_files(tmp_path, 1)
    with (
        patch(f"{_CV}.read_playlists", return_value=[]),
        patch(f"{_CV}.import_file", return_value=_NEW1),
        patch(f"{_CV}.refresh_tracks", return_value=True),
        patch(f"{_CV}.delete_tracks_detailed", return_value=None),
    ):
        mapping = replace_with_converted([(_OLD1, tmp1)], store)

    assert mapping == {_OLD1: _NEW1}
    assert store.get_by_apple_id(_OLD1) is not None
    assert store.get_by_apple_id(_NEW1) is not None


def test_replace_rebuild_failure_rolls_back_new_import(store: Tracks, tmp_path: Path) -> None:
    """Rebuild failed → old kept everywhere, new import deleted (no duplicate)."""
    tmp1, tmp2 = _tmp_files(tmp_path, 2)
    playlists = [
        PlaylistInfo(_PID1, "Mix", "", [_OLD1]),
        PlaylistInfo(_PID2, "Other", "", [_OLD2]),
    ]
    with (
        patch(f"{_CV}.read_playlists", return_value=playlists),
        patch(f"{_CV}.import_file", side_effect=[_NEW1, _NEW2]),
        patch(f"{_CV}.refresh_tracks", return_value=True),
        patch(f"{_CV}.rebuild_playlist_by_pid", side_effect=[False, True]),
        patch(f"{_CV}.delete_tracks_detailed", return_value={_OLD2, _NEW1}) as mock_delete,
    ):
        mapping = replace_with_converted([(_OLD1, tmp1), (_OLD2, tmp2)], store)

    assert mapping == {_OLD2: _NEW2}
    mock_delete.assert_called_once_with([_OLD2, _NEW1])  # one delete call
    assert store.get_by_apple_id(_OLD1) is not None
    assert store.get_by_apple_id(_NEW1) is None
    assert store.key_for_isrc("FRAB01234567") == _OLD1  # index back on the old track
    assert store.get_by_apple_id(_OLD2) is None
    assert store.get_by_apple_id(_NEW2) is not None


def test_replace_rebuild_failure_restores_already_rebuilt_playlists(
    store: Tracks, tmp_path: Path
) -> None:
    """New id placed in P1, then P2 fails → P1 gets the old id back before rollback."""
    (tmp1,) = _tmp_files(tmp_path, 1)
    playlists = [
        PlaylistInfo(_PID1, "First", "", [_OTHER, _OLD1]),
        PlaylistInfo(_PID2, "Second", "", [_OLD1]),
    ]
    with (
        patch(f"{_CV}.read_playlists", return_value=playlists),
        patch(f"{_CV}.import_file", return_value=_NEW1),
        patch(f"{_CV}.refresh_tracks", return_value=True),
        patch(f"{_CV}.rebuild_playlist_by_pid", side_effect=[True, False, True]) as mock_rebuild,
        patch(f"{_CV}.delete_tracks_detailed", return_value={_NEW1}) as mock_delete,
    ):
        assert replace_with_converted([(_OLD1, tmp1)], store) == {}

    assert mock_rebuild.call_args_list[-1].args == (_PID1, [_OTHER, _OLD1])
    mock_delete.assert_called_once_with([_NEW1])
    assert store.get_by_apple_id(_OLD1) is not None
    assert store.get_by_apple_id(_NEW1) is None


def test_replace_restore_failure_keeps_new_track(store: Tracks, tmp_path: Path) -> None:
    """Security: P1 can't get the old id back → deleting new would drop it from P1."""
    (tmp1,) = _tmp_files(tmp_path, 1)
    playlists = [
        PlaylistInfo(_PID1, "First", "", [_OLD1]),
        PlaylistInfo(_PID2, "Second", "", [_OLD1]),
    ]
    with (
        patch(f"{_CV}.read_playlists", return_value=playlists),
        patch(f"{_CV}.import_file", return_value=_NEW1),
        patch(f"{_CV}.refresh_tracks", return_value=True),
        patch(f"{_CV}.rebuild_playlist_by_pid", side_effect=[True, False, False]),
        patch(f"{_CV}.delete_tracks_detailed") as mock_delete,
    ):
        assert replace_with_converted([(_OLD1, tmp1)], store) == {}

    mock_delete.assert_not_called()
    assert store.get_by_apple_id(_OLD1) is not None
    assert store.get_by_apple_id(_NEW1) is not None  # mirrors Apple Music


def test_replace_rollback_delete_refused_keeps_new_in_store(store: Tracks, tmp_path: Path) -> None:
    (tmp1,) = _tmp_files(tmp_path, 1)
    with (
        patch(f"{_CV}.read_playlists", return_value=[PlaylistInfo(_PID1, "Mix", "", [_OLD1])]),
        patch(f"{_CV}.import_file", return_value=_NEW1),
        patch(f"{_CV}.refresh_tracks", return_value=True),
        patch(f"{_CV}.rebuild_playlist_by_pid", return_value=False),
        patch(f"{_CV}.delete_tracks_detailed", return_value=None),
    ):
        assert replace_with_converted([(_OLD1, tmp1)], store) == {}

    assert store.get_by_apple_id(_OLD1) is not None
    assert store.get_by_apple_id(_NEW1) is not None


def test_replace_empty_input_no_apple_calls(store: Tracks) -> None:
    with patch(f"{_CV}.read_playlists") as mock_read:
        assert replace_with_converted([], store) == {}
    mock_read.assert_not_called()


# ── convert_to_m4a ───────────────────────────────────────────────────────────


def test_convert_ffmpeg_failure_removes_tmp(store: Tracks, tmp_path: Path) -> None:
    created: list[str] = []

    def fake_run(command, **_kwargs):  # noqa: ANN001, ANN202
        created.append(command[-2])
        Path(command[-2]).write_bytes(b"partial")
        raise subprocess.CalledProcessError(1, command)

    with patch(f"{_CV}.subprocess.run", side_effect=fake_run):
        with pytest.raises(RuntimeError):
            convert_to_m4a("/music/a.mp3", _OLD1, True, store)

    assert created and not Path(created[0]).exists()


def test_convert_missing_entry_keeps_ffmpeg_tags(store: Tracks) -> None:
    """Store entry missing → never overwrite copied tags with empty strings."""
    fake_m4a: dict = {}
    m4a_obj = MagicMock()
    m4a_obj.__setitem__.side_effect = fake_m4a.__setitem__
    with (
        patch(f"{_CV}.subprocess.run"),
        patch(f"{_CV}.MP4", return_value=m4a_obj),
        patch(f"{_CV}.MP3", side_effect=Exception("no tags")),
    ):
        tmp_m4a = convert_to_m4a("/music/x.mp3", "DDDDDDDDDDDDDDD1", False, store)

    assert "\xa9nam" not in fake_m4a
    assert "\xa9ART" not in fake_m4a
    assert fake_m4a["rtng"] == [0]
    m4a_obj.save.assert_called_once()
    Path(tmp_m4a).unlink(missing_ok=True)


def test_convert_writes_store_metadata_and_explicit(store: Tracks) -> None:
    fake_m4a: dict = {}
    m4a_obj = MagicMock()
    m4a_obj.__setitem__.side_effect = fake_m4a.__setitem__
    with (
        patch(f"{_CV}.subprocess.run"),
        patch(f"{_CV}.MP4", return_value=m4a_obj),
        patch(f"{_CV}.MP3", side_effect=Exception("no tags")),
    ):
        tmp_m4a = convert_to_m4a("/music/a.mp3", _OLD1, True, store)

    assert fake_m4a["\xa9nam"] == ["Été"]
    assert fake_m4a["\xa9ART"] == ["Zaz"]
    assert fake_m4a["rtng"] == [1]
    assert fake_m4a["----:com.apple.iTunes:ISRC"] == [b"FRAB01234567"]
    Path(tmp_m4a).unlink(missing_ok=True)
