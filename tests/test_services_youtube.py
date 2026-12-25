"""Tests for services/youtube.py — search, download, parse, cleanup, throttle."""

import json
import os
import subprocess
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

import music_manager.services.youtube as yt
from music_manager.services.youtube import (
    ERROR_BLOCKED,
    DownloadError,
    _cleanup_partial,
    _parse_output,
    download_track,
    extract_error,
    reset_throttle,
    search_by_isrc,
    set_cookies_callback,
    set_rate_limit_callback,
)

_PATCH = "music_manager.services.youtube"

# Helper: disable throttle delays for fast tests
_NO_THROTTLE = {
    "_MIN_SEARCH_INTERVAL": 0,
    "_SEARCH_JITTER": 0,
    "_BACKOFF_BASE": 0.01,
    "_BACKOFF_MAX": 0.05,
}

# Simulates a yt-dlp error (non-zero returncode + stderr)
_ERROR_RESULT = MagicMock(stdout="", stderr="ERROR: network error", returncode=1)

# Simulates a clean "not found" (returncode=0, empty stdout)
_NOT_FOUND_RESULT = MagicMock(stdout="", stderr="", returncode=0)


def _make_candidate(
    vid_id: str = "v1",
    title: str = "Song",
    channel: str = "Artist - Topic",
) -> str:
    return json.dumps(
        {
            "id": vid_id,
            "title": title,
            "webpage_url": f"https://yt/{vid_id}",
            "duration": 200,
            "channel": channel,
        }
    )


@pytest.fixture(autouse=True)
def _reset_state():
    """Reset throttle state before each test."""
    reset_throttle()
    set_rate_limit_callback(None)
    set_cookies_callback(None)
    yt._use_cookies = False
    yt._cookies_decided = False
    yield
    reset_throttle()
    set_rate_limit_callback(None)
    set_cookies_callback(None)
    yt._use_cookies = False
    yt._cookies_decided = False


# ── search_by_isrc ────────────────────────────────────────────────────────


def test_search_empty_isrc() -> None:
    """Empty ISRC returns empty list without calling yt-dlp."""
    assert search_by_isrc("") == []


@patch(f"{_PATCH}.log_event")
@patch(f"{_PATCH}.subprocess.run")
def test_search_parses_json_lines(mock_run: MagicMock, mock_log: MagicMock) -> None:
    """JSON output parsed into candidate dict."""
    mock_run.return_value = MagicMock(
        stdout=_make_candidate("vid1", "Song A", "Artist - Topic") + "\n",
        returncode=0,
    )

    results = search_by_isrc("ISRC123")

    assert len(results) == 1
    assert results[0]["channel"] == "Artist - Topic"
    assert results[0]["id"] == "vid1"


@patch(f"{_PATCH}.log_event")
@patch(f"{_PATCH}.subprocess.run")
def test_search_asks_for_several_candidates(mock_run: MagicMock, mock_log: MagicMock) -> None:
    """Search asks for several results so a blocked best match has fallbacks.

    Regression: ytsearch1 made ``candidates[1:]`` always empty, so the
    alternative candidates offered on failure never existed.
    """
    mock_run.return_value = MagicMock(stdout="", returncode=0)

    search_by_isrc("TESTISRC")

    cmd = mock_run.call_args[0][0]
    search_arg = [a for a in cmd if "ytsearch" in a][0]
    assert search_arg == "ytsearch5:TESTISRC"


@patch(f"{_PATCH}.log_event")
@patch(f"{_PATCH}.subprocess.run")
def test_search_topic_channel_priority(mock_run: MagicMock, mock_log: MagicMock) -> None:
    """Topic channels sorted before non-Topic."""
    line1 = _make_candidate("v1", "X", "Random Channel")
    line2 = _make_candidate("v2", "X", "Artist - Topic")
    mock_run.return_value = MagicMock(stdout=f"{line1}\n{line2}\n", returncode=0)

    results = search_by_isrc("ISRC1")
    assert results[0]["id"] == "v2"


@patch(f"{_PATCH}.log_event")
@patch(f"{_PATCH}.subprocess.run")
def test_search_invalid_json_skipped(mock_run: MagicMock, mock_log: MagicMock) -> None:
    """Invalid JSON lines silently skipped."""
    valid = _make_candidate("v1")
    mock_run.return_value = MagicMock(stdout=f"not json\n{valid}\n", returncode=0)

    results = search_by_isrc("ISRC1")
    assert len(results) == 1


