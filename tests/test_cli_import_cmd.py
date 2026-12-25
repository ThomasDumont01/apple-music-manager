"""Tests for music_manager/cli/import_cmd.py."""

import json
from datetime import datetime
from pathlib import Path
from unittest.mock import ANY, patch

import pytest

from music_manager.cli import dispatch, import_cmd
from music_manager.cli.failures import load_failures, record_failures
from music_manager.cli.lock import acquire_lock, release_lock
from music_manager.core.config import Paths
from music_manager.core.models import PendingTrack, Track
from music_manager.services.tracks import Tracks

# ── Fixtures ────────────────────────────────────────────────────────────────


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Configure a sandboxed data root + CONFIG_DIR."""
    data_root = tmp_path / "music"
    data_root.mkdir()
    (data_root / ".data").mkdir()

    config_dir = tmp_path / "config"
    config_dir.mkdir()

    monkeypatch.setattr("music_manager.core.config.CONFIG_DIR", str(config_dir))
    monkeypatch.setattr(
        "music_manager.core.config.load_config",
        lambda: {"data_root": str(data_root)},
    )
    monkeypatch.setattr(
        "music_manager.cli.import_cmd.load_config",
        lambda: {"data_root": str(data_root)},
    )

    paths = Paths(str(data_root))
    return paths


def _track(isrc: str = "FRABC1234567") -> Track:
    return Track(isrc=isrc, title="Bad Guy", artist="Billie Eilish", album="WAFL")


# ── Argument parsing ───────────────────────────────────────────────────────


def test_parse_isrcs_filters_invalid_tokens() -> None:
    """Anti-injection: only canonical 12-char alphanumeric ISRCs survive."""
    result = import_cmd._parse_isrcs("FRABC1234567,usum71916175,; rm -rf /,SHORTONE,FRABC1234567")
    # `usum71916175` uppercased = USUM71916175 ✓ ; ";" / "SHORTONE" rejected ;
    # duplicate FRABC1234567 deduped.
    assert result == ["FRABC1234567", "USUM71916175"]


def test_parse_isrcs_returns_empty_for_no_valid_input() -> None:
    assert import_cmd._parse_isrcs("") == []
    assert import_cmd._parse_isrcs(",,;,;") == []


def test_parse_deezer_ids_keeps_positions_and_rejects_invalid_values() -> None:
    """The optional widget ids cannot shift onto another selected track."""
    assert import_cmd._parse_deezer_ids(
        "42,bad,99,123", "FRABC1234567,not-an-isrc,USUM71916175,FRABC1234567"
    ) == [42, 99]


def test_main_rejects_invalid_isrc_list(env: Paths) -> None:
    """If nothing parses, exit with EXIT_INVALID."""
    code = import_cmd.main(["NOT-VALID-INPUT"])
    assert code == import_cmd.EXIT_INVALID


# ── UI lock check ──────────────────────────────────────────────────────────


def test_blocked_when_ui_lock_held(env: Paths) -> None:
    """If the Textual UI lock is held by a live PID, refuse + write status."""
    acquire_lock(env.ui_lock_path)
    try:
        code = import_cmd.main(["FRABC1234567"])
    finally:
        release_lock(env.ui_lock_path)
    assert code == import_cmd.EXIT_USAGE
    status = json.loads(Path(env.widget_status_path).read_text())
    assert status["status"] == "blocked"
    assert status["reason"] == "ui_running"


def test_ignores_stale_ui_lock(env: Paths) -> None:
    """A stale UI lock (dead PID) does not block — the import proceeds."""
    Path(env.ui_lock_path).parent.mkdir(parents=True, exist_ok=True)
    Path(env.ui_lock_path).write_text("0")  # PID 0 is never alive
    with (
        patch("music_manager.cli.import_cmd.resolve_by_isrc", return_value=None),
        patch("music_manager.cli.import_cmd.init_logger"),
        patch("music_manager.cli.import_cmd.configure_resolver"),
    ):
        code = import_cmd.main(["FRABC1234567"])
    assert code == import_cmd.EXIT_OK


# ── Detach ─────────────────────────────────────────────────────────────────


def test_detach_returns_immediately(env: Paths) -> None:
    """--detach spawns a detached worker and the foreground call returns OK."""
    with patch("music_manager.cli.import_cmd.subprocess.Popen") as mock_popen:
        code = import_cmd.main(["FRABC1234567", "--detach"])
    mock_popen.assert_called_once()
    args = mock_popen.call_args
    assert args.kwargs.get("start_new_session") is True
    assert code == import_cmd.EXIT_OK


def test_detach_forwards_selected_deezer_ids(env: Paths) -> None:
    """The detached worker receives the exact editions selected in the widget."""
    with patch("music_manager.cli.import_cmd.subprocess.Popen") as mock_popen:
        code = import_cmd.main(["FRABC1234567", "--deezer-ids", "4242", "--detach"])

    assert code == import_cmd.EXIT_OK
    cmd = mock_popen.call_args.args[0]
    assert "--deezer-ids" in cmd
    assert "4242" in cmd


# ── Run logic ──────────────────────────────────────────────────────────────


def test_run_writes_running_then_done_status(env: Paths) -> None:
    """A successful import transitions through running → done with completed list."""

    def fake_import(track: Track, _paths, _tracks, _albums, **_kwargs):
        track.apple_id = "AP_" + track.isrc
        return None

    with (
        patch(
            "music_manager.cli.import_cmd.resolve_by_isrc",
            side_effect=lambda isrc, _albums: _track(isrc),
        ),
        patch(
            "music_manager.pipeline.importer.import_resolved_track",
            side_effect=fake_import,
        ),
        patch("music_manager.cli.import_cmd.init_logger"),
        patch("music_manager.cli.import_cmd.configure_resolver"),
    ):
        code = import_cmd.main(["FRABC1234567,USUM71916175"])

    assert code == import_cmd.EXIT_OK
    status = json.loads(Path(env.widget_status_path).read_text())
    assert status["status"] == "done"
    assert status["total"] == 2
    completed_isrcs = [c["isrc"] for c in status["completed"]]
    assert completed_isrcs == ["FRABC1234567", "USUM71916175"]


def test_widget_import_preserves_the_selected_deezer_edition(env: Paths) -> None:
    """A selected Deezer id wins over the ambiguous ISRC endpoint."""

    def fake_import(track: Track, _paths, _tracks, _albums, **_kwargs):
        track.apple_id = "AP_SELECTED"
        return None

    selected = _track("FRABC1234567")
    selected.album = "The Chosen Album"
    with (
        patch("music_manager.cli.import_cmd.resolve_by_id", return_value=selected) as by_id,
        patch("music_manager.cli.import_cmd.resolve_by_isrc") as by_isrc,
        patch("music_manager.pipeline.importer.import_resolved_track", side_effect=fake_import),
        patch("music_manager.cli.import_cmd.init_logger"),
        patch("music_manager.cli.import_cmd.configure_resolver"),
    ):
        code = import_cmd.main(["FRABC1234567", "--deezer-ids", "4242"])

    assert code == import_cmd.EXIT_OK
    by_id.assert_called_once_with(4242, ANY)
    by_isrc.assert_not_called()


def test_widget_import_falls_back_when_selected_id_has_another_isrc(env: Paths) -> None:
    """A stale id must never import an unrelated song."""

    def fake_import(track: Track, _paths, _tracks, _albums, **_kwargs):
        track.apple_id = "AP_FALLBACK"
        return None

    wrong = _track("USUM71916175")
    with (
        patch("music_manager.cli.import_cmd.resolve_by_id", return_value=wrong),
        patch(
            "music_manager.cli.import_cmd.resolve_by_isrc",
            return_value=_track("FRABC1234567"),
        ) as by_isrc,
        patch("music_manager.pipeline.importer.import_resolved_track", side_effect=fake_import),
        patch("music_manager.cli.import_cmd.init_logger"),
        patch("music_manager.cli.import_cmd.configure_resolver"),
    ):
        code = import_cmd.main(["FRABC1234567", "--deezer-ids", "4242"])

    assert code == import_cmd.EXIT_OK
    by_isrc.assert_called_once()


def test_run_records_unresolved_isrc_as_failed(env: Paths) -> None:
    """ISRC not on Deezer → registered in 'failed' but run completes."""
    with (
        patch("music_manager.cli.import_cmd.resolve_by_isrc", return_value=None),
        patch("music_manager.cli.import_cmd.init_logger"),
        patch("music_manager.cli.import_cmd.configure_resolver"),
    ):
        code = import_cmd.main(["FRABC1234567"])
    assert code == import_cmd.EXIT_OK
    status = json.loads(Path(env.widget_status_path).read_text())
    assert status["failed"] == [
        {
            "isrc": "FRABC1234567",
            "reason": "not_on_deezer",
            "detail": "not_on_deezer",
            "title": "",
            "artist": "",
        }
    ]
    assert status["completed"] == []


def test_run_continues_after_single_failure(env: Paths) -> None:
    """One import raising doesn't abort the whole batch."""

    def flaky_import(track: Track, *_args, **_kwargs):
        if track.isrc.startswith("BAD"):
            raise RuntimeError("yt-dlp boom")
        track.apple_id = "AP_" + track.isrc
        return None

    def fake_resolve(isrc: str, _albums, **_kwargs):
        return _track(isrc)

    with (
        patch(
            "music_manager.cli.import_cmd.resolve_by_isrc",
            side_effect=fake_resolve,
        ),
        patch(
            "music_manager.pipeline.importer.import_resolved_track",
            side_effect=flaky_import,
        ),
        patch("music_manager.cli.import_cmd.init_logger"),
        patch("music_manager.cli.import_cmd.configure_resolver"),
    ):
        # Force BAD123456789 to look like a valid ISRC: 12 chars, alphanumeric.
        import_cmd.main(["FRABC1234567,BAD123456789"])

    status = json.loads(Path(env.widget_status_path).read_text())
    assert {c["isrc"] for c in status["completed"]} == {"FRABC1234567"}
    assert {f["isrc"] for f in status["failed"]} == {"BAD123456789"}


