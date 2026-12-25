"""Découverte UI: menu entry, preview, run, summary, settings (pilot + render)."""

import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from rich.cells import cell_len
from textual.app import App

from music_manager.core.config import Paths
from music_manager.services.albums import Albums
from music_manager.services.tracks import Tracks
from music_manager.ui import app as app_module
from music_manager.ui import render
from music_manager.ui.render import (
    content_width,
    discovery_badge,
    discovery_reason,
    hints,
    render_discovery_blocked,
    render_discovery_preview,
    render_discovery_progress,
    render_discovery_settings,
    render_discovery_summary,
    set_terminal_width,
)
from music_manager.ui.screens.menu import MenuScreen
from music_manager.ui.text import (
    DISCOVERY_BLOCKED,
    DISCOVERY_CANCEL_QUESTION,
    DISCOVERY_CANCELLED,
    DISCOVERY_FAILED,
    DISCOVERY_NO_APPLE,
    DISCOVERY_PREVIEW_FAILED,
    DISCOVERY_WARNINGS,
    HELP_DISCOVERY_PREVIEW,
    HELP_DISCOVERY_SETTINGS,
    MENU_WARN_REMOVAL_BLOCKED,
    MENU_WARN_SCAN_FAILED,
    format_age,
)

OPTIONS = "music_manager.options.discovery"
WAIT = 5.0

# ── Fixtures / helpers ──────────────────────────────────────────────────────


def _counts(**overrides) -> dict:
    counts = {
        "genres": ["Pop", "Rock", "Rap/Hip Hop"],
        "adopted": 3,
        "to_remove": 5,
        "vanished": 0,
        "undecided": 0,
        "deferred": 0,
        "to_import": 3,
        "to_import_per_genre": {"Pop": 1, "Rock": 1, "Rap/Hip Hop": 1},
        "genre_slots": {"Pop": 12, "Rock": 10, "Rap/Hip Hop": 8},
        "deletions_allowed": True,
        "blocked_reason": "",
        "warnings": [],
    }
    counts.update(overrides)
    return counts


def _tracks() -> list[dict]:
    return [
        {
            "genre": "Pop",
            "title": "Je reviens te chercher",
            "artist": "Gilbert Bécaud",
            "year": 1967,
            "reason": {"kind": "related", "seeds": ["Charles Aznavour", "Édith Piaf"]},
        },
        {
            "genre": "Rock",
            "title": "Bohemian Rhapsody",
            "artist": "Queen",
            "year": 1975,
            "reason": {"kind": "seed", "seeds": ["Queen"]},
        },
        {
            "genre": "Rap/Hip Hop",
            "title": "夜に駆ける",
            "artist": "YOASOBI",
            "year": None,
            "reason": {"kind": "related", "seeds": []},
        },
    ]


def _preview(**overrides) -> dict:
    counts = _counts(**overrides)
    return {"counts": counts, "plan": {"to_import": _tracks(), "warnings": counts["warnings"]}}


def _settings() -> dict[str, int]:
    return {"size": 30, "max_imports_per_run": 30}


class _TestApp(App):
    """Minimal app hosting a MenuScreen (real stores in a temp dir)."""

    CSS_PATH = app_module._CSS_PATH  # noqa: SLF001

    def __init__(self, screen: MenuScreen, *, apple: object = None) -> None:
        super().__init__()
        self._menu = screen
        self.apple = apple if apple is not None else MagicMock(name="apple")
        self.restart_requested = False
        self.scan_failed = False
        self.last_sync = None
        self.lock_refusal = ""

    def on_mount(self) -> None:
        self.push_screen(self._menu)


def _menu(tmp_path: Path) -> MenuScreen:
    paths = Paths(str(tmp_path))
    Path(paths.tracks_path).parent.mkdir(parents=True, exist_ok=True)
    tracks = Tracks(paths.tracks_path)
    tracks.add("A1", {"title": "Song", "artist": "Artist", "deezer_id": 1})
    return MenuScreen(
        tracks_count=1,
        albums_count=1,
        identified_count=1,
        tracks_store=tracks,
        albums_store=Albums(paths.albums_path),
        paths=paths,
        requests_path=str(tmp_path / "requests" / "requests.csv"),
        playlists_dir=str(tmp_path / "playlists"),
    )


def _body(screen: MenuScreen) -> str:
    return str(screen.query_one("#menu-body").render())


def _help(screen: MenuScreen) -> str:
    return str(screen.query_one("#menu-help").render())


async def _until(pilot, predicate, timeout: float = WAIT) -> None:
    """Let workers + call_from_thread land until predicate() holds."""
    loops = int(timeout / 0.02)
    for _ in range(loops):
        await pilot.pause(0.02)
        if predicate():
            return
    raise AssertionError("condition not reached")


def _select_discovery(screen: MenuScreen) -> None:
    """Put the main-menu cursor on "Découverte" and press it."""
    keys = [item[0] if item else None for item in screen._items]
    screen._cursor = screen._selectable.index(keys.index("discovery"))
    screen.action_select()


