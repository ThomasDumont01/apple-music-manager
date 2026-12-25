"""Tests for pipeline/batch_import.py — shared sequential import."""

from pathlib import Path
from unittest.mock import patch

import pytest

from music_manager.core.config import Paths
from music_manager.core.models import PendingTrack, Track
from music_manager.pipeline.batch_import import BatchItem, import_batch, unresolved_reason
from music_manager.services.albums import Albums
from music_manager.services.tracks import Tracks

_IMPORT = "music_manager.pipeline.importer.import_resolved_track"
_VALID = "ABCDEF0123456789"


@pytest.fixture
def ctx(tmp_path: Path):
    root = tmp_path / "music"
    (root / ".data").mkdir(parents=True)
    paths = Paths(str(root))
    return paths, Tracks(paths.tracks_path), Albums(paths.albums_path)


def _status() -> dict:
    return {"current": 0, "current_title": "", "completed": [], "failed": [], "skipped": []}


def _run(
    ctx,
    items,
    resolve,
    *,
    alive=lambda _a: True,
    cancel=lambda: False,
    skip=None,
    on_imported=None,
):
    paths, tracks, albums = ctx
    status = _status()
    writes: list[dict] = []
    seen: list[tuple] = []
    result = import_batch(
        items,
        paths=paths,
        tracks_store=tracks,
        albums_store=albums,
        status=status,
        write_status=lambda payload: writes.append(dict(payload)),
        resolve=resolve,
        is_alive=alive,
        should_cancel=cancel,
        skip_index=skip or {},
        on_imported=on_imported or (lambda item, track: seen.append((item.isrc, track.apple_id))),
    )
    return result, status, writes, seen


def _track(isrc: str) -> Track:
    return Track(isrc=isrc, title="T", artist="A", album="B")


def _fake_import(apple_id: str):
    def _impl(track, _paths, tracks, _albums, **_kwargs):
        track.apple_id = apple_id
        tracks.add(apple_id, {**track.to_dict(), "origin": "imported"})
        return None

    return _impl


def test_discovery_origin_applied_and_callback_called(ctx) -> None:
    item = BatchItem(isrc="frabc1234567", deezer_id=5, origin="discovery")
    with (
        patch(_IMPORT, side_effect=_fake_import(_VALID)),
        patch("music_manager.services.apple.track_location", return_value=None),
    ):
        result, status, writes, seen = _run(ctx, [item], lambda _i: _track("FRABC1234567"))
    tracks = ctx[1]
    assert tracks.get_by_apple_id(_VALID)["origin"] == "discovery"
    assert tracks.get_by_isrc("FRABC1234567") is not None
    assert result.imported == {"FRABC1234567": _VALID}
    assert seen == [("frabc1234567", _VALID)]
    assert status["completed"][0]["isrc"] == "FRABC1234567"
    assert writes  # crash-safe status updates


def test_file_missing_after_import_is_a_failure(ctx, tmp_path: Path) -> None:
    """Music kept a reference to the deleted download → reported, not 'completed'."""
    item = BatchItem(isrc="FRABC1234567", deezer_id=0, origin="discovery")
    gone = str(tmp_path / "deleted.m4a")
    with (
        patch(_IMPORT, side_effect=_fake_import(_VALID)),
        patch("music_manager.services.apple.track_location", return_value=gone),
    ):
        result, status, _w, seen = _run(ctx, [item], lambda _i: _track("FRABC1234567"))
    assert status["failed"][0]["reason"] == "apple_file_missing"
    # Discovery: still put on trial so the next refresh removes the dead track.
    assert seen == [("FRABC1234567", _VALID)]
    assert result.imported == {}


def test_file_missing_widget_import_not_recorded(ctx, tmp_path: Path) -> None:
    item = BatchItem(isrc="FRABC1234567", deezer_id=0, origin="imported")
    gone = str(tmp_path / "deleted.m4a")
    with (
        patch(_IMPORT, side_effect=_fake_import(_VALID)),
        patch("music_manager.services.apple.track_location", return_value=gone),
    ):
        _result, status, _w, seen = _run(ctx, [item], lambda _i: _track("FRABC1234567"))
    assert status["failed"][0]["reason"] == "apple_file_missing"
    assert seen == []


def test_tracks_saved_before_caller_records_import(ctx) -> None:
    """Crash safety: when on_imported runs, tracks.json already has the track."""
    paths, _tracks, _albums = ctx
    item = BatchItem(isrc="FRABC1234567", deezer_id=0, origin="discovery")
    on_disk: list[bool] = []

    def _record(_item, track) -> None:
        on_disk.append(track.apple_id in Path(paths.tracks_path).read_text())

    with (
        patch(_IMPORT, side_effect=_fake_import(_VALID)),
        patch("music_manager.services.apple.track_location", return_value=None),
    ):
        _run(ctx, [item], lambda _i: _track("FRABC1234567"), on_imported=_record)
    assert on_disk == [True]


def test_location_reused_from_importer_no_second_lookup(ctx) -> None:
    from music_manager.pipeline import importer  # noqa: PLC0415

    item = BatchItem(isrc="FRABC1234567", deezer_id=0, origin="discovery")

    def _import_with_location(track, *_args, **_kwargs):
        result = _fake_import(_VALID)(track, *_args)
        importer._LOCATIONS[_VALID] = None  # importer already asked Music
        return result

    with (
        patch(_IMPORT, side_effect=_import_with_location),
        patch("music_manager.services.apple.track_location") as lookup,
    ):
        _result, status, _w, _seen = _run(ctx, [item], lambda _i: _track("FRABC1234567"))
    lookup.assert_not_called()
    assert status["completed"]