def test_run_widget_lock_released_on_exit(env: Paths) -> None:
    """The widget lock is released even when nothing succeeds."""
    with (
        patch("music_manager.cli.import_cmd.resolve_by_isrc", return_value=None),
        patch("music_manager.cli.import_cmd.init_logger"),
        patch("music_manager.cli.import_cmd.configure_resolver"),
    ):
        import_cmd.main(["FRABC1234567"])
    assert not Path(env.widget_lock_path).exists()


def test_widget_busy_when_another_run_holds_lock(env: Paths) -> None:
    """Two concurrent widget imports → second one exits with EXIT_BUSY."""
    acquire_lock(env.widget_lock_path)
    try:
        code = import_cmd.main(["FRABC1234567"])
    finally:
        release_lock(env.widget_lock_path)
    assert code == import_cmd.EXIT_BUSY
    status = json.loads(Path(env.widget_status_path).read_text())
    assert status["status"] == "blocked"
    assert status["reason"] == "widget_busy"


def test_missing_data_root_returns_usage_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without a configured data root, the CLI refuses cleanly."""
    monkeypatch.setattr(
        "music_manager.cli.import_cmd.load_config",
        lambda: {"data_root": ""},
    )
    code = import_cmd.main(["FRABC1234567"])
    assert code == import_cmd.EXIT_USAGE


# ── Dispatcher routing ─────────────────────────────────────────────────────


def test_dispatcher_routes_to_status() -> None:
    """The package-level dispatcher routes 'import-status' to the right module."""
    with patch("music_manager.cli.status.main", return_value=0) as mock_main:
        code = dispatch(["import-status"])
    mock_main.assert_called_once_with([])
    assert code == 0


def test_dispatcher_routes_to_search() -> None:
    with patch("music_manager.cli.search.main", return_value=0) as mock_main:
        code = dispatch(["search", "billie"])
    mock_main.assert_called_once_with(["billie"])
    assert code == 0


def test_dispatcher_unknown_command_returns_usage_error() -> None:
    assert dispatch(["nope"]) == 2


def test_dispatcher_empty_args_returns_usage_error() -> None:
    assert dispatch([]) == 2


def test_dispatcher_routes_to_import_isrcs() -> None:
    with patch("music_manager.cli.import_cmd.main", return_value=0) as mock_main:
        code = dispatch(["import-isrcs", "FRABC1234567"])
    mock_main.assert_called_once_with(["FRABC1234567"])
    assert code == 0


# ── Helpers checked separately ─────────────────────────────────────────────


def test_write_status_is_atomic(tmp_path: Path) -> None:
    """The .tmp + replace pattern leaves no half-written file behind."""
    target = tmp_path / "subdir" / "widget_status.json"
    import_cmd._write_status(str(target), {"status": "running"})
    assert json.loads(target.read_text()) == {"status": "running"}
    assert not (tmp_path / "subdir" / "widget_status.json.tmp").exists()


# ── --playlist-name option ─────────────────────────────────────────────────


def test_playlist_name_appends_apple_ids_to_playlist(env: Paths) -> None:
    """With --playlist-name, successful apple_ids are batched into add_to_playlist."""

    def fake_import(track: Track, _paths, _tracks, _albums, **_kwargs):
        track.apple_id = "AP_" + track.isrc
        return None

    with (
        patch(
            "music_manager.cli.import_cmd.resolve_by_isrc",
            side_effect=lambda isrc, _albums: _track(isrc),
        ),
        patch(
            "music_manager.pipeline.importer.import_resolved_track",
            side_effect=fake_import,
        ),
        patch("music_manager.cli.import_cmd.init_logger"),
        patch("music_manager.cli.import_cmd.configure_resolver"),
        patch("music_manager.cli.import_cmd.add_to_playlist", return_value=2) as mock_add,
    ):
        code = import_cmd.main(
            [
                "FRABC1234567,USUM71916175",
                "--playlist-name",
                "Mes vibes",
            ]
        )

    assert code == import_cmd.EXIT_OK
    mock_add.assert_called_once_with("Mes vibes", ["AP_FRABC1234567", "AP_USUM71916175"])
    status = json.loads(Path(env.widget_status_path).read_text())
    assert status["playlist_name"] == "Mes vibes"
    assert status["playlist_added"] == 2


def test_playlist_skipped_when_all_failed(env: Paths) -> None:
    """All ISRCs fail → add_to_playlist is NOT called (nothing to add)."""
    with (
        patch("music_manager.cli.import_cmd.resolve_by_isrc", return_value=None),
        patch("music_manager.cli.import_cmd.init_logger"),
        patch("music_manager.cli.import_cmd.configure_resolver"),
        patch("music_manager.cli.import_cmd.add_to_playlist") as mock_add,
    ):
        code = import_cmd.main(["FRABC1234567", "--playlist-name", "Mes vibes"])

    assert code == import_cmd.EXIT_OK
    mock_add.assert_not_called()
    status = json.loads(Path(env.widget_status_path).read_text())
    # Field still recorded so the widget can show "playlist X — 0 ajoutées".
    assert status["playlist_name"] == "Mes vibes"
    assert status["playlist_added"] == 0


def test_playlist_only_collects_successful_apple_ids(env: Paths) -> None:
    """Failed tracks must not pollute the playlist add list."""

    def flaky_import(track: Track, *_args, **_kwargs):
        if track.isrc.startswith("BAD"):
            raise RuntimeError("boom")
        track.apple_id = "AP_" + track.isrc
        return None

    with (
        patch(
            "music_manager.cli.import_cmd.resolve_by_isrc",
            side_effect=lambda isrc, _albums: _track(isrc),
        ),
        patch(
            "music_manager.pipeline.importer.import_resolved_track",
            side_effect=flaky_import,
        ),
        patch("music_manager.cli.import_cmd.init_logger"),
        patch("music_manager.cli.import_cmd.configure_resolver"),
        patch("music_manager.cli.import_cmd.add_to_playlist", return_value=1) as mock_add,
    ):
        import_cmd.main(["FRABC1234567,BAD123456789", "--playlist-name", "Chill"])

    mock_add.assert_called_once_with("Chill", ["AP_FRABC1234567"])


def test_detach_forwards_playlist_name(env: Paths) -> None:
    """--detach must propagate --playlist-name to the spawned worker."""
    with patch("music_manager.cli.import_cmd.subprocess.Popen") as mock_popen:
        code = import_cmd.main(
            [
                "FRABC1234567",
                "--playlist-name",
                "Mes vibes",
                "--detach",
            ]
        )
    assert code == import_cmd.EXIT_OK
    args, kwargs = mock_popen.call_args
    cmd = args[0]
    # `--opt=value` form: a name starting with "-" can't be read as an option.
    assert "--playlist-name=Mes vibes" in cmd
    assert kwargs.get("start_new_session") is True


def test_playlist_cover_url_triggers_artwork_set(env: Paths) -> None:
    """--playlist-cover-url downloads the image + sets Apple Music artwork."""

    def fake_import(track: Track, _paths, _tracks, _albums, **_kwargs):
        track.apple_id = "AP_" + track.isrc
        return None

    with (
        patch(
            "music_manager.cli.import_cmd.resolve_by_isrc",
            side_effect=lambda isrc, _albums: _track(isrc),
        ),
        patch(
            "music_manager.pipeline.importer.import_resolved_track",
            side_effect=fake_import,
        ),
        patch("music_manager.cli.import_cmd.init_logger"),
        patch("music_manager.cli.import_cmd.configure_resolver"),
        patch("music_manager.cli.import_cmd.add_to_playlist", return_value=1),
        patch(
            "music_manager.services.resolver.download_cover_file",
            return_value="/tmp/playlist_cover.jpg",
        ) as mock_dl,
        patch("music_manager.cli.import_cmd.set_playlist_artwork", return_value=True) as mock_art,
    ):
        code = import_cmd.main(
            [
                "FRABC1234567",
                "--playlist-name",
                "Chill",
                "--playlist-cover-url",
                "https://e/cover.jpg",
            ]
        )

    assert code == import_cmd.EXIT_OK
    mock_dl.assert_called_once()
    assert mock_dl.call_args[0][0] == "https://e/cover.jpg"
    mock_art.assert_called_once_with("Chill", "/tmp/playlist_cover.jpg")


def test_playlist_cover_url_skipped_when_no_tracks_imported(env: Paths) -> None:
    """All ISRCs fail → no add_to_playlist, no artwork attempt."""
    with (
        patch("music_manager.cli.import_cmd.resolve_by_isrc", return_value=None),
        patch("music_manager.cli.import_cmd.init_logger"),
        patch("music_manager.cli.import_cmd.configure_resolver"),
        patch("music_manager.cli.import_cmd.add_to_playlist"),
        patch("music_manager.cli.import_cmd.set_playlist_artwork") as mock_art,
    ):
        code = import_cmd.main(
            [
                "FRABC1234567",
                "--playlist-name",
                "Chill",
                "--playlist-cover-url",
                "https://e/cover.jpg",
            ]
        )
    assert code == import_cmd.EXIT_OK
    mock_art.assert_not_called()


def test_detach_forwards_playlist_cover_url(env: Paths) -> None:
    """--detach must propagate --playlist-cover-url to the spawned worker."""
    with patch("music_manager.cli.import_cmd.subprocess.Popen") as mock_popen:
        code = import_cmd.main(
            [
                "FRABC1234567",
                "--playlist-name",
                "Mix",
                "--playlist-cover-url",
                "https://e/c.jpg",
                "--detach",
            ]
        )
    assert code == import_cmd.EXIT_OK
    cmd = mock_popen.call_args[0][0]
    assert "--playlist-cover-url=https://e/c.jpg" in cmd


def test_already_imported_isrc_added_to_playlist_without_pipeline(env: Paths) -> None:
    """ISRC already in tracks.json → its apple_id goes to the playlist directly,
    no Deezer call, no yt-dlp invocation."""
    # Seed an existing track in the store.
    from music_manager.services.tracks import Tracks  # noqa: PLC0415

    tracks_store = Tracks(env.tracks_path)
    tracks_store.add(
        "AP_EXISTING",
        {
            "isrc": "FRABC1234567",
            "title": "Already Here",
            "artist": "Someone",
            "apple_id": "AP_EXISTING",
        },
    )
    tracks_store.save()

    with (
        patch(
            "music_manager.cli.import_cmd.apple_ids_exist_checked",
            return_value=(True, {"AP_EXISTING"}),
        ),
        patch(
            "music_manager.cli.import_cmd.resolve_by_isrc",
        ) as mock_resolve,
        patch(
            "music_manager.pipeline.importer.import_resolved_track",
        ) as mock_import,
        patch("music_manager.cli.import_cmd.init_logger"),
        patch("music_manager.cli.import_cmd.configure_resolver"),
        patch("music_manager.cli.import_cmd.add_to_playlist", return_value=1) as mock_add,
    ):
        code = import_cmd.main(["FRABC1234567", "--playlist-name", "Mix"])

    assert code == import_cmd.EXIT_OK
    # Pipeline must NOT have been invoked.
    mock_resolve.assert_not_called()
    mock_import.assert_not_called()
    # But the playlist call DID receive the existing apple_id.
    mock_add.assert_called_once_with("Mix", ["AP_EXISTING"])
    status = json.loads(Path(env.widget_status_path).read_text())
    assert status["completed"] == [
        {"isrc": "FRABC1234567", "apple_id": "AP_EXISTING", "title": "Already Here"}
    ]


def test_playlist_name_supports_special_chars(env: Paths) -> None:
    """Name with apostrophe, accents, &: passes through unchanged to add_to_playlist."""

    def fake_import(track: Track, _paths, _tracks, _albums, **_kwargs):
        track.apple_id = "AP_" + track.isrc
        return None

    tricky = "L'été & Cosy ♥"
    with (
        patch(
            "music_manager.cli.import_cmd.resolve_by_isrc",
            side_effect=lambda isrc, _albums: _track(isrc),
        ),
        patch(
            "music_manager.pipeline.importer.import_resolved_track",
            side_effect=fake_import,
        ),
        patch("music_manager.cli.import_cmd.init_logger"),
        patch("music_manager.cli.import_cmd.configure_resolver"),
        patch("music_manager.cli.import_cmd.add_to_playlist", return_value=1) as mock_add,
    ):
        import_cmd.main(["FRABC1234567", "--playlist-name", tricky])

    mock_add.assert_called_once()
    assert mock_add.call_args[0][0] == tricky


# ── Cancel ────────────────────────────────────────────────────────────────


def test_stale_flag_cleared_before_loop_starts(env: Paths) -> None:
    """Un flag oublié d'un crash précédent ne doit PAS annuler le run suivant."""
    Path(env.widget_cancel_path).write_text("1")

    def fake_import(track: Track, _paths, _tracks, _albums, **_kwargs):
        track.apple_id = "AP_" + track.isrc
        return None

    with (
        patch(
            "music_manager.cli.import_cmd.resolve_by_isrc",
            side_effect=lambda isrc, _albums: _track(isrc),
        ),
        patch(
            "music_manager.pipeline.importer.import_resolved_track",
            side_effect=fake_import,
        ),
        patch("music_manager.cli.import_cmd.init_logger"),
        patch("music_manager.cli.import_cmd.configure_resolver"),
    ):
        code = import_cmd.main(["FRABC1234567"])

    assert code == import_cmd.EXIT_OK
    status = json.loads(Path(env.widget_status_path).read_text())
    # Le flag stale a été nettoyé → l'import s'est terminé normalement.
    assert status["status"] == "done"
    assert not Path(env.widget_cancel_path).exists()


