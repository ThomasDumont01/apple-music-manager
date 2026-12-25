"""Rendering — design-system components and screen bodies (Rich Text).

Components (header, section, row, status, progress, summary, empty,
confirm, hints) are the only place where layout and styling decisions
live. Screen-specific renderers below compose them; screens never build
styled Text by hand.
"""

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from rich.cells import cell_len, get_character_cell_size
from rich.style import Style
from rich.text import Text

from music_manager.core.models import PendingTrack
from music_manager.core.normalize import normalize
from music_manager.options.candidates import pick_best_candidate
from music_manager.options.discovery import APPLE_IMPORT_PHASE
from music_manager.ui.styles import (
    ARROW,
    BAR,
    CHECK,
    DETAIL,
    DOT,
    ELLIPSIS,
    GLYPHS,
    GUTTER,
    MARKER,
    MARKER_EMPTY,
    MAX_COL,
    MIN_COL,
    PLAY,
    RULE,
    S_ACTIVE,
    S_CURSOR,
    S_KEY,
    S_META,
    S_RULE,
    S_SECOND,
    S_STRONG,
    S_TITLE,
    SCREEN_PADDING,
    TONE,
)
from music_manager.ui.text import (
    ACTION_LABELS,
    APP_NAME,
    APPLE_IMPORT_FINISHING,
    APPLY,
    BACK,
    COMPLETE_SUMMARY_FAILED,
    COMPLETE_SUMMARY_IMPORTED,
    COMPLETE_SUMMARY_NONE,
    DISCOVERY_ADD,
    DISCOVERY_BADGE_NEW,
    DISCOVERY_BLOCKED,
    DISCOVERY_BLOCKED_UNKNOWN,
    DISCOVERY_CANCELLED,
    DISCOVERY_CANCELLING,
    DISCOVERY_DEFERRED,
    DISCOVERY_FAILED,
    DISCOVERY_FAILURE_LABELS,
    DISCOVERY_FAILURE_UNKNOWN,
    DISCOVERY_KEEP,
    DISCOVERY_KEEP_DETAIL,
    DISCOVERY_MORE,
    DISCOVERY_NO_GENRES,
    DISCOVERY_NO_TRACKS,
    DISCOVERY_NOTHING,
    DISCOVERY_PHASES,
    DISCOVERY_PROGRESS_FAILED,
    DISCOVERY_REASON_RELATED,
    DISCOVERY_REASON_RELATED_ANY,
    DISCOVERY_REASON_SEED,
    DISCOVERY_REPLACE,
    DISCOVERY_SECTION_FAILED,
    DISCOVERY_SECTION_GENRES,
    DISCOVERY_SECTION_TRACKS,
    DISCOVERY_SETTING_INVALID,
    DISCOVERY_SETTING_RANGE,
    DISCOVERY_SUMMARY_ADOPTED,
    DISCOVERY_SUMMARY_COUNT,
    DISCOVERY_SUMMARY_FAILED,
    DISCOVERY_SUMMARY_IMPORTED,
    DISCOVERY_SUMMARY_NONE,
    DISCOVERY_SUMMARY_PLAYLIST_FAILED,
    DISCOVERY_SUMMARY_REMOVED,
    DISCOVERY_SUMMARY_VANISHED,
    DISCOVERY_TRACKS,
    DISCOVERY_UNDECIDED,
    DISCOVERY_WARNINGS,
    DUP_NEAR_MATCH,
    DUP_PL_FOLDER_HEADER,
    DUP_PL_HEADER,
    DUP_SUMMARY_IGNORED,
    DUP_SUMMARY_NONE,
    DUP_SUMMARY_PL_REMOVED,
    DUP_SUMMARY_REMOVED,
    DUP_SUMMARY_SKIPPED,
    FIX_APPLY,
    FIX_COVER_BEST,
    FIX_COVER_UPGRADE,
    FIX_IGNORE,
    FIX_NO,
    FIX_SKIP,
    FIX_SUMMARY_CORRECTED,
    FIX_SUMMARY_NONE,
    FIX_SUMMARY_SKIPPED,
    FIX_SUMMARY_UP_TO_DATE,
    FIX_YES,
    HELP_SECTIONS,
    HELP_TAGLINE,
    HELP_TAGLINE_2,
    IMPORT_TITLE,
    IMPORT_TOTAL,
    MERGE_RELATED_SECTION,
    MERGE_REVIEW_SECTION,
    MERGE_VERIFIED_SECTION,
    MODIFY_CURRENT,
    MODIFY_DONE,
    MODIFY_ERROR_UNKNOWN,
    MODIFY_ERRORS,
    MODIFY_NO_RESULTS,
    MODIFY_SECTION_ALBUMS,
    MODIFY_SECTION_TRACKS,
    PLAYLIST_ADDED,
    PLAYLIST_ALREADY,
    PLAYLIST_RESULT,
    PLAYLIST_UP_TO_DATE,
    REASON_LABELS,
    REVIEW_BATCH_OPTIONS,
    REVIEW_DEEZER,
    REVIEW_DURATION,
    REVIEW_EDITION,
    REVIEW_PENDING,
    REVIEW_RECOMMENDED,
    REVIEW_TITLE,
    STATS_ALBUMS,
    STATS_TRACKS,
    STATUS_LABELS,
    SUMMARY_DELETED,
    SUMMARY_EXISTING,
    SUMMARY_FAILED,
    SUMMARY_IGNORED,
    SUMMARY_IMPORTED,
    SUMMARY_NO_ACTION,
    TOOLS_TITLE,
    TRACKS_RATIO,
    WELCOME_FEATURES,
    WELCOME_HOW,
    WELCOME_INTRO,
    WELCOME_STEPS,
    Hints,
    Plural,
    format_age,
    plural,
    track_count,
)

# ── Constants ───────────────────────────────────────────────────────────────

DEFAULT_TERMINAL_WIDTH = 80
RIGHT_MARGIN = 2
MIN_BAR = 10
MIN_META = 6
MIN_TITLE = 8
MIN_PART = 8
CONFIRM_CANCEL = 0
"""Cursor index of the safe choice in confirm() — always the default."""
CONFIRM_ACCEPT = 1
"""Cursor index of the destructive choice in confirm()."""
MAX_FAILED_SHOWN = 8
"""Failures listed in the discovery summary before "et N autres"."""

_PAD = " " * GUTTER
_DETAIL_PAD = " " * DETAIL
_terminal_width = DEFAULT_TERMINAL_WIDTH

Part = tuple[str, str | Style]

# ── Layout ──────────────────────────────────────────────────────────────────


def set_terminal_width(width: int) -> None:
    """Record the terminal width; the content column follows it."""
    global _terminal_width  # noqa: PLW0603
    _terminal_width = max(1, int(width))


def content_width() -> int:
    """Width of the content column (badges right-align on it)."""
    available = _terminal_width - SCREEN_PADDING - RIGHT_MARGIN
    return max(MIN_COL, min(MAX_COL, available))


def truncate(text: str, width: int) -> str:
    """Cut text to at most `width` cells, ending with … when cut (CJK-safe)."""
    if width <= 0:
        return ""
    if cell_len(text) <= width:
        return text
    result = []
    used = 0
    for char in text:
        size = get_character_cell_size(char)
        if used + size > width - 1:
            break
        result.append(char)
        used += size
    return "".join(result) + ELLIPSIS


