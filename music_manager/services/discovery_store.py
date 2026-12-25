"""Discovery store — state of the "Découverte" playlists (.data/discovery.json).

Modelled on ``services/albums.py``: in-memory dict behind an RLock,
``load_json``/``save_json`` persistence, defensive copies on every read,
explicit ``save()`` (the pipeline saves after each step — crash safety).

Content:
- ``playlist_id``: Apple Music persistent ID of the single "Découverte"
  playlist we created (the only playlist ever rebuilt);
- ``artist_ids``: Deezer artist id per normalized artist (permanent cache,
  0 = known to be unresolvable);
- ``artist_fans``: Deezer fan count per artist id (permanent cache);
- ``pool``: Deezer candidates per genre, reused for ``POOL_TTL_DAYS``;
- ``active``: tracks currently on trial, keyed by apple_id;
- ``history``: every track ever proposed, keyed by ISRC (never re-proposed);
- ``removals`` / ``banned_artists``: an artist removed twice is banned;
- ``settings``, ``last_run``.
"""

import copy
import re
import threading
from datetime import datetime

from music_manager.core.io import load_json, save_json

# ── Constants ────────────────────────────────────────────────────────────────

POOL_TTL_DAYS = 30
CATALOG_TTL_DAYS = 30
BAN_AFTER_REMOVALS = 2
# "failed": could not be imported for good (not on YouTube…) — not an artist strike.
HISTORY_STATUSES = frozenset({"adopted", "removed", "failed"})

DEFAULT_SETTINGS: dict[str, int] = {"size": 30, "max_imports_per_run": 30}
SETTING_BOUNDS: dict[str, tuple[int, int]] = {
    "size": (1, 200),
    "max_imports_per_run": (1, 200),
}

_APPLE_ID_RE = re.compile(r"^[A-F0-9]{16}$")
_VERSION = 1


# ── Entry point ──────────────────────────────────────────────────────────────


