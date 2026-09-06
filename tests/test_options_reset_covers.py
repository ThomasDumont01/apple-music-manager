"""Tests for the bulk cover reset operation."""

from pathlib import Path
from unittest.mock import MagicMock, patch

from music_manager.core.models import LibraryEntry
from music_manager.options.reset_covers import reset_all_covers
from music_manager.services.albums import Albums
from music_manager.services.tracks import Tracks

_PATCH = "music_manager.options.reset_covers"


def _stores(tmp_path: Path) -> tuple[Tracks, Albums]:
    tracks = Tracks(str(tmp_path / "tracks.json"))
    albums = Albums(str(tmp_path / "albums.json"))
    albums.put(12, {"id": 12, "title": "Album", "cover_url": "https://cover.jpg"})
    tracks.add("A1", {"title": "One", "album_id": 12})
    tracks.add("A2", {"title": "Two", "album_id": 12})
    tracks.add("A3", {"title": "Unknown"})
    return tracks, albums


@patch(f"{_PATCH}.set_artwork_batch")
@patch(f"{_PATCH}.write_cover")
@patch(f"{_PATCH}.download_cover_file")
def test_reset_all_covers_updates_every_linked_track(
    mock_download: MagicMock,
    mock_write: MagicMock,
    mock_set_artwork: MagicMock,
    tmp_path: Path,
) -> None:
    tracks, albums = _stores(tmp_path)
    audio = tmp_path / "one.m4a"
    audio.write_bytes(b"audio")
    tracks.update("A1", {"file_path": str(audio)})
    cover = tmp_path / "cover.jpg"
    cover.write_bytes(b"cover")
    mock_download.return_value = str(cover)

    apple = MagicMock()
    first = LibraryEntry(apple_id="A1", title="One", artist="Artist", album="Album")
    second = LibraryEntry(apple_id="A2", title="Two", artist="Artist", album="Album")
    apple.get_all.return_value = {"A1": first, "A2": second}

    result = reset_all_covers(tracks, albums, apple)

    assert result.albums_updated == 1
    assert result.tracks_updated == 2
    assert result.tracks_skipped == 1
    mock_write.assert_called_once_with(str(audio), str(cover))
    mock_set_artwork.assert_called_once_with(["A1", "A2"], str(cover))
    assert tracks.get_by_apple_id("A1")["cover_url"] == "https://cover.jpg"  # type: ignore[index]
    assert first.has_artwork is True
    assert second.has_artwork is True


@patch(f"{_PATCH}.download_cover_file", return_value="")
def test_reset_all_covers_continues_when_an_album_cover_cannot_download(
    mock_download: MagicMock,
    tmp_path: Path,
) -> None:
    tracks, albums = _stores(tmp_path)

    result = reset_all_covers(tracks, albums)

    assert result.albums_updated == 0
    assert result.albums_failed == 1
    assert result.tracks_updated == 0
    mock_download.assert_called_once()


@patch(f"{_PATCH}.set_artwork_batch")
@patch(f"{_PATCH}.write_cover")
@patch(f"{_PATCH}.download_cover_file")
def test_reset_all_covers_processes_albums_by_artist_then_title(
    mock_download: MagicMock,
    _mock_write: MagicMock,
    _mock_set_artwork: MagicMock,
    tmp_path: Path,
) -> None:
    """The progress order is alphabetical, rather than Deezer-ID order."""
    tracks = Tracks(str(tmp_path / "tracks.json"))
    albums = Albums(str(tmp_path / "albums.json"))
    albums.put(10, {"id": 10, "title": "A Album", "artist": "Z Artist", "cover_url": "u1"})
    albums.put(50, {"id": 50, "title": "Z Album", "artist": "A Artist", "cover_url": "u2"})
    tracks.add("A1", {"title": "One", "album_id": 10})
    tracks.add("A2", {"title": "Two", "album_id": 50})
    cover = tmp_path / "cover.jpg"
    cover.write_bytes(b"cover")
    mock_download.return_value = str(cover)
    seen: list[str] = []

    reset_all_covers(
        tracks,
        albums,
        on_progress=lambda _current, _total, title: seen.append(title),
    )

    assert seen == ["Z Album", "A Album"]
