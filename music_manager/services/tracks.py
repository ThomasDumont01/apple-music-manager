"""Tracks store — in-memory manager for tracks.json.

Single source of truth for all track data during a session. Loads once
at startup, provides O(1) lookups by apple_id and ISRC, saves to disk
at checkpoints (not on every update).
"""

import threading

from music_manager.core.io import load_json, save_json
from music_manager.core.normalize import first_artist, normalize, prepare_title

# ── Constants ────────────────────────────────────────────────────────────────

# Multi-value indexes (key → apple_ids in insertion order). Unlike
# _by_isrc/_by_title_artist (single winner per key), these list EVERY entry
# sharing a key so dedup can replace its O(N) scans with O(1) lookups and
# still return exactly what a scan would.
_INDEX_ISRC = "isrc"  # ISRC upper (truthy only)
_INDEX_STRICT = "strict"  # normalize(title):normalize(artist), empty allowed
_INDEX_CSV = "csv"  # normalize(csv_title):normalize(csv_artist), csv_title set
_INDEX_SOFT = "soft"  # soft_key(title, artist)
_MULTI_INDEXES = (_INDEX_ISRC, _INDEX_STRICT, _INDEX_CSV, _INDEX_SOFT)

# ── Entry point ──────────────────────────────────────────────────────────────


def soft_key(title: str, artist: str) -> str:
    """Return the loose match key: prepare_title(title)::normalize(first_artist).

    Strips trailing parentheses from the title and keeps only the primary
    artist — 'Song (Live)' by 'Band, Other' → 'song::band'.
    """
    return f"{prepare_title(title)}::{normalize(first_artist(artist))}"


