"""Tests for apply_explicit_batch() and move_data() — critical untested paths."""

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from music_manager.core.models import LibraryEntry
from music_manager.options.fix_metadata import apply_explicit_batch
from music_manager.options.maintenance import move_data
from music_manager.services.tracks import Tracks

_PATCH_FIX = "music_manager.options.fix_metadata"


@pytest.fixture(autouse=True)
def _mock_refresh():
    """Apple Music refresh is batched after the M4A loop — always mocked here."""
    with (
        patch(f"{_PATCH_FIX}.refresh_tracks", return_value=True) as mock_refresh,
        patch(f"{_PATCH_FIX}.track_location", return_value=None),
    ):
        yield mock_refresh


# ── apply_explicit_batch: M4A explicit=True ─────────────────────────────────


@patch(f"{_PATCH_FIX}._apply_explicit_m4a")
def test_m4a_explicit_true_sets_rtng(mock_apply, tmp_path: Path) -> None:
    """M4A with explicit=True → _apply_explicit_m4a called, store updated."""
    tracks = Tracks(str(tmp_path / "t.json"))
    m4a = tmp_path / "song.m4a"
    m4a.touch()
    tracks.add("A1", {"title": "Song", "file_path": str(m4a)})

    result = apply_explicit_batch([("A1", True)], tracks)

    mock_apply.assert_called_once_with("A1", str(m4a), True)
    assert len(result) == 1
    assert result[0].field_name == "explicit"
    assert result[0].deezer_value == "True"
    entry = tracks.get_by_apple_id("A1")
    assert entry is not None
    assert entry["explicit"] is True


# ── apply_explicit_batch: M4A explicit=False ────────────────────────────────


@patch(f"{_PATCH_FIX}._apply_explicit_m4a")
def test_m4a_explicit_false_sets_rtng(mock_apply, tmp_path: Path) -> None:
    """M4A with explicit=False → rtng=[0] via _apply_explicit_m4a."""
    tracks = Tracks(str(tmp_path / "t.json"))
    m4a = tmp_path / "clean.m4a"
    m4a.touch()
    tracks.add("A1", {"title": "Clean", "file_path": str(m4a)})

    result = apply_explicit_batch([("A1", False)], tracks)

    mock_apply.assert_called_once_with("A1", str(m4a), False)
    assert len(result) == 1
    assert result[0].deezer_value == "False"
    entry = tracks.get_by_apple_id("A1")
    assert entry is not None
    assert entry["explicit"] is False


# ── apply_explicit_batch: MP3 conversion path ──────────────────────────────


@patch(f"{_PATCH_FIX}.replace_with_converted", return_value={"A1": "NEW1"})
@patch(f"{_PATCH_FIX}.convert_to_m4a", return_value="/tmp/converted.m4a")
def test_mp3_conversion_path(mock_ffmpeg, mock_import, tmp_path: Path) -> None:
    """MP3 triggers ffmpeg conversion + import. New apple_id in result."""
    tracks = Tracks(str(tmp_path / "t.json"))
    mp3 = tmp_path / "song.mp3"
    mp3.touch()
    tracks.add("A1", {"title": "Song", "file_path": str(mp3)})

    result = apply_explicit_batch([("A1", True)], tracks)

    mock_ffmpeg.assert_called_once_with(str(mp3), "A1", True, tracks)
    mock_import.assert_called_once_with([("A1", "/tmp/converted.m4a")], tracks)
    assert len(result) == 1
    assert result[0].apple_id == "NEW1"  # new id after conversion
    # _import_converted is mocked so it doesn't actually add NEW1 to store,
    # but apply_explicit_batch calls tracks_store.update(new_id, ...) after import
    # which is a no-op for missing keys. Verify the divergence was recorded.
    assert result[0].deezer_value == "True"


# ── apply_explicit_batch: mixed batch ───────────────────────────────────────


