"""Tests for importer.py — import_file safety + no per-track save."""

from pathlib import Path
from unittest.mock import patch

import pytest

from music_manager.core.config import Paths
from music_manager.core.models import Track
from music_manager.pipeline.importer import import_resolved_track
from music_manager.services.albums import Albums
from music_manager.services.tracks import Tracks

_PATCH = "music_manager.pipeline.importer"


@pytest.fixture(autouse=True)
def _no_cover_fallback():
    """The cover fallback (iTunes re-query) is covered by its own tests."""
    with (
        patch("music_manager.services.resolver.download_cover_file", return_value=""),
        patch("music_manager.services.resolver.search_itunes_covers", return_value=[]),
    ):
        yield


def _track(**overrides) -> Track:
    defaults = {
        "isrc": "ISRC123",
        "title": "Song",
        "artist": "Artist",
        "album": "Album",
        "deezer_id": 1,
        "album_id": 1,
        "duration": 200,
        "cover_url": "https://cover.jpg",
    }
    defaults.update(overrides)
    return Track(**defaults)


def _paths(tmp_path: Path) -> Paths:
    return Paths(str(tmp_path / "data"))


# ── import_file failure ───────────────────────────────────────────────────


@patch(f"{_PATCH}.import_file", side_effect=RuntimeError("AppleScript failed"))
@patch(f"{_PATCH}.tag_audio_file")
@patch(f"{_PATCH}.download_track", return_value=("/tmp/song.m4a", 200))
@patch(f"{_PATCH}.search_by_isrc_detailed", return_value=([{"url": "https://yt/1"}], ""))
def test_import_file_crash_returns_pending(
    mock_search, mock_dl, mock_tag, mock_import, tmp_path
) -> None:
    """import_file RuntimeError → PendingTrack, not crash."""
    tracks = Tracks(str(tmp_path / "tracks.json"))
    albums = Albums(str(tmp_path / "albums.json"))
    albums.put(1, {"cover_url": "https://cover.jpg"})

    result = import_resolved_track(_track(), _paths(tmp_path), tracks, albums)

    assert result is not None
    assert result.reason == "apple_import_failed"
    # Track should NOT be in store
    assert len(tracks.all()) == 0


# ── No per-track save ─────────────────────────────────────────────────────


@patch(f"{_PATCH}.log_event")
@patch(f"{_PATCH}._cleanup")
@patch(f"{_PATCH}.import_file", return_value="APPLE_NEW")
@patch(f"{_PATCH}.tag_audio_file")
@patch(f"{_PATCH}.download_track", return_value=("/tmp/song.m4a", 200))
@patch(f"{_PATCH}.search_by_isrc_detailed", return_value=([{"url": "https://yt/1"}], ""))
def test_import_does_not_save_to_disk(
    mock_search, mock_dl, mock_tag, mock_apple, mock_clean, mock_log, tmp_path
) -> None:
    """import_resolved_track adds to store but does NOT save to disk.

    Saves are centralized in menu._switch_view._save_all().
    """
    path = str(tmp_path / "tracks.json")
    tracks = Tracks(path)
    albums = Albums(str(tmp_path / "albums.json"))
    albums.put(1, {"cover_url": "https://cover.jpg"})

    result = import_resolved_track(_track(), _paths(tmp_path), tracks, albums)
    assert result is None  # success

    # Entry is in memory
    assert tracks.get_by_apple_id("APPLE_NEW") is not None

    # But file should NOT exist (no save called)
    # Actually the store was created empty, so if save() was called
    # the file would exist with data
    reload = Tracks(path)
    # If no save, reloading gives empty store
    assert len(reload.all()) == 0


# ── Download deletion after import (Music may reference the file in place) ──

_LOC = "music_manager.services.apple.track_location"


def _download(tmp_path: Path) -> Path:
    path = tmp_path / "dl.m4a"
    path.write_bytes(b"audio")
    return path


def test_download_deleted_when_music_copied_it(tmp_path: Path) -> None:
    from music_manager.pipeline.importer import discard_imported_download  # noqa: PLC0415

    download = _download(tmp_path)
    with patch(_LOC, return_value=str(tmp_path / "Media" / "Song.m4a")):
        discard_imported_download("ABCDEF0123456789", str(download))
    assert not download.exists()


