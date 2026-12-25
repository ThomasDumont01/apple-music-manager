"""Welcome screen — first-launch feature tour.

Shown once before checks on the very first launch.
Explains what the app does and how it works.
"""

from textual.binding import Binding

from music_manager.ui.render import header, render_welcome_body
from music_manager.ui.screens._base import BaseScreen
from music_manager.ui.text import APP_NAME, HELP_WELCOME

# ── Screen ──────────────────────────────────────────────────────────────────


class WelcomeScreen(BaseScreen):
    """One-time welcome screen with feature tour."""

    BINDINGS = [
        Binding("enter", "continue", "Continue", show=False),
    ]

    def on_mount(self) -> None:
        """Render the welcome content."""
        super().on_mount()
        self._render_welcome()

    def _on_width_change(self) -> None:
        """Re-render on resize (header rule follows width)."""
        self._render_welcome()

    def _render_welcome(self) -> None:
        """Header + intro + features + steps + hints."""
        self._set_header(lambda: header(APP_NAME))
        self._set_body(render_welcome_body)
        self._set_help(HELP_WELCOME)

    def action_continue(self) -> None:
        """Proceed to checks screen."""
        from music_manager.ui.screens.checks import ChecksScreen  # noqa: PLC0415

        self.app.switch_screen(ChecksScreen(first_launch=True))
