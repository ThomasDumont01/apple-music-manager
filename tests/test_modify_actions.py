"""Tests for modify_track.py — action functions (change_edition, redownload, etc.)."""

from pathlib import Path
from unittest.mock import patch

from music_manager.core.config import Paths
from music_manager.core.models import PendingTrack, Track
from music_manager.options.modify_track import (
    TrackMatch,
    change_album_edition,
    change_edition,
    redownload_audio,
    replace_audio_url,
)
from music_manager.services.albums import Albums
from music_manager.services.tracks import Tracks

_PATCH_MOD = "music_manager.options.modify_track"
_PATCH_IMP = "music_manager.pipeline.importer"
_PATCH_RES = "music_manager.services.resolver"
_PATCH_APL = "music_manager.services.apple"


def _paths(tmp_path: Path) -> Paths:
    return Paths(str(tmp_path / "data"))


def _fake_import(fake_music):
    """import_resolved_track stand-in: the track lands in FakeMusic + the store."""

    def _import(track, _paths, tracks_store, _albums, *_args, **_kwargs):
        track.apple_id = fake_music.import_file("/tmp/new.m4a", exclude_ids=set())
        tracks_store.add(track.apple_id, track.to_dict())

    return _import


# ── change_edition ────────────────────────────────────────────────────────


@patch(f"{_PATCH_IMP}.cleanup_covers")
@patch(f"{_PATCH_IMP}.import_resolved_track")
@patch(f"{_PATCH_RES}.resolve_by_id")
def test_change_edition_success(
    mock_resolve, mock_import, mock_clean, tmp_path, fake_music
) -> None:
    """Edition change: new imported, takes the old's playlist slots + stats, old deleted."""
    old_id = fake_music.add_track(title="Song")
    other = fake_music.add_track(title="Other")
    fake_music.add_playlist("Mix", [other, old_id, other])
    fake_music.favorited.add(old_id)
    tracks = Tracks(str(tmp_path / "t.json"))
    tracks.add(
        old_id,
        {
            "title": "Song",
            "artist": "Art",
            "album": "Al",
            "isrc": "I1",
            "status": "done",
            "loved": True,
            "play_count": 12,
            "last_played": "2024-05-01 10:00:00 +0000",
        },
    )
    albums = Albums(str(tmp_path / "a.json"))
    mock_resolve.return_value = Track(isrc="I2", title="Song", artist="Art", album="Al")
    mock_import.side_effect = _fake_import(fake_music)

    result = change_edition(old_id, 42, _paths(tmp_path), tracks, albums)

    assert result.success is True
    new_id = mock_resolve.return_value.apple_id
    assert old_id not in fake_music.library
    assert fake_music.playlist("Mix") == [other, new_id, other]
    assert new_id in fake_music.favorited
    assert tracks.get_by_apple_id(old_id) is None
    new_entry = tracks.get_by_apple_id(new_id)
    assert new_entry is not None
    assert new_entry["isrc"] == "I2"
    assert new_entry["play_count"] == 12
    assert new_entry["play_count_offset"] == 12
    assert new_entry["loved"] is True
    assert new_entry["last_played"] == "2024-05-01 10:00:00 +0000"


@patch(f"{_PATCH_RES}.resolve_by_id", return_value=None)
def test_change_edition_resolve_fails(mock_resolve, tmp_path) -> None:
    """resolve_by_id returns None → error, no deletion."""
    tracks = Tracks(str(tmp_path / "t.json"))
    tracks.add("OLD", {"title": "Song", "artist": "Art", "album": "Al", "isrc": "I1"})
    albums = Albums(str(tmp_path / "a.json"))

    result = change_edition("OLD", 42, _paths(tmp_path), tracks, albums)

    assert result.error == "deezer_resolve_failed"
    assert tracks.get_by_apple_id("OLD") is not None  # NOT deleted


