"""Tests for core/profile.py — listening profile for discovery (pure, `now` injected)."""

import math
from datetime import UTC, datetime, timedelta

import pytest

from music_manager.core.profile import (
    EXCLUDED_GENRES,
    GenreProfile,
    build_profile,
    canonical_genre,
    era_verdict,
    parse_apple_date,
    release_year,
    score_track,
    weighted_quantile,
)

NOW = datetime(2026, 12, 25, 12, 0, tzinfo=UTC)


def _played(days_ago: float) -> str:
    return (NOW - timedelta(days=days_ago)).strftime("%Y-%m-%d %H:%M:%S +0000")


def _track(artist: str, genre: str, plays: int = 5, days_ago: float = 10, **extra) -> dict:
    entry = {
        "title": f"T{plays}{artist}",
        "artist": artist,
        "genre": genre,
        "play_count": plays,
        "last_played": _played(days_ago) if days_ago >= 0 else "",
        "loved": False,
        "skip_count": 0,
        "deezer_id": 1000 + plays,
        "origin": "imported",
    }
    entry.update(extra)
    return entry


# ── parse_apple_date ────────────────────────────────────────────────────────


def test_parse_apple_date_formats() -> None:
    assert parse_apple_date("2026-09-06 09:41:56 +0000") == datetime(
        2026, 9, 6, 9, 41, 56, tzinfo=UTC
    )
    assert parse_apple_date("2026-09-06T09:41:56+02:00") is not None
    assert parse_apple_date("2024-06-15") == datetime(2024, 6, 15, tzinfo=UTC)


@pytest.mark.parametrize("raw", ["", None, "garbage", "2026-13-45", 0])
def test_parse_apple_date_invalid(raw) -> None:
    assert parse_apple_date(raw) is None


# ── score_track ─────────────────────────────────────────────────────────────


def test_score_track_formula() -> None:
    entry = {"play_count": 10, "last_played": _played(0)}
    assert score_track(entry, NOW) == pytest.approx(math.log1p(10) * 1.0)
    old = {"play_count": 10, "last_played": _played(90)}
    assert score_track(old, NOW) == pytest.approx(math.log1p(10) * (0.4 + 0.6 * math.exp(-1)))


def test_score_track_caps_plays_and_loved_bonus() -> None:
    capped = score_track({"play_count": 500, "last_played": _played(0)}, NOW)
    assert capped == pytest.approx(math.log1p(50))
    loved = score_track({"play_count": 0, "loved": True}, NOW)
    assert loved == pytest.approx(3.0)


def test_score_track_unknown_date_uses_floor_recency() -> None:
    assert score_track({"play_count": 10, "last_played": ""}, NOW) == pytest.approx(
        math.log1p(10) * 0.4
    )


def test_score_track_skip_penalty_only_from_three_skips() -> None:
    base = {"play_count": 4, "last_played": _played(0)}
    assert score_track({**base, "skip_count": 2}, NOW) == score_track(base, NOW)
    assert score_track({**base, "skip_count": 8}, NOW) < score_track(base, NOW)


def test_score_track_never_negative_and_handles_none() -> None:
    assert score_track({"play_count": 0, "skip_count": 50}, NOW) == 0.0
    assert score_track({"play_count": None, "skip_count": None, "loved": None}, NOW) == 0.0
    assert score_track({}, NOW) == 0.0


# ── canonical_genre ─────────────────────────────────────────────────────────


def test_canonical_genre_aliases_and_passthrough() -> None:
    assert canonical_genre("Soul") == "Soul & Funk"
    assert canonical_genre("Hip-Hop/Rap") == "Rap/Hip Hop"
    assert canonical_genre("Soundtrack") == "Films/Jeux vidéo"
    assert canonical_genre("  Rock ") == "Rock"
    assert canonical_genre("Films/Jeux vidéo") == "Films/Jeux vidéo"
    assert canonical_genre("") == ""
    assert canonical_genre(None) == ""


def test_excluded_genres() -> None:
    assert "Jeunesse" in EXCLUDED_GENRES
    assert "Livres audio" in EXCLUDED_GENRES
    assert "" in EXCLUDED_GENRES
    assert "Films/Jeux vidéo" not in EXCLUDED_GENRES


# ── build_profile ───────────────────────────────────────────────────────────


def _library(genre: str, count: int, artist: str = "Artist", **extra) -> dict[str, dict]:
    return {
        f"{genre}{artist}{index}": _track(f"{artist}", genre, plays=index + 1, **extra)
        for index in range(count)
    }


