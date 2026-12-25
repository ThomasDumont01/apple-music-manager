"""Discovery refresh — rotate the single "Découverte" playlist.

One refresh:
1. classify every track on trial: liked or placed in another user playlist →
   adopted (stays, leaves the playlist); deleted by the user → removed;
   anything else → removed for real (Apple Music + file to the Trash), but
   never more than the new tracks that arrived (the playlist never shrinks);
2. refill the playlist (setting ``size``) split across eligible genres by
   listening share: Deezer related artists of the user's best artists in
   each genre (+ ~20 % unowned tracks of those seed artists). No charts —
   relevance first; the album genre must match; genres are interleaved;
3. rebuild the playlist, targeted by the persistent ID we stored (never by
   name; a user playlist that merely shares the name is never touched).

``plan_refresh`` decides without side effects on Apple Music or disk (it
only fills in-memory caches) so ``--dry-run`` can show it; ``apply_plan``
executes it with every deletion guard re-checked right before deleting.
"""

import math
import os
import re
from collections.abc import Callable
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime

from music_manager.cli.failures import PERMANENT_CODES, recent_permanent_failures
from music_manager.core.config import Paths
from music_manager.core.logger import log_event
from music_manager.core.models import LibraryEntry, Track
from music_manager.core.normalize import first_artist, normalize, prepare_title
from music_manager.core.profile import (
    ArtistProfile,
    GenreProfile,
    Profile,
    build_profile,
    canonical_genre,
    era_verdict,
    parse_apple_date,
    release_year,
)
from music_manager.pipeline.batch_import import BatchItem, import_batch
from music_manager.services import apple as apple_service
from music_manager.services import deezer_discovery
from music_manager.services.albums import Albums
from music_manager.services.apple import UserPlaylist
from music_manager.services.discovery_store import DiscoveryStore
from music_manager.services.resolver import (
    DeezerUnavailableError,
    is_unwanted_collection_album,
    resolve_by_id,
    search_editions,
)
from music_manager.services.tracks import Tracks

# ── Constants ────────────────────────────────────────────────────────────────

PLAYLIST_NAME = "Découverte"

SEED_ARTISTS = 8
RELATED_PER_SEED = 20
NEIGHBORS_KEPT = 8
TOP_TRACKS_PER_ARTIST = 5
SEED_SHARE = 0.2  # ~20 % familiar tracks (unowned tracks of seed artists)
MAX_PER_ARTIST = 2  # over the whole playlist
MAX_PER_ARTIST_SMALL = 1  # playlists of ≤ SMALL_PLAYLIST tracks
SMALL_PLAYLIST = 10
RESOLVE_OVERSAMPLE = 2.5  # finalists resolved per slot (era/genre checks need the album)
CONSENSUS_MIN_SEEDS = 4  # from 4 seeds, a neighbour must be related to ≥ 2 of them
FALLBACK_WEIGHT = 0.25  # single-seed neighbours (fallback) rank after every consensus one
FAN_RATIO_MIN = 0.05  # neighbour fans / median seed fans: neither obscure ...
FAN_RATIO_MAX = 20.0  # ... nor a mega-classic out of the user's league
FAN_CAP_VS_TOP_SEED = 2.0  # neighbour fans ≤ 2× the biggest recently played seed
REASON_SEEDS = 2
MIN_DURATION = 90
MAX_DURATION = 600
MIN_TRIAL_DAYS = 5  # a track nobody played yet stays at least this long
POOL_RETRY_AFTER_DAYS = 1.0  # exhausted pool → refetch once it is a day old

ORIGIN_DISCOVERY = "discovery"
ORIGIN_ADOPTED = "imported"

# Version markers in a title suffix "(… Live …)", "- Remix", "[Karaoke]".
_VERSION_SUFFIX_RE = re.compile(
    r"[\(\[\-–—].*\b(live|remix|remixed|karaoke|instrumental)\b", re.IGNORECASE
)
_LIVE_ALBUM_RE = re.compile(r"^(live|unplugged)\b|\b(live at|en concert|en direct)\b")
# Matched on normalize()d title/album (lowercase, no accents/punctuation).
_SEASONAL_RE = re.compile(
    r"\b(noel|christmas|xmas|navidad|weihnacht\w*|santa claus|jingle bells?|vive le vent"
    r"|petit papa|feliz navidad)\b"
)
_ANTHOLOGY_RE = re.compile(
    r"\b(box|box set|coffret|anthology|anthologie|collection|complete|integrale|best of"
    r"|greatest hits|essentials?|chansons d or|plus belles chansons|grands succes)\b"
)
# Shortened / censored cuts (a radio edit is fine). Matched on normalize()d titles.
_EDITED_TITLE_RE = re.compile(r"\b(short version|single version|short edit|edited|clean)\b")
_REMASTER_TITLE_RE = re.compile(r"\b(remaster(ed)?|remasteris\w*)\b")
_REISSUE_RE = re.compile(
    r"\b(deluxe|remaster(ed)?|remasterise|anniversary|expanded|edition|reissue)\b"
)


# ── Entry point ──────────────────────────────────────────────────────────────


@dataclass
class PlannedTrack:
    """A candidate kept for import, already resolved on Deezer."""

    genre: str
    isrc: str
    deezer_id: int
    title: str
    artist: str
    artist_key: str
    album: str
    source: str  # "related" | "seed"
    # Why it was picked, for the UI: {"kind": "related"|"seed", "seeds": [names]}.
    reason: dict = field(default_factory=dict)
    year: int | None = None
    position: int = 0  # order in the playlist (genres interleaved)
    track: Track | None = field(default=None, repr=False, compare=False)

    def summary(self) -> dict:
        """JSON-safe view (no Track object)."""
        data = asdict(self)
        data.pop("track", None)
        return data


@dataclass
class DiscoveryPlan:
    """Everything a refresh would do. Built without side effects."""

    playlist_id: str  # stored persistent ID ("" → created on apply)
    eligible_genres: list[str]
    adopted: list[dict] = field(default_factory=list)
    to_remove: list[dict] = field(default_factory=list)
    vanished: list[dict] = field(default_factory=list)
    undecided: list[dict] = field(default_factory=list)
    deferred: list[dict] = field(default_factory=list)  # removable, kept: no replacement yet
    to_import: list[PlannedTrack] = field(default_factory=list)
    genre_slots: dict[str, int] = field(default_factory=dict)  # size split (info)
    deletions_allowed: bool = False
    blocked_reason: str = ""  # "" | "name_collision" | "apple_music_unavailable"
    warnings: list[str] = field(default_factory=list)

    def summary(self) -> dict:
        """JSON-safe summary for the CLI / UI / widget."""
        return {
            "playlist_id": self.playlist_id,
            "eligible_genres": list(self.eligible_genres),
            "adopted": list(self.adopted),
            "to_remove": list(self.to_remove),
            "vanished": list(self.vanished),
            "undecided": list(self.undecided),
            "deferred": list(self.deferred),
            "to_import": [planned.summary() for planned in self.to_import],
            "genre_slots": dict(self.genre_slots),
            "deletions_allowed": self.deletions_allowed,
            "blocked_reason": self.blocked_reason,
            "warnings": list(self.warnings),
        }


