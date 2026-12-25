"""Metadata resolver — search Deezer, match results, fetch album data + covers.

Central logic shared by §3 (Identifier) and §6 (Import). Handles:
- ISRC lookup + album filter (best approach, tested on 70 real tracks: 100%)
- Title+artist search with multi-pass fuzzy matching (fallback)
- Album data fetch with best cover (iTunes 3000×3000 > Deezer 1000×1000)

All Deezer and iTunes API calls are encapsulated here.
"""

import os
import threading
import time
import urllib.parse
from collections import OrderedDict, deque
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

import requests

from music_manager.core.models import Track
from music_manager.core.normalize import (
    clean_isrc,
    first_artist,
    is_match,
    normalize,
    prepare_title,
)
from music_manager.services.albums import Albums

# ── Constants ────────────────────────────────────────────────────────────────

_DEEZER_BASE = "https://api.deezer.com"
_ITUNES_BASE = "https://itunes.apple.com"
_HEADERS = {"Accept-Language": "en-US,en;q=0.9"}
_REQUEST_DELAY = 0.1  # per-call pacing for the iTunes cover search
_REQUEST_TIMEOUT = 10

# Album tracklists: one page size everywhere, `next` pages followed (bounded)
_TRACKLIST_LIMIT = 100
_TRACKLIST_MAX_PAGES = 20
_LEGACY_TRACKLIST_PAGE = 50  # page size of older caches (truncated big albums)
_PREFETCH_WORKERS = 4  # parallel album fetches (Deezer limiter still applies)

# Cover downloads: https only, known CDNs, bounded size, real image bytes
_COVER_HOSTS = ("dzcdn.net", "mzstatic.com", "deezer.com")
_COVER_MAX_BYTES = 10 * 1024 * 1024
_COVER_CHUNK = 64 * 1024
_COVER_MAX_REDIRECTS = 3
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
_JPEG_MAGIC = b"\xff\xd8\xff"
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
# Deezer allows roughly 50 requests per 5 s window, per IP. A per-call
# sleep only paced a single thread: the recommendation feed fans out over
# nested thread pools and multiplied that rate by its worker count. The
# budget has to be global, so keep it here and leave headroom.
_DEEZER_MAX_CALLS = 45
_DEEZER_PERIOD = 5.0
# A throttled call is worth retrying: the limiter is per-process, so
# concurrent CLI invocations share the quota without sharing the budget.
_DEEZER_TRANSIENT_ATTEMPTS = 3
_DEEZER_RETRY_BACKOFF = 2.0  # seconds, multiplied by the attempt number
_ITUNES_COUNTRY = "US"  # set at startup via configure()
_SESSION = requests.Session()  # connection pooling (1.9x speedup on API calls)

_COMPILATION_ARTISTS = frozenset(
    {
        "various artists",
        "various",
        "compilations",
        "compilation",
        "multi-interpretes",
        "multi interpretes",
        "varios artistas",
        "artisti vari",
        "verschiedene interpreten",
        "original soundtrack",
        "original motion picture soundtrack",
        "bande originale",
        "ost",
    }
)

# These titles describe editorial catch-all collections, not an artist's own
# release. They should remain searchable, but must not be the default choice
# above a proper album edition. This deliberately does *not* include an
# artist's "Greatest Hits": that can still be a legitimate desired release.
_GENERIC_COMPILATION_ALBUM_HINTS = (
    "compilation",
    "various artists",
    "80s hits",
    "90s hits",
    "00s hits",
    "70s hits",
    "60s hits",
    "hits of the",
    "best hits",
    "top hits",
)
_ANTHOLOGY_ALBUM_HINTS = (
    "greatest hits",
    "greatest songs",
    "best of",
    "best songs",
    "anthology",
    "the essential",
    "essentials",
    "all time greatest",
    "very best",
    "collection",
    "ultimate collection",
    "complete collection",
    "complete recordings",
    "definitive collection",
)
_SOUNDTRACK_ALBUM_HINTS = (
    "soundtrack",
    "bande originale",
    "original motion picture",
    "music from the motion picture",
    "music from the film",
    "music from season",
    "music from the series",
    "music from the tv",
    "television series",
    "film score",
    "original score",
)


class _RateLimiter:
    """Sliding-window rate limiter shared by every thread hitting one API.

    ``acquire()`` blocks until the caller fits inside the budget. The window
    is a deque of timestamps rather than a token bucket so a burst that fits
    the quota still goes through at full speed.
    """

    def __init__(self, max_calls: int, period: float) -> None:
        self._max_calls = max(1, max_calls)
        self._period = period
        self._calls: deque[float] = deque()
        self._lock = threading.Lock()

    def acquire(self) -> None:
        """Block until one call fits inside the window, then record it."""
        while True:
            with self._lock:
                now = time.monotonic()
                while self._calls and now - self._calls[0] >= self._period:
                    self._calls.popleft()
                if len(self._calls) < self._max_calls:
                    self._calls.append(now)
                    return
                wait = self._period - (now - self._calls[0])
            time.sleep(max(0.01, wait))


_DEEZER_LIMITER = _RateLimiter(_DEEZER_MAX_CALLS, _DEEZER_PERIOD)
# iTunes pacing is global: prefetch threads share one call per _REQUEST_DELAY
_ITUNES_LIMITER = _RateLimiter(1, _REQUEST_DELAY)

# Circuit breaker: skip requests after N consecutive failures
_CIRCUIT_BREAKER_THRESHOLD = 5
_CIRCUIT_BREAKER_COOLDOWN = 60  # seconds

# Deezer error codes that mean "come back later" rather than "doesn't exist".
# 4 = Quota limit exceeded, 700 = Service busy, 500 = internal error.
_DEEZER_TRANSIENT_CODES = frozenset({4, 500, 700})
_DEEZER_TRANSIENT_HINTS = ("quota", "limit exceeded", "service busy", "try again")
_consecutive_failures = 0
_circuit_open_until = 0.0


def configure(language: str) -> None:
    """Set module-level settings from user config."""
    global _ITUNES_COUNTRY, _HEADERS  # noqa: PLW0603
    _ITUNES_COUNTRY = language.upper() if language else "US"
    lang = language.lower() if language else "en"
    _HEADERS = {"Accept-Language": f"{lang}-{lang.upper()},{lang};q=0.9"}


# ── Result type ──────────────────────────────────────────────────────────────


class DeezerUnavailableError(RuntimeError):
    """Deezer could not answer (network error, outage, circuit breaker open).

    Distinct from "not found": callers must treat it as transient (retry
    later), never as a permanent absence of the track.
    """


class ResolveResult:
    """Outcome of a resolve attempt."""

    def __init__(
        self,
        status: str,
        track: Track | None = None,
        candidates: list[dict] | None = None,
        album_mismatch: bool = False,
    ) -> None:
        self.status = status  # "resolved", "not_found", "ambiguous", "mismatch"
        self.track = track
        self.candidates = candidates or []
        self.album_mismatch = album_mismatch


# ── Entry point ──────────────────────────────────────────────────────────────


def resolve(
    title: str,
    artist: str,
    album: str,
    isrc: str,
    albums_store: Albums,
) -> ResolveResult:
    """Resolve a track via Deezer.

    Strategy (validated on 70 real tracks — 100% auto-resolution):
    1. ISRC → Deezer lookup → filter by album if provided
    2. If ISRC not on Deezer or no ISRC: fallback title+artist search
    """
    # 1. ISRC lookup + album filter (malformed ISRC never reaches a URL)
    isrc = clean_isrc(isrc)
    if isrc:
        result = _resolve_by_isrc(isrc, title, artist, album, albums_store)
        if result:
            _log_resolve_result(title, artist, album, isrc, result, "isrc")
            return result

    # 2. Fallback: title+artist search (multi-pass)
    result = _search_and_match(title, artist, album, albums_store)
    _log_resolve_result(title, artist, album, isrc, result, "search")
    return result


