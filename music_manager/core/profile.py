"""Listening profile — which genres and artists the user actually plays.

Pure stdlib (+ core.normalize), ``now`` injected so results are
deterministic. Feeds the discovery playlists: one playlist per eligible
genre, seeded by the user's best artists in that genre.

Track score = log1p(min(plays, 50)) · (0.4 + 0.6·exp(-days_since_play/90))
              + 3 if liked − skip penalty (from 3 skips on).
Genre names are the Deezer French catalog names (what tracks.json holds once
identified); Apple genres of baseline tracks go through ``GENRE_ALIASES``.
"""

import math
from dataclasses import dataclass, field
from datetime import UTC, datetime

from music_manager.core.normalize import first_artist, normalize

# ── Constants ────────────────────────────────────────────────────────────────

PLAY_COUNT_CAP = 50
RECENCY_FLOOR = 0.4
RECENCY_HALF_DAYS = 90.0
LOVED_BONUS = 3.0
SKIP_PENALTY_MIN_SKIPS = 3
SKIP_PENALTY_WEIGHT = 2.0

GENRE_MIN_TRACKS = 10
GENRE_MIN_SHARE = 0.05
GENRE_RECENT_DAYS = 90

EXCLUDED_GENRES = frozenset({"", "Jeunesse", "Livres audio"})

RECENT_SEED_BOOST = 2.0  # recent listening counts 3x lifetime plays for seeds
YEAR_MIN_WEIGHT = 0.05  # never-played tracks still say something about taste
ERA_MAX_DISTANCE = 25  # years from the genre median before a hard reject
ERA_DECADE_RESCUE_SHARE = 0.10  # ... unless the user has ≥10 % of the genre there
ERA_PENALTY_YEARS = 5.0  # weight × exp(-years outside the IQR / 5)
ERA_RECENT_DAYS = 180  # era = what is played these days ...
ERA_RECENT_MIN_TRACKS = 10  # ... when enough recent tracks, else the whole genre

# Apple Music / legacy names → Deezer FR catalog name. Keys are normalize()d.
GENRE_ALIASES: dict[str, str] = {
    "soul": "Soul & Funk",
    "funk": "Soul & Funk",
    "r and b soul": "R&B",
    "rnb": "R&B",
    "hip hop rap": "Rap/Hip Hop",
    "hip hop": "Rap/Hip Hop",
    "rap": "Rap/Hip Hop",
    "electronic": "Electro",
    "electronica": "Electro",
    "dance electronic": "Electro",
    "disco": "Dance",
    "house": "Dance",
    "soundtrack": "Films/Jeux vidéo",
    "soundtracks": "Films/Jeux vidéo",
    "bande originale": "Films/Jeux vidéo",
    "video game": "Films/Jeux vidéo",
    "classical": "Classique",
    "musique classique": "Classique",
    "french pop": "Chanson française",
    "variete francaise": "Chanson française",
    "chanson francaise": "Chanson française",
    "singer songwriter": "Pop",
    "singer and songwriter": "Pop",
    "indie rock": "Alternative",
    "indie": "Alternative",
    "hard rock": "Rock",
    "heavy metal": "Metal",
    "latin": "Latino",
    "children s music": "Jeunesse",
    "childrens music": "Jeunesse",
    "audiobooks": "Livres audio",
    "audiobook": "Livres audio",
}

_DATE_FORMATS = ("%Y-%m-%d %H:%M:%S %z", "%Y-%m-%d")


# ── Entry point ──────────────────────────────────────────────────────────────


@dataclass
class ArtistProfile:
    """One artist's weight in a genre (or overall)."""

    key: str  # normalize(first_artist(name))
    name: str  # display name, from the best-scored track
    score: float = 0.0
    track_count: int = 0
    artist_id: int = 0  # Deezer artist id when already known
    sample_deezer_id: int = 0  # best-scored track's Deezer id → resolves artist_id
    recent_score: float = 0.0  # score of tracks played in the last GENRE_RECENT_DAYS
    main_genre: str = ""  # the genre most of this artist's library tracks belong to
    _best_track_score: float = field(default=-1.0, repr=False, compare=False)


@dataclass
class GenreProfile:
    """Aggregated listening of one genre."""

    name: str
    score: float = 0.0
    share: float = 0.0
    track_count: int = 0
    recent_plays: int = 0
    eligible: bool = False
    artists: list[ArtistProfile] = field(default_factory=list)
    year_median: int | None = None  # listening-weighted release year
    year_q1: int | None = None
    year_q3: int | None = None
    decade_shares: dict[int, float] = field(default_factory=dict)
    _years: list[tuple[int, float]] = field(default_factory=list, repr=False, compare=False)
    _recent_years: list[tuple[int, float]] = field(default_factory=list, repr=False, compare=False)