@patch(f"{_PATCH_IMP}.import_resolved_track")
@patch(f"{_PATCH_RES}.resolve_by_id")
def test_change_edition_import_fails_no_delete(
    mock_resolve, mock_import, tmp_path, fake_music
) -> None:
    """Import failure → error, old track preserved (library, store, playlist)."""
    old_id = fake_music.add_track(title="Song")
    fake_music.add_playlist("Mix", [old_id])
    tracks = Tracks(str(tmp_path / "t.json"))
    tracks.add(old_id, {"title": "Song", "artist": "Art", "album": "Al", "isrc": "I1"})
    albums = Albums(str(tmp_path / "a.json"))
    download = tmp_path / "dl.m4a"
    download.write_bytes(b"audio")

    mock_resolve.return_value = Track(isrc="I2", title="S", artist="A", album="Al")
    mock_import.return_value = PendingTrack(reason="duration_suspect", dl_path=str(download))

    result = change_edition(old_id, 42, _paths(tmp_path), tracks, albums)

    assert result.error == "duration_suspect"
    assert tracks.get_by_apple_id(old_id) is not None  # preserved
    assert fake_music.playlist("Mix") == [old_id]
    assert not download.exists()  # no review step: the download never leaks


@patch(f"{_PATCH_IMP}.import_resolved_track")
@patch(f"{_PATCH_RES}.resolve_by_id")
def test_change_edition_playlists_unreadable_touches_nothing(
    mock_resolve, mock_import, tmp_path, fake_music
) -> None:
    """Playlists can't be read → abort before importing anything."""
    old_id = fake_music.add_track(title="Song")
    fake_music.fail.add("read_playlists")
    tracks = Tracks(str(tmp_path / "t.json"))
    tracks.add(old_id, {"title": "Song", "artist": "Art", "isrc": "I1"})
    mock_resolve.return_value = Track(isrc="I2", title="S", artist="A", album="Al")

    result = change_edition(old_id, 42, _paths(tmp_path), tracks, Albums(str(tmp_path / "a")))

    assert result.error == "playlists_unreadable"
    mock_import.assert_not_called()
    assert list(fake_music.library) == [old_id]
    assert tracks.get_by_apple_id(old_id) is not None


@patch(f"{_PATCH_IMP}.cleanup_covers")
@patch(f"{_PATCH_IMP}.import_resolved_track")
@patch(f"{_PATCH_RES}.resolve_by_id")
def test_change_edition_playlist_failure_rolls_back(
    mock_resolve, mock_import, mock_clean, tmp_path, fake_music
) -> None:
    """Playlist rewrite fails → new import removed, old kept everywhere."""
    old_id = fake_music.add_track(title="Song")
    fake_music.add_playlist("Mix", [old_id])
    fake_music.fail.add("rebuild_playlist_by_pid")
    tracks = Tracks(str(tmp_path / "t.json"))
    tracks.add(old_id, {"title": "Song", "artist": "Art", "isrc": "I1"})
    mock_resolve.return_value = Track(isrc="I2", title="S", artist="A", album="Al")
    mock_import.side_effect = _fake_import(fake_music)

    result = change_edition(old_id, 42, _paths(tmp_path), tracks, Albums(str(tmp_path / "a")))

    assert result.error == "playlist_rewrite_failed"
    assert list(fake_music.library) == [old_id]  # rollback: no duplicate left
    assert fake_music.playlist("Mix") == [old_id]
    assert list(tracks.all()) == [old_id]


@patch(f"{_PATCH_IMP}.cleanup_covers")
@patch(f"{_PATCH_IMP}.import_resolved_track", return_value=None)
@patch(f"{_PATCH_RES}.resolve_by_id")
def test_change_edition_same_apple_id_no_delete(
    mock_resolve,
    mock_import,
    mock_clean,
    tmp_path,
    fake_music,
) -> None:
    """Apple returns same ID → no deletion."""
    same_id = fake_music.add_track(title="Song")
    tracks = Tracks(str(tmp_path / "t.json"))
    tracks.add(same_id, {"title": "Song", "artist": "Art", "album": "Al", "isrc": "I1"})
    albums = Albums(str(tmp_path / "a.json"))

    new_track = Track(isrc="I2", title="S", artist="A", album="Al")
    new_track.apple_id = same_id  # same as old
    mock_resolve.return_value = new_track

    result = change_edition(same_id, 42, _paths(tmp_path), tracks, albums)

    assert result.success is True
    assert tracks.get_by_apple_id(same_id) is not None  # still there
    assert same_id in fake_music.library
    assert "delete_tracks_detailed" not in fake_music.calls


# ── redownload_audio ──────────────────────────────────────────────────────


def test_redownload_not_found(tmp_path) -> None:
    """Track not in store → error."""
    tracks = Tracks(str(tmp_path / "t.json"))
    albums = Albums(str(tmp_path / "a.json"))

    result = redownload_audio("MISSING", tracks, albums, _paths(tmp_path))
    assert result.error == "track_not_found"


