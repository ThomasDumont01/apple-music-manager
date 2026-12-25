"""Tests for tracks.py — ISRC case-insensitive + index cleanup."""

from pathlib import Path

from music_manager.services.tracks import Tracks

# ── ISRC case-insensitive ─────────────────────────────────────────────────


def test_get_by_isrc_case_insensitive(tmp_path: Path) -> None:
    """Lookup by ISRC is case-insensitive."""
    store = Tracks(str(tmp_path / "tracks.json"))
    store.add("A1", {"title": "Song", "isrc": "USWB12403464"})

    assert store.get_by_isrc("USWB12403464") is not None
    assert store.get_by_isrc("uswb12403464") is not None
    assert store.get_by_isrc("Uswb12403464") is not None


def test_add_stores_isrc_uppercase(tmp_path: Path) -> None:
    """ISRC index stores uppercase regardless of input case."""
    store = Tracks(str(tmp_path / "tracks.json"))
    store.add("A1", {"title": "Song", "isrc": "abc123"})

    assert store.get_by_isrc("ABC123") is not None
    assert store.get_by_isrc("abc123") is not None


def test_update_isrc_case_change(tmp_path: Path) -> None:
    """Changing ISRC case doesn't create duplicate index entries."""
    store = Tracks(str(tmp_path / "tracks.json"))
    store.add("A1", {"title": "Song", "isrc": "ABC123"})
    store.update("A1", {"isrc": "abc123"})

    # Should still find by either case
    entry = store.get_by_isrc("abc123")
    assert entry is not None
    assert entry["isrc"] == "ABC123"  # stored uppercase (CLAUDE.md rule)


# ── Index cleanup on remove ───────────────────────────────────────────────


def test_remove_cleans_isrc_index(tmp_path: Path) -> None:
    """Removing entry cleans ISRC index."""
    store = Tracks(str(tmp_path / "tracks.json"))
    store.add("A1", {"title": "Song", "isrc": "ISRC1"})
    store.remove("A1")

    assert store.get_by_isrc("ISRC1") is None


def test_remove_cleans_title_artist_index(tmp_path: Path) -> None:
    """Removing entry cleans title+artist index."""
    store = Tracks(str(tmp_path / "tracks.json"))
    store.add("A1", {"title": "Bohemian Rhapsody", "artist": "Queen", "isrc": ""})
    store.remove("A1")

    assert store.get_by_title_artist("bohemian rhapsody", "queen") is None


def test_remove_cleans_csv_title_index(tmp_path: Path) -> None:
    """Removing entry cleans csv_title index."""
    store = Tracks(str(tmp_path / "tracks.json"))
    store.add(
        "A1",
        {
            "title": "Deezer Title",
            "artist": "Artist",
            "csv_title": "CSV Title",
            "csv_artist": "Artist",
        },
    )
    store.remove("A1")

    assert store.get_by_title_artist("csv title", "artist") is None


def test_remove_doesnt_affect_other_entries(tmp_path: Path) -> None:
    """Removing one entry doesn't break indexes of others."""
    store = Tracks(str(tmp_path / "tracks.json"))
    store.add("A1", {"title": "Song1", "artist": "Art", "isrc": "ISRC1"})
    store.add("A2", {"title": "Song2", "artist": "Art", "isrc": "ISRC2"})
    store.remove("A1")

    assert store.get_by_isrc("ISRC1") is None
    assert store.get_by_isrc("ISRC2") is not None
    assert store.get_by_apple_id("A2") is not None


# ── Index cleanup on add (overwrite) ──────────────────────────────────────


def test_add_overwrite_cleans_old_isrc(tmp_path: Path) -> None:
    """Overwriting entry with new ISRC removes old ISRC from index."""
    store = Tracks(str(tmp_path / "tracks.json"))
    store.add("A1", {"title": "Song", "isrc": "OLD_ISRC"})
    store.add("A1", {"title": "Song", "isrc": "NEW_ISRC"})

    assert store.get_by_isrc("OLD_ISRC") is None
    assert store.get_by_isrc("NEW_ISRC") is not None


