"""Equivalence tests — indexed dedup must match the legacy O(N) scan exactly.

The ``_legacy_*`` functions are verbatim copies of the pre-index
implementations (linear scans over the store). Every indexed lookup is
compared against them on randomized, deliberately messy data: accents,
CJK, featuring, parenthesised editions, case changes, csv_title/csv_artist,
shared and mixed-case ISRCs, failed entries, entries without apple_id.
"""

import random
from pathlib import Path

import pytest

from music_manager.core.normalize import first_artist, normalize, prepare_title
from music_manager.options.import_tracks import find_apple_id, remove_failed
from music_manager.pipeline.dedup import find_existing, is_duplicate
from music_manager.services.tracks import Tracks

# ── Constants ────────────────────────────────────────────────────────────────

_TITLES = [
    "Song",
    "song",
    "Song (Live)",
    "Song (Remastered 2010)",
    "Song (feat. X) (Live)",
    "Été",
    "Ete",
    "L'été indien",
    "東京",
    "東京 (Live)",
    "Кино",
    "Rock & Roll",
    "Rock and Roll",
    "0",
    "",
    "(Intro)",
    "Don't Stop",
    "Dont Stop",
]
_ARTISTS = [
    "Band",
    "band",
    "Band, Other",
    "Band & Other",
    "Band feat. Guest",
    "The Band",
    "Zaz",
    "椎名林檎",
    "AC/DC",
    "Simon & Garfunkel",
    "",
    "Beyoncé",
    "Beyonce",
]
_ISRCS = ["", "", "ISRC1", "isrc1", "ISRC2", "IsRc3", "ISRC4"]
_STATUSES = [None, "done", "failed", "pending"]


# ── Legacy reference implementations (verbatim, O(N)) ───────────────────────


def _legacy_is_duplicate(isrc, title, artist, tracks_store, live_apple_ids=None):  # noqa: ANN001, ANN202
    isrc = (isrc or "").upper()

    def _is_valid(entry: dict) -> bool:
        if not entry.get("deezer_id") or entry.get("status") == "failed":
            return False
        if live_apple_ids is None:
            return True
        apple_id = str(entry.get("apple_id") or "")
        return bool(apple_id) and apple_id in live_apple_ids

    if isrc:
        entry = tracks_store.get_by_isrc(isrc)
        if entry and _is_valid(entry):
            return True
    norm_title = normalize(title)
    norm_artist = normalize(artist)
    entry = tracks_store.get_by_title_artist(norm_title, norm_artist)
    if entry and _is_valid(entry):
        return True
    prep_title = prepare_title(title)
    first_norm_artist = normalize(first_artist(artist))
    for entry in tracks_store.all().values():
        if not _is_valid(entry):
            continue
        entry_isrc = (entry.get("isrc", "") or "").upper()
        isrc_conflict = bool(isrc and entry_isrc and isrc != entry_isrc)
        csv_t = entry.get("csv_title") or ""
        if (
            csv_t
            and normalize(csv_t) == norm_title
            and normalize(entry.get("csv_artist") or "") == norm_artist
        ):
            return True
        if isrc_conflict:
            continue
        if (
            prepare_title(entry.get("title") or "") == prep_title
            and normalize(first_artist(entry.get("artist") or "")) == first_norm_artist
        ):
            return True
    return False


def _legacy_find_apple_id(isrc, title, artist, tracks_store):  # noqa: ANN001, ANN202
    isrc = (isrc or "").upper()
    if isrc:
        entry = tracks_store.get_by_isrc(isrc)
        if entry and entry.get("apple_id"):
            return entry["apple_id"]
        for other in tracks_store.all().values():
            if (other.get("isrc", "") or "").upper() == isrc and other.get("apple_id"):
                return other["apple_id"]
    norm_title = normalize(title)
    norm_artist = normalize(artist)
    entry = tracks_store.get_by_title_artist(norm_title, norm_artist)
    if entry and entry.get("apple_id"):
        entry_isrc = (entry.get("isrc", "") or "").upper()
        if not (isrc and entry_isrc and isrc != entry_isrc):
            return entry["apple_id"]
        csv_t = entry.get("csv_title") or ""
        if (
            csv_t
            and normalize(csv_t) == norm_title
            and normalize(entry.get("csv_artist") or "") == norm_artist
        ):
            return entry["apple_id"]
    prep_title = prepare_title(title)
    first_norm_artist = normalize(first_artist(artist))
    for entry in tracks_store.all().values():
        if not entry.get("apple_id"):
            continue
        csv_t = entry.get("csv_title", "")
        if (
            csv_t
            and normalize(csv_t) == norm_title
            and normalize(entry.get("csv_artist", "")) == norm_artist
        ):
            return entry["apple_id"]
        entry_isrc = (entry.get("isrc", "") or "").upper()
        if isrc and entry_isrc and isrc != entry_isrc:
            continue
        if (
            prepare_title(entry.get("title", "")) == prep_title
            and normalize(first_artist(entry.get("artist", ""))) == first_norm_artist
        ):
            return entry["apple_id"]
    return ""


