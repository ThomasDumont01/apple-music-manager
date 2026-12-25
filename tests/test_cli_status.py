"""Tests for music_manager/cli/status.py."""

import json
from pathlib import Path

from music_manager.cli.status import read_status


def test_read_status_returns_idle_when_missing(tmp_path: Path) -> None:
    """An absent status file yields the idle sentinel."""
    assert read_status(str(tmp_path / "missing.json")) == {"status": "idle"}


def test_read_status_returns_payload_when_present(tmp_path: Path) -> None:
    """A valid status file is parsed as-is."""
    payload = {"status": "running", "current": 1, "total": 3}
    path = tmp_path / "widget_status.json"
    path.write_text(json.dumps(payload))
    assert read_status(str(path)) == payload


def test_read_status_returns_idle_on_corruption(tmp_path: Path) -> None:
    """A non-JSON status file is treated as idle (rather than crashing)."""
    path = tmp_path / "widget_status.json"
    path.write_text("{ not json")
    assert read_status(str(path)) == {"status": "idle"}


def test_read_status_returns_idle_on_non_dict_payload(tmp_path: Path) -> None:
    """JSON arrays or scalars are also treated as idle."""
    path = tmp_path / "widget_status.json"
    path.write_text("[1, 2, 3]")
    assert read_status(str(path)) == {"status": "idle"}


# ── liveness ────────────────────────────────────────────────────────────────


def test_running_without_lock_holder_reads_as_crashed(tmp_path: Path) -> None:
    from music_manager.cli.status import with_liveness  # noqa: PLC0415

    lock_path = str(tmp_path / ".widget.lock")
    for state in ("running", "starting"):
        result = with_liveness({"status": state, "run_id": "r1"}, lock_path)
        assert result["status"] == "crashed"
        assert result["previous_status"] == state
        assert result["run_id"] == "r1"


def test_running_with_lock_held_stays_running(tmp_path: Path) -> None:
    from music_manager.cli.lock import acquire_lock, release_lock  # noqa: PLC0415
    from music_manager.cli.status import with_liveness  # noqa: PLC0415

    lock_path = str(tmp_path / ".widget.lock")
    assert acquire_lock(lock_path)
    try:
        assert with_liveness({"status": "running"}, lock_path)["status"] == "running"
    finally:
        release_lock(lock_path)


def test_final_states_untouched(tmp_path: Path) -> None:
    from music_manager.cli.status import with_liveness  # noqa: PLC0415

    for state in ("done", "cancelled", "error", "blocked", "idle"):
        assert with_liveness({"status": state}, str(tmp_path / "x"))["status"] == state
