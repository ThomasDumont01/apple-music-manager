"""Setup screen — first launch: scan library + ISRC + baseline snapshot."""

from rich.text import Text
from textual import work
from textual.binding import Binding

from music_manager.ui.render import header, progress, stack, status
from music_manager.ui.screens._base import BaseScreen
from music_manager.ui.text import (
    HELP_SETUP,
    HELP_SETUP_DONE,
    SETUP_DETECTED,
    SETUP_IDENTIFIED,
    SETUP_RESOLVE_ISRC,
    SETUP_SCAN_ISRC,
    SETUP_SCAN_LIBRARY,
    SETUP_TITLE,
    SETUP_TO_IDENTIFY,
    plural,
)

# ── Screen ──────────────────────────────────────────────────────────────────


class SetupScreen(BaseScreen):
    """First launch: scan iTunes library, read ISRCs, save baseline."""

    BINDINGS = [
        Binding("enter", "continue", "Continue", show=False),
    ]

    def __init__(self) -> None:
        super().__init__()
        self._state = "running"
        self._tracks_total = 0
        self._isrc_count = 0
        self._resolved_count = 0
        self._done_lines: list[Text] = []  # completed progress blocks (frozen)

    def on_mount(self) -> None:
        """Start setup in background."""
        super().on_mount()
        self._set_header(lambda: header(SETUP_TITLE))
        self._set_help(HELP_SETUP)
        self._set_body(lambda: Text(""))
        self._run_setup()

    def _render_progress(self, label: str, current: int, total: int) -> None:
        """Render: frozen done blocks + current live progress block."""
        blocks: list[Text | None] = []
        for line in self._done_lines:
            blocks.extend([line, Text()])
        blocks.append(progress(label, current, total))
        self._set_body(lambda: stack(*blocks))

    def _freeze_progress(self, label: str, total: int) -> None:
        """Freeze a completed phase as a success status line."""
        self._done_lines.append(status("success", label, str(total)))

    # ── Setup worker ───────────────────────────────────────────────────────

    @work(thread=True)
    def _run_setup(self) -> None:
        """Run first-launch setup: scan library → scan ISRC → save baseline."""
        from music_manager.core.config import save_config  # noqa: PLC0415
        from music_manager.core.logger import log_event  # noqa: PLC0415
        from music_manager.services.tagger import scan_isrc  # noqa: PLC0415

        apple = self.app.apple  # type: ignore[attr-defined]
        paths = self.app.paths  # type: ignore[attr-defined]

        # Phase 1: Scan iTunes library
        def on_library_progress(current: int, total: int) -> None:
            self.app.call_from_thread(self._render_progress, SETUP_SCAN_LIBRARY, current, total)

        entries = apple.scan(on_progress=on_library_progress)
        self._tracks_total = len(entries)
        self.app.call_from_thread(self._freeze_progress, SETUP_SCAN_LIBRARY, self._tracks_total)

        # Phase 2: Scan ISRCs from audio files
        def on_isrc_progress(current: int, total: int) -> None:
            self.app.call_from_thread(self._render_progress, SETUP_SCAN_ISRC, current, total)

        isrc_count = scan_isrc(entries, on_progress=on_isrc_progress)
        self._isrc_count = isrc_count
        self.app.call_from_thread(self._freeze_progress, SETUP_SCAN_ISRC, isrc_count)

        # Phase 3: Save baseline to tracks.json
        from music_manager.services.tracks import Tracks  # noqa: PLC0415

        tracks = Tracks(paths.tracks_path)
        for entry in entries.values():
            entry_dict = entry.to_dict()
            entry_dict["origin"] = "baseline"
            entry_dict["status"] = None
            tracks.add(entry.apple_id, entry_dict)
        tracks.save()

        # Phase 4: Resolve ISRC → Deezer (auto-identify tracks with ISRC)
        from concurrent.futures import ThreadPoolExecutor, as_completed  # noqa: PLC0415

        from music_manager.core.models import Track  # noqa: PLC0415
        from music_manager.services.albums import Albums  # noqa: PLC0415
        from music_manager.services.resolver import resolve  # noqa: PLC0415

        albums = Albums(paths.albums_path)
        with_isrc = [
            (aid, e) for aid, e in tracks.all().items() if e.get("isrc") and not e.get("deezer_id")
        ]
        resolved_count = 0

        if with_isrc:
            total_isrc = len(with_isrc)

            def _resolve_one(item: tuple[str, dict]) -> tuple[str, Track | None]:
                apple_id, entry = item
                isrc_val = entry.get("isrc") or ""
                title = entry.get("title") or ""
                artist = entry.get("artist") or ""
                album_name = entry.get("album") or ""
                resolution = resolve(title, artist, album_name, isrc_val, albums)
                if resolution.status == "resolved" and resolution.track:
                    return (apple_id, resolution.track)
                return (apple_id, None)

            done = 0
            with ThreadPoolExecutor(max_workers=4) as pool:
                futures = {pool.submit(_resolve_one, item): item for item in with_isrc}
                for future in as_completed(futures):
                    done += 1
                    self.app.call_from_thread(
                        self._render_progress,
                        SETUP_RESOLVE_ISRC,
                        done,
                        total_isrc,
                    )
                    apple_id, trk = future.result()
                    if trk is not None:
                        tracks.update(
                            apple_id,
                            {
                                "deezer_id": trk.deezer_id,
                                "album_id": trk.album_id,
                                "isrc": trk.isrc,
                                "cover_url": trk.cover_url,
                                "genre": trk.genre,
                                "release_date": trk.release_date,
                                "track_number": trk.track_number,
                                "total_tracks": trk.total_tracks,
                                "disk_number": trk.disk_number,
                                "total_discs": trk.total_discs,
                                "album_artist": trk.album_artist,
                                "duration": trk.duration,
                                "preview_url": trk.preview_url,
                            },
                        )
                        resolved_count += 1

            tracks.save()
            albums.save()
            self.app.call_from_thread(
                self._freeze_progress,
                SETUP_RESOLVE_ISRC,
                resolved_count,
            )

        self._resolved_count = resolved_count
        save_config({"setup_done": True})

        log_event(
            "first_launch",
            total_tracks=len(entries),
            tracks_with_isrc=isrc_count,
            resolved_deezer=resolved_count,
        )

        self.app.tracks_store = tracks  # type: ignore[attr-defined]
        self.app.albums_store = albums  # type: ignore[attr-defined]
        self.app.call_from_thread(self._on_setup_done)

    def _on_setup_done(self) -> None:
        """Setup complete — append summary below frozen progress bars."""
        self._state = "done"

        lines: list[Text | None] = list(self._done_lines)
        lines.append(Text())
        lines.append(status("success", SETUP_DETECTED.format(count=self._tracks_total)))
        if self._resolved_count:
            lines.append(status("success", plural(self._resolved_count, SETUP_IDENTIFIED)))
        unresolved = self._tracks_total - self._resolved_count
        if unresolved:
            lines.append(status("info", SETUP_TO_IDENTIFY.format(count=unresolved)))
        body = stack(*lines)

        self._set_body(body)
        self._set_help(HELP_SETUP_DONE)

    # ── Actions ────────────────────────────────────────────────────────────

    def action_continue(self) -> None:
        """Enter key."""
        if self._state == "done":
            self.app.on_setup_done(  # type: ignore[attr-defined]
                self._tracks_total, self._isrc_count
            )