def _legacy_remove_failed(isrc, title, artist, tracks_store):  # noqa: ANN001, ANN202
    if isrc:
        entry = tracks_store.get_by_isrc(isrc)
        if entry and entry.get("status") == "failed":
            for aid, ent in list(tracks_store.all().items()):
                if ent is entry:
                    tracks_store.remove(aid)
                    break
            return
    norm_title = normalize(title)
    norm_artist = normalize(artist)
    for apple_id, entry in list(tracks_store.all().items()):
        if entry.get("status") != "failed":
            continue
        if (
            normalize(entry.get("title", "")) == norm_title
            and normalize(entry.get("artist", "")) == norm_artist
        ):
            tracks_store.remove(apple_id)
            return


# ── Tests ────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("seed", range(12))
def test_indexed_dedup_matches_legacy_scan(tmp_path: Path, seed: int) -> None:
    """Randomized store + random mutations → identical answers on every query."""
    rng = random.Random(seed)
    store = _random_store(tmp_path / f"t{seed}.json", rng, size=120)
    _random_mutations(store, rng, count=40)
    live_ids = {key for key in store.all() if rng.random() < 0.7}

    for _ in range(400):
        isrc, title, artist = _random_query(rng)
        for live in (None, live_ids):
            expected = _legacy_is_duplicate(isrc, title, artist, store, live)
            assert is_duplicate(isrc, title, artist, store, live) == expected
            assert (find_existing(isrc, title, artist, store, live) is not None) == expected
        assert find_apple_id(isrc, title, artist, store) == _legacy_find_apple_id(
            isrc, title, artist, store
        )


@pytest.mark.parametrize("seed", range(6))
def test_indexed_remove_failed_matches_legacy(tmp_path: Path, seed: int) -> None:
    """Security: remove_failed deletes exactly the same entry as before (or none)."""
    rng = random.Random(1000 + seed)
    for query_idx in range(60):
        legacy_store = _random_store(tmp_path / f"l{seed}_{query_idx}.json", rng, size=40)
        new_store = Tracks(str(tmp_path / f"n{seed}_{query_idx}.json"))
        for key, entry in legacy_store.all().items():
            new_store.add(key, dict(entry))
        isrc, title, artist = _random_query(rng)

        _legacy_remove_failed(isrc, title, artist, legacy_store)
        remove_failed(isrc, title, artist, new_store)

        assert list(new_store.all()) == list(legacy_store.all())


def test_find_existing_returns_matching_entry(tmp_path: Path) -> None:
    store = Tracks(str(tmp_path / "tracks.json"))
    store.add("A1", {"title": "Song (Live)", "artist": "Band", "deezer_id": 1, "apple_id": "A1"})

    found = find_existing("", "Song", "Band feat. X", store, None)
    assert found is None  # first_artist does not split on feat.
    found = find_existing("", "Song", "Band, X", store, None)
    assert found is not None and found["apple_id"] == "A1"
    assert find_existing("", "Song", "Band", store, set()) is None


def test_find_apple_id_tolerates_none_csv_artist(tmp_path: Path) -> None:
    """Regression: csv_artist=None used to crash the legacy scan (normalize(None))."""
    store = Tracks(str(tmp_path / "tracks.json"))
    store.add("A1", {"title": "X", "artist": "Y", "csv_title": "Song", "csv_artist": None})
    store.add("A2", {"title": "Song", "artist": "", "apple_id": "A2"})

    assert find_apple_id("", "Song", "", store) == "A2"


def test_find_existing_empty_store(tmp_path: Path) -> None:
    store = Tracks(str(tmp_path / "tracks.json"))
    assert find_existing("ISRC1", "Song", "Band", store, None) is None
    assert find_existing("", "", "", store, None) is None


# ── Private Functions ────────────────────────────────────────────────────────


def _random_entry(rng: random.Random, key: str) -> dict:
    entry: dict = {
        "title": rng.choice(_TITLES),
        "artist": rng.choice(_ARTISTS),
        "isrc": rng.choice(_ISRCS),
    }
    if rng.random() < 0.75:
        entry["deezer_id"] = rng.randint(1, 9)
    status = rng.choice(_STATUSES)
    if status:
        entry["status"] = status
    roll = rng.random()
    if roll < 0.7:
        entry["apple_id"] = key
    elif roll < 0.8:
        entry["apple_id"] = f"other-{key}"
    if rng.random() < 0.35:
        entry["csv_title"] = rng.choice(_TITLES)
        entry["csv_artist"] = rng.choice(_ARTISTS)
    return entry


def _random_store(path: Path, rng: random.Random, size: int) -> Tracks:
    store = Tracks(str(path))
    for idx in range(size):
        key = f"K{idx}"
        store.add(key, _random_entry(rng, key))
    return store


def _random_mutations(store: Tracks, rng: random.Random, count: int) -> None:
    for _ in range(count):
        keys = list(store.all())
        action = rng.random()
        key = rng.choice(keys)
        if action < 0.3:
            store.remove(key)
        elif action < 0.6:
            field_name = rng.choice(["title", "artist", "isrc", "csv_title", "status"])
            pool = {
                "title": _TITLES,
                "artist": _ARTISTS,
                "isrc": _ISRCS,
                "csv_title": _TITLES,
                "status": ["done", "failed"],
            }[field_name]
            store.update(key, {field_name: rng.choice(pool)})
        elif action < 0.8:
            store.add(key, _random_entry(rng, key))
        else:
            new_key = f"N{rng.randint(0, 10_000)}"
            store.add(new_key, _random_entry(rng, new_key))


def _random_query(rng: random.Random) -> tuple[str, str, str]:
    return rng.choice(_ISRCS), rng.choice(_TITLES), rng.choice(_ARTISTS)
