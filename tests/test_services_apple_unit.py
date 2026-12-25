"""Unit tests for services/apple.py — AppleScript logic (portable, no macOS required)."""

from unittest.mock import patch

import pytest

from music_manager.core.models import LibraryEntry
from music_manager.services.apple import (
    Apple,
    PlaylistInfo,
    _esc,
    add_to_playlist,
    delete_tracks,
    delete_tracks_detailed,
    get_favorited_ids,
    get_playlist_tracks,
    import_file,
    is_valid_apple_id,
    list_playlists,
    open_url_over_music,
    read_playlists,
    rebuild_playlist,
    rebuild_playlist_by_pid,
    refresh_tracks,
    sanitize_playlist_name,
    set_artwork,
    set_artwork_batch,
    update_track,
    update_tracks_batch,
)
from music_manager.services.apple import (
    _scan_itunes_library as _REAL_SCAN,  # real fn, captured before conftest seals it
)

_PATCH = "music_manager.services.apple.run_applescript"
_PATCH_RESULT = "music_manager.services.apple.run_applescript_result"

_ID1 = "AAAAAAAAAAAAAAA1"
_ID2 = "BBBBBBBBBBBBBBB2"
_ID3 = "CCCCCCCCCCCCCCC3"
_PID1 = "1111111111111111"
_PID2 = "2222222222222222"
_RS = "\x1e"
_US = "\x1f"


def _dump(*records: tuple[str, str, str, list[str]]) -> str:
    """Build a playlist dump as the AppleScript returns it (RS/US separated)."""
    return "".join(
        f"{pid}{_US}{name}{_US}{parent}{_US}{','.join(ids)}{_RS}"
        for pid, name, parent, ids in records
    )


# ── _esc ────────────────────────────────────────────────────────────────────


def test_esc_double_quotes() -> None:
    """Double quotes are escaped for AppleScript."""
    assert _esc('Say "hello"') == 'Say \\"hello\\"'


def test_esc_backslash() -> None:
    """Backslashes are escaped for AppleScript."""
    assert _esc("path\\to\\file") == "path\\\\to\\\\file"


def test_esc_combined() -> None:
    """Both quotes and backslashes are escaped."""
    assert _esc('a\\b"c') == 'a\\\\b\\"c'


# ── import_file ─────────────────────────────────────────────────────────────


@patch(_PATCH_RESULT, return_value=(True, "NEW_ID_123", ""))
def test_import_file_returns_apple_id(mock_script) -> None:
    """import_file returns the apple_id from AppleScript output."""
    result = import_file("/tmp/song.m4a", exclude_ids=set())

    assert result == "NEW_ID_123"
    script = mock_script.call_args[0][0]
    assert "add POSIX file" in script
    assert "song.m4a" in script
    assert "persistent ID" in script


@patch(_PATCH_RESULT, return_value=(False, "", "boom"))
def test_import_file_raises_on_failure(mock_script) -> None:
    """import_file raises RuntimeError when AppleScript fails."""
    with pytest.raises(RuntimeError, match="refus|refused"):
        import_file("/tmp/song.m4a", exclude_ids=set())


# ── is_valid_apple_id ───────────────────────────────────────────────────────


def test_is_valid_apple_id() -> None:
    assert is_valid_apple_id(_ID1)
    assert is_valid_apple_id("0123456789ABCDEF")
    for invalid in ("", "A1", "abcdefabcdefabcd", "AAAAAAAAAAAAAAA1 ", 'X" & quit', None, 12):
        assert not is_valid_apple_id(invalid)


# ── update_track (delegates to update_tracks_batch) ─────────────────────────


def _ok_zero():
    """run_applescript_result mock: script ran, 0 failures."""
    return patch(_PATCH_RESULT, return_value=(True, "0", ""))


def test_update_track_string_fields() -> None:
    """String fields produce quoted AppleScript set statements."""
    with _ok_zero() as mock_run:
        assert update_track(_ID1, {"title": "New Title", "artist": "New Artist"}) is True

    mock_run.assert_called_once()
    script = mock_run.call_args[0][0]
    assert 'set name of t to "New Title"' in script
    assert 'set artist of t to "New Artist"' in script
    assert f'persistent ID is "{_ID1}"' in script
    assert "with timeout of" in script


def test_update_track_int_fields() -> None:
    with _ok_zero() as mock_run:
        update_track(_ID1, {"track_number": 5, "year": 1975, "disk_number": 0})

    script = mock_run.call_args[0][0]
    assert "set track number of t to 5" in script
    assert "set year of t to 1975" in script
    assert "set disc number of t to 0" in script


def test_update_track_all_field_mappings() -> None:
    with _ok_zero() as mock_run:
        update_track(
            _ID1,
            {
                "title": "T",
                "artist": "A",
                "album": "Al",
                "genre": "G",
                "year": 2000,
                "track_number": 1,
                "total_tracks": 10,
                "disk_number": 2,
                "album_artist": "AA",
            },
        )

    script = mock_run.call_args[0][0]
    assert 'set name of t to "T"' in script
    assert 'set album of t to "Al"' in script
    assert 'set genre of t to "G"' in script
    assert "set year of t to 2000" in script
    assert "set track number of t to 1" in script
    assert "set track count of t to 10" in script
    assert "set disc number of t to 2" in script
    assert 'set album artist of t to "AA"' in script


def test_update_track_unknown_field_ignored() -> None:
    with patch(_PATCH_RESULT) as mock_run:
        assert update_track(_ID1, {"unknown_field": "value"}) is True
    mock_run.assert_not_called()


def test_update_track_escapes_values() -> None:
    with _ok_zero() as mock_run:
        update_track(_ID1, {"title": 'Rock "n" Roll', "artist": "L'été & 東京"})

    script = mock_run.call_args[0][0]
    assert 'Rock \\"n\\" Roll' in script
    assert "L'été & 東京" in script


def test_update_track_invalid_id_refused() -> None:
    """Security: an id that could break out of the string literal is never sent."""
    with patch(_PATCH_RESULT) as mock_run:
        assert update_track('X" \n delete every track \n "', {"title": "T"}) is False
        assert update_track("", {"title": "T"}) is False
    mock_run.assert_not_called()


def test_update_tracks_batch_single_call() -> None:
    with _ok_zero() as mock_run:
        assert (
            update_tracks_batch({_ID1: {"genre": "Rock", "year": 2020}, _ID2: {"genre": "Pop"}})
            is True
        )

    mock_run.assert_called_once()
    script = mock_run.call_args[0][0]
    assert _ID1 in script and _ID2 in script
    assert "Rock" in script


def test_update_tracks_batch_skips_invalid_ids_reports_false() -> None:
    with _ok_zero() as mock_run:
        assert update_tracks_batch({"bad": {"genre": "Rock"}, _ID2: {"genre": "Pop"}}) is False

    script = mock_run.call_args[0][0]
    assert "bad" not in script
    assert _ID2 in script


def test_update_tracks_batch_empty() -> None:
    with patch(_PATCH_RESULT) as mock_run:
        assert update_tracks_batch({}) is True
    mock_run.assert_not_called()


def test_update_tracks_batch_failure_reported() -> None:
    """A missing track (failedCount > 0), an error or a timeout → False."""
    for result in ((True, "1", ""), (False, "", "boom"), (False, "", "osascript timeout")):
        with patch(_PATCH_RESULT, return_value=result):
            assert update_tracks_batch({_ID1: {"genre": "Rock"}}) is False


