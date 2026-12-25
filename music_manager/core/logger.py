"""Event logger — append-only JSONL audit trail.

Every operation (search, import, error, user choice) is logged as a
single JSON line in logs.jsonl. Used for debugging and traceability.
"""

import json
import os
import threading
import traceback
from datetime import datetime

# ── Constants ────────────────────────────────────────────────────────────────

# logs.jsonl grows forever otherwise (one line per API call / import).
MAX_LOG_BYTES = 10 * 1024 * 1024
LOG_FILES_KEPT = 3  # logs.jsonl + logs.jsonl.1 + logs.jsonl.2

# ── Module state ─────────────────────────────────────────────────────────────

_log_path: str = ""
_log_lock = threading.Lock()


# ── Entry point ──────────────────────────────────────────────────────────────


def init_logger(logs_path: str) -> None:
    """Set the log file path. Call once at startup."""
    global _log_path  # noqa: PLW0603
    _log_path = logs_path


def log_event(action: str, **data: object) -> None:
    """Append an event to the log file. Silent if logger not initialized.

    Args:
        action: event type (e.g. "deezer_search", "import_done", "scan_library").
        **data: arbitrary key-value pairs attached to the event.
    """
    if not _log_path:
        return
    entry = {
        "ts": datetime.now().isoformat(timespec="seconds"),
        "action": action,
        **data,
    }
    try:
        with _log_lock:
            os.makedirs(os.path.dirname(_log_path), exist_ok=True)
            _rotate_if_full(_log_path)
            with open(_log_path, "a", encoding="utf-8") as file:
                file.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except OSError:
        pass


def log_worker_error(exc: BaseException) -> None:
    """Log a worker_error with exception type and traceback."""
    log_event(
        "worker_error",
        error=f"{type(exc).__name__}: {exc}",
        traceback=traceback.format_exc(),
    )


# ── Private Functions ────────────────────────────────────────────────────────


def _rotate_if_full(path: str) -> None:
    """Shift logs.jsonl → .1 → .2 … once it reaches MAX_LOG_BYTES.

    The oldest file beyond LOG_FILES_KEPT is overwritten by the shift.
    """
    try:
        if os.path.getsize(path) < MAX_LOG_BYTES:
            return
    except OSError:
        return  # no log yet
    for index in range(LOG_FILES_KEPT - 1, 0, -1):
        older = f"{path}.{index - 1}" if index > 1 else path
        if os.path.exists(older):
            os.replace(older, f"{path}.{index}")
