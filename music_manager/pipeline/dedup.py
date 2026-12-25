"""Dedup check — verify if a track already exists before importing.

Centralized logic used by §6 Import and §8 Complete Albums. Every lookup
goes through the Tracks store indexes (O(1) per query) and returns exactly
what the former linear scans returned.
"""

from collections.abc import Callable

from music_manager.core.normalize import normalize
from music_manager.services.tracks import Tracks, soft_key

# ── Entry point ──────────────────────────────────────────────────────────────


def find_existing(
    isrc: str,
    title: str,
    artist: str,
    tracks_store: Tracks,
    live_apple_ids: set[str] | None,
) -> dict | None:
    """Return the IDENTIFIED store entry matching a track, or None.

    Only tracks with deezer_id (identified) and status other than "failed"
    count. Unidentified baseline tracks are ignored to avoid false positives
    from bad metadata.

    ``live_apple_ids`` is the set of persistent IDs currently in Apple Music.
    When supplied, an entry whose ``apple_id`` is missing from it does **not**
    count: the store still remembers a track the user has since deleted from
    Apple Music, and re-importing it is precisely what they want. ``None``
    keeps the store-only behaviour (callers with no cheap library read).

    Levels (strict → loose):
    1. ISRC exact match
    2. Strict normalize(title+artist) — preserves edition markers
    2b. Stored csv_title+csv_artist (bypasses ISRC conflicts)
    3. Soft: prepare_title (strips parens) + first_artist, unless ISRCs differ
    """
    isrc = (isrc or "").upper()

    def _is_valid(entry: dict) -> bool:
        if not entry.get("deezer_id") or entry.get("status") == "failed":
            return False
        if live_apple_ids is None:
            return True
        apple_id = str(entry.get("apple_id") or "")
        return bool(apple_id) and apple_id in live_apple_ids

    # Level 1: ISRC
    if isrc:
        entry = tracks_store.get_by_isrc(isrc)
        if entry and _is_valid(entry):
            return entry

    # Level 2: strict title+artist. ISRC can differ across editions/territories
    # (Spotify vs Deezer vs Apple) for the same song — exact names suffice.
    norm_title = normalize(title)
    norm_artist = normalize(artist)
    entry = tracks_store.get_by_title_artist(norm_title, norm_artist)
    if entry and _is_valid(entry):
        return entry

    # Levels 2b + 3: first match in store order (same as a linear scan)
    def _matches(entry: dict, from_csv: bool) -> bool:
        if not _is_valid(entry):
            return False
        return from_csv or not _isrc_conflict(isrc, entry)

    return _first_candidate(title, artist, norm_title, norm_artist, tracks_store, _matches)


def is_duplicate(
    isrc: str,
    title: str,
    artist: str,
    tracks_store: Tracks,
    live_apple_ids: set[str] | None = None,
) -> bool:
    """Return True if find_existing() finds an identified matching track."""
    return find_existing(isrc, title, artist, tracks_store, live_apple_ids) is not None


def find_apple_id(isrc: str, title: str, artist: str, tracks_store: Tracks) -> str:
    """Return the apple_id of a track already in the store, or "".

    Unlike find_existing(), any entry with an apple_id counts (identified or
    not, any status): used to add already-present tracks to a playlist.
    ISRC → strict title+artist → csv_title → soft fallback.
    """
    isrc = (isrc or "").upper()

    # By ISRC (indexed entry first, else another entry with the same ISRC)
    if isrc:
        apple_id = tracks_store.apple_id_for_isrc(isrc)
        if apple_id:
            return apple_id

    norm_title = normalize(title)
    norm_artist = normalize(artist)
    entry = tracks_store.get_by_title_artist(norm_title, norm_artist)
    if entry and entry.get("apple_id"):
        # Both ISRCs set and different → different recordings, skip
        if not _isrc_conflict(isrc, entry):
            return entry["apple_id"]
        # ISRC conflict but same CSV origin → already processed
        if _csv_matches(entry, norm_title, norm_artist):
            return entry["apple_id"]

    def _matches(candidate: dict, from_csv: bool) -> bool:
        if not candidate.get("apple_id"):
            return False
        return from_csv or not _isrc_conflict(isrc, candidate)

    found = _first_candidate(title, artist, norm_title, norm_artist, tracks_store, _matches)
    return found["apple_id"] if found else ""


def remove_failed(isrc: str, title: str, artist: str, tracks_store: Tracks) -> None:
    """Remove ONE failed entry matching the track so it can be retried.

    Only entries with status "failed" are ever removed: by ISRC index first,
    else the first (store order) with the same normalized title+artist.
    """
    if isrc:
        entry = tracks_store.get_by_isrc(isrc)
        if entry and entry.get("status") == "failed":
            key = tracks_store.key_for_isrc(isrc)
            if key is not None:
                tracks_store.remove(key)
            return

    for apple_id in tracks_store.apple_ids_for_title_artist(normalize(title), normalize(artist)):
        entry = tracks_store.get_by_apple_id(apple_id)
        if entry and entry.get("status") == "failed":
            tracks_store.remove(apple_id)
            return


# ── Private Functions ────────────────────────────────────────────────────────


def _isrc_conflict(isrc: str, entry: dict) -> bool:
    """True when both ISRCs are set and differ (different recordings)."""
    entry_isrc = (entry.get("isrc") or "").upper()
    return bool(isrc and entry_isrc and isrc != entry_isrc)


def _csv_matches(entry: dict, norm_title: str, norm_artist: str) -> bool:
    """True when the entry's stored CSV title+artist normalize to the query."""
    csv_title = entry.get("csv_title") or ""
    return bool(csv_title) and (
        normalize(csv_title) == norm_title
        and normalize(entry.get("csv_artist") or "") == norm_artist
    )


def _first_candidate(
    title: str,
    artist: str,
    norm_title: str,
    norm_artist: str,
    tracks_store: Tracks,
    accept: Callable[[dict, bool], bool],
) -> dict | None:
    """First entry in store order matching by csv_title (2b) or soft key (3).

    ``accept(entry, from_csv)`` filters candidates; ``from_csv`` tells whether
    the entry matched via its stored CSV names (ISRC conflicts tolerated).
    Mirrors the former linear scan: per entry, csv check then soft check.
    """
    csv_ids = tracks_store.apple_ids_for_csv(norm_title, norm_artist)
    soft_ids = tracks_store.apple_ids_for_soft_key(soft_key(title, artist))
    if not csv_ids and not soft_ids:
        return None
    csv_set = set(csv_ids)
    soft_set = set(soft_ids)
    for apple_id in tracks_store.sort_by_order(csv_set | soft_set):
        entry = tracks_store.get_by_apple_id(apple_id)
        if entry is None:
            continue
        if apple_id in csv_set and accept(entry, True):
            return entry
        if apple_id in soft_set and accept(entry, False):
            return entry
    return None