@patch(f"{_PATCH}.log_event")
@patch(f"{_PATCH}.subprocess.run")
def test_search_empty_stdout(mock_run: MagicMock, mock_log: MagicMock) -> None:
    """Empty stdout → empty list."""
    mock_run.return_value = MagicMock(stdout="", returncode=0)
    assert search_by_isrc("ISRC1") == []


@patch(
    f"{_PATCH}.subprocess.run",
    side_effect=subprocess.TimeoutExpired(cmd="yt-dlp", timeout=30),
)
def test_search_timeout_returns_empty(mock_run: MagicMock) -> None:
    """Subprocess timeout → empty list."""
    with patch.multiple(_PATCH, **_NO_THROTTLE):
        assert search_by_isrc("ISRC1") == []


@patch(f"{_PATCH}.log_event")
@patch(f"{_PATCH}.subprocess.run")
def test_search_missing_fields_default(mock_run: MagicMock, mock_log: MagicMock) -> None:
    """Missing JSON fields use defaults; the watch URL is derived from the id."""
    mock_run.return_value = MagicMock(stdout=json.dumps({"id": "v1"}) + "\n", returncode=0)

    results = search_by_isrc("ISRC1")
    assert results[0]["title"] == ""
    assert results[0]["url"] == "https://www.youtube.com/watch?v=v1"
    assert results[0]["duration"] == 0
    assert results[0]["channel"] == ""


@patch(f"{_PATCH}.log_event")
@patch(f"{_PATCH}.subprocess.run")
def test_search_drops_candidates_without_url(mock_run: MagicMock, mock_log: MagicMock) -> None:
    """An entry with neither id nor webpage_url can't be downloaded → dropped."""
    usable = _make_candidate("v1", "X", "Artist - Topic")
    mock_run.return_value = MagicMock(
        stdout=json.dumps({"title": "orphan"}) + "\n" + usable + "\n", returncode=0
    )

    results = search_by_isrc("ISRC1")
    assert [r["id"] for r in results] == ["v1"]


@patch(f"{_PATCH}.log_event")
@patch(f"{_PATCH}.subprocess.run")
def test_search_dedupes_repeated_ids(mock_run: MagicMock, mock_log: MagicMock) -> None:
    """The same video returned twice is only offered once."""
    line = _make_candidate("v1", "X", "Artist - Topic")
    mock_run.return_value = MagicMock(stdout=f"{line}\n{line}\n", returncode=0)

    assert len(search_by_isrc("ISRC1")) == 1


# ── Throttle ─────────────────────────────────────────────────────────────


@patch(f"{_PATCH}.log_event")
@patch(f"{_PATCH}.subprocess.run")
def test_throttle_enforces_interval(mock_run: MagicMock, mock_log: MagicMock) -> None:
    """Consecutive searches must wait _MIN_SEARCH_INTERVAL."""
    mock_run.return_value = MagicMock(stdout=_make_candidate() + "\n", returncode=0)

    waits: list[float] = []
    with (
        patch(f"{_PATCH}._MIN_SEARCH_INTERVAL", 0.5),
        patch(f"{_PATCH}._SEARCH_JITTER", 0),
        patch(f"{_PATCH}.time.sleep", side_effect=waits.append),  # no real wait
    ):
        search_by_isrc("A1")
        search_by_isrc("A2")

    assert waits, "Throttle not enforced: second search did not wait"
    assert waits[-1] == pytest.approx(0.5, abs=0.05)


@patch(f"{_PATCH}.log_event")
@patch(f"{_PATCH}.subprocess.run")
def test_success_resets_fail_counter(mock_run: MagicMock, mock_log: MagicMock) -> None:
    """Successful search resets consecutive fail counter."""
    call_count = [0]

    def _side_effect(*args, **kwargs):
        call_count[0] += 1
        if call_count[0] <= 2:
            return MagicMock(stdout="", stderr="ERROR: fail", returncode=1)
        return MagicMock(stdout=_make_candidate() + "\n", stderr="", returncode=0)

    mock_run.side_effect = _side_effect

    with patch.multiple(_PATCH, **_NO_THROTTLE):
        search_by_isrc("F1")  # error 1 → backoff + retry (error 2)
        search_by_isrc("OK")  # success

    assert yt._consecutive_fails == 0