# ── Update re-indexes title+artist ────────────────────────────────────────


def test_update_title_reindexes(tmp_path: Path) -> None:
    """Updating title re-indexes title+artist lookup."""
    store = Tracks(str(tmp_path / "tracks.json"))
    store.add("A1", {"title": "Old Title", "artist": "Artist", "isrc": ""})

    store.update("A1", {"title": "New Title"})

    assert store.get_by_title_artist("new title", "artist") is not None


def test_update_isrc_cleans_old(tmp_path: Path) -> None:
    """Updating ISRC removes old ISRC from index."""
    store = Tracks(str(tmp_path / "tracks.json"))
    store.add("A1", {"title": "Song", "isrc": "OLD"})

    store.update("A1", {"isrc": "NEW"})

    assert store.get_by_isrc("OLD") is None
    assert store.get_by_isrc("NEW") is not None


# ── Persistence ───────────────────────────────────────────────────────────


def test_indexes_rebuilt_from_disk(tmp_path: Path) -> None:
    """Indexes are rebuilt correctly when loading from disk."""
    path = str(tmp_path / "tracks.json")
    store = Tracks(path)
    store.add(
        "A1",
        {
            "title": "Song",
            "artist": "Artist",
            "isrc": "isrc123",
            "csv_title": "CSV Song",
            "csv_artist": "CSV Artist",
        },
    )
    store.save()

    # Reload from disk
    store2 = Tracks(path)
    assert store2.get_by_isrc("ISRC123") is not None
    assert store2.get_by_isrc("isrc123") is not None
    assert store2.get_by_title_artist("song", "artist") is not None
    assert store2.get_by_title_artist("csv song", "csv artist") is not None


# ── Multi-value indexes (soft / csv / strict / ISRC) ──────────────────────


def test_soft_key_strips_parens_and_featuring_artist() -> None:
    from music_manager.services.tracks import soft_key  # noqa: PLC0415

    assert soft_key("Imagine (Remastered 2010)", "John Lennon, Yoko Ono") == (
        "imagine::john lennon"
    )
    assert soft_key("", "") == "::"
    assert soft_key("Été", "Zaz & M") == "ete::zaz"
    assert soft_key("東京 (Live)", "椎名林檎") == "東京::椎名林檎"


def test_soft_index_lists_all_matches_in_data_order(tmp_path: Path) -> None:
    from music_manager.services.tracks import soft_key  # noqa: PLC0415

    store = Tracks(str(tmp_path / "tracks.json"))
    store.add("A2", {"title": "Song (Live)", "artist": "Band, Other"})
    store.add("A1", {"title": "Song", "artist": "Band"})
    store.add("A3", {"title": "Other", "artist": "Band"})

    assert store.apple_ids_for_soft_key(soft_key("song", "band")) == ["A2", "A1"]
    assert store.apple_ids_for_soft_key("missing::key") == []


def test_soft_index_follows_update(tmp_path: Path) -> None:
    from music_manager.services.tracks import soft_key  # noqa: PLC0415

    store = Tracks(str(tmp_path / "tracks.json"))
    store.add("A1", {"title": "Song", "artist": "Band"})
    store.update("A1", {"title": "New Song"})

    assert store.apple_ids_for_soft_key(soft_key("Song", "Band")) == []
    assert store.apple_ids_for_soft_key(soft_key("New Song", "Band")) == ["A1"]


def test_soft_index_unchanged_by_unrelated_update(tmp_path: Path) -> None:
    from music_manager.services.tracks import soft_key  # noqa: PLC0415

    store = Tracks(str(tmp_path / "tracks.json"))
    store.add("A1", {"title": "Song", "artist": "Band"})
    store.update("A1", {"status": "done"})

    assert store.apple_ids_for_soft_key(soft_key("Song", "Band")) == ["A1"]