def cursor_line(content: Text | str | None) -> int | None:
    """Line index of the cursor marker in rendered content, or None."""
    if not isinstance(content, Text):
        return None
    for span in content.spans:
        style = span.style
        if isinstance(style, Style) and style.meta.get("mm_cursor"):
            return content.plain.count("\n", 0, span.start)
    return None


def stack(*blocks: Text | None) -> Text:
    """Join blocks with newlines (None blocks are skipped)."""
    body = Text()
    first = True
    for block in blocks:
        if block is None:
            continue
        if not first:
            body.append("\n")
        body.append_text(block)
        first = False
    return body


def pad_to(left: str, badge: str) -> str:
    """Spacing that right-aligns `badge` on the content column."""
    return " " * max(1, content_width() - cell_len(left) - cell_len(badge))


# ── Components ──────────────────────────────────────────────────────────────


def header(title: str, meta: str = "", crumb: Sequence[str] = ()) -> Text:
    """Screen header: crumb · title (accent) ··· meta (muted), then a thin rule.

    Space priority when narrow: title > meta > crumb. Meta is dropped when
    fewer than MIN_META cells remain for it; the crumb is dropped when the
    title would get fewer than MIN_TITLE cells.
    """
    col = content_width()
    txt = Text()
    crumb_text = "".join(f"{part} {DOT} " for part in crumb)
    meta_room = max(0, col - cell_len(crumb_text) - min(cell_len(title), 12) - 2)
    shown_meta = truncate(meta, meta_room) if meta else ""
    if cell_len(shown_meta) < min(MIN_META, cell_len(meta)):
        shown_meta = ""
    meta_width = cell_len(shown_meta) + 2 if shown_meta else 0
    title_room = col - cell_len(crumb_text) - meta_width
    if shown_meta and cell_len(title) > title_room:
        # Title outranks meta: never cut the title to make room for it.
        shown_meta = ""
        meta_width = 0
        title_room = col - cell_len(crumb_text)
    if crumb_text and title_room < MIN_TITLE:
        crumb_text = ""
        title_room = col - meta_width
    shown_title = truncate(title, max(1, title_room))
    if crumb_text:
        txt.append(crumb_text, style=S_META)
    txt.append(shown_title, style=S_TITLE)
    if shown_meta:
        left = crumb_text + shown_title
        txt.append(pad_to(left, shown_meta) + shown_meta, style=S_META)
    txt.append("\n")
    txt.append(RULE * col, style=S_RULE)
    return txt


def section(label: str) -> Text:
    """Named separator: ── Label ──────── (rule color, label muted)."""
    col = content_width()
    lead = f"{_PAD}{RULE * 2} "
    shown = truncate(label, max(4, col - cell_len(lead) - 3))
    tail = RULE * max(1, col - cell_len(lead) - cell_len(shown) - 1)
    txt = Text()
    txt.append(lead, style=S_RULE)
    txt.append(shown, style=S_META)
    txt.append(f" {tail}", style=S_RULE)
    return txt


def row(
    label: str,
    *,
    active: bool = False,
    badge: str = "",
    secondary: str = "",
    sep: str = " — ",
    check: bool | None = None,
    tone: str | None = None,
    label_tone: str | None = None,
    glyph: str = "",
    glyph_tone: str | None = None,
) -> Text:
    """Selectable list row with cursor, optional checkbox/glyph and right badge.

    tone colors the glyph and the badge (glyph_tone overrides the glyph);
    label_tone colors an inactive label.
    Label and secondary text are truncated with … to keep the badge column.
    """
    prefix: list[Part] = [(_PAD, "")]
    prefix.append((MARKER, S_CURSOR) if active else (MARKER_EMPTY, ""))
    if check is not None:
        box_style = S_ACTIVE if active else (TONE["accent"] if check else S_META)
        prefix.append((f"[{CHECK if check else ' '}] ", box_style))
    if glyph:
        glyph_color = glyph_tone or tone
        prefix.append((f"{glyph} ", TONE.get(glyph_color or "", "") if glyph_color else S_ACTIVE))

    if active:
        label_style: str | Style = S_ACTIVE
    else:
        label_style = TONE.get(label_tone or "", "")
    body: list[Part] = [(label, label_style)]
    if secondary:
        first, *rest = secondary.split(f" {DOT} ")
        body.append((f"{sep}{first}", S_SECOND))
        body.extend((f" {DOT} {part}", S_SECOND) for part in rest)
    badge_style = TONE.get(tone or "", S_META) if tone else S_META
    return _compose(prefix, body, badge, badge_style)


def status(kind: str, label: str, detail: str = "", *, badge: str = "") -> Text:
    """Status line: glyph (by kind) + label + muted detail (+ optional badge)."""
    glyph, tone = GLYPHS.get(kind, GLYPHS["info"])
    prefix: list[Part] = [(_PAD, ""), (glyph, TONE[tone]), (" ", "")]
    body: list[Part] = [(label, "")]
    if detail:
        body.append((f"  {detail}", S_META))
    return _compose(prefix, body, badge, S_META)


def progress(label: str, current: int, total: int, sub: str = "") -> Text:
    """Progress block: label, ━ bar (accent on border) + % + n/total, optional sub line."""
    col = content_width()
    safe_total = max(0, total)
    safe_current = max(0, min(current, safe_total)) if safe_total else 0
    ratio = safe_current / safe_total if safe_total else 0.0
    percent = f"{round(ratio * 100):>3d} %"
    counter = f"{safe_current}/{safe_total}"
    bar_width = max(MIN_BAR, col - GUTTER - cell_len(percent) - cell_len(counter) - 4)
    filled = int(bar_width * ratio)

    txt = Text()
    txt.append(_PAD + truncate(label, col - GUTTER))
    txt.append("\n" + _PAD)
    txt.append(BAR * filled, style=TONE["accent"])
    txt.append(RULE * (bar_width - filled), style=S_RULE)
    txt.append(f"  {percent}  {counter}", style=S_META)
    if sub:
        txt.append("\n" + _PAD + truncate(sub, col - GUTTER), style=S_META)
    return txt


def summary(
    parts: Sequence[tuple[int, str | Plural]], empty_msg: str, *, kind: str = "success"
) -> Text:
    """Outcome line: glyph + "N label · N label" (zero counts dropped, labels agreed)."""
    shown = [
        f"{count} {label if isinstance(label, str) else plural(count, label)}"
        for count, label in parts
        if count
    ]
    if not shown:
        return status("skip", empty_msg)
    return status(kind, f" {DOT} ".join(shown))


def empty(msg: str) -> Text:
    """Muted placeholder for an empty list or result."""
    return Text(_PAD + truncate(msg, content_width() - GUTTER), style=S_META)


def detail(msg: str, style: str = S_META) -> Text:
    """Detail line below a row, indented past the marker."""
    return Text(_DETAIL_PAD + truncate(msg, content_width() - DETAIL), style=style)