@dataclass
class DiscoveryContext:
    """Inputs of a refresh, gathered by the caller (CLI or UI controller)."""

    tracks_store: Tracks
    albums_store: Albums
    store: DiscoveryStore
    library: dict[str, LibraryEntry]  # fresh scan of this refresh
    favorites: set[str] | None  # None = Music could not answer
    playlists: list[UserPlaylist] | None  # None = Music could not answer
    profile: Profile
    catalog: dict[str, int] | None  # Deezer genre names, None = unknown
    now: datetime
    skip_index: dict[str, dict]  # recent permanent failures by ISRC
    library_trusted: bool  # False when the sync refused a mass removal
    should_cancel: Callable[[], bool]  # checked between genres while planning


@dataclass
class ActiveClassification:
    """Outcome of the trial of every active track."""

    adopted: list[dict] = field(default_factory=list)
    removable: list[dict] = field(default_factory=list)
    vanished: list[dict] = field(default_factory=list)
    undecided: list[dict] = field(default_factory=list)


def classify_active(
    active: dict[str, dict],
    tracks: dict[str, dict],
    favorites: set[str] | None,
    other_playlist_ids: set[str] | None,
    library_trusted: bool,
    *,
    now: datetime,
) -> ActiveClassification:
    """Decide the fate of each track on trial (pure).

    - not in the store anymore → vanished (deleted by the user), unless the
      library scan looked broken (then undecided);
    - liked, in another user playlist, or no longer ``origin == discovery``
      → adopted;
    - favorites or playlists unknown → undecided (never removed blindly);
    - never played nor skipped and on trial for < MIN_TRIAL_DAYS → undecided
      (the user had no chance to hear it);
    - otherwise → removable.
    """
    result = ActiveClassification()
    for apple_id, record in active.items():
        item = {**record, "apple_id": apple_id}
        entry = tracks.get(apple_id)
        if entry is None:
            (result.vanished if library_trusted else result.undecided).append(item)
            continue
        if favorites is not None and apple_id in favorites:
            result.adopted.append({**item, "why": "liked"})
            continue
        if other_playlist_ids is not None and apple_id in other_playlist_ids:
            result.adopted.append({**item, "why": "playlist"})
            continue
        if entry.get("origin") != ORIGIN_DISCOVERY:
            result.adopted.append({**item, "why": "origin"})
            continue
        if favorites is None or other_playlist_ids is None:
            result.undecided.append(item)
            continue
        if _trial_too_short(record, entry, now):
            result.undecided.append({**item, "why": "trial_too_short"})
            continue
        result.removable.append(item)
    return result


def plan_refresh(ctx: DiscoveryContext, *, size: int, max_imports: int) -> DiscoveryPlan:
    """Build the refresh plan. Deezer GETs + in-memory caches only."""
    playlist_id = ctx.store.playlist_id()
    other_ids = _other_playlist_track_ids(ctx.playlists, playlist_id)
    classification = classify_active(
        ctx.store.active(),
        ctx.tracks_store.all(),
        ctx.favorites,
        other_ids,
        ctx.library_trusted,
        now=ctx.now,
    )

    eligible = [
        genre
        for genre in ctx.profile.eligible_genres()
        if ctx.catalog is None or genre in ctx.catalog
    ]
    plan = DiscoveryPlan(
        playlist_id=playlist_id,
        eligible_genres=eligible,
        adopted=classification.adopted,
        to_remove=classification.removable,
        vanished=classification.vanished,
        undecided=classification.undecided,
    )
    blocked = _playlist_blocked_reason(playlist_id, ctx.playlists)
    if blocked:
        plan.blocked_reason = blocked
        plan.warnings.append(blocked)
        plan.to_remove = []
        return plan

    # The user deleted our playlist: we can no longer tell "kept" from
    # "ignored" — nothing is removed this run, the playlist is recreated.
    playlist_missing = (
        bool(playlist_id)
        and ctx.playlists is not None
        and all(item.persistent_id != playlist_id for item in ctx.playlists)
    )
    if playlist_missing:
        plan.undecided = [*plan.undecided, *plan.to_remove]
        plan.to_remove = []
        classification.undecided = plan.undecided
    plan.deletions_allowed = (
        ctx.favorites is not None
        and ctx.playlists is not None
        and ctx.library_trusted
        and not playlist_missing
    )
    for reason, missing in (
        ("favorites_unavailable", ctx.favorites is None),
        ("playlists_unavailable", ctx.playlists is None),
        ("library_scan_suspect", not ctx.library_trusted),
        ("playlist_missing", playlist_missing),
    ):
        if missing:
            plan.warnings.append(reason)

    # Tracks whose fate is unknown keep their place; removable ones free theirs.
    kept_by_genre: dict[str, int] = {}
    artist_counts: dict[str, int] = {}
    for item in classification.undecided:
        genre = str(item.get("genre") or "")
        kept_by_genre[genre] = kept_by_genre.get(genre, 0) + 1
        artist_key = str(item.get("artist_key") or "")
        artist_counts[artist_key] = artist_counts.get(artist_key, 0) + 1

    plan.genre_slots = allocate_size(
        {genre: ctx.profile.genres[genre].score for genre in eligible}, size
    )
    room = {
        genre: max(0, slots - kept_by_genre.get(genre, 0))
        for genre, slots in plan.genre_slots.items()
    }
    budget = min(max(0, max_imports), max(0, size - len(classification.undecided)))
    wanted_by_genre = _allocate_budget(eligible, room, budget)
    max_per_artist = MAX_PER_ARTIST_SMALL if size <= SMALL_PLAYLIST else MAX_PER_ARTIST

    taken_isrcs: set[str] = set()
    picked_by_genre: dict[str, list[PlannedTrack]] = {}
    for genre in eligible:
        if ctx.should_cancel():
            plan.warnings.append("cancelled")
            break
        wanted = wanted_by_genre.get(genre, 0)
        if wanted <= 0:
            continue
        picked = _plan_genre(
            ctx,
            ctx.profile.genres[genre],
            wanted,
            taken_isrcs,
            max_per_artist=max_per_artist,
            max_seed=max(0, round(SEED_SHARE * plan.genre_slots.get(genre, 0))),
            artist_counts=artist_counts,
        )
        for planned in picked:
            artist_counts[planned.artist_key] = artist_counts.get(planned.artist_key, 0) + 1
        picked_by_genre[genre] = picked

    plan.to_import = interleave(picked_by_genre)
    for position, planned in enumerate(plan.to_import):
        planned.position = position
    plan.to_remove, plan.deferred = trim_removals(plan.to_remove, len(plan.to_import), eligible)
    return plan