@pytest.fixture(autouse=True)
def _no_last_run():
    """Menu badge reads discovery.json: default to "never run"."""
    with patch(f"{OPTIONS}.last_run", return_value={}):
        yield


@pytest.fixture(autouse=True)
def _restore_width():
    """Pilot apps record their size as terminal width (module global): reset it."""
    yield
    set_terminal_width(80)


# ── Pure helpers ────────────────────────────────────────────────────────────


def test_format_age_buckets() -> None:
    assert format_age(-5) == "à l'instant"
    assert format_age(0) == "à l'instant"
    assert format_age(59) == "à l'instant"
    assert format_age(60) == "il y a 1 min"
    assert format_age(3599) == "il y a 59 min"
    assert format_age(3600) == "il y a 1 h"
    assert format_age(86399) == "il y a 23 h"
    assert format_age(3 * 86400 + 5) == "il y a 3 j"


def test_discovery_badge_counts_and_age() -> None:
    now = datetime(2026, 12, 25, 12, 0, tzinfo=UTC)
    at = (now - timedelta(days=3, hours=1)).isoformat()
    assert discovery_badge({"at": at, "playlist_count": 28}, now) == "28 titres · il y a 3 j"
    assert discovery_badge({"at": at, "playlist_count": 1}, now) == "1 titre · il y a 3 j"
    assert discovery_badge({"at": at, "playlist_count": 0}, now) == "0 titre · il y a 3 j"


def test_discovery_badge_edge_cases() -> None:
    now = datetime(2026, 12, 25, 12, 0, tzinfo=UTC)
    assert discovery_badge({}, now) == "nouveau"
    assert discovery_badge({"at": "not a date"}, now) == "nouveau"
    assert discovery_badge({"at": None, "playlist_count": 3}, now) == "nouveau"
    # Playlist rebuild failed (None) → age only; naive timestamp read as UTC.
    naive = (now - timedelta(minutes=5)).replace(tzinfo=None).isoformat()
    assert discovery_badge({"at": naive, "playlist_count": None}, now) == "il y a 5 min"
    # Clock skew (future timestamp) never shows a negative age.
    future = (now + timedelta(hours=2)).isoformat()
    assert discovery_badge({"at": future, "playlist_count": True}, now) == "à l'instant"


def test_discovery_reason_variants() -> None:
    assert discovery_reason({"kind": "related", "seeds": ["A", "B", "C"]}) == "proche de A, B"
    assert discovery_reason({"kind": "related", "seeds": []}) == "proche de tes artistes"
    assert discovery_reason({"kind": "seed", "seeds": ["Queen"]}) == "un artiste que tu écoutes"
    assert discovery_reason({"kind": "other"}) == ""
    assert discovery_reason(None) == ""
    assert discovery_reason("related") == ""


# ── Render at widths (no line overflows the column) ─────────────────────────


def _renders() -> dict[str, object]:
    long_title = "Une chanson au titre vraiment très long — version intégrale remasterisée"
    tracks = [*_tracks(), {"title": long_title, "artist": "A" * 60, "genre": "G" * 40}]
    failed = [
        {"title": "Titre", "artist": "Artiste", "detail": "youtube_blocked"},
        {"isrc": "FR0000000001", "reason": "deezer_unavailable"},
        *[{"title": f"T{index}", "artist": "X", "detail": "zzz"} for index in range(10)],
    ]
    warnings = list(DISCOVERY_WARNINGS)
    return {
        "preview": lambda: render_discovery_preview(_counts(warnings=warnings), tracks, 1),
        "preview_empty": lambda: render_discovery_preview(_counts(genres=[]), [], 0),
        "blocked": lambda: render_discovery_blocked("name_collision", warnings),
        "progress": lambda: render_discovery_progress(
            {
                "phase": "import",
                "current": 3,
                "total": 10,
                "current_title": long_title,
                "failed": [{}],
            },
            cancelling=True,
            waiting="YouTube limite les téléchargements — nouvel essai dans 2min",
        ),
        "summary": lambda: render_discovery_summary(
            {
                "summary": {
                    "imported": 4,
                    "removed": 2,
                    "adopted": 1,
                    "vanished": 1,
                    "kept_undecided": 3,
                    "playlist_count": None,
                    "warnings": warnings,
                },
                "failed": failed,
            }
        ),
        "settings": lambda: render_discovery_settings(
            [("Taille de la playlist", 30, 1, 200, 30), ("Imports max", 200, 1, 200, 30)],
            0,
            "12",
            "Choisis un nombre entre 1 et 200.",
        ),
    }


@pytest.mark.parametrize("width", [44, 80, 160])
@pytest.mark.parametrize("name", list(_renders()))
def test_discovery_renders_fit_the_column(width: int, name: str) -> None:
    set_terminal_width(width)
    try:
        rendered = _renders()[name]()  # type: ignore[operator]
        assert rendered.plain.strip()
        for line in rendered.plain.split("\n"):
            assert cell_len(line) <= content_width(), (name, width, line)
        for pairs in (HELP_DISCOVERY_PREVIEW, HELP_DISCOVERY_SETTINGS):
            assert cell_len(hints(pairs).plain) <= content_width() + render.RIGHT_MARGIN
    finally:
        set_terminal_width(80)


