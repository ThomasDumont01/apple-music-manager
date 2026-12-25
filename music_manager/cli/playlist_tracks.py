"""`python -m music_manager playlist-tracks DEEZER_PLAYLIST_ID [--max N]`.

Used by the Übersicht widget when the user clicks a Deezer playlist result.
Returns preview-ready metadata for every importable track behind the playlist
so the widget can show a preview list before kicking off the actual import
(via ``import-isrcs --playlist-name "<name>"``).

Output schema (stable)::

    {"name": "Chill", "creator": "thomas", "nb_tracks": 42,
     "tracks": [{"isrc": "FRABC1234567", "deezer_id": 123,
                 "title": "Bad Guy",
                 "artist": "Billie Eilish",
                 "cover_url": "https://...",
                 "preview_url": "https://...",
                 "in_library": false, "apple_id": ""}, ...],
     "skipped_no_isrc": 2}

``in_library`` is true when the track's ISRC is already present in the
user's tracks.json — same semantics as the ``search`` command.

Errors are surfaced as ``{"error": "..."}`` on stdout, exit code 1.
Invalid id (non-numeric) → exit code 2.
"""

import argparse
import json
import sys

from music_manager.cli._common import load_isrc_index
from music_manager.core.config import load_config
from music_manager.services.apple import apple_ids_exist
from music_manager.services.resolver import configure, fetch_playlist_preview

# ── Entry point ──────────────────────────────────────────────────────────────


def main(args: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="music_manager playlist-tracks")
    parser.add_argument("playlist_id", type=int, help="Deezer playlist id")
    parser.add_argument(
        "--max",
        type=int,
        default=500,
        dest="max_tracks",
        help="hard cap on tracks fetched (default 500)",
    )
    try:
        parsed = parser.parse_args(args)
    except SystemExit as exc:
        # argparse exits 2 on invalid int — let it bubble up so the widget can
        # distinguish "wrong invocation" from "Deezer error".
        return int(exc.code or 2)

    configure("fr")

    try:
        payload = fetch_playlist_preview(parsed.playlist_id, max_tracks=parsed.max_tracks)
    except Exception as exc:  # noqa: BLE001
        sys.stdout.write(json.dumps({"error": str(exc)[:200]}))
        return 1

    library_index = _load_library_index()
    # Pre-collect candidate apple_ids (those tracks.json claims to have
    # imported and that appear in the playlist) to avoid scanning the whole
    # Apple Music library, then check which ones still exist.
    tracks_list = payload.get("tracks", [])
    candidate_ids = [
        library_index[track.get("isrc", "")]
        for track in tracks_list
        if track.get("isrc") and library_index.get(track["isrc"])
    ]
    alive = apple_ids_exist(candidate_ids) if candidate_ids else set()
    for track in tracks_list:
        isrc = track.get("isrc", "")
        candidate = library_index.get(isrc, "") if isrc else ""
        apple_id = candidate if candidate in alive else ""
        track["in_library"] = bool(apple_id)
        track["apple_id"] = apple_id

    sys.stdout.write(json.dumps(payload, ensure_ascii=False))
    return 0


# ── Private Functions ────────────────────────────────────────────────────────


def _load_library_index() -> dict[str, str]:
    """Map known ISRC (upper) → apple_id, read from tracks.json."""
    return load_isrc_index(load_config())
