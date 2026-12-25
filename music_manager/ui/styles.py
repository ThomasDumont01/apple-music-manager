"""Visual design tokens — colors, semantic styles, spacing, glyphs.

Single source of truth for the look of the app. Screens and render
helpers never hardcode a color name ("green", "red", "dim"…): they use
the semantic styles below, so a palette change happens in one place.
"""

from rich.style import Style

# ── Palette ─────────────────────────────────────────────────────────────────

SURFACE = "#161B22"
"""Raised surface (reserved for panels; terminal background is kept)."""

BORDER = "#30363D"
"""Rules, separators, empty part of progress bars."""

MUTED = "#7D8590"
"""Meta information: counts, hints, secondary details."""

TEXT_2 = "#AEB8C2"
"""Secondary text: artist after a title, key caps in hints."""

TEXT = "#E6EDF3"
"""Primary text (labels use the terminal foreground by default)."""

ACCENT = "#0178D4"
"""Single action accent: titles, cursor, active row, progress fill."""

SUCCESS = "#3FB950"
WARNING = "#D29922"
ERROR = "#F85149"

# ── Semantic styles ─────────────────────────────────────────────────────────

S_TITLE = f"bold {ACCENT}"
"""Screen title."""

S_ACTIVE = f"bold {ACCENT}"
"""Active (cursor) row label."""

S_CURSOR = Style(color=ACCENT, bold=True, meta={"mm_cursor": True})
"""Cursor marker — carries a meta flag so the cursor line can be located."""

S_META = MUTED
"""Counts, badges, hints."""

S_SECOND = TEXT_2
"""Secondary text next to a label."""

S_RULE = BORDER
"""Rules and separators."""

S_KEY = f"bold {TEXT_2}"
"""Key caps in the hint bar."""

S_STRONG = "bold"
"""Emphasis without color (e.g. track title in a status line)."""

TONE: dict[str, str] = {
    "accent": ACCENT,
    "success": SUCCESS,
    "warning": WARNING,
    "error": ERROR,
    "muted": MUTED,
}
"""Tone name → color. Used for glyphs, badges and status lines."""

# ── Spacing ─────────────────────────────────────────────────────────────────

GUTTER = 2
"""Left indent of every list row and status line (inside the screen padding)."""

DETAIL = GUTTER + 2  # labels, details: 3 left edges only (0, 2, 4)
"""Left indent of detail lines below a row (aligned past marker + label)."""

SCREEN_PADDING = 4
"""Left padding of #menu-content in theme.css (keep both in sync)."""

MIN_COL = 24
MAX_COL = 64
"""Bounds of the content column; actual width follows the terminal."""

# ── Glyphs ──────────────────────────────────────────────────────────────────

CURSOR = "❯"
CHECK = "✓"
CROSS = "✗"
WARN = "!"
DASH = "–"
ELLIPSIS = "…"
RULE = "─"
BAR = "━"
DOT = "·"
ARROW = "→"
PLAY = "▶"

MARKER = f"{CURSOR} "
"""Cursor marker for the active row."""

MARKER_EMPTY = "  "
"""Spacer with the same width as MARKER."""

GLYPHS: dict[str, tuple[str, str]] = {
    "success": (CHECK, "success"),
    "warning": (WARN, "warning"),
    "error": (CROSS, "error"),
    "skip": (DASH, "muted"),
    "busy": (ELLIPSIS, "accent"),
    "info": (DOT, "muted"),
}
"""Status kind → (glyph, tone)."""