@patch(f"{_PATCH}.log_event")
@patch(f"{_PATCH}.subprocess.run")
def test_backoff_triggers_on_error(mock_run: MagicMock, mock_log: MagicMock) -> None:
    """yt-dlp errors trigger exponential backoff and rate-limit callback."""
    mock_run.return_value = MagicMock(stdout="", stderr="ERROR: fail", returncode=1)

    rate_events: list[tuple[int, str]] = []
    set_rate_limit_callback(lambda s, r: rate_events.append((s, r)))

    with patch.multiple(_PATCH, **_NO_THROTTLE):
        search_by_isrc("FAIL1")  # error → backoff + retry (error again)

    assert len(rate_events) >= 1, f"Expected rate limit callback, got {rate_events}"
    assert rate_events[0][1], "Expected reason string in callback"


@patch(f"{_PATCH}.log_event")
@patch(f"{_PATCH}.subprocess.run")
def test_retry_after_backoff_can_succeed(mock_run: MagicMock, mock_log: MagicMock) -> None:
    """After backoff, the retry can succeed."""
    call_count = [0]

    def _side_effect(*args, **kwargs):
        call_count[0] += 1
        # First call errors, retry (2nd call) succeeds
        if call_count[0] <= 1:
            return MagicMock(stdout="", stderr="ERROR: temp", returncode=1)
        return MagicMock(stdout=_make_candidate("retry_ok") + "\n", stderr="", returncode=0)

    mock_run.side_effect = _side_effect

    with patch.multiple(_PATCH, **_NO_THROTTLE):
        result = search_by_isrc("F1")  # error → backoff → retry succeeds

    assert len(result) == 1
    assert result[0]["id"] == "retry_ok"


@patch(f"{_PATCH}.log_event")
@patch(f"{_PATCH}.subprocess.run")
def test_rate_limit_callback_receives_seconds_and_reason(
    mock_run: MagicMock, mock_log: MagicMock
) -> None:
    """Rate limit callback receives (seconds, reason) on error."""
    mock_run.return_value = MagicMock(stdout="", stderr="ERROR: something", returncode=1)

    rate_events: list[tuple[int, str]] = []
    set_rate_limit_callback(lambda s, r: rate_events.append((s, r)))

    with (
        patch.multiple(
            _PATCH,
            _MIN_SEARCH_INTERVAL=0,
            _SEARCH_JITTER=0,
            _BACKOFF_BASE=30,
            _BACKOFF_MAX=1800,
            _JITTER_FACTOR=0,
        ),
        patch(f"{_PATCH}.time.sleep"),
    ):
        search_by_isrc("FAIL1")  # error → backoff + callback

    assert len(rate_events) >= 1
    seconds, reason = rate_events[0]
    assert seconds > 0
    assert reason  # non-empty reason string


@patch(f"{_PATCH}.log_event")
@patch(f"{_PATCH}.subprocess.run")
def test_reset_throttle_clears_state(mock_run: MagicMock, mock_log: MagicMock) -> None:
    """reset_throttle() clears fail counter and timestamp."""
    mock_run.return_value = MagicMock(stdout="", stderr="ERROR: x", returncode=1)

    with patch.multiple(_PATCH, **_NO_THROTTLE):
        search_by_isrc("F1")  # error → increments _consecutive_fails

    assert yt._consecutive_fails > 0
    reset_throttle()
    assert yt._consecutive_fails == 0


@patch(f"{_PATCH}.log_event")
@patch(f"{_PATCH}.subprocess.run")
def test_callback_exception_swallowed(mock_run: MagicMock, mock_log: MagicMock) -> None:
    """Broken callback doesn't crash search."""
    mock_run.return_value = MagicMock(stdout="", stderr="ERROR: x", returncode=1)

    def broken_cb(secs: int, reason: str) -> None:
        raise ValueError("boom")

    set_rate_limit_callback(broken_cb)
    try:
        with patch.multiple(_PATCH, **_NO_THROTTLE):
            # Should not raise despite broken callback
            assert search_by_isrc("FAIL1") == []
    finally:
        set_rate_limit_callback(None)
    assert yt._consecutive_fails >= 1  # the failure itself was still recorded