# ── Private Functions ────────────────────────────────────────────────────────


def _resolve_by_isrc(
    isrc: str,
    title: str,
    artist: str,
    album: str,
    albums_store: Albums,
) -> ResolveResult | None:
    """ISRC lookup + album filter.

    ISRC is reliable for the song. If the album differs from CSV, search
    Deezer for the same song on the right album. If not found, use the
    ISRC result anyway (correct song, different album).
    """
    data = deezer_get(f"/track/isrc:{isrc}")
    if not data or "error" in data:
        _log_resolve_detail(
            "isrc_not_on_deezer",
            isrc=isrc,
            title=title,
            artist=artist,
        )
        return None  # ISRC not on Deezer → caller falls back to search

    dz_title = data.get("title", "")
    dz_artist = data.get("artist", {}).get("name", "")
    dz_album_title = data.get("album", {}).get("title", "")

    # Sanity check: does the ISRC point to the right song?
    title_ok = _title_matches(title, dz_title)
    artist_ok = is_match(artist, dz_artist, "artist")
    isrc_is_correct = title_ok or artist_ok

    if not isrc_is_correct:
        # ISRC points to a completely different song → ignore, fallback to search
        _log_resolve_detail(
            "isrc_wrong_song",
            isrc=isrc,
            title=title,
            artist=artist,
            dz_title=dz_title,
            dz_artist=dz_artist,
        )
        return None

    # No album in CSV or album matches → resolved directly
    if not album or normalize(album) == normalize(dz_album_title):
        album_data = fetch_album_with_cover(data.get("album", {}).get("id", 0), albums_store)
        return ResolveResult("resolved", track=build_track(data, album_data))

    # Album differs → search for the same song on the correct album
    better = _search_better_album(title, artist, album, albums_store)
    if better and better.status == "resolved":
        return better

    # Correct album not found → mismatch (user decides)
    album_data = fetch_album_with_cover(data.get("album", {}).get("id", 0), albums_store)
    _log_mismatch(title, artist, album, dz_album_title, isrc, "isrc_album_differs")
    return ResolveResult("mismatch", track=build_track(data, album_data), album_mismatch=True)


def _search_better_album(
    title: str,
    artist: str,
    album: str,
    albums_store: Albums,
) -> ResolveResult | None:
    """Search for the same song on the correct album.

    Two strategies:
    1. Search by track title+artist → filter by album name
    2. Search by album name → find track in tracklist (like v1)
    """
    # Strategy 1: track search, filter by album, prefer exact title
    matches = _search_deezer(title, first_artist(artist))
    album_matches = [
        item
        for item in matches
        if normalize(album) == normalize(item.get("album", {}).get("title", ""))
    ]

    if album_matches:
        # Only use strategy 1 if there's an exact title match
        exact_title = [
            m for m in album_matches if normalize(title) == normalize(m.get("title", ""))
        ]
        if exact_title:
            album_data = fetch_album_with_cover(exact_title[0]["album"]["id"], albums_store)
            return ResolveResult("resolved", track=build_track(exact_title[0], album_data))
        # Soft matches only (Demo, Remix...) → prefer strategy 2 (tracklist)

    # Strategy 2: search album → find track in tracklist
    return _search_in_album(title, artist, album, albums_store)


def _search_in_album(
    title: str,
    artist: str,
    album: str,
    albums_store: Albums,
) -> ResolveResult | None:
    """Search for the album on Deezer, then find the track in its tracklist.

    If multiple editions match, returns ambiguous so the user can choose.
    """
    # Multi-query: full album+artist, then short album+artist
    import re  # noqa: PLC0415

    primary = first_artist(artist)
    clean_album = re.sub(r"[()[\]]", " ", album).strip()
    queries = [
        f"{clean_album} {primary}",
        f"{prepare_title(album)} {primary}",
    ]
    # Dedupe queries
    seen: set[str] = set()
    data_results: list[dict] = []
    for q in queries:
        if q in seen:
            continue
        seen.add(q)
        data = deezer_get(f"/search/album?q={urllib.parse.quote(q)}&limit=10")
        if data:
            data_results.extend(data.get("data", []))

    if not data_results:
        return None

    # Collect all matching albums (dedupe by ID)
    matching_albums = []
    seen_ids: set[int] = set()
    for alb in data_results:
        alb_title = alb.get("title", "")
        alb_artist = alb.get("artist", {}).get("name", "")

        # Album title must match (strict or soft)
        strict = normalize(album) == normalize(alb_title)
        soft = prepare_title(album) == prepare_title(alb_title)
        if not strict and not soft:
            continue
        # Dedupe
        alb_id = alb.get("id", 0)
        if alb_id in seen_ids:
            continue
        # Artist must match (skip for compilations like "Various Artists")
        is_compilation = normalize(alb_artist) in _COMPILATION_ARTISTS
        if not is_compilation and not is_match(first_artist(artist), alb_artist, "artist"):
            continue
        seen_ids.add(alb_id)
        matching_albums.append(alb)

    if not matching_albums:
        return None

    # Exact case-insensitive match first (preserves +, &, etc.)
    exact_ci = [a for a in matching_albums if album.lower() == a.get("title", "").lower()]
    if len(exact_ci) == 1:
        return _find_track_in_album(title, exact_ci[0], albums_store)

    # Fallback: normalize match (strips punctuation)
    exact = [a for a in matching_albums if normalize(album) == normalize(a.get("title", ""))]
    if len(exact) == 1:
        return _find_track_in_album(title, exact[0], albums_store)

    # Multiple editions → find the track in each, let user choose
    candidates = []
    for alb in matching_albums:
        track_result = _find_track_in_album_raw(title, alb, albums_store)
        if track_result:
            candidates.append(track_result)

    if len(candidates) == 1:
        full = deezer_get(f"/track/{candidates[0]['id']}")
        if full and "error" not in full:
            album_data = fetch_album_with_cover(candidates[0].get("album_id", 0), albums_store)
            return ResolveResult("resolved", track=build_track(full, album_data))

    if len(candidates) > 1:
        return ResolveResult("ambiguous", candidates=candidates)

    return None


def _best_track_match(title: str, tracks_list: list[dict]) -> dict | None:
    """Find best matching track: prefer normalize exact, fallback _title_matches."""
    # Pass 1: exact normalize match
    for item in tracks_list:
        if normalize(title) == normalize(item.get("title", "")):
            return item
    # Pass 2: soft match (_title_matches handles parens/dashes)
    for item in tracks_list:
        if _title_matches(title, item.get("title", "")):
            return item
    return None


def _find_track_in_album(title: str, alb: dict, albums_store: Albums) -> ResolveResult | None:
    """Find a track in an album's tracklist and return resolved."""
    tracks_data = get_album_tracklist(alb["id"], albums_store)
    if not tracks_data:
        return None

    match = _best_track_match(title, tracks_data)
    if match:
        full = deezer_get(f"/track/{match['id']}")
        if full and "error" not in full:
            album_data = fetch_album_with_cover(alb["id"], albums_store)
            return ResolveResult("resolved", track=build_track(full, album_data))
    return None


