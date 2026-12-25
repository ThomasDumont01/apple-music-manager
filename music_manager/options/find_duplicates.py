"""Find and manage duplicate tracks in library."""

from music_manager.core.io import load_json, save_json
from music_manager.core.logger import log_event
from music_manager.core.normalize import first_artist, normalize, prepare_title
from music_manager.services.apple import (
    delete_tracks_detailed,
    read_playlists,
    rebuild_playlist_by_pid,
)
from music_manager.services.tracks import Tracks

# ── Entry point ──────────────────────────────────────────────────────────────


def find_duplicates(tracks_store: Tracks) -> list[list[dict]]:
    """Find duplicate groups among identified tracks.

    Only considers tracks with deezer_id and status != 'failed'.

    Four-level grouping:
    1. Same deezer_id → definite duplicate
    2. Same ISRC → merge groups (same recording)
    3. Same normalize(title) + normalize(first_artist) → merge if ISRCs don't conflict
    4. Same base title + primary artist → possible duplicate to review.  For
       example, ``Colors`` and ``Colors (Acoustic)`` have different ISRCs,
       so they are never treated as an automatic match, but the user can
       decide whether to keep both.
    """
    tracks = tracks_store.all()
    groups: dict[str, list[dict]] = {}

    for apple_id, entry in tracks.items():
        if not entry.get("deezer_id") or entry.get("status") == "failed":
            continue
        key = f"dz:{entry['deezer_id']}"
        groups.setdefault(key, []).append({**entry, "_apple_id": apple_id})

    _merge_by_isrc(groups)
    _merge_by_title_artist(groups)
    _merge_by_near_title_artist(groups)

    return [group for group in groups.values() if len(group) >= 2]


def best_version(group: list[dict]) -> int:
    """Return index of the best version in a duplicate group.

    Priority: has deezer_id > has ISRC > longest duration.
    """

    def score(entry: dict) -> tuple:
        return (
            bool(entry.get("deezer_id")),
            bool(entry.get("isrc")),
            entry.get("duration") or 0,
        )

    return max(range(len(group)), key=lambda index: score(group[index]))


def remove_duplicates(apple_ids: list[str], tracks_store: Tracks) -> int:
    """Remove duplicate tracks from Apple Music and store.

    Only ids Apple Music confirms deleted leave the store: an AppleScript
    failure or a partial delete never drops a live track from tracks.json.
    Returns count of tracks deleted from Apple Music.
    """
    deleted = delete_tracks_detailed(apple_ids)
    if deleted is None:
        log_event("remove_duplicates_failed", requested=len(apple_ids))
        return 0
    for apple_id in apple_ids:
        if apple_id in deleted:
            tracks_store.remove(apple_id)
    return len(deleted)


def group_key(group: list[dict]) -> str:
    """Build canonical key for a duplicate group (sorted unique deezer_ids)."""
    dz_ids = sorted({str(entry.get("deezer_id", 0)) for entry in group})
    return ",".join(dz_ids)


def ignore_group(group: list[dict], preferences_path: str) -> None:
    """Mark a duplicate group as permanently ignored."""
    prefs = load_json(preferences_path)
    raw = prefs.get("ignored_duplicates", [])
    ignored = set(raw) if isinstance(raw, list) else set()
    ignored.add(group_key(group))
    prefs["ignored_duplicates"] = sorted(ignored)
    save_json(preferences_path, prefs)


def load_ignored(preferences_path: str) -> set[str]:
    """Load ignored duplicate group keys from preferences."""
    prefs = load_json(preferences_path)
    raw = prefs.get("ignored_duplicates", [])
    return set(raw) if isinstance(raw, list) else set()


def find_playlist_internal_duplicates(tracks_store: Tracks) -> list[dict]:
    """Detect playlists where the same persistent_id appears two or more times.

    Returns one entry per affected playlist:
        {
            "playlist_pid": str,
            "playlist_name": str,
            "parent": str,
            "ordered_ids": [original ids in order],
            "duplicates": [
                {"_apple_id": str, "count": int, "title": str, "artist": str},
                ...
            ],
        }
    Metadata is best-effort: title/artist come from tracks_store; fallback
    to empty strings when the apple_id is unknown to the store.
    """
    groups: list[dict] = []
    for playlist_pid, name, parent, ordered_ids in read_playlists() or []:
        counts: dict[str, int] = {}
        for apple_id in ordered_ids:
            counts[apple_id] = counts.get(apple_id, 0) + 1
        dupes = [(apple_id, count) for apple_id, count in counts.items() if count >= 2]
        if not dupes:
            continue
        duplicates: list[dict] = []
        for apple_id, count in dupes:
            entry = tracks_store.get_by_apple_id(apple_id) or {}
            duplicates.append(
                {
                    "_apple_id": apple_id,
                    "count": count,
                    "title": entry.get("title", ""),
                    "artist": entry.get("artist", ""),
                }
            )
        groups.append(
            {
                "playlist_pid": playlist_pid,
                "playlist_name": name,
                "parent": parent,
                "ordered_ids": list(ordered_ids),
                "duplicates": duplicates,
            }
        )
    return groups