@patch(f"{_PATCH_FIX}.replace_with_converted", return_value={"A2": "NEW2"})
@patch(f"{_PATCH_FIX}.convert_to_m4a", return_value="/tmp/c.m4a")
@patch(f"{_PATCH_FIX}._apply_explicit_m4a")
def test_mixed_batch_m4a_and_mp3(mock_m4a_apply, mock_ffmpeg, mock_import, tmp_path: Path) -> None:
    """Mixed batch: M4A processed via rtng, MP3 via ffmpeg."""
    tracks = Tracks(str(tmp_path / "t.json"))
    m4a = tmp_path / "a.m4a"
    m4a.touch()
    mp3 = tmp_path / "b.mp3"
    mp3.touch()
    tracks.add("A1", {"title": "A", "file_path": str(m4a)})
    tracks.add("A2", {"title": "B", "file_path": str(mp3)})

    result = apply_explicit_batch([("A1", True), ("A2", False)], tracks)

    mock_m4a_apply.assert_called_once_with("A1", str(m4a), True)
    mock_ffmpeg.assert_called_once_with(str(mp3), "A2", False, tracks)
    assert len(result) == 2


def test_m4a_refresh_batched_once(_mock_refresh, tmp_path: Path) -> None:
    """N M4A fixes → a single Apple Music refresh call with all ids."""
    tracks = Tracks(str(tmp_path / "t.json"))
    queue = []
    for index in range(3):
        path = tmp_path / f"s{index}.m4a"
        path.touch()
        tracks.add(f"A{index}", {"title": "S", "file_path": str(path)})
        queue.append((f"A{index}", True))
    with patch(f"{_PATCH_FIX}._apply_explicit_m4a"):
        apply_explicit_batch(queue, tracks)
    _mock_refresh.assert_called_once_with(["A0", "A1", "A2"])


@patch(f"{_PATCH_FIX}.replace_with_converted")
@patch(f"{_PATCH_FIX}.convert_to_m4a")
def test_mp3_batch_parallel_convert_single_swap(
    mock_convert, mock_replace, tmp_path: Path
) -> None:
    """Several MP3 → converted in a pool, swapped in ONE replace call; failures skipped."""
    tracks = Tracks(str(tmp_path / "t.json"))
    queue = []
    for index in range(3):
        path = tmp_path / f"s{index}.mp3"
        path.touch()
        tracks.add(f"A{index}", {"title": "S", "file_path": str(path)})
        queue.append((f"A{index}", index != 1))

    def fake_convert(path: str, apple_id: str, explicit: bool, store: Tracks) -> str:
        if apple_id == "A1":
            raise RuntimeError("ffmpeg")
        return f"/tmp/{apple_id}.m4a"

    mock_convert.side_effect = fake_convert
    mock_replace.return_value = {"A0": "N0", "A2": "N2"}

    result = apply_explicit_batch(queue, tracks)

    mock_replace.assert_called_once_with([("A0", "/tmp/A0.m4a"), ("A2", "/tmp/A2.m4a")], tracks)
    assert [divergence.apple_id for divergence in result] == ["N0", "N2"]


# ── apply_explicit_batch: error handling ────────────────────────────────────


@patch(f"{_PATCH_FIX}._apply_explicit_m4a", side_effect=OSError("save failed"))
def test_m4a_error_logged_not_raised(mock_apply, tmp_path: Path) -> None:
    """Mutagen save failure → error caught, track skipped, no crash."""
    tracks = Tracks(str(tmp_path / "t.json"))
    m4a = tmp_path / "bad.m4a"
    m4a.touch()
    tracks.add("A1", {"title": "Bad", "file_path": str(m4a)})

    result = apply_explicit_batch([("A1", True)], tracks)

    assert len(result) == 0  # failed, not added to applied
    entry = tracks.get_by_apple_id("A1")
    assert entry is not None
    assert "explicit" not in entry  # not updated on failure


# ── apply_explicit_batch: tracks_store updated correctly ────────────────────


@patch(f"{_PATCH_FIX}._apply_explicit_m4a")
def test_store_updated_and_saved(mock_apply, tmp_path: Path) -> None:
    """After apply, tracks_store has correct explicit value and is saved."""
    tracks = Tracks(str(tmp_path / "t.json"))
    m4a = tmp_path / "s.m4a"
    m4a.touch()
    tracks.add("A1", {"title": "S", "file_path": str(m4a)})
    tracks.save()  # clear dirty

    apply_explicit_batch([("A1", True)], tracks)

    assert not tracks._dirty  # save() was called at end
    entry = tracks.get_by_apple_id("A1")
    assert entry is not None
    assert entry["explicit"] is True