def _find_track_in_album_raw(
    title: str, alb: dict, albums_store: Albums | None = None
) -> dict | None:
    """Find a track in an album's tracklist and return raw dict for candidates."""
    tracks_data = get_album_tracklist(alb["id"], albums_store) if albums_store else None
    if not tracks_data:
        tracklist = deezer_get(f"/album/{alb['id']}/tracks?limit=50")
        tracks_data = tracklist.get("data", []) if tracklist else []
    if not tracks_data:
        return None

    match = _best_track_match(title, tracks_data)
    if not match:
        return None

    # Enrich with album info for display in review (copy to avoid mutating cache)
    match = {
        **match,
        "album": {
            "id": alb["id"],
            "title": alb.get("title", ""),
            "nb_tracks": alb.get("nb_tracks", 0),
        },
        "album_id": alb["id"],
    }
    return match


def _title_matches(csv_title: str, dz_title: str) -> bool:
    """Check if titles match: is_match OR same normalize (handles - vs () variants)."""
    if is_match(csv_title, dz_title, "title"):
        return True
    return normalize(csv_title) == normalize(dz_title)


def _search_deezer(title: str, artist: str) -> list[dict]:
    """Search Deezer and return matches filtered by title+artist."""
    if artist:
        query = f'track:"{title}" artist:"{artist}"'
    else:
        query = f'track:"{title}"'
    data = deezer_get(f"/search/track?q={urllib.parse.quote(query)}&limit=15")
    if not data:
        return []

    matches = []
    for item in data.get("data", []):
        dz_title = item.get("title", "")
        dz_artist = item.get("artist", {}).get("name", "")
        if _title_matches(title, dz_title) and (
            not artist or is_match(artist, dz_artist, "artist")
        ):
            matches.append(item)
    return matches


def _search_and_match(
    title: str,
    artist: str,
    album: str,
    albums_store: Albums,
) -> ResolveResult:
    """Fallback: search Deezer by title+artist, multi-pass.

    Pass 1: structured query track+artist (strict thresholds 85/90)
    Pass 2: first_artist only (strips feat/ft)
    Pass 3: free text query (catches localization)
    """
    raw_total = 0  # total raw Deezer results before our filter (pass 3 only)

    # Pass 1: full artist
    matches = _search_deezer(title, artist)

    # Pass 2: first artist only
    if not matches:
        primary = first_artist(artist)
        if primary != artist:
            matches = _search_deezer(title, primary)

    # Pass 3: free text query, lower artist threshold (60%)
    if not matches:
        primary = first_artist(artist)
        query = f"{title} {primary}"
        data = deezer_get(f"/search/track?q={urllib.parse.quote(query)}&limit=15")
        if data:
            raw_results = data.get("data", [])
            raw_total = len(raw_results)
            for item in raw_results:
                dz_title = item.get("title", "")
                dz_artist = item.get("artist", {}).get("name", "")
                if is_match(title, dz_title, "title") and is_match(
                    primary, dz_artist, "artist", threshold=60.0
                ):
                    matches.append(item)

    if not matches:
        _log_search_empty(title, artist, album, raw_total)
        return ResolveResult("not_found")

    # Filter by album if provided — prefer exact case-insensitive over normalize
    if album:
        # Exact match (preserves +, &, etc.)
        album_matches = [
            item
            for item in matches
            if album.lower() == item.get("album", {}).get("title", "").lower()
        ]
        # Fallback: normalize match
        if not album_matches:
            album_matches = [
                item
                for item in matches
                if normalize(album) == normalize(item.get("album", {}).get("title", ""))
            ]

        if album_matches:
            # Prefer exact title match (avoids Demo/Remix when original exists)
            exact_title = [
                m for m in album_matches if normalize(title) == normalize(m.get("title", ""))
            ]
            if len(exact_title) == 1:
                full = _enrich_track_data(exact_title[0])
                album_data = fetch_album_with_cover(
                    full.get("album", {}).get("id", 0), albums_store
                )
                return ResolveResult("resolved", track=build_track(full, album_data))
            if len(exact_title) > 1:
                return ResolveResult("ambiguous", candidates=exact_title)

            # No exact title but album matches → try tracklist search first
            better = _search_in_album(title, artist, album, albums_store)
            if better:
                return better

            # Fallback to first album match (Demo/Remix)
            if len(album_matches) == 1:
                full = _enrich_track_data(album_matches[0])
                album_data = fetch_album_with_cover(
                    full.get("album", {}).get("id", 0), albums_store
                )
                return ResolveResult("resolved", track=build_track(full, album_data))
            return ResolveResult("ambiguous", candidates=album_matches)

        # 0 album match in track search → try album search
        better = _search_in_album(title, artist, album, albums_store)
        if better:
            return better

        # Still no match → mismatch or ambiguous
        if len(matches) == 1:
            full = _enrich_track_data(matches[0])
            dz_alb = full.get("album", {}).get("title", "")
            album_data = fetch_album_with_cover(full.get("album", {}).get("id", 0), albums_store)
            _log_mismatch(title, artist, album, dz_alb, "", "search_album_differs")
            return ResolveResult(
                "mismatch",
                track=build_track(full, album_data),
                album_mismatch=True,
            )
        return ResolveResult("ambiguous", candidates=matches)

    # No album provided
    if len(matches) == 1:
        full = _enrich_track_data(matches[0])
        album_data = fetch_album_with_cover(full.get("album", {}).get("id", 0), albums_store)
        return ResolveResult("resolved", track=build_track(full, album_data))
    return ResolveResult("ambiguous", candidates=matches)


# ── Album + Cover ──────────────────────────────────────────────────────────


def _pick_best_cover(deezer_url: str, itunes_url: str) -> str:
    """Compare Deezer and iTunes covers by real dimensions, return the best URL.

    Prefers square covers. Among square (or among non-square), picks largest.
    Falls back to iTunes if both fail or are equal.
    """
    if not deezer_url:
        return itunes_url
    if not itunes_url:
        return deezer_url

    dw, dh = get_remote_cover_dimensions(deezer_url)
    iw, ih = get_remote_cover_dimensions(itunes_url)

    # Both failed → default to iTunes (historically the preferred source)
    if dw == 0 and iw == 0:
        return itunes_url
    # Single source failed → use the one with known-good dimensions
    if dw == 0:
        return itunes_url
    if iw == 0:
        return deezer_url

    d_square = dw == dh
    i_square = iw == ih

    # One square, one not → prefer square
    if i_square and not d_square:
        return itunes_url
    if d_square and not i_square:
        return deezer_url

    # Both same squareness → pick largest (by area)
    if dw * dh > iw * ih:
        return deezer_url
    return itunes_url


def fetch_album_with_cover(album_id: int, albums_store: Albums) -> dict:
    """Fetch album data from Deezer + best cover from iTunes. Cache in albums_store."""
    if not album_id:
        return {}
    cached = albums_store.get(album_id)
    # v1.4.0 cached Deezer-only covers under `cover_hd: False` for the
    # recommendation cards. That feature is gone, but those degraded entries
    # are still on disk and must be upgraded on first use instead of being
    # served as-is. A missing key predates the flag and means HD.
    if cached and cached.get("cover_hd", True):
        return cached

    album_data = deezer_get(f"/album/{album_id}")
    if not album_data or "error" in album_data:
        return {}

    result = _album_fields(album_id, album_data)
    result["cover_hd"] = True
    deezer_cover = result["cover_url"]

    try:
        itunes_cover = _itunes_cover(
            result["title"],
            result["artist"],
            year=result["year"],
            total_tracks=result["total_tracks"],
        )
        if itunes_cover:
            result["cover_url"] = _pick_best_cover(deezer_cover, itunes_cover)
    except Exception as exc:  # noqa: BLE001
        from music_manager.core.logger import log_event  # noqa: PLC0415

        log_event("cover_fetch_failed", album=result.get("title", ""), error=str(exc))

    albums_store.put(album_id, result)
    return result