def test_cancel_flag_mid_run_stops_after_current_track(env: Paths) -> None:
    """Flag posé après la première track → la 2e track ne tourne pas."""
    seen: list[str] = []

    def resolve_and_set_flag(isrc: str, _albums, **_kwargs):
        seen.append(isrc)
        # On pose le flag pendant la 1ʳᵉ track : la check au début du 2e tour
        # de boucle doit déclencher l'arrêt.
        Path(env.widget_cancel_path).write_text("1")
        return _track(isrc)

    def fake_import(track: Track, _paths, _tracks, _albums, **_kwargs):
        track.apple_id = "AP_" + track.isrc
        return None

    with (
        patch(
            "music_manager.cli.import_cmd.resolve_by_isrc",
            side_effect=resolve_and_set_flag,
        ),
        patch(
            "music_manager.pipeline.importer.import_resolved_track",
            side_effect=fake_import,
        ),
        patch("music_manager.cli.import_cmd.init_logger"),
        patch("music_manager.cli.import_cmd.configure_resolver"),
    ):
        code = import_cmd.main(["FRABC1234567,USUM71916175"])

    assert code == import_cmd.EXIT_OK
    status = json.loads(Path(env.widget_status_path).read_text())
    assert status["status"] == "cancelled"
    # La 1ʳᵉ track a été importée avant que le flag soit checké au début du 2e tour.
    assert len(status["completed"]) == 1
    assert seen == ["FRABC1234567"]


