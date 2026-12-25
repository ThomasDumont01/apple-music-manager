"""Base screen — shared layout (header / body / hints) and width tracking."""

from collections.abc import Callable

from rich.text import Text
from textual import events
from textual.app import ComposeResult
from textual.containers import Vertical
from textual.screen import Screen
from textual.widgets import Static

from music_manager.core.logger import log_event
from music_manager.ui.render import hints, set_terminal_width
from music_manager.ui.text import Hints

# ── Constants ───────────────────────────────────────────────────────────────

# A region's content: a ready renderable, or a zero-arg builder that is
# called again after a resize (render helpers depend on the terminal width).
Content = Text | str | Callable[[], Text | str]

# ── Screen ──────────────────────────────────────────────────────────────────


class BaseScreen(Screen):
    """Header + body + hint bar, styled by theme.css; content column follows width."""

    _header_source: Content = ""
    _body_source: Content = ""
    _body_check_scroll: bool = True
    _help_source: Content = ""

    def compose(self) -> ComposeResult:
        with Vertical(id="menu-content"):
            yield Static("", id="menu-header")
            yield Static("", id="menu-body")
            yield Static("", id="menu-help")

    def on_mount(self) -> None:
        """Record terminal width before the first render."""
        set_terminal_width(self.app.size.width)

    def on_resize(self, event: events.Resize) -> None:
        """Keep the content column in sync with the terminal width."""
        set_terminal_width(event.size.width)
        self._on_width_change()

    def _on_width_change(self) -> None:
        """Re-render every region built from a builder (whatever the view)."""
        self._rerender()

    def _rerender(self) -> None:
        """Rebuild header, body and hints from their stored sources."""
        # A builder may read state the flow has since cleared: keep what is
        # on screen rather than crash on a resize.
        try:
            if callable(self._header_source):
                self._update_header(self._header_source())
            if callable(self._body_source):
                self._update_body(self._body_source(), self._body_check_scroll)
            if callable(self._help_source):
                self._update_help(self._help_source())
        except Exception:  # noqa: BLE001
            log_event("rerender_failed")

    # ── Widget updaters ────────────────────────────────────────────────────

    def _set_header(self, content: Content) -> None:
        """Update header (pass a builder to follow terminal resizes)."""
        self._header_source = content
        self._update_header(content() if callable(content) else content)

    def _set_body(self, content: Content, check_scroll: bool = True) -> None:
        """Update body (pass a builder to follow terminal resizes)."""
        self._body_source = content
        self._body_check_scroll = check_scroll
        self._update_body(content() if callable(content) else content, check_scroll)

    def _set_help(self, pairs: Hints) -> None:
        """Update hint bar (spacing above it comes from theme.css)."""
        self._set_help_content(lambda: hints(pairs))

    def _set_help_content(self, content: Content) -> None:
        """Update hint bar with any content (builder re-run on resize)."""
        self._help_source = content
        self._update_help(content() if callable(content) else content)

    def _update_header(self, rendered: Text | str) -> None:
        self.query_one("#menu-header", Static).update(rendered)

    def _update_body(self, rendered: Text | str, check_scroll: bool) -> None:  # noqa: ARG002
        self.query_one("#menu-body", Static).update(rendered)

    def _update_help(self, rendered: Text | str) -> None:
        self.query_one("#menu-help", Static).update(rendered)