def notice(kind: str, msg: str) -> Text:
    """Status line that wraps on words instead of cutting (long explanations).

    Continuation lines align under the label, past the glyph.
    """
    glyph, tone = GLYPHS.get(kind, GLYPHS["info"])
    room = max(MIN_TITLE, content_width() - GUTTER - 2)
    lines = _wrap_words(msg, room)
    txt = Text(_PAD)
    txt.append(glyph, style=TONE[tone])
    txt.append(" " + lines[0])
    for line in lines[1:]:
        txt.append("\n" + _PAD + "  " + line)
    return txt


def detail_wrapped(msg: str, style: str = S_META) -> Text:
    """Detail line that wraps on words (continuation at the same indent)."""
    lines = _wrap_words(msg, max(MIN_TITLE, content_width() - DETAIL))
    return Text("\n".join(_DETAIL_PAD + line for line in lines), style=style)


def confirm(
    msg: str,
    cursor: int,
    *,
    confirm_label: str,
    cancel_label: str,
    details: Sequence[str] = (),
) -> Text:
    """Destructive confirmation: warning + details, safe choice first (cursor 0)."""
    lines: list[Text | None] = [status("warning", msg)]
    lines.extend(detail(line) for line in details)
    lines.append(Text())
    lines.append(row(cancel_label, active=cursor == CONFIRM_CANCEL))
    lines.append(row(confirm_label, active=cursor == CONFIRM_ACCEPT, label_tone="error"))
    return stack(*lines)


def hints(pairs: Hints) -> Text:
    """Hint bar: key (bold) label (muted) separated by ·, never wraps.

    When too wide: the separator shrinks first, then middle pairs go
    (last ones first). First and last pairs stay (navigation, main action),
    and so does esc — it is the way out.
    """
    col = content_width() + RIGHT_MARGIN
    kept = list(pairs)
    for separator in (f"  {DOT}  ", f" {DOT} "):
        if _hints_width(kept, separator) <= col:
            return _hints_text(kept, separator)
    separator = f" {DOT} "
    protected = {0, len(kept) - 1} | {index for index, (key, _) in enumerate(kept) if key == "esc"}
    removable = [index for index in range(len(kept) - 1, -1, -1) if index not in protected]
    for index in removable:
        del kept[index]
        if _hints_width(kept, separator) <= col:
            return _hints_text(kept, separator)
    # Only protected pairs are left: esc, then the last action, win.
    while len(kept) > 1 and _hints_width(kept, separator) > col:
        if len(kept) > 2:
            kept = kept[1:]
        else:
            kept = [pair for pair in kept if pair[0] == "esc"][:1] or kept[-1:]
    return _hints_text(kept, separator)


# ── Headers ─────────────────────────────────────────────────────────────────


def render_main_header(tracks_count: int, albums_count: int) -> Text:
    """Music Manager title + library stats."""
    meta = f"{plural(tracks_count, STATS_TRACKS)} {DOT} {plural(albums_count, STATS_ALBUMS)}"
    return header(APP_NAME, meta)


def render_sub_header(title: str, meta: str = "", crumb: Sequence[str] = ()) -> Text:
    """Submenu / feature header."""
    return header(title, meta, crumb)


def tool_header(title: str, meta: str = "") -> Text:
    """Header of a tool screen: Outils · title ··· meta."""
    return header(title, meta, (TOOLS_TITLE,))


def render_import_header(csv_name: str, total: int) -> Text:
    """Import header: Import · name ··· N pistes."""
    return header(csv_name, plural(total, IMPORT_TOTAL), (IMPORT_TITLE,))


def render_review_header(pending_count: int) -> Text:
    """Review header: À vérifier ··· N en attente."""
    return header(REVIEW_TITLE, REVIEW_PENDING.format(count=pending_count))


# ── Menu body ───────────────────────────────────────────────────────────────


def render_menu_options(
    items: list[tuple[str, str] | None],
    selectable: list[int],
    cursor: int,
    view: str,  # noqa: ARG001 — kept for call-site compatibility
) -> Text:
    """Render menu items ("label|badge|style"): None = gap, __sep__ = section."""
    lines: list[Text | None] = []
    active_index = selectable[cursor] if selectable and 0 <= cursor < len(selectable) else -1
    for index, item in enumerate(items):
        if item is None:
            lines.append(Text())
            continue
        key, raw = item
        if key == "__sep__":
            if lines:
                lines.append(Text())
            lines.append(section(raw))
            continue
        parts = raw.split("|")
        label = parts[0]
        badge = parts[1] if len(parts) > 1 else ""
        style = parts[2] if len(parts) > 2 else ""
        lines.append(_menu_row(label, badge, style, active=index == active_index))
    return stack(*lines)


def _menu_row(label: str, badge: str, style: str, *, active: bool) -> Text:
    """One menu row according to its style code."""
    if style == "cta":
        # ▶ is an action cue (accent); only the badge carries the warning tone.
        return row(
            label, active=active, badge=badge, tone="warning", glyph=PLAY, glyph_tone="accent"
        )
    if style == "done":
        return row(label, active=active, badge=badge, tone="success")
    if style == "danger":
        return row(label, active=active, badge=badge, label_tone="error")
    return row(label, active=active, badge=badge)


# ── Welcome ─────────────────────────────────────────────────────────────────


def render_welcome_body() -> Text:
    """Welcome body: intro, feature list (classic glyphs), numbered steps."""
    pad = " " * GUTTER
    lines: list[Text | None] = [Text(pad + line, style=S_SECOND) for line in WELCOME_INTRO]
    lines.append(Text())
    for symbol, description in WELCOME_FEATURES:
        line = Text(pad)
        line.append(symbol, style=TONE["accent"])
        line.append(f"  {description}")
        lines.append(line)
    lines.append(Text())
    lines.append(Text(pad + WELCOME_HOW, style=S_STRONG))
    for index, step in enumerate(WELCOME_STEPS, 1):
        line = Text(pad)
        line.append(f"{index}", style=TONE["accent"])
        line.append(f"  {step}", style=S_META)
        lines.append(line)
    return stack(*lines)


# ── Help page ───────────────────────────────────────────────────────────────


def render_help_page() -> Text:
    """Help screen body built from text.HELP_SECTIONS."""
    lines: list[Text | None] = [
        Text(_PAD + HELP_TAGLINE, style=S_SECOND),
        Text(_PAD + HELP_TAGLINE_2, style=S_META),
    ]
    term_width = max(
        (cell_len(term) for _, entries in HELP_SECTIONS for term, _ in entries), default=0
    )
    for title, entries in HELP_SECTIONS:
        lines.append(Text())
        lines.append(section(title))
        for term, description in entries:
            line = Text(_PAD + MARKER_EMPTY)
            room = content_width() - cell_len(line.plain)
            if term:
                line.append(term.ljust(term_width), style=TONE["accent"])
                line.append("  " + truncate(description, room - term_width - 2), style=S_META)
            else:
                line.append(truncate(description, room))
            lines.append(line)
    return stack(*lines)


# ── Import progress ─────────────────────────────────────────────────────────


_IMPORT_KIND = {
    "done": "success",
    "skipped": "skip",
    "not_found": "error",
    "youtube_failed": "error",
    "apple_import_failed": "error",
}