def test_partial_playlist_added_on_cancel(env: Paths) -> None:
    """Sur annulation avec --playlist-name : la playlist garde les tracks déjà importées."""
    isrcs_seen: list[str] = []

    def resolve_and_cancel_after_one(isrc: str, _albums, **_kwargs):
        isrcs_seen.append(isrc)
        if len(isrcs_seen) >= 1:
            Path(env.widget_cancel_path).write_text("1")
        return _track(isrc)

    def fake_import(track: Track, _paths, _tracks, _albums, **_kwargs):
        track.apple_id = "AP_" + track.isrc
        return None

    with (
        patch(
            "music_manager.cli.import_cmd.resolve_by_isrc",
            side_effect=resolve_and_cancel_after_one,
        ),
        patch(
            "music_manager.pipeline.importer.import_resolved_track",
            side_effect=fake_import,
        ),
        patch("music_manager.cli.import_cmd.init_logger"),
        patch("music_manager.cli.import_cmd.configure_resolver"),
        patch("music_manager.cli.import_cmd.add_to_playlist", return_value=1) as mock_add,
    ):
        import_cmd.main(["FRABC1234567,USUM71916175", "--playlist-name", "Annulée"])

    status = json.loads(Path(env.widget_status_path).read_text())
    assert status["status"] == "cancelled"
    # La playlist doit avoir reçu les tracks déjà importées.
    mock_add.assert_called_once()
    assert mock_add.call_args[0][0] == "Annulée"
    assert mock_add.call_args[0][1] == ["AP_FRABC1234567"]


# ── Run identity (widget polling race) ─────────────────────────────────────


def test_status_carries_run_id(env: Paths) -> None:
    """The status file names the run it belongs to.

    Regression: the widget's first poll read the *previous* run's finished
    status, concluded the import was over and stopped polling while the
    detached worker was still booting.
    """
    with (
        patch("music_manager.cli.import_cmd.resolve_by_isrc", return_value=None),
        patch("music_manager.cli.import_cmd.init_logger"),
        patch("music_manager.cli.import_cmd.configure_resolver"),
    ):
        import_cmd.main(["FRABC1234567", "--run-id", "abc123"])

    status = json.loads(Path(env.widget_status_path).read_text())
    assert status["run_id"] == "abc123"


def test_detach_emits_run_id_on_stdout(env: Paths, capsys: pytest.CaptureFixture) -> None:
    """--detach hands the caller the run_id it will have to match against."""
    with patch("music_manager.cli.import_cmd.subprocess.Popen") as mock_popen:
        code = import_cmd.main(["FRABC1234567", "--detach"])

    assert code == import_cmd.EXIT_OK
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "started"
    assert payload["run_id"]
    assert payload["total"] == 1
    # The very same id must reach the worker, or the widget can never match it.
    spawned = mock_popen.call_args[0][0]
    assert "--run-id" in spawned
    assert spawned[spawned.index("--run-id") + 1] == payload["run_id"]


def test_busy_does_not_clobber_a_running_status(env: Paths) -> None:
    """A refused second import must leave the live one's status alone.

    Regression: the loser wrote {"status": "blocked"} into the very file the
    running import was using, so the widget showed "blocked" for a healthy run.
    """
    Path(env.widget_status_path).parent.mkdir(parents=True, exist_ok=True)
    Path(env.widget_status_path).write_text(
        json.dumps({"status": "running", "run_id": "live", "current": 3, "total": 10})
    )
    acquire_lock(env.widget_lock_path)
    try:
        code = import_cmd.main(["FRABC1234567"])
    finally:
        release_lock(env.widget_lock_path)

    assert code == import_cmd.EXIT_BUSY
    status = json.loads(Path(env.widget_status_path).read_text())
    assert status["status"] == "running"
    assert status["run_id"] == "live"


def test_blocked_status_written_when_nothing_is_running(env: Paths) -> None:
    """With no live run, the blocked state is still surfaced in the file."""
    acquire_lock(env.ui_lock_path)
    try:
        code = import_cmd.main(["FRABC1234567"])
    finally:
        release_lock(env.ui_lock_path)

    assert code == import_cmd.EXIT_USAGE
    status = json.loads(Path(env.widget_status_path).read_text())
    assert status["status"] == "blocked"
    assert status["reason"] == "ui_running"


# ── Failure persistence + cooldown ─────────────────────────────────────────


def test_failures_are_persisted_with_detail(env: Paths) -> None:
    """Failures outlive the detached worker so the widget can list and retry."""

    def fake_import(track: Track, _paths, _tracks, _albums, **_kwargs):
        return PendingTrack(reason="youtube_failed", detail="youtube_blocked", track=track)

    with (
        patch(
            "music_manager.cli.import_cmd.resolve_by_isrc",
            side_effect=lambda isrc, _albums: _track(isrc),
        ),
        patch("music_manager.pipeline.importer.import_resolved_track", side_effect=fake_import),
        patch("music_manager.cli.import_cmd.init_logger"),
        patch("music_manager.cli.import_cmd.configure_resolver"),
    ):
        import_cmd.main(["FRABC1234567"])

    stored = json.loads(Path(env.widget_failures_path).read_text())["entries"]
    assert len(stored) == 1
    assert stored[0]["isrc"] == "FRABC1234567"
    assert stored[0]["detail"] == "youtube_blocked"
    assert stored[0]["title"] == "Bad Guy"