def allocate_size(scores: dict[str, float], size: int) -> dict[str, int]:
    """Split ``size`` across genres by score share (largest remainder) (pure).

    Every genre gets at least 1 slot when ``size`` allows it; otherwise the
    best-scored genres win. Ties are broken by the given order.
    """
    genres = list(scores)
    if size <= 0 or not genres:
        return dict.fromkeys(genres, 0)
    if size < len(genres):
        best = sorted(genres, key=lambda genre: -scores[genre])[:size]
        return {genre: int(genre in best) for genre in genres}
    total = sum(max(0.0, score) for score in scores.values())
    spare = size - len(genres)  # 1 guaranteed slot each, the rest by share
    if total <= 0:
        quotas = dict.fromkeys(genres, spare / len(genres))
    else:
        quotas = {genre: spare * max(0.0, scores[genre]) / total for genre in genres}
    slots = {genre: 1 + int(quotas[genre]) for genre in genres}
    leftover = size - sum(slots.values())
    by_remainder = sorted(
        genres, key=lambda genre: (-(quotas[genre] - int(quotas[genre])), genres.index(genre))
    )
    for genre in by_remainder[:leftover]:
        slots[genre] += 1
    return slots


def interleave(by_genre: dict[str, list[PlannedTrack]]) -> list[PlannedTrack]:
    """Weighted round-robin of genres (pure).

    Smooth weighted round-robin (weight = the genre's track count), skipping
    a genre whose next track would put the same artist twice in a row or
    two seed-artist tracks back to back, when another genre can go instead.
    """
    queues = {genre: list(items) for genre, items in by_genre.items() if items}
    weights = {genre: len(items) for genre, items in queues.items()}
    credits = dict.fromkeys(queues, 0.0)
    ordered: list[PlannedTrack] = []
    while queues:
        total = sum(weights[genre] for genre in queues)
        for genre in queues:
            credits[genre] += weights[genre]
        ranked = sorted(queues, key=lambda genre: -credits[genre])
        previous = ordered[-1] if ordered else None
        chosen = next(
            (genre for genre in ranked if _fits_after(previous, queues[genre][0])), ranked[0]
        )
        ordered.append(queues[chosen].pop(0))
        credits[chosen] -= total
        if not queues[chosen]:
            del queues[chosen]
    return ordered


def trim_removals(
    removable: list[dict], replacements: int, eligible: list[str]
) -> tuple[list[dict], list[dict]]:
    """Rotation without shrinking: (to_remove, deferred) (pure).

    Only as many trial tracks leave as new ones arrive, so a small budget
    never empties the playlist. Tracks of genres that are no longer
    eligible go first, then the oldest.
    """
    ordered = sorted(
        removable,
        key=lambda item: (
            str(item.get("genre") or "") in eligible,
            str(item.get("added_at") or ""),
        ),
    )
    allowed = max(0, replacements)
    return ordered[:allowed], ordered[allowed:]


def collect_candidates(
    genre: GenreProfile,
    store: DiscoveryStore,
    owned_artist_keys: set[str],
    banned: set[str],
) -> list[dict]:
    """Deezer candidates for one genre (related artists + seed tops). Uncached.

    Neighbours are weighted ``Σ seed_score / rank``. From CONSENSUS_MIN_SEEDS
    seeds, neighbours related to a single seed are only a fallback (ranked
    after every consensus neighbour). Neighbours whose fan count is far from
    the seeds' (ratio outside FAN_RATIO_MIN..MAX) are dropped. Artists the
    user already owns are not neighbours.
    """
    # An artist mostly filed elsewhere (a film composer with one Pop track)
    # is no seed for this genre.
    candidates_seeds = [
        artist for artist in genre.artists if artist.main_genre in ("", genre.name)
    ]
    seeds = _resolve_seeds(candidates_seeds[:SEED_ARTISTS], store)
    seed_keys = {seed.key for seed in seeds}
    consensus_required = len(seeds) >= CONSENSUS_MIN_SEEDS
    weights: dict[str, float] = {}
    seed_counts: dict[str, int] = {}
    contributions: dict[str, list[tuple[float, str]]] = {}
    neighbors: dict[str, dict] = {}
    for seed in seeds:
        related = deezer_discovery.artist_related(seed.artist_id, limit=RELATED_PER_SEED)
        for rank, artist in enumerate(related, start=1):
            name = str(artist.get("name") or "")
            artist_id = artist.get("id")
            key = normalize(first_artist(name)) if name else ""
            if not key or not isinstance(artist_id, int) or artist_id <= 0:
                continue
            fans = artist.get("nb_fan")
            if isinstance(fans, int) and fans > 0:
                store.set_artist_fans(artist_id, fans)  # free: seeds show up here too
            if key in owned_artist_keys or key in seed_keys or key in banned:
                continue
            neighbors.setdefault(
                key, {"id": artist_id, "name": name, "fans": fans if isinstance(fans, int) else 0}
            )
            contribution = seed.score / rank
            weights[key] = weights.get(key, 0.0) + contribution
            seed_counts[key] = seed_counts.get(key, 0) + 1
            contributions.setdefault(key, []).append((contribution, seed.name))

    all_seed_fans = [_seed_fans(seed, store) for seed in seeds]
    seed_fans = _median(all_seed_fans)
    # Cap: no neighbour far bigger than the biggest seed listened to lately.
    recent_fans = [
        fans for seed, fans in zip(seeds, all_seed_fans, strict=True) if seed.recent_score > 0
    ]
    fan_cap = FAN_CAP_VS_TOP_SEED * max(recent_fans or all_seed_fans or [0])
    neighbors = {
        key: value
        for key, value in neighbors.items()
        if _fan_ratio_ok(value["fans"], seed_fans)
        and (fan_cap <= 0 or value["fans"] <= 0 or value["fans"] <= fan_cap)
    }
    ranked = sorted(neighbors, key=lambda key: (seed_counts[key] < 2, -weights[key], key))[
        :NEIGHBORS_KEPT
    ]

    candidates: list[dict] = []
    for key in ranked:
        neighbor = neighbors[key]
        fallback = consensus_required and seed_counts[key] < 2
        weight = weights[key] * (FALLBACK_WEIGHT if fallback else 1.0)
        reasons = [name for _, name in sorted(contributions[key], key=lambda item: -item[0])]
        for track in deezer_discovery.artist_top(neighbor["id"], limit=TOP_TRACKS_PER_ARTIST):
            candidate = _candidate(track, "related", weight, seed_counts[key])
            # A neighbour's top track credited to a seed / owned artist is not new.
            if candidate and candidate["artist_key"] not in owned_artist_keys | seed_keys:
                candidate["fallback"] = fallback
                candidate["seeds"] = reasons[:REASON_SEEDS]
                candidates.append(candidate)
    for seed in seeds:
        for track in deezer_discovery.artist_top(seed.artist_id, limit=TOP_TRACKS_PER_ARTIST):
            candidate = _candidate(track, "seed", seed.score, 0)
            if candidate:
                candidate["fallback"] = False
                candidate["seeds"] = [seed.name]
                candidates.append(candidate)
    return candidates