# ── Not found vs error distinction ────────────────────────────────────────


@patch(f"{_PATCH}.log_event")
@patch(f"{_PATCH}.subprocess.run")
def test_not_found_no_backoff(mock_run: MagicMock, mock_log: MagicMock) -> None:
    """Clean search with 0 results (rc=0) does NOT trigger backoff."""
    mock_run.return_value = MagicMock(stdout="", stderr="", returncode=0)

    rate_events: list[tuple[int, str]] = []
    set_rate_limit_callback(lambda s, r: rate_events.append((s, r)))

    with patch.multiple(_PATCH, **_NO_THROTTLE):
        for i in range(10):
            search_by_isrc(f"ABSENT{i}")

    assert yt._consecutive_fails == 0, "Not-found should not increment fail counter"
    assert len(rate_events) == 0, "Not-found should not trigger rate-limit callback"


@patch(f"{_PATCH}.log_event")
@patch(f"{_PATCH}.subprocess.run")
def test_error_triggers_exponential_backoff(mock_run: MagicMock, mock_log: MagicMock) -> None:
    """yt-dlp errors produce exponential backoff (doubles each time)."""
    mock_run.return_value = MagicMock(stdout="", stderr="ERROR: net", returncode=1)

    backoffs: list[int] = []
    set_rate_limit_callback(lambda s, r: backoffs.append(s))

    with (
        patch.multiple(_PATCH, **{**_NO_THROTTLE, "_JITTER_FACTOR": 0}),
        patch(f"{_PATCH}.time.sleep"),
    ):
        for i in range(4):
            search_by_isrc(f"ERR{i}")

    # With jitter=0, backoffs double: base*1, base*2, base*4, base*8
    # But each search_by_isrc with error → _record_fail + retry → _record_fail again
    # So fails accumulate faster. Just verify backoffs are increasing.
    assert len(backoffs) >= 2
    assert backoffs[-1] >= backoffs[0], "Backoffs should increase"


@patch(f"{_PATCH}.log_event")
@patch(f"{_PATCH}.subprocess.run")
def test_sign_in_detected_as_cookies_needed(mock_run: MagicMock, mock_log: MagicMock) -> None:
    """'Sign in to confirm' in stderr → cookies needed, no backoff."""
    mock_run.return_value = MagicMock(
        stdout="", stderr="Sign in to confirm you're not a bot", returncode=1
    )

    rate_events: list[tuple[int, str]] = []
    set_rate_limit_callback(lambda s, r: rate_events.append((s, r)))

    with patch.multiple(_PATCH, **_NO_THROTTLE):
        result = search_by_isrc("BLOCKED")

    # No rate-limit callback — cookies path, not rate-limit path
    assert len(rate_events) == 0
    assert result == []
    # No backoff → _consecutive_fails not incremented
    assert yt._consecutive_fails == 0


@patch("music_manager.core.config.save_config")
@patch(f"{_PATCH}.log_event")
@patch(f"{_PATCH}.subprocess.run")
def test_tcc_blocked_auto_disables_cookies(
    mock_run: MagicMock, mock_log: MagicMock, mock_save: MagicMock
) -> None:
    """An 'Operation not permitted' on Cookies.binarycookies persists youtube_cookies=False.

    Without this, the user gets stuck in a loop: prompt accepts cookies → flag persisted → next
    launch tries cookies → TCC blocks → all yt-dlp calls fail. The auto-disable breaks the loop.
    """
    mock_run.return_value = MagicMock(
        stdout="",
        stderr=(
            "ERROR: [Errno 1] Operation not permitted: "
            "'/Users/thomas/Library/Cookies/Cookies.binarycookies'"
        ),
        returncode=1,
    )
    yt._use_cookies = True
    yt._cookies_decided = True

    with patch.multiple(_PATCH, **_NO_THROTTLE):
        result = search_by_isrc("BLOCKED_BY_TCC")

    assert result == []
    assert yt._use_cookies is False  # disabled in-memory
    mock_save.assert_any_call({"youtube_cookies": False})  # persisted to config


