"""Tests for the design-system components in ui/render.py."""

from collections.abc import Iterator

import pytest
from rich.cells import cell_len
from rich.text import Text

from music_manager.core.models import PendingTrack
from music_manager.ui import render
from music_manager.ui.render import (
    CONFIRM_ACCEPT,
    CONFIRM_CANCEL,
    confirm,
    content_width,
    cursor_line,
    empty,
    header,
    hints,
    progress,
    render_menu_options,
    render_review_body,
    render_summary_line,
    row,
    section,
    set_terminal_width,
    stack,
    status,
    summary,
    truncate,
)
from music_manager.ui.styles import (
    ACCENT,
    BORDER,
    ERROR,
    MAX_COL,
    MIN_COL,
    MUTED,
    SCREEN_PADDING,
    SUCCESS,
    WARNING,
)
from music_manager.ui.text import track_count


@pytest.fixture(autouse=True)
def _width() -> Iterator[None]:
    """Each test starts with a standard 80-column terminal."""
    set_terminal_width(80)
    yield
    set_terminal_width(render.DEFAULT_TERMINAL_WIDTH)


def _styles_of(txt: Text, fragment: str) -> list[str]:
    """Styles of spans covering the first occurrence of fragment."""
    start = txt.plain.index(fragment)
    return [str(span.style) for span in txt.spans if span.start <= start < span.end]


# ── Layout ──────────────────────────────────────────────────────────────────


def test_content_width_follows_terminal_and_is_clamped() -> None:
    """Column follows the terminal width within MIN_COL..MAX_COL."""
    set_terminal_width(200)
    assert content_width() == MAX_COL
    set_terminal_width(50)
    assert content_width() == 44
    set_terminal_width(10)
    assert content_width() == MIN_COL
    set_terminal_width(0)
    assert content_width() == MIN_COL


def test_truncate_ascii_and_cjk() -> None:
    """truncate never exceeds the width, ends with …, CJK counted as 2 cells."""
    assert truncate("hello", 10) == "hello"
    assert truncate("hello world", 6) == "hello…"
    cut = truncate("東京事変教育", 5)
    assert cut.endswith("…")
    assert cell_len(cut) <= 5
    assert truncate("abc", 0) == ""
    assert truncate("", 5) == ""


def test_cursor_line_found_through_stack() -> None:
    """cursor_line locates the active row even after stacking blocks."""
    body = stack(Text("a"), Text("b"), row("x"), row("y", active=True))
    assert cursor_line(body) == 3
    assert cursor_line(stack(row("x"))) is None
    assert cursor_line("plain") is None
    assert cursor_line(None) is None


# ── header / section ────────────────────────────────────────────────────────


def test_header_title_meta_rule() -> None:
    """Header: crumb · title, meta right-aligned on column, thin rule below."""
    txt = header("Outils", "12 pistes", crumb=("Music Manager",))
    first, rule = txt.plain.split("\n")
    assert first.startswith("Music Manager · Outils")
    assert first.endswith("12 pistes")
    assert cell_len(first) == content_width()
    assert rule == "─" * content_width()
    assert f"bold {ACCENT}" in _styles_of(txt, "Outils")
    assert BORDER in _styles_of(txt, "─")


def test_header_long_title_truncated_narrow() -> None:
    """Long titles are cut so the header line never exceeds the column."""
    set_terminal_width(30)
    txt = header("Un titre vraiment beaucoup trop long pour tenir", "99 pistes")
    first = txt.plain.split("\n")[0]
    assert cell_len(first) <= content_width()
    assert "…" in first


def test_section_fills_column() -> None:
    """Section rule spans the full column with the label inside."""
    txt = section("Pistes")
    assert "Pistes" in txt.plain
    assert cell_len(txt.plain) == content_width()
    assert MUTED in _styles_of(txt, "Pistes")


# ── row ─────────────────────────────────────────────────────────────────────


def test_row_inactive_indented_like_active() -> None:
    """Active and inactive rows share the same gutter and label column."""
    active = row("Outils", active=True).plain
    inactive = row("Outils").plain
    assert active.index("Outils") == inactive.index("Outils") == 4
    assert active.startswith("  ❯ ")


def test_row_badge_right_aligned() -> None:
    """Badge ends exactly on the content column."""
    txt = row("likes", badge="1/2")
    assert txt.plain.endswith("1/2")
    assert cell_len(txt.plain) == content_width()