def dedup_playlist(playlist_name: str, ordered_ids: list[str]) -> int:
    """Rebuild a playlist with each persistent_id kept only once (first occurrence).

    The playlist is re-located by name AND current content, so a same-name
    playlist is never touched; ambiguous or changed playlists are refused.
    Returns the number of occurrences removed (``0`` if nothing was done).
    """
    unique_ids = _first_occurrences(ordered_ids)
    if len(unique_ids) == len(ordered_ids):
        return 0
    matches = [
        info.pid
        for info in read_playlists() or []
        if info.name == playlist_name and info.track_ids == ordered_ids
    ]
    if len(matches) != 1:
        log_event("dedup_playlist_refused", playlist=playlist_name, matches=len(matches))
        return 0
    return dedup_playlist_by_pid(matches[0], ordered_ids)


def dedup_playlist_by_pid(playlist_pid: str, ordered_ids: list[str]) -> int:
    """Same as ``dedup_playlist`` for a playlist known by persistent ID."""
    unique_ids = _first_occurrences(ordered_ids)
    removed = len(ordered_ids) - len(unique_ids)
    if removed == 0:
        return 0
    if not rebuild_playlist_by_pid(playlist_pid, unique_ids):
        return 0
    return removed


# ── Private Functions ────────────────────────────────────────────────────────


def _first_occurrences(ordered_ids: list[str]) -> list[str]:
    """Drop repeated ids, keeping the first occurrence (order preserved)."""
    seen: set[str] = set()
    unique_ids: list[str] = []
    for apple_id in ordered_ids:
        if apple_id not in seen:
            seen.add(apple_id)
            unique_ids.append(apple_id)
    return unique_ids


def _merge_by_isrc(groups: dict[str, list[dict]]) -> None:
    """Merge groups sharing an ISRC (case-insensitive)."""
    isrc_to_key: dict[str, str] = {}
    merges: dict[str, str] = {}
    for key, entries in groups.items():
        for entry in entries:
            isrc = (entry.get("isrc") or "").upper()
            if not isrc:
                continue
            if isrc in isrc_to_key and isrc_to_key[isrc] != key:
                merges[key] = isrc_to_key[isrc]
            else:
                isrc_to_key[isrc] = key

    for source, target in merges.items():
        if source in groups and target in groups:
            groups[target].extend(groups.pop(source))


def _merge_by_title_artist(groups: dict[str, list[dict]]) -> None:
    """Merge groups with same normalized title + first_artist.

    Checks ALL entries in each group (not just the first) to handle
    groups formed by ISRC merge with mixed titles.

    Skips merge if both groups have entries with conflicting ISRCs
    (different recordings of the same song).
    """
    ta_to_key: dict[str, str] = {}
    merges: list[tuple[str, str]] = []

    for key, entries in groups.items():
        matched_existing = ""
        for entry in entries:
            title_norm = normalize(entry.get("title", ""))
            artist_norm = normalize(first_artist(entry.get("artist", "")))
            ta_key = f"{title_norm}||{artist_norm}"

            if ta_key in ta_to_key and ta_to_key[ta_key] != key:
                matched_existing = ta_to_key[ta_key]
                break
            ta_to_key.setdefault(ta_key, key)

        if matched_existing:
            if not _isrc_conflict(groups.get(matched_existing, []), entries):
                merges.append((key, matched_existing))

    for source, target in merges:
        if source in groups and target in groups:
            groups[target].extend(groups.pop(source))


def _merge_by_near_title_artist(groups: dict[str, list[dict]]) -> None:
    """Merge close title variants into an explicitly marked review group.

    ``prepare_title`` strips trailing parenthetical qualifiers, making
    ``Colors`` and ``Colors (Acoustic)`` share the ``colors`` base title.
    We only join *different* displayed titles: two identical titles with
    conflicting ISRCs retain the existing conservative behaviour.  Different
    ISRCs are intentional here because alternate recordings normally have
    their own ISRC; the UI therefore never recommends a version or deletes
    anything until the user chooses.
    """
    candidates: dict[str, dict[str, set[str]]] = {}

    for key, entries in groups.items():
        for entry in entries:
            title = entry.get("title", "")
            title_norm = normalize(title)
            base_title = prepare_title(title)
            artist_norm = normalize(first_artist(entry.get("artist", "")))
            if not title_norm or not base_title or not artist_norm:
                continue
            bucket_key = f"{base_title}||{artist_norm}"
            candidates.setdefault(bucket_key, {}).setdefault(key, set()).add(title_norm)

    for variants_by_group in candidates.values():
        if len(variants_by_group) < 2:
            continue
        title_variants = set().union(*variants_by_group.values())
        if len(title_variants) < 2:
            continue

        active_keys = [key for key in variants_by_group if key in groups]
        if len(active_keys) < 2:
            continue
        target = active_keys[0]
        for source in active_keys[1:]:
            groups[target].extend(groups.pop(source))
        for entry in groups[target]:
            entry["_possible_duplicate"] = True


def _isrc_conflict(group_a: list[dict], group_b: list[dict]) -> bool:
    """Return True if both groups have ISRCs and none overlap."""
    isrcs_a = {(entry.get("isrc") or "").upper() for entry in group_a} - {""}
    isrcs_b = {(entry.get("isrc") or "").upper() for entry in group_b} - {""}
    return bool(isrcs_a and isrcs_b and not (isrcs_a & isrcs_b))
