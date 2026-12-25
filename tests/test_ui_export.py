"""Tests for ui/screens/_export.py — the summary shows where files were written."""

from music_manager.ui.screens._export import ExportMixin


class _Screen(ExportMixin):
    def __init__(self) -> None:
        self._view = ""
        self.body = None

    def _set_header(self, _render) -> None:
        pass

    def _set_body(self, render) -> None:
        self.body = render()

    def _set_help(self, _hints) -> None:
        pass


def test_export_summary_shows_final_paths() -> None:
    screen = _Screen()
    paths = ["/data/playlists/Mix (2).csv", "/data/playlists/Été & co.csv"]
    screen._export_done(2, 5, paths)
    text = screen.body.plain  # type: ignore[union-attr]
    for path in paths:
        assert path in text


def test_export_summary_nothing_exported() -> None:
    screen = _Screen()
    screen._export_done(0, 0, [])
    assert screen.body is not None