def test_row_long_label_truncated_keeps_badge() -> None:
    """Long label + secondary are truncated; the badge stays visible."""
    txt = row("A" * 100, secondary="Artiste", badge="3/10 pistes")
    assert cell_len(txt.plain) == content_width()
    assert txt.plain.endswith("3/10 pistes")
    assert "…" in txt.plain


def test_row_cjk_width() -> None:
    """CJK labels are measured in cells, line never overflows."""
    txt = row("東京事変 " * 20, secondary="椎名林檎", badge="1/12 pistes")
    assert cell_len(txt.plain) == content_width()


def test_row_narrow_terminal_badge_clamped() -> None:
    """A huge badge is clamped so the row fits a narrow terminal."""
    set_terminal_width(20)
    txt = row("Label", badge="B" * 80)
    assert cell_len(txt.plain) <= content_width()


def test_row_empty_label() -> None:
    """Empty label renders just the gutter + marker."""
    assert row("").plain == "    "


def test_row_checkbox_and_tones() -> None:
    """Checkbox glyphs and tone colors applied to badge / label."""
    assert "[✓] " in row("x", check=True).plain
    assert "[ ] " in row("x", check=False).plain
    done = row("x", badge="✓", tone="success")
    assert SUCCESS in _styles_of(done, "✓")
    danger = row("Supprimer", label_tone="error")
    assert ERROR in _styles_of(danger, "Supprimer")
    partial = row("x", badge="1/2")
    assert MUTED in _styles_of(partial, "1/2")


def test_row_active_overrides_label_tone() -> None:
    """Active row label is always accent, even with a label tone."""
    txt = row("Supprimer", active=True, label_tone="error")
    assert f"bold {ACCENT}" in _styles_of(txt, "Supprimer")


# ── status / summary / empty ───────────────────────────────────────────────


@pytest.mark.parametrize(
    ("kind", "glyph", "color"),
    [
        ("success", "✓", SUCCESS),
        ("warning", "!", WARNING),
        ("error", "✗", ERROR),
        ("busy", "…", ACCENT),
    ],
)
def test_status_glyphs(kind: str, glyph: str, color: str) -> None:
    """Each status kind uses its glyph and tone."""
    txt = status(kind, "Label", "détail")
    assert txt.plain.startswith(f"  {glyph} Label")
    assert "détail" in txt.plain
    assert color in _styles_of(txt, glyph)


def test_status_unknown_kind_falls_back() -> None:
    """Unknown kind falls back to the neutral info glyph."""
    assert status("nope", "x").plain.startswith("  · x")


def test_summary_drops_zero_counts() -> None:
    """Zero counts are dropped, parts joined with ·."""
    txt = summary([(3, "importée(s)"), (0, "existante(s)"), (1, "à revoir")], "Rien")
    assert txt.plain == "  ✓ 3 importée(s) · 1 à revoir"


def test_summary_empty_is_neutral() -> None:
    """All zeros → neutral (not green) empty message."""
    txt = summary([(0, "a")], "Aucune action")
    assert "Aucune action" in txt.plain
    assert "✓" not in txt.plain


def test_summary_line_warns_when_pending() -> None:
    """Import summary is a warning when tracks are left to review."""
    assert "!" in render_summary_line(1, 0, 2).plain
    assert "✓" in render_summary_line(1, 0, 0).plain


def test_empty_is_muted() -> None:
    """Empty placeholder is indented and muted."""
    txt = empty("Aucun résultat")
    assert txt.plain == "  Aucun résultat"
    assert str(txt.style) == MUTED


# ── progress ────────────────────────────────────────────────────────────────


def test_progress_half() -> None:
    """Bar half filled, percent and counter shown."""
    txt = progress("Scan", 5, 10, sub="Album")
    lines = txt.plain.split("\n")
    assert lines[0] == "  Scan"
    assert "50 %" in lines[1]
    assert "5/10" in lines[1]
    assert (
        lines[1].count("━") == lines[1].count("─")
        or abs(lines[1].count("━") - lines[1].count("─")) <= 1
    )
    assert lines[2] == "  Album"
    assert cell_len(lines[1]) <= content_width()


def test_progress_zero_total() -> None:
    """Total 0 → empty bar, 0 %, no crash."""
    txt = progress("Scan", 0, 0)
    assert "0 %" in txt.plain
    assert "━" not in txt.plain


def test_progress_clamps_overflow_and_negative() -> None:
    """current > total → 100 %; negative → 0 %."""
    assert "100 %" in progress("x", 15, 10).plain
    assert "  0 %" in progress("x", -3, 10).plain


