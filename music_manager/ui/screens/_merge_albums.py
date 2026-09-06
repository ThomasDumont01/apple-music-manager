"""Album-merge mixin — review safe merges and related album editions."""

from typing import TYPE_CHECKING

from textual import work

from music_manager.ui.render import render_help, render_sub_header
from music_manager.ui.styles import CHECK
from music_manager.ui.text import HELP_BACK

if TYPE_CHECKING:
    from music_manager.options.merge_albums import AlbumMergeScan
    from music_manager.ui.screens._protocol import MenuScreenProto

    _MixinBase = MenuScreenProto
else:
    _MixinBase = object


class MergeAlbumsMixin(_MixinBase):
    """Detect and apply safe album-edition changes after explicit review."""

    def _start_merge_albums(self) -> None:
        """Scan the library for verified album merge candidates."""
        from music_manager.ui.text import MERGE_SCANNING, MERGE_TITLE  # noqa: PLC0415

        if not (self._tracks_store and self._albums_store):
            return
        self._return_to = "tools"
        self._view = "merging_scan"
        self._set_header(render_sub_header(MERGE_TITLE))
        self._set_body(render_help(f"\n  {MERGE_SCANNING}", with_newline=False))
        self._set_help("")
        self._scan_album_merges()

    def _render_merge_scan_progress(self, current: int, total: int, album: str) -> None:
        """Show progress while album tracklists are checked."""
        from rich.text import Text as RichText  # noqa: PLC0415

        from music_manager.ui.styles import BLUE  # noqa: PLC0415
        from music_manager.ui.text import MERGE_SCANNING  # noqa: PLC0415

        pct = current / total if total else 0
        bar_width = 30
        filled = int(bar_width * pct)
        bar = "█" * filled + "░" * (bar_width - filled)
        body = RichText()
        body.append(f"\n  {MERGE_SCANNING}  ", style="dim")
        body.append(f"[{bar}]", style=f"bold {BLUE}")
        body.append(f"  {current}/{total}\n", style="dim")
        if album:
            body.append(f"  {album}\n", style="dim")
        self._set_body(body)

    @work(thread=True)
    def _scan_album_merges(self) -> None:
        """Build categorized candidates in the background; network calls may be needed."""
        from music_manager.options.merge_albums import (  # noqa: PLC0415
            AlbumMergeScan,
            find_album_merge_scan,
        )

        if not (self._tracks_store and self._albums_store):
            self.app.call_from_thread(self._on_album_merges_found, AlbumMergeScan())
            return
        try:
            scan = find_album_merge_scan(
                self._tracks_store,
                self._albums_store,
                on_progress=lambda current, total, album: self.app.call_from_thread(
                    self._render_merge_scan_progress, current, total, album
                ),
            )
        except Exception:  # noqa: BLE001
            scan = AlbumMergeScan()
        self.app.call_from_thread(self._on_album_merges_found, scan)

    def _on_album_merges_found(self, scan: "AlbumMergeScan") -> None:
        """Show actionable merges and close editions, or the no-match summary."""
        from music_manager.ui.text import (  # noqa: PLC0415
            HELP_MERGE,
            MERGE_APPLY,
            MERGE_BACK,
            MERGE_NONE_FOUND,
            MERGE_TITLE,
        )

        candidates = scan.candidates
        related_editions = scan.related_editions
        if not candidates and not related_editions:
            from rich.text import Text as RichText  # noqa: PLC0415

            self._view = "summary"
            self._set_header(render_sub_header(MERGE_TITLE))
            body = RichText()
            body.append(f"\n  {CHECK}  ", style="green")
            body.append(f"{MERGE_NONE_FOUND}\n")
            self._set_body(body)
            self._set_help(HELP_BACK, with_newline=False)
            return

        self._merge_candidates = candidates
        self._merge_related_editions = related_editions
        self._merge_checks = [False] * len(candidates)
        self._merge_cursor = 0
        self._merge_actions = [MERGE_APPLY, MERGE_BACK] if candidates else [MERGE_BACK]
        self._view = "merging"
        self._set_header(render_sub_header(f"{MERGE_TITLE}  ({len(candidates)} proposition(s))"))
        self._refresh_merge_body()
        self._set_help(HELP_MERGE)

    def _refresh_merge_body(self) -> None:
        """Render the candidate checklist."""
        from music_manager.ui.render import render_album_merges  # noqa: PLC0415

        self._set_body(
            render_album_merges(
                self._merge_candidates,
                self._merge_related_editions,
                self._merge_checks,
                self._merge_cursor,
                self._merge_actions,
            )
        )

    def _merge_select(self) -> None:
        """Toggle a candidate or apply the checked merge operations."""
        from music_manager.ui.text import MERGE_APPLY, MERGE_TITLE  # noqa: PLC0415

        candidate_count = len(self._merge_candidates)
        if self._merge_cursor < candidate_count:
            checked = not self._merge_checks[self._merge_cursor]
            self._merge_checks[self._merge_cursor] = checked
            if checked:
                apple_id = self._merge_candidates[self._merge_cursor].apple_id
                for index, candidate in enumerate(self._merge_candidates):
                    if index != self._merge_cursor and candidate.apple_id == apple_id:
                        self._merge_checks[index] = False
            self._refresh_merge_body()
            return
        action_index = self._merge_cursor - candidate_count
        action = self._merge_actions[action_index]
        if action == MERGE_APPLY:
            selected = [
                candidate
                for candidate, checked in zip(self._merge_candidates, self._merge_checks)
                if checked
            ]
            if selected:
                self._view = "merging_progress"
                self._set_header(render_sub_header(MERGE_TITLE))
                self._set_body(render_help("\n  Fusion des albums...", with_newline=False))
                self._set_help("")
                self._apply_album_merges(selected)
            return
        self._switch_view("tools")

    @work(thread=True)
    def _apply_album_merges(self, candidates: list) -> None:
        """Apply selected edition changes in the background."""
        from music_manager.options.merge_albums import merge_album_candidates  # noqa: PLC0415

        if not (self._paths and self._tracks_store and self._albums_store):
            self.app.call_from_thread(self._show_album_merge_summary, None)
            return
        try:
            result = merge_album_candidates(
                candidates,
                self._paths,
                self._tracks_store,
                self._albums_store,
                on_progress=lambda current, total, title: self.app.call_from_thread(
                    self._render_merge_apply_progress, current, total, title
                ),
            )
        except Exception:  # noqa: BLE001
            result = None
        self.app.call_from_thread(self._show_album_merge_summary, result)

    def _render_merge_apply_progress(self, current: int, total: int, title: str) -> None:
        """Show progress while selected tracks are being moved."""
        self._set_body(render_help(f"\n  Fusion {current}/{total}  {title}", with_newline=False))

    def _show_album_merge_summary(self, result: object) -> None:
        """Display the result of the selected merges."""
        from rich.text import Text as RichText  # noqa: PLC0415

        from music_manager.ui.text import MERGE_TITLE  # noqa: PLC0415

        self._view = "summary"
        self._set_header(render_sub_header(MERGE_TITLE))
        body = RichText()
        if result is None:
            body.append("\n  Impossible de fusionner les albums.\n", style="red")
        else:
            body.append(f"\n  {CHECK}  ", style="green")
            body.append(f"{result.merged} piste(s) rattachée(s) à un album\n")  # type: ignore[attr-defined]
            if result.failed:  # type: ignore[attr-defined]
                body.append(f"  {result.failed} proposition(s) non appliquée(s)\n", style="yellow")  # type: ignore[attr-defined]
        self._set_body(body)
        self._set_help(HELP_BACK, with_newline=False)