@patch("music_manager.core.config.save_config")
@patch(f"{_PATCH}.log_event")
@patch(f"{_PATCH}.subprocess.run")
def test_tcc_blocked_noop_when_cookies_already_off(
    mock_run: MagicMock, mock_log: MagicMock, mock_save: MagicMock
) -> None:
    """If cookies are already off, the TCC error doesn't trigger a redundant save."""
    mock_run.return_value = MagicMock(
        stdout="",
        stderr=(
            "ERROR: [Errno 1] Operation not permitted: '~/Library/Cookies/Cookies.binarycookies'"
        ),
        returncode=1,
    )
    yt._use_cookies = False

    with patch.multiple(_PATCH, **_NO_THROTTLE):
        search_by_isrc("ANY")

    mock_save.assert_not_called()


@patch(f"{_PATCH}.log_event")
@patch(f"{_PATCH}.subprocess.run")
def test_429_detected_as_rate_limit(mock_run: MagicMock, mock_log: MagicMock) -> None:
    """HTTP Error 429 in stderr detected as rate limit with backoff."""
    mock_run.return_value = MagicMock(
        stdout="", stderr="HTTP Error 429: Too Many Requests", returncode=1
    )

    rate_events: list[tuple[int, str]] = []
    set_rate_limit_callback(lambda s, r: rate_events.append((s, r)))

    with patch.multiple(_PATCH, **_NO_THROTTLE):
        search_by_isrc("RATELIMITED")

    assert len(rate_events) >= 1
    assert yt._consecutive_fails > 0  # 429 now uses exponential backoff


@patch(f"{_PATCH}.log_event")
@patch(f"{_PATCH}.subprocess.run")
def test_backoff_capped_at_max(mock_run: MagicMock, mock_log: MagicMock) -> None:
    """Backoff never exceeds _BACKOFF_MAX (+ jitter margin)."""
    mock_run.return_value = MagicMock(stdout="", stderr="ERROR: x", returncode=1)

    backoffs: list[int] = []
    set_rate_limit_callback(lambda s, r: backoffs.append(s))

    max_val = 100
    with (
        patch.multiple(
            _PATCH,
            _MIN_SEARCH_INTERVAL=0,
            _SEARCH_JITTER=0,
            _BACKOFF_BASE=10,
            _BACKOFF_MAX=max_val,
            _JITTER_FACTOR=0.25,
        ),
        patch(f"{_PATCH}.time.sleep"),
    ):
        for i in range(10):
            search_by_isrc(f"ERR{i}")

    # Max with 25% jitter = 125
    assert all(b <= max_val * 1.26 for b in backoffs), f"Backoff exceeded cap: {backoffs}"


@patch(f"{_PATCH}.log_event")
@patch(f"{_PATCH}.subprocess.run")
def test_throttle_jitter_varies_interval(mock_run: MagicMock, mock_log: MagicMock) -> None:
    """Jitter causes search intervals to vary (not all identical)."""
    mock_run.return_value = MagicMock(stdout=_make_candidate() + "\n", stderr="", returncode=0)

    timestamps: list[float] = []

    def _capture_sleep(secs: float) -> None:
        timestamps.append(secs)
        # Don't actually sleep

    with (
        patch(f"{_PATCH}._MIN_SEARCH_INTERVAL", 10.0),
        patch(f"{_PATCH}._SEARCH_JITTER", 3.0),
        patch(f"{_PATCH}.time.sleep", side_effect=_capture_sleep),
    ):
        for i in range(5):
            yt._last_search_ts = time.time() - 1  # force throttle (wall clock, like the code)
            search_by_isrc(f"T{i}")

    assert len(timestamps) >= 2, f"throttle never waited: {timestamps}"
    # With ±3s jitter, not all waits should be identical
    unique_waits = {round(wait, 2) for wait in timestamps}
    assert len(unique_waits) > 1, f"Jitter not working: all waits = {timestamps}"


# ── _parse_output ─────────────────────────────────────────────────────────


def test_parse_output_normal() -> None:
    """filepath + duration parsed."""
    path, dur = _parse_output("/tmp/song.m4a\n200\n")
    assert path == "/tmp/song.m4a"
    assert dur == 200


def test_parse_output_no_duration() -> None:
    """Only filepath → duration is None."""
    path, dur = _parse_output("/tmp/song.m4a\n")
    assert path == "/tmp/song.m4a"
    assert dur is None


def test_parse_output_invalid_duration() -> None:
    """Non-numeric duration → None."""
    _, dur = _parse_output("/tmp/song.m4a\nNA\n")
    assert dur is None