def test_progress_narrow_terminal() -> None:
    """Narrow terminal keeps a minimum bar."""
    set_terminal_width(20)
    txt = progress("Lecture de la bibliothèque très longue", 1, 3)
    assert "━" in txt.plain


# ── confirm / hints ─────────────────────────────────────────────────────────


def test_confirm_safe_choice_first_and_default() -> None:
    """Cancel is listed first and is the cursor-0 default."""
    txt = confirm("Supprimer ?", CONFIRM_CANCEL, confirm_label="Supprimer", cancel_label="Annuler")
    lines = txt.plain.split("\n")
    assert lines[0] == "  ! Supprimer ?"
    assert lines[-2] == "  ❯ Annuler"
    assert lines[-1] == "    Supprimer"
    assert CONFIRM_CANCEL == 0
    assert CONFIRM_ACCEPT == 1


def test_confirm_details_and_cursor_on_accept() -> None:
    """Details shown; cursor 1 highlights the destructive choice."""
    txt = confirm(
        "X ?", CONFIRM_ACCEPT, confirm_label="Oui", cancel_label="Non", details=("info",)
    )
    assert "info" in txt.plain
    assert "❯ Oui" in txt.plain


def test_hints_empty() -> None:
    """No hints → empty text."""
    assert hints(()).plain == ""


# ── Menu / review integration ──────────────────────────────────────────────


def test_main_menu_rows_indented_and_cta_not_red() -> None:
    """Main menu rows are indented; CTA uses warning/accent, never error red."""
    items: list[tuple[str, str] | None] = [
        ("identify", "Identifier la bibliothèque|11 à identifier|cta"),
        ("__sep__", "Pistes"),
        ("csv:a", "likes|1/2|partial"),
        ("csv:b", "done|✓|done"),
        None,
        ("tools", "Outils"),
    ]
    txt = render_menu_options(items, [0, 2, 3, 5], 1, "main")
    lines = txt.plain.split("\n")
    likes = next(line for line in lines if "likes" in line)
    assert likes.startswith("  ❯ likes")
    tools = next(line for line in lines if "Outils" in line)
    assert tools.startswith("    Outils")
    assert ERROR not in [str(span.style) for span in txt.spans]
    assert WARNING in _styles_of(txt, "11 à identifier")
    assert MUTED in _styles_of(txt, "1/2")
    assert SUCCESS in _styles_of(txt, "✓")


def test_menu_empty_items() -> None:
    """Empty menu renders empty text without error."""
    assert render_menu_options([], [], 0, "main").plain == ""


def test_review_body_recommended_uses_shared_helper() -> None:
    """Recommended label is on the album-matching candidate."""
    pending = PendingTrack(
        reason="ambiguous",
        csv_title="Song",
        csv_artist="Art",
        csv_album="Discovery",
        candidates=[
            {"title": "Song", "album": {"title": "Live", "nb_tracks": 3}},
            {"title": "Song", "album": {"title": "Discovery", "nb_tracks": 14}},
        ],
    )
    txt = render_review_body(pending, ["candidate:0", "candidate:1", "skip"], 0, 1, 1)
    recommended = next(line for line in txt.plain.split("\n") if "recommandé" in line)
    assert "Discovery" in recommended


def test_hints_narrow_keeps_esc_and_shrinks_separator_first() -> None:
    """Narrow: separator shrinks, middle pairs go, esc always stays."""
    set_terminal_width(30)
    pairs = (("↑↓", "naviguer"), ("⏎", "choisir"), ("p", "écouter"), ("esc", "retour"))
    txt = hints(pairs)
    assert cell_len(txt.plain) <= content_width() + render.RIGHT_MARGIN
    assert txt.plain.startswith("↑↓ naviguer")
    assert "esc retour" in txt.plain
    assert "  ·  " not in txt.plain


def test_hints_shrink_separator_before_dropping() -> None:
    """When the narrow separator is enough, every pair stays."""
    pairs = (("↑↓", "naviguer"), ("⏎", "choisir"), ("esc", "retour"))
    wide = "  ·  ".join(f"{key} {label}" for key, label in pairs)
    narrow = " · ".join(f"{key} {label}" for key, label in pairs)
    # Hint room = terminal - screen padding: exactly the narrow form
    set_terminal_width(cell_len(narrow) + SCREEN_PADDING)
    assert cell_len(wide) > content_width() + render.RIGHT_MARGIN
    assert hints(pairs).plain == narrow