def filter_candidates(
    pool: list[dict],
    *,
    tracks_store: Tracks,
    owned_deezer_ids: set[int],
    history_deezer_ids: set[int],
    banned: set[str],
) -> list[dict]:
    """Drop owned / proposed / banned / unwanted versions; consensus first, then weight (pure)."""
    kept: list[dict] = []
    seen_ids: set[int] = set()
    for candidate in sorted(pool, key=_candidate_order):
        deezer_id = int(candidate.get("deezer_id") or 0)
        if not deezer_id or deezer_id in seen_ids:
            continue
        if deezer_id in owned_deezer_ids or deezer_id in history_deezer_ids:
            continue
        if candidate.get("artist_key") in banned or candidate.get("rejected"):
            continue
        if _owned_by_title(candidate, tracks_store):
            continue
        if _unwanted_version(candidate):
            continue
        duration = int(candidate.get("duration") or 0)
        if not MIN_DURATION <= duration <= MAX_DURATION:
            continue
        seen_ids.add(deezer_id)
        kept.append(candidate)
    return kept


def diversify(
    candidates: list[dict],
    wanted: int,
    *,
    max_per_artist: int,
    max_seed: int,
    artist_counts: dict[str, int],
) -> list[dict]:
    """Keep ``wanted`` candidates in order (pure).

    ≤ ``max_per_artist`` per artist counting ``artist_counts`` (tracks already
    in the playlist), 1 per album, ≤ ``max_seed`` seed-artist tracks; then
    reordered so the same artist is never adjacent and two seed-artist
    tracks never follow each other.
    """
    per_artist = dict(artist_counts)
    albums: set[int] = set()
    seeds = 0
    eligible: list[dict] = []
    for candidate in candidates:
        if len(eligible) >= wanted:
            break
        artist_key = str(candidate.get("artist_key") or "")
        album_id = int(candidate.get("album_id") or 0)
        if per_artist.get(artist_key, 0) >= max_per_artist:
            continue
        if album_id and album_id in albums:
            continue
        if candidate.get("source") == "seed":
            if seeds >= max_seed:
                continue
            seeds += 1
        per_artist[artist_key] = per_artist.get(artist_key, 0) + 1
        if album_id:
            albums.add(album_id)
        eligible.append(candidate)
    return _spread_artists(eligible)


def apply_plan(
    plan: DiscoveryPlan,
    ctx: DiscoveryContext,
    *,
    import_tracks: Callable[[list[PlannedTrack]], dict[str, str]],
    should_cancel: Callable[[], bool],
    on_phase: Callable[[str], None],
) -> dict:
    """Execute ``plan``. Returns a JSON-safe summary.

    ``import_tracks`` imports the planned tracks (batch import wired by the
    caller with its status file) and returns ``{ISRC: apple_id}`` of the new
    imports. Deletions re-check every guard against fresh Apple Music data.
    """
    store = ctx.store
    tracks_store = ctx.tracks_store
    summary: dict = {
        "adopted": 0,
        "removed": 0,
        "vanished": 0,
        "imported": 0,
        "kept_undecided": len(plan.undecided),
        "kept_for_rotation": len(plan.deferred),
        "playlist_count": None,  # tracks in the playlist after rebuild (None = failed)
        "genre_counts": {},  # trial tracks per genre after the refresh (info)
        "warnings": list(plan.warnings),
        "cancelled": False,
    }
    if plan.blocked_reason:
        summary["blocked_reason"] = plan.blocked_reason
        return summary

    on_phase("classify")
    summary["replayed"] = replay_pending_trash(ctx)
    for item in plan.adopted:
        _adopt(item, ctx)
        summary["adopted"] += 1
    for item in plan.vanished:
        _record_removed(item, ctx, deleted_by_user=True)
        summary["vanished"] += 1
    tracks_store.save()
    store.save()

    if should_cancel():
        summary["cancelled"] = True
        return summary

    # Import first: a trial track only leaves once its replacement is in.
    on_phase("import")
    imported: dict[str, str] = {}
    if plan.to_import:
        imported = import_tracks(plan.to_import)
        summary["imported"] = len(imported)

    to_remove, deferred = trim_removals(plan.to_remove, len(imported), plan.eligible_genres)
    summary["kept_for_rotation"] = len(plan.deferred) + len(deferred)

    if should_cancel():
        summary["cancelled"] = True
    else:
        on_phase("remove")
        removed, late_adopted = _delete_removable(replace(plan, to_remove=to_remove), ctx)
        summary["removed"] = removed
        summary["adopted"] += late_adopted
        tracks_store.save()
        store.save()

    on_phase("playlist")
    summary["playlist_count"] = _rebuild_playlist(ctx)
    summary["genre_counts"] = _genre_counts(store.active())
    store.save()
    return summary


def record_imported(
    store: DiscoveryStore, planned: PlannedTrack, apple_id: str, now: datetime
) -> None:
    """Put a freshly imported discovery track on trial and save at once."""
    store.add_active(
        apple_id,
        {
            "isrc": planned.isrc,
            "deezer_id": planned.deezer_id,
            "genre": planned.genre,
            "artist_key": planned.artist_key,
            "title": planned.title,
            "artist": planned.artist,
            "source": planned.source,
            "reason": dict(planned.reason),
            "position": planned.position,
            "added_at": now.isoformat(),
        },
    )
    store.save()


def record_failed(store: DiscoveryStore, planned: PlannedTrack, now: datetime) -> None:
    """A candidate that can never be imported is not proposed again."""
    store.add_history(
        planned.isrc,
        "failed",
        {"deezer_id": planned.deezer_id, "title": planned.title, "artist": planned.artist},
        now,
    )


@dataclass
class RefreshOutcome:
    """What ``refresh`` did (or would do, in a dry run)."""

    plan: DiscoveryPlan
    summary: dict | None  # None in a dry run
    new_failures: list[dict] = field(default_factory=list)
    imported_isrcs: list[str] = field(default_factory=list)