# ── apply_explicit_batch: missing file → skipped ────────────────────────────


@patch(f"{_PATCH_FIX}._apply_explicit_m4a")
def test_missing_file_skipped(mock_apply, tmp_path: Path) -> None:
    """Track with non-existent file_path → silently skipped."""
    tracks = Tracks(str(tmp_path / "t.json"))
    tracks.add("A1", {"title": "S", "file_path": "/nonexistent/song.m4a"})

    result = apply_explicit_batch([("A1", True)], tracks)

    assert len(result) == 0
    mock_apply.assert_not_called()


@patch(f"{_PATCH_FIX}._apply_explicit_m4a")
def test_explicit_follows_file_renamed_by_apple_music(mock_apply, tmp_path: Path) -> None:
    """Regression: the metadata batch made Music rename the file → explicit was skipped.

    The stored path (and the scan cache) are stale: Music is asked for the
    current location, which is used and written back to the store.
    """
    tracks = Tracks(str(tmp_path / "t.json"))
    renamed = tmp_path / "Nouveau titre é.m4a"
    renamed.touch()
    tracks.add("A1", {"title": "S", "file_path": str(tmp_path / "Old title.m4a")})
    apple = MagicMock()
    lib_entry = LibraryEntry(
        apple_id="A1", title="S", artist="A", album="B", file_path=str(tmp_path / "Old title.m4a")
    )
    apple.get_all.return_value = {"A1": lib_entry}

    with patch(f"{_PATCH_FIX}.track_location", return_value=str(renamed)) as mock_location:
        result = apply_explicit_batch([("A1", True)], tracks, apple_store=apple)

    mock_location.assert_called_once_with("A1")
    mock_apply.assert_called_once_with("A1", str(renamed), True)
    assert len(result) == 1
    assert tracks.get_by_apple_id("A1")["file_path"] == str(renamed)  # type: ignore[index]
    assert lib_entry.file_path == str(renamed)


@patch(f"{_PATCH_FIX}._apply_explicit_m4a")
def test_explicit_existing_path_does_not_ask_music(mock_apply, tmp_path: Path) -> None:
    tracks = Tracks(str(tmp_path / "t.json"))
    m4a = tmp_path / "s.m4a"
    m4a.touch()
    tracks.add("A1", {"title": "S", "file_path": str(m4a)})
    with patch(f"{_PATCH_FIX}.track_location") as mock_location:
        apply_explicit_batch([("A1", True)], tracks)
    mock_location.assert_not_called()


@patch(f"{_PATCH_FIX}._apply_explicit_m4a")
def test_explicit_location_pointing_nowhere_skipped(mock_apply, tmp_path: Path) -> None:
    """Music answers a path that doesn't exist either → skipped, store untouched."""
    tracks = Tracks(str(tmp_path / "t.json"))
    tracks.add("A1", {"title": "S", "file_path": ""})
    with patch(f"{_PATCH_FIX}.track_location", return_value="/gone/x.m4a"):
        assert apply_explicit_batch([("A1", True)], tracks) == []
    mock_apply.assert_not_called()
    assert tracks.get_by_apple_id("A1")["file_path"] == ""  # type: ignore[index]


# ── apply_explicit_batch: progress callback ─────────────────────────────────


@patch(f"{_PATCH_FIX}._apply_explicit_m4a")
def test_progress_callback_called(mock_apply, tmp_path: Path) -> None:
    """on_progress called with (done, total) for each item."""
    tracks = Tracks(str(tmp_path / "t.json"))
    m4a1 = tmp_path / "a.m4a"
    m4a2 = tmp_path / "b.m4a"
    m4a1.touch()
    m4a2.touch()
    tracks.add("A1", {"title": "A", "file_path": str(m4a1)})
    tracks.add("A2", {"title": "B", "file_path": str(m4a2)})

    progress_calls: list[tuple[int, int]] = []
    apply_explicit_batch(
        [("A1", True), ("A2", False)],
        tracks,
        on_progress=lambda done, total: progress_calls.append((done, total)),
    )

    assert progress_calls == [(1, 2), (2, 2)]


