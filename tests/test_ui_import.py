"""Tests for ui/screens/_import.py — end of import (playlist add off the event loop).

The mixin runs on a minimal stand-in screen: no Textual app.
"""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from music_manager.core.models import PendingTrack, Track
from music_manager.options.import_tracks import ImportResult
from music_manager.ui.screens._import import ImportMixin
from music_manager.ui.text import HELP_BACK, HELP_WORKING

_ADD = "music_manager.services.apple.add_to_playlist"
_APPLE_ID = "0123456789ABCDEF"


class _Screen(ImportMixin):
    """Just the state ``_finish_import`` touches."""

    def __init__(self, csv_path: Path, playlists_dir: Path) -> None:
        self._import_csv = str(csv_path)
        self._playlists_dir = str(playlists_dir)
        self._accepted: list = []
        self._import_result = ImportResult()
        self._batch_import_done = 0
        self._review_skipped = 0
        self._review_deleted = 0
        self._review_ignored = 0
        self._import_lines: list = []
        self._import_queue: list[str] = []
        self._import_queue_idx = 0
        self._view = ""
        self.help: list = []
        self.bodies: list = []
        self.worker_calls: list[tuple[str, list[str]]] = []
        self.app = SimpleNamespace(call_from_thread=lambda func, *args: func(*args))

    def _set_body(self, render) -> None:
        self.bodies.append(render() if callable(render) else render)

    def _set_help(self, hints) -> None:
        self.help.append(hints)

    def _clean_csv_after_review(self) -> None:
        pass

    def _add_review_to_playlist(self, csv_name: str, review_ids: list[str]) -> None:
        self.worker_calls.append((csv_name, review_ids))


def _accepted(apple_id: str) -> tuple:
    track = Track(isrc="FRABC1234567", title="Bad Guy", artist="Billie Eilish", album="WAFL")
    track.apple_id = apple_id
    return (PendingTrack(reason="mismatch", track=track), None, None)


@pytest.fixture
def dirs(tmp_path: Path) -> tuple[Path, Path]:
    playlists = tmp_path / "playlists"
    playlists.mkdir()
    return playlists / "Noël & Co.csv", tmp_path / "import.csv"


def test_playlist_add_runs_in_worker_not_event_loop(dirs) -> None:
    """Regression: add_to_playlist blocked the UI thread for minutes on a slow Music."""
    playlist_csv, _ = dirs
    screen = _Screen(playlist_csv, playlist_csv.parent)
    screen._accepted = [_accepted(_APPLE_ID), _accepted("")]

    with patch(_ADD) as mock_add:
        screen._finish_import()

    mock_add.assert_not_called()
    assert screen.worker_calls == [("Noël & Co", [_APPLE_ID])]
    assert screen._view == "playlist_adding"
    assert screen.help[-1] == HELP_WORKING


def test_worker_body_adds_then_shows_summary(dirs) -> None:
    playlist_csv, _ = dirs
    screen = _Screen(playlist_csv, playlist_csv.parent)
    screen._import_result.playlist_added = 2

    with patch(_ADD, return_value=3) as mock_add:
        ImportMixin._add_review_to_playlist.__wrapped__(screen, "Noël & Co", [_APPLE_ID])

    mock_add.assert_called_once_with("Noël & Co", [_APPLE_ID])
    assert screen._view == "summary"
    assert "5" in screen.bodies[-1].plain  # 2 from the import + 3 from the review
    assert screen.help[-1] == HELP_BACK


@pytest.mark.parametrize("outcome", [None, RuntimeError("osascript died")])
def test_worker_body_failure_still_shows_summary(dirs, outcome) -> None:
    """add_to_playlist failing (None or raising) → summary shown, never stuck."""
    playlist_csv, _ = dirs
    screen = _Screen(playlist_csv, playlist_csv.parent)
    kwargs = {"side_effect": outcome} if isinstance(outcome, Exception) else {"return_value": None}

    with patch(_ADD, **kwargs), patch("music_manager.core.logger.log_worker_error"):
        ImportMixin._add_review_to_playlist.__wrapped__(screen, "Noël & Co", [_APPLE_ID])

    assert screen._view == "summary"


def test_playlist_without_review_ids_shows_summary_directly(dirs) -> None:
    playlist_csv, _ = dirs
    screen = _Screen(playlist_csv, playlist_csv.parent)

    with patch(_ADD) as mock_add:
        screen._finish_import()

    mock_add.assert_not_called()
    assert screen.worker_calls == []
    assert screen._view == "summary"


def test_plain_csv_never_touches_a_playlist(dirs) -> None:
    playlist_csv, plain_csv = dirs
    screen = _Screen(plain_csv, playlist_csv.parent)
    screen._accepted = [_accepted(_APPLE_ID)]

    with patch(_ADD) as mock_add:
        screen._finish_import()

    mock_add.assert_not_called()
    assert screen.worker_calls == []
    assert screen._view == "summary"


def test_queue_advances_after_summary(dirs) -> None:
    playlist_csv, plain_csv = dirs
    screen = _Screen(plain_csv, playlist_csv.parent)
    screen._import_queue = [str(plain_csv), str(playlist_csv)]

    screen._show_import_summary(0)

    assert screen._view == "queue_next"
    assert screen._import_queue_idx == 1


def test_escape_ignored_while_adding_to_playlist() -> None:
    """Esc during the add must not leave the screen mid-operation."""
    from music_manager.ui.screens._core import MenuScreenCore  # noqa: PLC0415

    screen = MagicMock(_view="playlist_adding", _preview_proc=None)
    MenuScreenCore.action_back(screen)  # type: ignore[arg-type]

    assert screen._view == "playlist_adding"
    screen._switch_view.assert_not_called()
