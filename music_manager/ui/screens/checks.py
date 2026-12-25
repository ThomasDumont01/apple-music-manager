"""Checks screen — verify dependencies and services at startup."""

import subprocess

from rich.text import Text
from textual import work
from textual.binding import Binding

from music_manager.core.checks import (
    check_apple_music,
    check_brew,
    check_dependencies,
)
from music_manager.services.health import check_deezer, check_itunes, check_youtube
from music_manager.ui.render import detail, header, stack, status
from music_manager.ui.screens._base import BaseScreen
from music_manager.ui.styles import S_TITLE
from music_manager.ui.text import (
    CHECKS_APPLE_LABEL,
    CHECKS_BREW_FAILED,
    CHECKS_BREW_INSTALL,
    CHECKS_BREW_PROMPT,
    CHECKS_DEEZER_LABEL,
    CHECKS_DEPS_LABEL,
    CHECKS_ERROR_APPLE,
    CHECKS_ERROR_NO_BREW,
    CHECKS_ITUNES_LABEL,
    CHECKS_MISSING,
    CHECKS_TITLE,
    CHECKS_UNAVAILABLE,
    CHECKS_UPDATE,
    CHECKS_UPDATE_AVAILABLE,
    CHECKS_UPDATE_DOWNLOADED,
    CHECKS_UPDATE_FAILED,
    CHECKS_UPDATE_INSTRUCTIONS,
    CHECKS_YOUTUBE_LABEL,
    HELP_CHECKS,
    HELP_CHECKS_BREW,
    HELP_CHECKS_CLOSE,
    HELP_CHECKS_DOWNLOADING,
    HELP_CHECKS_ERROR,
    HELP_CHECKS_UPDATE,
    HELP_WORKING,
)

# ── Constants ───────────────────────────────────────────────────────────────

AUTO_CONTINUE_DELAY = 0.4
"""Seconds before moving on automatically when every check passed."""

# ── Screen ──────────────────────────────────────────────────────────────────