def _album_fields(album_id: int, album_data: dict) -> dict:
    """Flatten a Deezer /album response into the shape stored in albums.json."""
    genres = album_data.get("genres", {}).get("data", [])
    return {
        "id": album_id,
        "title": album_data.get("title", ""),
        "artist": album_data.get("artist", {}).get("name", ""),
        "album_artist": album_data.get("artist", {}).get("name", ""),
        "genre": genres[0]["name"] if genres else "",
        "year": (album_data.get("release_date") or "")[:4],
        "release_date": album_data.get("release_date", ""),
        "total_tracks": album_data.get("nb_tracks", 0),
        "total_discs": album_data.get("nb_disk", 0),
        "cover_url": album_data.get("cover_xl", ""),
    }


def _itunes_cover(album_title: str, artist: str, year: str = "", total_tracks: int = 0) -> str:
    """Search iTunes for a high-res album cover. Returns URL or empty string.

    Uses year and track count to disambiguate albums with the same name.
    """
    try:
        _ITUNES_LIMITER.acquire()
        response = _SESSION.get(
            f"{_ITUNES_BASE}/search",
            params={
                "term": f"{album_title} {artist}",
                "media": "music",
                "entity": "album",
                "limit": 5,
                "country": _ITUNES_COUNTRY,
            },
            timeout=_REQUEST_TIMEOUT,
        )
        if response.status_code != 200:
            return ""
        results = response.json().get("results", [])
        name_matches = [
            item
            for item in results
            if normalize(item.get("collectionName", "")) == normalize(album_title)
        ]
        # Disambiguate: year+tracks > tracks alone > year alone > first
        best = None
        for item in name_matches:
            item_year = item.get("releaseDate", "")[:4]
            item_tracks = item.get("trackCount", 0)
            # Best: both year AND track count match
            if year and total_tracks and item_year == year and item_tracks == total_tracks:
                best = item
                break
        if not best:
            # Fallback: track count match (most reliable discriminator)
            for item in name_matches:
                if total_tracks and item.get("trackCount", 0) == total_tracks:
                    best = item
                    break
        if not best:
            # Fallback: year match
            for item in name_matches:
                if year and item.get("releaseDate", "")[:4] == year:
                    best = item
                    break
        if not best:
            if not name_matches:
                return ""
            best = name_matches[0]
        artwork = best.get("artworkUrl100", "")
        return artwork.replace("100x100bb", "3000x3000bb") if artwork else ""
    except (requests.ConnectionError, requests.Timeout, requests.HTTPError):
        pass
    return ""


# ── Track builder ──────────────────────────────────────────────────────────


def get_album_tracklist(album_id: int, albums_store: Albums | None) -> list[dict]:
    """Get the full album tracklist (all pages), cached in albums_store.

    A cached list shorter than the album's known ``total_tracks`` (cached by
    older versions with a 50-track page) is refetched once.
    """
    album_data = albums_store.get(album_id) if albums_store else None
    if album_data and "_tracklist" in album_data and not _is_truncated(album_data):
        return album_data["_tracklist"]

    fetched = _fetch_tracklist_pages(album_id)
    if fetched is None:
        return album_data.get("_tracklist", []) if album_data else []

    tracks_data, complete = fetched
    if albums_store and album_data:
        _store_tracklist(album_data, tracks_data, complete)
        albums_store.put(album_id, album_data)
    return tracks_data


def prefetch_albums(
    album_ids: list[int],
    albums_store: Albums,
    on_progress: Callable[[int, int], None] | None,
) -> None:
    """Fetch album data + full tracklists for many albums in parallel.

    Network work runs in a thread pool; tracklists are merged into
    albums_store from the calling thread (one put per album).
    """
    if not album_ids:
        return

    def _fetch_one(album_id: int) -> tuple[int, dict, tuple[list[dict], bool] | None]:
        data = fetch_album_with_cover(album_id, albums_store)
        if not data or ("_tracklist" in data and not _is_truncated(data)):
            return album_id, data, None
        return album_id, data, _fetch_tracklist_pages(album_id)

    total = len(album_ids)
    done = 0
    with ThreadPoolExecutor(max_workers=_PREFETCH_WORKERS) as pool:
        futures = [pool.submit(_fetch_one, album_id) for album_id in album_ids]
        for future in as_completed(futures):
            album_id, data, fetched = future.result()
            if data and fetched is not None:
                _store_tracklist(data, fetched[0], fetched[1])
                albums_store.put(album_id, data)
            done += 1
            if on_progress:
                on_progress(done, total)


def _enrich_track_data(search_item: dict) -> dict:
    """Fetch full track data from /track/{id} if search result is incomplete."""
    if search_item.get("track_position") is not None:
        return search_item  # already complete
    track_id = search_item.get("id", 0)
    if not track_id:
        return search_item
    full = deezer_get(f"/track/{track_id}")
    return full if (full and "error" not in full) else search_item


def build_track(deezer_data: dict, album_data: dict) -> Track:
    """Build a Track from Deezer track response + album data."""
    artist_data = deezer_data.get("artist") or {}
    raw_artist_id = artist_data.get("id", 0)
    return Track(
        isrc=(deezer_data.get("isrc") or "").upper(),
        title=deezer_data.get("title", ""),
        artist=artist_data.get("name", ""),
        album=album_data.get("title", "") or deezer_data.get("album", {}).get("title", ""),
        album_id=deezer_data.get("album", {}).get("id", 0) or album_data.get("id", 0),
        genre=album_data.get("genre", ""),
        release_date=album_data.get("release_date", ""),
        track_number=deezer_data.get("track_position"),
        total_tracks=album_data.get("total_tracks"),
        disk_number=deezer_data.get("disk_number", 1),
        total_discs=album_data.get("total_discs", 0),
        album_artist=album_data.get("album_artist", ""),
        duration=deezer_data.get("duration", 0),
        explicit=deezer_data.get("explicit_lyrics", False),
        cover_url=album_data.get("cover_url", ""),
        preview_url=deezer_data.get("preview", ""),
        deezer_id=deezer_data.get("id", 0),
        artist_id=raw_artist_id if isinstance(raw_artist_id, int) else 0,
    )


# ── HTTP helpers ────────────────────────────────────────────────────────────


def http_get(url: str, timeout: int = _REQUEST_TIMEOUT, **kwargs: Any) -> requests.Response:
    """HTTP GET using the shared session (connection pooling).

    All modules should use this instead of raw ``requests.get()``. A custom
    ``headers=`` kwarg overrides the module default (``_HEADERS``); otherwise
    the default is used.
    """
    if "headers" not in kwargs:
        kwargs["headers"] = _HEADERS
    return _SESSION.get(url, timeout=timeout, **kwargs)


def search_itunes_covers(album_title: str, artist: str) -> list[dict]:
    """Search iTunes for album covers matching album + artist.

    Returns list of dicts: {url, thumbnail, year, track_count, artist, album}.
    """
    from music_manager.core.normalize import is_match  # noqa: PLC0415

    if not album_title:
        return []

    norm_album = normalize(album_title)
    primary = first_artist(artist)

    try:
        _ITUNES_LIMITER.acquire()
        response = http_get(
            f"{_ITUNES_BASE}/search",
            params={
                "term": f"{album_title} {primary}",
                "media": "music",
                "entity": "album",
                "limit": 15,
                "country": _ITUNES_COUNTRY,
            },
        )
        if response.status_code != 200:
            return []

        results: list[dict] = []
        seen_urls: set[str] = set()
        for item in response.json().get("results", []):
            norm_coll = normalize(item.get("collectionName", ""))
            if norm_album != norm_coll and not norm_coll.startswith(norm_album):
                continue
            itunes_artist = item.get("artistName", "")
            if not is_match(primary, itunes_artist, "artist"):
                continue
            artwork = item.get("artworkUrl100", "")
            if not artwork:
                continue
            url_3k = artwork.replace("100x100bb", "3000x3000bb")
            if url_3k in seen_urls:
                continue
            seen_urls.add(url_3k)
            results.append(
                {
                    "url": url_3k,
                    "thumbnail": artwork.replace("100x100bb", "300x300bb"),
                    "year": item.get("releaseDate", "")[:4],
                    "track_count": item.get("trackCount", 0),
                    "artist": itunes_artist,
                    "album": item.get("collectionName", ""),
                }
            )
        return results
    except Exception as exc:  # noqa: BLE001
        from music_manager.core.logger import log_event  # noqa: PLC0415

        log_event("search_itunes_covers_failed", error=str(exc))
        return []