def test_genre_eligible_needs_ten_tracks_share_and_recent_play() -> None:
    tracks = {
        **_library("Rock", 12, "Muse"),
        **_library("Jazz", 9, "Miles"),  # < 10 tracks
        **_library("Pop", 10, "Dua", days_ago=200),  # no play in 90 days
    }
    profile = build_profile(tracks, NOW)
    assert profile.genres["Rock"].eligible is True
    assert profile.genres["Jazz"].eligible is False
    assert profile.genres["Pop"].eligible is False
    assert profile.eligible_genres() == ["Rock"]


def test_genre_below_five_percent_share_not_eligible() -> None:
    tracks = {
        **_library("Rock", 60, "Muse", days_ago=0),
        **{f"j{index}": _track("Miles", "Jazz", plays=1, days_ago=80) for index in range(10)},
    }
    profile = build_profile(tracks, NOW)
    assert profile.genres["Jazz"].share < 0.05
    assert profile.genres["Jazz"].eligible is False


def test_excluded_and_empty_genres_never_eligible_but_films_included() -> None:
    tracks = {
        **_library("Jeunesse", 20, "Kids"),
        **_library("", 20, "Nobody"),
        **_library("Livres audio", 20, "Reader"),
        **_library("Films/Jeux vidéo", 20, "Hans Zimmer"),
    }
    profile = build_profile(tracks, NOW)
    assert "Jeunesse" not in profile.genres
    assert "" not in profile.genres
    assert "Livres audio" not in profile.genres
    assert profile.eligible_genres() == ["Films/Jeux vidéo"]


def test_aliases_merge_into_one_genre() -> None:
    tracks = {**_library("Soul", 6, "Aretha"), **_library("Soul & Funk", 6, "James")}
    profile = build_profile(tracks, NOW)
    assert profile.genres["Soul & Funk"].track_count == 12
    assert "Soul" not in profile.genres


def test_artists_aggregated_by_first_artist_normalized() -> None:
    tracks = {
        "a": _track("Beyoncé", "R&B", plays=10),
        "b": _track("beyonce, Jay-Z", "R&B", plays=5),
        "c": _track("Rihanna", "R&B", plays=1),
    }
    profile = build_profile(tracks, NOW)
    artists = profile.genres["R&B"].artists
    assert artists[0].key == "beyonce"
    assert artists[0].track_count == 2
    assert artists[0].name == "Beyoncé"  # display name from the best track
    assert artists[0].sample_deezer_id == 1010  # best-scored track's deezer id
    assert [artist.key for artist in artists] == ["beyonce", "rihanna"]
    assert profile.artists["beyonce"].score == pytest.approx(artists[0].score)


def test_artist_id_kept_when_known() -> None:
    tracks = {"a": _track("Muse", "Rock", artist_id=27), "b": _track("Muse", "Rock", plays=2)}
    profile = build_profile(tracks, NOW)
    assert profile.genres["Rock"].artists[0].artist_id == 27


def test_discovery_tracks_do_not_shape_the_profile() -> None:
    tracks = {
        **_library("Rock", 12, "Muse"),
        **_library("Metal", 12, "Slayer", origin="discovery"),
    }
    profile = build_profile(tracks, NOW)
    assert "Metal" not in profile.genres


def test_cjk_artist_and_special_chars() -> None:
    tracks = {"a": _track("宇多田ヒカル", "Pop"), "b": _track("Simon & Garfunkel", "Folk")}
    profile = build_profile(tracks, NOW)
    assert profile.genres["Pop"].artists[0].key == "宇多田ヒカル"
    assert profile.genres["Folk"].artists[0].key  # never empty


def test_empty_library() -> None:
    profile = build_profile({}, NOW)
    assert profile.genres == {}
    assert profile.eligible_genres() == []
    assert profile.total_score == 0.0


def test_tracks_without_artist_ignored_for_artists_but_count_for_genre() -> None:
    tracks = _library("Rock", 10, "Muse")
    tracks["x"] = _track("", "Rock")
    profile = build_profile(tracks, NOW)
    assert profile.genres["Rock"].track_count == 11
    assert all(artist.key for artist in profile.genres["Rock"].artists)


# ── Era (release years) ─────────────────────────────────────────────────────


def _era_library() -> dict[str, dict]:
    """Pop listened mostly 2010-2020, one old track."""
    tracks = {
        f"p{index}": _track(f"A{index}", "Pop", plays=10, year=str(2010 + index))
        for index in range(11)
    }
    tracks["old"] = _track("Old", "Pop", plays=1, days_ago=400, release_date="1962-05-01")
    return tracks