def test_recently_failed_isrc_is_skipped(env: Paths) -> None:
    """A hopeless track isn't re-attempted seconds later."""
    record_failures(
        env.widget_failures_path,
        [{"isrc": "FRABC1234567", "reason": "youtube_failed", "detail": "youtube_blocked"}],
    )

    with (
        patch("music_manager.cli.import_cmd.resolve_by_isrc") as mock_resolve,
        patch("music_manager.cli.import_cmd.init_logger"),
        patch("music_manager.cli.import_cmd.configure_resolver"),
    ):
        import_cmd.main(["FRABC1234567"])

    mock_resolve.assert_not_called()
    status = json.loads(Path(env.widget_status_path).read_text())
    assert status["skipped"][0]["reason"] == "recently_failed"


def test_force_bypasses_the_cooldown(env: Paths) -> None:
    """The widget's explicit retry must always actually retry."""
    record_failures(
        env.widget_failures_path,
        [{"isrc": "FRABC1234567", "reason": "youtube_failed", "detail": "youtube_blocked"}],
    )

    with (
        patch("music_manager.cli.import_cmd.resolve_by_isrc", return_value=None) as mock_resolve,
        patch("music_manager.cli.import_cmd.init_logger"),
        patch("music_manager.cli.import_cmd.configure_resolver"),
    ):
        import_cmd.main(["FRABC1234567", "--force"])

    mock_resolve.assert_called_once()


def test_success_clears_a_previous_failure(env: Paths) -> None:
    """Once a track finally imports, it must stop being listed as failed."""
    record_failures(
        env.widget_failures_path,
        [{"isrc": "FRABC1234567", "reason": "youtube_failed", "detail": "youtube_blocked"}],
    )

    def fake_import(track: Track, _paths, _tracks, _albums, **_kwargs):
        track.apple_id = "AP_" + track.isrc
        return None

    with (
        patch(
            "music_manager.cli.import_cmd.resolve_by_isrc",
            side_effect=lambda isrc, _albums: _track(isrc),
        ),
        patch("music_manager.pipeline.importer.import_resolved_track", side_effect=fake_import),
        patch("music_manager.cli.import_cmd.init_logger"),
        patch("music_manager.cli.import_cmd.configure_resolver"),
    ):
        import_cmd.main(["FRABC1234567", "--force"])

    assert load_failures(env.widget_failures_path) == []


# ── Apple Music consistency ────────────────────────────────────────────────


def test_fast_path_reimports_when_apple_id_is_dead(env: Paths) -> None:
    """A track deleted from Apple Music must not count as already imported.

    Regression: the fast path trusted tracks.json, reported a success and
    pushed a dead persistent ID into the playlist.
    """
    store = Tracks(env.tracks_path)
    store.add("DEAD_ID", {"isrc": "FRABC1234567", "apple_id": "DEAD_ID", "title": "Bad Guy"})
    store.save()

    def fake_import(track: Track, _paths, _tracks, _albums, **_kwargs):
        track.apple_id = "FRESH_ID"
        return None

    with (
        patch("music_manager.cli.import_cmd.apple_ids_exist_checked", return_value=(True, set())),
        patch(
            "music_manager.cli.import_cmd.resolve_by_isrc",
            side_effect=lambda isrc, _albums: _track(isrc),
        ),
        patch("music_manager.pipeline.importer.import_resolved_track", side_effect=fake_import),
        patch("music_manager.cli.import_cmd.init_logger"),
        patch("music_manager.cli.import_cmd.configure_resolver"),
    ):
        import_cmd.main(["FRABC1234567"])

    status = json.loads(Path(env.widget_status_path).read_text())
    assert status["completed"] == [
        {"isrc": "FRABC1234567", "apple_id": "FRESH_ID", "title": "Bad Guy"}
    ]


def test_fast_path_keeps_live_apple_id(env: Paths) -> None:
    """A track still present in Apple Music keeps the cheap path."""
    store = Tracks(env.tracks_path)
    store.add("LIVE_ID", {"isrc": "FRABC1234567", "apple_id": "LIVE_ID", "title": "Bad Guy"})
    store.save()

    with (
        patch(
            "music_manager.cli.import_cmd.apple_ids_exist_checked",
            return_value=(True, {"LIVE_ID"}),
        ),
        patch("music_manager.cli.import_cmd.resolve_by_isrc") as mock_resolve,
        patch("music_manager.cli.import_cmd.init_logger"),
        patch("music_manager.cli.import_cmd.configure_resolver"),
    ):
        import_cmd.main(["FRABC1234567"])

    mock_resolve.assert_not_called()
    status = json.loads(Path(env.widget_status_path).read_text())
    assert status["completed"][0]["apple_id"] == "LIVE_ID"


# ── Housekeeping ───────────────────────────────────────────────────────────


def test_worker_cleans_covers_and_pending_audio(env: Paths, tmp_path: Path) -> None:
    """The detached worker has no UI teardown → it must clean .tmp/ itself.

    Regression: 11 MB of orphan covers accumulated because cleanup_covers()
    was only called from the Textual paths.
    """
    tmp_dir = Path(env.tmp_dir)
    tmp_dir.mkdir(parents=True, exist_ok=True)
    (tmp_dir / "cover_1.jpg").write_bytes(b"img")
    leftover = tmp_dir / "audio.m4a"
    leftover.write_bytes(b"audio")

    def fake_import(track: Track, _paths, _tracks, _albums, **_kwargs):
        return PendingTrack(
            reason="duration_suspect",
            detail="duration_suspect",
            track=track,
            dl_path=str(leftover),
        )

    with (
        patch(
            "music_manager.cli.import_cmd.resolve_by_isrc",
            side_effect=lambda isrc, _albums: _track(isrc),
        ),
        patch("music_manager.pipeline.importer.import_resolved_track", side_effect=fake_import),
        patch("music_manager.cli.import_cmd.init_logger"),
        patch("music_manager.cli.import_cmd.configure_resolver"),
    ):
        import_cmd.main(["FRABC1234567"])

    assert not (tmp_dir / "cover_1.jpg").exists()
    assert not leftover.exists()


def test_status_reports_stale_yt_dlp(env: Paths) -> None:
    """A stale yt-dlp is surfaced so the user can act instead of guessing."""
    with (
        patch(
            "music_manager.cli.import_cmd.check_yt_dlp_fresh",
            return_value=("2026.03.17", 156, True),
        ),
        patch("music_manager.cli.import_cmd.resolve_by_isrc", return_value=None),
        patch("music_manager.cli.import_cmd.init_logger"),
        patch("music_manager.cli.import_cmd.configure_resolver"),
    ):
        import_cmd.main(["FRABC1234567"])

    status = json.loads(Path(env.widget_status_path).read_text())
    assert status["yt_dlp_stale"] is True
    assert status["yt_dlp_version"] == "2026.03.17"


def test_blocked_status_is_timestamped(env: Paths) -> None:
    """The status file persists — the widget needs an age to stop showing it."""
    acquire_lock(env.ui_lock_path)
    try:
        import_cmd.main(["FRABC1234567"])
    finally:
        release_lock(env.ui_lock_path)

    status = json.loads(Path(env.widget_status_path).read_text())
    assert status["at"]


