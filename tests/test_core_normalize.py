"""Tests for core/normalize.py."""

from music_manager.core.normalize import first_artist, is_match, match_score, normalize


def test_normalize_strips_accents_and_punctuation() -> None:
    """Accents, punctuation, case → stripped."""
    assert normalize("Rock'n'Roll — Thé & Café") == "rock n roll the and cafe"


def test_is_match_title_typo() -> None:
    """Small typo in title still matches."""
    assert is_match("Bohemian Rapsody", "Bohemian Rhapsody", "title") is True


def test_is_match_artist_article() -> None:
    """'The Beatles' matches 'Beatles' (article is filler)."""
    assert is_match("The Beatles", "Beatles", "artist") is True


def test_is_match_artist_subset_rejected() -> None:
    """'Dave' does NOT match 'Dave Brubeck' (content word difference)."""
    assert is_match("Dave", "Dave Brubeck", "artist") is False


def test_is_match_artist_featuring_stripped() -> None:
    """Featuring suffix is stripped before matching."""
    assert is_match("Daft Punk feat. Pharrell", "Daft Punk", "artist") is True


def test_first_artist_preserves_band_name() -> None:
    """AC/DC stays intact (no space around slash)."""
    assert first_artist("AC/DC") == "AC/DC"
    assert first_artist("Simon & Garfunkel") == "Simon"


# ── match_score ──────────────────────────────────────────────────────────


def test_match_score_identical_title() -> None:
    """Identical titles → score 100."""

    assert match_score("Bohemian Rhapsody", "Bohemian Rhapsody", "title") == 100.0


def test_match_score_similar_title() -> None:
    """Similar titles → high score."""

    score = match_score("Till I Collapse", "Til I Collapse", "title")
    assert score >= 85.0


def test_match_score_different_title() -> None:
    """Different titles → low score."""

    score = match_score("Song A", "Completely Different", "title")
    assert score < 50.0


def test_match_score_artist_identical() -> None:
    """Identical artists → score 100."""

    assert match_score("Queen", "Queen", "artist") == 100.0


def test_match_score_artist_with_article() -> None:
    """Artist with article → high score (filler words ignored)."""

    score = match_score("The Beatles", "Beatles", "artist")
    assert score >= 90.0


# ── Memoization (perf) ───────────────────────────────────────────────────────


def test_normalize_is_memoized() -> None:
    """Repeated calls hit the LRU cache and return the same value."""
    from music_manager.core.normalize import prepare_title  # noqa: PLC0415

    normalize.cache_clear()
    first_result = normalize("Beyoncé & Jay-Z")
    second_result = normalize("Beyoncé & Jay-Z")
    assert first_result == second_result == "beyonce and jay z"
    assert normalize.cache_info().hits >= 1
    prepare_title.cache_clear()
    prepare_title("Imagine (Remastered 2010)")
    prepare_title("Imagine (Remastered 2010)")
    assert prepare_title.cache_info().hits >= 1


def test_first_artist_is_memoized() -> None:
    first_artist.cache_clear()
    first_artist("Daft Punk, Pharrell")
    assert first_artist("Daft Punk, Pharrell") == "Daft Punk"
    assert first_artist.cache_info().hits >= 1


def test_normalize_cache_bounded() -> None:
    """Cache must be bounded (no unbounded memory growth on huge libraries)."""
    from music_manager.core.normalize import prepare_title  # noqa: PLC0415

    for cached_fn in (normalize, prepare_title, first_artist):
        maxsize = cached_fn.cache_info().maxsize
        assert maxsize is not None
        assert maxsize >= 4096


def test_normalize_edge_cases_unchanged() -> None:
    """Edge cases keep exact behavior after caching/regex refactor."""
    from music_manager.core.normalize import prepare_title  # noqa: PLC0415

    assert normalize("") == ""
    assert normalize("   ") == ""
    assert normalize("L'été") == "l ete"
    assert normalize("AC/DC") == "ac dc"
    assert normalize("東京事変") == "東京事変"
    assert normalize("Кино") == "кино"
    assert normalize("Café 東京") == "cafe 東京"
    assert normalize("0") == "0"
    assert prepare_title("") == ""
    assert prepare_title("(Intro)") == "intro"
    assert prepare_title("Song (feat. X) (Live)") == "song"
    assert first_artist("") == ""
    assert first_artist("AC/DC") == "AC/DC"
    assert first_artist("Simon & Garfunkel") == "Simon"


# ── clean_isrc ───────────────────────────────────────────────────────────────


def test_clean_isrc_valid_uppercased() -> None:
    from music_manager.core.normalize import clean_isrc  # noqa: PLC0415

    assert clean_isrc("usab12345678") == "USAB12345678"
    assert clean_isrc("  FRZ039800212 ") == "FRZ039800212"


def test_clean_isrc_invalid_is_empty() -> None:
    from music_manager.core.normalize import clean_isrc  # noqa: PLC0415

    for raw in (
        "",
        None,
        "USAB1234567",
        "USAB123456789",
        "../album/1",
        "US-AB1-23-45678",
        "ÉSAB12345678",
    ):
        assert clean_isrc(raw) == ""