# ── Public helpers (used by modify_track) ─────────────────────────────────


def resolve_by_id(deezer_id: int, albums_store: Albums) -> Track | None:
    """Resolve a track from its Deezer ID. Returns Track or None."""
    data = deezer_get(f"/track/{deezer_id}")
    if not data or "error" in data:
        return None
    album_id = data.get("album", {}).get("id", 0)
    album_data = fetch_album_with_cover(album_id, albums_store)
    return build_track(data, album_data)


def resolve_by_isrc(isrc: str, albums_store: Albums) -> Track | None:
    """Resolve a Track from a known-good ISRC. No title/artist validation.

    Designed for the widget CLI where the ISRC was just picked from a Deezer
    search the user explicitly confirmed. Returns ``None`` if Deezer can't
    find the ISRC (or it is malformed). Raises ``DeezerUnavailableError``
    when Deezer can't answer (network, outage, circuit breaker open) — a
    transient condition, not "not found".
    """
    clean = clean_isrc(isrc)
    if not clean:
        return None
    outcome, data = _deezer_fetch(f"/track/isrc:{clean}")
    if outcome == "unavailable":
        raise DeezerUnavailableError(f"Deezer unavailable for ISRC {clean}")
    if not data or "error" in data:
        return None
    album_id = data.get("album", {}).get("id", 0)
    album_data = fetch_album_with_cover(album_id, albums_store)
    return build_track(data, album_data)


def is_soundtrack_album(title: str) -> bool:
    """Return whether a release looks like an official film/TV soundtrack."""
    name = normalize(title)
    return any(hint in name for hint in _SOUNDTRACK_ALBUM_HINTS)


def is_unwanted_collection_album(
    title: str,
    album_artist: str = "",
    *,
    preserve_soundtracks: bool = True,
) -> bool:
    """Return whether a release is a generic compilation or anthology.

    Soundtracks are intentionally protected by default: a multi-artist film
    release is often the artistically correct home for a score or soundtrack
    cue, unlike an editorial decade collection.
    """
    name = normalize(title)
    artist = normalize(album_artist)
    if preserve_soundtracks and is_soundtrack_album(title):
        return False
    if artist in _COMPILATION_ARTISTS:
        return True
    if any(hint in name for hint in _GENERIC_COMPILATION_ALBUM_HINTS):
        return True
    if any(hint in name for hint in _ANTHOLOGY_ALBUM_HINTS):
        return True
    # French and English decade collections, e.g. "Années 80" / "80s".
    return any(marker in name for marker in ("annees 80", "annees 90", "80s", "90s"))


def _is_generic_compilation_album(album: dict) -> bool:
    """Compatibility wrapper for raw Deezer ``album`` payloads."""
    artist_obj = album.get("artist") or {}
    artist_name = artist_obj.get("name", "") if isinstance(artist_obj, dict) else artist_obj
    return is_unwanted_collection_album(str(album.get("title") or ""), str(artist_name or ""))


def search_deezer_free(query: str, limit: int = 10) -> list[dict]:
    """Free-text Deezer search — no title/artist filtering.

    Designed for the Übersicht widget where the user types a single string
    ("billie eilish bad guy") and expects ranked matches. Returns raw Deezer
    track dicts (each contains ``id``, ``title``, ``isrc``, ``preview``,
    ``artist``, ``album``). Empty list on missing query or Deezer failure.
    """
    cleaned = (query or "").strip()
    if not cleaned:
        return []
    capped = max(1, min(limit, 50))  # protect Deezer + our caches
    encoded = urllib.parse.quote(cleaned)
    data = deezer_get(f"/search/track?q={encoded}&limit={capped}")
    if not data:
        return []
    raw = data.get("data", [])
    if not isinstance(raw, list):
        return []

    # Deezer already supplies a relevance order, so preserve it within each
    # group. Generic compilations are merely moved below normal releases —
    # never removed — so a user can still explicitly choose one.
    return sorted(
        raw,
        key=lambda item: _is_generic_compilation_album(item.get("album") or {}),
    )


def search_deezer_playlists(query: str, limit: int = 10) -> list[dict]:
    """Free-text Deezer playlist search.

    Designed for the Übersicht widget when the user toggles to "Playlists"
    mode. Returns raw Deezer playlist dicts (``id``, ``title``, ``nb_tracks``,
    ``picture_medium``, ``user`` …). Empty list on missing query or failure.
    """
    cleaned = (query or "").strip()
    if not cleaned:
        return []
    capped = max(1, min(limit, 50))
    encoded = urllib.parse.quote(cleaned)
    data = deezer_get(f"/search/playlist?q={encoded}&limit={capped}")
    if not data:
        return []
    raw = data.get("data", [])
    return raw if isinstance(raw, list) else []


def fetch_playlist_preview(playlist_id: int, max_tracks: int = 500) -> dict:
    """Resolve a Deezer playlist into preview-ready track metadata.

    Output shape::

        {"name": str, "creator": str, "nb_tracks": int,
         "tracks": [{"isrc": str, "title": str, "artist": str,
                     "cover_url": str}, ...],
         "skipped_no_isrc": int}

    The playlist endpoint returns lite tracks (title/artist/cover always
    present; ``isrc`` sometimes absent), so a ``/track/{id}`` hop is performed
    when ISRC is missing. Tracks that ultimately have no ISRC are dropped
    (counted in ``skipped_no_isrc``) so the preview only contains importable
    items. Original playlist order preserved, ISRCs deduplicated (first wins).
    ``max_tracks`` is a hard cap to protect against giant playlists.
    """
    if not playlist_id or playlist_id <= 0:
        return _empty_playlist_preview()

    meta = deezer_get(f"/playlist/{playlist_id}")
    if not meta:
        return _empty_playlist_preview()

    name = str(meta.get("title") or "")
    creator = str((meta.get("creator") or {}).get("name") or "")
    nb_tracks = int(meta.get("nb_tracks") or 0)
    cover_url = str(
        meta.get("picture_xl")
        or meta.get("picture_big")
        or meta.get("picture_medium")
        or meta.get("picture")
        or ""
    )

    tracks: list[dict] = []
    seen: set[str] = set()
    skipped = 0
    collected = 0
    index = 0
    page_size = 100

    while collected < max_tracks:
        page = deezer_get(f"/playlist/{playlist_id}/tracks?index={index}&limit={page_size}")
        if not page:
            break
        items = page.get("data") or []
        if not isinstance(items, list) or not items:
            break

        for item in items:
            if collected >= max_tracks:
                break
            collected += 1
            entry = _build_playlist_track_entry(item)
            if not entry["isrc"]:
                skipped += 1
                continue
            if entry["isrc"] in seen:
                continue
            seen.add(entry["isrc"])
            tracks.append(entry)

        # Stop when Deezer signals no further page.
        if not page.get("next"):
            break
        index += page_size

    return {
        "name": name,
        "creator": creator,
        "nb_tracks": nb_tracks,
        "cover_url": cover_url,
        "tracks": tracks,
        "skipped_no_isrc": skipped,
    }


