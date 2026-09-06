"""Tests for the album-merge review screen behaviour."""

from types import SimpleNamespace
from typing import cast

from music_manager.ui.screens._merge_albums import MergeAlbumsMixin


class _MergeScreen(MergeAlbumsMixin):
    """Minimal screen double for selection-only merge tests."""

    def _refresh_merge_body(self) -> None:
        self.refreshes += 1


def _screen() -> _MergeScreen:
    """Build a minimal instance without invoking the Textual screen constructor."""
    screen = cast(_MergeScreen, object.__new__(_MergeScreen))
    screen._merge_candidates = [
        SimpleNamespace(apple_id="TRACK_1"),
        SimpleNamespace(apple_id="TRACK_1"),
    ]
    screen._merge_checks = [False, False]
    screen._merge_cursor = 0
    screen._merge_actions = []
    screen.refreshes = 0
    return screen


def test_selecting_manual_edition_keeps_one_target_per_track() -> None:
    """A track cannot be selected for two target editions at the same time."""
    screen = _screen()

    screen._merge_select()
    screen._merge_cursor = 1
    screen._merge_select()

    assert screen._merge_checks == [False, True]
    assert screen.refreshes == 2
