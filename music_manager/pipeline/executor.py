"""Parallel import pipeline — three-stage concurrent track import.

Stage 1 (Searcher):   YouTube search + cover download — 1 thread, throttled
Stage 2 (Downloader): YouTube download + strip tags — N threads, parallel
Stage 3 (Importer):   Mutagen tag + Apple Music import — 1 thread, sequential

Each stage reuses the per-track steps of pipeline/importer.py (same retry
policy, same precise failure ``detail``, same store entry) — only the
scheduling differs.

Bounded queues between stages allow search/download/import to overlap.
Crash safety: tracks_store saved every _SAVE_INTERVAL successful imports.
"""

import queue
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from music_manager.core.config import Paths
from music_manager.core.logger import log_event, log_worker_error
from music_manager.core.models import PendingTrack, Track
from music_manager.pipeline import importer as steps
from music_manager.services.albums import Albums
from music_manager.services.tracks import Tracks

# ── Constants ────────────────────────────────────────────────────────────────

_DOWNLOAD_WORKERS = 2
_QUEUE_SIZE = 5
_SAVE_INTERVAL = 10
_POLL_TIMEOUT = 1.0  # seconds — queue poll interval for cancel checks

_STOP = object()  # sentinel signaling end of queue


# ── Result type ──────────────────────────────────────────────────────────────


@dataclass
class BatchResult:
    """Summary of a pipelined batch import."""

    imported: int = 0
    pending: list[PendingTrack] = field(default_factory=list)


# ── Internal data flowing between stages ─────────────────────────────────────


@dataclass
class _SearchResult:
    track: Track
    cover_path: str
    yt_candidates: list[dict]
    csv_title: str
    csv_artist: str
    csv_album: str


@dataclass
class _DownloadResult:
    track: Track
    cover_path: str
    audio_path: str
    actual_duration: int | None
    csv_title: str
    csv_artist: str
    csv_album: str


# ── Entry point ──────────────────────────────────────────────────────────────