def test_hints_narrow_keeps_last_action_without_esc() -> None:
    """No esc pair: the last pair (main action) survives, middles go."""
    set_terminal_width(50)
    pairs = (("↑↓", "naviguer"), ("espace", "cocher"), ("a", "tout"), ("⏎", "compléter"))
    txt = hints(pairs)
    assert cell_len(txt.plain) <= content_width() + render.RIGHT_MARGIN
    assert txt.plain.startswith("↑↓ naviguer")
    assert txt.plain.endswith("⏎ compléter")


def test_hints_wide_keeps_wide_separator() -> None:
    """Enough room → the airy separator is kept."""
    assert hints((("↑↓", "naviguer"), ("esc", "retour"))).plain == "↑↓ naviguer  ·  esc retour"


def test_hints_esc_never_dropped_even_when_first_too_wide() -> None:
    """Extreme narrow: esc wins over everything else."""
    set_terminal_width(10)
    txt = hints((("↑↓", "naviguer dans une très longue liste"), ("esc", "retour")))
    assert "esc retour" in txt.plain


def test_status_label_aligned_with_row_label() -> None:
    """Status labels start on the same column as row labels."""
    assert status("success", "Label").plain.index("Label") == row("Label").plain.index("Label")


def test_track_count_plural() -> None:
    """Track counts are pluralized properly (no '(s)')."""
    assert track_count(0) == "0 piste"
    assert track_count(1) == "1 piste"
    assert track_count(12) == "12 pistes"


# ── Header priority (title > meta > crumb) ─────────────────────────────────


@pytest.mark.parametrize("width", [30, 44, 60])
def test_header_with_crumb_fits_width(width: int) -> None:
    """Header line never exceeds the content column, crumb or not."""
    set_terminal_width(width)
    txt = header("Discovery — Daft Punk", "14 pistes · 2/10", ("Identifier",))
    first = txt.plain.split("\n")[0]
    assert cell_len(first) <= content_width()


@pytest.mark.parametrize("width", [30, 44, 60])
def test_header_title_not_cut_while_meta_shown(width: int) -> None:
    """Meta is only shown when the (short) title is intact."""
    set_terminal_width(width)
    first = header("Discovery", "14 pistes · 2/10", ("Identifier",)).plain.split("\n")[0]
    if "pistes" in first or "14" in first:
        assert "Discovery" in first


def test_header_meta_dropped_before_title_truncated() -> None:
    """Very narrow: meta goes first; title keeps the room."""
    set_terminal_width(30)  # column 24
    first = header("Random Access Memories", "13 pistes", ()).plain.split("\n")[0]
    assert first.startswith("Random Access")
    assert cell_len(first) <= content_width()


def test_header_crumb_dropped_when_title_would_starve() -> None:
    """Crumb goes when the title would get fewer than MIN_TITLE cells."""
    set_terminal_width(30)
    first = header("Discovery", "", ("Une section très longue",)).plain.split("\n")[0]
    assert "Une section" not in first
    assert first.startswith("Discovery")


def test_header_cjk_fits() -> None:
    """CJK titles (2 cells per char) still fit the column."""
    set_terminal_width(44)
    first = header("夜に駆ける — YOASOBI", "1 piste", ("Identifier",)).plain.split("\n")[0]
    assert cell_len(first) <= content_width()


def test_header_empty_title_and_meta() -> None:
    """Edge: empty everything still renders a rule."""
    txt = header("")
    assert txt.plain.split("\n")[1] == "─" * content_width()


# ── Duplicates / candidates ────────────────────────────────────────────────


def test_duplicate_badge_recommended_never_truncated() -> None:
    """Narrow: 'recommandé' intact; album + duration moved to secondary."""
    from music_manager.ui.render import render_duplicate_group  # noqa: PLC0415

    set_terminal_width(30)
    group = [
        {"title": "One More Time", "artist": "Daft Punk", "album": "Discovery", "duration": 320},
        {"title": "One More Time", "artist": "Daft Punk", "album": "Alive 2007", "duration": 600},
    ]
    plain = render_duplicate_group(group, 0, 0, 1, 1, ["Garder"]).plain
    assert "recommandé" in plain
    assert "recommand…" not in plain
    for line in plain.split("\n"):
        assert cell_len(line) <= content_width()