def test_existing_alive_track_reused_without_import(ctx) -> None:
    tracks = ctx[1]
    tracks.add(_VALID, {"isrc": "FRABC1234567", "apple_id": _VALID, "title": "T"})
    with patch(_IMPORT) as mock_import:
        result, status, _w, seen = _run(
            ctx, [BatchItem("FRABC1234567", 0, "imported")], lambda _i: None
        )
    mock_import.assert_not_called()
    assert status["completed"][0]["apple_id"] == _VALID
    assert result.imported == {} and seen == []


def test_unresolved_not_on_deezer_vs_outage(ctx) -> None:
    from music_manager.services import resolver  # noqa: PLC0415

    with patch.object(resolver, "_consecutive_failures", 0):
        _r, status, _w, _s = _run(ctx, [BatchItem("FRABC1234567", 0, "x")], lambda _i: None)
    assert status["failed"][0]["reason"] == "not_on_deezer"
    with patch.object(resolver, "_consecutive_failures", 2):
        _r, status, _w, _s = _run(ctx, [BatchItem("FRABC1234567", 0, "x")], lambda _i: None)
    assert status["failed"][0]["reason"] == "deezer_unavailable"


def test_unresolved_reason_prefers_resolver_probe() -> None:
    from music_manager.services import resolver  # noqa: PLC0415

    with patch.object(resolver, "deezer_unavailable", lambda: True, create=True):
        assert unresolved_reason() == "deezer_unavailable"
    with patch.object(resolver, "deezer_unavailable", lambda: False, create=True):
        assert unresolved_reason() == "not_on_deezer"


def test_pending_is_discarded_and_failure_recorded(ctx) -> None:
    pending = PendingTrack(reason="youtube_failed", detail="youtube_blocked")
    with (
        patch(_IMPORT, return_value=pending),
        patch("music_manager.pipeline.importer.discard_pending") as mock_discard,
    ):
        result, status, _w, _s = _run(
            ctx, [BatchItem("FRABC1234567", 0, "x")], lambda _i: _track("FRABC1234567")
        )
    mock_discard.assert_called_once_with(pending)
    assert result.new_failures[0]["detail"] == "youtube_blocked"


def test_cancel_and_skip_index(ctx) -> None:
    result, status, _w, _s = _run(
        ctx, [BatchItem("FRABC1234567", 0, "x")], lambda _i: None, cancel=lambda: True
    )
    assert result.cancelled and status["failed"] == []
    skip = {"FRABC1234567": {"detail": "youtube_not_found", "title": "T"}}
    _r, status, _w, _s = _run(ctx, [BatchItem("frabc1234567", 0, "x")], lambda _i: None, skip=skip)
    assert status["skipped"][0]["reason"] == "recently_failed"


def test_import_exception_never_aborts_batch(ctx) -> None:
    items = [BatchItem("FRABC1234567", 0, "x"), BatchItem("USUM71916175", 0, "x")]
    calls = iter([RuntimeError("boom"), None])

    def _impl(track, _p, tracks, _a, **_kwargs):
        outcome = next(calls)
        if outcome:
            raise outcome
        track.apple_id = _VALID
        tracks.add(_VALID, track.to_dict())
        return None

    with (
        patch(_IMPORT, side_effect=_impl),
        patch("music_manager.services.apple.track_location", return_value=None),
    ):
        result, status, _w, _s = _run(ctx, items, lambda item: _track(item.isrc))
    assert status["failed"][0]["reason"] == "import_error"
    assert result.imported == {"USUM71916175": _VALID}


def test_status_reports_apple_import_phase_then_clears_it(ctx) -> None:
    """Cancel feedback: the status says Apple Music is importing (uncancellable)."""
    from music_manager.pipeline.batch_import import IMPORT_PHASE_APPLE  # noqa: PLC0415

    item = BatchItem(isrc="FRABC1234567", deezer_id=0, origin="imported")

    def _impl(track, _paths, tracks, _albums, *, on_apple_import):
        on_apple_import()  # importer: right before Apple Music's add
        track.apple_id = _VALID
        tracks.add(_VALID, track.to_dict())
        return None

    with (
        patch(_IMPORT, side_effect=_impl),
        patch("music_manager.services.apple.track_location", return_value=None),
    ):
        _result, status, writes, _seen = _run(ctx, [item], lambda _i: _track("FRABC1234567"))
    phases = [write.get("import_phase") for write in writes]
    assert IMPORT_PHASE_APPLE in phases
    assert status["import_phase"] == ""
    assert writes[-1]["import_phase"] == ""


def test_finalize_import_calls_hook_before_apple_import(ctx, tmp_path: Path) -> None:
    from music_manager.pipeline import importer  # noqa: PLC0415

    order: list[str] = []
    dl_path = tmp_path / "a.m4a"
    dl_path.write_bytes(b"audio")
    _paths, tracks, _albums = ctx

    def _import_file(_path, *, exclude_ids):
        order.append("import_file")
        raise RuntimeError("refused")

    with (
        patch.object(importer, "import_file", side_effect=_import_file),
        patch.object(importer, "tag_audio_file", return_value=True),
    ):
        pending = importer.finalize_import(
            _track("FRABC1234567"),
            str(dl_path),
            "",
            tracks,
            "T",
            "A",
            "Al",
            on_apple_import=lambda: order.append("hook"),
        )
    assert order == ["hook", "import_file"]
    assert pending is not None and pending.reason == "apple_import_failed"
