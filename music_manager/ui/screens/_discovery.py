"""Découverte mixin — preview, run, summary and settings of the discovery playlist.

Every call to ``options.discovery`` is blocking (Deezer, Apple Music): it
runs in a Textual thread worker and reports back via ``call_from_thread``.
A token discards results that arrive after the user left the screen.
"""

from datetime import UTC, datetime
from typing import TYPE_CHECKING

from rich.text import Text
from textual import events, work

from music_manager.core.logger import log_event
from music_manager.options.discovery import SETTING_DEFAULTS, SETTING_LIMITS
from music_manager.ui.render import (
    detail,
    detail_wrapped,
    discovery_badge,
    discovery_setting_error,
    header,
    notice,
    render_discovery_blocked,
    render_discovery_preview,
    render_discovery_progress,
    render_discovery_settings,
    render_discovery_summary,
    stack,
    status,
)
from music_manager.ui.screens._views import View
from music_manager.ui.text import (
    APP_NAME,
    DISCOVERY_GENRES,
    DISCOVERY_LOADING,
    DISCOVERY_LOADING_DETAIL,
    DISCOVERY_NO_APPLE,
    DISCOVERY_PREVIEW_FAILED,
    DISCOVERY_SETTING_IMPORTS,
    DISCOVERY_SETTING_SIZE,
    DISCOVERY_SETTINGS_SAVE_FAILED,
    DISCOVERY_SETTINGS_TITLE,
    DISCOVERY_TITLE,
    HELP_BACK,
    HELP_DISCOVERY_BLOCKED,
    HELP_DISCOVERY_EMPTY,
    HELP_DISCOVERY_LOADING,
    HELP_DISCOVERY_LOCKED,
    HELP_DISCOVERY_PREVIEW,
    HELP_DISCOVERY_RUNNING,
    HELP_DISCOVERY_SETTINGS,
    HELP_WORKING,
    MENU_WARN_DETAIL,
    MENU_WARN_REMOVAL_BLOCKED,
    MENU_WARN_SCAN_FAILED,
    PROMPT_DISCOVERY_CANCEL,
    RATE_LIMIT_REASON,
    RATE_LIMIT_WAIT,
    format_wait,
    plural,
)

if TYPE_CHECKING:
    from music_manager.services.apple import Apple
    from music_manager.ui.screens._protocol import MenuScreenProto

    _MixinBase = MenuScreenProto
else:
    _MixinBase = object

# ── Constants ───────────────────────────────────────────────────────────────

SETTING_KEYS = ("size", "max_imports_per_run")
SETTING_LABELS = {"size": DISCOVERY_SETTING_SIZE, "max_imports_per_run": DISCOVERY_SETTING_IMPORTS}
# Defaults + bounds come from options.discovery (SETTING_DEFAULTS / SETTING_LIMITS);
# update_settings() validates again and raises ValueError out of range.
MAX_TYPED_DIGITS = 3

DISCOVERY_VIEWS = frozenset(
    view.value
    for view in (
        View.DISCOVERY_LOADING,
        View.DISCOVERY_PREVIEW,
        View.DISCOVERY_BLOCKED,
        View.DISCOVERY_RUNNING,
        View.DISCOVERY_SUMMARY,
        View.DISCOVERY_SETTINGS,
    )
)

# ── Mixin ───────────────────────────────────────────────────────────────────