def test_redownload_no_isrc(tmp_path) -> None:
    """Track without ISRC → error."""
    tracks = Tracks(str(tmp_path / "t.json"))
    tracks.add("A1", {"title": "Song", "artist": "Art", "album": "Al", "isrc": ""})
    albums = Albums(str(tmp_path / "a.json"))

    result = redownload_audio("A1", tracks, albums, _paths(tmp_path))
    assert result.error == "no_isrc"


def _download(tmp_path: Path, duration: int = 200):
    """download_track stand-in writing a real temp file (cleanup is checked)."""

    def _fake(url, output_dir):
        safe_name = "".join(char if char.isalnum() else "_" for char in url)
        path = tmp_path / f"dl_{safe_name}.m4a"
        path.write_bytes(b"audio")
        return str(path), duration

    return _fake


_COMPLETE_ENTRY = {
    "title": "Song",
    "artist": "Art",
    "album": "Al",
    "isrc": "USAB12345678",
    "deezer_id": 42,
    "album_id": 10,
    "duration": 200,
}


@patch(f"{_PATCH_IMP}.download_cover", return_value="")
@patch(f"{_PATCH_IMP}.search_by_isrc_detailed", return_value=([{"url": "u"}], ""))
@patch(f"{_PATCH_IMP}.download_track")
@patch("music_manager.services.tagger.tag_audio_file", return_value=True)
def test_redownload_with_complete_data(
    mock_tag, mock_dl, mock_search, mock_cover, tmp_path, fake_music
) -> None:
    """Complete entry → no Deezer call; new file swapped in, playlists kept, temp removed."""
    mock_dl.side_effect = _download(tmp_path)
    old_id = fake_music.add_track(title="Song")
    fake_music.add_playlist("Mix", [old_id])
    tracks = Tracks(str(tmp_path / "t.json"))
    tracks.add(old_id, dict(_COMPLETE_ENTRY, play_count=3))
    albums = Albums(str(tmp_path / "a.json"))

    with patch(f"{_PATCH_RES}.deezer_get") as mock_dz:
        result = redownload_audio(old_id, tracks, albums, _paths(tmp_path))

    assert result.success is True
    mock_dz.assert_not_called()
    (new_id,) = fake_music.library
    assert fake_music.playlist("Mix") == [new_id]
    assert tracks.get_by_apple_id(old_id) is None
    assert tracks.get_by_apple_id(new_id)["play_count"] == 3
    assert not (tmp_path / "dl_u.m4a").exists()


@patch(f"{_PATCH_IMP}.search_by_isrc_detailed")
@patch(f"{_PATCH_IMP}.download_track")
def test_redownload_wrong_duration_keeps_the_good_track(
    mock_dl, mock_search, tmp_path, fake_music
) -> None:
    """Every candidate the wrong length → PendingTrack, nothing replaced, download gone."""
    mock_search.return_value = ([{"url": "a"}, {"url": "b"}], "")
    mock_dl.side_effect = _download(tmp_path, duration=60)
    old_id = fake_music.add_track(title="Song")
    tracks = Tracks(str(tmp_path / "t.json"))
    tracks.add(old_id, dict(_COMPLETE_ENTRY))

    result = redownload_audio(old_id, tracks, Albums(str(tmp_path / "a")), _paths(tmp_path))

    assert result.error == "duration_suspect"
    assert result.pending is not None
    assert result.pending.actual_duration == 60
    assert result.pending.youtube_candidates == [{"url": "b"}]
    assert result.pending.dl_path == ""
    assert list(fake_music.library) == [old_id]
    assert "import_file" not in fake_music.calls
    assert not (tmp_path / "dl_a.m4a").exists()


@patch(f"{_PATCH_IMP}.download_cover", return_value="")
@patch(f"{_PATCH_IMP}.search_by_isrc_detailed")
@patch(f"{_PATCH_IMP}.download_track")
@patch("music_manager.services.tagger.tag_audio_file", return_value=True)
def test_redownload_falls_back_to_next_candidate(
    mock_tag, mock_dl, mock_search, mock_cover, tmp_path, fake_music
) -> None:
    """First video blocked (403) → the second one is used."""
    from music_manager.services.youtube import ERROR_BLOCKED, DownloadError  # noqa: PLC0415

    good = _download(tmp_path)

    def _first_blocked(url, output_dir):
        if url == "blocked":
            raise DownloadError(ERROR_BLOCKED, "403")
        return good(url, output_dir)

    mock_search.return_value = ([{"url": "blocked"}, {"url": "ok"}], "")
    mock_dl.side_effect = _first_blocked
    old_id = fake_music.add_track(title="Song")
    tracks = Tracks(str(tmp_path / "t.json"))
    tracks.add(old_id, dict(_COMPLETE_ENTRY))

    result = redownload_audio(old_id, tracks, Albums(str(tmp_path / "a")), _paths(tmp_path))

    assert result.success is True
    assert old_id not in fake_music.library