class ChecksScreen(BaseScreen):
    """Display startup checks one by one."""

    BINDINGS = [
        Binding("enter", "continue", "Continue", show=False),
        Binding("escape", "quit", "Quit", show=False),
    ]

    def __init__(self, first_launch: bool = False) -> None:
        super().__init__()
        self._first_launch = first_launch
        self._lines: list[Text] = []
        self._state = "running"  # running, done, continuing, brew_prompt, error, update_prompt
        self._update_dmg_url = ""
        self._has_warnings = False

    def on_mount(self) -> None:
        """Start checks in background."""
        super().on_mount()
        self._set_header(lambda: header(CHECKS_TITLE))
        self._set_help(HELP_WORKING)
        self._run_checks()

    def _refresh_body(self) -> None:
        self._set_body(lambda: stack(*self._lines))

    def _add_ok(self, label: str) -> None:
        self._lines.append(status("success", label))
        self._refresh_body()

    def _add_warn(self, label: str, detail_text: str = "") -> None:
        self._has_warnings = True
        self._lines.append(status("warning", label, detail_text))
        self._refresh_body()

    def _add_fail(self, label: str, detail_text: str = "") -> None:
        self._lines.append(status("error", label, detail_text))
        self._refresh_body()

    def _add_message(self, lines: tuple[str, ...], tone: str) -> None:
        """Blank line + first line in tone, following lines as details."""
        self._lines.append(Text())
        first, *rest = lines
        self._lines.append(status(tone, first))
        self._lines.extend(detail(line) for line in rest)
        self._refresh_body()

    # ── Checks worker ──────────────────────────────────────────────────────

    @work(thread=True)
    def _run_checks(self) -> None:
        """Run all checks sequentially in background thread."""
        # Dependencies
        missing = check_dependencies()
        if missing:
            self.app.call_from_thread(self._on_deps_missing, missing)
            return
        self.app.call_from_thread(self._add_ok, CHECKS_DEPS_LABEL)

        # Apple Music
        if not check_apple_music():
            self.app.call_from_thread(self._on_apple_fail)
            return
        self.app.call_from_thread(self._add_ok, CHECKS_APPLE_LABEL)

        # APIs + update check in parallel
        from concurrent.futures import Future, ThreadPoolExecutor  # noqa: PLC0415

        from music_manager.services.version import check_for_update  # noqa: PLC0415

        with ThreadPoolExecutor(max_workers=4) as pool:
            f_deezer: Future[bool] = pool.submit(check_deezer)
            f_youtube: Future[bool] = pool.submit(check_youtube)
            f_itunes: Future[bool] = pool.submit(check_itunes)
            f_update: Future[tuple] = pool.submit(check_for_update)

            deezer_ok = f_deezer.result()
            if deezer_ok:
                self.app.call_from_thread(self._add_ok, CHECKS_DEEZER_LABEL)
            else:
                self.app.call_from_thread(self._add_warn, CHECKS_DEEZER_LABEL, CHECKS_UNAVAILABLE)

            youtube_ok = f_youtube.result()
            if youtube_ok:
                self.app.call_from_thread(self._add_ok, CHECKS_YOUTUBE_LABEL)
            else:
                self.app.call_from_thread(self._add_warn, CHECKS_YOUTUBE_LABEL, CHECKS_UNAVAILABLE)

            itunes_ok = f_itunes.result()
            if itunes_ok:
                self.app.call_from_thread(self._add_ok, CHECKS_ITUNES_LABEL)
            else:
                self.app.call_from_thread(self._add_warn, CHECKS_ITUNES_LABEL, CHECKS_UNAVAILABLE)

            has_update, latest, dmg_url = f_update.result()

        # Store results on app
        self.app.deezer_ok = deezer_ok  # type: ignore[attr-defined]
        self.app.youtube_ok = youtube_ok  # type: ignore[attr-defined]

        if has_update and dmg_url:
            self.app.call_from_thread(self._on_update_available, latest, dmg_url)
        else:
            self.app.call_from_thread(self._on_checks_done)

    def _on_deps_missing(self, missing: list[str]) -> None:
        """Handle missing dependencies."""
        for dep in missing:
            self._add_fail(dep, CHECKS_MISSING)

        if check_brew():
            self._state = "brew_prompt"
            self._missing_deps = missing
            self._lines.append(Text())
            self._lines.append(Text("  " + CHECKS_BREW_PROMPT, style=S_TITLE))
            self._refresh_body()
            self._set_help(HELP_CHECKS_BREW)
        else:
            self._state = "error"
            self._add_message(CHECKS_ERROR_NO_BREW, "error")
            self._set_help(HELP_CHECKS_ERROR)

    def _on_apple_fail(self) -> None:
        """Apple Music not responding."""
        self._add_fail(CHECKS_APPLE_LABEL)
        self._state = "error"
        self._add_message(CHECKS_ERROR_APPLE, "error")
        self._set_help(HELP_CHECKS_ERROR)

    def _on_checks_done(self) -> None:
        """All checks passed: continue automatically unless something needs reading."""
        self._state = "done"
        self._set_help(HELP_CHECKS)
        if not self._has_warnings:
            self.set_timer(AUTO_CONTINUE_DELAY, self.action_continue)

    def _on_update_available(self, version: str, dmg_url: str) -> None:
        """Update available — prompt user to download."""
        self._update_dmg_url = dmg_url
        self._state = "update_prompt"
        self._add_warn(CHECKS_UPDATE, CHECKS_UPDATE_AVAILABLE.format(version=version))
        self._set_help(HELP_CHECKS_UPDATE)

    @work(thread=True)
    def _download_update(self) -> None:
        """Download and open DMG in background."""
        from music_manager.services.version import download_and_install  # noqa: PLC0415

        self.app.call_from_thread(self._set_help, HELP_CHECKS_DOWNLOADING)
        success = download_and_install(self._update_dmg_url)
        if success:
            self.app.call_from_thread(self._on_update_downloaded)
        else:
            self.app.call_from_thread(self._on_update_failed)

    def _on_update_downloaded(self) -> None:
        """DMG downloaded and opened — tell user to install."""
        self._add_ok(CHECKS_UPDATE_DOWNLOADED)
        self._lines.append(Text())
        self._lines.extend(detail(line) for line in CHECKS_UPDATE_INSTRUCTIONS)
        self._refresh_body()
        self._state = "update_done"
        self._set_help(HELP_CHECKS_CLOSE)

    def _on_update_failed(self) -> None:
        """Update download failed — continue normally."""
        self._add_warn(CHECKS_UPDATE, CHECKS_UPDATE_FAILED)
        self._state = "done"
        self._set_help(HELP_CHECKS)

    # ── Actions ────────────────────────────────────────────────────────────

    def action_continue(self) -> None:
        """Enter key."""
        if self._state == "done":
            # Enter during the auto-continue delay + the timer must not
            # push the next screen twice.
            self._state = "continuing"
            self.app.on_checks_done(self._first_launch)  # type: ignore[attr-defined]
        elif self._state == "brew_prompt":
            self._brew_install()
        elif self._state == "update_prompt":
            self._download_update()
        elif self._state == "update_done":
            self.app.exit()

    def action_quit(self) -> None:
        """Escape key."""
        if self._state in ("error", "brew_prompt"):
            self.app.exit()
        elif self._state == "update_prompt":
            # User ignores update — continue normally
            self._state = "done"
            self._set_help(HELP_CHECKS)
            self._on_checks_done()

    @work(thread=True)
    def _brew_install(self) -> None:
        """Install missing deps via brew."""
        self.app.call_from_thread(self._set_help, HELP_WORKING)
        self._lines.append(status("busy", CHECKS_BREW_INSTALL))
        self.app.call_from_thread(self._refresh_body)

        try:
            subprocess.run(
                ["brew", "install", *self._missing_deps],
                timeout=600,
                check=True,
                capture_output=True,
            )
            # Blank line then show installed deps (keep original ✗ visible)
            self._lines.append(Text())
            for dep in self._missing_deps:
                self.app.call_from_thread(self._add_ok, dep)
            # Continue checks (Apple Music, APIs)
            self._run_remaining_checks()
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
            self.app.call_from_thread(self._on_brew_fail)

    def _run_remaining_checks(self) -> None:
        """Continue with Apple Music and API checks after brew install."""
        from concurrent.futures import Future, ThreadPoolExecutor  # noqa: PLC0415

        if not check_apple_music():
            self.app.call_from_thread(self._on_apple_fail)
            return
        self.app.call_from_thread(self._add_ok, CHECKS_APPLE_LABEL)

        with ThreadPoolExecutor(max_workers=3) as pool:
            f_deezer: Future[bool] = pool.submit(check_deezer)
            f_youtube: Future[bool] = pool.submit(check_youtube)
            f_itunes: Future[bool] = pool.submit(check_itunes)

            deezer_ok = f_deezer.result()
            if deezer_ok:
                self.app.call_from_thread(self._add_ok, CHECKS_DEEZER_LABEL)
            else:
                self.app.call_from_thread(self._add_warn, CHECKS_DEEZER_LABEL, CHECKS_UNAVAILABLE)

            youtube_ok = f_youtube.result()
            if youtube_ok:
                self.app.call_from_thread(self._add_ok, CHECKS_YOUTUBE_LABEL)
            else:
                self.app.call_from_thread(self._add_warn, CHECKS_YOUTUBE_LABEL, CHECKS_UNAVAILABLE)

            itunes_ok = f_itunes.result()
            if itunes_ok:
                self.app.call_from_thread(self._add_ok, CHECKS_ITUNES_LABEL)
            else:
                self.app.call_from_thread(self._add_warn, CHECKS_ITUNES_LABEL, CHECKS_UNAVAILABLE)

        self.app.deezer_ok = deezer_ok  # type: ignore[attr-defined]
        self.app.youtube_ok = youtube_ok  # type: ignore[attr-defined]
        self.app.call_from_thread(self._on_checks_done)

    def _on_brew_fail(self) -> None:
        """Brew install failed."""
        self._state = "error"
        self._add_message((CHECKS_BREW_FAILED,), "error")
        self._set_help(HELP_CHECKS_ERROR)