def test_security_download_kept_when_music_references_it_in_place(tmp_path: Path) -> None:
    """ "Copy files to Media folder" off → deleting would leave a dead track."""
    from music_manager.pipeline.importer import discard_imported_download  # noqa: PLC0415

    download = _download(tmp_path)
    with patch(_LOC, return_value=str(download)):
        discard_imported_download("ABCDEF0123456789", str(download))
    assert download.exists()


def test_security_download_kept_when_location_unknown(tmp_path: Path) -> None:
    from music_manager.pipeline.importer import discard_imported_download  # noqa: PLC0415

    download = _download(tmp_path)
    for answer in (
        {"return_value": None},
        {"return_value": ""},
        {"side_effect": RuntimeError("osascript")},
    ):
        with patch(_LOC, **answer):
            discard_imported_download("ABCDEF0123456789", str(download))
        assert download.exists()


@patch(f"{_PATCH}.import_file", return_value="ABCDEF0123456789")
@patch(f"{_PATCH}.tag_audio_file", return_value=True)
def test_import_end_to_end_keeps_in_place_file(_tag, _import, tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    download = _download(tmp_path)
    with (
        patch(f"{_PATCH}.download_cover", return_value=""),
        patch(f"{_PATCH}.search_by_isrc_detailed", return_value=(["https://y/1"], "")),
        patch(f"{_PATCH}.download_first_usable", return_value=(str(download), 200, 0, "")),
        patch(f"{_PATCH}.strip_youtube_tags", create=True),
        patch("music_manager.services.tagger.strip_youtube_tags"),
        patch(_LOC, return_value=str(download)),
    ):
        tracks = Tracks(paths.tracks_path)
        result = import_resolved_track(_track(), paths, tracks, Albums(paths.albums_path))
    assert result is None
    assert download.exists()
    assert tracks.get_by_apple_id("ABCDEF0123456789") is not None


# ── Unexpected error after download → PendingTrack, no .tmp leak ────────────


def _downloaded(tmp_path: Path):
    def _fake(url, output_dir):
        path = tmp_path / "leak.m4a"
        path.write_bytes(b"audio")
        return str(path), 200

    return _fake


@patch(f"{_PATCH}.import_file", return_value="ABCDEF0123456789")
@patch(f"{_PATCH}.tag_audio_file", side_effect=ValueError("bad tag value"))
@patch(f"{_PATCH}.download_track")
@patch(f"{_PATCH}.search_by_isrc_detailed", return_value=([{"url": "https://yt/1"}], ""))
def test_unexpected_error_after_download_cleans_up(
    mock_search, mock_dl, mock_tag, mock_import, tmp_path
) -> None:
    """Regression: a crash while tagging leaked the .m4a and killed the batch."""
    mock_dl.side_effect = _downloaded(tmp_path)
    tracks = Tracks(str(tmp_path / "tracks.json"))

    result = import_resolved_track(_track(), _paths(tmp_path), tracks, Albums(str(tmp_path / "a")))

    assert result is not None
    assert result.reason == "import_error"
    assert "ValueError" in result.detail
    assert not (tmp_path / "leak.m4a").exists()
    assert tracks.all() == {}
    mock_import.assert_not_called()


@patch(f"{_PATCH}.import_file", return_value="ABCDEF0123456789")
@patch(f"{_PATCH}.tag_audio_file", return_value=True)
@patch(f"{_PATCH}.download_track")
@patch(f"{_PATCH}.search_by_isrc_detailed", return_value=([{"url": "https://yt/1"}], ""))
def test_error_after_apple_import_keeps_file_referenced_in_place(
    mock_search, mock_dl, mock_tag, mock_import, tmp_path
) -> None:
    """Store failure after Music imported the file in place → the file is NOT deleted."""
    mock_dl.side_effect = _downloaded(tmp_path)
    tracks = Tracks(str(tmp_path / "tracks.json"))
    in_place = str(tmp_path / "leak.m4a")

    with (
        patch.object(tracks, "add", side_effect=OSError("disk full")),
        patch("music_manager.services.apple.track_location", return_value=in_place),
    ):
        result = import_resolved_track(
            _track(), _paths(tmp_path), tracks, Albums(str(tmp_path / "a"))
        )

    assert result is not None and result.reason == "import_error"
    assert (tmp_path / "leak.m4a").exists()  # Music still plays it from there