def test_preview_render_content() -> None:
    set_terminal_width(120)
    try:
        text = render_discovery_preview(_counts(), _tracks(), 0).plain
    finally:
        set_terminal_width(80)
    assert "Garder 3 · Remplacer 5 · Ajouter 3" in text
    assert "gardés : aimés ou ajoutés à une playlist" in text
    assert "Je reviens te chercher — Gilbert Bécaud · Pop · 1967" in text
    assert "proche de Charles Aznavour, Édith Piaf" in text
    assert "un artiste que tu écoutes" in text
    assert "夜に駆ける — YOASOBI · Rap/Hip Hop" in text
    assert "proche de tes artistes" in text
    assert "Genres" in text and "Au programme" in text


def test_preview_counts_drop_zero_parts_and_wrap_when_narrow() -> None:
    first_run = render_discovery_preview(_counts(adopted=0, to_remove=0), _tracks(), 0).plain
    assert "Ajouter 3" in first_run
    assert "Garder" not in first_run and "Remplacer" not in first_run
    assert "aimés ou ajoutés" not in first_run
    nothing = render_discovery_preview(_counts(adopted=0, to_remove=0, to_import=0), [], 0)
    assert "Rien à changer pour l'instant" in nothing.plain
    set_terminal_width(44)
    try:
        narrow = render_discovery_preview(_counts(), _tracks(), 0).plain.split("\n")
    finally:
        set_terminal_width(80)
    assert narrow[0].strip() == "Garder 3 · Remplacer 5 · Ajouter 3"
    set_terminal_width(30)
    try:
        tiny = render_discovery_preview(_counts(), _tracks(), 0).plain.split("\n")
    finally:
        set_terminal_width(80)
    assert tiny[0].strip() == "Garder 3"
    assert tiny[1].strip() == "Remplacer 5"
    assert tiny[2].strip() == "Ajouter 3"


def test_preview_undecided_deferred_and_no_genres() -> None:
    text = render_discovery_preview(_counts(undecided=2, deferred=1), _tracks(), 0).plain
    assert "2 titres encore à l'essai : ils restent" in text
    assert "1 titre gardé en attendant un remplaçant" in text
    empty = render_discovery_preview(_counts(genres=[], to_import=0), [], 0).plain
    assert "Pas encore assez d'écoutes" in empty
    assert "Au programme" not in empty


def test_blocked_render_explains_what_to_do() -> None:
    text = " ".join(render_discovery_blocked("name_collision").plain.split())
    assert "Tu as déjà une playlist « Découverte » : renomme-la" in text
    unknown = render_discovery_blocked("???").plain
    assert "ne peut pas être mise à jour" in unknown


def test_progress_render_steps() -> None:
    text = render_discovery_progress(
        {"phase": "import", "current": 2, "total": 4, "current_title": "Queen — Bohemian"},
        cancelling=False,
        waiting="",
    ).plain
    assert "✓ Lecture de ta bibliothèque" in text
    assert "✓ Choix des titres" in text
    assert "… Ajout des nouveaux titres" in text
    assert "2/4" in text and "50 %" in text
    assert "Queen — Bohemian" in text
    assert "· Mise à jour de la playlist" in text
    # Unknown / missing phase → first step running, nothing crashes.
    first = render_discovery_progress({}, cancelling=False, waiting="").plain
    assert "… Lecture de ta bibliothèque" in first


def test_summary_render_full() -> None:
    text = render_discovery_summary(
        {
            "summary": {
                "imported": 4,
                "removed": 2,
                "adopted": 1,
                "playlist_count": 30,
                "warnings": ["favorites_unavailable"],
                "cancelled": False,
            },
            "failed": [{"title": "Titre", "artist": "Artiste", "detail": "youtube_blocked"}],
        }
    ).plain
    assert "4 ajoutés · 2 retirés · 1 gardé · 1 échec" in text
    assert "La playlist compte 30 titres" in text
    assert "Je n'ai pas pu lire tes favoris" in text
    assert "Titre — Artiste" in text and "téléchargement refusé" in text


def test_summary_render_edge_cases() -> None:
    assert DISCOVERY_FAILED in render_discovery_summary(None).plain
    assert DISCOVERY_FAILED in render_discovery_summary({"summary": None}).plain
    cancelled = render_discovery_summary(
        {"summary": {"cancelled": True, "imported": 0}, "failed": []}
    ).plain
    assert DISCOVERY_CANCELLED in cancelled
    assert "Rien n'a changé" not in cancelled
    blocked = render_discovery_summary(
        {"summary": {"blocked_reason": "name_collision", "warnings": ["name_collision"]}}
    ).plain
    assert "renomme-la" in " ".join(blocked.split())
    playlist_failed = render_discovery_summary(
        {"summary": {"imported": 1, "playlist_count": None}, "failed": []}
    ).plain
    assert "n'a pas pu être mise à jour" in " ".join(playlist_failed.split())
    deezer = render_discovery_summary(
        {"summary": {"imported": 0}, "failed": [{"title": "T", "detail": "deezer_unavailable"}]}
    ).plain
    assert "Deezer ne répond pas" in deezer