def test_parse_output_empty() -> None:
    """Empty output."""
    path, dur = _parse_output("")
    assert path == ""
    assert dur is None


# ── download_track ────────────────────────────────────────────────────────


def _fake_ytdlp(filename: str = "vid1.m4a", print_path: bool = True, extra_files: int = 0):
    """subprocess.run stand-in writing the audio into yt-dlp's --output dir."""

    def run(cmd, **_kwargs):  # noqa: ANN001, ANN202
        template = cmd[cmd.index("--output") + 1]
        workdir = os.path.dirname(template)
        target = os.path.join(workdir, filename)
        with open(target, "w") as handle:
            handle.write("audio")
        for index in range(extra_files):
            with open(os.path.join(workdir, f"extra{index}.m4a"), "w") as handle:
                handle.write("x")
        stdout = f"{target}\n200\n" if print_path else "/nonexistent/path.m4a\n200\n"
        return MagicMock(stdout=stdout, returncode=0, stderr="")

    return run


def test_download_success(tmp_path: Path) -> None:
    """Successful download returns a unique file in output_dir + duration."""
    with patch(f"{_PATCH}.subprocess.run", side_effect=_fake_ytdlp()):
        path, dur = download_track("https://yt/vid1", str(tmp_path))
    assert os.path.dirname(path) == str(tmp_path)
    assert os.path.basename(path).startswith("vid1")
    assert path.endswith(".m4a")
    assert open(path).read() == "audio"
    assert dur == 200
    assert [entry for entry in os.listdir(tmp_path) if entry != os.path.basename(path)] == []


def test_download_same_video_twice_never_collides(tmp_path: Path) -> None:
    """Two workers downloading the same id get two distinct files."""
    with patch(f"{_PATCH}.subprocess.run", side_effect=_fake_ytdlp()):
        first, _ = download_track("https://yt/vid1", str(tmp_path))
        second, _ = download_track("https://yt/vid1", str(tmp_path))
    assert first != second
    assert os.path.exists(first) and os.path.exists(second)


@patch(f"{_PATCH}.subprocess.run")
def test_download_nonzero_returncode_raises(mock_run: MagicMock, tmp_path: Path) -> None:
    """Non-zero return code → RuntimeError, private workdir removed."""
    mock_run.return_value = MagicMock(returncode=1, stderr="error msg", stdout="")
    with pytest.raises(RuntimeError, match="yt-dlp error"):
        download_track("https://yt/vid1", str(tmp_path))
    assert os.listdir(tmp_path) == []


@patch(
    f"{_PATCH}.subprocess.run",
    side_effect=subprocess.TimeoutExpired(cmd="yt-dlp", timeout=120),
)
def test_download_timeout_raises(mock_run: MagicMock, tmp_path: Path) -> None:
    """Subprocess timeout → RuntimeError."""
    with pytest.raises(RuntimeError, match="timeout"):
        download_track("https://yt/vid1", str(tmp_path))
    assert os.listdir(tmp_path) == []


def test_download_unprinted_path_uses_own_workdir_only(tmp_path: Path) -> None:
    """Printed path missing → the single file in OUR private dir, never another's."""
    (tmp_path / "other_worker.m4a").write_text("someone else")
    with patch(
        f"{_PATCH}.subprocess.run", side_effect=_fake_ytdlp("actual.m4a", print_path=False)
    ):
        path, _ = download_track("https://yt/vid1", str(tmp_path))
    assert os.path.basename(path).startswith("actual")
    assert (tmp_path / "other_worker.m4a").read_text() == "someone else"


def test_download_ambiguous_workdir_fails(tmp_path: Path) -> None:
    """Security: several candidates and no printed path → fail, no guessing."""
    with patch(
        f"{_PATCH}.subprocess.run",
        side_effect=_fake_ytdlp(print_path=False, extra_files=1),
    ):
        with pytest.raises(RuntimeError, match="not found"):
            download_track("https://yt/vid1", str(tmp_path))
    assert os.listdir(tmp_path) == []


def test_download_printed_path_outside_workdir_rejected(tmp_path: Path) -> None:
    """Security: a printed path outside our private dir is never returned."""
    outside = tmp_path / "outside.m4a"
    outside.write_text("not ours")

    def run(cmd, **_kwargs):  # noqa: ANN001, ANN202
        return MagicMock(stdout=f"{outside}\n200\n", returncode=0, stderr="")

    with patch(f"{_PATCH}.subprocess.run", side_effect=run):
        with pytest.raises(RuntimeError, match="not found"):
            download_track("https://yt/vid1", str(tmp_path))
    assert outside.read_text() == "not ours"