def test_remove_cleans_all_multi_indexes(tmp_path: Path) -> None:
    """Security: removal leaves no dangling apple_id in any index."""
    from music_manager.services.tracks import soft_key  # noqa: PLC0415

    store = Tracks(str(tmp_path / "tracks.json"))
    entry = {
        "title": "Song",
        "artist": "Band",
        "isrc": "abc1",
        "csv_title": "Song CSV",
        "csv_artist": "Band",
        "apple_id": "A1",
    }
    store.add("A1", entry)
    store.add("A2", dict(entry, apple_id="A2"))
    store.remove("A1")

    assert store.apple_ids_for_soft_key(soft_key("Song", "Band")) == ["A2"]
    assert store.apple_ids_for_csv("song csv", "band") == ["A2"]
    assert store.apple_ids_for_title_artist("song", "band") == ["A2"]
    assert store.apple_id_for_isrc("ABC1") == "A2"
    store.remove("A2")
    assert store.apple_ids_for_soft_key(soft_key("Song", "Band")) == []
    assert store.apple_ids_for_csv("song csv", "band") == []
    assert store.apple_ids_for_title_artist("song", "band") == []
    assert store.apple_id_for_isrc("ABC1") == ""


def test_add_overwrite_reindexes_and_keeps_order(tmp_path: Path) -> None:
    store = Tracks(str(tmp_path / "tracks.json"))
    store.add("A1", {"title": "Song", "artist": "Band"})
    store.add("A2", {"title": "Song", "artist": "Band"})
    store.add("A1", {"title": "Song", "artist": "Band", "isrc": "X1"})

    # A1 keeps its original position (dict semantics)
    assert store.apple_ids_for_title_artist("song", "band") == ["A1", "A2"]
    store.add("A1", {"title": "Other", "artist": "Band"})
    assert store.apple_ids_for_title_artist("song", "band") == ["A2"]
    assert store.apple_id_for_isrc("X1") == ""


def test_apple_id_for_isrc_falls_back_to_entry_with_apple_id(tmp_path: Path) -> None:
    """Index points to entry without apple_id field → another entry with same ISRC."""
    store = Tracks(str(tmp_path / "tracks.json"))
    store.add("K1", {"title": "Song", "isrc": "ISRC1", "apple_id": "K1"})
    store.add("K2", {"title": "Song", "isrc": "isrc1"})  # last writer, no apple_id

    assert store.apple_id_for_isrc("isrc1") == "K1"
    assert store.apple_id_for_isrc("") == ""
    assert store.apple_id_for_isrc("NOPE") == ""


def test_isrc_index_update_case_and_change(tmp_path: Path) -> None:
    store = Tracks(str(tmp_path / "tracks.json"))
    store.add("A1", {"title": "Song", "isrc": "old1", "apple_id": "A1"})
    store.update("A1", {"isrc": "NEW1"})

    assert store.apple_id_for_isrc("OLD1") == ""
    assert store.apple_id_for_isrc("new1") == "A1"


def test_csv_index_requires_csv_title(tmp_path: Path) -> None:
    store = Tracks(str(tmp_path / "tracks.json"))
    store.add("A1", {"title": "Song", "artist": "Band", "csv_artist": "Band"})
    store.add("A2", {"title": "Song", "artist": "Band", "csv_title": "Café", "csv_artist": None})

    assert store.apple_ids_for_csv("", "band") == []
    assert store.apple_ids_for_csv("cafe", "") == ["A2"]


def test_indexes_built_on_load(tmp_path: Path) -> None:
    from music_manager.services.tracks import soft_key  # noqa: PLC0415

    path = str(tmp_path / "tracks.json")
    store = Tracks(path)
    store.add("A1", {"title": "Song (Live)", "artist": "Band", "isrc": "i1", "apple_id": "A1"})
    store.save()

    reloaded = Tracks(path)
    assert reloaded.apple_ids_for_soft_key(soft_key("Song", "Band")) == ["A1"]
    assert reloaded.apple_id_for_isrc("I1") == "A1"


# ── Index bugs (inspector) ───────────────────────────────────────────────────