class Tracks:
    """In-memory store for tracks.json with dual indexing.

    Thread-safe: all mutations are protected by a reentrant lock.

    Single-winner indexes (get_by_isrc, get_by_title_artist): when several
    entries share a key, the winner is the LAST one in store order — not the
    last one written. That is what a reload rebuilds, so a lookup means the
    same thing before and after a restart (updating an older duplicate never
    steals the index). ``add`` stores a copy: the caller's dict is untouched.
    """

    def __init__(self, path: str) -> None:
        self._path = path
        self._lock = threading.RLock()
        self._data: dict[str, dict] = {
            apple_id: entry
            for apple_id, entry in load_json(path).items()
            if isinstance(entry, dict)
        }
        self._by_isrc: dict[str, str] = {}
        self._by_title_artist: dict[str, str] = {}  # "norm_title:norm_artist" → apple_id
        self._multi: dict[str, dict[str, list[str]]] = {name: {} for name in _MULTI_INDEXES}
        self._order: dict[str, int] = {}  # apple_id → insertion rank (= dict order)
        self._next_order = 0
        self._dirty = False
        self._build_indexes()

    def get_by_apple_id(self, apple_id: str) -> dict | None:
        """O(1) lookup by apple_id (primary key)."""
        with self._lock:
            return self._data.get(apple_id)

    def get_by_isrc(self, isrc: str) -> dict | None:
        """O(1) lookup by ISRC (secondary index, case-insensitive)."""
        with self._lock:
            apple_id = self._by_isrc.get(isrc.upper())
            if apple_id:
                return self._data.get(apple_id)
            return None

    def get_by_title_artist(self, norm_title: str, norm_artist: str) -> dict | None:
        """O(1) lookup by normalized title+artist."""
        with self._lock:
            apple_id = self._by_title_artist.get(f"{norm_title}:{norm_artist}")
            if apple_id:
                return self._data.get(apple_id)
            return None

    def apple_ids_for_title_artist(self, norm_title: str, norm_artist: str) -> list[str]:
        """All apple_ids whose normalized title+artist match, in store order."""
        return self._lookup(_INDEX_STRICT, f"{norm_title}:{norm_artist}")

    def apple_ids_for_csv(self, norm_title: str, norm_artist: str) -> list[str]:
        """All apple_ids whose stored csv_title+csv_artist normalize to these."""
        return self._lookup(_INDEX_CSV, f"{norm_title}:{norm_artist}")

    def apple_ids_for_soft_key(self, key: str) -> list[str]:
        """All apple_ids sharing a soft_key(), in store order."""
        return self._lookup(_INDEX_SOFT, key)

    def apple_id_for_isrc(self, isrc: str) -> str:
        """Return the ``apple_id`` field of a track with this ISRC, or "".

        Prefers the indexed entry (same as get_by_isrc); if it has no
        apple_id, falls back to the first entry (store order) with the same
        ISRC that has one.
        """
        isrc = (isrc or "").upper()
        if not isrc:
            return ""
        with self._lock:
            entry = self.get_by_isrc(isrc)
            if entry and entry.get("apple_id"):
                return entry["apple_id"]
            for key in self._lookup(_INDEX_ISRC, isrc):
                other = self._data[key]
                if other.get("apple_id"):
                    return other["apple_id"]
            return ""

    def sort_by_order(self, apple_ids: set[str] | list[str]) -> list[str]:
        """Sort apple_ids by store order (same order as iterating all())."""
        with self._lock:
            return sorted(
                (apple_id for apple_id in apple_ids if apple_id in self._order),
                key=self._order.__getitem__,
            )

    def key_for_isrc(self, isrc: str) -> str | None:
        """Return the store key the ISRC index points to (case-insensitive)."""
        with self._lock:
            return self._by_isrc.get((isrc or "").upper())

    def add(self, apple_id: str, entry: dict) -> None:
        """Add a new entry. Overwrites if apple_id already exists (keeps position)."""
        with self._lock:
            old = self._data.get(apple_id)
            if old is not None:
                self._unindex(apple_id, self._index_keys(old))
            else:
                self._order[apple_id] = self._next_order
                self._next_order += 1
            entry = dict(entry)
            _upper_isrc(entry)
            self._data[apple_id] = entry
            self._index(apple_id, self._index_keys(entry))
            self._dirty = True

    def update(self, apple_id: str, updates: dict) -> None:
        """Update fields on an existing entry. No-op if apple_id not found."""
        with self._lock:
            entry = self._data.get(apple_id)
            if entry is None:
                return
            old_keys = self._index_keys(entry)
            entry.update(updates)
            _upper_isrc(entry)
            new_keys = self._index_keys(entry)
            if new_keys != old_keys:
                self._unindex(apple_id, old_keys)
                self._index(apple_id, new_keys)
            self._dirty = True

    def remove(self, apple_id: str) -> None:
        """Remove an entry by apple_id (siblings sharing its keys get re-indexed)."""
        with self._lock:
            if apple_id not in self._data:
                return
            entry = self._data.pop(apple_id)
            self._unindex(apple_id, self._index_keys(entry))
            self._order.pop(apple_id, None)
            self._dirty = True

    def all(self) -> dict[str, dict]:
        """Return all entries (reference, not copy)."""
        return self._data

    def without_isrc(self) -> list[tuple[str, dict]]:
        """Return entries without ISRC as [(apple_id, entry), ...]."""
        return [
            (apple_id, entry) for apple_id, entry in self._data.items() if not entry.get("isrc")
        ]

    def mark_dirty(self) -> None:
        """Mark store as modified (external file_path sync)."""
        self._dirty = True

    def save(self) -> None:
        """Write to disk if modified since last save."""
        with self._lock:
            if self._dirty:
                save_json(self._path, self._data)
                self._dirty = False

    # ── Private Functions ────────────────────────────────────────────────────

    def _lookup(self, index_name: str, key: str) -> list[str]:
        """Return a copy of a multi-index bucket, sorted by store order."""
        with self._lock:
            bucket = self._multi[index_name].get(key)
            if not bucket:
                return []
            return self.sort_by_order(bucket)

    @staticmethod
    def _index_keys(entry: dict) -> dict[str, str]:
        """Compute the multi-index keys of an entry (absent name = not indexed).

        None-safe: missing or None title/artist/ISRC count as "".
        """
        title = entry.get("title") or ""
        artist = entry.get("artist") or ""
        keys = {
            _INDEX_STRICT: f"{normalize(title)}:{normalize(artist)}",
            _INDEX_SOFT: soft_key(title, artist),
        }
        isrc = (entry.get("isrc") or "").upper()
        if isrc:
            keys[_INDEX_ISRC] = isrc
        csv_title = entry.get("csv_title") or ""
        if csv_title:
            csv_artist = entry.get("csv_artist") or ""
            keys[_INDEX_CSV] = f"{normalize(csv_title)}:{normalize(csv_artist)}"
        return keys

    def _index(self, apple_id: str, keys: dict[str, str]) -> None:
        """Add apple_id to its multi-index buckets, then refresh winners."""
        for index_name, key in keys.items():
            bucket = self._multi[index_name].setdefault(key, [])
            if apple_id not in bucket:
                bucket.append(apple_id)
        self._refresh_winners(keys)

    def _unindex(self, apple_id: str, keys: dict[str, str]) -> None:
        """Remove apple_id from its multi-index buckets, then refresh winners."""
        for index_name, key in keys.items():
            index = self._multi[index_name]
            bucket = index.get(key)
            if bucket and apple_id in bucket:
                bucket.remove(apple_id)
                if not bucket:
                    del index[key]
        self._refresh_winners(keys)

    def _refresh_winners(self, keys: dict[str, str]) -> None:
        """Recompute single-winner indexes for the given keys.

        Winners are derived from the multi-indexes so the live state always
        equals a fresh rebuild (siblings take over when the winner leaves):
        - ISRC: last entry in store order
        - title+artist: last entry whose title AND artist are non-empty,
          else first entry whose csv_title+csv_artist give that key
        """
        isrc = keys.get(_INDEX_ISRC)
        if isrc:
            bucket = self._multi[_INDEX_ISRC].get(isrc)
            if bucket:
                self._by_isrc[isrc] = self._last(bucket)
            else:
                self._by_isrc.pop(isrc, None)
        for index_name in (_INDEX_STRICT, _INDEX_CSV):
            key = keys.get(index_name)
            if key is not None:
                self._refresh_title_artist_winner(key)

    def _refresh_title_artist_winner(self, key: str) -> None:
        """Recompute the _by_title_artist winner of one "title:artist" key."""
        norm_title, _, norm_artist = key.partition(":")
        strict_bucket = self._multi[_INDEX_STRICT].get(key) if norm_title and norm_artist else None
        csv_bucket = self._multi[_INDEX_CSV].get(key)
        if strict_bucket:
            self._by_title_artist[key] = self._last(strict_bucket)
        elif csv_bucket:
            self._by_title_artist[key] = self.sort_by_order(csv_bucket)[0]
        else:
            self._by_title_artist.pop(key, None)

    def _last(self, bucket: list[str]) -> str:
        """Return the bucket member that comes last in store order."""
        return max(bucket, key=self._order.__getitem__)

    def _build_indexes(self) -> None:
        """Build all indexes from loaded data (store order = file order)."""
        for apple_id, entry in self._data.items():
            self._order[apple_id] = self._next_order
            self._next_order += 1
            self._index(apple_id, self._index_keys(entry))


# ── Private Functions ────────────────────────────────────────────────────────


def _upper_isrc(entry: dict) -> None:
    """Store a string ISRC stripped + uppercase (None/"" left as is)."""
    isrc = entry.get("isrc")
    if isinstance(isrc, str) and isrc:
        entry["isrc"] = isrc.strip().upper()