def test_update_tracks_batch_timeout_scales() -> None:
    updates = {f"{index:016X}": {"genre": "Rock"} for index in range(200)}
    with _ok_zero() as mock_run:
        update_tracks_batch(updates)
    assert mock_run.call_args[0][1] >= 200 * 0.5


# ── delete_tracks / delete_tracks_detailed ──────────────────────────────────


def test_delete_tracks_detailed_returns_deleted_ids() -> None:
    with patch(_PATCH_RESULT, return_value=(True, f"{_ID1}\n{_ID3}", "")) as mock_run:
        deleted = delete_tracks_detailed([_ID1, _ID2, _ID3])

    assert deleted == {_ID1, _ID3}
    assert mock_run.call_count == 1
    assert "delete" in mock_run.call_args[0][0]


def test_delete_tracks_detailed_failure_is_none() -> None:
    """AppleScript failure ≠ "nothing deleted": callers must keep their data."""
    with patch(_PATCH_RESULT, return_value=(False, "", "boom")):
        assert delete_tracks_detailed([_ID1]) is None


def test_delete_tracks_detailed_ignores_unrequested_ids() -> None:
    """Security: an id we didn't ask to delete is never reported as deleted."""
    with patch(_PATCH_RESULT, return_value=(True, f"{_ID1}\n{_ID2}", "")):
        assert delete_tracks_detailed([_ID1]) == {_ID1}


def test_delete_tracks_rejects_empty_and_invalid_ids() -> None:
    with patch(_PATCH_RESULT, return_value=(True, "", "")) as mock_run:
        assert delete_tracks_detailed(["", "A1", 'x"']) == set()
    mock_run.assert_not_called()


def test_delete_tracks_detailed_escapes_and_only_valid_ids_in_script() -> None:
    with patch(_PATCH_RESULT, return_value=(True, _ID1, "")) as mock_run:
        delete_tracks_detailed([_ID1, 'evil" & "x'])
    script = mock_run.call_args[0][0]
    assert f'"{_ID1}"' in script
    assert "evil" not in script


def test_delete_tracks_count_api() -> None:
    with patch(_PATCH_RESULT, return_value=(True, f"{_ID1}\n{_ID2}", "")):
        assert delete_tracks([_ID1, _ID2, _ID3]) == 2
    with patch(_PATCH_RESULT, return_value=(False, "", "boom")):
        assert delete_tracks([_ID1]) == 0
    assert delete_tracks([]) == 0


# ── refresh_tracks ──────────────────────────────────────────────────────────


def test_refresh_tracks_single_call() -> None:
    with patch(_PATCH_RESULT, return_value=(True, "", "")) as mock_run:
        assert refresh_tracks([_ID1, _ID2, "bad"]) is True
    mock_run.assert_called_once()
    script = mock_run.call_args[0][0]
    assert "refresh t" in script
    assert _ID1 in script and _ID2 in script
    assert "bad" not in script


def test_refresh_tracks_empty_no_call() -> None:
    with patch(_PATCH_RESULT) as mock_run:
        assert refresh_tracks([]) is True
        assert refresh_tracks(["bad"]) is True
    mock_run.assert_not_called()


def test_refresh_tracks_failure() -> None:
    with patch(_PATCH_RESULT, return_value=(False, "", "boom")):
        assert refresh_tracks([_ID1]) is False


# ── set_artwork ─────────────────────────────────────────────────────────────


def test_set_artwork_script() -> None:
    with _ok_zero() as mock_run:
        assert set_artwork(_ID1, "/tmp/cover.jpg") is True

    script = mock_run.call_args[0][0]
    assert "artwork 1 of t" in script
    assert "cover.jpg" in script
    assert _ID1 in script
    assert "read POSIX file" in script


def test_set_artwork_invalid_id_refused() -> None:
    with patch(_PATCH_RESULT) as mock_run:
        assert set_artwork('x" & quit & "', "/tmp/cover.jpg") is False
    mock_run.assert_not_called()


def test_set_artwork_batch_single_call() -> None:
    with _ok_zero() as mock_run:
        assert set_artwork_batch([_ID1, _ID2, "bad"], "/tmp/cover.jpg") is False

    mock_run.assert_called_once()
    script = mock_run.call_args[0][0]
    assert _ID1 in script and _ID2 in script
    assert "bad" not in script
    assert "repeat" in script


def test_set_artwork_batch_empty() -> None:
    with patch(_PATCH_RESULT) as mock_run:
        assert set_artwork_batch([], "/tmp/cover.jpg") is True
        assert set_artwork_batch(["bad"], "/tmp/cover.jpg") is False
    mock_run.assert_not_called()


def test_set_artwork_batch_failure_and_timeout() -> None:
    ids = [f"{index:016X}" for index in range(100)]
    with patch(_PATCH_RESULT, return_value=(True, "2", "")) as mock_run:
        assert set_artwork_batch(ids, "/tmp/cover.jpg") is False
    assert mock_run.call_args[0][1] >= 100 * 1.0
    assert "with timeout of" in mock_run.call_args[0][0]
    with patch(_PATCH_RESULT, return_value=(False, "", "osascript timeout")):
        assert set_artwork_batch(ids, "/tmp/cover.jpg") is False


# ── add_to_playlist ─────────────────────────────────────────────────────────


@patch(_PATCH_RESULT, return_value=(True, "1", ""))
def test_add_to_playlist_script(mock_script) -> None:
    add_to_playlist("My Playlist", _ID1)

    script = mock_script.call_args[0][0]
    assert 'user playlist "My Playlist"' in script
    assert "make new user playlist" in script
    assert f'"{_ID1}"' in script
    assert "duplicate t to p" in script


def test_add_to_playlist_timeout_scales_with_size() -> None:
    """Regression: fixed 30 s timeout → a 20-track playlist add timed out.

    Each add looks the track up in the whole library (~2 s on a cold Music).
    """
    ids = [f"{index:016X}" for index in range(20)]
    with patch(_PATCH_RESULT, return_value=(True, "20", "")) as mock_run:
        assert add_to_playlist("Noël", ids) == 20
    process_timeout = mock_run.call_args.kwargs["timeout"]
    assert process_timeout >= 30 + 20 * 3 + 10  # budget + process margin
    # Each Apple event keeps the base timeout: a hung Music fails fast.
    assert "with timeout of 30 seconds" in mock_run.call_args[0][0]


def test_add_to_playlist_failure_returns_none_and_logs() -> None:
    """Regression: a timeout looked like "all already present" (0) and left no trace."""
    with (
        patch(_PATCH_RESULT, return_value=(False, "", "osascript timeout")),
        patch("music_manager.services.apple.log_event") as mock_log,
    ):
        assert add_to_playlist("Noël", [_ID1]) is None
    mock_log.assert_called_once()
    assert mock_log.call_args[0][0] == "apple_playlist_add_failed"
    assert mock_log.call_args.kwargs["error"] == "osascript timeout"


def test_add_to_playlist_garbage_output_is_failure() -> None:
    with patch(_PATCH_RESULT, return_value=(True, "oops", "")):
        assert add_to_playlist("Noël", [_ID1]) is None