@dataclass
class Profile:
    """Per-genre and per-artist scores of the library."""

    genres: dict[str, GenreProfile] = field(default_factory=dict)
    artists: dict[str, ArtistProfile] = field(default_factory=dict)
    total_score: float = 0.0

    def eligible_genres(self) -> list[str]:
        """Eligible genre names, best score first."""
        eligible = [genre for genre in self.genres.values() if genre.eligible]
        eligible.sort(key=lambda genre: (-genre.score, genre.name))
        return [genre.name for genre in eligible]


def build_profile(tracks: dict[str, dict], now: datetime) -> Profile:
    """Score every library track and aggregate per genre and per artist.

    Tracks still on trial in a discovery playlist (``origin == "discovery"``)
    are left out: they are not taste yet. Excluded genres never appear.
    """
    genre_artists: dict[str, dict[str, ArtistProfile]] = {}
    genres: dict[str, GenreProfile] = {}
    artists: dict[str, ArtistProfile] = {}
    artist_genres: dict[str, dict[str, int]] = {}
    total = 0.0

    for entry in tracks.values():
        if not isinstance(entry, dict) or entry.get("origin") == "discovery":
            continue
        genre_name = canonical_genre(entry.get("genre"))
        if genre_name in EXCLUDED_GENRES:
            continue
        score = score_track(entry, now)
        total += score

        genre = genres.setdefault(genre_name, GenreProfile(name=genre_name))
        genre.score += score
        genre.track_count += 1
        recent = _played_recently(entry, now)
        if recent:
            genre.recent_plays += 1
        year = release_year(entry, now)
        if year is not None:
            genre._years.append((year, max(score, YEAR_MIN_WEIGHT)))
            if _played_within(entry, now, ERA_RECENT_DAYS):
                genre._recent_years.append((year, max(score, YEAR_MIN_WEIGHT)))

        artist_name = str(entry.get("artist") or "").strip()
        key = normalize(first_artist(artist_name)) if artist_name else ""
        if not key:
            continue
        for bucket in (genre_artists.setdefault(genre_name, {}), artists):
            _add_to_artist(bucket, key, artist_name, entry, score, recent=recent)
        per_genre = artist_genres.setdefault(key, {})
        per_genre[genre_name] = per_genre.get(genre_name, 0) + 1

    for genre in genres.values():
        genre.share = genre.score / total if total > 0 else 0.0
        genre.eligible = (
            genre.track_count >= GENRE_MIN_TRACKS
            and genre.share >= GENRE_MIN_SHARE
            and genre.recent_plays >= 1
        )
        for artist in genre_artists.get(genre.name, {}).values():
            counts = artist_genres.get(artist.key, {})
            artist.main_genre = (
                max(sorted(counts), key=lambda name: counts[name]) if counts else ""
            )
        # Seeds: what is listened to these days first, then lifetime weight.
        genre.artists = sorted(
            genre_artists.get(genre.name, {}).values(),
            key=lambda artist: (-artist.recent_score, -seed_weight(artist), artist.key),
        )
        _compute_era(genre)

    return Profile(genres=genres, artists=artists, total_score=total)


def score_track(entry: dict, now: datetime) -> float:
    """Taste score of one track (≥ 0). Missing/None fields count as 0."""
    plays = _as_int(entry.get("play_count"))
    skips = _as_int(entry.get("skip_count"))
    played_at = parse_apple_date(entry.get("last_played"))
    recency = RECENCY_FLOOR
    if played_at is not None:
        days = max(0.0, (now - played_at).total_seconds() / 86400)
        recency += (1 - RECENCY_FLOOR) * math.exp(-days / RECENCY_HALF_DAYS)
    score = math.log1p(min(plays, PLAY_COUNT_CAP)) * recency
    if entry.get("loved"):
        score += LOVED_BONUS
    if skips >= SKIP_PENALTY_MIN_SKIPS:
        score -= SKIP_PENALTY_WEIGHT * skips / (skips + plays)
    return max(0.0, score)


def seed_weight(artist: ArtistProfile) -> float:
    """Seed priority: lifetime score + a boost for what is played these days."""
    return artist.score + RECENT_SEED_BOOST * artist.recent_score


def release_year(entry: dict, now: datetime) -> int | None:
    """Original release year: the earliest of ``year``/``release_date`` and the ISRC year.

    Deezer dates are often those of a reissue (a 1964 song shows 2008); the
    ISRC's YY (``CCXXXYYNNNNN``) is when the recording was registered, which
    caps it. None when nothing plausible is known.
    """
    years: list[int] = []
    for raw in (entry.get("year"), entry.get("release_date")):
        text = str(raw or "").strip()[:4]
        if len(text) == 4 and text.isdigit() and 1900 <= int(text) <= now.year + 1:
            years.append(int(text))
            break
    isrc_year = isrc_reference_year(str(entry.get("isrc") or ""), now)
    if isrc_year is not None:
        years.append(isrc_year)
    return min(years) if years else None


