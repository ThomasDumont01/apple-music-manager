"""Tests for ui/screens/_maintenance.py — move data flow (save, conflict, re-point).

The mixin runs on a minimal stand-in screen: no Textual app, no Finder picker.
"""

import contextlib
from pathlib import Path
from unittest.mock import MagicMock, patch

from music_manager.core.config import Paths
from music_manager.core.logger import init_logger, log_event
from music_manager.ui.render import CONFIRM_CANCEL
from music_manager.ui.screens._maintenance import MaintenanceMixin
from music_manager.ui.text import MAINT_MOVE_CONFLICT, MAINT_MOVE_ERROR, MAINT_MOVE_OVERWRITE

_SAVE_CONFIG = "music_manager.core.config.save_config"


class _Screen(MaintenanceMixin):
    """Just the state the mixin touches."""

    def __init__(self, root: Path) -> None:
        self._paths = Paths(str(root))
        self._tracks_store = None
        self.app = MagicMock(stores_detached=False, restart_requested=False)
        self.app.suspend.return_value = contextlib.nullcontext()
        self._view = ""
        self._modify_cursor = -1
        self._maintenance_pending = ("", 0)
        self._maintenance_message = ""
        self._maintenance_details: tuple[str, ...] = ()
        self._maintenance_confirm_label = ""
        self._maintenance_move_target = ""
        self.events: list[str] = []
        self.results: list[str] = []
        self._return_to = ""

    def _save_all(self) -> None:
        self.events.append("save_all")

    def _set_body(self, _render) -> None:
        pass

    def _set_header(self, _render) -> None:
        pass

    def _set_help(self, _hints) -> None:
        pass

    def _show_maintenance_result(self, message: str, kind: str = "success") -> None:
        self.results.append(message)


def _data_root(tmp_path: Path, name: str) -> Path:
    root = tmp_path / name
    (root / ".data").mkdir(parents=True)
    (root / ".data" / "tracks.json").write_text('{"A1": {"title": "Été"}}')
    return root


def _pick(screen: _Screen, new_root: Path) -> None:
    with patch("music_manager.core.setup.choose_data_root", return_value=str(new_root)):
        screen._run_maintenance("move_data")


def test_move_saves_first_then_repoints_and_never_recreates_old(tmp_path: Path) -> None:
    old = _data_root(tmp_path, "old")
    new = tmp_path / "new"
    screen = _Screen(old)
    init_logger(Paths(str(old)).logs_path)
    order: list[str] = []

    screen._save_all = lambda: order.append("save_all")  # type: ignore[method-assign]
    try:
        with patch(_SAVE_CONFIG):
            _pick(screen, new)
        assert order[:1] == ["save_all"]
        assert screen.app.stores_detached is True
        assert screen.app.restart_requested is True
        assert screen._paths is not None and screen._paths.root == str(new)
        log_event("after_move")  # e.g. session_end in __main__
        assert not (old / ".data").exists()
        assert (new / ".data" / "logs.jsonl").exists()
        assert (new / ".data" / "tracks.json").read_text() == '{"A1": {"title": "Été"}}'
    finally:
        init_logger("")


def test_move_conflict_asks_then_overwrites_on_confirm(tmp_path: Path) -> None:
    old = _data_root(tmp_path, "old")
    new = _data_root(tmp_path, "new")
    (new / ".data" / "tracks.json").write_text('{"OLD": {}}')
    screen = _Screen(old)
    try:
        with patch(_SAVE_CONFIG) as save_config:
            _pick(screen, new)
            assert screen._view == "maintenance_confirm"
            assert screen._modify_cursor == CONFIRM_CANCEL  # cursor on "Annuler"
            assert screen._maintenance_message == MAINT_MOVE_CONFLICT
            assert screen._maintenance_confirm_label == MAINT_MOVE_OVERWRITE
            assert (old / ".data" / "tracks.json").exists()  # nothing moved yet
            save_config.assert_not_called()

            screen._confirm_maintenance()

        assert (new / ".data" / "tracks.json").read_text() == '{"A1": {"title": "Été"}}'
        assert screen.app.stores_detached is True
        assert screen.events.count("save_all") == 2
    finally:
        init_logger("")


def test_move_conflict_cancel_leaves_both_folders(tmp_path: Path) -> None:
    old = _data_root(tmp_path, "old")
    new = _data_root(tmp_path, "new")
    screen = _Screen(old)
    with patch(_SAVE_CONFIG) as save_config:
        _pick(screen, new)
    # Cancel = the confirm view simply goes back: nothing else ran.
    save_config.assert_not_called()
    assert (old / ".data" / "tracks.json").read_text() == '{"A1": {"title": "Été"}}'
    assert (new / ".data" / "tracks.json").exists()
    assert screen.app.stores_detached is False


def test_move_failure_shows_error_and_keeps_stores_attached(tmp_path: Path) -> None:
    old = _data_root(tmp_path, "playlists")
    screen = _Screen(old)
    with patch(_SAVE_CONFIG):
        _pick(screen, tmp_path)  # refused: source would be overwritten by itself
    assert screen.results == [MAINT_MOVE_ERROR]
    assert screen.app.stores_detached is False
    assert (old / ".data" / "tracks.json").exists()
