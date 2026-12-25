"""`import-failures [--clear]` — the widget's view of failed imports."""

import json
from pathlib import Path
from unittest.mock import patch

import pytest

from music_manager.cli import import_failures
from music_manager.cli.failures import entry_timestamp, load_failures
from music_manager.core.config import Paths

_PATCH = "music_manager.cli.import_failures"


def _write_store(entries: list[dict]) -> str:
    path = Paths("/unused").widget_failures_path  # inside the sandboxed CONFIG_DIR
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps({"entries": entries}), encoding="utf-8")
    return path


def _run(args: list[str], capsys, data_root: str) -> dict:
    with patch(f"{_PATCH}.load_config", return_value={"data_root": data_root}):
        assert import_failures.main(args) == 0
    return json.loads(capsys.readouterr().out)


def test_lists_newest_first(capsys, tmp_path: Path) -> None:
    _write_store(
        [
            {"isrc": "AAAA00000001", "title": "Old", "at": 100},
            {"isrc": "AAAA00000002", "title": "Été", "artist": "Zaz & Co", "at": 300},
            {"isrc": "AAAA00000003", "title": "Mid", "at": 200.5},
        ]
    )
    result = _run([], capsys, str(tmp_path))
    assert [entry["isrc"] for entry in result["entries"]] == [
        "AAAA00000002",
        "AAAA00000003",
        "AAAA00000001",
    ]
    assert result["entries"][0]["title"] == "Été"


def test_garbage_timestamp_does_not_crash(capsys, tmp_path: Path) -> None:
    """Regression: float("abc") raised ValueError → the widget got no JSON at all."""
    _write_store(
        [
            {"isrc": "AAAA00000001", "at": "abc"},
            {"isrc": "AAAA00000002", "at": 50},
            {"isrc": "AAAA00000003", "at": None},
            {"isrc": "AAAA00000004", "at": "nan"},
            {"isrc": "AAAA00000005", "at": [1]},
        ]
    )
    result = _run([], capsys, str(tmp_path))
    assert result["entries"][0]["isrc"] == "AAAA00000002"
    assert len(result["entries"]) == 5


def test_clear_empties_the_store(capsys, tmp_path: Path) -> None:
    path = _write_store([{"isrc": "AAAA00000001", "at": 1}])
    result = _run(["--clear"], capsys, str(tmp_path))
    assert result == {"entries": []}
    assert load_failures(path) == []
    assert _run([], capsys, str(tmp_path)) == {"entries": []}


def test_no_data_root_is_empty(capsys) -> None:
    _write_store([{"isrc": "AAAA00000001", "at": 1}])
    assert _run([], capsys, "") == {"entries": []}


def test_no_data_root_clear_touches_nothing(capsys) -> None:
    path = _write_store([{"isrc": "AAAA00000001", "at": 1}])
    assert _run(["--clear"], capsys, "") == {"entries": []}
    assert len(load_failures(path)) == 1


def test_missing_or_corrupt_store_is_empty(capsys, tmp_path: Path) -> None:
    path = Paths("/unused").widget_failures_path
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    assert _run([], capsys, str(tmp_path)) == {"entries": []}
    Path(path).write_text("{not json", encoding="utf-8")
    assert _run([], capsys, str(tmp_path)) == {"entries": []}


def test_unknown_flag_exits_with_usage(capsys) -> None:
    with pytest.raises(SystemExit):
        import_failures.main(["--bogus"])


@pytest.mark.parametrize(
    ("raw", "expected"),
    [(12.5, 12.5), ("7", 7.0), ("abc", 0.0), (None, 0.0), ("inf", 0.0), (0, 0.0)],
)
def test_entry_timestamp(raw: object, expected: float) -> None:
    assert entry_timestamp({"at": raw}) == expected