def test_add_to_playlist_zero_added_is_not_failure() -> None:
    """All tracks already there → 0 (success), not None."""
    with (
        patch(_PATCH_RESULT, return_value=(True, "0\n", "")),
        patch("music_manager.services.apple.log_event") as mock_log,
    ):
        assert add_to_playlist("Noël", [_ID1]) == 0
    mock_log.assert_not_called()


def test_add_to_playlist_no_valid_ids_skips_applescript() -> None:
    with patch(_PATCH_RESULT) as mock_run:
        assert add_to_playlist("Noël", ["bad", ""]) == 0
    mock_run.assert_not_called()


@patch(_PATCH_RESULT, return_value=(True, "1", ""))
def test_add_to_playlist_escapes_name(mock_script) -> None:
    add_to_playlist('Rock "Classics"', _ID1)

    script = mock_script.call_args[0][0]
    assert 'Rock \\"Classics\\"' in script


@patch(_PATCH_RESULT, return_value=(True, "1", ""))
def test_add_to_playlist_sanitizes_control_chars(mock_script) -> None:
    """Security: a newline in a name must not reach `make new user playlist`."""
    add_to_playlist("Evil\nPLAYLIST:x\x1e\x1f\x00", _ID1)

    script = mock_script.call_args[0][0]
    assert "Evil PLAYLIST:x" in script
    for char in ("\x1e", "\x1f", "\x00"):
        assert char not in script


def test_sanitize_playlist_name() -> None:
    """Only control chars change (one space each): no trim, no collapse."""
    assert sanitize_playlist_name("  Rock\n\tMix\r ") == "  Rock  Mix  "
    assert sanitize_playlist_name("Rock  Mix ") == "Rock  Mix "
    assert sanitize_playlist_name("Été 東京 & co") == "Été 東京 & co"
    assert sanitize_playlist_name("") == ""


def test_name_based_helpers_sanitize_consistently(tmp_path) -> None:
    """get_playlist_tracks / rebuild_playlist / set_playlist_artwork share the rule."""
    from music_manager.services.apple import set_playlist_artwork  # noqa: PLC0415

    name = "My\nList  "
    expected = 'user playlist "My List  "'
    with patch(_PATCH_RESULT, return_value=(True, "", "")) as mock_run:
        get_playlist_tracks(name)
        rebuild_playlist(name, [_ID1])
        image = tmp_path / "c.jpg"
        image.write_bytes(b"x")
        set_playlist_artwork(name, str(image))
    for call in mock_run.call_args_list:
        assert expected in call[0][0]


# ── rebuild_playlist (atomic) ───────────────────────────────────────────────


def _ids_out(*ids: str) -> tuple[bool, str, str]:
    """Mocked result of the read-current-IDs script."""
    return (True, ",".join(ids), "")


def test_rebuild_playlist_by_pid_atomic_script() -> None:
    """New entries are appended BEFORE the old suffix is deleted, then counted."""
    with patch(_PATCH_RESULT, side_effect=[_ids_out(_ID3), (True, "OK:3", "")]) as mock_run:
        assert rebuild_playlist_by_pid(_PID1, [_ID1, _ID2, _ID3]) is True

    assert mock_run.call_count == 2
    script = mock_run.call_args[0][0]
    assert f'first user playlist whose persistent ID is "{_PID1}"' in script
    assert "delete every track" not in script
    assert script.index("duplicate t to p") < script.index("thru originalCount")
    assert "tracks (originalCount + 1) thru -1 of p" in script  # rollback path
    assert "with timeout of" in script
    assert 'if originalCount is not 1 then return "ERR:changed"' in script


def test_rebuild_playlist_only_rewrites_after_common_prefix() -> None:
    """[A,B,C] → [A,B,X]: A and B stay, only X is appended and C deleted."""
    with patch(
        _PATCH_RESULT, side_effect=[_ids_out(_ID1, _ID2, _ID3), (True, "OK:3", "")]
    ) as mock_run:
        assert rebuild_playlist_by_pid(_PID1, [_ID1, _ID2, "DDDDDDDDDDDDDDD4"]) is True
    script = mock_run.call_args[0][0]
    assert 'set idsToAdd to {"DDDDDDDDDDDDDDD4"}' in script
    assert "delete (tracks 3 thru originalCount of p)" in script


def test_rebuild_playlist_noop_when_identical() -> None:
    with patch(_PATCH_RESULT, side_effect=[_ids_out(_ID1, _ID2)]) as mock_run:
        assert rebuild_playlist_by_pid(_PID1, [_ID1, _ID2]) is True
    assert mock_run.call_count == 1


def test_rebuild_playlist_unreadable_touches_nothing() -> None:
    with patch(_PATCH_RESULT, side_effect=[(False, "", "boom")]) as mock_run:
        assert rebuild_playlist_by_pid(_PID1, [_ID1]) is False
    assert mock_run.call_count == 1


def test_rebuild_playlist_reports_failure() -> None:
    with patch(_PATCH_RESULT, side_effect=[_ids_out(_ID2), (True, "ERR:changed", "")]):
        assert rebuild_playlist_by_pid(_PID1, [_ID1]) is False
    with patch(_PATCH_RESULT, side_effect=[_ids_out(_ID2), (True, "OK:1", "")]):
        assert rebuild_playlist_by_pid(_PID1, [_ID1, _ID2]) is False  # count mismatch


def test_rebuild_playlist_logs_missing_tracks() -> None:
    """Wanted ids absent from library playlist 1 → rolled back in-script + logged."""
    with (
        patch(_PATCH_RESULT, side_effect=[_ids_out(_ID2), (True, f"ERR:missing:{_ID1}", "")]),
        patch("music_manager.services.apple.log_event") as mock_log,
    ):
        assert rebuild_playlist_by_pid(_PID1, [_ID1]) is False
    events = [call[0][0] for call in mock_log.call_args_list]
    assert "playlist_rebuild_missing_tracks" in events
    assert mock_log.call_args_list[events.index("playlist_rebuild_missing_tracks")].kwargs[
        "apple_ids"
    ] == [_ID1]


def test_rebuild_playlist_timeout_repairs_appended_tracks() -> None:
    """Timeout with originals intact + extras appended → extras deleted."""
    with patch(
        _PATCH_RESULT,
        side_effect=[
            _ids_out(_ID1, _ID2),  # before
            (False, "", "osascript timeout"),  # rebuild
            _ids_out(_ID1, _ID2, _ID3),  # after: originals + partial append
            (True, "REPAIRED", ""),
        ],
    ) as mock_run:
        assert rebuild_playlist_by_pid(_PID1, [_ID3, _ID1]) is False
    repair = mock_run.call_args[0][0]
    assert "delete (tracks 3 thru -1 of p)" in repair
    assert f'if headText is not "{_ID1},{_ID2}" then return "ERR:changed"' in repair
    assert 'if (count of tracks of p) is not 3 then return "ERR:changed"' in repair


def test_rebuild_playlist_timeout_but_finished_is_success() -> None:
    with patch(
        _PATCH_RESULT,
        side_effect=[_ids_out(_ID1), (False, "", "osascript timeout"), _ids_out(_ID2)],
    ) as mock_run:
        assert rebuild_playlist_by_pid(_PID1, [_ID2]) is True
    assert mock_run.call_count == 3