@patch(f"{_PATCH_IMP}.download_cover", return_value="")
@patch(f"{_PATCH_IMP}.search_by_isrc_detailed", return_value=([{"url": "u"}], ""))
@patch(f"{_PATCH_IMP}.download_track")
@patch("music_manager.services.tagger.tag_audio_file", return_value=True)
def test_redownload_import_failure_keeps_old_and_cleans_up(
    mock_tag, mock_dl, mock_search, mock_cover, tmp_path, fake_music
) -> None:
    """Apple Music refuses the new file → old untouched, temp file removed."""
    mock_dl.side_effect = _download(tmp_path)
    fake_music.fail.add("import_file")
    old_id = fake_music.add_track(title="Song")
    fake_music.add_playlist("Mix", [old_id])
    tracks = Tracks(str(tmp_path / "t.json"))
    tracks.add(old_id, dict(_COMPLETE_ENTRY))

    result = redownload_audio(old_id, tracks, Albums(str(tmp_path / "a")), _paths(tmp_path))

    assert result.error == "import_failed"
    assert list(fake_music.library) == [old_id]
    assert fake_music.playlist("Mix") == [old_id]
    assert list(tracks.all()) == [old_id]
    assert not (tmp_path / "dl_u.m4a").exists()


@patch(f"{_PATCH_IMP}.download_cover", return_value="")
@patch("music_manager.services.tagger.tag_audio_file", return_value=True)
@patch(f"{_PATCH_IMP}.download_track")
@patch(f"{_PATCH_IMP}.search_by_isrc_detailed", return_value=([{"url": "u"}], ""))
@patch(f"{_PATCH_RES}.fetch_album_with_cover", return_value={"title": "Al", "cover_url": ""})
@patch(f"{_PATCH_RES}.build_track")
@patch(f"{_PATCH_RES}.deezer_get")
def test_redownload_baseline_resolves_from_isrc(
    mock_dz,
    mock_build,
    mock_album,
    mock_search,
    mock_dl,
    mock_tag,
    mock_cover,
    tmp_path,
    fake_music,
) -> None:
    """Baseline track (no deezer_id) → resolves from ISRC via Deezer."""
    mock_dl.side_effect = _download(tmp_path)
    old_id = fake_music.add_track(title="Song")
    tracks = Tracks(str(tmp_path / "t.json"))
    tracks.add(old_id, {"title": "Song", "artist": "Art", "isrc": "usab12345678"})
    albums = Albums(str(tmp_path / "a.json"))

    mock_dz.return_value = {
        "id": 99,
        "album": {"id": 5},
        "isrc": "USAB12345678",
        "title": "Song",
        "artist": {"name": "Art"},
    }
    mock_build.return_value = Track(isrc="USAB12345678", title="Song", artist="Art", album="Al")

    result = redownload_audio(old_id, tracks, albums, _paths(tmp_path))

    assert result.success is True
    mock_dz.assert_called_once_with("/track/isrc:USAB12345678")


@patch(f"{_PATCH_IMP}.search_by_isrc_detailed", return_value=([], "youtube_not_found"))
def test_redownload_youtube_fails(mock_search, tmp_path) -> None:
    """YouTube returns no results → error, track preserved."""
    tracks = Tracks(str(tmp_path / "t.json"))
    tracks.add(
        "A1",
        {
            "title": "Song",
            "artist": "Art",
            "album": "Al",
            "isrc": "USAB12345678",
            "deezer_id": 1,
            "album_id": 1,
        },
    )
    albums = Albums(str(tmp_path / "a.json"))

    result = redownload_audio("A1", tracks, albums, _paths(tmp_path))

    assert result.error == "youtube_failed"
    assert tracks.get_by_apple_id("A1") is not None  # preserved