def _empty_playlist_preview() -> dict:
    """Default empty shape returned by ``fetch_playlist_preview``."""
    return {
        "name": "",
        "creator": "",
        "nb_tracks": 0,
        "cover_url": "",
        "tracks": [],
        "skipped_no_isrc": 0,
    }


def _build_playlist_track_entry(item: dict) -> dict:
    """Project a Deezer playlist-track dict onto the preview schema."""
    artist_obj = item.get("artist") or {}
    album_obj = item.get("album") or {}
    cover = album_obj.get("cover_medium") or album_obj.get("cover") or ""
    return {
        "isrc": _extract_isrc(item),
        # Keep the precise Deezer edition until import. The same ISRC can be
        # present on a single, an album and several compilations.
        "deezer_id": int(item.get("id") or 0),
        "title": str(item.get("title") or ""),
        "artist": str(artist_obj.get("name") or ""),
        "cover_url": str(cover),
        "preview_url": str(item.get("preview") or ""),
    }


def _extract_isrc(track_item: dict) -> str:
    """Return uppercase ISRC for a playlist track, with /track/{id} fallback."""
    inline = str(track_item.get("isrc") or "").strip().upper()
    if inline:
        return inline
    track_id = track_item.get("id") or 0
    if not track_id:
        return ""
    full = deezer_get(f"/track/{track_id}")
    if not full:
        return ""
    return str(full.get("isrc") or "").strip().upper()


def search_editions(title: str, artist: str) -> list[dict]:
    """Search Deezer for alternative editions of a track (different ISRCs).

    Searches with full title AND base title (stripped parens) to find
    all versions (studio, live, remastered, demo, etc.).

    Returns list of dicts: {deezer_id, title, artist, album, isrc,
    total_tracks, preview, album_id}.
    """
    primary = first_artist(artist)
    base_title = prepare_title(title)
    norm_title = normalize(title)

    # Search with both full title and base title
    queries = [f'{primary} "{title}"']
    prep = prepare_title(title)
    if prep != norm_title:
        # Base title differs (has parens stripped) → search both
        # Reconstruct readable base from prepare_title
        import re  # noqa: PLC0415

        stripped = re.sub(r"\s*[\(\[][^)\]]*[\)\]]\s*", " ", title).strip()
        if normalize(stripped) != norm_title:
            queries.append(f'{primary} "{stripped}"')

    results: list[dict] = []
    seen_isrc: set[str] = set()

    for query in queries:
        data = deezer_get(
            f"/search/track?q={urllib.parse.quote(query)}&limit=15",
        )
        if not data:
            continue

        for item in data.get("data", []):
            isrc = (item.get("isrc", "") or "").upper()
            if not isrc or isrc in seen_isrc:
                continue
            # Match: exact normalize OR same base title
            item_title = item.get("title", "")
            if normalize(item_title) != norm_title and prepare_title(item_title) != base_title:
                continue
            # A title alone is too weak: covers of famous songs otherwise
            # show up as editions. The query already contains the artist, so
            # enforce it here as the standard resolver does elsewhere.
            if not is_match(primary, item.get("artist", {}).get("name", ""), "artist"):
                continue
            seen_isrc.add(isrc)
            alb = item.get("album", {})
            results.append(
                {
                    "deezer_id": item.get("id", 0),
                    "title": item_title,
                    "artist": item.get("artist", {}).get("name", ""),
                    "album": alb.get("title", ""),
                    "album_artist": alb.get("artist", {}).get("name", ""),
                    "isrc": isrc,
                    "total_tracks": alb.get("nb_tracks", 0),
                    "preview": item.get("preview", ""),
                    "album_id": alb.get("id", 0),
                }
            )

    # Studio/original releases lead the picker; generic decade collections
    # remain available at the end instead of being silently discarded.
    return sorted(
        results,
        key=lambda item: (
            _is_generic_compilation_album(
                {"title": item.get("album", ""), "artist": item.get("album_artist", "")}
            ),
            normalize(item.get("title", "")) != norm_title,
        ),
    )


def search_album_editions(
    album_title: str,
    artist: str,
    albums_store: Albums | None = None,
) -> list[dict]:
    """Search Deezer for alternative editions of an album.

    Returns list of dicts: {album_id, title, artist, nb_tracks, year}.
    """
    import re  # noqa: PLC0415

    primary = first_artist(artist)
    clean = re.sub(r"[()[\]]", " ", album_title).strip()
    queries = [f"{clean} {primary}", f"{prepare_title(album_title)} {primary}"]

    seen_ids: set[int] = set()
    results: list[dict] = []
    seen_q: set[str] = set()

    for q in queries:
        if q in seen_q:
            continue
        seen_q.add(q)
        data = deezer_get(f"/search/album?q={urllib.parse.quote(q)}&limit=10")
        if not data:
            continue
        for alb in data.get("data", []):
            alb_id = alb.get("id", 0)
            if alb_id in seen_ids:
                continue
            alb_title = alb.get("title", "")
            alb_artist = alb.get("artist", {}).get("name", "")
            # Album title must match
            if not (
                normalize(album_title) == normalize(alb_title)
                or prepare_title(album_title) == prepare_title(alb_title)
            ):
                continue
            # Album editions must belong to the same artist. Accepting
            # "Various Artists" here is what previously made 80s-style
            # compilations appear as plausible replacement albums.
            is_compilation = _is_generic_compilation_album(alb)
            if is_compilation or not is_match(primary, alb_artist, "artist"):
                continue
            seen_ids.add(alb_id)
            cached = albums_store.get(alb_id) if albums_store else None
            results.append(
                {
                    "album_id": alb_id,
                    "title": alb_title,
                    "artist": alb_artist,
                    "nb_tracks": alb.get("nb_tracks", 0),
                    "year": (cached or {}).get("year", ""),
                }
            )

    # Missing years fetched in parallel (one /album call each, cached)
    missing = [item for item in results if not item["year"]]
    if missing:
        with ThreadPoolExecutor(max_workers=_PREFETCH_WORKERS) as pool:
            years = pool.map(_album_year, [item["album_id"] for item in missing])
            for item, year in zip(missing, years, strict=True):
                item["year"] = year

    # Keep an artist's plain/original album ahead of named reissues while
    # preserving Deezer's order among otherwise equivalent editions.
    return sorted(
        results,
        key=lambda item: (
            normalize(item.get("title", "")) != normalize(album_title),
            _is_named_reissue(item.get("title", "")),
        ),
    )


def _album_year(album_id: int) -> str:
    """Release year of a Deezer album ("" if unknown)."""
    album_data = deezer_get(f"/album/{album_id}")
    return (album_data.get("release_date") or "")[:4] if album_data else ""


def _is_truncated(album_data: dict) -> bool:
    """True when a cached tracklist is (probably) missing pages.

    A partial fetch (a later page failed) is always refetched. Otherwise only
    lists of exactly one page size (50 legacy, 100 current) for bigger albums
    qualify (a shorter list usually means region-unavailable tracks). Fully
    paginated lists carry ``_tracklist_complete``: never refetched.
    """
    if album_data.get("_tracklist_complete"):
        return False
    if album_data.get("_tracklist_partial"):
        return True
    total = album_data.get("total_tracks")
    tracklist = album_data.get("_tracklist")
    return (
        isinstance(total, int)
        and isinstance(tracklist, list)
        and len(tracklist) in (_LEGACY_TRACKLIST_PAGE, _TRACKLIST_LIMIT)
        and total > len(tracklist)
    )