def test_summary_lists_at_most_eight_failures() -> None:
    failed = [{"title": f"T{index}", "detail": "youtube_not_found"} for index in range(11)]
    text = render_discovery_summary({"summary": {"imported": 0}, "failed": failed}).plain
    assert "T7" in text and "T8" not in text
    assert "et 3 autres" in text


# ── Main menu ───────────────────────────────────────────────────────────────


async def test_menu_entry_shows_new_badge(tmp_path: Path) -> None:
    screen = _menu(tmp_path)
    async with _TestApp(screen).run_test(size=(80, 30)) as pilot:
        await pilot.pause()
        body = _body(screen)
        assert "Découverte" in body
        assert "nouveau" in body


async def test_menu_entry_badge_from_last_run(tmp_path: Path) -> None:
    screen = _menu(tmp_path)
    at = (datetime.now(UTC) - timedelta(days=3, minutes=1)).isoformat()
    with patch(f"{OPTIONS}.last_run", return_value={"at": at, "playlist_count": 28}):
        async with _TestApp(screen).run_test(size=(80, 30)) as pilot:
            await pilot.pause()
            assert "28 titres · il y a 3 j" in _body(screen)


async def test_menu_badge_survives_unreadable_store(tmp_path: Path) -> None:
    screen = _menu(tmp_path)
    with patch(f"{OPTIONS}.last_run", side_effect=OSError("disk")):
        async with _TestApp(screen).run_test(size=(80, 30)) as pilot:
            await pilot.pause()
            assert "Découverte" in _body(screen)


async def test_menu_warning_scan_failed(tmp_path: Path) -> None:
    screen = _menu(tmp_path)
    app = _TestApp(screen)
    app.scan_failed = True
    async with app.run_test(size=(80, 30)) as pilot:
        await pilot.pause()
        assert MENU_WARN_SCAN_FAILED in _body(screen)


async def test_menu_warning_removal_blocked(tmp_path: Path) -> None:
    screen = _menu(tmp_path)
    app = _TestApp(screen)
    app.last_sync = SimpleNamespace(removal_blocked=True)
    async with app.run_test(size=(80, 30)) as pilot:
        await pilot.pause()
        body = _body(screen)
        assert MENU_WARN_REMOVAL_BLOCKED in body
        # The cursor still works below the warning.
        assert "❯" in body


async def test_menu_no_warning_when_sync_ok(tmp_path: Path) -> None:
    screen = _menu(tmp_path)
    app = _TestApp(screen)
    app.last_sync = SimpleNamespace(removal_blocked=False)
    async with app.run_test(size=(80, 30)) as pilot:
        await pilot.pause()
        body = _body(screen)
        assert MENU_WARN_REMOVAL_BLOCKED not in body
        assert MENU_WARN_SCAN_FAILED not in body


# ── Preview ─────────────────────────────────────────────────────────────────


async def test_preview_shows_plan(tmp_path: Path) -> None:
    screen = _menu(tmp_path)
    with (
        patch(f"{OPTIONS}.preview", return_value=_preview()) as preview,
        patch(f"{OPTIONS}.get_settings", return_value=_settings()),
    ):
        async with _TestApp(screen).run_test(size=(100, 60)) as pilot:
            await pilot.pause()
            _select_discovery(screen)
            await _until(pilot, lambda: screen._view == "discovery_preview")
            body = _body(screen)
            assert "Garder 3 · Remplacer 5 · Ajouter 3" in body
            assert "aimés ou ajoutés à une playlist" in body
            assert "Je reviens te chercher" in body
            assert "proche de Charles Aznavour, Édith Piaf" in body
            assert "lancer" in _help(screen) and "réglages" in _help(screen)
        preview.assert_called_once()
        args = preview.call_args.args
        assert args[0] is screen._paths
        assert args[1] is screen._tracks_store


async def test_preview_cursor_moves_over_tracks(tmp_path: Path) -> None:
    screen = _menu(tmp_path)
    with (
        patch(f"{OPTIONS}.preview", return_value=_preview()),
        patch(f"{OPTIONS}.get_settings", return_value=_settings()),
    ):
        async with _TestApp(screen).run_test(size=(100, 60)) as pilot:
            await pilot.pause()
            _select_discovery(screen)
            await _until(pilot, lambda: screen._view == "discovery_preview")
            assert "❯ Je reviens te chercher" in _body(screen)
            await pilot.press("down")
            assert "❯ Bohemian Rhapsody" in _body(screen)
            await pilot.press("up", "up")
            assert "❯ 夜に駆ける" in _body(screen)