class DiscoveryStore:
    """Persistent discovery state. Thread-safe (RLock), copies on read."""

    def __init__(self, path: str) -> None:
        self._path = path
        self._lock = threading.RLock()
        raw = load_json(path)
        self._data: dict = {
            "version": _VERSION,
            "playlist_id": _valid_id(raw.get("playlist_id")),
            "artist_ids": _as_dict(raw.get("artist_ids")),
            "artist_fans": _as_dict(raw.get("artist_fans")),
            "pool": _as_dict(raw.get("pool")),
            "active": _as_dict(raw.get("active")),
            "history": _as_dict(raw.get("history")),
            "removals": _as_dict(raw.get("removals")),
            "banned_artists": [
                item for item in raw.get("banned_artists") or [] if isinstance(item, str)
            ]
            if isinstance(raw.get("banned_artists"), list)
            else [],
            "settings": _as_dict(raw.get("settings")),
            "last_run": _as_dict(raw.get("last_run")),
            "pending_trash": _as_dict(raw.get("pending_trash")),
            "catalog": _as_dict(raw.get("catalog")),
        }
        self._dirty = False

    # ── Playlist ─────────────────────────────────────────────────────────────

    def playlist_id(self) -> str:
        """Persistent ID of the "Découverte" playlist we created ("" before)."""
        with self._lock:
            return self._data["playlist_id"]

    def set_playlist_id(self, playlist_id: str) -> None:
        """Remember the playlist's persistent ID (validated)."""
        clean = playlist_id.upper()
        if not _APPLE_ID_RE.match(clean):
            raise ValueError(f"invalid playlist id: {playlist_id!r}")
        with self._lock:
            if self._data["playlist_id"] != clean:
                self._data["playlist_id"] = clean
                self._dirty = True

    # ── Artist ids ───────────────────────────────────────────────────────────

    def artist_id(self, artist_key: str) -> int | None:
        """Cached Deezer artist id (0 = unresolvable), None if never looked up."""
        with self._lock:
            value = self._data["artist_ids"].get(artist_key)
            return value if isinstance(value, int) else None

    def set_artist_id(self, artist_key: str, artist_id: int) -> None:
        """Cache an artist id permanently (0 allowed: "don't ask again")."""
        with self._lock:
            self._data["artist_ids"][artist_key] = int(artist_id)
            self._dirty = True

    def artist_fans(self, artist_id: int) -> int | None:
        """Cached Deezer fan count, None if never looked up."""
        with self._lock:
            value = self._data["artist_fans"].get(str(artist_id))
            return value if isinstance(value, int) else None

    def set_artist_fans(self, artist_id: int, fans: int) -> None:
        """Cache a fan count permanently (ignored for invalid ids)."""
        if artist_id <= 0:
            return
        with self._lock:
            self._data["artist_fans"][str(artist_id)] = max(0, int(fans))
            self._dirty = True

    # ── Candidate pool ───────────────────────────────────────────────────────

    def pool(self, genre: str, now: datetime) -> list[dict] | None:
        """Cached candidates of ``genre``, None if missing or older than the TTL."""
        age = self.pool_age_days(genre, now)
        if age is None or age > POOL_TTL_DAYS:
            return None
        with self._lock:
            return copy.deepcopy(self._data["pool"][genre].get("candidates") or [])

    def pool_age_days(self, genre: str, now: datetime) -> float | None:
        """Age of the cached pool in days, None if absent/unreadable."""
        with self._lock:
            entry = self._data["pool"].get(genre)
            fetched = entry.get("fetched_at") if isinstance(entry, dict) else None
        if not isinstance(fetched, str):
            return None
        try:
            fetched_at = datetime.fromisoformat(fetched)
        except ValueError:
            return None
        return (now - fetched_at).total_seconds() / 86400

    def set_pool(self, genre: str, candidates: list[dict], now: datetime) -> None:
        """Replace the cached candidates of ``genre``."""
        with self._lock:
            self._data["pool"][genre] = {
                "fetched_at": now.isoformat(),
                "candidates": copy.deepcopy(candidates),
            }
            self._dirty = True

    def mark_pool_rejections(self, genre: str, rejections: dict[int, str]) -> None:
        """Remember candidates already resolved and rejected (never resolved again)."""
        if not rejections:
            return
        with self._lock:
            entry = self._data["pool"].get(genre)
            if not isinstance(entry, dict):
                return
            for candidate in entry.get("candidates") or []:
                reason = rejections.get(candidate.get("deezer_id"))
                if reason:
                    candidate["rejected"] = reason
            self._dirty = True

    def genre_catalog(self, now: datetime) -> dict[str, int] | None:
        """Cached Deezer genre catalog, None if absent or older than CATALOG_TTL_DAYS."""
        with self._lock:
            entry = self._data["catalog"]
            fetched = entry.get("fetched_at")
            genres = entry.get("genres")
        if not isinstance(fetched, str) or not isinstance(genres, dict):
            return None
        try:
            age = (now - datetime.fromisoformat(fetched)).total_seconds() / 86400
        except ValueError:
            return None
        return dict(genres) if age <= CATALOG_TTL_DAYS else None

    def set_genre_catalog(self, genres: dict[str, int], now: datetime) -> None:
        with self._lock:
            self._data["catalog"] = {"fetched_at": now.isoformat(), "genres": dict(genres)}
            self._dirty = True

    # ── Active (on trial) ────────────────────────────────────────────────────

    def active(self) -> dict[str, dict]:
        """``{apple_id: record}`` of tracks currently in a discovery playlist."""
        with self._lock:
            return copy.deepcopy(self._data["active"])

    def is_active(self, apple_id: str) -> bool:
        """True if ``apple_id`` is on trial."""
        with self._lock:
            return apple_id.upper() in self._data["active"]

    def add_active(self, apple_id: str, record: dict) -> None:
        """Put a freshly imported track on trial (ISRC uppercased)."""
        entry = dict(record)
        entry["isrc"] = str(entry.get("isrc") or "").upper()
        with self._lock:
            self._data["active"][apple_id.upper()] = entry
            self._dirty = True

    def remove_active(self, apple_id: str) -> None:
        """End the trial of ``apple_id``. No-op if unknown."""
        with self._lock:
            if self._data["active"].pop(apple_id.upper(), None) is not None:
                self._dirty = True

    def rekey_apple_id(self, old_apple_id: str, new_apple_id: str) -> bool:
        """Follow a track swapped for a new Apple Music item, then save.

        Moves the ``active`` record of ``old_apple_id`` (if any) under
        ``new_apple_id`` and rewrites the apple_id of matching history
        entries, so a refresh never mistakes the swap for a user deletion
        (no "removed", no artist strike). Returns True if anything moved.
        """
        old_key, new_key = old_apple_id.upper(), new_apple_id.upper()
        if not old_key or not new_key or old_key == new_key:
            return False
        moved = False
        with self._lock:
            record = self._data["active"].pop(old_key, None)
            if record is not None:
                self._data["active"][new_key] = record
                moved = True
            for entry in self._data["history"].values():
                if isinstance(entry, dict) and str(entry.get("apple_id") or "").upper() == old_key:
                    entry["apple_id"] = new_key
                    moved = True
            if moved:
                self._dirty = True
        self.save()
        return moved

    # ── History + bans ───────────────────────────────────────────────────────

    def history_status(self, isrc: str) -> str | None:
        """ "adopted" / "removed" / "failed" if the ISRC was ever proposed, else None."""
        with self._lock:
            entry = self._data["history"].get((isrc or "").upper())
            return entry.get("status") if isinstance(entry, dict) else None

    def history_deezer_ids(self) -> set[int]:
        """Deezer track ids ever proposed (filters the pool before any lookup)."""
        with self._lock:
            return {
                int(entry["deezer_id"])
                for entry in self._data["history"].values()
                if isinstance(entry, dict) and isinstance(entry.get("deezer_id"), int)
            }

    def history_apple_ids(self) -> set[str]:
        """Apple IDs of tracks we once put on trial (adopted / removed)."""
        with self._lock:
            return {
                str(entry["apple_id"]).upper()
                for entry in self._data["history"].values()
                if isinstance(entry, dict) and entry.get("apple_id")
            }

    # ── Pending deletions (journal written before deleting in Music) ─────────

    def pending_trash(self) -> dict[str, dict]:
        """``{apple_id: {"file_path", "item"}}`` deletions started but not settled."""
        with self._lock:
            return copy.deepcopy(self._data["pending_trash"])

    def set_pending_trash(self, apple_id: str, record: dict) -> None:
        with self._lock:
            self._data["pending_trash"][apple_id.upper()] = copy.deepcopy(record)
            self._dirty = True

    def clear_pending_trash(self, apple_id: str) -> None:
        with self._lock:
            if self._data["pending_trash"].pop(apple_id.upper(), None) is not None:
                self._dirty = True

    def add_history(self, isrc: str, status: str, record: dict, now: datetime) -> None:
        """Record the outcome of a trial. "adopted" is never downgraded."""
        if status not in HISTORY_STATUSES:
            raise ValueError(f"invalid history status: {status!r}")
        key = (isrc or "").upper()
        if not key:
            raise ValueError("history needs an ISRC")
        with self._lock:
            previous = self._data["history"].get(key)
            if isinstance(previous, dict) and previous.get("status") == "adopted":
                return
            self._data["history"][key] = {**record, "status": status, "at": now.isoformat()}
            self._dirty = True

    def record_removal(self, artist_key: str) -> bool:
        """Count a removal against ``artist_key``. True if the artist is now banned."""
        if not artist_key:
            return False
        with self._lock:
            count = int(self._data["removals"].get(artist_key, 0)) + 1
            self._data["removals"][artist_key] = count
            self._dirty = True
            if count >= BAN_AFTER_REMOVALS and artist_key not in self._data["banned_artists"]:
                self._data["banned_artists"].append(artist_key)
            return artist_key in self._data["banned_artists"]

    def banned_artists(self) -> set[str]:
        """Normalized artist keys never proposed again."""
        with self._lock:
            return set(self._data["banned_artists"])

    # ── Settings + last run ──────────────────────────────────────────────────

    def settings(self) -> dict[str, int]:
        """Current settings (defaults merged)."""
        with self._lock:
            stored = {
                key: value
                for key, value in self._data["settings"].items()
                if key in DEFAULT_SETTINGS and isinstance(value, int)
            }
            return {**DEFAULT_SETTINGS, **stored}

    def update_settings(self, updates: dict) -> dict[str, int]:
        """Validate + apply known settings (unknown keys ignored). Returns the result."""
        clean: dict[str, int] = {}
        for key, value in updates.items():
            if key not in DEFAULT_SETTINGS:
                continue
            low, high = SETTING_BOUNDS[key]
            if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
                raise ValueError(f"{key} must be an integer in [{low}, {high}]")
            clean[key] = value
        with self._lock:
            self._data["settings"].update(clean)
            self._dirty = True
        return self.settings()

    def last_run(self) -> dict:
        """Summary of the last refresh ({} if none)."""
        with self._lock:
            return copy.deepcopy(self._data["last_run"])

    def set_last_run(self, summary: dict) -> None:
        """Store the summary of the refresh that just ended."""
        with self._lock:
            self._data["last_run"] = copy.deepcopy(summary)
            self._dirty = True

    # ── Persistence ──────────────────────────────────────────────────────────

    def save(self) -> None:
        """Write to disk if modified since the last save."""
        with self._lock:
            if self._dirty:
                save_json(self._path, self._data)
                self._dirty = False


# ── Private Functions ────────────────────────────────────────────────────────


def _as_dict(value: object) -> dict:
    return dict(value) if isinstance(value, dict) else {}


def _valid_id(value: object) -> str:
    """A stored persistent ID, "" when absent or tampered with."""
    text = str(value or "").upper()
    return text if _APPLE_ID_RE.match(text) else ""


def _as_str(value: object) -> str:
    return value if isinstance(value, str) else ""
