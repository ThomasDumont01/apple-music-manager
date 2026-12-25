"""Tests for pipeline/executor.py — parallel import pipeline."""

from pathlib import Path
from unittest.mock import patch

import pytest

from music_manager.core.config import Paths
from music_manager.core.models import Track
from music_manager.pipeline.executor import run_import_pipeline
from music_manager.services.albums import Albums
from music_manager.services.tracks import Tracks

_PATCH = "music_manager.pipeline.executor"
_IMP = "music_manager.pipeline.importer"


def _make_track(isrc: str = "ISRC1", title: str = "Song", artist: str = "Artist") -> Track:
    return Track(
        title=title,
        artist=artist,
        album="Album",
        isrc=isrc,
        deezer_id=100,
        album_id=1,
        duration=200,
    )


@pytest.fixture()
def _env(tmp_path: Path):
    """Create paths, tracks_store, albums_store for tests."""
    paths = Paths(str(tmp_path / "data"))
    tracks = Tracks(str(tmp_path / "tracks.json"))
    albums = Albums(str(tmp_path / "albums.json"))
    return paths, tracks, albums


# ── run_import_pipeline ──────────────────────────────────────────────────


def test_empty_input(_env) -> None:
    """Empty track list returns empty result."""
    paths, tracks, albums = _env
    result = run_import_pipeline([], paths, tracks, albums)
    assert result.imported == 0
    assert result.pending == []


@patch(f"{_PATCH}.log_event")
@patch(f"{_IMP}.import_file", return_value="APPLE1")
@patch(f"{_IMP}.tag_audio_file", return_value=True)
@patch("music_manager.services.tagger.strip_youtube_tags")
@patch(f"{_IMP}.download_track", return_value=("/tmp/audio.m4a", 200))
@patch(f"{_IMP}.search_by_isrc_detailed")
@patch("music_manager.pipeline.importer.download_cover", return_value="/tmp/cover.jpg")
@patch(f"{_IMP}._cleanup")
@patch("music_manager.services.youtube._MIN_SEARCH_INTERVAL", 0)
def test_single_track_success(
    mock_cleanup,
    mock_cover,
    mock_search,
    mock_dl,
    mock_strip,
    mock_tag,
    mock_import,
    mock_log,
    _env,
) -> None:
    """Single track flows through all 3 stages successfully."""
    paths, tracks, albums = _env
    mock_search.return_value = (
        [
            {
                "url": "https://yt/v1",
                "id": "v1",
                "title": "Song",
                "channel": "Topic",
                "duration": 200,
            },
        ],
        "",
    )

    track = _make_track()
    result = run_import_pipeline([(track, "", "", "")], paths, tracks, albums)

    assert result.imported == 1
    assert result.pending == []
    mock_search.assert_called_once_with("ISRC1")
    mock_dl.assert_called_once()
    mock_tag.assert_called_once()
    mock_import.assert_called_once()


@patch(f"{_PATCH}.log_event")
@patch(f"{_IMP}.search_by_isrc_detailed", return_value=([], ""))
@patch("music_manager.pipeline.importer.download_cover", return_value="")
@patch("music_manager.services.youtube._MIN_SEARCH_INTERVAL", 0)
def test_youtube_search_fails_creates_pending(mock_cover, mock_search, mock_log, _env) -> None:
    """No YouTube results → PendingTrack with reason=youtube_failed."""
    paths, tracks, albums = _env
    track = _make_track()
    result = run_import_pipeline([(track, "T", "A", "Al")], paths, tracks, albums)

    assert result.imported == 0
    assert len(result.pending) == 1
    assert result.pending[0].reason == "youtube_failed"
    assert result.pending[0].csv_title == "T"
    # Log mirrors PendingTrack: category in reason, ERROR_* code in detail
    failed = [c for c in mock_log.call_args_list if c.args[0] == "import_track_failed"]
    assert failed[0].kwargs["reason"] == "youtube_failed"
    assert failed[0].kwargs["detail"] == "youtube_not_found"
    assert result.pending[0].detail == "youtube_not_found"


@patch(f"{_PATCH}.log_event")
@patch(f"{_IMP}.download_track", side_effect=RuntimeError("fail"))
@patch(f"{_IMP}.search_by_isrc_detailed")
@patch("music_manager.pipeline.importer.download_cover", return_value="")
@patch("music_manager.services.youtube._MIN_SEARCH_INTERVAL", 0)
@patch(f"{_IMP}.time.sleep")
def test_download_fails_creates_pending(
    mock_sleep, mock_cover, mock_search, mock_dl, mock_log, _env
) -> None:
    """Download failure after retries → PendingTrack."""
    paths, tracks, albums = _env
    mock_search.return_value = ([{"url": "https://yt/v1"}], "")
    track = _make_track()
    result = run_import_pipeline([(track, "", "", "")], paths, tracks, albums)

    assert result.imported == 0
    assert len(result.pending) == 1
    assert result.pending[0].reason == "youtube_failed"
    failed = [c for c in mock_log.call_args_list if c.args[0] == "import_track_failed"]
    assert failed[0].kwargs["reason"] == "youtube_failed"
    assert failed[0].kwargs["detail"] == result.pending[0].detail
    assert failed[0].kwargs["detail"].startswith("youtube_")