def isrc_reference_year(isrc: str, now: datetime) -> int | None:
    """Year encoded in an ISRC (19YY/20YY), None if malformed."""
    code = isrc.strip().upper()
    if len(code) != 12 or not code[5:7].isdigit():
        return None
    two_digits = int(code[5:7])
    year = 2000 + two_digits if two_digits <= (now.year % 100) + 1 else 1900 + two_digits
    return year if 1940 <= year <= now.year + 1 else None


def era_verdict(genre: GenreProfile, year: int | None) -> tuple[bool, float]:
    """(rejected, weight factor) of a candidate released in ``year`` (pure).

    Inside the user's interquartile range → factor 1. Outside → decays with
    the distance to the range. More than ERA_MAX_DISTANCE years from the
    median → rejected, unless the user listens to that decade (≥ 10 % of
    the genre's score). Unknown year or no era data → neutral.
    """
    if year is None or genre.year_median is None:
        return False, 1.0
    if abs(year - genre.year_median) > ERA_MAX_DISTANCE:
        if genre.decade_shares.get(year // 10 * 10, 0.0) < ERA_DECADE_RESCUE_SHARE:
            return True, 0.0
    low = genre.year_q1 if genre.year_q1 is not None else genre.year_median
    high = genre.year_q3 if genre.year_q3 is not None else genre.year_median
    outside = max(0, low - year, year - high)
    return False, math.exp(-outside / ERA_PENALTY_YEARS)


def weighted_quantile(pairs: list[tuple[int, float]], quantile: float) -> int | None:
    """Weighted quantile of ``(value, weight)`` pairs (None when empty)."""
    ordered = sorted((value, weight) for value, weight in pairs if weight > 0)
    total = sum(weight for _, weight in ordered)
    if not ordered or total <= 0:
        return None
    threshold = quantile * total
    running = 0.0
    for value, weight in ordered:
        running += weight
        if running >= threshold:
            return value
    return ordered[-1][0]


def canonical_genre(raw: object) -> str:
    """Map a genre to its Deezer FR catalog name (aliases), trimmed."""
    name = str(raw or "").strip()
    if not name:
        return ""
    return GENRE_ALIASES.get(normalize(name), name)


def parse_apple_date(raw: object) -> datetime | None:
    """Parse "2026-09-06 09:41:56 +0000", ISO 8601 or "YYYY-MM-DD" → aware datetime."""
    if not isinstance(raw, str) or not raw.strip():
        return None
    text = raw.strip()
    for fmt in _DATE_FORMATS:
        try:
            parsed = datetime.strptime(text, fmt)
        except ValueError:
            continue
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


# ── Private Functions ────────────────────────────────────────────────────────


def _compute_era(genre: GenreProfile) -> None:
    """Median, IQR and decade shares of the genre's listening-weighted years."""
    recent = genre._recent_years
    years = recent if len(recent) >= ERA_RECENT_MIN_TRACKS else genre._years
    genre.year_median = weighted_quantile(years, 0.5)
    genre.year_q1 = weighted_quantile(years, 0.25)
    genre.year_q3 = weighted_quantile(years, 0.75)
    total = sum(weight for _, weight in years)
    shares: dict[int, float] = {}
    for year, weight in years:
        decade = year // 10 * 10
        shares[decade] = shares.get(decade, 0.0) + weight
    genre.decade_shares = (
        {decade: value / total for decade, value in shares.items()} if total else {}
    )


def _add_to_artist(
    bucket: dict[str, ArtistProfile],
    key: str,
    name: str,
    entry: dict,
    score: float,
    *,
    recent: bool,
) -> None:
    """Accumulate one track into an artist aggregate."""
    artist = bucket.setdefault(key, ArtistProfile(key=key, name=name))
    artist.score += score
    if recent:
        artist.recent_score += score
    artist.track_count += 1
    artist_id = _as_int(entry.get("artist_id"))
    if artist_id and not artist.artist_id:
        artist.artist_id = artist_id
    if score > artist._best_track_score:
        artist._best_track_score = score
        artist.name = name
        deezer_id = _as_int(entry.get("deezer_id"))
        if deezer_id:
            artist.sample_deezer_id = deezer_id


def _played_within(entry: dict, now: datetime, days: int) -> bool:
    played_at = parse_apple_date(entry.get("last_played"))
    return played_at is not None and (now - played_at).days < days


def _played_recently(entry: dict, now: datetime) -> bool:
    """At least one play, last one within GENRE_RECENT_DAYS."""
    if _as_int(entry.get("play_count")) < 1:
        return False
    played_at = parse_apple_date(entry.get("last_played"))
    return played_at is not None and (now - played_at).days < GENRE_RECENT_DAYS


def _as_int(value: object) -> int:
    """Lenient int (None/garbage → 0)."""
    try:
        return int(value or 0)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0