def test_rebuild_playlist_timeout_unknown_state_never_deletes() -> None:
    """Security: originals no longer intact → no repair delete is attempted."""
    with patch(
        _PATCH_RESULT,
        side_effect=[_ids_out(_ID1, _ID2), (False, "", "osascript timeout"), _ids_out(_ID3)],
    ) as mock_run:
        assert rebuild_playlist_by_pid(_PID1, [_ID3, _ID1]) is False
    assert mock_run.call_count == 3


def test_rebuild_playlist_timeout_scales_with_size() -> None:
    ids = [f"{index:016X}" for index in range(1000)]
    with patch(_PATCH_RESULT, side_effect=[_ids_out(), (True, "OK:1000", "")]) as mock_run:
        rebuild_playlist_by_pid(_PID1, ids)
    assert mock_run.call_args.kwargs["timeout"] >= 1000 * 0.5


def test_rebuild_playlist_keeps_in_playlist_duplicates() -> None:
    """Same id listed twice is re-added twice (ordered rewrite, no dedup)."""
    with patch(_PATCH_RESULT, side_effect=[_ids_out(), (True, "OK:2", "")]) as mock_run:
        assert rebuild_playlist_by_pid(_PID1, [_ID1, _ID1]) is True
    assert mock_run.call_args[0][0].count(f'"{_ID1}"') == 2


def test_rebuild_playlist_empty_or_invalid_no_call() -> None:
    """Security: empty list never clears a playlist."""
    with patch(_PATCH_RESULT) as mock_run:
        assert rebuild_playlist_by_pid(_PID1, []) is False
        assert rebuild_playlist_by_pid(_PID1, ["bad"]) is False
        assert rebuild_playlist_by_pid("bad", [_ID1]) is False
        assert rebuild_playlist("Name", []) is False
    mock_run.assert_not_called()


def test_rebuild_playlist_by_name() -> None:
    with patch(_PATCH_RESULT, side_effect=[_ids_out(), (True, "OK:1", "")]) as mock_run:
        assert rebuild_playlist('My "List"', [_ID1]) is True
    assert 'user playlist "My \\"List\\""' in mock_run.call_args[0][0]


# ── read_playlists / list_playlists_with_tracks ─────────────────────────────


def test_read_playlists_parses_records() -> None:
    output = _dump(
        (_PID1, "Rock Mix", "", [_ID1, _ID2]),
        (_PID2, "Workout", "Folder", [_ID3, _ID1, _ID3]),
    )
    with patch(_PATCH_RESULT, return_value=(True, output, "")) as mock_run:
        result = read_playlists()

    assert result == [
        PlaylistInfo(_PID1, "Rock Mix", "", [_ID1, _ID2]),
        PlaylistInfo(_PID2, "Workout", "Folder", [_ID3, _ID1, _ID3]),
    ]
    script = mock_run.call_args[0][0]
    assert "persistent ID of every track of p" in script
    assert "text item delimiters" in script
    # Folders (tracks = children's), Purchased, Genius… are excluded
    assert "special kind of p is none" in script
    # Empty playlist → -1728 caught, delimiters always restored
    assert "errNum is not -1728" in script


def test_read_playlists_failure_is_none() -> None:
    """Unreadable ≠ no playlists (destructive callers must abort)."""
    with patch(_PATCH_RESULT, return_value=(False, "", "boom")):
        assert read_playlists() is None


def test_read_playlists_empty_library() -> None:
    with patch(_PATCH_RESULT, return_value=(True, "", "")):
        assert read_playlists() == []


def test_read_playlists_newline_in_name_cannot_forge_entries() -> None:
    """Security: a name with newlines/"PLAYLIST:" is one playlist, not several."""
    name = f"Evil\nPLAYLIST:Fake|||\n{_ID3}"
    output = _dump((_PID1, name, "", [_ID1]))
    with patch(_PATCH_RESULT, return_value=(True, output, "")):
        result = read_playlists()

    assert result == [PlaylistInfo(_PID1, name, "", [_ID1])]


def test_read_playlists_trailing_empty_fields_stripped_by_osascript() -> None:
    """osascript output is .strip()ped → trailing US/RS of an empty playlist vanish."""
    output = _dump((_PID1, "A", "", [_ID1]), (_PID2, "Empty", "", [])).strip()
    with patch(_PATCH_RESULT, return_value=(True, output, "")):
        result = read_playlists()

    assert result == [
        PlaylistInfo(_PID1, "A", "", [_ID1]),
        PlaylistInfo(_PID2, "Empty", "", []),
    ]


def test_read_playlists_skips_invalid_pid_and_ids() -> None:
    output = _dump(("bad", "X", "", [_ID1]), (_PID1, "Y", "", [_ID1, "junk"]))
    with patch(_PATCH_RESULT, return_value=(True, output, "")):
        assert read_playlists() == [PlaylistInfo(_PID1, "Y", "", [_ID1])]


def test_read_playlists_cjk_and_same_names() -> None:
    output = _dump((_PID1, "東京", "", [_ID1]), (_PID2, "東京", "Dossier", [_ID2]))
    with patch(_PATCH_RESULT, return_value=(True, output, "")):
        result = read_playlists()
    assert result is not None
    assert [info.pid for info in result] == [_PID1, _PID2]


# ── list_playlists / get_playlist_tracks ────────────────────────────────────


def test_list_playlists_parses_output() -> None:
    output = f"Rock Mix{_US}15{_US}{_RS}Workout{_US}8{_US}{_RS}Chill{_US}22{_US}{_RS}"
    with patch(_PATCH_RESULT, return_value=(True, output, "")):
        result = list_playlists()

    assert result == [("Chill", 22), ("Rock Mix", 15), ("Workout", 8)]


def test_list_playlists_empty() -> None:
    with patch(_PATCH_RESULT, return_value=(False, "", "boom")):
        assert list_playlists() == []


def test_list_playlists_exclude_folder_and_newline_names() -> None:
    output = (
        f"Workout{_US}8{_US}{_RS}library{_US}20{_US}for me{_RS}"
        f"Evil\nFake{_US}3{_US}{_RS}Favorites{_US}5"
    )
    with patch(_PATCH_RESULT, return_value=(True, output, "")):
        names = [name for name, _count in list_playlists(exclude_folder="for me")]
    assert names == ["Evil\nFake", "Favorites", "Workout"]


def test_get_playlist_tracks_returns_ids() -> None:
    with patch(_PATCH_RESULT, return_value=(True, f"{_ID1},{_ID2},{_ID1}", "")) as mock_run:
        assert get_playlist_tracks("Test") == [_ID1, _ID2, _ID1]
    assert "persistent ID of every track of p" in mock_run.call_args[0][0]


def test_get_playlist_tracks_empty_playlist_error_caught() -> None:
    """B3: `every track` of an empty playlist raises -1728 → caught in-script."""
    with patch(_PATCH_RESULT, return_value=(True, "", "")) as mock_run:
        assert get_playlist_tracks("Empty") == []
    script = mock_run.call_args[0][0]
    assert "errNum is not -1728" in script
    assert script.count('text item delimiters to ""') == 2


def test_list_playlists_excludes_folders() -> None:
    from music_manager.services.apple import _PLAYLIST_LIST_SCRIPT  # noqa: PLC0415

    assert "special kind of p is none" in _PLAYLIST_LIST_SCRIPT


def test_get_playlist_tracks_failure_empty() -> None:
    with patch(_PATCH_RESULT, return_value=(False, "", "boom")):
        assert get_playlist_tracks("Test") == []