@patch(f"{_PATCH}.log_event")
@patch(f"{_IMP}.import_file", side_effect=RuntimeError("apple fail"))
@patch(f"{_IMP}.tag_audio_file", return_value=True)
@patch("music_manager.services.tagger.strip_youtube_tags")
@patch(f"{_IMP}.download_track", return_value=("/tmp/a.m4a", 200))
@patch(f"{_IMP}.search_by_isrc_detailed")
@patch("music_manager.pipeline.importer.download_cover", return_value="")
@patch(f"{_IMP}._cleanup")
@patch("music_manager.services.youtube._MIN_SEARCH_INTERVAL", 0)
def test_apple_import_fails_creates_pending(
    mock_cleanup,
    mock_cover,
    mock_search,
    mock_dl,
    mock_strip,
    mock_tag,
    mock_import,
    mock_log,
    _env,
) -> None:
    """Apple Music import failure → PendingTrack."""
    paths, tracks, albums = _env
    mock_search.return_value = ([{"url": "https://yt/v1"}], "")
    track = _make_track()
    result = run_import_pipeline([(track, "", "", "")], paths, tracks, albums)

    assert result.imported == 0
    assert len(result.pending) == 1
    assert result.pending[0].reason == "apple_import_failed"


@patch(f"{_PATCH}.log_event")
@patch(f"{_IMP}.search_by_isrc_detailed", return_value=([], ""))
@patch("music_manager.pipeline.importer.download_cover", return_value="")
@patch("music_manager.services.youtube._MIN_SEARCH_INTERVAL", 0)
def test_progress_callback(mock_cover, mock_search, mock_log, _env) -> None:
    """Progress callback called for each completed track."""
    paths, tracks, albums = _env
    progress_calls = []

    def on_progress(done: int, total: int) -> None:
        progress_calls.append((done, total))

    items = [(_make_track(f"ISRC{i}"), "", "", "") for i in range(3)]
    run_import_pipeline(items, paths, tracks, albums, on_progress=on_progress)

    assert len(progress_calls) == 3
    assert progress_calls[-1] == (3, 3)


@patch(f"{_PATCH}.log_event")
@patch(f"{_IMP}.search_by_isrc_detailed", return_value=([], ""))
@patch("music_manager.pipeline.importer.download_cover", return_value="")
@patch("music_manager.services.youtube._MIN_SEARCH_INTERVAL", 0)
def test_cancellation_stops_pipeline(mock_cover, mock_search, mock_log, _env) -> None:
    """should_cancel=True stops processing remaining tracks."""
    paths, tracks, albums = _env
    call_count = [0]

    def mock_search_counting(isrc):
        call_count[0] += 1
        return [], ""

    mock_search.side_effect = mock_search_counting
    cancel_after = [1]

    def should_cancel():
        return call_count[0] >= cancel_after[0]

    items = [(_make_track(f"ISRC{i}"), "", "", "") for i in range(10)]
    run_import_pipeline(
        items,
        paths,
        tracks,
        albums,
        should_cancel=should_cancel,
    )

    # Should not have processed all 10
    assert call_count[0] < 10


@patch(f"{_PATCH}.log_event")
@patch(f"{_IMP}.download_track", return_value=("/tmp/a.m4a", 300))
@patch(f"{_IMP}.search_by_isrc_detailed")
@patch("music_manager.pipeline.importer.download_cover", return_value="")
@patch("music_manager.services.tagger.strip_youtube_tags")
@patch(f"{_IMP}._cleanup")
@patch("music_manager.services.youtube._MIN_SEARCH_INTERVAL", 0)
def test_duration_suspect_creates_pending(
    mock_cleanup,
    mock_strip,
    mock_cover,
    mock_search,
    mock_dl,
    mock_log,
    _env,
) -> None:
    """Duration ratio outside 0.93-1.07 → pending with reason=duration_suspect."""
    paths, tracks, albums = _env
    mock_search.return_value = ([{"url": "https://yt/v1"}], "")

    track = _make_track()
    track.duration = 200  # actual=300, ratio=1.5 → suspect
    result = run_import_pipeline([(track, "", "", "")], paths, tracks, albums)

    assert result.imported == 0
    assert len(result.pending) == 1
    assert result.pending[0].reason == "duration_suspect"


# ── Shared steps with importer.py (precise failure codes) ───────────────────


@patch(f"{_PATCH}.log_event")
@patch(f"{_IMP}.search_by_isrc_detailed", return_value=([], "youtube_blocked"))
@patch(f"{_IMP}.download_cover", return_value="")
def test_search_failure_carries_precise_detail(mock_cover, mock_search, mock_log, _env) -> None:
    """Regression: a blocked search must not surface as a bare youtube_failed."""
    paths, tracks, albums = _env
    result = run_import_pipeline([(_make_track(), "", "", "")], paths, tracks, albums)

    assert result.pending[0].reason == "youtube_failed"
    assert result.pending[0].detail == "youtube_blocked"


