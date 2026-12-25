"""Pilot tests for MenuScreen flows: confirmations, prompts, robustness."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from textual.app import App

from music_manager.core.config import Paths
from music_manager.services.albums import Albums
from music_manager.services.tracks import Tracks
from music_manager.ui import app as app_module
from music_manager.ui.screens.menu import MenuScreen

# ── Helpers ─────────────────────────────────────────────────────────────────


class _TestApp(App):
    """Minimal app hosting a MenuScreen with real stores in a temp dir."""

    CSS_PATH = app_module._CSS_PATH  # noqa: SLF001

    def __init__(self, screen: MenuScreen) -> None:
        super().__init__()
        self._menu = screen
        self.apple = None
        self.restart_requested = False

    def on_mount(self) -> None:
        self.push_screen(self._menu)


def _menu(tmp_path: Path) -> tuple[MenuScreen, Tracks]:
    paths = Paths(str(tmp_path))
    Path(paths.tracks_path).parent.mkdir(parents=True, exist_ok=True)
    tracks = Tracks(paths.tracks_path)
    tracks.add("A1", {"title": "Song", "artist": "Artist", "deezer_id": 1})
    albums = Albums(paths.albums_path)
    screen = MenuScreen(
        tracks_count=1,
        albums_count=1,
        identified_count=1,
        tracks_store=tracks,
        albums_store=albums,
        paths=paths,
        requests_path=str(tmp_path / "requests" / "requests.csv"),
        playlists_dir=str(tmp_path / "playlists"),
    )
    return screen, tracks


def _body(screen: MenuScreen) -> str:
    return str(screen.query_one("#menu-body").render())


def _help(screen: MenuScreen) -> str:
    return str(screen.query_one("#menu-help").render())


# ── Maintenance: delete all ────────────────────────────────────────────────


async def test_delete_all_enter_on_fresh_confirm_does_not_delete(tmp_path: Path) -> None:
    """Enter right after opening the destructive confirm cancels (no data loss)."""
    screen, _ = _menu(tmp_path)
    app = _TestApp(screen)
    with patch("music_manager.options.maintenance.delete_all") as delete_all:
        async with app.run_test(size=(80, 30)) as pilot:
            screen._switch_view("maintenance")
            screen._run_maintenance("delete_all")
            await pilot.pause()
            body = _body(screen)
            assert "Supprimer toutes les données" in body
            assert "❯ Annuler" in body
            await pilot.press("enter")
            await pilot.pause()
            assert screen._view == "maintenance"
        delete_all.assert_not_called()


async def test_delete_all_requires_explicit_choice(tmp_path: Path) -> None:
    """Deletion happens only after moving to "Supprimer" and confirming."""
    screen, _ = _menu(tmp_path)
    app = _TestApp(screen)
    with patch("music_manager.options.maintenance.delete_all") as delete_all:
        async with app.run_test(size=(80, 30)) as pilot:
            screen._switch_view("maintenance")
            screen._run_maintenance("delete_all")
            await pilot.press("down")
            assert "❯ Supprimer" in _body(screen)
            await pilot.press("enter")
            await pilot.pause()
        delete_all.assert_called_once()


async def test_delete_all_escape_cancels(tmp_path: Path) -> None:
    """Esc on the confirm returns to maintenance without deleting."""
    screen, _ = _menu(tmp_path)
    app = _TestApp(screen)
    with patch("music_manager.options.maintenance.delete_all") as delete_all:
        async with app.run_test(size=(80, 30)) as pilot:
            screen._switch_view("maintenance")
            screen._run_maintenance("delete_all")
            await pilot.press("down", "escape")
            await pilot.pause()
            assert screen._view == "maintenance"
        delete_all.assert_not_called()


# ── Modify: delete track / unmatched ───────────────────────────────────────


async def test_modify_delete_default_is_cancel(tmp_path: Path) -> None:
    """Delete confirm starts on Annuler: Enter keeps the track."""
    screen, tracks = _menu(tmp_path)
    app = _TestApp(screen)
    with patch("music_manager.services.apple.delete_tracks") as delete_tracks:
        async with app.run_test(size=(80, 30)) as pilot:
            screen._modify_selected_track = SimpleNamespace(
                title="Song", artist="Artist", apple_id="A1"
            )
            screen._modify_selected_album = None
            screen._modify_show_delete_confirm()
            await pilot.pause()
            assert "❯ Annuler" in _body(screen)
            await pilot.press("enter")
            await pilot.pause()
        delete_tracks.assert_not_called()
    assert tracks.get_by_apple_id("A1") is not None


async def test_modify_delete_explicit_choice_deletes(tmp_path: Path) -> None:
    """Down + Enter deletes the track and keeps store indexes consistent."""
    screen, tracks = _menu(tmp_path)
    app = _TestApp(screen)
    with patch("music_manager.services.apple.delete_tracks") as delete_tracks:
        async with app.run_test(size=(80, 30)) as pilot:
            screen._modify_selected_track = SimpleNamespace(
                title="Song", artist="Artist", apple_id="A1"
            )
            screen._modify_selected_album = None
            screen._modify_show_delete_confirm()
            await pilot.press("down")
            assert "❯ Supprimer" in _body(screen)
            await pilot.press("enter")
            await pilot.pause()
        delete_tracks.assert_called_once_with(["A1"])
    assert tracks.get_by_apple_id("A1") is None


async def test_unmatched_default_keeps_tracks(tmp_path: Path) -> None:
    """Unmatched tracks after an edition change are kept by default."""
    screen, tracks = _menu(tmp_path)
    app = _TestApp(screen)
    unmatched = [SimpleNamespace(title="Song", artist="Artist", apple_id="A1")]
    with patch("music_manager.services.apple.delete_tracks") as delete_tracks:
        async with app.run_test(size=(80, 30)) as pilot:
            screen._on_modify_done_with_unmatched(True, "", unmatched)
            await pilot.pause()
            assert "❯ Conserver" in _body(screen)
            await pilot.press("down", "up")
            assert "❯ Conserver" in _body(screen)
            await pilot.press("enter")
            await pilot.pause()
        delete_tracks.assert_not_called()
    assert tracks.get_by_apple_id("A1") is not None


# ── Quit / import prompts ──────────────────────────────────────────────────


async def test_escape_on_main_asks_before_quitting(tmp_path: Path) -> None:
    """First Esc shows a question; Esc again stays; Enter quits."""
    screen, _ = _menu(tmp_path)
    app = _TestApp(screen)
    async with app.run_test(size=(80, 30)) as pilot:
        await pilot.press("escape")
        assert "Quitter" in _help(screen)
        assert app.is_running
        await pilot.press("escape")
        assert "Quitter" not in _help(screen)
        await pilot.press("escape", "enter")
        await pilot.pause()
    assert not app.is_running


async def test_import_escape_asks_then_resumes(tmp_path: Path) -> None:
    """Esc during import only asks; second Esc resumes without cancelling."""
    screen, _ = _menu(tmp_path)
    app = _TestApp(screen)
    async with app.run_test(size=(80, 30)) as pilot:
        screen._view = "importing"
        screen._cancel_requested = False
        await pilot.press("escape")
        assert "Interrompre" in _help(screen)
        assert screen._cancel_requested is False
        await pilot.press("escape")
        assert screen._cancel_requested is False
        await pilot.press("escape", "enter")
        assert screen._cancel_requested is True


async def test_import_stopped_keeps_lines_and_shows_error(tmp_path: Path) -> None:
    """A crashed import shows an error, not a green 'Aucune action'."""
    from music_manager.ui.render import render_import_line  # noqa: PLC0415

    screen, _ = _menu(tmp_path)
    app = _TestApp(screen)
    async with app.run_test(size=(80, 30)) as pilot:
        screen._import_lines = [render_import_line(0, 2, "Song", "Artist", "done")]
        screen._on_import_stopped("error", "L'import a échoué")
        await pilot.pause()
        body = _body(screen)
        assert "Song" in body
        assert "✗ L'import a échoué" in body
        assert "Aucune action" not in body
        assert screen._view == "summary"


# ── Robustness ──────────────────────────────────────────────────────────────


async def test_save_all_disk_full_notifies_and_keeps_dirty(tmp_path: Path) -> None:
    """OSError on save → no crash, user notified, store still dirty for retry."""
    screen, tracks = _menu(tmp_path)
    app = _TestApp(screen)
    async with app.run_test(size=(80, 30)) as pilot:
        tracks.update("A1", {"title": "Changed"})
        with (
            patch("music_manager.services.tracks.save_json", side_effect=OSError("full")),
            patch.object(app, "notify") as notify,
        ):
            screen._save_all()
        await pilot.pause()
        notify.assert_called_once()
        assert tracks._dirty is True  # noqa: SLF001


async def test_move_data_oserror_shows_error(tmp_path: Path) -> None:
    """move_data raising OSError shows an error state, no restart."""
    screen, _ = _menu(tmp_path)
    app = _TestApp(screen)
    async with app.run_test(size=(80, 30)) as pilot:
        with (
            patch("music_manager.core.setup.choose_data_root", return_value="/elsewhere"),
            patch("music_manager.options.maintenance.move_data", side_effect=OSError("ro")),
            patch.object(app, "suspend"),
        ):
            screen._show_move_data_input()
        await pilot.pause()
        assert "✗" in _body(screen)
        assert app.restart_requested is False


async def test_restart_sets_flag_and_exits_without_exec(tmp_path: Path) -> None:
    """FLAG-ONLY: the screen sets app.restart_requested and exits, no exec.

    This does NOT prove the app restarts: the re-launch is wired in
    __main__ (reads app.restart_requested after run()) and is tested there.
    """
    screen, _ = _menu(tmp_path)
    app = _TestApp(screen)
    with patch("os.execvp") as execvp:
        async with app.run_test(size=(80, 30)) as pilot:
            screen._restart_app()
            await pilot.pause()
        execvp.assert_not_called()
    assert app.restart_requested is True


@pytest.mark.parametrize("width", [30, 40, 44, 60, 80, 160])
async def test_main_menu_renders_at_any_width(tmp_path: Path, width: int) -> None:
    """Header, body and hints fit the content column (cells, CJK included)."""
    from rich.cells import cell_len  # noqa: PLC0415

    from music_manager.ui.render import content_width  # noqa: PLC0415

    screen, tracks = _menu(tmp_path)
    tracks.add("A2", {"title": "夜に駆ける", "artist": "YOASOBI", "album": "THE BOOK"})
    app = _TestApp(screen)
    async with app.run_test(size=(width, 30)) as pilot:
        await pilot.pause()
        limit = content_width() + 2  # hint bar may use the right margin
        for region in ("#menu-header", "#menu-body", "#menu-help"):
            for line in str(screen.query_one(region).render()).split("\n"):
                assert cell_len(line) <= limit, (region, line)
        assert "Outils" in _body(screen)
        screen._switch_view("tools")
        await pilot.pause()
        header_text = str(screen.query_one("#menu-header").render())
        for line in header_text.split("\n"):
            assert cell_len(line) <= content_width()
        assert "Outils" in header_text


async def test_resize_rerenders_non_menu_view(tmp_path: Path) -> None:
    """Resizing re-renders the current view (here: help), not only menus."""
    from rich.cells import cell_len  # noqa: PLC0415

    screen, _ = _menu(tmp_path)
    app = _TestApp(screen)
    async with app.run_test(size=(100, 40)) as pilot:
        screen._switch_view("help")
        await pilot.pause()
        wide_rule = str(screen.query_one("#menu-header").render()).split("\n")[-1]
        await pilot.resize_terminal(50, 40)
        await pilot.pause()
        narrow_rule = str(screen.query_one("#menu-header").render()).split("\n")[-1]
        assert cell_len(narrow_rule) < cell_len(wide_rule)
        assert cell_len(narrow_rule) <= 50 - 4
        for line in _body(screen).split("\n"):
            assert cell_len(line) <= 50
        assert screen._view == "help"


async def test_resize_survives_cleared_state(tmp_path: Path) -> None:
    """A builder reading cleared state must not crash on resize."""
    screen, _ = _menu(tmp_path)
    app = _TestApp(screen)
    async with app.run_test(size=(80, 30)) as pilot:
        state = {"result": SimpleNamespace(label="ok")}
        screen._set_body(lambda: state["result"].label)
        state["result"] = None  # flow cleared its state after showing it
        await pilot.resize_terminal(60, 30)
        await pilot.pause()
        assert screen.is_attached


async def test_identify_escape_asks_then_resumes(tmp_path: Path) -> None:
    """Esc during identify asks first; Enter confirms; Esc resumes."""
    screen, _ = _menu(tmp_path)
    app = _TestApp(screen)
    async with app.run_test(size=(80, 30)) as pilot:
        screen._view = "identifying"
        screen._cancel_requested = False
        await pilot.press("escape")
        assert "Interrompre" in _help(screen)
        assert screen._cancel_requested is False
        await pilot.press("escape")
        assert screen._cancel_requested is False
        assert "interrompre" in _help(screen)
        await pilot.press("escape", "enter")
        assert screen._cancel_requested is True


def test_interrupt_hints_shown_while_working() -> None:
    """Import and identify hint bars tell how to interrupt."""
    from music_manager.ui.text import HELP_IDENTIFY, HELP_IMPORT  # noqa: PLC0415

    assert ("esc", "interrompre") in HELP_IMPORT
    assert ("esc", "interrompre") in HELP_IDENTIFY


def test_accept_all_uses_recommended_candidate() -> None:
    """'Tout accepter' picks the same candidate as the 'recommandé' label."""
    from typing import cast  # noqa: PLC0415

    from music_manager.core.models import PendingTrack  # noqa: PLC0415
    from music_manager.ui.screens._review import ReviewMixin  # noqa: PLC0415

    class _Review(ReviewMixin):
        def _execute_review_decisions(self) -> None:
            self.executed = True

    review = cast(_Review, object.__new__(_Review))
    wanted = {"title": "Song", "album": {"title": "Discovery"}}
    pending = PendingTrack(
        reason="ambiguous",
        csv_title="Song",
        csv_artist="Artist",
        csv_album="Discovery",
        candidates=[{"title": "Song", "album": {"title": "Live"}}, wanted],
    )
    review._batch_accept_all([pending])
    assert review._accepted == [(pending, "candidate", wanted)]
    assert review.executed is True


async def test_checks_auto_continue_only_when_all_ok() -> None:
    """Checks screen continues by itself when everything passed, waits otherwise."""
    from music_manager.ui.screens.checks import ChecksScreen  # noqa: PLC0415

    class _ChecksApp(App):
        CSS_PATH = app_module._CSS_PATH  # noqa: SLF001

        def __init__(self, warn: bool) -> None:
            super().__init__()
            self.continued = 0
            self._warn = warn

        def on_mount(self) -> None:
            screen = ChecksScreen()
            screen._run_checks = lambda: None  # type: ignore[method-assign]
            self.push_screen(screen)

        def on_checks_done(self, first_launch: bool) -> None:  # noqa: ARG002
            self.continued += 1

    for warn, expected in ((False, 1), (True, 0)):
        app = _ChecksApp(warn)
        async with app.run_test(size=(80, 30)) as pilot:
            screen = app.screen
            assert isinstance(screen, ChecksScreen)
            if warn:
                screen._add_warn("Deezer", "indisponible")
            screen._on_checks_done()
            if expected:
                for _ in range(60):  # wait on state, not a fixed delay
                    if app.continued:
                        break
                    await pilot.pause(0.02)
            else:
                await pilot.pause(0.6)  # nothing may happen: needs the full delay
            assert app.continued == expected


async def test_checks_enter_during_auto_continue_continues_once() -> None:
    """Enter within the auto-continue delay + the timer → next screen once."""
    from music_manager.ui.screens.checks import ChecksScreen  # noqa: PLC0415

    class _ChecksApp(App):
        CSS_PATH = app_module._CSS_PATH  # noqa: SLF001

        def __init__(self) -> None:
            super().__init__()
            self.continued = 0

        def on_mount(self) -> None:
            screen = ChecksScreen()
            screen._run_checks = lambda: None  # type: ignore[method-assign]
            self.push_screen(screen)

        def on_checks_done(self, first_launch: bool) -> None:  # noqa: ARG002
            self.continued += 1

    app = _ChecksApp()
    async with app.run_test(size=(80, 30)) as pilot:
        screen = app.screen
        assert isinstance(screen, ChecksScreen)
        screen._on_checks_done()
        await pilot.press("enter")
        await pilot.press("enter")
        await pilot.pause(0.6)
        assert app.continued == 1


def test_batch_accept_text_matches_behaviour() -> None:
    """'Tout accepter' hint describes the recommended pick it really applies."""
    from music_manager.ui.text import REVIEW_BATCH_ALL, REVIEW_BATCH_OPTIONS  # noqa: PLC0415

    hint = dict(REVIEW_BATCH_OPTIONS)[REVIEW_BATCH_ALL]
    assert "recommandée" in hint
    assert "première" not in hint