# ── open_url_over_music ─────────────────────────────────────────────────────


@patch(_PATCH)
def test_open_url_over_music_https_only(mock_run) -> None:
    for url in ("http://x.com", "file:///etc/passwd", "javascript:alert(1)", ""):
        open_url_over_music(url)
    mock_run.assert_not_called()
    open_url_over_music("https://www.deezer.com/album/1")
    mock_run.assert_called_once()


# ── import_file — diagnosability ─────────────────────────────────────────────


@patch(_PATCH_RESULT)
def test_import_file_reports_the_applescript_error(mock_run) -> None:
    """The AppleScript failure text must reach the caller.

    Regression: import_file() went through run_applescript(), which drops
    stderr. When Apple Music's media folder went missing, every import died
    with a bare "no ID returned" while Apple Music was in fact reporting
    "the required file could not be found" — the actual cause never made it
    to the log, and the app looked broken instead of Apple Music.
    """
    mock_run.return_value = (False, "", "Music got an error: file not found (-43)")

    with pytest.raises(RuntimeError) as exc:
        import_file("/tmp/song.m4a", exclude_ids=set())

    assert "file not found" in str(exc.value)
    assert "/tmp/song.m4a" in str(exc.value)


@patch(_PATCH_RESULT)
def test_import_file_reports_a_silent_refusal(mock_run) -> None:
    """Apple Music can succeed yet add nothing — say so explicitly.

    With a broken media folder the `add` command exits 0 and returns an
    empty result, so there is no stderr to quote. The message must still
    tell the user Apple Music refused the file rather than blaming an ID.
    """
    mock_run.return_value = (True, "", "")

    with pytest.raises(RuntimeError) as exc:
        import_file("/tmp/song.m4a", exclude_ids=set())

    message = str(exc.value)
    assert "/tmp/song.m4a" in message
    assert "refus" in message.lower() or "refused" in message.lower()


# ── get_favorited_ids / scan favorites ──────────────────────────────────────


def _lib_entry(apple_id: str) -> LibraryEntry:
    return LibraryEntry(apple_id=apple_id, title="T", artist="A", album="B")


def test_get_favorited_ids_parses_lines() -> None:
    with patch(_PATCH_RESULT, return_value=(True, "AAA1\nbbb2\n\n", "")) as mock_run:
        assert get_favorited_ids() == {"AAA1", "BBB2"}
    assert "favorited" in mock_run.call_args_list[0].args[0]


def test_get_favorited_ids_empty_library() -> None:
    with patch(_PATCH_RESULT, return_value=(True, "", "")):
        assert get_favorited_ids() == set()


def test_get_favorited_ids_falls_back_to_loved() -> None:
    results = [(False, "", "variable favorited not defined"), (True, "CCC3", "")]
    with patch(_PATCH_RESULT, side_effect=results) as mock_run:
        assert get_favorited_ids() == {"CCC3"}
    assert "loved" in mock_run.call_args_list[1].args[0]


def test_get_favorited_ids_returns_none_when_both_fail() -> None:
    """None ≠ empty set: callers must not treat a failure as 'nothing is liked'."""
    with patch(_PATCH_RESULT, return_value=(False, "", "boom")):
        assert get_favorited_ids() is None


def test_scan_applies_favorites() -> None:
    """Regression: ITLibMediaItem has no isLoved → loved was always False."""
    library = {"AAA1": _lib_entry("AAA1"), "BBB2": _lib_entry("BBB2")}
    with (
        patch("music_manager.services.apple._scan_itunes_library", return_value=library),
        patch("music_manager.services.apple.get_favorited_ids", return_value={"AAA1", "ZZZ9"}),
    ):
        result = Apple().scan()
    assert result["AAA1"].loved is True
    assert result["BBB2"].loved is False
    assert "ZZZ9" not in result


def test_scan_favorites_failure_keeps_scan() -> None:
    library = {"AAA1": _lib_entry("AAA1")}
    with (
        patch("music_manager.services.apple._scan_itunes_library", return_value=library),
        patch("music_manager.services.apple.get_favorited_ids", return_value=None),
    ):
        result = Apple().scan()
    assert result["AAA1"].loved is False


def test_favorites_script_handles_no_match() -> None:
    """Regression: 0 liked tracks → Music raises -1728 → get_favorited_ids returned None."""
    with patch(_PATCH_RESULT, return_value=(True, "", "")) as mock_run:
        get_favorited_ids()
    assert "on error number -1728" in mock_run.call_args_list[0].args[0]


# ── open_itunes_library ─────────────────────────────────────────────────────


def test_open_itunes_library_none_without_pyobjc() -> None:
    import sys  # noqa: PLC0415

    from music_manager.services.apple import open_itunes_library  # noqa: PLC0415

    with patch.dict(sys.modules, {"objc": None}):
        assert open_itunes_library() is None


def test_open_itunes_library_none_on_init_failure() -> None:
    from unittest.mock import MagicMock  # noqa: PLC0415

    from music_manager.services.apple import open_itunes_library  # noqa: PLC0415

    fake_objc = MagicMock()
    library_class = fake_objc.lookUpClass.return_value
    library_class.alloc.return_value.initWithAPIVersion_error_.return_value = None
    with patch.dict("sys.modules", {"objc": fake_objc}):
        assert open_itunes_library() is None
    fake_objc.loadBundle.side_effect = RuntimeError("no bundle")
    with patch.dict("sys.modules", {"objc": fake_objc}):
        assert open_itunes_library() is None


# ── Discovery playlist helpers (persistent IDs only) ───────────────────────

_FOLDER_ID = "AAAAAAAAAAAAAAAA"
_PL_ID = "BBBBBBBBBBBBBBBB"
_T1 = "1111111111111111"
_T2 = "2222222222222222"


def _ok(output: str = ""):
    return (True, output, "")


def test_list_user_playlists_parses_ids_parent_and_tracks() -> None:
    from music_manager.services.apple import UserPlaylist, list_user_playlists  # noqa: PLC0415

    output = _dump(
        (_PL_ID, "Découverte · Rock", "Folder", [_T1, _T2]),
        ("CCCCCCCCCCCCCCCC", "Mix ||| weird", "", []),
        ("not-an-id", "junk", "x", ["ZZZ"]),
    )
    with patch(_PATCH_RESULT, return_value=_ok(output)) as mock_run:
        result = list_user_playlists()
    assert result == [
        UserPlaylist(_PL_ID, "Découverte · Rock", "Folder", [_T1, _T2]),
        UserPlaylist("CCCCCCCCCCCCCCCC", "Mix ||| weird", "", []),
    ]
    mock_run.assert_called_once()  # one dump, shared with read_playlists
    assert mock_run.call_args.kwargs["timeout"] > 30


def test_list_user_playlists_failure_is_none() -> None:
    """None = Music didn't answer; [] = no playlist at all."""
    from music_manager.services.apple import list_user_playlists  # noqa: PLC0415

    with patch(_PATCH_RESULT, return_value=(False, "", "boom")):
        assert list_user_playlists() is None
    with patch(_PATCH_RESULT, return_value=_ok("")):
        assert list_user_playlists() == []