def test_timestamps_are_timezone_aware(env: Paths) -> None:
    """Naive local timestamps were unreadable next to the UTC ones in logs."""
    with (
        patch("music_manager.cli.import_cmd.resolve_by_isrc", return_value=None),
        patch("music_manager.cli.import_cmd.init_logger"),
        patch("music_manager.cli.import_cmd.configure_resolver"),
    ):
        import_cmd.main(["FRABC1234567"])

    status = json.loads(Path(env.widget_status_path).read_text())
    for key in ("started_at", "finished_at"):
        assert datetime.fromisoformat(status[key]).tzinfo is not None


# ── Robustness: crash status, lock handover, cancel race ──────────────────


def test_worker_crash_writes_error_status_and_releases_lock(env: Paths) -> None:
    """Any exception in the run → {"status": "error", run_id, error}; lock freed."""
    with (
        patch("music_manager.cli.import_cmd.resolve_by_isrc", side_effect=KeyError("boom")),
        patch("music_manager.cli.import_cmd.init_logger"),
        patch("music_manager.cli.import_cmd.configure_resolver"),
        pytest.raises(KeyError),
    ):
        import_cmd.main(["FRABC1234567", "--run-id", "crash1"])
    status = json.loads(Path(env.widget_status_path).read_text())
    assert status["status"] == "error"
    assert status["run_id"] == "crash1"
    assert "boom" in status["error"]
    assert status["kind"] == "import"
    from music_manager.cli.lock import is_locked  # noqa: PLC0415

    assert not is_locked(env.widget_lock_path)


def test_running_status_carries_worker_pid(env: Paths) -> None:
    import os  # noqa: PLC0415

    seen: list[dict] = []

    def _capture(path: str, payload: dict) -> None:
        seen.append(dict(payload))

    with (
        patch("music_manager.cli.import_cmd.resolve_by_isrc", return_value=None),
        patch("music_manager.cli.import_cmd.init_logger"),
        patch("music_manager.cli.import_cmd.configure_resolver"),
        patch("music_manager.cli.import_cmd.write_status", side_effect=_capture),
    ):
        import_cmd.main(["FRABC1234567"])
    running = [payload for payload in seen if payload.get("status") == "running"]
    assert running and running[0]["worker_pid"] == os.getpid()


def test_blocked_refusal_carries_run_id(env: Paths, capsys) -> None:
    acquire_lock(env.ui_lock_path)
    try:
        import_cmd.main(["FRABC1234567", "--run-id", "mine"])
    finally:
        release_lock(env.ui_lock_path)
    assert json.loads(capsys.readouterr().out)["run_id"] == "mine"
    assert json.loads(Path(env.widget_status_path).read_text())["run_id"] == "mine"


def test_detach_refuses_without_started_when_lock_busy(env: Paths, capsys) -> None:
    """Parent never reports "started" unless it holds the lock for the child."""
    acquire_lock(env.widget_lock_path)
    try:
        with patch("music_manager.cli.import_cmd.subprocess.Popen") as mock_popen:
            code = import_cmd.main(["FRABC1234567", "--detach"])
    finally:
        release_lock(env.widget_lock_path)
    assert code == import_cmd.EXIT_BUSY
    mock_popen.assert_not_called()
    assert json.loads(capsys.readouterr().out)["status"] == "blocked"


def test_detach_hands_lock_fd_to_child_and_clears_cancel_first(env: Paths) -> None:
    Path(env.widget_cancel_path).parent.mkdir(parents=True, exist_ok=True)
    Path(env.widget_cancel_path).write_text("1")  # stale flag from a past run
    with patch("music_manager.cli.import_cmd.subprocess.Popen") as mock_popen:
        code = import_cmd.main(["FRABC1234567", "--detach", "--run-id", "r9"])
    assert code == import_cmd.EXIT_OK
    assert not Path(env.widget_cancel_path).exists()  # cleared BEFORE the spawn
    cmd = mock_popen.call_args[0][0]
    fd_args = [arg for arg in cmd if arg.startswith("--lock-fd=")]
    assert len(fd_args) == 1
    assert mock_popen.call_args.kwargs["pass_fds"] == (int(fd_args[0].split("=")[1]),)
    status = json.loads(Path(env.widget_status_path).read_text())
    assert status["status"] == "starting"
    assert status["run_id"] == "r9"


def test_worker_does_not_wipe_cancel_sent_during_cold_start(env: Paths) -> None:
    """A detached worker (lock inherited) honours a cancel sent before it started."""
    import os  # noqa: PLC0415

    from music_manager.cli.lock import handover_lock  # noqa: PLC0415

    assert acquire_lock(env.widget_lock_path)
    fd = handover_lock(env.widget_lock_path)
    Path(env.widget_cancel_path).write_text("1")  # user pressed cancel early
    with (
        patch("music_manager.cli.import_cmd.resolve_by_isrc") as mock_resolve,
        patch("music_manager.cli.import_cmd.init_logger"),
        patch("music_manager.cli.import_cmd.configure_resolver"),
    ):
        code = import_cmd.main(["FRABC1234567", f"--lock-fd={fd}"])
    assert code == import_cmd.EXIT_OK
    mock_resolve.assert_not_called()
    assert json.loads(Path(env.widget_status_path).read_text())["status"] == "cancelled"
    try:
        os.close(fd)  # type: ignore[arg-type]
    except OSError:
        pass


def test_positional_after_double_dash_and_equals_form(env: Paths) -> None:
    """`--playlist-name=-x` and `-- ISRCS` parse; values starting with '-' are safe."""
    with (
        patch("music_manager.cli.import_cmd.resolve_by_isrc", return_value=None),
        patch("music_manager.cli.import_cmd.init_logger"),
        patch("music_manager.cli.import_cmd.configure_resolver"),
    ):
        code = import_cmd.main(["--playlist-name=-dash name", "--", "FRABC1234567"])
    assert code == import_cmd.EXIT_OK
    status = json.loads(Path(env.widget_status_path).read_text())
    assert status["playlist_name"] == "-dash name"


def test_detached_command_puts_isrcs_after_double_dash(env: Paths) -> None:
    with patch("music_manager.cli.import_cmd.subprocess.Popen") as mock_popen:
        import_cmd.main(["FRABC1234567", "--detach", "--playlist-name=-x"])
    cmd = mock_popen.call_args[0][0]
    assert "--playlist-name=-x" in cmd
    assert cmd[cmd.index("--") + 1] == "FRABC1234567"


def test_deezer_outage_is_transient_not_not_on_deezer(env: Paths) -> None:
    """Breaker open / network error ≠ permanent "not_on_deezer" (no cooldown)."""
    from music_manager.services import resolver  # noqa: PLC0415

    with (
        patch("music_manager.cli.import_cmd.resolve_by_isrc", return_value=None),
        patch("music_manager.cli.import_cmd.init_logger"),
        patch("music_manager.cli.import_cmd.configure_resolver"),
        patch.object(resolver, "_consecutive_failures", 5),
    ):
        import_cmd.main(["FRABC1234567"])
    status = json.loads(Path(env.widget_status_path).read_text())
    assert status["failed"][0]["reason"] == "deezer_unavailable"
    from music_manager.cli.failures import (  # noqa: PLC0415
        PERMANENT_CODES,
        recent_permanent_failures,
    )

    assert "deezer_unavailable" not in PERMANENT_CODES
    assert recent_permanent_failures(env.widget_failures_path) == {}