def run_import_pipeline(
    tracks: list[tuple[Track, str, str, str]],
    paths: Paths,
    tracks_store: Tracks,
    albums_store: Albums,
    on_progress: Callable[[int, int], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
) -> BatchResult:
    """Import tracks using a parallel three-stage pipeline.

    Args:
        tracks: list of (Track, csv_title, csv_artist, csv_album) tuples.
        paths: application paths.
        tracks_store: tracks store (thread-safe via RLock).
        albums_store: albums store (thread-safe via RLock).
        on_progress: callback(done, total) called after each track completes.
        should_cancel: returns True to request graceful cancellation.

    Returns:
        BatchResult with imported count and pending tracks.
    """
    if not tracks:
        return BatchResult()

    pipeline_t0 = time.monotonic()
    total = len(tracks)
    cancel = threading.Event()
    result = BatchResult()
    result_lock = threading.Lock()
    done_count = [0]  # mutable counter shared across threads

    # Bounded queues between stages
    search_q: queue.Queue[tuple[Track, str, str, str] | object] = queue.Queue(
        maxsize=_QUEUE_SIZE,
    )
    download_q: queue.Queue[_SearchResult | object] = queue.Queue(
        maxsize=_QUEUE_SIZE,
    )
    import_q: queue.Queue[_DownloadResult | object] = queue.Queue(
        maxsize=_QUEUE_SIZE,
    )

    # Track active downloaders for clean shutdown
    active_downloaders = [_DOWNLOAD_WORKERS]
    active_lock = threading.Lock()

    def is_cancelled() -> bool:
        if cancel.is_set():
            return True
        if should_cancel and should_cancel():
            cancel.set()
            return True
        return False

    def safe_put(target_q: queue.Queue, item: object) -> bool:
        """Put item in queue, respecting cancellation. Returns False if cancelled."""
        while not is_cancelled():
            try:
                target_q.put(item, timeout=_POLL_TIMEOUT)
                return True
            except queue.Full:
                continue
        return False

    def record_pending(pending: PendingTrack) -> None:
        with result_lock:
            result.pending.append(pending)
            done_count[0] += 1
            if on_progress:
                on_progress(done_count[0], total)

    def record_success() -> None:
        with result_lock:
            result.imported += 1
            done_count[0] += 1
            if on_progress:
                on_progress(done_count[0], total)

    # ── Stage 1: Searcher ────────────────────────────────────────────────

    def searcher() -> None:
        try:
            while True:
                try:
                    item = search_q.get(timeout=_POLL_TIMEOUT)
                except queue.Empty:
                    if is_cancelled():
                        break
                    continue

                if item is _STOP:
                    break
                if is_cancelled():
                    break

                track, csv_title, csv_artist, csv_album = item  # type: ignore[misc]

                # Cover download (cached per album_id)
                cover_path = steps.download_cover(track, paths, albums_store)

                # YouTube search (throttled globally)
                candidates, search_error = steps.search_candidates(track)
                if not candidates:
                    log_event(
                        "import_track_failed",
                        isrc=track.isrc,
                        title=track.title,
                        artist=track.artist,
                        album=track.album,
                        reason="youtube_failed",
                        detail=search_error,
                    )
                    record_pending(
                        steps.make_pending(
                            track,
                            "youtube_failed",
                            csv_title,
                            csv_artist,
                            csv_album,
                            detail=search_error,
                        )
                    )
                    continue

                search_result = _SearchResult(
                    track=track,
                    cover_path=cover_path,
                    yt_candidates=candidates,
                    csv_title=csv_title,
                    csv_artist=csv_artist,
                    csv_album=csv_album,
                )
                if not safe_put(download_q, search_result):
                    break
        except Exception as exc:  # noqa: BLE001
            log_worker_error(exc)
        finally:
            # Signal all downloaders to stop
            for _ in range(_DOWNLOAD_WORKERS):
                try:
                    download_q.put(_STOP, timeout=5)
                except queue.Full:
                    pass

    # ── Stage 2: Downloader ──────────────────────────────────────────────

    def downloader() -> None:
        try:
            while True:
                try:
                    item = download_q.get(timeout=_POLL_TIMEOUT)
                except queue.Empty:
                    if is_cancelled():
                        break
                    continue

                if item is _STOP:
                    break
                if is_cancelled():
                    break

                search_result: _SearchResult = item  # type: ignore[assignment]
                track = search_result.track
                candidates = search_result.yt_candidates

                # Falls back to the next candidates when the best is blocked
                dl_path, actual_duration, used_index, download_error = steps.download_first_usable(
                    candidates, paths.tmp_dir
                )

                if dl_path is None:
                    detail = download_error or steps.ERROR_OTHER
                    log_event(
                        "import_track_failed",
                        isrc=track.isrc,
                        title=track.title,
                        artist=track.artist,
                        reason="youtube_failed",
                        detail=detail,
                        candidates_tried=len(candidates),
                    )
                    record_pending(
                        steps.make_pending(
                            track,
                            "youtube_failed",
                            search_result.csv_title,
                            search_result.csv_artist,
                            search_result.csv_album,
                            detail=detail,
                            youtube_candidates=candidates,
                        )
                    )
                    continue

                if steps.is_duration_suspect(actual_duration, track.duration):
                    log_event(
                        "import_track_failed",
                        isrc=track.isrc,
                        title=track.title,
                        artist=track.artist,
                        reason="duration_suspect",
                        expected=track.duration,
                        actual=actual_duration,
                    )
                    record_pending(
                        steps.make_pending(
                            track,
                            "duration_suspect",
                            search_result.csv_title,
                            search_result.csv_artist,
                            search_result.csv_album,
                            dl_path=dl_path,
                            actual_duration=actual_duration,
                            youtube_candidates=[
                                candidate
                                for index, candidate in enumerate(candidates)
                                if index != used_index
                            ],
                        )
                    )
                    continue

                download_result = _DownloadResult(
                    track=track,
                    cover_path=search_result.cover_path,
                    audio_path=dl_path,
                    actual_duration=actual_duration,
                    csv_title=search_result.csv_title,
                    csv_artist=search_result.csv_artist,
                    csv_album=search_result.csv_album,
                )
                if not safe_put(import_q, download_result):
                    break

        except Exception as exc:  # noqa: BLE001
            log_worker_error(exc)
        finally:
            # Last downloader signals the importer
            with active_lock:
                active_downloaders[0] -= 1
                if active_downloaders[0] == 0:
                    try:
                        import_q.put(_STOP, timeout=5)
                    except queue.Full:
                        pass

    # ── Stage 3: Importer ────────────────────────────────────────────────

    def importer() -> None:
        imports_since_save = 0

        try:
            while True:
                try:
                    item = import_q.get(timeout=_POLL_TIMEOUT)
                except queue.Empty:
                    if is_cancelled():
                        break
                    continue

                if item is _STOP:
                    break
                if is_cancelled():
                    break

                download_result: _DownloadResult = item  # type: ignore[assignment]
                track = download_result.track

                # Tag + Apple Music import (sequential — OS limitation) + store
                pending = steps.finalize_import(
                    track,
                    download_result.audio_path,
                    download_result.cover_path,
                    tracks_store,
                    download_result.csv_title or track.title,
                    download_result.csv_artist or track.artist,
                    download_result.csv_album or track.album,
                )
                if pending is not None:
                    record_pending(pending)
                    continue
                record_success()

                # Periodic crash-safe save
                imports_since_save += 1
                if imports_since_save >= _SAVE_INTERVAL:
                    tracks_store.save()
                    imports_since_save = 0

        except Exception as exc:  # noqa: BLE001
            log_worker_error(exc)

    # ── Launch pipeline ──────────────────────────────────────────────────

    threads: list[threading.Thread] = []

    threads.append(threading.Thread(target=searcher, name="pipeline-search", daemon=True))
    for worker_index in range(_DOWNLOAD_WORKERS):
        threads.append(
            threading.Thread(
                target=downloader,
                name=f"pipeline-download-{worker_index}",
                daemon=True,
            )
        )
    threads.append(threading.Thread(target=importer, name="pipeline-import", daemon=True))

    for thread in threads:
        thread.start()

    # Feed tracks into search queue
    for item in tracks:
        if is_cancelled():
            break
        safe_put(search_q, item)

    # Signal end of input
    safe_put(search_q, _STOP)

    # Wait for all threads to finish
    for thread in threads:
        thread.join()

    # Final save
    tracks_store.save()

    pipeline_ms = int((time.monotonic() - pipeline_t0) * 1000)
    log_event(
        "pipeline_summary",
        total=total,
        imported=result.imported,
        failed=len(result.pending),
        duration_ms=pipeline_ms,
    )

    return result