async def test_preview_worker_does_not_block_ui(tmp_path: Path) -> None:
    """While Deezer is slow, the UI answers keys; a late result is ignored."""
    screen = _menu(tmp_path)
    release = threading.Event()
    started = threading.Event()

    def slow_preview(*_args, **_kwargs):
        started.set()
        release.wait(WAIT)
        return _preview()

    with (
        patch(f"{OPTIONS}.preview", side_effect=slow_preview),
        patch(f"{OPTIONS}.get_settings", return_value=_settings()),
    ):
        async with _TestApp(screen).run_test(size=(80, 30)) as pilot:
            await pilot.pause()
            _select_discovery(screen)
            await _until(pilot, started.is_set)
            assert screen._view == "discovery_loading"
            assert "Je prépare" in _body(screen)
            await pilot.press("escape")
            assert screen._view == "main"
            release.set()
            await pilot.app.workers.wait_for_complete()  # the stale preview lands…
            await pilot.pause()
            assert screen._view == "main"  # …and is ignored


async def test_preview_blocked_name_collision(tmp_path: Path) -> None:
    screen = _menu(tmp_path)
    blocked = _preview(blocked_reason="name_collision", warnings=["name_collision"])
    with (
        patch(f"{OPTIONS}.preview", return_value=blocked) as preview,
        patch(f"{OPTIONS}.run") as run,
        patch(f"{OPTIONS}.get_settings", return_value=_settings()),
    ):
        async with _TestApp(screen).run_test(size=(100, 40)) as pilot:
            await pilot.pause()
            _select_discovery(screen)
            await _until(pilot, lambda: screen._view == "discovery_blocked")
            body = " ".join(_body(screen).split())
            assert " ".join(DISCOVERY_BLOCKED["name_collision"].split()) in body
            assert "réessayer" in _help(screen)
            # Enter retries the preview — it never launches a refresh.
            await pilot.press("enter")
            await _until(pilot, lambda: preview.call_count == 2)
            await _until(pilot, lambda: screen._view == "discovery_blocked")
        run.assert_not_called()


async def test_preview_warnings_shown_and_launch_allowed(tmp_path: Path) -> None:
    screen = _menu(tmp_path)
    data = _preview(warnings=["favorites_unavailable", "playlist_missing"])
    with (
        patch(f"{OPTIONS}.preview", return_value=data),
        patch(f"{OPTIONS}.get_settings", return_value=_settings()),
    ):
        async with _TestApp(screen).run_test(size=(100, 60)) as pilot:
            await pilot.pause()
            _select_discovery(screen)
            await _until(pilot, lambda: screen._view == "discovery_preview")
            body = " ".join(_body(screen).split())
            assert "Je n'ai pas pu lire tes favoris" in body
            assert "je la recrée, sans rien retirer" in body


async def test_preview_without_apple_music(tmp_path: Path) -> None:
    screen = _menu(tmp_path)
    app = _TestApp(screen)
    app.apple = None
    with patch(f"{OPTIONS}.preview") as preview:
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            _select_discovery(screen)
            await _until(pilot, lambda: screen._view == "discovery_blocked")
            assert " ".join(DISCOVERY_NO_APPLE.split()) in " ".join(_body(screen).split())
        preview.assert_not_called()


async def test_preview_crash_shows_error(tmp_path: Path) -> None:
    screen = _menu(tmp_path)
    with (
        patch(f"{OPTIONS}.preview", side_effect=RuntimeError("boom")),
        patch(f"{OPTIONS}.get_settings", return_value=_settings()),
    ):
        async with _TestApp(screen).run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            _select_discovery(screen)
            await _until(pilot, lambda: screen._view == "discovery_blocked")
            assert DISCOVERY_PREVIEW_FAILED in " ".join(_body(screen).split())
            await pilot.press("escape")
            assert screen._view == "main"


async def test_preview_escape_returns_to_menu_and_saves(tmp_path: Path) -> None:
    screen = _menu(tmp_path)
    with (
        patch(f"{OPTIONS}.preview", return_value=_preview()),
        patch(f"{OPTIONS}.get_settings", return_value=_settings()),
    ):
        async with _TestApp(screen).run_test(size=(100, 40)) as pilot:
            await pilot.pause()
            _select_discovery(screen)
            await _until(pilot, lambda: screen._view == "discovery_preview")
            with patch.object(screen, "_save_all", wraps=screen._save_all) as save_all:
                await pilot.press("escape")
                save_all.assert_called()
            assert screen._view == "main"


# ── Running ─────────────────────────────────────────────────────────────────


async def _open_preview(pilot, screen: MenuScreen) -> None:
    await pilot.pause()
    _select_discovery(screen)
    await _until(pilot, lambda: screen._view == "discovery_preview")