def render_import_line(idx: int, total: int, title: str, artist: str, status_key: str) -> Text:
    """Single import line: glyph  Title — Artist  (status) ··· n/total."""
    kind = _IMPORT_KIND.get(status_key, "warning")
    glyph, tone = GLYPHS[kind]
    prefix: list[Part] = [(_PAD, ""), (glyph, TONE[tone]), (" ", "")]
    body: list[Part] = [(title, S_STRONG if status_key == "done" else "")]
    if artist:
        body.append((f" — {artist}", S_SECOND))
    suffix = STATUS_LABELS.get(status_key, status_key)
    if suffix:
        body.append((f"  {suffix}", S_META))
    return _compose(prefix, body, f"{idx + 1}/{total}", S_META)


def render_import_body(lines: list[Text]) -> Text:
    """Full import progress body: all lines stacked."""
    return stack(*lines)


def render_summary_line(
    imported: int, skipped: int, pending: int, deleted: int = 0, ignored: int = 0
) -> Text:
    """Import outcome; warning glyph when tracks are left to review."""
    parts = [
        (imported, SUMMARY_IMPORTED),
        (skipped, SUMMARY_EXISTING),
        (pending, SUMMARY_FAILED),
        (deleted, SUMMARY_DELETED),
        (ignored, SUMMARY_IGNORED),
    ]
    return summary(parts, SUMMARY_NO_ACTION, kind="warning" if pending else "success")


def render_final_summary(
    lines: list[Text],
    imported: int,
    skipped: int,
    pending_left: int,
    deleted: int = 0,
    ignored: int = 0,
) -> Text:
    """Import lines followed by the outcome line."""
    outcome = render_summary_line(imported, skipped, pending_left, deleted, ignored)
    if not lines:
        return outcome
    return stack(render_import_body(lines), Text(), outcome)


def render_playlist_result(name: str, added: int, already: int) -> Text:
    """Playlist sync outcome: ✓ Playlist « name »  N ajoutées, N déjà présentes."""
    parts = []
    if added:
        parts.append(plural(added, PLAYLIST_ADDED))
    if already:
        parts.append(plural(already, PLAYLIST_ALREADY))
    info = ", ".join(parts) if parts else PLAYLIST_UP_TO_DATE
    return status("success", PLAYLIST_RESULT.format(name=name), info)


# ── Review ──────────────────────────────────────────────────────────────────


def render_review_separator(idx: int, total: int) -> Text:
    """Numbered separator: ── 1/3 ─────."""
    return section(f"{idx}/{total}")


def render_review_body(
    pending: PendingTrack, options: list[str], cursor: int, idx: int, total: int
) -> Text:
    """A pending track: info + reason + details + action menu."""
    kind = "error" if pending.reason in ("not_found", "youtube_failed") else "warning"
    glyph, tone = GLYPHS[kind]
    body_parts: list[Part] = [(pending.csv_title, S_STRONG)]
    if pending.csv_artist:
        body_parts.append((f" — {pending.csv_artist}", S_SECOND))
    if pending.csv_album:
        body_parts.append((f"  {pending.csv_album}", S_META))
    info = _compose([(_PAD, ""), (glyph, TONE[tone]), (" ", "")], body_parts, "", S_META)

    lines: list[Text | None] = [render_review_separator(idx, total), Text(), info]
    lines.append(detail(REASON_LABELS.get(pending.reason, pending.reason)))

    if pending.reason == "mismatch":
        found = _mismatch_summary(pending)
        if found:
            lines.append(detail(REVIEW_DEEZER + found, S_SECOND))
    elif pending.reason == "duration_suspect" and pending.track:
        expected = pending.track.duration
        actual = pending.actual_duration
        pct = round(abs(actual - expected) / expected * 100) if expected else 0
        lines.append(
            detail(
                REVIEW_DURATION.format(
                    expected=_fmt_duration(expected),
                    actual=_fmt_duration(actual),
                    pct=pct,
                    arrow=ARROW,
                )
            )
        )
    elif pending.reason == "ambiguous" and pending.candidates:
        lines.append(Text())
        lines.append(Text(_PAD + MARKER_EMPTY + REVIEW_EDITION, style=S_SECOND))

    lines.append(Text())
    lines.append(_render_action_menu(pending, options, cursor))
    return stack(*lines)


def _mismatch_summary(pending: PendingTrack) -> str:
    """Deezer side of a mismatch: title · album · artist."""
    if pending.candidates:
        candidate = pending.candidates[0]
        album = (candidate.get("album") or {}).get("title", "")
        artist = (candidate.get("artist") or {}).get("name", "")
        values = [candidate.get("title", ""), album, artist]
    elif pending.track:
        values = [pending.track.title, pending.track.album, pending.track.artist]
    else:
        return ""
    return f" {DOT} ".join(value for value in values if value)


def _render_action_menu(pending: PendingTrack, options: list[str], cursor: int) -> Text:
    """Navigable action menu for a review item (candidates first when ambiguous)."""
    best_index = -1
    if pending.reason == "ambiguous" and pending.candidates:
        best_index = pick_best_candidate(pending.candidates, pending.csv_title, pending.csv_album)

    lines: list[Text | None] = []
    for index, key in enumerate(options):
        active = index == cursor
        if key == "search_deezer" and pending.reason == "ambiguous" and index > 0:
            lines.append(Text())
        if key.startswith("candidate:"):
            candidate_index = int(key.split(":")[1])
            candidate = pending.candidates[candidate_index]
            album_data = candidate.get("album") or {}
            title = candidate.get("title", "")
            release = candidate.get("release_date") or album_data.get("release_date") or ""
            nb_tracks = album_data.get("nb_tracks", 0)
            secondary_parts = [release[:4], track_count(nb_tracks) if nb_tracks else ""]
            if title and normalize(title) != normalize(pending.csv_title or ""):
                secondary_parts.append(title)
            is_best = candidate_index == best_index
            lines.append(
                row(
                    album_data.get("title", "") or title,
                    active=active,
                    secondary=f" {DOT} ".join(part for part in secondary_parts if part),
                    sep="  ",
                    badge=REVIEW_RECOMMENDED if is_best else "",
                    tone="success" if is_best else None,
                )
            )
        else:
            lines.append(row(ACTION_LABELS.get(key, key), active=active))
    return stack(*lines)


def render_batch_decision(cursor: int) -> Text:
    """Batch decision: accept all / keep for later / one by one."""
    lines: list[Text | None] = []
    for index, (option, hint) in enumerate(REVIEW_BATCH_OPTIONS):
        if index:
            lines.append(Text())
        lines.append(row(option, active=index == cursor))
        lines.append(detail(hint))
    return stack(*lines)


# ── Fix metadata ───────────────────────────────────────────────────────────


def render_fix_header(
    album_title: str, artist: str, tracks_total: int, idx: int = 0, total: int = 0
) -> Text:
    """Fix-metadata header: Album — Artist ··· N pistes · idx/total."""
    meta = track_count(tracks_total)
    if total > 1:
        meta += f" {DOT} {idx}/{total}"
    return header(f"{album_title} — {artist}" if artist else album_title, meta)


