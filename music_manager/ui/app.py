"""Music Manager — Textual application."""

from pathlib import Path

from textual.app import App

from music_manager.core.config import Paths
from music_manager.services import apple as apple_service
from music_manager.services.albums import Albums
from music_manager.services.apple import Apple
from music_manager.services.tracks import Tracks

# ── Constants ───────────────────────────────────────────────────────────────

_CSS_PATH = Path(__file__).parent / "theme.css"


# ── App ─────────────────────────────────────────────────────────────────────


class MusicApp(App):
    """Main application — manages screens and shared state."""

    TITLE = "Music Manager"
    CSS_PATH = str(_CSS_PATH)

    def __init__(
        self,
        setup_done: bool = False,
        tracks_store: Tracks | None = None,
        albums_store: Albums | None = None,
        paths: Paths | None = None,
        apple: Apple | None = None,
        requests_path: str = "",
        playlists_dir: str = "",
    ) -> None:
        super().__init__()
        self.theme = "ansi-dark"
        self.setup_done = setup_done
        self.tracks_store = tracks_store
        self.albums_store = albums_store
        self.paths = paths
        self.apple = apple
        self.requests_path = requests_path
        self.playlists_dir = playlists_dir
        self.deezer_ok = True
        self.youtube_ok = True
        self.restart_requested = False
        self.stores_detached = False  # data moved: never flush stores to the old folder
        """Set by "move data": __main__ re-launches the app after run() returns."""
        # "" = started normally; "widget_busy" = a widget job holds the lock
        # (the app exits, __main__ shows why). Read by the UI to explain.
        self.lock_refusal = ""
        self.scan_failed = False  # library scan unavailable → no sync this launch
        self.last_sync = None  # pipeline.sync.SyncResult (removal_blocked → warn)

    def on_mount(self) -> None:
        """Start with welcome (first launch) or checks (subsequent)."""
        if not self._acquire_ui_lock():
            self.exit(return_code=3)
            return

        if not self.setup_done:
            from music_manager.ui.screens.welcome import WelcomeScreen  # noqa: PLC0415

            self.push_screen(WelcomeScreen())
        else:
            from music_manager.ui.screens.checks import ChecksScreen  # noqa: PLC0415

            self.push_screen(ChecksScreen(first_launch=False))

    def _acquire_ui_lock(self) -> bool:
        """Advertise that the Textual UI is running. False = must not start.

        The UI lock is taken first, then the widget lock is checked: the
        widget worker does the mirror (its lock, then the UI's), so the two
        can never both proceed. Refused when a widget job holds its lock —
        ``lock_refusal`` tells the caller why. The release is bound to
        process exit via atexit so a Ctrl+C also cleans up.
        """
        if self.paths is None:
            return True
        try:
            from music_manager.cli.lock import (  # noqa: PLC0415
                acquire_lock,
                is_locked,
                release_lock,
            )
        except Exception:  # noqa: BLE001
            return True  # never break the UI for a coordination niceness
        path = self.paths.ui_lock_path
        try:
            acquired = acquire_lock(path)
        except OSError:
            return True
        if acquired and is_locked(self.paths.widget_lock_path):
            release_lock(path)
            self.lock_refusal = "widget_busy"
            return False
        if acquired:
            import atexit  # noqa: PLC0415

            atexit.register(release_lock, path)
        return True

    def on_checks_done(self, first_launch: bool) -> None:
        """Checks passed — go to setup or menu."""
        if first_launch:
            from music_manager.ui.screens.setup import SetupScreen  # noqa: PLC0415

            self.switch_screen(SetupScreen())
        else:
            self._launch_menu_with_background_scan()

    def on_setup_done(self, tracks_total: int, isrc_count: int) -> None:
        """First launch setup complete — go to menu."""
        # Reload tracks store (created during setup)
        if self.paths:
            self.tracks_store = Tracks(self.paths.tracks_path)
            self.albums_store = Albums(self.paths.albums_path)
        self._launch_menu(tracks_total, isrc_count)

    def _launch_menu_with_background_scan(self) -> None:
        """Subsequent launches: scan → sync → menu (data always fresh)."""
        # Scan Apple Music library (blocking, ~2-4s)
        if self.apple and self.tracks_store:
            try:
                self.apple.scan()
            except RuntimeError as exc:  # "Failed to initialize ITLibrary", …
                from music_manager.core.logger import log_event  # noqa: PLC0415

                self.scan_failed = True
                log_event("library_scan_failed", error=str(exc)[:200])
            else:
                self._auto_sync(self.apple, self.tracks_store)

        all_tracks = self.tracks_store.all() if self.tracks_store else {}
        tracks_count = len(all_tracks)
        albums_count = len(
            {entry.get("album", "") for entry in all_tracks.values() if entry.get("album")}
        )
        identified_count = sum(1 for entry in all_tracks.values() if entry.get("deezer_id"))

        self._push_menu(tracks_count, albums_count, identified_count)

    def _launch_menu(self, tracks_total: int, isrc_count: int) -> None:
        """First launch: menu with known stats."""
        self._push_menu(tracks_total, 0, isrc_count)

    def _push_menu(self, tracks_count: int, albums_count: int, identified_count: int) -> None:
        """Push MenuScreen with current stats."""
        from music_manager.ui.screens.menu import MenuScreen  # noqa: PLC0415

        self.switch_screen(
            MenuScreen(
                tracks_count=tracks_count,
                albums_count=albums_count,
                identified_count=identified_count,
                tracks_store=self.tracks_store,
                albums_store=self.albums_store,
                paths=self.paths,
                requests_path=self.requests_path,
                playlists_dir=self.playlists_dir,
            )
        )

    def _auto_sync(self, apple: Apple, tracks: Tracks) -> None:
        """Sync store Tracks with Apple Music library + cleanup orphan albums."""
        from music_manager.pipeline.sync import sync_library  # noqa: PLC0415

        self.last_sync = sync_library(
            apple.get_all(),
            tracks,
            self.albums_store,
            persist=True,
            loved_known=apple_service.last_scan_favorites() is not None,
        )

    def _cleanup_orphan_albums(self, tracks: Tracks) -> None:
        """Remove albums from cache if no track references them."""
        if not self.albums_store:
            return
        from music_manager.pipeline.sync import cleanup_orphan_albums  # noqa: PLC0415

        cleanup_orphan_albums(tracks, self.albums_store)

    def action_open_option(self, key: str) -> None:
        """Open an option screen. Placeholder — screens added incrementally."""
        self.notify(f"{key}", timeout=2)