async def test_run_progress_cancel_confirm(tmp_path: Path) -> None:
    """Esc asks, Esc resumes, Esc+Enter cancels: should_cancel turns True."""
    screen = _menu(tmp_path)
    progressed = threading.Event()
    release = threading.Event()
    seen: dict = {}

    def fake_run(paths, tracks_store, albums_store, apple, *, on_progress, should_cancel, force):
        seen["force"] = force
        seen["stores"] = (tracks_store, albums_store)
        on_progress({"phase": "plan"})
        on_progress(
            {
                "phase": "import",
                "current": 1,
                "total": 3,
                "current_title": "Queen — Bohemian Rhapsody",
                "failed": [],
                "cancellable": True,
            }
        )
        progressed.set()
        release.wait(WAIT)
        seen["cancelled"] = should_cancel()
        return {"summary": {"cancelled": True, "imported": 1}, "counts": {}, "failed": []}

    with (
        patch(f"{OPTIONS}.preview", return_value=_preview()),
        patch(f"{OPTIONS}.get_settings", return_value=_settings()),
        patch(f"{OPTIONS}.run", side_effect=fake_run),
    ):
        async with _TestApp(screen).run_test(size=(100, 40)) as pilot:
            await _open_preview(pilot, screen)
            await pilot.press("enter")
            await _until(pilot, progressed.is_set)
            await _until(pilot, lambda: "Bohemian Rhapsody" in _body(screen))
            body = _body(screen)
            assert screen._view == "discovery_running"
            assert "… Ajout des nouveaux titres" in body
            assert "1/3" in body
            assert "interrompre" in _help(screen)
            await pilot.press("escape")
            assert DISCOVERY_CANCEL_QUESTION in _help(screen)
            await pilot.press("escape")
            assert DISCOVERY_CANCEL_QUESTION not in _help(screen)
            assert screen._discovery_cancel is False
            await pilot.press("escape", "enter")
            assert screen._discovery_cancel is True
            assert "Arrêt après le titre en cours" in _body(screen)
            release.set()
            await _until(pilot, lambda: screen._view == "discovery_summary")
            assert DISCOVERY_CANCELLED in _body(screen)
            await pilot.press("escape")
            assert screen._view == "main"
    assert seen["cancelled"] is True
    assert seen["force"] is False
    assert seen["stores"] == (screen._tracks_store, screen._albums_store)


async def test_run_playlist_phase_cannot_be_interrupted(tmp_path: Path) -> None:
    screen = _menu(tmp_path)
    progressed = threading.Event()
    release = threading.Event()

    def fake_run(*_args, on_progress, should_cancel, force, **_kwargs):  # noqa: ARG001
        on_progress({"phase": "playlist", "cancellable": False})
        progressed.set()
        release.wait(WAIT)
        return {"summary": {"imported": 0, "playlist_count": 30}, "counts": {}, "failed": []}

    with (
        patch(f"{OPTIONS}.preview", return_value=_preview()),
        patch(f"{OPTIONS}.get_settings", return_value=_settings()),
        patch(f"{OPTIONS}.run", side_effect=fake_run),
    ):
        async with _TestApp(screen).run_test(size=(100, 40)) as pilot:
            await _open_preview(pilot, screen)
            await pilot.press("enter")
            await _until(pilot, progressed.is_set)
            await _until(pilot, lambda: "… Mise à jour de la playlist" in _body(screen))
            await pilot.press("escape")
            assert DISCOVERY_CANCEL_QUESTION not in _help(screen)
            assert screen._discovery_cancel is False
            release.set()
            await _until(pilot, lambda: screen._view == "discovery_summary")
            assert "La playlist compte 30 titres" in _body(screen)


async def test_run_summary_lists_failures(tmp_path: Path) -> None:
    screen = _menu(tmp_path)
    result = {
        "summary": {"imported": 2, "removed": 1, "adopted": 3, "playlist_count": 30},
        "counts": {},
        "failed": [{"title": "Titre", "artist": "Artiste", "detail": "youtube_not_found"}],
    }
    with (
        patch(f"{OPTIONS}.preview", return_value=_preview()),
        patch(f"{OPTIONS}.get_settings", return_value=_settings()),
        patch(f"{OPTIONS}.run", return_value=result),
    ):
        async with _TestApp(screen).run_test(size=(100, 40)) as pilot:
            await _open_preview(pilot, screen)
            await pilot.press("enter")
            await _until(pilot, lambda: screen._view == "discovery_summary")
            body = _body(screen)
            assert "2 ajoutés · 1 retiré · 3 gardés · 1 échec" in body
            assert "introuvable sur YouTube" in body
            assert "retour" in _help(screen)


async def test_run_crash_shows_error(tmp_path: Path) -> None:
    screen = _menu(tmp_path)
    with (
        patch(f"{OPTIONS}.preview", return_value=_preview()),
        patch(f"{OPTIONS}.get_settings", return_value=_settings()),
        patch(f"{OPTIONS}.run", side_effect=RuntimeError("Failed to initialize ITLibrary")),
    ):
        async with _TestApp(screen).run_test(size=(100, 40)) as pilot:
            await _open_preview(pilot, screen)
            await pilot.press("enter")
            await _until(pilot, lambda: screen._view == "discovery_summary")
            assert DISCOVERY_FAILED in _body(screen)


async def test_run_not_launched_when_blocked_or_nothing_planned(tmp_path: Path) -> None:
    """Blocked → Enter retries; no apple → never runs."""
    screen = _menu(tmp_path)
    app = _TestApp(screen)
    app.apple = None
    with patch(f"{OPTIONS}.run") as run, patch(f"{OPTIONS}.preview") as preview:
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            _select_discovery(screen)
            await _until(pilot, lambda: screen._view == "discovery_blocked")
            await pilot.press("enter")
            await pilot.app.workers.wait_for_complete()
            await pilot.pause()
        run.assert_not_called()
        preview.assert_not_called()