def _store_tracklist(album_data: dict, tracks_data: list[dict], complete: bool) -> None:
    """Cache a tracklist with its completeness flag (partial → refetched later)."""
    album_data["_tracklist"] = tracks_data
    album_data["_tracklist_complete"] = complete
    if complete:
        album_data.pop("_tracklist_partial", None)
    else:
        album_data["_tracklist_partial"] = True


def _fetch_tracklist_pages(album_id: int) -> tuple[list[dict], bool] | None:
    """Fetch every page of /album/{id}/tracks → (tracks, complete).

    None if the first page fails; complete=False when a later page failed or
    the page bound was hit. Only ``next`` URLs on api.deezer.com are followed.
    """
    endpoint = f"/album/{album_id}/tracks?limit={_TRACKLIST_LIMIT}"
    tracks_data: list[dict] = []
    for page in range(_TRACKLIST_MAX_PAGES):
        payload = deezer_get(endpoint)
        if not payload:
            return None if page == 0 else (tracks_data, False)
        tracks_data.extend(payload.get("data", []))
        next_url = str(payload.get("next") or "")
        if not next_url.startswith(f"{_DEEZER_BASE}/"):
            return tracks_data, True
        endpoint = next_url[len(_DEEZER_BASE) :]
    return tracks_data, False


def _is_named_reissue(title: str) -> bool:
    """Return True for suffixes that usually denote a secondary reissue."""
    name = normalize(title)
    return any(
        marker in name
        for marker in (
            "deluxe",
            "remaster",
            "anniversary",
            "expanded",
            "special edition",
            "bonus edition",
        )
    )


def get_remote_cover_dimensions(cover_url: str) -> tuple[int, int]:
    """Fetch first bytes from a cover URL to read image dimensions.

    Uses Range header (4KB) with streaming — reads one chunk only.
    Returns (width, height) or (0, 0) on failure.
    """
    from music_manager.services.tagger import parse_image_dimensions  # noqa: PLC0415

    if not cover_url:
        return (0, 0)
    try:
        response = _get_cover_response(cover_url, {**_HEADERS, "Range": "bytes=0-4095"})
        if response is None:
            return (0, 0)
        response.raise_for_status()
        chunk = next(response.iter_content(chunk_size=4096), b"")
        response.close()
        return parse_image_dimensions(chunk)
    except (requests.ConnectionError, requests.Timeout, requests.HTTPError, OSError):
        return (0, 0)


def download_cover_file(cover_url: str, tmp_dir: str, name: str = "modify") -> str:
    """Download a cover image to tmp_dir. Returns file path or empty string.

    https only, from known CDNs (Deezer, Apple), streamed with a size cap,
    written to ``.part`` then renamed once the bytes are a real JPEG/PNG — a
    corrupt or HTML body never lands where the album's tracks would reuse it.
    """
    if not cover_url or not _is_trusted_cover_url(cover_url):
        if cover_url:
            _log_cover_refused(cover_url, "untrusted_url")
        return ""
    part_path = ""
    try:
        response = _get_cover_response(cover_url, None)
        if response is None:
            _log_cover_refused(cover_url, "redirect_refused")
            return ""
        response.raise_for_status()
        final_url = getattr(response, "url", cover_url)
        if isinstance(final_url, str) and not _is_trusted_cover_url(final_url):
            _log_cover_refused(final_url, "redirected")
            return ""
        os.makedirs(tmp_dir, exist_ok=True)
        part_path = os.path.join(tmp_dir, f"{name}.part")
        size = 0
        head = b""
        with open(part_path, "wb") as file_handle:
            for chunk in response.iter_content(chunk_size=_COVER_CHUNK):
                size += len(chunk)
                if size > _COVER_MAX_BYTES:
                    raise ValueError("cover too large")
                if len(head) < 8:
                    head += chunk[: 8 - len(head)]
                file_handle.write(chunk)
        if head.startswith(_PNG_MAGIC):
            ext = ".png"
        elif head.startswith(_JPEG_MAGIC):
            ext = ".jpg"
        else:
            raise ValueError("not an image")
        path = os.path.join(tmp_dir, f"{name}{ext}")
        os.replace(part_path, path)
        return path
    except (requests.RequestException, OSError, ValueError) as exc:
        if part_path:
            try:
                os.remove(part_path)
            except OSError:
                pass
        _log_cover_refused(cover_url, type(exc).__name__)
        return ""