def render_fix_body(
    divergences_labels: list[tuple[str, str, str, str, bool]],
    actions: list[str],
    cursor: int,
    num_divs: int,
) -> Text:
    """Fix-metadata body: checkbox per divergence, then actions.

    divergences_labels: [(field_name, field_label, local_val, deezer_val, checked), ...]
    """
    lines: list[Text | None] = []
    for index, (field_name, field_label, local_val, deezer_val, checked) in enumerate(
        divergences_labels
    ):
        lines.append(
            row(
                field_label,
                active=index == cursor,
                check=checked,
                secondary=_fix_change(field_name, local_val, deezer_val),
                sep="  ",
            )
        )
    lines.append(Text())
    action_labels = {"apply": FIX_APPLY, "skip": FIX_SKIP, "ignore": FIX_IGNORE}
    for offset, action in enumerate(actions):
        lines.append(row(action_labels.get(action, action), active=num_divs + offset == cursor))
    return stack(*lines)


def _fix_change(field_name: str, local_val: str, deezer_val: str) -> str:
    """Human description of a field change: « a » → « b »."""
    if field_name == "cover":
        return (
            FIX_COVER_UPGRADE.format(local=local_val, arrow=ARROW) if local_val else FIX_COVER_BEST
        )
    if field_name == "explicit":
        before = FIX_YES if local_val == "True" else FIX_NO
        after = FIX_YES if deezer_val == "True" else FIX_NO
        return f"{before} {ARROW} {after}"
    return f"« {local_val} » {ARROW} « {deezer_val} »"


def render_fix_summary(corrected: int, up_to_date: int, skipped: int) -> Text:
    """Fix-metadata outcome."""
    parts = [
        (corrected, FIX_SUMMARY_CORRECTED),
        (up_to_date, FIX_SUMMARY_UP_TO_DATE),
        (skipped, FIX_SUMMARY_SKIPPED),
    ]
    return summary(parts, FIX_SUMMARY_NONE)


# ── Modify track ───────────────────────────────────────────────────────────


def render_modify_search(
    query: str,
    track_items: list[tuple[str, str, str]],
    album_items: list[tuple[str, str, int]],
    cursor: int,
    selectable: list[int],
) -> Text:
    """Search results: tracks section + albums section.

    track_items: [(label, album, apple_id), ...]
    album_items: [(label, artist, track_count), ...]
    """
    if not track_items and not album_items:
        if query and len(query) >= 2:
            return stack(Text(), empty(MODIFY_NO_RESULTS))
        return Text()

    active_index = selectable[cursor] if selectable and 0 <= cursor < len(selectable) else -1
    lines: list[Text | None] = []
    item_index = 0
    if track_items:
        lines.extend([Text(), section(MODIFY_SECTION_TRACKS)])
        item_index += 1
        for label, album, _ in track_items:
            lines.append(row(label, active=item_index == active_index, secondary=album, sep="  "))
            item_index += 1
    if album_items:
        lines.extend([Text(), section(MODIFY_SECTION_ALBUMS)])
        item_index += 1
        for label, _artist, count in album_items:
            lines.append(row(label, active=item_index == active_index, badge=track_count(count)))
            item_index += 1
    return stack(*lines)


def render_modify_actions(
    items: list[tuple[str, str] | None],
    cursor: int,
    selectable: list[int],
) -> Text:
    """Action menu for modify track/album (None = gap)."""
    active_index = selectable[cursor] if selectable and 0 <= cursor < len(selectable) else -1
    lines: list[Text | None] = []
    for index, item in enumerate(items):
        if item is None:
            lines.append(Text())
            continue
        lines.append(row(item[1], active=index == active_index))
    return stack(*lines)


def render_modify_editions(
    editions: list[dict],
    cursor: int,
    current_isrc: str = "",
    best_idx: int = -1,
) -> Text:
    """Edition picker: album · year · N pistes, then Retour."""
    lines: list[Text | None] = []
    for index, edition in enumerate(editions):
        album = edition.get("album", edition.get("title", ""))
        nb_tracks = edition.get("total_tracks", edition.get("nb_tracks", 0))
        year = edition.get("year", "")
        meta = [str(year)] if year else []
        if nb_tracks:
            meta.append(track_count(nb_tracks))
        is_current = bool(current_isrc) and edition.get("isrc", "").upper() == current_isrc.upper()
        badge, tone = "", None
        if is_current:
            badge, tone = MODIFY_CURRENT, "success"
        elif index == best_idx:
            badge, tone = REVIEW_RECOMMENDED, "success"
        lines.append(
            row(
                album,
                active=index == cursor,
                secondary=f" {DOT} ".join(meta),
                sep="  ",
                badge=badge,
                tone=tone,
            )
        )
    lines.append(Text())
    lines.append(row(BACK, active=cursor == len(editions)))
    return stack(*lines)


def render_complete_albums(
    albums: list[dict],
    checks: list[bool],
    cursor: int,
    actions: list[str],
) -> Text:
    """Incomplete albums with checkboxes, then actions.

    albums: [{album_id, title, artist, local, total}, ...]
    """
    lines: list[Text | None] = []
    for index, album in enumerate(albums):
        lines.append(
            row(
                album.get("title", ""),
                active=index == cursor,
                check=checks[index] if index < len(checks) else False,
                secondary=album.get("artist", ""),
                badge=TRACKS_RATIO.format(
                    local=album.get("local", 0), total=album.get("total", 0)
                ),
            )
        )
    lines.append(Text())
    for offset, action in enumerate(actions):
        lines.append(row(action, active=len(albums) + offset == cursor))
    return stack(*lines)


# ── Merge albums ───────────────────────────────────────────────────────────


def render_album_merges(
    candidates: list,
    related_editions: list,
    checks: list[bool],
    cursor: int,
    actions: list[str],
) -> Text:
    """Categorized album editions; only exact identifier matches are actionable."""
    lines: list[Text | None] = []
    for section_title, kind in (
        (MERGE_VERIFIED_SECTION, "verified"),
        (MERGE_REVIEW_SECTION, "review"),
    ):
        indices = [index for index, candidate in enumerate(candidates) if candidate.kind == kind]
        if not indices:
            continue
        if lines:
            lines.append(Text())
        lines.append(section(section_title))
        for index in indices:
            lines.extend(_merge_candidate_lines(candidates[index], checks[index], index == cursor))

    if related_editions:
        if lines:
            lines.append(Text())
        lines.append(section(MERGE_RELATED_SECTION))
        for edition in related_editions:
            source = _with_artist(edition.source_album, edition.source_artist)
            target = _with_artist(edition.target_album, edition.target_artist)
            source_count = TRACKS_RATIO.format(
                local=edition.source_local, total=edition.source_total
            )
            target_count = TRACKS_RATIO.format(
                local=edition.target_local, total=edition.target_total
            )
            lines.append(detail(f"{source}  ({source_count})"))
            lines.append(detail(f"{ARROW} {target}  ({target_count})"))

    lines.append(Text())
    for offset, action in enumerate(actions):
        lines.append(row(action, active=len(candidates) + offset == cursor))
    return stack(*lines)


def _merge_candidate_lines(candidate: Any, checked: bool, active: bool) -> list[Text | None]:
    """One actionable merge: checkbox row + source → target detail."""
    target_count = TRACKS_RATIO.format(local=candidate.target_local, total=candidate.target_total)
    target = _with_artist(candidate.target_album, candidate.target_artist)
    return [
        row(candidate.title, active=active, check=checked, secondary=candidate.artist),
        detail(f"{candidate.source_album}  {ARROW}  {target}  ({target_count})"),
    ]