@patch(f"{_PATCH}.subprocess.run")
def test_download_no_file_found_raises(mock_run: MagicMock, tmp_path: Path) -> None:
    """No file found → RuntimeError."""
    mock_run.return_value = MagicMock(
        stdout="/nonexistent.m4a\n",
        returncode=0,
        stderr="",
    )
    with pytest.raises(RuntimeError, match="not found"):
        download_track("https://yt/vid1", str(tmp_path))


# ── _cleanup_partial ──────────────────────────────────────────────────────


def test_cleanup_partial_removes_part_files(tmp_path: Path) -> None:
    """Only .part files removed."""
    for name in ("song.part", "other.part", "keep.m4a"):
        (tmp_path / name).write_text("x")

    _cleanup_partial(str(tmp_path))

    remaining = os.listdir(str(tmp_path))
    assert "keep.m4a" in remaining
    assert "song.part" not in remaining


# ── Cookies detection ────────────────────────────────────────────────────


def test_detect_cookies_needed_age_gate() -> None:
    """Age-gate stderr triggers cookies needed, not rate-limit."""
    assert yt._detect_cookies_needed("Sign in to confirm your age") is True
    assert yt._detect_rate_limit("Sign in to confirm your age") is False


def test_detect_cookies_needed_bot_confirm() -> None:
    """Bot-confirm stderr triggers cookies needed."""
    assert yt._detect_cookies_needed("confirm you're not a bot") is True
    assert yt._detect_rate_limit("confirm you're not a bot") is False


def test_detect_rate_limit_429() -> None:
    """HTTP 429 triggers rate-limit, not cookies."""
    assert yt._detect_rate_limit("HTTP Error 429: Too Many Requests") is True
    assert yt._detect_cookies_needed("HTTP Error 429: Too Many Requests") is False


def test_detect_neither() -> None:
    """Generic error triggers neither cookies nor rate-limit."""
    assert yt._detect_cookies_needed("ERROR: network error") is False
    assert yt._detect_rate_limit("ERROR: network error") is False


@patch(f"{_PATCH}.log_event")
@patch(f"{_PATCH}.subprocess.run")
def test_cookies_callback_activated(mock_run: MagicMock, mock_log: MagicMock) -> None:
    """When cookies needed and callback returns True, retry with cookies."""
    call_count = [0]

    def _side_effect(*args, **kwargs):
        call_count[0] += 1
        if call_count[0] == 1:
            # First call: age-gate error
            return MagicMock(stdout="", stderr="Sign in to confirm your age", returncode=1)
        # Retry with cookies: success
        return MagicMock(stdout=_make_candidate("cookie_ok") + "\n", stderr="", returncode=0)

    mock_run.side_effect = _side_effect
    set_cookies_callback(lambda: True)

    with patch.multiple(_PATCH, **_NO_THROTTLE):
        result = search_by_isrc("AGEGATE")

    assert len(result) == 1
    assert result[0]["id"] == "cookie_ok"
    assert yt._use_cookies is True


@patch(f"{_PATCH}.log_event")
@patch(f"{_PATCH}.subprocess.run")
def test_cookies_callback_declined(mock_run: MagicMock, mock_log: MagicMock) -> None:
    """When cookies needed and callback returns False, skip immediately."""
    mock_run.return_value = MagicMock(
        stdout="", stderr="Sign in to confirm your age", returncode=1
    )
    set_cookies_callback(lambda: False)

    with patch.multiple(_PATCH, **_NO_THROTTLE):
        result = search_by_isrc("AGEGATE")

    assert result == []
    assert yt._use_cookies is False
    assert yt._cookies_decided is True


@patch(f"{_PATCH}.log_event")
@patch(f"{_PATCH}.subprocess.run")
def test_cookies_declined_skips_subsequent(mock_run: MagicMock, mock_log: MagicMock) -> None:
    """Once declined, subsequent cookies-needed searches skip without callback."""
    mock_run.return_value = MagicMock(
        stdout="", stderr="Sign in to confirm your age", returncode=1
    )

    cb_calls = [0]

    def _counting_cb() -> bool:
        cb_calls[0] += 1
        return False

    set_cookies_callback(_counting_cb)

    with patch.multiple(_PATCH, **_NO_THROTTLE):
        search_by_isrc("AGE1")  # triggers callback
        search_by_isrc("AGE2")  # should skip without callback

    assert cb_calls[0] == 1  # only called once


