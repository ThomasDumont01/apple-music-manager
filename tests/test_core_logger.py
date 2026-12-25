"""Tests for core/logger.py."""

import json
from pathlib import Path

from music_manager.core.logger import init_logger, log_event


def test_log_event_writes_jsonl(tmp_path: Path) -> None:
    """log_event appends a JSON line to the log file."""
    log_path = str(tmp_path / "logs.jsonl")
    init_logger(log_path)

    log_event("test_action", key="value")

    with open(log_path) as file:
        line = json.loads(file.readline())
    assert line["action"] == "test_action"
    assert line["key"] == "value"
    assert "ts" in line


def test_log_event_silent_when_not_initialized() -> None:
    """No crash if logger not initialized."""
    init_logger("")
    assert log_event("should_not_crash") is None


# ── Rotation ─────────────────────────────────────────────────────────────────


def test_log_rotates_at_max_size_and_keeps_three_files(tmp_path, monkeypatch) -> None:
    """logs.jsonl never grows past the cap: .1/.2 kept, the oldest dropped."""
    import json  # noqa: PLC0415

    from music_manager.core import logger  # noqa: PLC0415

    path = tmp_path / "logs.jsonl"
    monkeypatch.setattr(logger, "MAX_LOG_BYTES", 200)
    logger.init_logger(str(path))
    try:
        for index in range(40):
            logger.log_event("evt", index=index, pad="x" * 40)
    finally:
        logger.init_logger("")

    files = sorted(entry.name for entry in tmp_path.iterdir())
    assert files == ["logs.jsonl", "logs.jsonl.1", "logs.jsonl.2"]
    for name in files:
        assert (tmp_path / name).stat().st_size < 200 + 120  # one line over at most
    # Newest events in the live file, every line still valid JSON
    lines = path.read_text(encoding="utf-8").splitlines()
    assert json.loads(lines[-1])["index"] == 39
    older = (tmp_path / "logs.jsonl.1").read_text(encoding="utf-8").splitlines()
    assert json.loads(older[-1])["index"] < json.loads(lines[0])["index"]


def test_log_below_cap_never_rotates(tmp_path) -> None:
    from music_manager.core import logger  # noqa: PLC0415

    logger.init_logger(str(tmp_path / "logs.jsonl"))
    try:
        logger.log_event("one")
        logger.log_event("two")
    finally:
        logger.init_logger("")
    assert [entry.name for entry in tmp_path.iterdir()] == ["logs.jsonl"]