async def test_run_rate_limit_shows_waiting_line(tmp_path: Path) -> None:
    screen = _menu(tmp_path)
    shown = threading.Event()
    release = threading.Event()

    def fake_run(*_args, on_progress, should_cancel, force, **_kwargs):  # noqa: ARG001
        from music_manager.services import youtube  # noqa: PLC0415

        on_progress({"phase": "import", "current": 0, "total": 2})
        callback = youtube._rate_limit_callback  # noqa: SLF001
        assert callback is not None
        callback(120, "")
        shown.set()
        release.wait(WAIT)
        return {"summary": {"imported": 0}, "counts": {}, "failed": []}

    with (
        patch(f"{OPTIONS}.preview", return_value=_preview()),
        patch(f"{OPTIONS}.get_settings", return_value=_settings()),
        patch(f"{OPTIONS}.run", side_effect=fake_run),
    ):
        async with _TestApp(screen).run_test(size=(100, 40)) as pilot:
            await _open_preview(pilot, screen)
            await pilot.press("enter")
            await _until(pilot, shown.is_set)
            await _until(pilot, lambda: "nouvel essai dans 2min" in _body(screen))
            release.set()
            await _until(pilot, lambda: screen._view == "discovery_summary")
    from music_manager.services import youtube  # noqa: PLC0415

    assert youtube._rate_limit_callback is None  # noqa: SLF001


# ── Settings ────────────────────────────────────────────────────────────────


async def _open_settings(pilot, screen: MenuScreen) -> None:
    await _open_preview(pilot, screen)
    await pilot.press("s")
    assert screen._view == "discovery_settings"


async def test_settings_arrows_and_save_recompute_preview(tmp_path: Path) -> None:
    screen = _menu(tmp_path)
    with (
        patch(f"{OPTIONS}.preview", return_value=_preview()) as preview,
        patch(f"{OPTIONS}.get_settings", return_value=_settings()),
        patch(f"{OPTIONS}.update_settings", return_value=_settings()) as update,
    ):
        async with _TestApp(screen).run_test(size=(100, 40)) as pilot:
            await _open_settings(pilot, screen)
            body = _body(screen)
            assert "Taille de la playlist" in body and "‹ 30 ›" in body
            assert "De 1 à 200 titres · 30 par défaut" in body
            await pilot.press("right", "right", "down", "left")
            body = _body(screen)
            assert "‹ 32 ›" in body and "‹ 29 ›" in body
            await pilot.press("enter")
            await _until(pilot, lambda: preview.call_count == 2)
            await _until(pilot, lambda: screen._view == "discovery_preview")
        update.assert_called_once()
        assert update.call_args.args[1] == {"size": 32, "max_imports_per_run": 29}


async def test_settings_typed_value_validated(tmp_path: Path) -> None:
    screen = _menu(tmp_path)
    with (
        patch(f"{OPTIONS}.preview", return_value=_preview()),
        patch(f"{OPTIONS}.get_settings", return_value=_settings()),
        patch(f"{OPTIONS}.update_settings", return_value=_settings()) as update,
    ):
        async with _TestApp(screen).run_test(size=(100, 40)) as pilot:
            await _open_settings(pilot, screen)
            await pilot.press("2", "5", "0")
            assert "‹ 250_ ›" in _body(screen)
            await pilot.press("enter")
            assert "Choisis un nombre entre 1 et 200." in _body(screen)
            assert screen._view == "discovery_settings"
            update.assert_not_called()
            await pilot.press("backspace", "backspace", "backspace", "0")
            await pilot.press("enter")
            assert "Choisis un nombre entre 1 et 200." in _body(screen)
            update.assert_not_called()
            await pilot.press("backspace", "4", "5", "enter")
            await _until(pilot, lambda: update.call_count == 1)
        assert update.call_args.args[1] == {"size": 45, "max_imports_per_run": 30}


async def test_settings_bounds_and_escape_discards(tmp_path: Path) -> None:
    screen = _menu(tmp_path)
    low = {"size": 1, "max_imports_per_run": 200}
    with (
        patch(f"{OPTIONS}.preview", return_value=_preview()) as preview,
        patch(f"{OPTIONS}.get_settings", return_value=low),
        patch(f"{OPTIONS}.update_settings") as update,
    ):
        async with _TestApp(screen).run_test(size=(100, 40)) as pilot:
            await _open_settings(pilot, screen)
            await pilot.press("left", "down", "right")
            body = _body(screen)
            assert "‹ 1 ›" in body and "‹ 200 ›" in body
            await pilot.press("escape")
            assert screen._view == "discovery_preview"
        update.assert_not_called()
        assert preview.call_count == 1


async def test_settings_unchanged_enter_does_not_recompute(tmp_path: Path) -> None:
    screen = _menu(tmp_path)
    with (
        patch(f"{OPTIONS}.preview", return_value=_preview()) as preview,
        patch(f"{OPTIONS}.get_settings", return_value=_settings()),
        patch(f"{OPTIONS}.update_settings") as update,
    ):
        async with _TestApp(screen).run_test(size=(100, 40)) as pilot:
            await _open_settings(pilot, screen)
            await pilot.press("enter")
            assert screen._view == "discovery_preview"
        update.assert_not_called()
        assert preview.call_count == 1