class DiscoveryMixin(_MixinBase):
    """Découverte flow methods for MenuScreen."""

    # ── Main menu ──────────────────────────────────────────────────────────

    def _discovery_menu_badge(self) -> str:
        """Badge of the main-menu entry ("28 titres · il y a 3 j" / "nouveau")."""
        from music_manager.options import discovery as discovery_options  # noqa: PLC0415

        if not self._paths:
            return discovery_badge({}, datetime.now(UTC))
        try:
            last = discovery_options.last_run(self._paths)
        except Exception:  # noqa: BLE001 — a badge never breaks the menu
            last = {}
        return discovery_badge(last if isinstance(last, dict) else {}, datetime.now(UTC))

    def _menu_warning(self) -> Text | None:
        """One-line warning above the main menu when the launch sync was skipped."""
        message = ""
        if getattr(self.app, "scan_failed", False):
            message = MENU_WARN_SCAN_FAILED
        else:
            last_sync = getattr(self.app, "last_sync", None)
            if getattr(last_sync, "removal_blocked", False) is True:
                message = MENU_WARN_REMOVAL_BLOCKED
        if not message:
            return None
        return stack(notice("warning", message), detail_wrapped(MENU_WARN_DETAIL))

    # ── Preview ────────────────────────────────────────────────────────────

    def _start_discovery(self) -> None:
        """Main-menu entry: compute what a refresh would do (dry run)."""
        log_event("option_selected", option="discovery")
        self._return_to = "main"
        self._discovery_load_preview()

    def _discovery_load_preview(self) -> None:
        """Show the loading state and start the preview worker."""
        self._items = []
        self._selectable = []
        self._discovery_token += 1
        self._view = View.DISCOVERY_LOADING.value
        self._set_header(self._discovery_header)
        self._set_body(
            lambda: stack(status("busy", DISCOVERY_LOADING), detail(DISCOVERY_LOADING_DETAIL))
        )
        self._set_help(HELP_DISCOVERY_LOADING)
        if self._discovery_apple() is None:
            self._on_discovery_preview(self._discovery_token, {"error": "no_apple"})
            return
        self._discovery_preview_worker(self._discovery_token)

    def _discovery_apple(self) -> "Apple | None":
        """The app's Apple Music wrapper (None in tests / when unavailable)."""
        return getattr(self.app, "apple", None)

    @work(thread=True, exclusive=True, group="discovery-preview")
    def _discovery_preview_worker(self, token: int) -> None:
        """Dry run in the background (Deezer lookups, nothing written)."""
        from music_manager.options import discovery as discovery_options  # noqa: PLC0415

        outcome: dict
        paths, tracks_store, albums_store = self._paths, self._tracks_store, self._albums_store
        apple = self._discovery_apple()
        if apple is None:
            outcome = {"error": "no_apple"}
        elif not (paths and tracks_store and albums_store):
            outcome = {"error": "failed"}
        else:
            try:
                data = discovery_options.preview(paths, tracks_store, albums_store, apple)
                settings = discovery_options.get_settings(paths)
                outcome = {**data, "settings": settings}
            except Exception as exc:  # noqa: BLE001
                log_event("discovery_preview_error", error=str(exc)[:200])
                outcome = {"error": "failed"}
        self.app.call_from_thread(self._on_discovery_preview, token, outcome)

    def _on_discovery_preview(self, token: int, outcome: dict) -> None:
        """Preview ready: show it unless the user already left."""
        if token != self._discovery_token or self._view != View.DISCOVERY_LOADING.value:
            return
        error = outcome.get("error")
        if error:
            self._discovery_error = (
                DISCOVERY_NO_APPLE if error == "no_apple" else DISCOVERY_PREVIEW_FAILED
            )
            self._discovery_counts = {}
            self._discovery_tracks = []
            self._show_discovery_preview()
            return
        self._discovery_error = ""
        counts = outcome.get("counts") if isinstance(outcome.get("counts"), dict) else {}
        plan = outcome.get("plan") if isinstance(outcome.get("plan"), dict) else {}
        settings = outcome.get("settings")
        self._discovery_counts = dict(counts or {})
        self._discovery_tracks = [
            track for track in (plan or {}).get("to_import") or [] if isinstance(track, dict)
        ]
        if isinstance(settings, dict):
            self._discovery_settings = {
                key: int(settings.get(key) or SETTING_DEFAULTS[key]) for key in SETTING_KEYS
            }
        self._discovery_cursor = 0
        self._show_discovery_preview()

    def _show_discovery_preview(self) -> None:
        """Preview (or blocked) state from the stored plan."""
        self._set_header(self._discovery_header)
        if self._discovery_error:
            self._view = View.DISCOVERY_BLOCKED.value
            message = self._discovery_error
            self._set_body(lambda: notice("error", message))
            self._set_help(HELP_DISCOVERY_BLOCKED)
            return
        blocked = str(self._discovery_counts.get("blocked_reason") or "")
        if blocked:
            self._view = View.DISCOVERY_BLOCKED.value
            warnings = self._discovery_counts.get("warnings")
            self._set_body(lambda: render_discovery_blocked(blocked, warnings))
            self._set_help(HELP_DISCOVERY_BLOCKED)
            return
        self._view = View.DISCOVERY_PREVIEW.value
        self._refresh_discovery_preview()
        self._set_help(HELP_DISCOVERY_PREVIEW if self._discovery_tracks else HELP_DISCOVERY_EMPTY)

    def _refresh_discovery_preview(self) -> None:
        self._set_body(
            lambda: render_discovery_preview(
                self._discovery_counts, self._discovery_tracks, self._discovery_cursor
            )
        )

    def _discovery_header(self) -> Text:
        genres = self._discovery_counts.get("genres") if self._discovery_counts else None
        meta = plural(len(genres), DISCOVERY_GENRES) if isinstance(genres, list) and genres else ""
        return header(DISCOVERY_TITLE, meta, (APP_NAME,))

    # ── Run ────────────────────────────────────────────────────────────────

    def _start_discovery_run(self) -> None:
        """Enter on the preview: refresh for real in a worker."""
        if not (self._paths and self._tracks_store and self._albums_store):
            return
        if self._discovery_apple() is None:
            return
        log_event("discovery_ui_start", planned=len(self._discovery_tracks))
        self._discovery_cancel = False
        self._discovery_cancel_pending = False
        self._discovery_wait = ""
        self._discovery_state = {"phase": "scan"}
        self._view = View.DISCOVERY_RUNNING.value
        self._set_header(lambda: header(DISCOVERY_TITLE, crumb=(APP_NAME,)))
        self._refresh_discovery_progress()
        self._set_help(HELP_DISCOVERY_RUNNING)
        self._discovery_run_worker()

    @work(thread=True, exclusive=True, group="discovery-run")
    def _discovery_run_worker(self) -> None:
        """Rescan, sync, refresh. Stores are saved by the controller itself."""
        from music_manager.options import discovery as discovery_options  # noqa: PLC0415
        from music_manager.services.youtube import (  # noqa: PLC0415
            reset_throttle,
            set_cancel_check,
            set_rate_limit_callback,
        )

        def _on_progress(state: dict) -> None:
            self.app.call_from_thread(self._on_discovery_progress, dict(state))

        def _on_rate_limit(seconds: int, reason: str) -> None:
            self.app.call_from_thread(self._on_discovery_rate_limit, seconds, reason)

        paths, tracks_store, albums_store = self._paths, self._tracks_store, self._albums_store
        apple = self._discovery_apple()
        if not (paths and tracks_store and albums_store and apple):
            self.app.call_from_thread(self._on_discovery_done, None)
            return
        result: dict | None
        reset_throttle()
        set_rate_limit_callback(_on_rate_limit)
        set_cancel_check(lambda: self._discovery_cancel)
        try:
            result = discovery_options.run(
                paths,
                tracks_store,
                albums_store,
                apple,
                on_progress=_on_progress,
                should_cancel=lambda: self._discovery_cancel,
                force=False,
            )
        except Exception as exc:  # noqa: BLE001
            log_event("discovery_ui_error", error=str(exc)[:200])
            result = None
        finally:
            set_rate_limit_callback(None)
            set_cancel_check(None)
        self.app.call_from_thread(self._on_discovery_done, result)

    def _on_discovery_progress(self, state: dict) -> None:
        """Live status from the controller (phase, current/total, title)."""
        if self._view != View.DISCOVERY_RUNNING.value:
            return
        self._discovery_state = state
        if state.get("phase") != "import":
            self._discovery_wait = ""
        if state.get("cancellable") is False and self._discovery_cancel_pending:
            self._discovery_cancel_pending = False
        self._refresh_discovery_progress()
        if not self._discovery_cancel_pending:
            self._set_help(self._discovery_running_help())

    def _on_discovery_rate_limit(self, seconds: int, reason: str) -> None:
        """YouTube backoff: say why the bar stands still."""
        wait = format_wait(seconds)
        if reason:
            self._discovery_wait = RATE_LIMIT_REASON.format(reason=reason, wait=wait)
        else:
            self._discovery_wait = RATE_LIMIT_WAIT.format(wait=wait)
        if self._view == View.DISCOVERY_RUNNING.value:
            self._refresh_discovery_progress()

    def _refresh_discovery_progress(self) -> None:
        self._set_body(
            lambda: render_discovery_progress(
                self._discovery_state,
                cancelling=self._discovery_cancel,
                waiting=self._discovery_wait,
            )
        )

    def _discovery_running_help(self):
        if self._discovery_cancel:
            return HELP_WORKING
        if self._discovery_state.get("cancellable") is False:
            return HELP_DISCOVERY_LOCKED
        return HELP_DISCOVERY_RUNNING

    def _on_discovery_done(self, result: dict | None) -> None:
        """Refresh finished (or failed): show the summary."""
        log_event(
            "discovery_ui_end",
            ok=result is not None,
            **{
                key: value
                for key, value in ((result or {}).get("summary") or {}).items()
                if key in ("imported", "removed", "adopted", "cancelled")
            },
        )
        self._discovery_cancel_pending = False
        self._discovery_result = result
        self._view = View.DISCOVERY_SUMMARY.value
        self._return_to = "main"
        self._set_header(lambda: header(DISCOVERY_TITLE, crumb=(APP_NAME,)))
        self._set_body(lambda: render_discovery_summary(self._discovery_result))
        self._set_help(HELP_BACK)

    def _discovery_ask_cancel(self) -> None:
        """Esc while running: ask in the hint bar (the refresh keeps going)."""
        if self._discovery_cancel or self._discovery_state.get("cancellable") is False:
            return
        self._discovery_cancel_pending = True
        from music_manager.ui.text import DISCOVERY_CANCEL_QUESTION  # noqa: PLC0415

        self._set_prompt(DISCOVERY_CANCEL_QUESTION, PROMPT_DISCOVERY_CANCEL)

    def _discovery_resume(self) -> None:
        self._discovery_cancel_pending = False
        self._set_help(self._discovery_running_help())

    def _discovery_confirm_cancel(self) -> None:
        """Cancel confirmed: stop after the current track, keep what is done."""
        self._discovery_cancel_pending = False
        self._discovery_cancel = True
        log_event("discovery_ui_cancel")
        self._refresh_discovery_progress()
        self._set_help(HELP_WORKING)

    # ── Settings ───────────────────────────────────────────────────────────

    def _open_discovery_settings(self) -> None:
        """'s' on the preview: edit size and imports per refresh."""
        from music_manager.options import discovery as discovery_options  # noqa: PLC0415

        if self._paths and not self._discovery_settings:
            try:
                current = discovery_options.get_settings(self._paths)
            except Exception:  # noqa: BLE001
                current = {}
            self._discovery_settings = {
                key: int(current.get(key) or SETTING_DEFAULTS[key]) for key in SETTING_KEYS
            }
        if not self._discovery_settings:
            self._discovery_settings = dict(SETTING_DEFAULTS)
        self._discovery_settings_draft = dict(self._discovery_settings)
        self._discovery_settings_cursor = 0
        self._discovery_settings_buffer = ""
        self._discovery_settings_error = ""
        self._view = View.DISCOVERY_SETTINGS.value
        self._set_header(
            lambda: header(DISCOVERY_SETTINGS_TITLE, crumb=(APP_NAME, DISCOVERY_TITLE))
        )
        self._refresh_discovery_settings()
        self._set_help(HELP_DISCOVERY_SETTINGS)

    def _refresh_discovery_settings(self) -> None:
        self._set_body(
            lambda: render_discovery_settings(
                [
                    (
                        SETTING_LABELS[key],
                        self._discovery_settings_draft[key],
                        *SETTING_LIMITS[key],
                        SETTING_DEFAULTS[key],
                    )
                    for key in SETTING_KEYS
                ],
                self._discovery_settings_cursor,
                self._discovery_settings_buffer,
                self._discovery_settings_error,
            )
        )

    def _discovery_commit_buffer(self) -> bool:
        """Apply typed digits to the active field. False when out of range."""
        if not self._discovery_settings_buffer:
            return True
        value = int(self._discovery_settings_buffer)
        key = SETTING_KEYS[self._discovery_settings_cursor]
        low, high = SETTING_LIMITS[key]
        if not low <= value <= high:
            self._discovery_settings_error = discovery_setting_error(low, high)
            self._refresh_discovery_settings()
            return False
        self._discovery_settings_draft[key] = value
        self._discovery_settings_buffer = ""
        self._discovery_settings_error = ""
        return True

    def _discovery_settings_move(self, direction: int) -> None:
        if not self._discovery_commit_buffer():
            return
        self._discovery_settings_cursor = (self._discovery_settings_cursor + direction) % len(
            SETTING_KEYS
        )
        self._refresh_discovery_settings()

    def _discovery_adjust(self, delta: int) -> None:
        """←/→ on a setting (clamped to the allowed range)."""
        if self._view != View.DISCOVERY_SETTINGS.value:
            return
        if not self._discovery_commit_buffer():
            return
        key = SETTING_KEYS[self._discovery_settings_cursor]
        value = self._discovery_settings_draft[key] + delta
        low, high = SETTING_LIMITS[key]
        self._discovery_settings_draft[key] = max(low, min(high, value))
        self._discovery_settings_error = ""
        self._refresh_discovery_settings()

    def _discovery_type(self, key: str) -> bool:
        """Digit / backspace typed on the settings screen. True when consumed."""
        if key == "backspace":
            self._discovery_settings_buffer = self._discovery_settings_buffer[:-1]
        elif key.isdigit() and len(key) == 1:
            if len(self._discovery_settings_buffer) >= MAX_TYPED_DIGITS:
                return True
            self._discovery_settings_buffer += key
        else:
            return False
        self._discovery_settings_error = ""
        self._refresh_discovery_settings()
        return True

    def _discovery_save_settings(self) -> None:
        """Enter on settings: validate, save, recompute the preview if changed."""
        from music_manager.options import discovery as discovery_options  # noqa: PLC0415

        if not self._discovery_commit_buffer():
            return
        draft = dict(self._discovery_settings_draft)
        if draft == self._discovery_settings or not self._paths:
            self._discovery_settings_back()
            return
        try:
            saved = discovery_options.update_settings(self._paths, draft)
        except ValueError:
            low, high = SETTING_LIMITS[SETTING_KEYS[self._discovery_settings_cursor]]
            self._discovery_settings_error = discovery_setting_error(low, high)
            self._refresh_discovery_settings()
            return
        except OSError as exc:
            log_event("discovery_settings_failed", error=str(exc)[:200])
            self._discovery_settings_error = DISCOVERY_SETTINGS_SAVE_FAILED
            self._refresh_discovery_settings()
            return
        log_event("discovery_settings", **draft)
        self._discovery_settings = {
            key: int((saved or {}).get(key) or draft[key]) for key in SETTING_KEYS
        }
        # Size or budget changed: the old plan is stale.
        self._discovery_load_preview()

    def _discovery_settings_back(self) -> None:
        """Esc on settings: back to the preview without saving."""
        self._discovery_settings_buffer = ""
        self._discovery_settings_error = ""
        self._show_discovery_preview()

    # ── Key dispatch (called by MenuScreenCore) ────────────────────────────

    def _discovery_move(self, direction: int) -> None:
        if self._view == View.DISCOVERY_PREVIEW.value and self._discovery_tracks:
            self._discovery_cursor = (self._discovery_cursor + direction) % len(
                self._discovery_tracks
            )
            self._refresh_discovery_preview()
        elif self._view == View.DISCOVERY_SETTINGS.value:
            self._discovery_settings_move(direction)

    def _discovery_select(self) -> None:
        view = self._view
        if view == View.DISCOVERY_PREVIEW.value:
            self._start_discovery_run()
        elif view == View.DISCOVERY_BLOCKED.value:
            self._discovery_load_preview()
        elif view == View.DISCOVERY_RUNNING.value and self._discovery_cancel_pending:
            self._discovery_confirm_cancel()
        elif view == View.DISCOVERY_SETTINGS.value:
            self._discovery_save_settings()
        elif view == View.DISCOVERY_SUMMARY.value:
            self._switch_view("main")

    def _discovery_back(self) -> None:
        view = self._view
        if view == View.DISCOVERY_RUNNING.value:
            if self._discovery_cancel_pending:
                self._discovery_resume()
            else:
                self._discovery_ask_cancel()
            return
        if view == View.DISCOVERY_SETTINGS.value:
            self._discovery_settings_back()
            return
        # Loading, preview, blocked, summary → main menu (late preview ignored).
        self._discovery_token += 1
        self._switch_view("main")

    def _discovery_shortcut(self) -> None:
        """'s' key: settings from the preview or blocked state."""
        if self._view in (View.DISCOVERY_PREVIEW.value, View.DISCOVERY_BLOCKED.value):
            self._open_discovery_settings()

    def on_key(self, event: events.Key) -> None:
        """Digits / backspace typed on the settings screen."""
        if self._view != View.DISCOVERY_SETTINGS.value:
            return
        if self._discovery_type(event.key):
            event.stop()
            event.prevent_default()
