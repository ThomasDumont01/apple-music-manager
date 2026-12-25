"""Tests for ui/text.py — every error code the business layer returns has a French label."""

import inspect
import re

from music_manager.options import modify_track
from music_manager.pipeline import batch_import, importer, swap
from music_manager.services import youtube
from music_manager.ui.text import MODIFY_ERRORS


def _modify_error_codes() -> set[str]:
    """Codes modify_track can hand to the UI, derived from the code itself."""
    codes = set(re.findall(r'error="(\w+)"', inspect.getsource(modify_track)))
    # error=pending.reason: reasons the importer can produce.
    codes |= set(re.findall(r'make_pending\(\s*track,\s*"(\w+)"', inspect.getsource(importer)))
    # error=swap.error / error=error (import_failed default in _replace_with_download).
    codes |= {value for name, value in vars(swap).items() if name.startswith("ERROR_")}
    codes |= {value for name, value in vars(youtube).items() if name.startswith("ERROR_")}
    codes |= {value for name, value in vars(batch_import).items() if name.startswith("REASON_")}
    return codes


def test_derived_codes_are_not_empty() -> None:
    codes = _modify_error_codes()
    assert {"duration_suspect", "no_isrc", "playlist_rewrite_failed", "import_error"} <= codes
    assert "youtube_failed" in codes and "youtube_blocked" in codes


def test_every_modify_error_code_has_a_label() -> None:
    missing = sorted(_modify_error_codes() - set(MODIFY_ERRORS))
    assert missing == []


def test_modify_error_labels_are_non_empty_french() -> None:
    for code, label in MODIFY_ERRORS.items():
        assert label.strip(), code
        assert code not in label  # no raw code leaks into the UI