# ── replace_audio_url ─────────────────────────────────────────────────────


def test_replace_url_not_found(tmp_path) -> None:
    """Track not in store → error."""
    tracks = Tracks(str(tmp_path / "t.json"))
    albums = Albums(str(tmp_path / "a.json"))

    result = replace_audio_url("MISS", "https://yt/x", tracks, albums, _paths(tmp_path))
    assert result.error == "track_not_found"


def test_replace_url_no_deezer_no_isrc(tmp_path) -> None:
    """No deezer_id and no ISRC → error."""
    tracks = Tracks(str(tmp_path / "t.json"))
    tracks.add("A1", {"title": "Song", "artist": "Art", "album": "Al", "isrc": "", "deezer_id": 0})
    albums = Albums(str(tmp_path / "a.json"))

    result = replace_audio_url("A1", "https://yt/x", tracks, albums, _paths(tmp_path))
    assert result.error == "deezer_resolve_failed"


@patch(f"{_PATCH_IMP}.download_cover", return_value="")
@patch("music_manager.services.tagger.tag_audio_file", return_value=True)
@patch("music_manager.services.youtube.download_track")
def test_replace_url_success(mock_dl, mock_tag, mock_cover, tmp_path, fake_music) -> None:
    """URL replace: download, tag, swap (playlists kept), delete old, temp removed."""
    mock_dl.side_effect = _download(tmp_path)
    old_id = fake_music.add_track(title="S")
    fake_music.add_playlist("Mix", [old_id, old_id])
    tracks = Tracks(str(tmp_path / "t.json"))
    tracks.add(
        old_id,
        {"title": "S", "artist": "A", "album": "Al", "isrc": "I1", "deezer_id": 1, "album_id": 1},
    )
    albums = Albums(str(tmp_path / "a.json"))

    result = replace_audio_url(old_id, "https://yt/x", tracks, albums, _paths(tmp_path))

    assert result.success is True
    (new_id,) = fake_music.library
    assert fake_music.playlist("Mix") == [new_id, new_id]
    assert tracks.get_by_apple_id(old_id) is None
    assert list(tmp_path.glob("dl_*")) == []


@patch(f"{_PATCH_IMP}.download_cover", return_value="")
@patch("music_manager.services.tagger.tag_audio_file", return_value=True)
@patch("music_manager.services.youtube.download_track")
def test_replace_url_old_delete_refused_keeps_store_entry(
    mock_dl, mock_tag, mock_cover, tmp_path, fake_music
) -> None:
    """Apple Music won't delete the old track → its store entry stays (no ghost)."""
    mock_dl.side_effect = _download(tmp_path)
    old_id = fake_music.add_track(title="S")
    fake_music.fail.add("delete_tracks_detailed")
    tracks = Tracks(str(tmp_path / "t.json"))
    tracks.add(
        old_id,
        {"title": "S", "artist": "A", "album": "Al", "isrc": "I1", "deezer_id": 1, "album_id": 1},
    )

    result = replace_audio_url(old_id, "u", tracks, Albums(str(tmp_path / "a")), _paths(tmp_path))

    assert result.success is True
    assert tracks.get_by_apple_id(old_id) is not None
    assert len(tracks.all()) == 2


@patch("music_manager.services.youtube.download_track", side_effect=RuntimeError("fail"))
@patch(f"{_PATCH_RES}.resolve_by_id")
def test_replace_url_download_fails(mock_resolve, mock_dl, tmp_path) -> None:
    """YouTube download failure → error, track preserved."""
    tracks = Tracks(str(tmp_path / "t.json"))
    tracks.add(
        "A1",
        {
            "title": "S",
            "artist": "A",
            "album": "Al",
            "isrc": "I1",
            "deezer_id": 1,
            "album_id": 1,
        },
    )
    albums = Albums(str(tmp_path / "a.json"))
    mock_resolve.return_value = Track(isrc="I1", title="S", artist="A", album="Al")

    result = replace_audio_url("A1", "https://yt/x", tracks, albums, _paths(tmp_path))

    assert result.error == "youtube_download_failed"
    assert tracks.get_by_apple_id("A1") is not None  # preserved


# ── change_album_edition ──────────────────────────────────────────────────