async def test_settings_save_error_stays_on_screen(tmp_path: Path) -> None:
    screen = _menu(tmp_path)
    with (
        patch(f"{OPTIONS}.preview", return_value=_preview()),
        patch(f"{OPTIONS}.get_settings", return_value=_settings()),
        patch(f"{OPTIONS}.update_settings", side_effect=OSError("disk full")),
    ):
        async with _TestApp(screen).run_test(size=(100, 40)) as pilot:
            await _open_settings(pilot, screen)
            await pilot.press("right", "enter")
            assert screen._view == "discovery_settings"
            assert "Réglages non enregistrés" in _body(screen)


async def test_settings_from_blocked_state(tmp_path: Path) -> None:
    screen = _menu(tmp_path)
    blocked = _preview(blocked_reason="name_collision", warnings=["name_collision"])
    with (
        patch(f"{OPTIONS}.preview", return_value=blocked),
        patch(f"{OPTIONS}.get_settings", return_value=_settings()),
    ):
        async with _TestApp(screen).run_test(size=(100, 40)) as pilot:
            await pilot.pause()
            _select_discovery(screen)
            await _until(pilot, lambda: screen._view == "discovery_blocked")
            await pilot.press("s")
            assert screen._view == "discovery_settings"
            await pilot.press("escape")
            assert screen._view == "discovery_blocked"


# ── Screenshots-sized smoke: every view at narrow width ─────────────────────


async def test_views_render_at_narrow_width(tmp_path: Path) -> None:
    screen = _menu(tmp_path)
    with (
        patch(f"{OPTIONS}.preview", return_value=_preview()),
        patch(f"{OPTIONS}.get_settings", return_value=_settings()),
    ):
        async with _TestApp(screen).run_test(size=(44, 30)) as pilot:
            await _open_preview(pilot, screen)
            for line in _body(screen).split("\n"):
                assert cell_len(line) <= content_width()
            await pilot.press("s")
            for line in _body(screen).split("\n"):
                assert cell_len(line) <= content_width()


# ── Wrapping (long French explanations) ─────────────────────────────────────


def test_french_spacing_keeps_guillemets_and_colon_attached() -> None:
    from music_manager.ui.text import french_spacing  # noqa: PLC0415

    assert french_spacing("une playlist « Découverte » : ok") == (
        "une playlist « Découverte » : ok"
    )
    assert french_spacing("") == ""


@pytest.mark.parametrize("width", [30, 44, 60, 80])
def test_blocked_wrap_never_splits_quoted_name(width: int) -> None:
    set_terminal_width(width)
    try:
        lines = render_discovery_blocked("name_collision").plain.split("\n")
    finally:
        set_terminal_width(80)
    assert len(lines) >= 2
    for line in lines:
        assert cell_len(line) <= max(content_width(), 30)
        assert not line.rstrip().endswith("«")
        assert not line.strip().startswith(("»", ":"))


def test_details_wrap_instead_of_cutting_when_narrow() -> None:
    set_terminal_width(44)
    try:
        text = render_discovery_preview(_counts(undecided=2), _tracks(), 0).plain
    finally:
        set_terminal_width(80)
    assert "…" not in text.split("Genres")[0]
    joined = " ".join(text.split())
    assert "gardés : aimés ou ajoutés à une playlist" in joined
    assert "2 titres encore à l'essai : ils restent" in joined


def test_summary_vanished_wording_is_unambiguous() -> None:
    text = render_discovery_summary({"summary": {"vanished": 2}, "failed": []}).plain
    assert "2 titres que tu as supprimés ne sont plus suivis" in " ".join(text.split())


async def test_menu_warning_wraps_at_narrow_width(tmp_path: Path) -> None:
    screen = _menu(tmp_path)
    app = _TestApp(screen)
    app.scan_failed = True
    async with app.run_test(size=(44, 30)) as pilot:
        await pilot.pause()
        body = _body(screen)
        assert MENU_WARN_SCAN_FAILED.split(" : ")[0] in " ".join(body.split())
        assert "…" not in body.split("Découverte")[0]
        for line in body.split("\n"):
            assert cell_len(line) <= content_width()


async def test_settings_from_error_state_returns_to_error(tmp_path: Path) -> None:
    """Esc from settings opened on "Apple Music ne répond pas" shows it again."""
    screen = _menu(tmp_path)
    app = _TestApp(screen)
    app.apple = None
    with patch(f"{OPTIONS}.get_settings", return_value=_settings()):
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            _select_discovery(screen)
            await _until(pilot, lambda: screen._view == "discovery_blocked")
            await pilot.press("s")
            assert screen._view == "discovery_settings"
            await pilot.press("escape")
            assert screen._view == "discovery_blocked"
            assert " ".join(DISCOVERY_NO_APPLE.split()) in " ".join(_body(screen).split())
            assert "Rien à changer" not in _body(screen)
