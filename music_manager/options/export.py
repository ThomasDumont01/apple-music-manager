"""Export playlists to CSV (§10)."""

from music_manager.core.io import export_csv
from music_manager.core.logger import log_event

# ── Constants ────────────────────────────────────────────────────────────────

EXPORT_FIELDS = [
    "title",
    "artist",
    "album",
    "genre",
    "year",
    "duration",
    "track_number",
    "disk_number",
    "album_artist",
    "isrc",
]

# ── Entry point ──────────────────────────────────────────────────────────────


def export_playlist(tracks: list[dict], filepath: str) -> tuple[int, str]:
    """Export a list of tracks to CSV. Returns (count exported, path written).

    Every EXPORT_FIELDS column is written. An existing file is never
    replaced (``name (2).csv``…, hence the returned path); formula-like
    cells are neutralized.
    """
    rows = [{key: _cell(track.get(key)) for key in EXPORT_FIELDS} for track in tracks]
    written = export_csv(filepath, rows, EXPORT_FIELDS)
    if written != filepath:
        log_event("export_renamed", requested=filepath, path=written)
    return len(rows), written


# ── Private Functions ────────────────────────────────────────────────────────


def _cell(value: object) -> object:
    """None → empty cell (0 stays 0)."""
    return "" if value is None else value
