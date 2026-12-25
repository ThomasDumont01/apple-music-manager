"""Deezer discovery endpoints — related artists, top tracks, genre catalog.

Thin wrappers over ``resolver.deezer_get`` so every call shares its cache,
rate limiter and circuit breaker. No charts on purpose: the previous
recommendation system drowned the user's taste in generic hits.
"""

from music_manager.services.resolver import deezer_get

# ── Entry point ──────────────────────────────────────────────────────────────


def artist_id_for_track(deezer_id: int) -> int:
    """Deezer artist id of a track (0 when unknown)."""
    if deezer_id <= 0:
        return 0
    data = deezer_get(f"/track/{deezer_id}")
    if not isinstance(data, dict) or "error" in data:
        return 0
    artist = data.get("artist") or {}
    artist_id = artist.get("id", 0) if isinstance(artist, dict) else 0
    return artist_id if isinstance(artist_id, int) and artist_id > 0 else 0


def artist_related(artist_id: int, *, limit: int) -> list[dict]:
    """Artists Deezer considers close to ``artist_id`` (best first)."""
    if artist_id <= 0:
        return []
    return _list_items(deezer_get(f"/artist/{artist_id}/related?limit={limit}"))


def artist_top(artist_id: int, *, limit: int) -> list[dict]:
    """Most played tracks of ``artist_id`` (no ISRC, no album genre)."""
    if artist_id <= 0:
        return []
    return _list_items(deezer_get(f"/artist/{artist_id}/top?limit={limit}"))


def artist_fans(artist_id: int) -> int:
    """Deezer fan count of ``artist_id`` (0 when unknown)."""
    if artist_id <= 0:
        return 0
    data = deezer_get(f"/artist/{artist_id}")
    if not isinstance(data, dict) or "error" in data:
        return 0
    fans = data.get("nb_fan")
    return fans if isinstance(fans, int) and fans > 0 else 0


def genre_catalog() -> dict[str, int] | None:
    """``{genre_name: genre_id}`` of Deezer's catalog ("Tous" dropped). None on failure."""
    data = deezer_get("/genre")
    if not isinstance(data, dict) or not isinstance(data.get("data"), list):
        return None
    return {
        str(item["name"]): int(item["id"])
        for item in _list_items(data)
        if item.get("name") and isinstance(item.get("id"), int) and item["id"] > 0
    }


# ── Private Functions ────────────────────────────────────────────────────────


def _list_items(data: dict | None) -> list[dict]:
    """``data["data"]`` as a list of dicts, [] on any malformed payload."""
    if not isinstance(data, dict) or "error" in data:
        return []
    items = data.get("data")
    if not isinstance(items, list):
        return []
    return [item for item in items if isinstance(item, dict)]