def test_remove_indexed_duplicate_isrc_reindexes_sibling(tmp_path: Path) -> None:
    """Regression: removing the indexed winner must not orphan a sibling's ISRC."""
    store = Tracks(str(tmp_path / "tracks.json"))
    store.add("A1", {"title": "Song", "artist": "Band", "isrc": "ISRC1"})
    store.add("A2", {"title": "Song 2", "artist": "Band", "isrc": "isrc1"})
    store.remove("A2")

    entry = store.get_by_isrc("ISRC1")
    assert entry is not None and entry["title"] == "Song"
    assert store.key_for_isrc("isrc1") == "A1"


def test_remove_indexed_duplicate_title_artist_reindexes_sibling(tmp_path: Path) -> None:
    store = Tracks(str(tmp_path / "tracks.json"))
    store.add("A1", {"title": "Song", "artist": "Band", "isrc": "I1"})
    store.add("A2", {"title": "song", "artist": "BAND", "isrc": "I2"})
    store.remove("A2")

    entry = store.get_by_title_artist("song", "band")
    assert entry is not None and entry["isrc"] == "I1"


def test_update_clear_isrc_empty_drops_index(tmp_path: Path) -> None:
    store = Tracks(str(tmp_path / "tracks.json"))
    store.add("A1", {"title": "Song", "isrc": "ISRC1"})
    store.update("A1", {"isrc": ""})

    assert store.get_by_isrc("ISRC1") is None
    assert store.apple_id_for_isrc("ISRC1") == ""


def test_update_clear_isrc_none_drops_index(tmp_path: Path) -> None:
    store = Tracks(str(tmp_path / "tracks.json"))
    store.add("A1", {"title": "Song", "isrc": "ISRC1"})
    store.update("A1", {"isrc": None})

    assert store.get_by_isrc("ISRC1") is None


def test_remove_entry_with_none_title_artist(tmp_path: Path) -> None:
    store = Tracks(str(tmp_path / "tracks.json"))
    store.add("A1", {"title": None, "artist": None, "isrc": None})
    store.remove("A1")

    assert store.get_by_apple_id("A1") is None
    assert store.apple_ids_for_title_artist("", "") == []


def test_update_entry_with_none_title(tmp_path: Path) -> None:
    store = Tracks(str(tmp_path / "tracks.json"))
    store.add("A1", {"title": None, "artist": "Band"})
    store.update("A1", {"title": "Song"})

    entry = store.get_by_title_artist("song", "band")
    assert entry is not None
    store.update("A1", {"title": None})
    assert store.get_by_title_artist("song", "band") is None


def test_add_overwrite_entry_with_none_fields(tmp_path: Path) -> None:
    store = Tracks(str(tmp_path / "tracks.json"))
    store.add("A1", {"title": None, "artist": None, "csv_title": None, "csv_artist": None})
    store.add("A1", {"title": "Song", "artist": "Band"})

    assert store.get_by_title_artist("song", "band") is not None
    assert list(store.all()) == ["A1"]


def test_add_overwrite_empty_entry_keeps_position(tmp_path: Path) -> None:
    """Regression: an empty dict entry ({} is falsy) is still an existing key."""
    store = Tracks(str(tmp_path / "tracks.json"))
    store.add("A1", {})
    store.add("A2", {"title": "Song", "artist": "Band"})
    store.add("A1", {"title": "Song", "artist": "Band"})

    assert store.apple_ids_for_title_artist("song", "band") == ["A1", "A2"]


def test_cjk_title_artist_index_roundtrip(tmp_path: Path) -> None:
    from music_manager.core.normalize import normalize  # noqa: PLC0415

    path = str(tmp_path / "tracks.json")
    store = Tracks(path)
    store.add("A1", {"title": "東京事変", "artist": "椎名林檎", "isrc": "jpab01234567"})
    store.save()
    reloaded = Tracks(path)

    for current in (store, reloaded):
        entry = current.get_by_title_artist(normalize("東京事変"), normalize("椎名林檎"))
        assert entry is not None
        assert current.get_by_isrc("JPAB01234567") is not None
    store.remove("A1")
    assert store.get_by_title_artist(normalize("東京事変"), normalize("椎名林檎")) is None