def test_list_user_playlists_skips_smart_special_and_folders() -> None:
    from music_manager.services.apple import list_user_playlists  # noqa: PLC0415

    with patch(_PATCH_RESULT, return_value=_ok("")) as mock_run:
        list_user_playlists()
    # Folders have a special kind ("folder"): excluded by the same test.
    assert "smart of p is false and special kind of p is none" in mock_run.call_args[0][0]


def test_list_user_playlists_newline_in_name_cannot_forge_entries() -> None:
    """Security: the old PLAYLIST:pid|||parent|||name format let a name forge entries."""
    from music_manager.services.apple import UserPlaylist, list_user_playlists  # noqa: PLC0415

    name = f"Evil\nPLAYLIST:{_T2}|||{_T2}|||Fake\n{_T2}"
    with patch(_PATCH_RESULT, return_value=_ok(_dump((_PL_ID, name, "", [_T1])))):
        result = list_user_playlists()
    assert result == [UserPlaylist(_PL_ID, name, "", [_T1])]


def test_user_playlist_named_exists() -> None:
    from music_manager.services.apple import user_playlist_named_exists  # noqa: PLC0415

    with patch(_PATCH_RESULT, return_value=_ok("true")) as mock_run:
        assert user_playlist_named_exists("Découverte") is True
    assert 'user playlists whose name is "Découverte"' in mock_run.call_args[0][0]
    with patch(_PATCH_RESULT, return_value=_ok("false")):
        assert user_playlist_named_exists("Découverte") is False
    # Unanswerable → None (callers must refuse to create, not assume "free").
    with patch(_PATCH_RESULT, return_value=(False, "", "x")):
        assert user_playlist_named_exists("Découverte") is None
    with patch(_PATCH_RESULT, return_value=_ok("garbage")):
        assert user_playlist_named_exists("Découverte") is None
    with patch(_PATCH_RESULT) as mock_run:
        assert user_playlist_named_exists(" \n ") is None
    mock_run.assert_not_called()


def test_create_user_playlist_sanitizes_and_validates() -> None:
    from music_manager.services.apple import create_user_playlist  # noqa: PLC0415

    with patch(_PATCH_RESULT, return_value=_ok(_PL_ID.lower())) as mock_run:
        assert create_user_playlist('Déc"ouverte\n& quit') == _PL_ID
    script = mock_run.call_args[0][0]
    assert "make new user playlist" in script
    assert "\n& quit" not in script and 'Déc\\"ouverte' in script
    with patch(_PATCH_RESULT, return_value=_ok("junk")):
        assert create_user_playlist("Découverte") is None
    with patch(_PATCH_RESULT, return_value=(False, "", "x")):
        assert create_user_playlist("Découverte") is None
    with patch(_PATCH_RESULT) as mock_run:
        assert create_user_playlist("") is None
    mock_run.assert_not_called()


def test_rebuild_playlist_by_id_adds_before_removing() -> None:
    """Never 'delete every track' then re-add: a crash halfway must not empty it."""
    from music_manager.services.apple import rebuild_playlist_by_id  # noqa: PLC0415

    with patch(_PATCH_RESULT, return_value=_ok("2")) as mock_run:
        assert rebuild_playlist_by_id(_PL_ID, [_T1, _T2.lower(), "bad"], {_T1, "junk"}) == 2
    script = mock_run.call_args[0][0]
    assert "delete every track" not in script
    assert script.index("duplicate") < script.index("delete t")
    assert f'first user playlist whose persistent ID is "{_PL_ID}"' in script
    assert "whose name" not in script  # targeted by persistent ID only
    assert "smart of p is true" in script and "special kind of p is not none" in script
    assert f'{{"{_T1}", "{_T2}"}}' in script  # validated + uppercased, junk dropped
    assert mock_run.call_args.kwargs["timeout"] >= 30 + 0.5 * 2


def test_rebuild_playlist_by_id_survives_empty_playlist() -> None:
    """Regression: a freshly created (empty) playlist raised -1728 → nothing added.

    Music answers "can't get persistent ID of every track" on an empty
    playlist instead of an empty list: the read must default to {}.
    """
    from music_manager.services.apple import rebuild_playlist_by_id  # noqa: PLC0415

    with patch(_PATCH_RESULT, return_value=_ok("2")) as mock_run:
        assert rebuild_playlist_by_id(_PL_ID, [_T1, _T2], set()) == 2
    script = mock_run.call_args[0][0]
    default = script.index("set existingIds to {}")
    guarded = script.index("try", default)
    read = script.index("set existingIds to persistent ID of every track of p")
    assert default < guarded < read
    assert script.index("end try", read) < script.index("repeat with targetId")


def test_rebuild_playlist_by_id_timeout_scales() -> None:
    from music_manager.services.apple import rebuild_playlist_by_id  # noqa: PLC0415

    ids = [f"{index:016X}" for index in range(200)]
    with patch(_PATCH_RESULT, return_value=_ok("200")) as mock_run:
        rebuild_playlist_by_id(_PL_ID, ids, set())
    # Regression: 0.5 s per track timed out on 20 adds (~2 s each, cold Music).
    assert mock_run.call_args.kwargs["timeout"] >= 30 + 200 * 3 + 10  # + process margin
    assert "with timeout of 30 seconds" in mock_run.call_args[0][0]


def test_rebuild_playlist_by_id_failure_is_logged() -> None:
    from music_manager.services.apple import rebuild_playlist_by_id  # noqa: PLC0415

    with (
        patch(_PATCH_RESULT, return_value=(False, "", "osascript timeout")),
        patch("music_manager.services.apple.log_event") as mock_log,
    ):
        assert rebuild_playlist_by_id(_PL_ID, [_T1], set()) is None
    assert mock_log.call_args[0][0] == "apple_playlist_rebuild_failed"


def test_rebuild_playlist_by_id_failures() -> None:
    from music_manager.services.apple import rebuild_playlist_by_id  # noqa: PLC0415

    with patch(_PATCH_RESULT, return_value=(False, "", "not a plain user playlist")):
        assert rebuild_playlist_by_id(_PL_ID, [_T1], set()) is None
    with patch(_PATCH_RESULT, return_value=_ok("garbage")):
        assert rebuild_playlist_by_id(_PL_ID, [_T1], set()) is None
    with patch(_PATCH_RESULT) as mock_run:
        assert rebuild_playlist_by_id("", [_T1], set()) is None
        assert rebuild_playlist_by_id("Découverte", [_T1], set()) is None
    mock_run.assert_not_called()


def test_rebuild_playlist_by_id_empty_list_empties() -> None:
    from music_manager.services.apple import rebuild_playlist_by_id  # noqa: PLC0415

    with patch(_PATCH_RESULT, return_value=_ok("0")) as mock_run:
        assert rebuild_playlist_by_id(_PL_ID, [], set()) == 0
    assert "set wantedIds to {}" in mock_run.call_args[0][0]


def test_track_location() -> None:
    from music_manager.services.apple import track_location  # noqa: PLC0415

    with patch(_PATCH_RESULT, return_value=_ok("/Music/Media/a.m4a\n")) as mock_run:
        assert track_location(_T1) == "/Music/Media/a.m4a"
    assert "POSIX path of (location of t)" in mock_run.call_args[0][0]
    with patch(_PATCH_RESULT, return_value=(False, "", "x")):
        assert track_location(_T1) is None
    with patch(_PATCH_RESULT) as mock_run:
        assert track_location('x" & quit') is None
    mock_run.assert_not_called()


