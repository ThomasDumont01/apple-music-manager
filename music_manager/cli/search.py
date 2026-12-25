"""`python -m music_manager search "query" [--limit N]` — JSON stdout.

Used by the Übersicht widget to power the live search box. Output schema
is stable (the widget parses it directly):

    [
      {"isrc": "FRABC1234567", "title": "...", "artist": "...",
       "album": "...", "deezer_id": 123, "duration": 220,
       "preview_url": "https://...", "cover_url": "https://...",
       "explicit": false, "in_library": false},
      ...
    ]

``in_library`` is true when the track's ISRC is already present in the
user's tracks.json — the widget shows a passive music icon instead of the
"+" button to avoid duplicate imports.

Errors are surfaced as ``{"error": "..."}`` on stdout, exit code 1.
"""

import argparse
import json
import sys

from music_manager.cli._common import load_isrc_index
from music_manager.core.config import load_config
from music_manager.services.apple import apple_ids_exist
from music_manager.services.resolver import configure, search_deezer_free

# ── Constants ────────────────────────────────────────────────────────────────


# ── Entry point ──────────────────────────────────────────────────────────────


def main(args: list[str]) -> int:
    """CLI entry. Returns the exit code."""
    parser = argparse.ArgumentParser(prog="music_manager search")
    parser.add_argument("query", help="free-text search query")
    parser.add_argument(
        "--limit", type=int, default=10, help="max results (default 10, capped at 50)"
    )
    parsed = parser.parse_args(args)

    # Resolver state (HTTP session, language) — same defaults as the UI launcher.
    configure("fr")

    try:
        raw = search_deezer_free(parsed.query, parsed.limit)
    except Exception as exc:  # noqa: BLE001
        sys.stdout.write(json.dumps({"error": str(exc)[:200]}))
        return 1

    library_index = _load_library_index()
    # Drop orphaned apple_ids: tracks.json may reference IDs deleted from
    # Apple Music since. Only IDs present in the results are checked — not
    # the whole store (AppleScript cost).
    candidate_ids = [
        library_index[(item.get("isrc") or "").upper()]
        for item in raw
        if isinstance(item, dict) and library_index.get((item.get("isrc") or "").upper())
    ]
    alive = apple_ids_exist(candidate_ids) if candidate_ids else set()
    library_index = (
        {isrc: aid for isrc, aid in library_index.items() if aid in alive} if candidate_ids else {}
    )
    results = [_format_track(item, library_index) for item in raw if isinstance(item, dict)]
    sys.stdout.write(json.dumps(results, ensure_ascii=False))
    return 0


# ── Private Functions ────────────────────────────────────────────────────────


def _load_library_index() -> dict[str, str]:
    """Map known ISRC (upper) → apple_id, read from tracks.json."""
    return load_isrc_index(load_config())


def _format_track(item: dict, library_index: dict[str, str]) -> dict:
    """Project the Deezer track dict onto the stable widget schema."""
    artist_obj = item.get("artist") or {}
    album_obj = item.get("album") or {}
    isrc = str(item.get("isrc") or "").upper()
    apple_id = library_index.get(isrc, "") if isrc else ""
    return {
        "isrc": isrc,
        "title": str(item.get("title") or ""),
        "artist": str(artist_obj.get("name") or ""),
        "album": str(album_obj.get("title") or ""),
        "deezer_id": int(item.get("id") or 0),
        "duration": int(item.get("duration") or 0),
        "preview_url": str(item.get("preview") or ""),
        "cover_url": str(album_obj.get("cover_medium") or album_obj.get("cover") or ""),
        "explicit": bool(item.get("explicit_lyrics")),
        "in_library": bool(apple_id),
        "apple_id": apple_id,
    }