def test_cleanup_covers_runs_after_playlist_cover(env: Paths) -> None:
    order: list[str] = []

    def fake_import(track: Track, _paths, _tracks, _albums, **_kwargs):
        track.apple_id = "AP_" + track.isrc
        return None

    with (
        patch("music_manager.cli.import_cmd.resolve_by_isrc", side_effect=lambda i, _a: _track(i)),
        patch("music_manager.pipeline.importer.import_resolved_track", side_effect=fake_import),
        patch("music_manager.cli.import_cmd.add_to_playlist", return_value=1),
        patch(
            "music_manager.cli.import_cmd._try_set_playlist_cover",
            side_effect=lambda *_a: order.append("cover"),
        ),
        patch(
            "music_manager.pipeline.importer.cleanup_covers",
            side_effect=lambda *_a: order.append("cleanup"),
        ),
        patch("music_manager.cli.import_cmd.init_logger"),
        patch("music_manager.cli.import_cmd.configure_resolver"),
    ):
        import_cmd.main(
            ["FRABC1234567", "--playlist-name", "Mix", "--playlist-cover-url", "https://e/c.jpg"]
        )
    assert order == ["cover", "cleanup"]


def test_detached_argv_survives_dash_playlist_name(env: Paths) -> None:
    """A playlist named "-Chill" must reach the worker intact and parse there."""
    with patch("music_manager.cli.import_cmd.subprocess.Popen") as mock_popen:
        code = import_cmd.main(
            ["--playlist-name=-Chill", "--playlist-cover-url=-x.jpg", "--detach", "FRABC1234567"]
        )
    assert code == import_cmd.EXIT_OK
    cmd = mock_popen.call_args[0][0]
    assert "--playlist-name=-Chill" in cmd
    assert "--playlist-cover-url=-x.jpg" in cmd
    # Replay the child's argv (minus interpreter + lock fd) through the parser;
    # the worker body itself is stubbed — only the argv round-trip matters here.
    child_args = [arg for arg in cmd[4:] if not arg.startswith("--lock-fd=")]
    with (
        patch("music_manager.cli.import_cmd._run_import", return_value=import_cmd.EXIT_OK) as run,
        patch("music_manager.cli.import_cmd.init_logger"),
    ):
        assert import_cmd.main(child_args) == import_cmd.EXIT_OK
    assert run.call_args[0][2] == "-Chill"
    assert run.call_args[0][3] == "-x.jpg"
    assert run.call_args[0][1] == ["FRABC1234567"]


def test_worker_deezer_unavailable_keeps_running(env: Paths) -> None:
    """resolve_by_isrc raising DeezerUnavailableError → transient failure, worker finishes."""
    from music_manager.cli.failures import recent_permanent_failures  # noqa: PLC0415
    from music_manager.services.resolver import DeezerUnavailableError  # noqa: PLC0415

    with (
        patch(
            "music_manager.cli.import_cmd.resolve_by_isrc",
            side_effect=DeezerUnavailableError("breaker open"),
        ),
        patch("music_manager.cli.import_cmd.init_logger"),
        patch("music_manager.cli.import_cmd.configure_resolver"),
    ):
        code = import_cmd.main(["FRABC1234567,FRABC7654321", "--playlist-name=Mix"])
    assert code == import_cmd.EXIT_OK
    status = json.loads(Path(env.widget_status_path).read_text())
    assert status["status"] == "done"
    assert [item["reason"] for item in status["failed"]] == ["deezer_unavailable"] * 2
    assert recent_permanent_failures(env.widget_failures_path) == {}


def test_report_blocked_replaces_own_starting_status(env: Paths) -> None:
    """Our own "starting" (spawn refused) is replaced; another run's is left alone."""
    from music_manager.cli import _worker  # noqa: PLC0415

    status_path = Path(env.widget_status_path)
    status_path.write_text(json.dumps({"status": "starting", "run_id": "mine"}))
    _worker.report_blocked(env, "widget_busy", "mine", {})
    assert json.loads(status_path.read_text())["status"] == "blocked"
    status_path.write_text(json.dumps({"status": "running", "run_id": "other"}))
    _worker.report_blocked(env, "widget_busy", "mine", {})
    assert json.loads(status_path.read_text())["run_id"] == "other"


# ── Retry keeps the playlist (regression) ──────────────────────────────────


def _flaky_import_factory(failing: set[str]):
    """import_resolved_track stand-in: fails for ``failing`` ISRCs (YouTube 403)."""

    def fake_import(track: Track, *_args, **_kwargs):
        if track.isrc in failing:
            return PendingTrack(reason="youtube_failed", detail="youtube_blocked", track=track)
        track.apple_id = "AP_" + track.isrc
        return None

    return fake_import


def _run_import(args: list[str], failing: set[str], add_return: int | None = 1):
    """Run import_cmd.main with resolver/importer/playlist mocked; return add mock."""
    with (
        patch(
            "music_manager.cli.import_cmd.resolve_by_isrc",
            side_effect=lambda isrc, _albums: _track(isrc),
        ),
        patch(
            "music_manager.pipeline.importer.import_resolved_track",
            side_effect=_flaky_import_factory(failing),
        ),
        patch("music_manager.cli.import_cmd.init_logger"),
        patch("music_manager.cli.import_cmd.configure_resolver"),
        patch("music_manager.cli.import_cmd.add_to_playlist", return_value=add_return) as mock_add,
    ):
        code = import_cmd.main(args)
    assert code == import_cmd.EXIT_OK
    return mock_add


def test_failure_records_its_playlist(env: Paths) -> None:
    """A failed track remembers which playlist it was meant for."""
    _run_import(["FRABC1234567,USUM71916175", "--playlist-name", "noël"], {"USUM71916175"})

    entries = {entry["isrc"]: entry for entry in load_failures(env.widget_failures_path)}
    assert entries["USUM71916175"]["playlist"] == "noël"
    assert entries["USUM71916175"]["detail"] == "youtube_blocked"  # helper fails for real


def test_failure_without_playlist_records_none(env: Paths) -> None:
    """No --playlist-name → no playlist on the failure (nothing to re-add)."""
    _run_import(["USUM71916175"], {"USUM71916175"})

    entries = load_failures(env.widget_failures_path)
    assert not entries[0].get("playlist")


def test_retry_without_playlist_adds_to_original_playlist(env: Paths) -> None:
    """Regression: widget retry sends no playlist → retried tracks still land in it."""
    _run_import(["FRABC1234567,USUM71916175", "--playlist-name", "noël"], {"USUM71916175"})

    mock_add = _run_import(["USUM71916175", "--force", "--retry"], set())

    mock_add.assert_called_once_with("noël", ["AP_USUM71916175"])
    assert load_failures(env.widget_failures_path) == []


def test_retry_groups_tracks_by_original_playlist(env: Paths) -> None:
    """Failures from two playlists, retried together → one add per playlist."""
    _run_import(["FRABC1234567", "--playlist-name", "noël"], {"FRABC1234567"})
    _run_import(["USUM71916175", "--playlist-name", "Chill"], {"USUM71916175"})
    _run_import(["GBAAA0000001"], {"GBAAA0000001"})

    mock_add = _run_import(["FRABC1234567,USUM71916175,GBAAA0000001", "--force", "--retry"], set())

    calls = sorted(call.args for call in mock_add.call_args_list)
    assert calls == [("Chill", ["AP_USUM71916175"]), ("noël", ["AP_FRABC1234567"])]


def test_retry_with_same_playlist_adds_once(env: Paths) -> None:
    """Explicit --playlist-name equal to the recorded one → single add, no duplicate."""
    _run_import(["USUM71916175", "--playlist-name", "noël"], {"USUM71916175"})

    mock_add = _run_import(
        ["USUM71916175", "--playlist-name", "noël", "--force", "--retry"], set()
    )

    mock_add.assert_called_once_with("noël", ["AP_USUM71916175"])