def _with_artist(album: str, artist: str) -> str:
    """Album — Artist (artist optional)."""
    return f"{album} — {artist}" if artist else album


def render_complete_summary(imported: int, failed: int) -> Text:
    """Complete-albums outcome (warning when some tracks failed)."""
    parts = [(imported, COMPLETE_SUMMARY_IMPORTED), (failed, COMPLETE_SUMMARY_FAILED)]
    return summary(parts, COMPLETE_SUMMARY_NONE, kind="warning" if failed else "success")


def render_modify_metadata(
    fields: list[tuple[str, str, str]],
    cursor: int,
) -> Text:
    """Metadata editor: label  value, then Appliquer / Retour.

    fields: [(label, field_key, current_value), ...]
    """
    label_width = max((cell_len(label) for label, _, _ in fields), default=0)
    lines: list[Text | None] = [
        row(label.ljust(label_width), active=index == cursor, secondary=value, sep="  ")
        for index, (label, _key, value) in enumerate(fields)
    ]
    lines.append(Text())
    for offset, action in enumerate((APPLY, BACK)):
        lines.append(row(action, active=len(fields) + offset == cursor))
    return stack(*lines)


def render_modify_covers(
    covers: list[dict],
    cursor: int,
) -> Text:
    """Cover picker: album (year) ··· N pistes, then Retour."""
    lines: list[Text | None] = []
    for index, cover in enumerate(covers):
        year = cover.get("year", "")
        count = cover.get("track_count", 0)
        album = cover.get("album", "")
        label = f"{album} ({year})" if year else album
        badge = track_count(count) if count else ""
        lines.append(row(label, active=index == cursor, badge=badge))
    lines.append(Text())
    lines.append(row(BACK, active=cursor == len(covers)))
    return stack(*lines)


# ── Duplicates ─────────────────────────────────────────────────────────────


def render_duplicate_group(
    group: list[dict],
    best_idx: int,
    cursor: int,
    idx: int,
    total: int,
    actions: list[str],
) -> Text:
    """One library duplicate group: entries (keep one) then actions."""
    lines: list[Text | None] = [render_review_separator(idx, total), Text()]
    if any(entry.get("_possible_duplicate") for entry in group):
        lines.extend([status("warning", DUP_NEAR_MATCH), Text()])

    for index, entry in enumerate(group):
        duration = entry.get("duration") or 0
        secondary_parts = [
            part
            for part in (
                entry.get("artist", ""),
                entry.get("album", ""),
                _fmt_duration(duration) if duration else "",
            )
            if part
        ]
        is_best = index == best_idx
        lines.append(
            row(
                entry.get("title", ""),
                active=index == cursor,
                secondary=f" {DOT} ".join(secondary_parts),
                badge=REVIEW_RECOMMENDED if is_best else "",
                tone="success" if is_best else None,
            )
        )
    lines.append(Text())
    for offset, action in enumerate(actions):
        lines.append(row(action, active=len(group) + offset == cursor))
    return stack(*lines)


def render_playlist_duplicate_group(
    group: dict,
    cursor: int,
    idx: int,
    total: int,
    actions: list[str],
) -> Text:
    """One playlist with internal duplicates (entries read-only), then actions."""
    name = group.get("playlist_name", "")
    parent = group.get("parent", "")
    title = (
        DUP_PL_FOLDER_HEADER.format(folder=parent, name=name)
        if parent
        else DUP_PL_HEADER.format(name=name)
    )
    lines: list[Text | None] = [
        render_review_separator(idx, total),
        Text(),
        Text(_PAD + truncate(title, content_width() - GUTTER), style=S_STRONG),
        Text(),
    ]
    for entry in group.get("duplicates", []):
        label = entry.get("title", "") or entry.get("_apple_id", "")
        lines.append(
            row(
                label,
                secondary=entry.get("artist", ""),
                badge=f"×{entry.get('count', 2)}",
            )
        )
    lines.append(Text())
    for offset, action in enumerate(actions):
        lines.append(row(action, active=offset == cursor))
    return stack(*lines)


def render_duplicates_summary(
    removed: int, skipped: int, ignored: int, playlist_removed: int = 0
) -> Text:
    """Duplicates outcome."""
    parts = [
        (removed, DUP_SUMMARY_REMOVED),
        (playlist_removed, DUP_SUMMARY_PL_REMOVED),
        (skipped, DUP_SUMMARY_SKIPPED),
        (ignored, DUP_SUMMARY_IGNORED),
    ]
    return summary(parts, DUP_SUMMARY_NONE)


def render_modify_status(message: str) -> Text:
    """Working status during a long operation."""
    return status("busy", message)


def render_modify_result(success: bool, error: str = "") -> Text:
    """Modify outcome: success or human error message."""
    if success:
        return status("success", MODIFY_DONE)
    return status("error", MODIFY_ERRORS.get(error, error or MODIFY_ERROR_UNKNOWN))


# ── YouTube session prompt ─────────────────────────────────────────────────


def render_cookies_prompt(message: str, options: list[str], cursor: int) -> Text:
    """Session prompt: warning + selectable options."""
    lines: list[Text | None] = [status("warning", message), Text()]
    lines.extend(row(option, active=index == cursor) for index, option in enumerate(options))
    return stack(*lines)


# ── Discovery ──────────────────────────────────────────────────────────────


DISCOVERY_STEP_INDENT = DETAIL
"""Left indent of the progress bar and current title below a running step."""


def discovery_badge(last_run: dict, now: datetime) -> str:
    """Main-menu badge: "28 titres · il y a 3 j" ("nouveau" when never run)."""
    when = _parse_time(last_run.get("at"))
    if when is None:
        return DISCOVERY_BADGE_NEW
    parts: list[str] = []
    count = last_run.get("playlist_count")
    if isinstance(count, int) and not isinstance(count, bool) and count >= 0:
        parts.append(plural(count, DISCOVERY_TRACKS))
    parts.append(format_age(max(0.0, (now - when).total_seconds())))
    return f" {DOT} ".join(parts)


def discovery_reason(reason: object) -> str:
    """Why a track was picked: "proche de X, Y" / "un artiste que tu écoutes"."""
    if not isinstance(reason, dict):
        return ""
    seeds = [str(name) for name in reason.get("seeds") or [] if name]
    if reason.get("kind") == "seed":
        return DISCOVERY_REASON_SEED
    if reason.get("kind") == "related":
        if seeds:
            return DISCOVERY_REASON_RELATED.format(seeds=", ".join(seeds[:2]))
        return DISCOVERY_REASON_RELATED_ANY
    return ""


