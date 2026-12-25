"""Helpers shared by the widget CLI subcommands."""

import os

from music_manager.core.config import Paths
from music_manager.core.io import load_json_readonly
from music_manager.services.apple import is_valid_apple_id

# ── Entry point ──────────────────────────────────────────────────────────────


def load_isrc_index(config: dict) -> dict[str, str]:
    """Map known ISRC (upper) → apple_id, read from tracks.json.

    ``config`` is the loaded user config (callers pass ``load_config()``).
    Prefers the stored ``apple_id`` field, falls back to the JSON key (the
    Apple Music persistent ID for entries hydrated by the scan); non-canonical
    IDs (not 16 hex chars) are dropped. Returns {}
    when the data folder or tracks.json is missing.
    """
    data_root = str(config.get("data_root") or "")
    if not data_root or not os.path.isdir(data_root):
        return {}
    paths = Paths(data_root)
    if not os.path.isfile(paths.tracks_path):
        return {}
    index: dict[str, str] = {}
    for apple_id, entry in load_json_readonly(paths.tracks_path).items():
        if not isinstance(entry, dict):
            continue
        isrc = str(entry.get("isrc") or "").strip().upper()
        if not isrc:
            continue
        stored_apple_id = str(entry.get("apple_id") or apple_id or "").strip().upper()
        # The widget passes apple_id to a shell command: canonical IDs only.
        if not is_valid_apple_id(stored_apple_id):
            continue
        index[isrc] = stored_apple_id
    return index
