"""Discovery controller — thin bridge between the UI and pipeline/discovery.

The Textual UI holds the UI lock (no widget job can run meanwhile) and its
own stores; this module only wires them to ``pipeline.discovery.refresh``.
All functions are blocking: the UI calls them from a worker thread.
"""

from collections.abc import Callable
from datetime import UTC, datetime

from music_manager.core.config import Paths
from music_manager.pipeline.batch_import import IMPORT_PHASE_APPLE
from music_manager.pipeline.discovery import plan_counts, refresh
from music_manager.pipeline.sync import sync_library
from music_manager.services import apple as apple_service
from music_manager.services.albums import Albums
from music_manager.services.apple import Apple
from music_manager.services.discovery_store import (
    DEFAULT_SETTINGS,
    SETTING_BOUNDS,
    DiscoveryStore,
)
from music_manager.services.tracks import Tracks

# ── Constants ────────────────────────────────────────────────────────────────

# Settings the UI edits: defaults + inclusive (low, high) bounds per key,
# straight from the store that validates them (single source of truth).
SETTING_DEFAULTS: dict[str, int] = dict(DEFAULT_SETTINGS)
SETTING_LIMITS: dict[str, tuple[int, int]] = dict(SETTING_BOUNDS)
# status["import_phase"] while Apple Music imports a file (not interruptible).
APPLE_IMPORT_PHASE = IMPORT_PHASE_APPLE

# ── Entry point ──────────────────────────────────────────────────────────────


def preview(paths: Paths, tracks_store: Tracks, albums_store: Albums, apple: Apple) -> dict:
    """What a refresh would do — nothing written, nothing sent to Apple Music.

    Deezer lookups are made (and cached in memory only). Uses the library
    scanned at launch; ``albums_store`` is left untouched. Returns ``{"counts": {...}, "plan":
    {...}}`` (same shapes as ``discovery-refresh --dry-run``).
    """
    # A throwaway albums store: resolutions made while planning must not end
    # up in albums.json through the UI's next save.
    scratch_albums = Albums(paths.albums_path)
    outcome = refresh(
        **_common(paths, tracks_store, scratch_albums, apple.get_all(), library_trusted=True),
        dry_run=True,
        force=False,
        status=_new_status(),
        write_status=lambda _status: None,
        should_cancel=lambda: False,
    )
    return {"counts": plan_counts(outcome.plan), "plan": outcome.plan.summary()}


def run(
    paths: Paths,
    tracks_store: Tracks,
    albums_store: Albums,
    apple: Apple,
    *,
    on_progress: Callable[[dict], None],
    should_cancel: Callable[[], bool],
    force: bool,
) -> dict:
    """Rescan, sync, then refresh for real.

    ``on_progress`` receives a copy of the live status after each step
    (``phase``: plan/classify/import/remove/playlist, ``current``/``total``,
    ``current_title``, ``completed``/``failed``/``skipped``). Returns
    ``{"summary": {...} | None, "counts": {...}, "failed": [...]}``;
    ``summary["cancelled"]`` tells a cancelled run apart.
    """
    from music_manager.cli.failures import clear_failures, record_failures  # noqa: PLC0415
    from music_manager.pipeline.importer import cleanup_covers  # noqa: PLC0415

    library = apple.scan()
    sync = sync_library(
        library,
        tracks_store,
        albums_store,
        persist=True,
        loved_known=apple_service.last_scan_favorites() is not None,
    )
    status = _new_status()
    try:
        outcome = refresh(
            **_common(
                paths,
                tracks_store,
                albums_store,
                library,
                library_trusted=not sync.removal_blocked,
            ),
            dry_run=False,
            force=force,
            status=status,
            write_status=lambda payload: on_progress(dict(payload)),
            should_cancel=should_cancel,
        )
    finally:
        cleanup_covers(paths.tmp_dir)
    record_failures(paths.widget_failures_path, outcome.new_failures)
    if outcome.imported_isrcs:
        clear_failures(paths.widget_failures_path, outcome.imported_isrcs)
    return {
        "summary": outcome.summary,
        "counts": plan_counts(outcome.plan),
        "failed": list(status.get("failed") or []),
    }


def get_settings(paths: Paths) -> dict[str, int]:
    """``{"size": int, "max_imports_per_run": int}`` (size = tracks in "Découverte")."""
    return DiscoveryStore(paths.discovery_path).settings()


def update_settings(paths: Paths, updates: dict) -> dict[str, int]:
    """Validate + save settings. Raises ValueError on an out-of-range value."""
    store = DiscoveryStore(paths.discovery_path)
    result = store.update_settings(updates)
    store.save()
    return result


def last_run(paths: Paths) -> dict:
    """Summary of the last refresh ({} if never run)."""
    return DiscoveryStore(paths.discovery_path).last_run()


# ── Private Functions ────────────────────────────────────────────────────────


def _common(
    paths: Paths,
    tracks_store: Tracks,
    albums_store: Albums,
    library: dict,
    *,
    library_trusted: bool,
) -> dict:
    store = DiscoveryStore(paths.discovery_path)
    settings = store.settings()
    return {
        "paths": paths,
        "tracks_store": tracks_store,
        "albums_store": albums_store,
        "store": store,
        "library": library,
        "library_trusted": library_trusted,
        "now": datetime.now(UTC),
        "size": settings["size"],
        "max_imports": settings["max_imports_per_run"],
    }


def _new_status() -> dict:
    return {
        "current": 0,
        "total": 0,
        "current_title": "",
        "completed": [],
        "failed": [],
        "skipped": [],
        "kind": "discovery",
    }