def test_media_folder_path() -> None:
    from music_manager.services import apple  # noqa: PLC0415

    class _Url:
        def path(self):
            return "/Users/me/Music/Media"

    class _Lib:
        def mediaFolderLocation(self):  # noqa: N802
            return _Url()

    class _BrokenLib:
        def mediaFolderLocation(self):  # noqa: N802
            raise RuntimeError("no")

    with patch.object(apple, "open_itunes_library", return_value=_Lib()):
        assert apple.media_folder_path() == "/Users/me/Music/Media"
    with patch.object(apple, "open_itunes_library", return_value=_BrokenLib()):
        assert apple.media_folder_path() is None
    with patch.object(apple, "open_itunes_library", return_value=None):
        assert apple.media_folder_path() is None


# ── trash_file ──────────────────────────────────────────────────────────────


def test_trash_file_moves_file_inside_root(tmp_path) -> None:
    from music_manager.services import apple  # noqa: PLC0415

    root = tmp_path / "Media"
    (root / "Artist").mkdir(parents=True)
    target = root / "Artist" / "song.m4a"
    target.write_bytes(b"x")
    with patch.object(apple, "_trash_via_file_manager", return_value=True) as mock_trash:
        assert apple.trash_file(str(target), str(root)) is True
    mock_trash.assert_called_once()


def test_trash_file_refuses_outside_root_missing_dir_and_empty(tmp_path) -> None:
    from music_manager.services import apple  # noqa: PLC0415

    root = tmp_path / "Media"
    root.mkdir()
    outside = tmp_path / "Documents" / "thesis.m4a"
    outside.parent.mkdir()
    outside.write_bytes(b"x")
    sneaky = root / ".." / "Documents" / "thesis.m4a"
    link = root / "link.m4a"
    link.symlink_to(outside)
    prefix_trap = tmp_path / "Media2" / "x.m4a"
    prefix_trap.parent.mkdir()
    prefix_trap.write_bytes(b"x")
    with patch.object(apple, "_trash_via_file_manager") as mock_trash:
        assert apple.trash_file("", str(root)) is False
        assert apple.trash_file(str(outside), "") is False
        assert apple.trash_file(str(outside), str(root)) is False
        assert apple.trash_file(str(sneaky), str(root)) is False
        assert apple.trash_file(str(link), str(root)) is False  # symlink out of root
        assert apple.trash_file(str(prefix_trap), str(root)) is False
        assert apple.trash_file(str(root / "missing.m4a"), str(root)) is False
        assert apple.trash_file(str(root), str(tmp_path)) is False  # never a directory
    mock_trash.assert_not_called()
    assert outside.exists()


def test_trash_file_failure_is_false(tmp_path) -> None:
    from music_manager.services import apple  # noqa: PLC0415

    target = tmp_path / "song.m4a"
    target.write_bytes(b"x")
    with patch.object(apple, "_trash_via_file_manager", side_effect=RuntimeError("boom")):
        assert apple.trash_file(str(target), str(tmp_path)) is False
    assert target.exists()


# ── scan reads skipCount ────────────────────────────────────────────────────


def test_scan_itunes_library_reads_skip_count(monkeypatch) -> None:
    """skipCount feeds the discovery profile (skip penalty)."""
    from music_manager.services import apple  # noqa: PLC0415

    class _Obj:
        def __init__(self, **values):
            self._values = values

        def __getattr__(self, name):
            return lambda: self._values.get(name)

    item = _Obj(
        mediaKind=2,
        album=None,
        artist=None,
        location=None,
        persistentID=255,
        lastPlayedDate=None,
        addedDate=None,
        title="T",
        year=0,
        genre="Rock",
        trackNumber=0,
        albumDiscNumber=0,
        totalTime=1000,
        lyricsContentRating=0,
        hasArtworkAvailable=False,
        playCount=3,
        skipCount=5,
    )
    no_skip = _Obj(
        mediaKind=2,
        album=None,
        artist=None,
        location=None,
        persistentID=256,
        lastPlayedDate=None,
        addedDate=None,
        title="U",
        year=0,
        genre="",
        trackNumber=0,
        albumDiscNumber=0,
        totalTime=0,
        lyricsContentRating=0,
        hasArtworkAvailable=False,
        playCount=0,
        skipCount=None,
    )

    class _Library:
        def allMediaItems(self):  # noqa: N802
            return [item, no_skip]

    # conftest seals the ITLibrary loader: hand the scan a fake library.
    monkeypatch.setattr(apple, "open_itunes_library", _Library)
    # conftest seals the real scan; restore the genuine function for this test.
    monkeypatch.setattr(apple, "_scan_itunes_library", _REAL_SCAN)
    result = apple._scan_itunes_library(None)
    assert result["00000000000000FF"].skip_count == 5
    assert result["0000000000000100"].skip_count == 0


# ── Critic fixes: existence answers, favorites fallback, delete, trash links ──


def test_exist_checked_only_1728_means_gone() -> None:
    from music_manager.services.apple import apple_ids_exist_checked  # noqa: PLC0415

    with patch(_PATCH_RESULT, return_value=_ok(f"{_T1}\n")) as mock_run:
        assert apple_ids_exist_checked([_T1, _T2]) == (True, {_T1})
    script = mock_run.call_args[0][0]
    assert "on error number errNum" in script and "-1728" in script


def test_exist_checked_other_error_is_unanswered() -> None:
    """A -600 (Music busy) on one ID must not read as "that track is gone"."""
    from music_manager.services.apple import apple_ids_exist_checked  # noqa: PLC0415

    with patch(_PATCH_RESULT, return_value=_ok(f"{_T1}\nERROR:-600\n")):
        assert apple_ids_exist_checked([_T1, _T2]) == (False, set())
    with patch(_PATCH_RESULT, return_value=(False, "", "boom")):
        assert apple_ids_exist_checked([_T1]) == (False, set())


def test_favorites_fallback_only_on_unknown_property() -> None:
    from music_manager.services.apple import get_favorited_ids  # noqa: PLC0415

    answers = [
        (False, "", "execution error: -2753 The variable favorited is not defined."),
        _ok(f"{_T1}\n"),
    ]
    with patch(_PATCH_RESULT, side_effect=answers) as mock_run:
        assert get_favorited_ids() == {_T1}
    assert mock_run.call_count == 2
    with patch(
        _PATCH_RESULT,
        side_effect=[(False, "", "La variable favorited n’est pas définie."), _ok("")],
    ):
        assert get_favorited_ids() == set()


def test_favorites_other_error_is_none_without_fallback() -> None:
    """Music busy/timeout: `loved` would be stale on recent macOS → unknown, not a guess."""
    from music_manager.services.apple import get_favorited_ids  # noqa: PLC0415

    with patch(_PATCH_RESULT, return_value=(False, "", "timeout")) as mock_run:
        assert get_favorited_ids() is None
    assert mock_run.call_count == 1


def test_delete_tracks_compares_ids_as_strings() -> None:
    from music_manager.services.apple import delete_tracks  # noqa: PLC0415

    with patch(_PATCH_RESULT, return_value=_ok(_T1)) as mock_run:
        assert delete_tracks([_T1]) == 1
    assert "whose persistent ID is (targetId as string)" in mock_run.call_args[0][0]