def test_release_year_from_year_or_release_date() -> None:
    assert release_year({"year": "2015"}, NOW) == 2015
    assert release_year({"year": "", "release_date": "1999-01-02"}, NOW) == 1999
    assert release_year({"year": None}, NOW) is None
    assert release_year({"year": "0000"}, NOW) is None
    assert release_year({"year": "3020"}, NOW) is None
    assert release_year({"year": "abcd"}, NOW) is None
    assert release_year({}, NOW) is None


def test_weighted_quantile_edges() -> None:
    assert weighted_quantile([], 0.5) is None
    assert weighted_quantile([(2000, 0.0)], 0.5) is None
    assert weighted_quantile([(2000, 1.0)], 0.5) == 2000
    assert weighted_quantile([(1990, 1.0), (2020, 9.0)], 0.5) == 2020


def test_genre_era_median_and_iqr_weighted_by_listening() -> None:
    genre = build_profile(_era_library(), NOW).genres["Pop"]
    assert genre.year_median is not None and 2013 <= genre.year_median <= 2017
    assert genre.year_q1 is not None and genre.year_q3 is not None
    assert genre.year_q1 <= genre.year_median <= genre.year_q3
    assert genre.decade_shares.get(1960, 0.0) < 0.10


def test_era_verdict_inside_iqr_is_neutral() -> None:
    genre = build_profile(_era_library(), NOW).genres["Pop"]
    assert era_verdict(genre, genre.year_median) == (False, 1.0)


def test_era_verdict_rejects_far_decade_user_does_not_listen() -> None:
    """Regression (dry run): Pop → Gilbert Bécaud / Charles Trenet (1950s-60s)."""
    genre = build_profile(_era_library(), NOW).genres["Pop"]
    assert era_verdict(genre, 1958)[0] is True
    assert era_verdict(genre, 1962)[0] is True


def test_era_verdict_far_decade_rescued_when_user_listens_to_it() -> None:
    tracks = _era_library()
    for index in range(4):
        tracks[f"sixties{index}"] = _track(f"S{index}", "Pop", plays=10, year="1965")
    genre = build_profile(tracks, NOW).genres["Pop"]
    rejected, factor = era_verdict(genre, 1966)
    assert rejected is False
    assert 0 < factor <= 1


def test_era_verdict_penalizes_outside_iqr() -> None:
    genre = build_profile(_era_library(), NOW).genres["Pop"]
    assert genre.year_q1 is not None
    rejected, factor = era_verdict(genre, genre.year_q1 - 8)
    assert rejected is False
    assert factor < 0.25


def test_era_verdict_unknown_is_neutral() -> None:
    assert era_verdict(GenreProfile(name="Pop"), 1950) == (False, 1.0)
    genre = build_profile(_era_library(), NOW).genres["Pop"]
    assert era_verdict(genre, None) == (False, 1.0)


def test_seed_order_favours_recent_listening_over_lifetime() -> None:
    tracks = {
        f"old{index}": _track("Old Fav", "Rock", plays=50, days_ago=900) for index in range(5)
    }
    tracks |= {f"new{index}": _track("New Fav", "Rock", plays=8, days_ago=3) for index in range(5)}
    genre = build_profile(tracks, NOW).genres["Rock"]
    assert genre.artists[0].name == "New Fav"
    assert genre.artists[0].recent_score > 0
    assert genre.artists[1].recent_score == 0


def test_era_uses_recent_listening_when_enough() -> None:
    """10+ tracks played in 180 days define the era; an old binge does not."""
    tracks = {
        f"r{index}": _track(f"R{index}", "Pop", plays=5, days_ago=20, year="2018")
        for index in range(10)
    }
    tracks |= {
        f"o{index}": _track(f"O{index}", "Pop", plays=50, days_ago=700, year="1975")
        for index in range(20)
    }
    assert build_profile(tracks, NOW).genres["Pop"].year_median == 2018


def test_era_falls_back_to_lifetime_with_few_recent_tracks() -> None:
    tracks = {
        f"o{index}": _track(f"O{index}", "Pop", plays=5, days_ago=700, year="1975")
        for index in range(12)
    }
    tracks["r"] = _track("R", "Pop", plays=5, days_ago=5, year="2020")
    assert build_profile(tracks, NOW).genres["Pop"].year_median == 1975


def test_main_genre_of_artist() -> None:
    tracks = {f"f{index}": _track("Composer", "Films/Jeux vidéo") for index in range(5)}
    tracks["p"] = _track("Composer", "Pop")
    profile = build_profile(tracks, NOW)
    pop_artist = profile.genres["Pop"].artists[0]
    assert pop_artist.main_genre == "Films/Jeux vidéo"