def render_discovery_counts(counts: dict) -> Text:
    """Garder N · Remplacer N · Ajouter N (one per line when too wide) + what "kept" means."""
    parts = [
        DISCOVERY_KEEP.format(count=_count(counts, "adopted")),
        DISCOVERY_REPLACE.format(count=_count(counts, "to_remove")),
        DISCOVERY_ADD.format(count=_count(counts, "to_import")),
    ]
    values = (_count(counts, "adopted"), _count(counts, "to_remove"), _count(counts, "to_import"))
    shown = [part for part, value in zip(parts, values) if value]
    if not shown:
        return status("skip", DISCOVERY_NOTHING)
    line = f" {DOT} ".join(shown)
    if cell_len(line) <= content_width() - GUTTER:
        block = Text(_PAD + line, style=S_STRONG)
    else:
        block = stack(*(Text(_PAD + truncate(part, content_width() - GUTTER)) for part in shown))
    if values[0]:
        block = stack(block, detail_wrapped(DISCOVERY_KEEP_DETAIL))
    return block


def render_genre_mix(slots: dict, per_genre: dict) -> Text | None:
    """One bar per genre: share of the playlist (accent) + new tracks (badge)."""
    clean = {str(genre): _int(value) for genre, value in slots.items() if _int(value) > 0}
    if not clean:
        return None
    col = content_width()
    total = max(clean.values())
    indent = _PAD + MARKER_EMPTY
    name_width = min(max(cell_len(genre) for genre in clean), max(MIN_TITLE, col // 3))
    lines: list[Text | None] = [section(DISCOVERY_SECTION_GENRES)]
    for genre, count in sorted(clean.items(), key=lambda item: (-item[1], item[0])):
        badge = str(count)
        bar_room = max(1, col - cell_len(indent) - name_width - 2 - cell_len(badge) - 2)
        filled = max(1, round(bar_room * count / total))
        new = min(filled, round(filled * _int(per_genre.get(genre)) / count)) if count else 0
        name = truncate(genre, name_width)
        line = Text(indent + name + " " * (name_width - cell_len(name) + 2))
        line.append(BAR * new, style=TONE["accent"])
        line.append(BAR * (filled - new), style=S_META)
        line.append(" " * (bar_room - filled + 2))
        line.append(badge, style=S_META)
        lines.append(line)
    return stack(*lines)


def render_discovery_preview(counts: dict, tracks: list[dict], cursor: int) -> Text:
    """Preview: counts, warnings, genre mix, then the planned tracks with reasons."""
    lines: list[Text | None] = [render_discovery_counts(counts)]
    undecided = _count(counts, "undecided")
    if undecided:
        lines.append(detail_wrapped(plural(undecided, DISCOVERY_UNDECIDED)))
    deferred = _count(counts, "deferred")
    if deferred:
        lines.append(detail_wrapped(plural(deferred, DISCOVERY_DEFERRED)))
    warnings = render_discovery_warnings(counts.get("warnings"))
    if warnings is not None:
        lines.extend((Text(), warnings))
    if not counts.get("genres"):
        lines.extend((Text(), notice("skip", DISCOVERY_NO_GENRES)))
        return stack(*lines)
    mix = render_genre_mix(
        counts.get("genre_slots") or {}, counts.get("to_import_per_genre") or {}
    )
    if mix is not None:
        lines.extend((Text(), mix))
    lines.append(Text())
    lines.append(section(DISCOVERY_SECTION_TRACKS))
    if not tracks:
        lines.append(empty(DISCOVERY_NO_TRACKS))
    for index, track in enumerate(tracks):
        lines.append(
            row(
                str(track.get("title") or ""),
                active=index == cursor,
                secondary=_track_secondary(track),
            )
        )
        reason = discovery_reason(track.get("reason"))
        if reason:
            lines.append(detail(reason))
    return stack(*lines)


def render_discovery_warnings(warnings: object) -> Text | None:
    """Known warnings as wrapped warning lines (unknown codes are skipped)."""
    if not isinstance(warnings, list):
        return None
    shown = [DISCOVERY_WARNINGS[code] for code in warnings if code in DISCOVERY_WARNINGS]
    if not shown:
        return None
    return stack(*(notice("warning", message) for message in dict.fromkeys(shown)))


def render_discovery_blocked(reason: str, warnings: object = None) -> Text:
    """Blocked plan: what is wrong and what to do (plus other warnings)."""
    message = DISCOVERY_BLOCKED.get(reason, DISCOVERY_BLOCKED_UNKNOWN)
    others = (
        [code for code in warnings or [] if code != reason] if isinstance(warnings, list) else []
    )
    extra = render_discovery_warnings(others)
    return stack(notice("error", message), Text() if extra else None, extra)


def render_discovery_progress(state: dict, *, cancelling: bool, waiting: str) -> Text:
    """Step list (done ✓, current …, next ·) + bar and title on the import step."""
    phase = str(state.get("phase") or "scan")
    order = [key for key, _ in DISCOVERY_PHASES]
    current_index = order.index(phase) if phase in order else 0
    lines: list[Text | None] = []
    for index, (key, label) in enumerate(DISCOVERY_PHASES):
        if index < current_index:
            lines.append(_step(CHECK, "success", label, ""))
            continue
        if index > current_index:
            lines.append(_step(DOT, "muted", label, S_META))
            continue
        lines.append(_step(ELLIPSIS, "accent", label, S_STRONG))
        total = _int(state.get("total"))
        if key == "import" and total:
            lines.append(_step_bar(_int(state.get("current")), total))
            title = str(state.get("current_title") or "")
            if title:
                lines.append(detail(title))
    failed = state.get("failed")
    if isinstance(failed, list) and failed:
        lines.append(Text())
        lines.append(status("warning", plural(len(failed), DISCOVERY_PROGRESS_FAILED)))
    if waiting:
        lines.append(Text())
        lines.append(notice("warning", waiting))
    if cancelling:
        # Apple Music's import can't be interrupted: say what the stop waits for.
        apple_busy = state.get("import_phase") == APPLE_IMPORT_PHASE
        lines.append(Text())
        lines.append(
            status("skip", APPLE_IMPORT_FINISHING if apple_busy else DISCOVERY_CANCELLING)
        )
    return stack(*lines)


def render_discovery_summary(result: dict | None) -> Text:
    """Outcome of a refresh: counts, playlist size, warnings, failures."""
    summary_data = result.get("summary") if isinstance(result, dict) else None
    if not isinstance(summary_data, dict):
        return status("error", DISCOVERY_FAILED)
    assert isinstance(result, dict)  # noqa: S101 — narrowed above
    if summary_data.get("blocked_reason"):
        return render_discovery_blocked(
            str(summary_data["blocked_reason"]), summary_data.get("warnings")
        )
    failed = [entry for entry in result.get("failed") or [] if isinstance(entry, dict)]
    playlist_count = summary_data.get("playlist_count")
    cancelled = bool(summary_data.get("cancelled"))
    lines: list[Text | None] = []
    if cancelled:
        lines.append(status("skip", DISCOVERY_CANCELLED))
    parts = [
        (_int(summary_data.get("imported")), DISCOVERY_SUMMARY_IMPORTED),
        (_int(summary_data.get("removed")), DISCOVERY_SUMMARY_REMOVED),
        (_int(summary_data.get("adopted")), DISCOVERY_SUMMARY_ADOPTED),
        (len(failed), DISCOVERY_SUMMARY_FAILED),
    ]
    playlist_failed = not cancelled and "playlist_count" in summary_data and playlist_count is None
    kind = "warning" if failed or playlist_failed else "success"
    if not cancelled or any(count for count, _ in parts):
        lines.append(summary(parts, DISCOVERY_SUMMARY_NONE, kind=kind))
    if isinstance(playlist_count, int) and not isinstance(playlist_count, bool):
        lines.append(detail_wrapped(plural(playlist_count, DISCOVERY_SUMMARY_COUNT)))
    vanished = _int(summary_data.get("vanished"))
    if vanished:
        lines.append(detail_wrapped(plural(vanished, DISCOVERY_SUMMARY_VANISHED)))
    undecided = _int(summary_data.get("kept_undecided"))
    if undecided:
        lines.append(detail_wrapped(plural(undecided, DISCOVERY_UNDECIDED)))
    if playlist_failed:
        lines.extend((Text(), notice("warning", DISCOVERY_SUMMARY_PLAYLIST_FAILED)))
    warnings = render_discovery_warnings(
        [code for code in summary_data.get("warnings") or [] if code != "cancelled"]
    )
    if warnings is not None:
        lines.extend((Text(), warnings))
    if failed:
        lines.extend((Text(), section(DISCOVERY_SECTION_FAILED)))
        for entry in failed[:MAX_FAILED_SHOWN]:
            lines.append(
                row(
                    str(entry.get("title") or entry.get("isrc") or ""),
                    secondary=str(entry.get("artist") or ""),
                    badge=_failure_label(entry),
                    tone="error",
                )
            )
        hidden = len(failed) - MAX_FAILED_SHOWN
        if hidden > 0:
            lines.append(detail(plural(hidden, DISCOVERY_MORE)))
    return stack(*lines)


def render_discovery_settings(
    fields: Sequence[tuple[str, int, int, int, int]],
    cursor: int,
    buffer: str,
    error: str,
) -> Text:
    """Settings rows: label ··· ‹ value › (typed digits replace the value).

    fields: (label, value, low, high, default) per setting.
    """
    lines: list[Text | None] = []
    for index, (label, value, low, high, default) in enumerate(fields):
        active = index == cursor
        shown = f"{buffer}_" if active and buffer else str(value)
        lines.append(row(label, active=active, badge=f"‹ {shown} ›"))
        if active:
            lines.append(
                detail(DISCOVERY_SETTING_RANGE.format(low=low, high=high, default=default))
            )
    if error:
        lines.extend((Text(), notice("error", error)))
    return stack(*lines)


def discovery_setting_error(low: int, high: int) -> str:
    """Validation message for an out-of-range setting."""
    return DISCOVERY_SETTING_INVALID.format(low=low, high=high)


# ── Private Functions ───────────────────────────────────────────────────────


def _fmt_duration(seconds: int) -> str:
    """Format seconds as m:ss (e.g. 185 → '3:05')."""
    return f"{seconds // 60}:{seconds % 60:02d}"


def _compose(prefix: list[Part], body: list[Part], badge: str, badge_style: str | Style) -> Text:
    """Assemble prefix + body (truncated) + right-aligned badge on the column."""
    col = content_width()
    prefix_width = sum(cell_len(text) for text, _ in prefix)
    shown_badge = truncate(badge, max(0, col // 2)) if badge else ""
    badge_room = cell_len(shown_badge) + 2 if shown_badge else 0
    available = max(1, col - prefix_width - badge_room)

    txt = Text()
    for text, style in prefix:
        txt.append(text, style=style)
    used = 0
    for position, (text, style) in enumerate(body):
        remaining = available - used
        width = cell_len(text)
        if width <= remaining:
            txt.append(text, style=style)
            used += width
            continue
        # Label always shows (cut if needed); the first secondary part may be
        # cut when there is real room; later " · " parts are kept whole or
        # dropped (never "2 pis…" or "20…").
        if position == 0 or (position == 1 and remaining >= MIN_PART):
            cut = truncate(text, remaining)
            txt.append(cut, style=style)
            used += cell_len(cut)
        break
    if shown_badge:
        gap = max(2, col - prefix_width - used - cell_len(shown_badge))
        txt.append(" " * gap)
        txt.append(shown_badge, style=badge_style)
    return txt


def _hints_width(pairs: list[tuple[str, str]], separator: str) -> int:
    """Cells taken by the hint bar for these pairs and separator."""
    if not pairs:
        return 0
    body = sum(cell_len(key) + 1 + cell_len(label) for key, label in pairs)
    return body + cell_len(separator) * (len(pairs) - 1)


def _hints_text(pairs: list[tuple[str, str]], separator: str) -> Text:
    """Styled hint bar (key bold, label muted)."""
    txt = Text()
    for index, (key, label) in enumerate(pairs):
        if index:
            txt.append(separator, style=S_META)
        txt.append(key, style=S_KEY)
        txt.append(f" {label}", style=S_META)
    return txt


def _wrap_words(text: str, width: int) -> list[str]:
    """Greedy word wrap on cell width; a word longer than width is cut."""
    lines: list[str] = []
    current = ""
    # Split on plain spaces only: non-breaking spaces keep « Découverte » whole.
    for word in (part for part in text.split(" ") if part):
        candidate = f"{current} {word}" if current else word
        if cell_len(candidate) <= width:
            current = candidate
            continue
        if current:
            lines.append(current)
        current = truncate(word, width)
    lines.append(current)
    return lines


def _parse_time(value: object) -> datetime | None:
    """ISO timestamp → aware datetime (naive = UTC), None when invalid."""
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _int(value: object) -> int:
    """Non-negative int from a JSON value (anything else → 0)."""
    if isinstance(value, bool) or not isinstance(value, int):
        return 0
    return max(0, value)


def _count(counts: dict, key: str) -> int:
    return _int(counts.get(key))


def _track_secondary(track: dict) -> str:
    """artist · genre · year (empty parts dropped)."""
    year = track.get("year")
    parts = [
        str(track.get("artist") or ""),
        str(track.get("genre") or ""),
        str(year) if isinstance(year, int) and not isinstance(year, bool) and year > 0 else "",
    ]
    return f" {DOT} ".join(part for part in parts if part)


def _failure_label(entry: dict) -> str:
    for key in ("detail", "reason"):
        label = DISCOVERY_FAILURE_LABELS.get(str(entry.get(key) or ""))
        if label:
            return label
    return DISCOVERY_FAILURE_UNKNOWN


def _step(glyph: str, tone: str, label: str, label_style: str) -> Text:
    """One step of the discovery progress list."""
    txt = Text(_PAD)
    txt.append(glyph, style=TONE[tone])
    txt.append(" " + truncate(label, content_width() - GUTTER - 2), style=label_style)
    return txt


def _step_bar(current: int, total: int) -> Text:
    """Progress bar below the running step: ━ fill + % + n/total."""
    safe_current = max(0, min(current, total))
    ratio = safe_current / total if total else 0.0
    tail = f"  {round(ratio * 100):>3d} %  {safe_current}/{total}"
    width = max(MIN_BAR, content_width() - DISCOVERY_STEP_INDENT - cell_len(tail))
    filled = int(width * ratio)
    txt = Text(" " * DISCOVERY_STEP_INDENT)
    txt.append(BAR * filled, style=TONE["accent"])
    txt.append(RULE * (width - filled), style=S_RULE)
    txt.append(tail, style=S_META)
    return txt
