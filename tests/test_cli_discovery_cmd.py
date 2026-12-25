"""Tests for cli/discovery_cmd.py — locks, run_id, detach, cancel, dry run."""

import json
import os
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from music_manager.cli import discovery_cmd, dispatch
from music_manager.cli.lock import acquire_lock, is_locked, release_lock
from music_manager.core.config import Paths
from music_manager.pipeline.discovery import DiscoveryPlan, RefreshOutcome

_REFRESH = "music_manager.pipeline.discovery.refresh"


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Paths:
    data_root = tmp_path / "music"
    (data_root / ".data").mkdir(parents=True)
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    monkeypatch.setattr("music_manager.core.config.CONFIG_DIR", str(config_dir))
    monkeypatch.setattr(
        "music_manager.cli.discovery_cmd.load_config", lambda: {"data_root": str(data_root)}
    )
    return Paths(str(data_root))


def _outcome(summary: dict | None) -> RefreshOutcome:
    plan = DiscoveryPlan(playlist_id="", eligible_genres=["Rock"])
    return RefreshOutcome(plan=plan, summary=summary)


def _common_patches(refresh_side_effect=None, refresh_value=None):
    scan = MagicMock()
    scan.return_value.scan.return_value = {}
    return [
        patch("music_manager.services.apple.Apple", scan),
        patch("music_manager.services.resolver.configure"),
        patch("music_manager.cli.discovery_cmd.init_logger"),
        patch("music_manager.cli.discovery_cmd.configure_youtube"),
        patch(
            "music_manager.cli.discovery_cmd.check_yt_dlp_fresh",
            return_value=("2020.01.01", 999, True),
        ),
        patch("music_manager.pipeline.importer.cleanup_covers"),
        patch(_REFRESH, side_effect=refresh_side_effect, return_value=refresh_value),
    ]


def _run(args: list[str], **kwargs):
    patches = _common_patches(**kwargs)
    mocks = [patcher.start() for patcher in patches]
    try:
        code = discovery_cmd.main(args)
    finally:
        for patcher in patches:
            patcher.stop()
    return code, mocks


def test_registered_in_dispatcher() -> None:
    with patch("music_manager.cli.discovery_cmd.main", return_value=0) as mock_main:
        assert dispatch(["discovery-refresh", "--dry-run"]) == 0
    mock_main.assert_called_once_with(["--dry-run"])


def test_run_writes_done_status_with_kind_run_id_and_stale_warning(env: Paths) -> None:
    code, _mocks = _run(["--run-id", "r1"], refresh_value=_outcome({"imported": 2}))
    assert code == discovery_cmd.EXIT_OK
    status = json.loads(Path(env.widget_status_path).read_text())
    assert status["status"] == "done"
    assert status["kind"] == "discovery"
    assert status["run_id"] == "r1"
    assert status["summary"] == {"imported": 2}
    assert status["yt_dlp_stale"] is True and status["yt_dlp_update_cmd"]
    assert status["worker_pid"] == os.getpid()
    assert not is_locked(env.widget_lock_path)


def test_ui_lock_blocks(env: Paths, capsys) -> None:
    acquire_lock(env.ui_lock_path)
    try:
        code, mocks = _run(["--run-id", "x"])
    finally:
        release_lock(env.ui_lock_path)
    assert code == discovery_cmd.EXIT_USAGE
    out = json.loads(capsys.readouterr().out)
    assert out == {"status": "blocked", "reason": "ui_running", "run_id": "x"}
    mocks[-1].assert_not_called()


def test_widget_busy_does_not_clobber_running_status(env: Paths) -> None:
    Path(env.widget_status_path).parent.mkdir(parents=True, exist_ok=True)
    Path(env.widget_status_path).write_text(json.dumps({"status": "running", "run_id": "live"}))
    acquire_lock(env.widget_lock_path)
    try:
        code, _mocks = _run([])
    finally:
        release_lock(env.widget_lock_path)
    assert code == discovery_cmd.EXIT_BUSY
    assert json.loads(Path(env.widget_status_path).read_text())["run_id"] == "live"


def test_crash_writes_error_status(env: Paths) -> None:
    with pytest.raises(RuntimeError):
        _run(["--run-id", "boom"], refresh_side_effect=RuntimeError("Failed to initialize"))
    status = json.loads(Path(env.widget_status_path).read_text())
    assert status["status"] == "error"
    assert status["run_id"] == "boom"
    assert status["kind"] == "discovery"
    assert not is_locked(env.widget_lock_path)


def test_cancel_reported(env: Paths) -> None:
    code, _mocks = _run([], refresh_value=_outcome({"cancelled": True}))
    assert code == discovery_cmd.EXIT_OK
    assert json.loads(Path(env.widget_status_path).read_text())["status"] == "cancelled"