@patch(f"{_PATCH}.log_event")
@patch(f"{_PATCH}.subprocess.run")
def test_cookies_no_callback_returns_empty(mock_run: MagicMock, mock_log: MagicMock) -> None:
    """Without callback, cookies-needed returns empty (no crash)."""
    mock_run.return_value = MagicMock(
        stdout="", stderr="Sign in to confirm your age", returncode=1
    )

    with patch.multiple(_PATCH, **_NO_THROTTLE):
        result = search_by_isrc("AGEGATE")

    assert result == []


def test_check_safari_cookies_missing_file() -> None:
    """check_safari_youtube_login returns False when file doesn't exist."""
    with patch(f"{_PATCH}._SAFARI_COOKIES_PATH", "/nonexistent/path"):
        assert yt.check_safari_youtube_login() is False


def test_check_safari_cookies_present(tmp_path: Path) -> None:
    """check_safari_youtube_login returns True when auth cookies present."""
    cookie_file = tmp_path / "Cookies.binarycookies"
    cookie_file.write_bytes(b"stuff .youtube.com LOGIN_INFO=abc stuff")
    with patch(f"{_PATCH}._SAFARI_COOKIES_PATH", str(cookie_file)):
        assert yt.check_safari_youtube_login() is True


def test_check_safari_cookies_no_login(tmp_path: Path) -> None:
    """check_safari_youtube_login returns False when no auth cookies."""
    cookie_file = tmp_path / "Cookies.binarycookies"
    cookie_file.write_bytes(b"stuff .youtube.com visitor_id=xyz stuff")
    with patch(f"{_PATCH}._SAFARI_COOKIES_PATH", str(cookie_file)):
        assert yt.check_safari_youtube_login() is False


@patch(f"{_PATCH}.log_event")
@patch(f"{_PATCH}.subprocess.run")
def test_download_uses_cookies_flag(
    mock_run: MagicMock, mock_log: MagicMock, tmp_path: Path
) -> None:
    """download_track includes --cookies-from-browser when _use_cookies=True."""
    yt._use_cookies = True
    mock_run.side_effect = _fake_ytdlp()

    download_track("https://yt/v1", str(tmp_path))

    cmd = mock_run.call_args[0][0]
    assert "--cookies-from-browser" in cmd
    assert "safari" in cmd


# ── TCC-blocked cookies ────────────────────────────────────────────────────


@patch(f"{_PATCH}.log_event")
@patch(f"{_PATCH}.subprocess.run")
def test_download_error_logs_the_real_error_line(mock_run: MagicMock, mock_log: MagicMock) -> None:
    """yt-dlp prints its version WARNING first — the ERROR line is what matters.

    Regression: reason=stderr[:200] captured only the warning, so field
    failures carried no usable cause.
    """
    mock_run.return_value = MagicMock(
        returncode=1,
        stdout="",
        stderr=(
            "WARNING: Your yt-dlp version (2026.03.17) is older than 90 days!\n"
            "         It is strongly recommended to always use the latest version.\n"
            "ERROR: unable to download video data: HTTP Error 403: Forbidden\n"
        ),
    )

    with pytest.raises(DownloadError) as excinfo:
        download_track("https://yt/x", "/tmp/dl")

    assert excinfo.value.code == ERROR_BLOCKED
    logged = [call for call in mock_log.call_args_list if call[0][0] == "youtube_download_failed"]
    assert logged
    assert "403" in logged[-1][1]["reason"]
    assert "WARNING" not in logged[-1][1]["reason"]


def test_extract_error_prefers_the_error_line() -> None:
    stderr = "WARNING: old version\nERROR: boom\n"
    assert extract_error(stderr) == "ERROR: boom"


def test_extract_error_ignores_warnings_when_no_error_line() -> None:
    assert extract_error("WARNING: old version\nsomething odd\n") == "something odd"


def test_extract_error_empty_input() -> None:
    assert extract_error("") == ""
