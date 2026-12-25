"""Compile (never run) every AppleScript the apple service generates.

Mocked unit tests only check substrings: a typo in AppleScript syntax would
pass them and fail on the user's machine. ``osacompile`` parses the script
without sending a single Apple event, so the real library is never touched.
Marked integration: needs macOS (osacompile), skipped in CI.
"""

import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path
from unittest.mock import patch

import pytest

from music_manager.services import apple

pytestmark = pytest.mark.integration

# ── Constants ────────────────────────────────────────────────────────────────

_ID1 = "AAAAAAAAAAAAAAA1"
_ID2 = "BBBBBBBBBBBBBBB2"
_PID = "1111111111111111"


# ── Helpers ──────────────────────────────────────────────────────────────────


def _capture(action: Callable[[], object], results: list[tuple[bool, str, str]]) -> list[str]:
    """Run an apple helper with osascript mocked; return every script it built."""
    scripts: list[str] = []
    queue = list(results)

    def fake_result(script: str, *_args, **_kwargs) -> tuple[bool, str, str]:
        scripts.append(script)
        return queue.pop(0) if queue else (True, "0", "")

    def fake_run(script: str) -> str | None:
        scripts.append(script)
        return "0"

    with (
        patch.object(apple, "run_applescript_result", side_effect=fake_result),
        patch.object(apple, "run_applescript", side_effect=fake_run),
    ):
        action()
    return scripts


def _generated_scripts(tmp_path: Path) -> dict[str, str]:
    """Every script shape, keyed by a readable name."""
    image = tmp_path / "cover.jpg"
    image.write_bytes(b"\xff\xd8\xff")
    scripts: dict[str, str] = {
        "playlist_dump": apple._PLAYLIST_DUMP_SCRIPT,
        "playlist_list": apple._PLAYLIST_LIST_SCRIPT,
    }
    for prop in apple._FAVORITE_PROPERTIES:
        scripts[f"favorites_{prop}"] = apple._FAVORITES_SCRIPT.format(prop=prop)
    cases: dict[str, tuple[Callable[[], object], list[tuple[bool, str, str]]]] = {
        "import_file": (
            lambda: apple.import_file(str(tmp_path / "x.m4a"), exclude_ids=set()),
            [(True, _ID1, "")],
        ),
        "update_batch": (
            lambda: apple.update_tracks_batch({_ID1: {"title": 'A "q"', "year": 2001}}),
            [],
        ),
        "artwork_batch": (lambda: apple.set_artwork_batch([_ID1, _ID2], str(image)), []),
        "delete": (lambda: apple.delete_tracks_detailed([_ID1]), [(True, _ID1, "")]),
        "refresh": (lambda: apple.refresh_tracks([_ID1]), []),
        "exist": (lambda: apple.apple_ids_exist_checked([_ID1]), [(True, "", "")]),
        "playlist_artwork": (
            lambda: apple.set_playlist_artwork("Mix", str(image)),
            [(True, "", "")],
        ),
        "read_ids": (lambda: apple.get_playlist_tracks("Mix\n"), [(True, "", "")]),
        "append": (lambda: apple.add_to_playlist("Mix", [_ID1]), []),
        "rebuild_by_pid": (
            lambda: apple.rebuild_playlist_by_pid(_PID, [_ID2, _ID1]),
            [(True, _ID1, ""), (True, "OK:2", "")],
        ),
        "rebuild_repair": (
            lambda: apple.rebuild_playlist("Mix", [_ID2]),
            [
                (True, _ID1, ""),
                (False, "", "osascript timeout"),
                (True, f"{_ID1},{_ID2}", ""),
                (True, "REPAIRED", ""),
            ],
        ),
        # Découverte playlist (targeted by persistent ID)
        "list_user_playlists": (apple.list_user_playlists, [(True, "", "")]),
        "user_playlist_exists": (
            lambda: apple.user_playlist_named_exists('Découverte "x"\n'),
            [(True, "false", "")],
        ),
        "create_user_playlist": (
            lambda: apple.create_user_playlist("Découverte"),
            [(True, _PID, "")],
        ),
        "rebuild_by_id": (
            lambda: apple.rebuild_playlist_by_id(_PID, [_ID1, _ID2], {_ID1}),
            [(True, "2", "")],
        ),
        "rebuild_by_id_empty": (
            lambda: apple.rebuild_playlist_by_id(_PID, [], set()),
            [(True, "0", "")],
        ),
        "track_location": (lambda: apple.track_location(_ID1), [(True, "/x.m4a", "")]),
        "import_timeout_lookup": (
            lambda: apple.import_file(str(tmp_path / 'Été "q".m4a'), exclude_ids=set()),
            [(False, "", "osascript timeout"), (True, f"{_ID1}\t200,5", "")],
        ),
        "set_favorited": (lambda: apple.set_favorited(_ID1), [(True, "", "")]),
    }
    for name, (action, results) in cases.items():
        for index, script in enumerate(_capture(action, results)):
            scripts[f"{name}_{index}"] = script
    return scripts


# ── Tests ────────────────────────────────────────────────────────────────────


@pytest.mark.skipif(shutil.which("osacompile") is None, reason="needs macOS osacompile")
def test_every_generated_applescript_compiles(tmp_path: Path) -> None:
    scripts = _generated_scripts(tmp_path)
    assert len(scripts) >= 21
    failures = []
    for name, script in scripts.items():
        output = tmp_path / f"{name}.scpt"
        result = subprocess.run(  # noqa: S603
            ["osacompile", "-e", script, "-o", str(output)],  # noqa: S607
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        if result.returncode != 0:
            failures.append(f"{name}: {result.stderr.strip()[:200]}")
    assert failures == []