def refresh(
    *,
    paths: Paths,
    tracks_store: Tracks,
    albums_store: Albums,
    store: DiscoveryStore,
    library: dict[str, LibraryEntry],
    library_trusted: bool,
    now: datetime,
    dry_run: bool,
    force: bool,
    size: int,
    max_imports: int,
    status: dict,
    write_status: Callable[[dict], None],
    should_cancel: Callable[[], bool],
) -> RefreshOutcome:
    """Full refresh shared by the CLI and the UI controller.

    The caller has scanned + synced the library. ``status`` (live status
    dict with ``completed``/``failed``/``skipped``) gets ``phase`` and plan
    counts. Dry run: plan only — nothing saved, nothing sent to Apple Music.
    """
    status["phase"] = "plan"
    write_status(status)
    skip_index = {} if force else recent_permanent_failures(paths.widget_failures_path)
    # Likes were read by this refresh's scan: no second call. (The deletion
    # re-check still asks Music again right before deleting.)
    favorites = apple_service.last_scan_favorites()
    if favorites is None:
        favorites = apple_service.get_favorited_ids()
    ctx = DiscoveryContext(
        tracks_store=tracks_store,
        albums_store=albums_store,
        store=store,
        library=library,
        favorites=favorites,
        playlists=apple_service.list_user_playlists(),
        profile=build_profile(tracks_store.all(), now),
        catalog=_genre_catalog(store, now),
        now=now,
        skip_index=skip_index,
        library_trusted=library_trusted,
        should_cancel=should_cancel,
    )
    plan = plan_refresh(ctx, size=size, max_imports=max_imports)
    status["plan"] = plan_counts(plan)
    write_status(status)
    if dry_run:
        return RefreshOutcome(plan=plan, summary=None)
    if "cancelled" in plan.warnings:
        status["cancelled"] = True
        return RefreshOutcome(plan=plan, summary={"cancelled": True, "imported": 0})

    outcome = RefreshOutcome(plan=plan, summary=None)

    def _import(planned: list[PlannedTrack]) -> dict[str, str]:
        by_isrc = {item.isrc: item for item in planned}
        status["total"] = len(planned)
        result = import_batch(
            [
                BatchItem(isrc=item.isrc, deezer_id=item.deezer_id, origin=ORIGIN_DISCOVERY)
                for item in planned
            ],
            paths=paths,
            tracks_store=tracks_store,
            albums_store=albums_store,
            status=status,
            write_status=write_status,
            resolve=lambda batch_item: by_isrc[batch_item.isrc.upper()].track,
            is_alive=_apple_id_alive,
            should_cancel=should_cancel,
            skip_index={},
            on_imported=lambda batch_item, track: record_imported(
                store, by_isrc[batch_item.isrc.upper()], track.apple_id, now
            ),
        )
        for failure in result.new_failures:
            planned_item = by_isrc.get(str(failure.get("isrc") or ""))
            if planned_item and str(failure.get("detail") or "") in PERMANENT_CODES:
                record_failed(store, planned_item, now)
        store.save()
        outcome.new_failures = result.new_failures
        outcome.imported_isrcs = result.imported_isrcs
        if result.cancelled:
            status["cancelled"] = True
        return result.imported

    def _phase(name: str) -> None:
        status["phase"] = name
        # Rebuilding the playlist is one AppleScript call: it cannot stop midway.
        status["cancellable"] = name != "playlist"
        write_status(status)

    outcome.summary = apply_plan(
        plan, ctx, import_tracks=_import, should_cancel=should_cancel, on_phase=_phase
    )
    store.set_last_run({"at": now.isoformat(), **outcome.summary})
    store.save()
    return outcome


def plan_counts(plan: DiscoveryPlan) -> dict:
    """Short numbers of a plan (status file, previews)."""
    per_genre: dict[str, int] = {}
    for planned in plan.to_import:
        per_genre[planned.genre] = per_genre.get(planned.genre, 0) + 1
    return {
        "genres": list(plan.eligible_genres),
        "adopted": len(plan.adopted),
        "to_remove": len(plan.to_remove),
        "vanished": len(plan.vanished),
        "undecided": len(plan.undecided),
        "deferred": len(plan.deferred),
        "to_import": len(plan.to_import),
        "to_import_per_genre": per_genre,
        "genre_slots": dict(plan.genre_slots),
        "deletions_allowed": plan.deletions_allowed,
        "blocked_reason": plan.blocked_reason,
        "warnings": list(plan.warnings),
    }


# ── Private Functions ────────────────────────────────────────────────────────


def _other_playlist_track_ids(
    playlists: list[UserPlaylist] | None, discovery_playlist_id: str
) -> set[str] | None:
    """Track IDs present in any plain user playlist other than ours."""
    if playlists is None:
        return None
    return {
        track_id
        for playlist in playlists
        if playlist.persistent_id != discovery_playlist_id
        for track_id in playlist.track_ids
    }


def _playlist_blocked_reason(playlist_id: str, playlists: list[UserPlaylist] | None) -> str:
    """Why we may not use/create the playlist ("" = fine).

    A stored ID that still exists is ours. Otherwise (first run, or the user
    deleted it) a new one is created — unless a user playlist already bears
    the name: we never adopt or touch someone else's playlist.
    """
    if playlist_id and (
        playlists is None or any(item.persistent_id == playlist_id for item in playlists)
    ):
        return ""
    exists = apple_service.user_playlist_named_exists(PLAYLIST_NAME)
    if exists is None:
        return "apple_music_unavailable"
    return "name_collision" if exists else ""


def _allocate_budget(genres: list[str], room: dict[str, int], budget: int) -> dict[str, int]:
    """Round-robin the import budget over genres (best genre first)."""
    slots = dict.fromkeys(genres, 0)
    remaining = max(0, budget)
    while remaining > 0 and any(slots[genre] < room.get(genre, 0) for genre in genres):
        for genre in genres:
            if remaining <= 0:
                break
            if slots[genre] < room.get(genre, 0):
                slots[genre] += 1
                remaining -= 1
    return slots


def _fits_after(previous: PlannedTrack | None, item: PlannedTrack) -> bool:
    """No same artist twice in a row, no two seed-artist tracks back to back."""
    if previous is None:
        return True
    if previous.artist_key == item.artist_key:
        return False
    return not (previous.source == "seed" and item.source == "seed")


def _trial_too_short(record: dict, entry: dict, now: datetime) -> bool:
    """Unheard (0 plays, 0 skips) and added less than MIN_TRIAL_DAYS ago."""
    heard = int(entry.get("play_count") or 0) + int(entry.get("skip_count") or 0)
    if heard >= 1:
        return False
    added = parse_apple_date(record.get("added_at"))
    if added is None:
        return False  # legacy record: no date → its trial is long over
    return (now - added).total_seconds() < MIN_TRIAL_DAYS * 86400