def _is_trusted_cover_url(url: str) -> bool:
    """https + host under one of the known cover CDNs."""
    parsed = urllib.parse.urlparse(url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or not host:
        return False
    return any(host == domain or host.endswith(f".{domain}") for domain in _COVER_HOSTS)


def _get_cover_response(url: str, headers: dict | None) -> requests.Response | None:
    """GET a cover with redirects followed by hand, each hop validated first.

    None when the URL or a redirect target isn't a trusted cover CDN, or after
    ``_COVER_MAX_REDIRECTS`` hops. Network errors propagate (RequestException).
    """
    current = url
    for _hop in range(_COVER_MAX_REDIRECTS + 1):
        if not _is_trusted_cover_url(current):
            return None
        response = _SESSION.get(
            current,
            timeout=_REQUEST_TIMEOUT,
            stream=True,
            allow_redirects=False,
            headers=headers,
        )
        if response.status_code not in _REDIRECT_STATUSES:
            return response
        location = str(response.headers.get("Location") or "")
        response.close()
        current = urllib.parse.urljoin(current, location)
    return None


def _log_cover_refused(url: str, reason: str) -> None:
    """Log a cover download that was refused or failed."""
    from music_manager.core.logger import log_event  # noqa: PLC0415

    log_event("cover_download_refused", url=url[:200], reason=reason)


# ── HTTP ───────────────────────────────────────────────────────────────────


_API_CACHE: OrderedDict[str, dict | None] = OrderedDict()  # true LRU
_CACHE_LOCK = threading.Lock()
_CACHE_MAX_SIZE = 2000


def clear_api_cache() -> None:
    """Clear in-memory API cache. Call at start of major operations."""
    with _CACHE_LOCK:
        _API_CACHE.clear()


def deezer_get(endpoint: str) -> dict | None:
    """GET a Deezer API endpoint. Returns parsed JSON or None.

    Uses in-memory cache (LRU-bounded) to avoid redundant calls.
    Thread-safe via _CACHE_LOCK. Circuit breaker after consecutive failures.

    Transient answers (quota, service busy) are retried with a short backoff
    before counting against the breaker: the rate limiter is per-process, so
    two CLI invocations launched back to back each think they own the whole
    Deezer budget and the second one gets throttled through no fault of its
    own. Deezer's quota window is a few seconds — waiting beats giving up.
    """
    return _deezer_fetch(endpoint)[1]


def deezer_get_checked(endpoint: str) -> tuple[str, dict | None]:
    """Same as ``deezer_get`` but says why there's no data.

    Returns ("ok", data), ("not_found", None) or ("unavailable", None) —
    network error, outage, quota exhausted or open circuit breaker. Callers
    reporting to the user must not present an outage as "not on Deezer".
    """
    return _deezer_fetch(endpoint)


def _deezer_fetch(endpoint: str) -> tuple[str, dict | None]:
    """deezer_get with the outcome: ("ok" | "not_found" | "unavailable", data).

    "unavailable" covers network errors, outages, exhausted transient
    retries and an open circuit breaker.
    """
    global _consecutive_failures  # noqa: PLW0603

    with _CACHE_LOCK:
        if endpoint in _API_CACHE:
            _API_CACHE.move_to_end(endpoint)
            cached = _API_CACHE[endpoint]
            return ("ok" if cached is not None else "not_found"), cached

        # Circuit breaker: skip if too many recent failures
        if _consecutive_failures >= _CIRCUIT_BREAKER_THRESHOLD:
            if time.time() < _circuit_open_until:
                return "unavailable", None
            # Cooldown expired — try again
            _consecutive_failures = 0

    for attempt in range(_DEEZER_TRANSIENT_ATTEMPTS):
        outcome, data, duration_ms, detail = _deezer_attempt(endpoint)

        if outcome == "transient":
            if attempt + 1 < _DEEZER_TRANSIENT_ATTEMPTS:
                time.sleep(_DEEZER_RETRY_BACKOFF * (attempt + 1))
                continue
            _record_deezer_failure(endpoint, duration_ms, detail)
            return "unavailable", None

        if outcome == "failed":
            _record_deezer_failure(endpoint, duration_ms, detail)
            return "unavailable", None

        if outcome == "not_found":
            # Cache genuine "not found" to avoid re-fetching those endpoints
            _cache_deezer(endpoint, None)
            # "not found" is normal Deezer behavior, not an error — don't log
            return "not_found", None

        _cache_deezer(endpoint, data)
        # Only log slow requests (>2s) — normal requests are too frequent
        if duration_ms > 2000:
            _log_deezer(endpoint, duration_ms, 200)
        return "ok", data

    return "unavailable", None  # pragma: no cover


def _deezer_attempt(endpoint: str) -> tuple[str, dict | None, int, str]:
    """One Deezer round-trip. Returns (outcome, data, duration_ms, detail).

    Outcome is "ok", "not_found", "transient" (worth retrying) or "failed".
    """
    _DEEZER_LIMITER.acquire()
    t0 = time.monotonic()
    try:
        response = _SESSION.get(
            f"{_DEEZER_BASE}{endpoint}",
            headers=_HEADERS,
            timeout=_REQUEST_TIMEOUT,
        )
        duration_ms = int((time.monotonic() - t0) * 1000)
        if response.status_code != 200:
            return "failed", None, duration_ms, str(response.status_code)
        data = response.json()
        if "error" in data:
            # Deezer answers HTTP 200 for both "no such track" and "you're
            # over quota". Caching the second as a permanent None is how a
            # transient rate limit turned valid tracks into "not on Deezer"
            # for the rest of the run.
            if _is_transient_deezer_error(data):
                return "transient", None, duration_ms, "quota"
            return "not_found", None, duration_ms, ""
        return "ok", data, duration_ms, ""
    except (requests.RequestException, ValueError) as exc:
        # RequestException: connection, timeout, SSL, chunked encoding,
        # redirect loops. ValueError: HTML maintenance page served as 200.
        duration_ms = int((time.monotonic() - t0) * 1000)
        return "failed", None, duration_ms, type(exc).__name__


def _record_deezer_failure(endpoint: str, duration_ms: int, detail: str) -> None:
    """Count a failed call against the circuit breaker and log it."""
    global _consecutive_failures, _circuit_open_until  # noqa: PLW0603

    with _CACHE_LOCK:
        _consecutive_failures += 1
        _circuit_open_until = time.time() + _CIRCUIT_BREAKER_COOLDOWN
        fails = _consecutive_failures
    if detail.isdigit():
        _log_deezer(endpoint, duration_ms, int(detail))
    else:
        _log_deezer(
            endpoint, duration_ms, 200 if detail == "quota" else 0, error=True, exc_type=detail
        )
    if fails == _CIRCUIT_BREAKER_THRESHOLD:
        _log_circuit_breaker(fails)


def _cache_deezer(endpoint: str, data: dict | None) -> None:
    """Store a settled result and reset the breaker (LRU-bounded)."""
    global _consecutive_failures  # noqa: PLW0603

    with _CACHE_LOCK:
        _consecutive_failures = 0
        _API_CACHE[endpoint] = data
        _API_CACHE.move_to_end(endpoint)
        while len(_API_CACHE) > _CACHE_MAX_SIZE:
            _API_CACHE.popitem(last=False)  # least recently used


def _is_transient_deezer_error(data: dict) -> bool:
    """Return True when Deezer's error payload means "retry later", not "absent".

    Deezer signals rate limiting with ``code 4`` ("Quota limit exceeded") and
    outages with ``code 700`` ("Service busy"), both over HTTP 200 — the same
    envelope as ``code 800`` ("no data"), which genuinely means not found.
    """
    error = data.get("error")
    if not isinstance(error, dict):
        return False
    try:
        code = int(error.get("code", 0))
    except (TypeError, ValueError):
        code = 0
    if code in _DEEZER_TRANSIENT_CODES:
        return True
    message = str(error.get("message") or "").lower()
    return any(hint in message for hint in _DEEZER_TRANSIENT_HINTS)


def _log_deezer(
    endpoint: str,
    duration_ms: int,
    status: int,
    error: bool = False,
    exc_type: str = "",
) -> None:
    """Log a Deezer API request (sampled: only errors + slow requests)."""
    from music_manager.core.logger import log_event  # noqa: PLC0415

    # Log all errors + requests > 2s. Skip normal fast requests to avoid log bloat.
    if error or exc_type or duration_ms > 2000:
        log_event(
            "deezer_request",
            endpoint=endpoint,
            status=status,
            duration_ms=duration_ms,
            error=error,
            **({"exc_type": exc_type} if exc_type else {}),
        )


def _log_circuit_breaker(consecutive_failures: int) -> None:
    """Log when circuit breaker opens."""
    from music_manager.core.logger import log_event  # noqa: PLC0415

    log_event(
        "deezer_circuit_breaker",
        consecutive_failures=consecutive_failures,
        cooldown_seconds=_CIRCUIT_BREAKER_COOLDOWN,
    )


def _log_resolve_result(
    title: str,
    artist: str,
    album: str,
    isrc: str,
    result: ResolveResult,
    method: str,
) -> None:
    """Log every resolve() outcome — the master diagnostic event."""
    from music_manager.core.logger import log_event  # noqa: PLC0415

    data: dict[str, object] = {
        "title": title,
        "artist": artist,
        "local_album": album,
        "status": result.status,
        "method": method,
    }
    if isrc:
        data["isrc"] = isrc
    if result.track:
        data["deezer_id"] = result.track.deezer_id
        data["deezer_album"] = result.track.album
    if result.candidates:
        data["candidate_count"] = len(result.candidates)
    log_event("resolve_result", **data)


def _log_resolve_detail(reason: str, **data: object) -> None:
    """Log ISRC-specific sub-diagnostic (why ISRC path failed)."""
    from music_manager.core.logger import log_event  # noqa: PLC0415

    log_event("resolve_detail", reason=reason, **data)


def _log_search_empty(
    title: str,
    artist: str,
    album: str,
    raw_deezer_results: int,
) -> None:
    """Log when title+artist search matched nothing.

    raw_deezer_results > 0 means Deezer had results but our matching rejected
    them all → possible normalization/threshold issue.
    raw_deezer_results == 0 means Deezer genuinely has nothing.
    """
    from music_manager.core.logger import log_event  # noqa: PLC0415

    log_event(
        "resolve_search_empty",
        title=title,
        artist=artist,
        local_album=album,
        raw_deezer_results=raw_deezer_results,
    )


def _log_mismatch(
    title: str,
    artist: str,
    local_album: str,
    deezer_album: str,
    isrc: str,
    reason: str,
) -> None:
    """Log album mismatch — local album vs Deezer album for diagnostics."""
    from music_manager.core.logger import log_event  # noqa: PLC0415

    log_event(
        "resolve_mismatch",
        title=title,
        artist=artist,
        local_album=local_album,
        deezer_album=deezer_album,
        reason=reason,
        **({"isrc": isrc} if isrc else {}),
    )