def test_cancel_flag_reaches_refresh(env: Paths) -> None:
    seen: dict = {}

    def _refresh(**kwargs):
        Path(env.widget_cancel_path).write_text("1")
        seen["cancel"] = kwargs["should_cancel"]()
        return _outcome({})

    _run([], refresh_side_effect=_refresh)
    assert seen["cancel"] is True
    assert not Path(env.widget_cancel_path).exists()  # cleaned at the end


def test_detach_hands_over_lock_and_reports_started(env: Paths, capsys) -> None:
    with patch("subprocess.Popen") as mock_popen:
        code = discovery_cmd.main(["--detach", "--run-id", "d1", "--size", "5"])
    assert code == discovery_cmd.EXIT_OK
    assert json.loads(capsys.readouterr().out) == {
        "status": "started",
        "run_id": "d1",
        "kind": "discovery",
    }
    cmd = mock_popen.call_args[0][0]
    assert "discovery-refresh" in cmd and "--run-id=d1" in cmd and "--size=5" in cmd
    assert any(arg.startswith("--lock-fd=") for arg in cmd)
    assert mock_popen.call_args.kwargs["start_new_session"] is True
    status = json.loads(Path(env.widget_status_path).read_text())
    assert status["status"] == "starting" and status["kind"] == "discovery"


def test_detach_refused_when_busy(env: Paths, capsys) -> None:
    acquire_lock(env.widget_lock_path)
    try:
        with patch("subprocess.Popen") as mock_popen:
            code = discovery_cmd.main(["--detach"])
    finally:
        release_lock(env.widget_lock_path)
    assert code == discovery_cmd.EXIT_BUSY
    mock_popen.assert_not_called()
    assert json.loads(capsys.readouterr().out)["status"] == "blocked"


def test_invalid_size(env: Paths) -> None:
    assert discovery_cmd.main(["--size", "999"]) == discovery_cmd.EXIT_INVALID
    assert discovery_cmd.main(["--size", "-1"]) == discovery_cmd.EXIT_INVALID


def test_no_data_root(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("music_manager.cli.discovery_cmd.load_config", lambda: {"data_root": ""})
    assert discovery_cmd.main([]) == discovery_cmd.EXIT_USAGE


def test_dry_run_is_read_only(env: Paths, capsys) -> None:
    """No lock, no status file, no logger, no save — plan JSON on stdout."""
    Path(env.tracks_path).write_text(
        json.dumps(
            {"00000000000000A1": {"title": "S", "artist": "A", "genre": "Rock", "isrc": "X"}}
        )
    )
    before = Path(env.tracks_path).stat().st_mtime_ns

    def _refresh(**kwargs):
        assert kwargs["dry_run"] is True
        kwargs["write_status"]({"status": "running"})  # must be swallowed
        assert kwargs["should_cancel"]() is False
        return _outcome(None)

    patches = _common_patches(refresh_side_effect=_refresh)
    started = [patcher.start() for patcher in patches]
    try:
        code = discovery_cmd.main(["--dry-run", "--run-id", "dry"])
    finally:
        for patcher in patches:
            patcher.stop()
    assert code == discovery_cmd.EXIT_OK
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "dry_run" and payload["run_id"] == "dry"
    assert payload["counts"]["genres"] == ["Rock"]
    assert not Path(env.widget_status_path).exists()
    assert not Path(env.widget_lock_path).exists()
    assert Path(env.tracks_path).stat().st_mtime_ns == before
    assert not Path(env.discovery_path).exists()
    started[2].assert_not_called()  # init_logger
    started[3].assert_not_called()  # configure_youtube


def test_dry_run_allowed_while_ui_runs(env: Paths) -> None:
    acquire_lock(env.ui_lock_path)
    try:
        code, _mocks = _run(["--dry-run"], refresh_value=_outcome(None))
    finally:
        release_lock(env.ui_lock_path)
    assert code == discovery_cmd.EXIT_OK


def test_size_saved_as_setting(env: Paths) -> None:
    seen: dict = {}

    def _refresh(**kwargs):
        seen["size"] = kwargs["size"]
        seen["max"] = kwargs["max_imports"]
        return _outcome({})

    _run(["--size", "4"], refresh_side_effect=_refresh)
    assert seen == {"size": 4, "max": 30}
    from music_manager.services.discovery_store import DiscoveryStore  # noqa: PLC0415

    assert DiscoveryStore(env.discovery_path).settings()["size"] == 4


def test_failures_recorded_and_cleared(env: Paths) -> None:
    outcome = _outcome({"imported": 1})
    outcome.new_failures = [
        {
            "isrc": "USX000000001",
            "reason": "youtube_failed",
            "detail": "youtube_not_found",
            "at": datetime.now(UTC).timestamp(),
        }
    ]
    _run([], refresh_value=outcome)
    from music_manager.cli.failures import load_failures  # noqa: PLC0415

    assert load_failures(env.widget_failures_path)[0]["isrc"] == "USX000000001"