def test_trash_file_refuses_symlink(tmp_path) -> None:
    from music_manager.services import apple  # noqa: PLC0415

    root = tmp_path / "Media"
    root.mkdir()
    target = root / "real.m4a"
    target.write_bytes(b"x")
    link = root / "link.m4a"
    link.symlink_to(target)
    with patch.object(apple, "_trash_via_file_manager", return_value=True) as mock_trash:
        assert apple.trash_file(str(link), str(root)) is False
    mock_trash.assert_not_called()


def test_last_scan_favorites_records_unknown(monkeypatch) -> None:
    from music_manager.services import apple  # noqa: PLC0415

    monkeypatch.setattr(apple, "_scan_itunes_library", lambda _cb: {})
    with patch.object(apple, "get_favorited_ids", return_value=None):
        apple._scan_with_favorites(None)
    assert apple.last_scan_favorites() is None
    with patch.object(apple, "get_favorited_ids", return_value={_T1}):
        apple._scan_with_favorites(None)
    assert apple.last_scan_favorites() == {_T1}


def test_rebuild_playlist_by_id_only_removes_managed_tracks() -> None:
    """A track the user dropped into "Découverte" by hand is never removed."""
    from music_manager.services.apple import rebuild_playlist_by_id  # noqa: PLC0415

    with patch(_PATCH_RESULT, return_value=_ok("3")) as mock_run:
        rebuild_playlist_by_id(_PL_ID, [_T1], {_T1, _T2, "junk"})
    script = mock_run.call_args[0][0]
    assert f'set managedIds to {{"{_T1}", "{_T2}"}}' in script
    assert "if managedIds contains tid and wantedIds does not contain tid then" in script


# ── import_file — timeout recovery (no duplicate on retry) ──────────────────


def _write_untagged_file(path) -> str:
    """Tiny file mutagen can't read: its name stands in for the title."""
    path.write_bytes(b"not really audio")
    return str(path)


@patch(_PATCH_RESULT)
def test_import_file_uses_a_long_timeout(mock_run) -> None:
    """Copying a big file into the media folder can exceed 30 s."""
    from music_manager.services import apple  # noqa: PLC0415

    mock_run.return_value = (True, _ID1, "")
    import_file("/tmp/song.m4a", exclude_ids=set())
    assert apple._IMPORT_TIMEOUT >= 120
    assert mock_run.call_args.kwargs["timeout"] >= 120
    assert f"with timeout of {apple._IMPORT_TIMEOUT} seconds" in mock_run.call_args[0][0]


@patch(_PATCH_RESULT)
def test_import_file_timeout_finds_the_track_music_added(mock_run, tmp_path) -> None:
    """Timeout but Music finished the import → its id, not a failure (no retry duplicate)."""
    path = _write_untagged_file(tmp_path / "Été d'or.m4a")
    mock_run.side_effect = [(False, "", "osascript timeout"), (True, f"{_ID2.lower()}\t201,0", "")]

    assert import_file(path, exclude_ids=set()) == _ID2
    lookup = mock_run.call_args_list[1][0][0]
    assert "date added > cutoff" in lookup
    assert "Été d'or" in lookup  # file name stands in for a missing title tag


@patch(_PATCH_RESULT)
def test_import_file_timeout_nothing_found_raises(mock_run, tmp_path) -> None:
    path = _write_untagged_file(tmp_path / "x.m4a")
    mock_run.side_effect = [(False, "", "osascript timeout"), (True, "", "")]
    with pytest.raises(RuntimeError, match="timeout"):
        import_file(path, exclude_ids=set())


@patch(_PATCH_RESULT)
def test_import_file_timeout_ambiguous_raises(mock_run, tmp_path) -> None:
    """Two fresh tracks with the same name → refuse to guess."""
    path = _write_untagged_file(tmp_path / "x.m4a")
    mock_run.side_effect = [
        (False, "", "osascript timeout"),
        (True, f"{_ID1}\t200\n{_ID2}\t200", ""),
    ]
    with pytest.raises(RuntimeError):
        import_file(path, exclude_ids=set())


@patch(_PATCH_RESULT)
def test_import_file_non_timeout_error_does_not_look_up(mock_run) -> None:
    mock_run.return_value = (False, "", "Music got an error: -43")
    with pytest.raises(RuntimeError):
        import_file("/tmp/song.m4a", exclude_ids=set())
    assert mock_run.call_count == 1


def test_find_imported_track_filters_by_duration(tmp_path) -> None:
    """A same-name track with another length is not ours."""
    from music_manager.services import apple  # noqa: PLC0415

    with (
        patch.object(apple, "_file_identity", return_value=("Song", "Band & Co", 200.0)),
        patch(
            _PATCH_RESULT, return_value=(True, f"{_ID1}\t320\n{_ID2}\t200.4\nbad\t1", "")
        ) as run,
    ):
        assert apple.find_imported_track(str(tmp_path / "a.m4a"), exclude_ids=set()) == _ID2
    assert 'artist is "Band & Co"' in run.call_args[0][0]


def test_find_imported_track_lookup_failure_is_none(tmp_path) -> None:
    from music_manager.services import apple  # noqa: PLC0415

    with (
        patch.object(apple, "_file_identity", return_value=("Song", "", 0.0)),
        patch(_PATCH_RESULT, return_value=(False, "", "boom")),
    ):
        assert apple.find_imported_track(str(tmp_path / "a.m4a"), exclude_ids=set()) is None


# ── set_favorited ────────────────────────────────────────────────────────────


@patch(_PATCH_RESULT)
def test_set_favorited_falls_back_to_loved(mock_run) -> None:
    from music_manager.services.apple import set_favorited  # noqa: PLC0415

    mock_run.side_effect = [(False, "", "-2753 not defined"), (True, "", "")]
    assert set_favorited(_ID1.lower()) is True
    assert "set loved of t to true" in mock_run.call_args[0][0]


@patch(_PATCH_RESULT, return_value=(False, "", "Music busy"))
def test_set_favorited_other_failure_is_false(mock_run) -> None:
    from music_manager.services.apple import set_favorited  # noqa: PLC0415

    assert set_favorited(_ID1) is False
    assert mock_run.call_count == 1


def test_set_favorited_refuses_invalid_id() -> None:
    from music_manager.services.apple import set_favorited  # noqa: PLC0415

    assert set_favorited('x" & do shell script "rm') is False


@patch(_PATCH_RESULT)
def test_import_file_timeout_never_returns_an_existing_track(mock_run, tmp_path) -> None:
    """Timeout + the only fresh same-name track is the swapped-out one → failure, not its id."""
    path = _write_untagged_file(tmp_path / "Été.m4a")
    mock_run.side_effect = [(False, "", "osascript timeout"), (True, f"{_ID1.lower()}\t200", "")]
    with pytest.raises(RuntimeError):
        import_file(path, exclude_ids={_ID1})


def test_find_imported_track_skips_excluded_ids(tmp_path) -> None:
    """Old id + store ids excluded → the one new track is unambiguous."""
    from music_manager.services import apple  # noqa: PLC0415

    with (
        patch.object(apple, "_file_identity", return_value=("Song", "", 200.0)),
        patch(_PATCH_RESULT, return_value=(True, f"{_ID1}\t200\n{_ID2}\t200", "")),
    ):
        assert (
            apple.find_imported_track(str(tmp_path / "a.m4a"), exclude_ids={_ID1.lower()}) == _ID2
        )