def test_ambiguous_candidate_label_is_album_with_whole_parts() -> None:
    """Candidate row: album label; year · N pistes never cut mid-number."""
    from music_manager.ui.render import render_review_body  # noqa: PLC0415

    pending = PendingTrack(
        reason="ambiguous",
        csv_title="Song",
        csv_artist="Artist",
        csv_album="X",
        candidates=[
            {
                "title": "Song",
                "album": {"title": "Greatest Hits Collection", "nb_tracks": 12},
                "release_date": "2001-05-01",
            },
            {"title": "Song (Live)", "album": {"title": "Live", "nb_tracks": 9}},
        ],
    )
    options = ["candidate:0", "candidate:1", "search_deezer"]
    for width in (30, 44, 80):
        set_terminal_width(width)
        plain = render_review_body(pending, options, 0, 1, 1).plain
        assert "Greates" in plain
        assert "12 pis…" not in plain and "20…" not in plain and "1…" not in plain
        if width == 80:
            assert "2001 · 12 pistes" in plain
            assert "Song (Live)" in plain  # title differs from the CSV
            assert "Live  9 pistes" in plain


def test_compose_drops_whole_secondary_parts() -> None:
    """Later ' · ' parts are kept whole or dropped."""
    set_terminal_width(30)
    line = row("Album très long ici", secondary="2001 · 12 pistes · Titre", sep="  ").plain
    assert "pis…" not in line and "Tit…" not in line
    assert cell_len(line) <= content_width()


def test_review_edition_question_on_label_column() -> None:
    """'Quelle édition ?' starts on the label column (4)."""
    from music_manager.ui.text import REVIEW_EDITION  # noqa: PLC0415

    pending = PendingTrack(
        reason="ambiguous",
        csv_title="Song",
        csv_artist="Artist",
        candidates=[{"title": "Song", "album": {"title": "A"}}],
    )
    plain = render_review_body(pending, ["candidate:0"], 0, 1, 1).plain
    line = next(item for item in plain.split("\n") if REVIEW_EDITION in item)
    assert line.index(REVIEW_EDITION) == row("X").plain.index("X")


# ── Left edges / CTA / plurals ─────────────────────────────────────────────


def test_detail_on_label_column() -> None:
    """Only three left edges: details align with row labels (col 4)."""
    from music_manager.ui.render import detail  # noqa: PLC0415

    assert detail("abc").plain.index("abc") == row("abc").plain.index("abc") == 4


def test_cta_glyph_accent_badge_warning() -> None:
    """CTA: ▶ in accent, warning colour only on the badge."""
    items: list[tuple[str, str] | None] = [("identify", "Identifier|3 à identifier|cta")]
    txt = render_menu_options(items, [0], 1, "main")
    assert any(ACCENT in style for style in _styles_of(txt, "▶"))
    assert not any(WARNING in style for style in _styles_of(txt, "▶"))
    assert any(WARNING in style for style in _styles_of(txt, "3 à identifier"))


def test_plurals_agree_with_count() -> None:
    """Counts drive singular/plural; no '(s)' left in counted strings."""
    from music_manager.ui import text  # noqa: PLC0415
    from music_manager.ui.text import IMPORT_TOTAL, STATS_TRACKS, plural  # noqa: PLC0415

    assert plural(1, STATS_TRACKS) == "1 piste"
    assert plural(0, IMPORT_TOTAL) == "0 piste"
    assert plural(2, IMPORT_TOTAL) == "2 pistes"
    assert summary([(1, text.SUMMARY_IMPORTED), (3, text.SUMMARY_EXISTING)], "x").plain.endswith(
        "1 importée · 3 existantes"
    )
    counted = [
        value
        for name, value in vars(text).items()
        if name.isupper() and isinstance(value, str) and "{count}" in value
    ]
    assert not [value for value in counted if "(s)" in value]


def test_main_header_singular() -> None:
    """1 piste · 1 album (no forced plural)."""
    from music_manager.ui.render import render_main_header  # noqa: PLC0415

    plain = render_main_header(1, 1).plain
    assert "1 piste " in plain and "1 album" in plain


# ── Body capacity ──────────────────────────────────────────────────────────


def test_body_capacity_counts_chrome_margins() -> None:
    """Header (2 + margin 1) + hints (1 + margin 1) + padding 1 on 30 rows → 24."""
    from music_manager.ui.screens._core import body_capacity  # noqa: PLC0415

    assert body_capacity(30, [(2, 0, 1), (1, 1, 0)], 1) == 24
    # inline input with its own top margin
    assert body_capacity(30, [(2, 0, 1), (1, 1, 0), (1, 1, 0)], 1) == 22


def test_body_capacity_edges() -> None:
    """No chrome measured → fallback; tiny screens → at least one row."""
    from music_manager.ui.screens._core import CHROME_FALLBACK, body_capacity  # noqa: PLC0415

    assert body_capacity(30, [], 0) == 30 - CHROME_FALLBACK
    assert body_capacity(3, [(2, 0, 1), (1, 1, 0)], 1) == 1