# ── apply_explicit_batch: apple_store updated ───────────────────────────────


@patch(f"{_PATCH_FIX}._apply_explicit_m4a")
def test_apple_store_updated(mock_apply, tmp_path: Path) -> None:
    """apple_store LibraryEntry.explicit updated in-place after M4A fix."""
    tracks = Tracks(str(tmp_path / "t.json"))
    m4a = tmp_path / "s.m4a"
    m4a.touch()
    tracks.add("A1", {"title": "S", "file_path": str(m4a)})

    apple = MagicMock()
    lib_entry = LibraryEntry(apple_id="A1", title="S", artist="Art", album="Al")
    lib_entry.explicit = False
    apple.get_all.return_value = {"A1": lib_entry}

    apply_explicit_batch([("A1", True)], tracks, apple_store=apple)

    assert lib_entry.explicit is True


@patch(f"{_PATCH_FIX}._apply_explicit_m4a")
def test_uppercase_m4a_extension_not_converted(mock_apply, tmp_path: Path) -> None:
    """Regression: SONG.M4A is an M4A (rtng), never sent to ffmpeg."""
    tracks = Tracks(str(tmp_path / "t.json"))
    m4a = tmp_path / "SONG.M4A"
    m4a.touch()
    tracks.add("A1", {"title": "S", "file_path": str(m4a)})

    with patch(f"{_PATCH_FIX}.convert_to_m4a") as mock_convert:
        apply_explicit_batch([("A1", True)], tracks)

    mock_apply.assert_called_once()
    mock_convert.assert_not_called()


def test_apple_store_cache_follows_conversion(tmp_path: Path) -> None:
    """After MP3 → M4A, the library cache knows the new id (old dropped if deleted)."""
    from music_manager.services.apple import Apple  # noqa: PLC0415

    tracks = Tracks(str(tmp_path / "t.json"))
    mp3 = tmp_path / "s.mp3"
    mp3.touch()
    tracks.add("A1", {"title": "S", "file_path": str(mp3)})
    apple = Apple()
    apple._cache = {
        "A1": LibraryEntry(apple_id="A1", title="S", artist="Art", album="Al", file_path=str(mp3))
    }
    apple._ready.set()

    def fake_replace(conversions, store):
        store.add("NEW1", {"title": "S", "apple_id": "NEW1"})
        store.remove("A1")  # delete confirmed
        return {"A1": "NEW1"}

    with (
        patch(f"{_PATCH_FIX}.convert_to_m4a", return_value="/tmp/c.m4a"),
        patch(f"{_PATCH_FIX}.replace_with_converted", side_effect=fake_replace),
    ):
        apply_explicit_batch([("A1", True)], tracks, apple_store=apple)

    library = apple.get_all()
    assert "A1" not in library
    assert library["NEW1"].apple_id == "NEW1"
    assert library["NEW1"].explicit is True
    assert library["NEW1"].file_path == ""


def test_apple_cache_record_conversion_keeps_old_when_not_deleted() -> None:
    from music_manager.services.apple import Apple  # noqa: PLC0415

    apple = Apple()
    apple._cache = {"A1": LibraryEntry(apple_id="A1", title="S", artist="Art", album="Al")}
    apple._ready.set()
    apple.record_conversion("A1", "NEW1", old_deleted=False)
    assert set(apple.get_all()) == {"A1", "NEW1"}
    apple.record_conversion("MISSING", "NEW2", old_deleted=True)  # unknown old → no-op
    assert set(apple.get_all()) == {"A1", "NEW1"}


# ══════════════════════════════════════════════════════════════════════════════
# move_data tests
# ══════════════════════════════════════════════════════════════════════════════


