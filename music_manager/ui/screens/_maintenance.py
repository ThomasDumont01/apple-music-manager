"""Maintenance mixin — reset failed imports, move data, delete everything."""

from typing import TYPE_CHECKING

from music_manager.ui.render import CONFIRM_CANCEL, confirm, header, status
from music_manager.ui.text import (
    APP_NAME,
    HELP_BACK,
    HELP_CONFIRM,
    MAINT_CANCEL,
    MAINT_CONFIRM,
    MAINT_CONFIRM_DELETE,
    MAINT_CONFIRM_DELETE_DETAIL,
    MAINT_MOVE_CANCELLED,
    MAINT_MOVE_CONFLICT,
    MAINT_MOVE_CONFLICT_DETAIL,
    MAINT_MOVE_ERROR,
    MAINT_MOVE_FAILED,
    MAINT_MOVE_OVERWRITE,
    MAINT_RESET_DONE,
    MAINTENANCE_TITLE,
    plural,
)

if TYPE_CHECKING:
    from music_manager.ui.screens._protocol import MenuScreenProto

    _MixinBase = MenuScreenProto
else:
    _MixinBase = object


class MaintenanceMixin(_MixinBase):
    """Maintenance feature methods for MenuScreen."""

    def _run_maintenance(self, key: str) -> None:
        """Execute a maintenance action with confirmation for destructive ops."""
        from music_manager.core.logger import log_event  # noqa: PLC0415

        if key == "reset_failed":
            from music_manager.options.maintenance import reset_failed  # noqa: PLC0415

            count = reset_failed(self._tracks_store) if self._tracks_store else 0
            self._show_maintenance_result(plural(count, MAINT_RESET_DONE))
            log_event("maintenance_done", op=key, count=count)

        elif key == "move_data":
            self._show_move_data_input()

        elif key == "delete_all":
            self._maintenance_pending = ("delete_all", 0)
            self._show_maintenance_confirm(
                MAINT_CONFIRM_DELETE,
                details=(MAINT_CONFIRM_DELETE_DETAIL,),
                confirm_label=MAINT_CONFIRM,
            )

    def _show_maintenance_confirm(
        self, message: str, details: tuple[str, ...], confirm_label: str
    ) -> None:
        """Show confirmation for a destructive operation (cursor on "Annuler")."""
        self._view = "maintenance_confirm"
        self._modify_cursor = CONFIRM_CANCEL
        self._maintenance_message = message
        self._maintenance_details = details
        self._maintenance_confirm_label = confirm_label
        self._refresh_maintenance_confirm()
        self._set_help(HELP_CONFIRM)

    def _refresh_maintenance_confirm(self) -> None:
        """Re-render the confirmation with the message actually passed."""
        self._set_body(
            lambda: confirm(
                self._maintenance_message,
                self._modify_cursor,
                confirm_label=self._maintenance_confirm_label,
                cancel_label=MAINT_CANCEL,
                details=self._maintenance_details,
            )
        )

    def _confirm_maintenance(self) -> None:
        """Execute confirmed destructive action."""
        from music_manager.core.logger import log_event  # noqa: PLC0415

        action, _count = self._maintenance_pending

        if action == "delete_all":
            from music_manager.options.maintenance import delete_all  # noqa: PLC0415

            if self._paths:
                delete_all(self._paths.root)
            log_event("maintenance_done", op=action)
            self.app.exit()
        elif action == "move_data_overwrite" and self._maintenance_move_target:
            self._move_data_to(self._maintenance_move_target, overwrite_confirmed=True)

    def _show_move_data_input(self) -> None:
        """Open Finder folder picker and move data."""
        from music_manager.core.setup import choose_data_root  # noqa: PLC0415

        with self.app.suspend():
            new_root = choose_data_root()

        if not new_root or not self._paths:
            self._show_maintenance_result(MAINT_MOVE_CANCELLED)
            return
        self._move_data_to(new_root, overwrite_confirmed=False)

    def _move_data_to(self, new_root: str, overwrite_confirmed: bool) -> None:
        """Flush the stores, move the data, then restart on the new folder.

        Destination already holding data → confirmation (cursor on
        "Annuler"), retried with ``overwrite_confirmed`` once accepted.
        """
        import os  # noqa: PLC0415
        import shutil  # noqa: PLC0415

        from music_manager.core.config import Paths  # noqa: PLC0415
        from music_manager.core.logger import init_logger, log_event  # noqa: PLC0415
        from music_manager.options.maintenance import (  # noqa: PLC0415
            MoveDataConflict,
            move_data,
        )

        if not self._paths:
            return
        self._save_all()  # the copy must hold every pending change
        old_root = self._paths.root
        try:
            ok = move_data(old_root, new_root, overwrite_confirmed=overwrite_confirmed)
        except MoveDataConflict as exc:
            log_event("maintenance_move_conflict", error=str(exc))
            self._maintenance_pending = ("move_data_overwrite", 0)
            self._maintenance_move_target = new_root
            self._show_maintenance_confirm(
                MAINT_MOVE_CONFLICT,
                details=(new_root, MAINT_MOVE_CONFLICT_DETAIL),
                confirm_label=MAINT_MOVE_OVERWRITE,
            )
            return
        except OSError as exc:
            log_event("maintenance_error", op="move_data", error=str(exc))
            self._show_maintenance_result(MAINT_MOVE_ERROR, kind="error")
            return
        if not ok:
            self._show_maintenance_result(MAINT_MOVE_FAILED, kind="error")
            return
        # The data lives in new_root now: nothing may write to old_root again
        # (the exit flush would recreate old_root/.data otherwise).
        new_paths = Paths(new_root)
        init_logger(new_paths.logs_path)
        self._paths = new_paths
        self.app.stores_detached = True  # type: ignore[attr-defined]
        log_event("maintenance_done", op="move_data", new_root=new_root)
        leftover = os.path.join(old_root, ".data")
        if os.path.isdir(leftover):
            shutil.rmtree(leftover, ignore_errors=True)
        self._restart_app()

    def _restart_app(self) -> None:
        """Ask for a restart: the app exits cleanly, __main__ re-launches it.

        Re-exec must happen after app.run() returns, so the UI lock is
        released and the terminal restored first.
        """
        self.app.restart_requested = True  # type: ignore[attr-defined]
        self.app.exit()

    def _show_maintenance_result(self, message: str, kind: str = "success") -> None:
        """Show maintenance result."""
        self._view = "summary"
        self._return_to = "maintenance"
        self._set_header(lambda: header(MAINTENANCE_TITLE, crumb=(APP_NAME,)))
        self._set_body(lambda: status(kind, message))
        self._set_help(HELP_BACK)
