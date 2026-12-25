"""Tests for options/discovery.py — UI controller."""

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from music_manager.core.config import Paths
from music_manager.core.models import LibraryEntry
from music_manager.options import discovery as controller
from music_manager.pipeline.discovery import DiscoveryPlan, RefreshOutcome
from music_manager.services.albums import Albums
from music_manager.services.tracks import Tracks


@pytest.fixture
def env(tmp_path: Path):
    root = tmp_path / "music"
    (root / ".data").mkdir(parents=True)
    paths = Paths(str(root))
    apple = MagicMock()
    entry = LibraryEntry(apple_id="00000000000000A1", title="S", artist="A", album="B")
    apple.get_all.return_value = {"00000000000000A1": entry}
    apple.scan.return_value = {"00000000000000A1": entry}
    return paths, Tracks(paths.tracks_path), Albums(paths.albums_path), apple


def _outcome(summary):
    return RefreshOutcome(
        plan=DiscoveryPlan(playlist_id="", eligible_genres=["Rock"]), summary=summary
    )


def test_preview_is_dry_and_uses_launch_scan(env) -> None:
    paths, tracks, albums, apple = env
    with patch.object(controller, "refresh", return_value=_outcome(None)) as mock_refresh:
        result = controller.preview(paths, tracks, albums, apple)
    kwargs = mock_refresh.call_args.kwargs
    assert kwargs["dry_run"] is True
    assert kwargs["size"] == 30 and kwargs["max_imports"] == 30
    apple.scan.assert_not_called()
    assert result["counts"]["genres"] == ["Rock"]
    assert "plan" in result


def test_run_rescans_syncs_and_reports_progress(env) -> None:
    paths, tracks, albums, apple = env
    progress: list[dict] = []

    def _refresh(**kwargs):
        kwargs["write_status"]({"phase": "import", "current": 1})
        assert kwargs["dry_run"] is False
        assert kwargs["library_trusted"] is True
        return _outcome({"imported": 1})

    with (
        patch.object(controller, "refresh", side_effect=_refresh),
        patch("music_manager.pipeline.importer.cleanup_covers") as mock_cleanup,
    ):
        result = controller.run(
            paths,
            tracks,
            albums,
            apple,
            on_progress=progress.append,
            should_cancel=lambda: False,
            force=False,
        )
    apple.scan.assert_called_once()
    assert tracks.get_by_apple_id("00000000000000A1") is not None  # synced
    assert progress == [{"phase": "import", "current": 1}]
    assert result["summary"] == {"imported": 1}
    mock_cleanup.assert_called_once_with(paths.tmp_dir)


def test_run_cleans_covers_even_on_crash(env) -> None:
    paths, tracks, albums, apple = env
    with (
        patch.object(controller, "refresh", side_effect=RuntimeError("x")),
        patch("music_manager.pipeline.importer.cleanup_covers") as mock_cleanup,
        pytest.raises(RuntimeError),
    ):
        controller.run(
            paths,
            tracks,
            albums,
            apple,
            on_progress=lambda _s: None,
            should_cancel=lambda: False,
            force=False,
        )
    mock_cleanup.assert_called_once()


def test_run_with_suspect_scan_disables_trust(env) -> None:
    paths, tracks, albums, apple = env
    for index in range(3):
        tracks.add(f"{index:016X}", {"title": "x", "artist": "y"})
    apple.scan.return_value = {}  # broken scan → removal_blocked
    seen = {}

    def _refresh(**kwargs):
        seen["trusted"] = kwargs["library_trusted"]
        return _outcome({})

    with (
        patch.object(controller, "refresh", side_effect=_refresh),
        patch("music_manager.pipeline.importer.cleanup_covers"),
    ):
        controller.run(
            paths,
            tracks,
            albums,
            apple,
            on_progress=lambda _s: None,
            should_cancel=lambda: False,
            force=False,
        )
    assert seen["trusted"] is False
    assert len(tracks.all()) == 3


def test_settings_get_update_validate(env) -> None:
    paths = env[0]
    assert controller.get_settings(paths) == {"size": 30, "max_imports_per_run": 30}
    assert controller.update_settings(paths, {"size": 12})["size"] == 12
    assert controller.get_settings(paths)["size"] == 12  # persisted
    with pytest.raises(ValueError):
        controller.update_settings(paths, {"max_imports_per_run": 0})
    assert controller.last_run(paths) == {}


def test_settings_defaults_and_limits_come_from_the_store() -> None:
    """The UI edits settings with the store's own defaults + bounds (no copy)."""
    from music_manager.options.discovery import SETTING_DEFAULTS, SETTING_LIMITS  # noqa: PLC0415
    from music_manager.services.discovery_store import (  # noqa: PLC0415
        DEFAULT_SETTINGS,
        SETTING_BOUNDS,
    )
    from music_manager.ui.screens import _discovery  # noqa: PLC0415

    assert SETTING_DEFAULTS == DEFAULT_SETTINGS
    assert SETTING_LIMITS == SETTING_BOUNDS
    assert set(_discovery.SETTING_KEYS) == set(SETTING_DEFAULTS) == set(SETTING_LIMITS)
    assert not hasattr(_discovery, "SETTING_LOW")
    assert _discovery.SETTING_DEFAULTS is SETTING_DEFAULTS