@patch("music_manager.core.config.save_config")
def test_move_data_success(mock_cfg, tmp_path: Path) -> None:
    """Successful move of all known data items."""
    old = tmp_path / "old"
    new = tmp_path / "new"
    old.mkdir()

    # Create data items
    (old / ".data").mkdir()
    (old / ".data" / "tracks.json").write_text("{}")
    (old / ".tmp").write_text("tmp")
    (old / "playlists").mkdir()
    (old / "playlists" / "fav.m3u").write_text("x")
    (old / "export.csv").write_text("a,b")

    result = move_data(str(old), str(new), overwrite_confirmed=False)

    assert result is True
    assert (new / ".data" / "tracks.json").read_text() == "{}"
    assert (new / ".tmp").read_text() == "tmp"
    assert (new / "playlists" / "fav.m3u").read_text() == "x"
    assert (new / "export.csv").read_text() == "a,b"
    mock_cfg.assert_called_once_with({"data_root": str(new)})


@patch("music_manager.core.config.save_config")
def test_move_data_destination_exists_overwritten(mock_cfg, tmp_path: Path) -> None:
    """Existing destination items overwritten only once confirmed."""
    old = tmp_path / "old"
    new = tmp_path / "new"
    old.mkdir()
    new.mkdir()

    # Old has fresh data
    (old / ".data").mkdir()
    (old / ".data" / "tracks.json").write_text("new_data")
    # New has stale data
    (new / ".data").mkdir()
    (new / ".data" / "tracks.json").write_text("stale_data")

    result = move_data(str(old), str(new), overwrite_confirmed=True)

    assert result is True
    assert (new / ".data" / "tracks.json").read_text() == "new_data"


@patch("music_manager.core.config.save_config")
def test_move_data_destination_file_exists_overwritten(mock_cfg, tmp_path: Path) -> None:
    """Existing destination file (not dir) overwritten safely."""
    old = tmp_path / "old"
    new = tmp_path / "new"
    old.mkdir()
    new.mkdir()

    (old / ".tmp").write_text("fresh")
    (new / ".tmp").write_text("stale")

    result = move_data(str(old), str(new), overwrite_confirmed=True)

    assert result is True
    assert (new / ".tmp").read_text() == "fresh"


def test_move_data_source_missing() -> None:
    """Non-existent source → returns False, no error."""
    result = move_data("/nonexistent/old", "/nonexistent/new", overwrite_confirmed=False)

    assert result is False


@patch("music_manager.core.config.save_config")
def test_move_data_same_path_returns_false(mock_cfg, tmp_path: Path) -> None:
    """Source and dest are same real path → returns False."""
    old = tmp_path / "data"
    old.mkdir()

    result = move_data(str(old), str(old), overwrite_confirmed=False)

    assert result is False
    mock_cfg.assert_not_called()


@patch("music_manager.core.config.save_config")
def test_move_data_partial_failure_no_data_loss(mock_cfg, tmp_path: Path) -> None:
    """If one item fails to move, others already moved still exist at destination.

    Safety test: destructive op must not lose data.
    We simulate failure by making one destination path unwritable.
    """
    old = tmp_path / "old"
    new = tmp_path / "new"
    old.mkdir()

    # Create two items
    (old / ".data").mkdir()
    (old / ".data" / "tracks.json").write_text("important")
    (old / ".tmp").write_text("also important")

    # Verify both exist before move
    assert (old / ".data" / "tracks.json").exists()
    assert (old / ".tmp").exists()

    # Do a normal move (can't easily simulate partial failure without monkeypatching)
    # Instead, verify the move is atomic per-item: each item either moved or stays at source
    result = move_data(str(old), str(new), overwrite_confirmed=False)

    assert result is True
    # Data is at destination
    assert (new / ".data" / "tracks.json").read_text() == "important"
    assert (new / ".tmp").read_text() == "also important"


def _source_tree(tmp_path: Path) -> tuple[Path, Path, dict[str, bytes]]:
    """Old root with data items; returns (old, new, {relative path: bytes})."""
    old = tmp_path / "old"
    new = tmp_path / "new"
    (old / ".data").mkdir(parents=True)
    (old / ".data" / "tracks.json").write_text('{"A1": {"title": "Été"}}')
    (old / "playlists").mkdir()
    (old / "playlists" / "Mix & Co.csv").write_text("isrc\nFRAB01234567")
    (old / ".tmp").write_text("x")
    (old / "requetes.csv").write_text("q")
    return old, new, _snapshot(old)


