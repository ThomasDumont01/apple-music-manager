"""Tests for options/candidates.py — recommended candidate selection."""

from music_manager.options.candidates import pick_best_candidate


def _cand(title: str, album: str = "") -> dict:
    return {"title": title, "album": {"title": album}}


def test_empty_candidates_returns_minus_one() -> None:
    """No candidates → no recommendation."""
    assert pick_best_candidate([], "Song", "Album") == -1


def test_album_match_wins() -> None:
    """Candidate whose album matches the requested album is preferred."""
    candidates = [_cand("Song", "Live 2007"), _cand("Song", "Discovery")]
    assert pick_best_candidate(candidates, "Song", "Discovery") == 1


def test_album_match_ignores_case_and_accents() -> None:
    """Album comparison is normalized."""
    candidates = [_cand("Song", "Other"), _cand("Song", "Été Indien")]
    assert pick_best_candidate(candidates, "Song", "ete indien") == 1


def test_exact_title_skips_live_remix() -> None:
    """Without album match, exact title on a studio variant wins."""
    candidates = [_cand("Song (Live)", "A"), _cand("Song - Remix", "B"), _cand("Song", "C")]
    assert pick_best_candidate(candidates, "Song", "") == 2


def test_fallback_first_candidate() -> None:
    """Nothing matches → first candidate."""
    candidates = [_cand("Other", "X"), _cand("Another", "Y")]
    assert pick_best_candidate(candidates, "Song", "Album") == 0


def test_none_and_missing_fields() -> None:
    """None titles and missing album dicts never crash."""
    candidates = [{"title": None, "album": None}, {}]
    assert pick_best_candidate(candidates, None, None) == 0


def test_cjk_title_match() -> None:
    """Non-latin titles are matched (normalize preserves CJK)."""
    candidates = [_cand("教育 (Live)", "A"), _cand("教育", "B")]
    assert pick_best_candidate(candidates, "教育", "") == 1