def test_index_matches_rebuild_after_random_ops(tmp_path: Path) -> None:
    """Live indexes must equal those of a fresh Tracks built from the same data."""
    import json  # noqa: PLC0415
    import random  # noqa: PLC0415

    titles = ["Song", "song", "Song (Live)", "Été", "東京", "", None, "Rock & Roll"]
    artists = ["Band", "BAND", "Band, Other", "Zaz", "", None, "椎名林檎"]
    isrcs = ["", None, "I1", "i1", "I2", "I3"]
    for seed in range(8):
        rng = random.Random(seed)
        store = Tracks(str(tmp_path / f"live{seed}.json"))
        for _ in range(300):
            key = f"K{rng.randint(0, 40)}"
            roll = rng.random()
            entry = {
                "title": rng.choice(titles),
                "artist": rng.choice(artists),
                "isrc": rng.choice(isrcs),
            }
            if rng.random() < 0.3:
                entry["csv_title"] = rng.choice(titles)
                entry["csv_artist"] = rng.choice(artists)
            if roll < 0.4:
                store.add(key, entry)
            elif roll < 0.7:
                field_name = rng.choice(list(entry))
                store.update(key, {field_name: entry[field_name]})
            else:
                store.remove(key)
        rebuilt_path = tmp_path / f"rebuilt{seed}.json"
        rebuilt_path.write_text(json.dumps(store.all()), encoding="utf-8")
        rebuilt = Tracks(str(rebuilt_path))

        assert store._by_isrc == rebuilt._by_isrc  # noqa: SLF001
        assert store._by_title_artist == rebuilt._by_title_artist  # noqa: SLF001
        for index_name, index in store._multi.items():  # noqa: SLF001
            rebuilt_index = rebuilt._multi[index_name]  # noqa: SLF001
            assert {key: store.sort_by_order(ids) for key, ids in index.items()} == {
                key: rebuilt.sort_by_order(ids) for key, ids in rebuilt_index.items()
            }


def test_add_and_update_store_isrc_uppercase(tmp_path: Path) -> None:
    store = Tracks(str(tmp_path / "tracks.json"))
    store.add("A1", {"title": "Song", "isrc": " usab12345678"})
    entry = store.get_by_apple_id("A1")
    assert entry is not None and entry["isrc"] == "USAB12345678"
    store.update("A1", {"isrc": "frab00000001"})
    assert entry["isrc"] == "FRAB00000001"
    store.update("A1", {"isrc": None})
    assert entry["isrc"] is None  # cleared stays cleared (no index)


# ── Critic follow-ups: winner semantics + no caller mutation ─────────────────


def test_add_does_not_mutate_caller_dict(tmp_path) -> None:
    store = Tracks(str(tmp_path / "tracks.json"))
    entry = {"title": "Song", "artist": "Band", "isrc": "usabc1234567"}
    store.add("A1", entry)
    assert entry["isrc"] == "usabc1234567"  # caller's dict untouched
    stored = store.get_by_apple_id("A1")
    assert stored is not None and stored["isrc"] == "USABC1234567"
    entry["title"] = "Changed later"
    assert store.get_by_apple_id("A1")["title"] == "Song"  # type: ignore[index]


def test_single_winner_is_last_in_store_order_not_last_writer(tmp_path) -> None:
    """Documented: updating an OLDER duplicate doesn't steal the index.

    The winner is the last entry in store order — the same one a reload
    picks — so lookups never change meaning across a restart.
    """
    path = str(tmp_path / "tracks.json")
    store = Tracks(path)
    store.add("OLD", {"title": "Song", "artist": "Band", "isrc": "USABC1234567"})
    store.add("NEW", {"title": "Song", "artist": "Band", "isrc": "USABC1234567"})
    store.update("OLD", {"genre": "Rock"})
    assert store.key_for_isrc("USABC1234567") == "NEW"
    assert store.get_by_title_artist("song", "band") is store.get_by_apple_id("NEW")
    store.save()
    reloaded = Tracks(path)
    assert reloaded.key_for_isrc("USABC1234567") == "NEW"