def test_retry_still_failing_keeps_playlist(env: Paths) -> None:
    """A retry that fails again (no playlist given) must not forget the playlist."""
    _run_import(["USUM71916175", "--playlist-name", "noël"], {"USUM71916175"})

    mock_add = _run_import(["USUM71916175", "--force", "--retry"], {"USUM71916175"})

    mock_add.assert_not_called()
    entries = load_failures(env.widget_failures_path)
    assert entries[0]["playlist"] == "noël"


def test_retry_playlist_add_error_does_not_crash(env: Paths) -> None:
    """add_to_playlist raising on the recorded playlist → run still finishes 'done'."""
    _run_import(["USUM71916175", "--playlist-name", "noël"], {"USUM71916175"})

    with (
        patch(
            "music_manager.cli.import_cmd.resolve_by_isrc",
            side_effect=lambda isrc, _albums: _track(isrc),
        ),
        patch(
            "music_manager.pipeline.importer.import_resolved_track",
            side_effect=_flaky_import_factory(set()),
        ),
        patch("music_manager.cli.import_cmd.init_logger"),
        patch("music_manager.cli.import_cmd.configure_resolver"),
        patch("music_manager.cli.import_cmd.add_to_playlist", side_effect=RuntimeError("boom")),
    ):
        code = import_cmd.main(["USUM71916175", "--force", "--retry"])

    assert code == import_cmd.EXIT_OK
    status = json.loads(Path(env.widget_status_path).read_text())
    assert status["status"] == "done"


# ── Retry: review fixes (regressions) ──────────────────────────────────────


def test_plain_import_ignores_recorded_playlist(env: Paths) -> None:
    """Regression: a classic import (no playlist, no --retry) never touches a playlist."""
    _run_import(["USUM71916175", "--playlist-name", "noël"], {"USUM71916175"})

    mock_add = _run_import(["USUM71916175", "--force"], set())

    mock_add.assert_not_called()


def test_plain_import_failure_does_not_inherit_old_playlist(env: Paths) -> None:
    """A classic import failing again must not carry the stale playlist forward."""
    _run_import(["USUM71916175", "--playlist-name", "noël"], {"USUM71916175"})

    _run_import(["USUM71916175", "--force"], {"USUM71916175"})

    assert not load_failures(env.widget_failures_path)[0].get("playlist")


def test_detach_forwards_retry(env: Paths) -> None:
    """--detach must propagate --retry to the spawned worker."""
    with patch("music_manager.cli.import_cmd.subprocess.Popen") as mock_popen:
        import_cmd.main(["FRABC1234567", "--force", "--retry", "--detach"])
    cmd = mock_popen.call_args[0][0]
    assert "--retry" in cmd and "--force" in cmd
    assert cmd.index("--retry") < cmd.index("--")


def test_detach_without_retry_sends_no_retry(env: Paths) -> None:
    with patch("music_manager.cli.import_cmd.subprocess.Popen") as mock_popen:
        import_cmd.main(["FRABC1234567", "--force", "--detach"])
    assert "--retry" not in mock_popen.call_args[0][0]


def test_retry_playlist_add_failure_keeps_failure_and_playlist(env: Paths) -> None:
    """Regression: add_to_playlist failing (None) must not erase the playlist record."""
    _run_import(["USUM71916175", "--playlist-name", "noël"], {"USUM71916175"})

    _run_import(["USUM71916175", "--force", "--retry"], set(), add_return=None)

    entries = load_failures(env.widget_failures_path)
    assert len(entries) == 1
    assert entries[0]["playlist"] == "noël"
    assert entries[0]["reason"] == import_cmd.PLAYLIST_ADD_FAILED
    status = json.loads(Path(env.widget_status_path).read_text())
    assert status["status"] == "done"
    assert status["playlist_added"] == 0
    assert [entry["isrc"] for entry in status["failed"]] == ["USUM71916175"]
    assert "at" not in status["failed"][0]


def test_playlist_add_failure_on_first_import_is_recorded(env: Paths) -> None:
    """Imported but not added (Music timeout) → retryable failure with its playlist."""
    _run_import(["FRABC1234567", "--playlist-name", "Chill"], set(), add_return=None)

    entries = load_failures(env.widget_failures_path)
    assert [(entry["isrc"], entry["playlist"]) for entry in entries] == [("FRABC1234567", "Chill")]


def test_unplaced_track_retry_lands_in_playlist(env: Paths) -> None:
    """End-to-end: add fails → retry → track added to the recorded playlist, failure cleared."""
    _run_import(["FRABC1234567", "--playlist-name", "Chill"], set(), add_return=None)

    mock_add = _run_import(["FRABC1234567", "--force", "--retry"], set())

    mock_add.assert_called_once_with("Chill", ["AP_FRABC1234567"])
    assert load_failures(env.widget_failures_path) == []


def test_partial_group_failure_only_keeps_failed_group(env: Paths) -> None:
    """Two playlists retried: one add fails, the other succeeds → only the first stays."""
    _run_import(["FRABC1234567", "--playlist-name", "noël"], {"FRABC1234567"})
    _run_import(["USUM71916175", "--playlist-name", "Chill"], {"USUM71916175"})

    with (
        patch(
            "music_manager.cli.import_cmd.resolve_by_isrc",
            side_effect=lambda isrc, _albums: _track(isrc),
        ),
        patch(
            "music_manager.pipeline.importer.import_resolved_track",
            side_effect=_flaky_import_factory(set()),
        ),
        patch("music_manager.cli.import_cmd.init_logger"),
        patch("music_manager.cli.import_cmd.configure_resolver"),
        patch(
            "music_manager.cli.import_cmd.add_to_playlist",
            side_effect=lambda name, _ids: None if name == "noël" else 1,
        ),
    ):
        import_cmd.main(["FRABC1234567,USUM71916175", "--force", "--retry"])

    entries = load_failures(env.widget_failures_path)
    assert [(entry["isrc"], entry["playlist"]) for entry in entries] == [("FRABC1234567", "noël")]


def test_skipped_recent_failure_retagged_with_current_playlist(env: Paths) -> None:
    """Regression: skipped as 'recently failed' in playlist B → its retry goes to B."""
    _run_import(["USUM71916175", "--playlist-name", "A"], {"USUM71916175"})
    before = load_failures(env.widget_failures_path)[0]["at"]

    mock_add = _run_import(["USUM71916175", "--playlist-name", "B"], set())
    mock_add.assert_not_called()  # skipped (cooldown), nothing imported

    entry = load_failures(env.widget_failures_path)[0]
    assert entry["playlist"] == "B"
    assert entry["at"] == before  # cooldown clock untouched

    mock_add = _run_import(["USUM71916175", "--force", "--retry"], set())
    mock_add.assert_called_once_with("B", ["AP_USUM71916175"])


def test_retag_failures_edge_cases(tmp_path: Path) -> None:
    """Empty inputs, mixed case, unknown ISRC → no crash, no spurious write."""
    from music_manager.cli.failures import retag_failures  # noqa: PLC0415

    path = str(tmp_path / "failures.json")
    retag_failures(path, ["USUM71916175"], "X")  # no store yet
    assert not Path(path).exists()
    record_failures(path, [{"isrc": "USUM71916175", "reason": "r", "at": 5.0}])
    retag_failures(path, [], "X")
    retag_failures(path, ["usum71916175"], "")
    assert "playlist" not in load_failures(path)[0]
    retag_failures(path, ["usum71916175", "ZZZ"], "Noël & Co")
    assert load_failures(path)[0]["playlist"] == "Noël & Co"
    assert load_failures(path)[0]["at"] == 5.0