@patch(f"{_PATCH}.log_event")
@patch(f"{_IMP}.search_by_isrc_detailed", return_value=([], ""))
@patch(f"{_IMP}.download_cover", return_value="")
def test_clean_search_miss_is_not_found(mock_cover, mock_search, mock_log, _env) -> None:
    paths, tracks, albums = _env
    result = run_import_pipeline([(_make_track(), "", "", "")], paths, tracks, albums)

    assert result.pending[0].detail == "youtube_not_found"


@patch(f"{_PATCH}.log_event")
@patch(f"{_IMP}.time.sleep")
@patch(f"{_IMP}.download_track")
@patch(f"{_IMP}.search_by_isrc_detailed")
@patch(f"{_IMP}.download_cover", return_value="")
def test_download_403_fails_fast_with_detail(
    mock_cover, mock_search, mock_dl, mock_sleep, mock_log, _env
) -> None:
    """Permanent 403 → no retry, next candidate, pending detail=youtube_blocked."""
    from music_manager.services.youtube import DownloadError  # noqa: PLC0415

    paths, tracks, albums = _env
    mock_search.return_value = ([{"url": "https://yt/a"}, {"url": "https://yt/b"}], "")
    mock_dl.side_effect = DownloadError("403", code="youtube_blocked")
    result = run_import_pipeline([(_make_track(), "", "", "")], paths, tracks, albums)

    assert mock_dl.call_count == 2  # one try per candidate, no retries
    mock_sleep.assert_not_called()
    assert result.pending[0].reason == "youtube_failed"
    assert result.pending[0].detail == "youtube_blocked"
    assert tracks.all() == {}


@patch(f"{_PATCH}.log_event")
@patch(f"{_IMP}.import_file", return_value="APPLE9")
@patch(f"{_IMP}.tag_audio_file", return_value=True)
@patch("music_manager.services.tagger.strip_youtube_tags")
@patch(f"{_IMP}.time.sleep")
@patch(f"{_IMP}.download_track")
@patch(f"{_IMP}.search_by_isrc_detailed")
@patch(f"{_IMP}.download_cover", return_value="/tmp/cover.jpg")
@patch(f"{_IMP}._cleanup")
def test_fallback_candidate_imports_and_stores(
    mock_cleanup,
    mock_cover,
    mock_search,
    mock_dl,
    mock_sleep,
    mock_strip,
    mock_tag,
    mock_import,
    mock_log,
    _env,
) -> None:
    """First candidate blocked → second used; store entry complete + indexed."""
    from music_manager.services.youtube import DownloadError  # noqa: PLC0415

    paths, tracks, albums = _env
    mock_search.return_value = ([{"url": "https://yt/a"}, {"url": "https://yt/b"}], "")
    mock_dl.side_effect = [DownloadError("403", code="youtube_blocked"), ("/tmp/b.m4a", 200)]
    # Music copied the file into its media folder → the download can go.
    with patch("music_manager.services.apple.track_location", return_value="/Music/Media/b.m4a"):
        result = run_import_pipeline(
            [(_make_track(isrc="isrc9"), "", "", "")], paths, tracks, albums
        )

    assert result.imported == 1
    entry = tracks.get_by_apple_id("APPLE9")
    assert entry is not None
    assert entry["status"] == "done"
    assert entry["origin"] == "imported"
    assert entry["csv_title"] == "Song"  # falls back to track title
    assert tracks.get_by_isrc("ISRC9") is entry
    mock_tag.assert_called_once()
    assert mock_tag.call_args.kwargs["cover_path"] == "/tmp/cover.jpg"
    mock_cleanup.assert_any_call("/tmp/b.m4a")


@patch(f"{_PATCH}.log_event")
@patch(f"{_IMP}.download_track", return_value=("/tmp/a.m4a", 300))
@patch(f"{_IMP}.search_by_isrc_detailed")
@patch(f"{_IMP}.download_cover", return_value="")
@patch("music_manager.services.tagger.strip_youtube_tags")
def test_duration_suspect_keeps_file_and_other_candidates(
    mock_strip, mock_cover, mock_search, mock_dl, mock_log, _env
) -> None:
    """Suspect download keeps dl_path for review and lists unused candidates."""
    paths, tracks, albums = _env
    mock_search.return_value = ([{"url": "https://yt/a"}, {"url": "https://yt/b"}], "")
    result = run_import_pipeline([(_make_track(), "T", "A", "Al")], paths, tracks, albums)

    pending = result.pending[0]
    assert pending.reason == "duration_suspect"
    assert pending.dl_path == "/tmp/a.m4a"
    assert pending.actual_duration == 300
    assert [candidate["url"] for candidate in pending.youtube_candidates] == ["https://yt/b"]
    assert pending.csv_title == "T"