def _genre_counts(active: dict[str, dict]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for record in active.values():
        genre = str(record.get("genre") or "")
        counts[genre] = counts.get(genre, 0) + 1
    return counts


def _plan_genre(
    ctx: DiscoveryContext,
    genre: GenreProfile,
    wanted: int,
    taken_isrcs: set[str],
    *,
    max_per_artist: int,
    max_seed: int,
    artist_counts: dict[str, int],
) -> list[PlannedTrack]:
    """Pool → filters → finalists → resolve → album-genre check."""
    owned_artist_keys = set(ctx.profile.artists)
    banned = ctx.store.banned_artists()
    tracks_all = ctx.tracks_store.all()
    owned_deezer_ids = {
        int(entry.get("deezer_id") or 0) for entry in tracks_all.values() if entry.get("deezer_id")
    }
    filter_args = {
        "tracks_store": ctx.tracks_store,
        "owned_deezer_ids": owned_deezer_ids,
        "history_deezer_ids": ctx.store.history_deezer_ids(),
        "banned": banned,
    }

    pool = ctx.store.pool(genre.name, ctx.now)
    if pool is None:
        pool = collect_candidates(genre, ctx.store, owned_artist_keys, banned)
        ctx.store.set_pool(genre.name, pool, ctx.now)
    candidates = filter_candidates(pool, **filter_args)
    age = ctx.store.pool_age_days(genre.name, ctx.now) or 0.0
    if len(candidates) < wanted and age >= POOL_RETRY_AFTER_DAYS:
        pool = collect_candidates(genre, ctx.store, owned_artist_keys, banned)
        ctx.store.set_pool(genre.name, pool, ctx.now)
        candidates = filter_candidates(pool, **filter_args)

    # Era and album genre are only known once resolved: resolve a margin of
    # finalists, re-weight them by era fit, then pick the playlist.
    caps = {
        "max_per_artist": max_per_artist,
        "max_seed": max_seed,
        "artist_counts": artist_counts,
    }
    finalists = diversify(candidates, math.ceil(wanted * RESOLVE_OVERSAMPLE), **caps)
    resolved: list[dict] = []
    resolved_isrcs: set[str] = set()
    rejections: dict[int, str] = {}
    for candidate in finalists:
        planned, verdict = _finalize(candidate, genre, ctx, taken_isrcs | resolved_isrcs)
        if planned is None:
            if verdict:
                rejections[int(candidate["deezer_id"])] = verdict
            continue
        rejected, era_factor = era_verdict(genre, planned.year)
        if rejected:
            log_event("discovery_era_rejected", genre=genre.name, year=planned.year)
            rejections[int(candidate["deezer_id"])] = "era"
            continue
        resolved_isrcs.add(planned.isrc)
        weight = float(candidate.get("weight") or 0) * era_factor
        resolved.append({**candidate, "weight": weight, "planned": planned})
    # Lasting verdicts are cached in the pool: never resolved again (API once).
    ctx.store.mark_pool_rejections(genre.name, rejections)
    resolved.sort(key=_candidate_order)
    picked = [item["planned"] for item in diversify(resolved, wanted, **caps)]
    taken_isrcs.update(planned.isrc for planned in picked)
    log_event(
        "discovery_genre_planned",
        genre=genre.name,
        pool=len(pool),
        candidates=len(candidates),
        finalists=len(finalists),
        picked=len(picked),
    )
    return picked


def _finalize(
    candidate: dict, genre: GenreProfile, ctx: DiscoveryContext, taken_isrcs: set[str]
) -> tuple[PlannedTrack | None, str]:
    """Resolve on Deezer (ISRC + album) and apply the post-resolution checks.

    Returns (planned, "") or (None, verdict). A non-empty verdict is lasting
    (genre, version, collection…) and gets cached in the pool; "" means
    transient or context-dependent (Deezer down, already taken this run).
    """
    try:
        track = resolve_by_id(int(candidate["deezer_id"]), ctx.albums_store)
    except DeezerUnavailableError:
        return None, ""  # transient: the candidate stays in the pool for next time
    if track is None or not track.isrc:
        return None, "unresolvable"
    if _is_reissue(track.album) or _REMASTER_TITLE_RE.search(normalize(track.title)):
        track = _original_edition(track, ctx) or track
    isrc = track.isrc.upper()
    if isrc in taken_isrcs or isrc in ctx.skip_index:
        return None, ""
    if ctx.store.history_status(isrc) is not None or ctx.tracks_store.get_by_isrc(isrc):
        return None, "known"
    if is_unwanted_collection_album(track.album, track.album_artist):
        return None, "collection"
    resolved_view = {"title": track.title, "album_title": track.album}
    if _rejected_title(track.title, track.album) or _unwanted_version(resolved_view):
        return None, "version"
    if _EDITED_TITLE_RE.search(normalize(track.title)):
        return None, "version"
    # Relevance: a track filed under another genre on Deezer is rejected.
    if canonical_genre(track.genre) != genre.name:
        return None, "genre"
    source = str(candidate.get("source") or "related")
    seeds = [str(name) for name in candidate.get("seeds") or [] if name]
    planned = PlannedTrack(
        genre=genre.name,
        isrc=isrc,
        deezer_id=track.deezer_id,
        title=track.title,
        artist=track.artist,
        artist_key=str(candidate.get("artist_key") or normalize(first_artist(track.artist))),
        album=track.album,
        source=source,
        reason={"kind": source, "seeds": seeds},
        year=release_year({"release_date": track.release_date, "isrc": isrc}, ctx.now),
        track=track,
    )
    return planned, ""


def _resolve_seeds(artists: list[ArtistProfile], store: DiscoveryStore) -> list[ArtistProfile]:
    """Seed artists with a Deezer artist id (cached forever, 0 = unresolvable)."""
    seeds: list[ArtistProfile] = []
    for artist in artists:
        artist_id = artist.artist_id or store.artist_id(artist.key)
        if artist_id is None:
            artist_id = deezer_discovery.artist_id_for_track(artist.sample_deezer_id)
            store.set_artist_id(artist.key, artist_id)
        if artist_id:
            artist.artist_id = artist_id
            seeds.append(artist)
    return seeds


def _candidate(track: dict, source: str, weight: float, seed_count: int) -> dict | None:
    """Compact pool entry from a Deezer /artist/{id}/top item."""
    deezer_id = track.get("id")
    artist = track.get("artist") or {}
    album = track.get("album") or {}
    if (
        not isinstance(deezer_id, int)
        or not isinstance(artist, dict)
        or not isinstance(album, dict)
    ):
        return None
    name = str(artist.get("name") or "")
    return {
        "deezer_id": deezer_id,
        "title": str(track.get("title") or ""),
        "artist": name,
        "artist_id": artist.get("id") if isinstance(artist.get("id"), int) else 0,
        "artist_key": normalize(first_artist(name)) if name else "",
        "album_id": album.get("id") if isinstance(album.get("id"), int) else 0,
        "album_title": str(album.get("title") or ""),
        "duration": int(track.get("duration") or 0),
        "rank": int(track.get("rank") or 0),
        "weight": round(weight, 4),
        "seed_count": seed_count,
        "source": source,
    }


def _owned_by_title(candidate: dict, tracks_store: Tracks) -> bool:
    """Same song already in the library under another edition."""
    title = str(candidate.get("title") or "")
    artist = str(candidate.get("artist") or "")
    if not title or not artist:
        return False
    artists = {normalize(artist), normalize(first_artist(artist))}
    titles = {normalize(title), prepare_title(title)}
    return any(
        tracks_store.get_by_title_artist(norm_title, norm_artist) is not None
        for norm_title in titles
        for norm_artist in artists
        if norm_title and norm_artist
    )


def _unwanted_version(candidate: dict) -> bool:
    """Live / remix / karaoke versions, compilations and anthologies."""
    title = str(candidate.get("title") or "")
    album = str(candidate.get("album_title") or "")
    if _VERSION_SUFFIX_RE.search(title) or _VERSION_SUFFIX_RE.search(album):
        return True
    if _LIVE_ALBUM_RE.search(normalize(album)):
        return True
    if _rejected_title(title, album):
        return True
    return is_unwanted_collection_album(album)


def _rejected_title(title: str, album: str) -> bool:
    """Seasonal songs and box sets / anthologies (any language we know)."""
    norm_title, norm_album = normalize(title), normalize(album)
    if _SEASONAL_RE.search(norm_title) or _SEASONAL_RE.search(norm_album):
        return True
    return bool(_ANTHOLOGY_RE.search(norm_album))


def _is_reissue(album: str) -> bool:
    """Deluxe / remastered / anniversary edition of an album."""
    return bool(_REISSUE_RE.search(normalize(album)))


def _original_edition(track: Track, ctx: DiscoveryContext) -> Track | None:
    """Same song on its original album, when Deezer has one (else None).

    ``search_editions`` already ranks proper releases above collections.
    """
    for edition in search_editions(track.title, track.artist):
        album = str(edition.get("album") or "")
        deezer_id = edition.get("deezer_id")
        if not isinstance(deezer_id, int) or deezer_id <= 0 or deezer_id == track.deezer_id:
            continue
        if _is_reissue(album) or is_unwanted_collection_album(
            album, str(edition.get("album_artist") or "")
        ):
            continue
        original = resolve_by_id(deezer_id, ctx.albums_store)
        if original is not None and original.isrc:
            return original
    return None


def _candidate_order(item: dict) -> tuple:
    """Consensus neighbours first, then weight, then Deezer popularity."""
    return (
        bool(item.get("fallback")),
        -float(item.get("weight") or 0),
        -int(item.get("rank") or 0),
    )


def _seed_fans(seed: ArtistProfile, store: DiscoveryStore) -> int:
    """Seed fan count (cached forever; one GET /artist/{id} the first time)."""
    fans = store.artist_fans(seed.artist_id)
    if fans is None:
        fans = deezer_discovery.artist_fans(seed.artist_id)
        store.set_artist_fans(seed.artist_id, fans)
    return fans


def _median(values: list[int]) -> float:
    """Median of the positive values (0 when none)."""
    positive = sorted(value for value in values if value > 0)
    if not positive:
        return 0.0
    middle = len(positive) // 2
    if len(positive) % 2:
        return float(positive[middle])
    return (positive[middle - 1] + positive[middle]) / 2


def _fan_ratio_ok(fans: int, seed_fans: float) -> bool:
    """Neighbour in the seeds' popularity league (unknown → kept)."""
    if fans <= 0 or seed_fans <= 0:
        return True
    return FAN_RATIO_MIN <= fans / seed_fans <= FAN_RATIO_MAX


def _spread_artists(candidates: list[dict]) -> list[dict]:
    """Reorder: same artist never adjacent, no two seed tracks in a row (when avoidable)."""
    remaining = list(candidates)
    ordered: list[dict] = []
    while remaining:
        last = ordered[-1] if ordered else {}
        previous = last.get("artist_key")
        previous_seed = last.get("source") == "seed"

        def _fits(item: dict, previous: object = previous, previous_seed: bool = previous_seed):
            if item.get("artist_key") == previous:
                return False
            return not (previous_seed and item.get("source") == "seed")

        index = next((pos for pos, item in enumerate(remaining) if _fits(item)), 0)
        ordered.append(remaining.pop(index))
    return ordered


def _adopt(item: dict, ctx: DiscoveryContext) -> None:
    """Validated: stays in the library, leaves the playlist, origin "imported"."""
    apple_id = str(item["apple_id"])
    if ctx.tracks_store.get_by_apple_id(apple_id) is not None:
        ctx.tracks_store.update(apple_id, {"origin": ORIGIN_ADOPTED})
    ctx.store.remove_active(apple_id)
    if item.get("isrc"):
        ctx.store.add_history(str(item["isrc"]), "adopted", _history_record(item), ctx.now)
    log_event("discovery_adopted", apple_id=apple_id, why=item.get("why", ""))


def _record_removed(item: dict, ctx: DiscoveryContext, *, deleted_by_user: bool) -> None:
    """History "removed" + artist strike + end of trial (once per track)."""
    apple_id = str(item["apple_id"])
    if not ctx.store.is_active(apple_id):
        return  # already settled (e.g. by the pending-deletion replay)
    ctx.store.remove_active(apple_id)
    if item.get("isrc"):
        ctx.store.add_history(str(item["isrc"]), "removed", _history_record(item), ctx.now)
    banned = ctx.store.record_removal(str(item.get("artist_key") or ""))
    log_event(
        "discovery_removed",
        apple_id=apple_id,
        by_user=deleted_by_user,
        artist_banned=banned,
    )


def _history_record(item: dict) -> dict:
    return {
        key: item.get(key)
        for key in ("apple_id", "deezer_id", "title", "artist", "artist_key", "genre", "reason")
        if item.get(key) is not None
    }


def _delete_removable(plan: DiscoveryPlan, ctx: DiscoveryContext) -> tuple[int, int]:
    """Delete rejected discovery tracks — every guard re-checked right now.

    A track is deleted only if: ``origin == discovery`` in the store, still
    on trial, not liked and in no other user playlist according to FRESH
    Apple Music answers. Any unanswerable query aborts all deletions. The
    file goes to the Trash only once Apple Music confirms the track is gone,
    the path is the one the scan reported for it, and it lies inside the
    Music media folder. Returns (removed, adopted_late).
    """
    if not plan.deletions_allowed or not plan.to_remove:
        return 0, 0
    favorites = apple_service.get_favorited_ids()
    playlists = apple_service.list_user_playlists()
    if favorites is None or playlists is None:
        log_event("discovery_deletions_aborted", reason="apple_music_unavailable")
        return 0, 0
    other_ids = _other_playlist_track_ids(playlists, ctx.store.playlist_id()) or set()

    targets: list[tuple[dict, dict]] = []
    late_adopted = 0
    for item in plan.to_remove:
        apple_id = str(item["apple_id"])
        entry = ctx.tracks_store.get_by_apple_id(apple_id)
        if entry is None or entry.get("origin") != ORIGIN_DISCOVERY:
            continue
        if not ctx.store.is_active(apple_id):
            continue
        if apple_id in favorites or apple_id in other_ids:
            _adopt({**item, "why": "late"}, ctx)
            late_adopted += 1
            continue
        targets.append((item, dict(entry)))
    if not targets:
        return 0, late_adopted

    target_ids = [str(item["apple_id"]) for item, _entry in targets]
    # Journal first: a crash between Music's delete and our saves is replayed
    # on the next run (file trashed, history written) instead of orphaning
    # the audio file.
    for item, entry in targets:
        ctx.store.set_pending_trash(
            str(item["apple_id"]), {"file_path": str(entry.get("file_path") or ""), "item": item}
        )
    ctx.store.save()
    apple_service.delete_tracks(target_ids)
    answered, still_there = apple_service.apple_ids_exist_checked(target_ids)
    if not answered:
        # The journal stays: the next run settles it against a fresh scan.
        log_event("discovery_delete_unconfirmed", count=len(target_ids))
        return 0, late_adopted

    media_root = apple_service.media_folder_path()
    removed = 0
    for item, entry in targets:
        apple_id = str(item["apple_id"])
        if apple_id in still_there:
            log_event("discovery_delete_failed", apple_id=apple_id)
            ctx.store.clear_pending_trash(apple_id)
            continue
        _trash_if_safe(apple_id, entry, ctx.library, media_root)
        _record_removed(item, ctx, deleted_by_user=False)
        ctx.tracks_store.remove(apple_id)
        ctx.store.clear_pending_trash(apple_id)
        # Per item: a crash mid-loop loses nothing already settled.
        ctx.tracks_store.save()
        ctx.store.save()
        removed += 1
    return removed, late_adopted


def replay_pending_trash(ctx: DiscoveryContext) -> int:
    """Settle deletions a crash interrupted. Returns how many were settled.

    Still in the fresh scan → Music never deleted it: forget the journal
    entry (the track stays on trial). Gone → trash its file (inside the
    media folder, referenced by no other track) and record it removed.
    """
    pending = ctx.store.pending_trash()
    if not pending:
        return 0
    media_root = apple_service.media_folder_path()
    referenced = {
        os.path.realpath(entry.file_path) for entry in ctx.library.values() if entry.file_path
    }
    settled = 0
    for apple_id, record in pending.items():
        if apple_id in ctx.library or not ctx.library_trusted:
            if apple_id in ctx.library:
                ctx.store.clear_pending_trash(apple_id)
            continue
        file_path = str(record.get("file_path") or "")
        if (
            file_path
            and media_root
            and os.path.realpath(file_path) not in referenced
            and os.path.isfile(file_path)
        ):
            trashed = apple_service.trash_file(file_path, media_root)
            log_event("discovery_trash_replayed", apple_id=apple_id, ok=trashed)
        raw_item = record.get("item")
        item: dict = raw_item if isinstance(raw_item, dict) else {}
        _record_removed({**item, "apple_id": apple_id}, ctx, deleted_by_user=False)
        if ctx.tracks_store.get_by_apple_id(apple_id) is not None:
            ctx.tracks_store.remove(apple_id)
        ctx.store.clear_pending_trash(apple_id)
        settled += 1
    ctx.tracks_store.save()
    ctx.store.save()
    return settled


def _trash_if_safe(
    apple_id: str, entry: dict, library: dict[str, LibraryEntry], media_root: str | None
) -> None:
    """Trash the audio file only if every check agrees it belongs to that track."""
    stored_path = str(entry.get("file_path") or "")
    scanned = library.get(apple_id)
    scanned_path = scanned.file_path if scanned else ""
    if not stored_path or not scanned_path or not media_root:
        log_event("discovery_trash_skipped", apple_id=apple_id, reason="unknown_location")
        return
    if os.path.realpath(stored_path) != os.path.realpath(scanned_path):
        log_event("discovery_trash_skipped", apple_id=apple_id, reason="location_mismatch")
        return
    if apple_service.track_location(apple_id) is not None:
        log_event("discovery_trash_skipped", apple_id=apple_id, reason="track_still_there")
        return
    shared = any(
        other_id != apple_id
        and entry.file_path
        and os.path.realpath(entry.file_path) == os.path.realpath(scanned_path)
        for other_id, entry in library.items()
    )
    if shared:
        log_event("discovery_trash_skipped", apple_id=apple_id, reason="file_shared")
        return
    trashed = apple_service.trash_file(scanned_path, media_root)
    log_event("discovery_trash", apple_id=apple_id, ok=trashed)


def _rebuild_playlist(ctx: DiscoveryContext) -> int | None:
    """Make "Découverte" hold exactly the tracks on trial, in playlist order.

    Targets only the stored persistent ID. If it is gone, a new playlist is
    created — never when a user playlist already bears the name. Returns
    the track count afterwards, None when nothing could be done.
    """
    store = ctx.store
    wanted = _playlist_order(store.active())
    playlists = apple_service.list_user_playlists()
    if playlists is None:
        log_event("discovery_playlists_unavailable")
        return None
    playlist_id = store.playlist_id()
    if not playlist_id or all(item.persistent_id != playlist_id for item in playlists):
        if not wanted:
            return 0
        if apple_service.user_playlist_named_exists(PLAYLIST_NAME) is not False:
            log_event("discovery_playlist_name_taken")
            return None
        created = apple_service.create_user_playlist(PLAYLIST_NAME)
        if not created:
            log_event("discovery_playlist_create_failed")
            return None
        store.set_playlist_id(created)
        playlist_id = created
    managed = set(store.active()) | store.history_apple_ids()
    count = apple_service.rebuild_playlist_by_id(playlist_id, wanted, managed)
    if count is None:
        log_event("discovery_playlist_rebuild_failed")
    elif count != len(wanted):
        log_event("discovery_playlist_count_mismatch", expected=len(wanted), got=count)
    return count


def _playlist_order(active: dict[str, dict]) -> list[str]:
    """Trial tracks oldest run first, each run in its interleaved order."""
    return sorted(
        active,
        key=lambda apple_id: (
            str(active[apple_id].get("added_at") or ""),
            int(active[apple_id].get("position") or 0),
        ),
    )


def _genre_catalog(store: DiscoveryStore, now: datetime) -> dict[str, int] | None:
    """Deezer genre catalog, cached in discovery.json (fetched once a month)."""
    cached = store.genre_catalog(now)
    if cached is not None:
        return cached
    catalog = deezer_discovery.genre_catalog()
    if catalog:
        store.set_genre_catalog(catalog, now)
    return catalog


def _apple_id_alive(apple_id: str) -> bool:
    """True if ``apple_id`` exists in Apple Music (unanswerable → assume alive)."""
    try:
        answered, alive = apple_service.apple_ids_exist_checked([apple_id])
    except Exception:  # noqa: BLE001
        return True
    return apple_id in alive if answered else True
