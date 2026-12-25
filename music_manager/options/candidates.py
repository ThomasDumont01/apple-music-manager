"""Candidate selection — pick the recommended Deezer edition for a pending track.

Pure helper shared by the review screen ("recommandé" label) and the
"accept all" batch decision, so both always agree on the same choice.
"""

from music_manager.core.normalize import normalize

# ── Constants ───────────────────────────────────────────────────────────────

VARIANT_WORDS = ("live", "remix", "demo", "acoustic", "instrumental")
"""Title words marking a non-studio variant."""

# ── Entry point ─────────────────────────────────────────────────────────────


def pick_best_candidate(
    candidates: list[dict], csv_title: str | None, csv_album: str | None
) -> int:
    """Return the index of the recommended candidate, or -1 if there is none.

    Order: album name matches the requested album → exact title on a
    studio variant → first candidate.
    """
    if not candidates:
        return -1

    wanted_album = normalize(csv_album) if csv_album else ""
    wanted_title = normalize(csv_title) if csv_title else ""

    if wanted_album:
        for index, candidate in enumerate(candidates):
            if normalize(_album_title(candidate)) == wanted_album:
                return index

    if wanted_title:
        for index, candidate in enumerate(candidates):
            title = (candidate.get("title") or "").lower()
            is_variant = any(word in title for word in VARIANT_WORDS)
            if not is_variant and normalize(title) == wanted_title:
                return index

    return 0


# ── Private Functions ───────────────────────────────────────────────────────


def _album_title(candidate: dict) -> str:
    """Album title of a Deezer candidate (tolerates missing/None album)."""
    album = candidate.get("album") or {}
    return album.get("title") or "" if isinstance(album, dict) else ""