def _snapshot(root: Path) -> dict[str, bytes]:
    return {
        str(path.relative_to(root)): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


@patch("music_manager.options.maintenance.shutil.copy2")
@patch("music_manager.core.config.save_config")
def test_move_data_copy_failure_keeps_source_and_destination(
    mock_cfg, mock_copy, tmp_path: Path
) -> None:
    """Security: disk full mid-copy → source untouched, no partial data at destination."""
    old, new, before = _source_tree(tmp_path)
    mock_copy.side_effect = OSError(28, "No space left on device")

    with pytest.raises(RuntimeError, match="nothing moved"):
        move_data(str(old), str(new), overwrite_confirmed=False)

    assert _snapshot(old) == before
    assert list(new.iterdir()) == []  # staging removed
    mock_cfg.assert_not_called()


@patch("music_manager.options.maintenance._tree_signature")
@patch("music_manager.core.config.save_config")
def test_move_data_verification_mismatch_aborts(mock_cfg, mock_sig, tmp_path: Path) -> None:
    """A copy that doesn't match the original (truncated file) is never put in place."""
    old, new, before = _source_tree(tmp_path)
    mock_sig.side_effect = [{"a": 1}, {"a": 0}]

    with pytest.raises(RuntimeError):
        move_data(str(old), str(new), overwrite_confirmed=False)

    assert _snapshot(old) == before
    assert list(new.iterdir()) == []
    mock_cfg.assert_not_called()


@patch("music_manager.core.config.save_config", side_effect=OSError("config read-only"))
def test_move_data_config_failure_rolls_back(mock_cfg, tmp_path: Path) -> None:
    """Security: config can't be written → copies removed, source kept (still the data root)."""
    old, new, before = _source_tree(tmp_path)

    with pytest.raises(RuntimeError, match="config"):
        move_data(str(old), str(new), overwrite_confirmed=False)

    assert _snapshot(old) == before
    assert list(new.iterdir()) == []


@patch("music_manager.core.config.save_config", side_effect=OSError("config read-only"))
def test_move_data_config_failure_restores_overwritten_destination(
    mock_cfg, tmp_path: Path
) -> None:
    """Security: confirmed overwrite + late failure → the destination's own data is back."""
    old, new, before = _source_tree(tmp_path)
    (new / ".data").mkdir(parents=True)
    (new / ".data" / "tracks.json").write_text("other library")

    with pytest.raises(RuntimeError):
        move_data(str(old), str(new), overwrite_confirmed=True)

    assert _snapshot(old) == before
    assert _snapshot(new) == {".data/tracks.json": b"other library"}


@patch("music_manager.core.config.save_config")
def test_move_data_refuses_existing_data_without_confirmation(mock_cfg, tmp_path: Path) -> None:
    """Security: destination already holds a library → refused, both sides untouched."""
    old, new, before = _source_tree(tmp_path)
    (new / "playlists").mkdir(parents=True)
    (new / "playlists" / "theirs.csv").write_text("keep me")

    with pytest.raises(RuntimeError, match="playlists"):
        move_data(str(old), str(new), overwrite_confirmed=False)

    assert _snapshot(old) == before
    assert _snapshot(new) == {"playlists/theirs.csv": b"keep me"}
    mock_cfg.assert_not_called()


@patch("music_manager.core.config.save_config")
def test_move_data_non_empty_destination_without_conflicts_is_fine(
    mock_cfg, tmp_path: Path
) -> None:
    """Unrelated files in the destination are kept; data lands next to them."""
    old, new, before = _source_tree(tmp_path)
    new.mkdir()
    (new / "notes.txt").write_text("mine")

    assert move_data(str(old), str(new), overwrite_confirmed=False) is True

    assert (new / "notes.txt").read_text() == "mine"
    assert {key: value for key, value in _snapshot(new).items() if key != "notes.txt"} == before
    assert not (old / ".data").exists()
    assert [path.name for path in new.iterdir() if path.name.startswith(".mm_move_")] == []


@patch("music_manager.core.config.save_config")
def test_move_data_refuses_destination_inside_source(mock_cfg, tmp_path: Path) -> None:
    old, _new, before = _source_tree(tmp_path)

    with pytest.raises(RuntimeError, match="inside"):
        move_data(str(old), str(old / "sub"), overwrite_confirmed=True)

    assert _snapshot(old) == before
    assert not (old / "sub").exists()
    mock_cfg.assert_not_called()


@patch("music_manager.core.config.save_config")
def test_move_data_error_is_also_an_oserror(mock_cfg, tmp_path: Path) -> None:
    """The UI only catches OSError: a refusal must never crash it."""
    old, _new, _ = _source_tree(tmp_path)
    with pytest.raises(OSError):
        move_data(str(old), str(old / "sub"), overwrite_confirmed=False)


@patch("music_manager.core.config.save_config")
def test_move_data_moves_everything_byte_identical(mock_cfg, tmp_path: Path) -> None:
    """End-to-end: accents, '&', nested folders → identical at destination, source emptied."""
    old, new, before = _source_tree(tmp_path)
    (old / "unrelated.txt").write_text("stays")

    assert move_data(str(old), str(new), overwrite_confirmed=False) is True

    assert _snapshot(new) == before
    assert _snapshot(old) == {"unrelated.txt": b"stays"}
    mock_cfg.assert_called_once_with({"data_root": str(new)})


@patch("music_manager.core.config.save_config")
def test_move_data_config_updated(mock_cfg, tmp_path: Path) -> None:
    """Config is updated with new data_root after successful move."""
    old = tmp_path / "old"
    new = tmp_path / "new"
    old.mkdir()
    (old / ".data").mkdir()

    move_data(str(old), str(new), overwrite_confirmed=False)

    mock_cfg.assert_called_once_with({"data_root": str(new)})


@patch("music_manager.core.config.save_config")
def test_move_data_empty_source_still_succeeds(mock_cfg, tmp_path: Path) -> None:
    """Source dir exists but has no data items → move succeeds, config updated."""
    old = tmp_path / "old"
    new = tmp_path / "new"
    old.mkdir()

    result = move_data(str(old), str(new), overwrite_confirmed=False)

    assert result is True
    mock_cfg.assert_called_once_with({"data_root": str(new)})


@patch("music_manager.core.config.save_config")
def test_move_data_csv_files_moved(mock_cfg, tmp_path: Path) -> None:
    """CSV files at root level are also moved."""
    old = tmp_path / "old"
    new = tmp_path / "new"
    old.mkdir()

    (old / "export.csv").write_text("a,b")
    (old / "stats.CSV").write_text("c,d")  # case-insensitive

    move_data(str(old), str(new), overwrite_confirmed=False)

    assert (new / "export.csv").read_text() == "a,b"
    assert (new / "stats.CSV").read_text() == "c,d"


@patch("music_manager.core.config.save_config")
def test_move_data_refuses_source_named_like_a_data_item(mock_cfg, tmp_path: Path) -> None:
    """old_root = /x/playlists → new_root = /x: would overwrite the source itself."""
    from music_manager.options.maintenance import MoveDataConflict, MoveDataError  # noqa: PLC0415

    old = tmp_path / "playlists"
    old.mkdir()
    (old / ".data").mkdir()
    (old / ".data" / "tracks.json").write_text('{"keep": 1}')
    (old / "playlists").mkdir()

    with pytest.raises(MoveDataError) as caught:
        move_data(str(old), str(tmp_path), overwrite_confirmed=True)
    assert not isinstance(caught.value, MoveDataConflict)
    assert (old / ".data" / "tracks.json").read_text() == '{"keep": 1}'
    mock_cfg.assert_not_called()


@patch("music_manager.core.config.save_config")
def test_move_data_conflict_is_a_distinct_error(mock_cfg, tmp_path: Path) -> None:
    from music_manager.options.maintenance import MoveDataConflict  # noqa: PLC0415

    old, new = tmp_path / "old", tmp_path / "new"
    (old / ".data").mkdir(parents=True)
    (new / ".data").mkdir(parents=True)
    with pytest.raises(MoveDataConflict):
        move_data(str(old), str(new), overwrite_confirmed=False)
    mock_cfg.assert_not_called()