@patch(f"{_PATCH_IMP}.cleanup_covers")
@patch(f"{_PATCH_IMP}.import_resolved_track")
@patch(f"{_PATCH_RES}.build_track")
@patch(f"{_PATCH_RES}.fetch_album_with_cover", return_value={"title": "Al"})
@patch(f"{_PATCH_RES}.deezer_get")
@patch(f"{_PATCH_RES}.get_album_tracklist")
def test_change_album_edition_success(
    mock_tl, mock_dz, mock_album, mock_build, mock_import, mock_clean, tmp_path, fake_music
) -> None:
    """Album edition change: matched tracks re-imported in place, old deleted."""
    old_id = fake_music.add_track(title="Song1")
    fake_music.add_playlist("Mix", [old_id])
    tracks = Tracks(str(tmp_path / "t.json"))
    tracks.add(old_id, {"title": "Song1", "artist": "Art", "album": "Al", "isrc": "OLD1"})
    albums = Albums(str(tmp_path / "a.json"))

    mock_tl.return_value = [{"id": 99, "title": "Song1"}]
    mock_dz.return_value = {
        "id": 99,
        "isrc": "NEW1",
        "title": "Song1",
        "artist": {"name": "Art"},
        "album": {"id": 2},
    }
    mock_build.return_value = Track(isrc="NEW1", title="Song1", artist="Art", album="Al")
    mock_import.side_effect = _fake_import(fake_music)

    album_tracks = [
        TrackMatch(
            apple_id=old_id, title="Song1", artist="Art", album="Al", isrc="OLD1", deezer_id=0
        )
    ]

    result = change_album_edition(album_tracks, 2, _paths(tmp_path), tracks, albums)

    assert result.success is True
    new_id = mock_build.return_value.apple_id
    assert list(fake_music.library) == [new_id]
    assert fake_music.playlist("Mix") == [new_id]
    assert tracks.get_by_apple_id(old_id) is None


@patch(f"{_PATCH_IMP}.import_resolved_track")
@patch(
    f"{_PATCH_RES}.build_track",
    return_value=Track(isrc="NEW1", title="Song1", artist="Art", album="Target"),
)
@patch(f"{_PATCH_RES}.fetch_album_with_cover", return_value={"title": "Target"})
@patch(
    f"{_PATCH_RES}.deezer_get",
    return_value={"id": 99, "isrc": "NEW1", "title": "Song1", "artist": {"name": "Art"}},
)
@patch(f"{_PATCH_RES}.get_album_tracklist", return_value=[{"id": 99, "title": "Song1"}])
def test_change_album_edition_keeps_source_when_replacement_fails(
    _tracklist, _deezer, _album, _build, mock_import, tmp_path, fake_music
) -> None:
    """A failed replacement must not delete the original; its download is discarded."""
    old_id = fake_music.add_track(title="Song1")
    download = tmp_path / "suspect.m4a"
    download.write_bytes(b"audio")
    mock_import.return_value = PendingTrack(reason="duration_suspect", dl_path=str(download))
    tracks = Tracks(str(tmp_path / "t.json"))
    tracks.add(old_id, {"title": "Song1", "artist": "Art", "album": "Source", "isrc": "OLD1"})

    result = change_album_edition(
        [TrackMatch(old_id, "Song1", "Art", "Source", "OLD1", 1)],
        2,
        _paths(tmp_path),
        tracks,
        Albums(str(tmp_path / "a.json")),
    )

    assert result.success is True
    assert tracks.get_by_apple_id(old_id) is not None
    assert list(fake_music.library) == [old_id]
    assert "delete_tracks_detailed" not in fake_music.calls
    assert not download.exists()


@patch(f"{_PATCH_IMP}.import_resolved_track")
@patch(f"{_PATCH_RES}.build_track")
@patch(f"{_PATCH_RES}.fetch_album_with_cover", return_value={"title": "Target"})
@patch(
    f"{_PATCH_RES}.deezer_get",
    return_value={"id": 99, "isrc": "NEW1", "title": "Song1", "artist": {"name": "Art"}},
)
@patch(f"{_PATCH_RES}.get_album_tracklist", return_value=[{"id": 99, "title": "Song1"}])
def test_change_album_edition_playlists_unreadable_imports_nothing(
    _tracklist, _deezer, _album, _build, mock_import, tmp_path, fake_music
) -> None:
    old_id = fake_music.add_track(title="Song1")
    fake_music.fail.add("read_playlists")
    tracks = Tracks(str(tmp_path / "t.json"))
    tracks.add(old_id, {"title": "Song1", "artist": "Art", "isrc": "OLD1"})

    result = change_album_edition(
        [TrackMatch(old_id, "Song1", "Art", "Source", "OLD1", 1)],
        2,
        _paths(tmp_path),
        tracks,
        Albums(str(tmp_path / "a.json")),
    )

    assert result.success is True
    mock_import.assert_not_called()
    assert list(fake_music.library) == [old_id]


@patch(f"{_PATCH_RES}.fetch_album_with_cover", return_value={"id": 99, "title": "Al"})
@patch(f"{_PATCH_RES}.get_album_tracklist", return_value=[])
def test_change_album_edition_empty_tracklist(mock_tl, mock_album, tmp_path) -> None:
    """Empty tracklist → error."""
    tracks = Tracks(str(tmp_path / "t.json"))
    albums = Albums(str(tmp_path / "a.json"))

    result = change_album_edition([], 99, _paths(tmp_path), tracks, albums)
    assert result.error == "album_tracklist_empty"


@patch(f"{_PATCH_APL}.update_tracks_batch")
@patch(f"{_PATCH_IMP}.cleanup_covers")
@patch(f"{_PATCH_RES}.deezer_get")
@patch(f"{_PATCH_RES}.fetch_album_with_cover", return_value={"id": 2, "title": "Al"})
@patch(f"{_PATCH_RES}.get_album_tracklist")
def test_change_album_edition_all_same_isrc(
    mock_tl, mock_album, mock_dz, mock_clean, mock_batch, tmp_path
) -> None:
    """All tracks already have correct ISRC → success (metadata updated)."""
    tracks = Tracks(str(tmp_path / "t.json"))
    albums = Albums(str(tmp_path / "a.json"))

    mock_tl.return_value = [{"id": 99, "title": "Song1"}]
    mock_dz.return_value = {"id": 99, "isrc": "SAME1", "title": "Song1", "artist": {"name": "Art"}}

    album_tracks = [
        TrackMatch(
            apple_id="A1", title="Song1", artist="Art", album="Al", isrc="SAME1", deezer_id=0
        )
    ]

    result = change_album_edition(album_tracks, 2, _paths(tmp_path), tracks, albums)
    assert result.success is True


@patch(f"{_PATCH_APL}.update_tracks_batch")
@patch(f"{_PATCH_MOD}._apply_edition_cover")
@patch(f"{_PATCH_IMP}.cleanup_covers")
@patch(f"{_PATCH_RES}.fetch_album_with_cover")
@patch(f"{_PATCH_RES}.deezer_get")
@patch(f"{_PATCH_RES}.get_album_tracklist")
def test_change_album_edition_uses_isrc_when_edition_titles_differ(
    mock_tl, mock_dz, mock_album, mock_clean, mock_cover, mock_batch, tmp_path
) -> None:
    """A single can join its album even when the edition changes the title."""
    tracks = Tracks(str(tmp_path / "t.json"))
    tracks.add(
        "A1",
        {
            "title": "Colors (Single)",
            "artist": "Halsey",
            "album": "Colors (Single)",
            "isrc": "SAME1",
        },
    )
    albums = Albums(str(tmp_path / "a.json"))
    mock_album.return_value = {
        "title": "Badlands",
        "album_artist": "Halsey",
        "genre": "Pop",
        "release_date": "2015-08-28",
        "total_tracks": 11,
        "total_discs": 1,
        "cover_url": "https://cover.jpg",
    }
    mock_tl.return_value = [{"id": 99, "title": "Colors", "isrc": "SAME1"}]
    mock_dz.return_value = {
        "id": 99,
        "isrc": "SAME1",
        "title": "Colors",
        "artist": {"name": "Halsey"},
        "track_position": 8,
        "disk_number": 1,
    }

    result = change_album_edition(
        [
            TrackMatch(
                apple_id="A1",
                title="Colors (Single)",
                artist="Halsey",
                album="Colors (Single)",
                isrc="SAME1",
                deezer_id=101,
            )
        ],
        2,
        _paths(tmp_path),
        tracks,
        albums,
    )

    assert result.success is True
    updated = tracks.get_by_apple_id("A1")
    assert updated is not None
    assert updated["title"] == "Colors"
    assert updated["album"] == "Badlands"
    assert updated["album_id"] == 2
    assert mock_batch.call_args.args[0]["A1"]["title"] == "Colors"
    mock_cover.assert_called_once()
