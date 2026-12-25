"""Smoke tests for __main__.py — verify the app starts on a fresh machine.

Tests the full entry point path with all external services mocked.
Proves the app doesn't crash on first launch or subsequent launches.
"""

import os
from pathlib import Path
from unittest.mock import MagicMock, call, patch

import pytest

from music_manager.__main__ import _convert_all_exportify, main
from music_manager.core.io import save_csv

_P_MAIN = "music_manager.__main__"
_P_CONFIG = "music_manager.core.config"


@pytest.fixture(autouse=True)
def _no_running_ui_lock(monkeypatch):
    """Pretend no other UI is running so the single-instance guard lets us through.

    The smoke tests would otherwise inherit a stale ``~/.config/music_manager/
    .ui.lock`` from a real previous launch and abort.
    """
    monkeypatch.setattr("music_manager.cli.lock.is_locked", lambda _path: False)


# ── Smoke: first launch (setup_done=False) ─────────────────────────────────


@patch("music_manager.ui.app.MusicApp")
@patch(f"{_P_MAIN}.Apple")
@patch("music_manager.services.resolver.configure")
@patch(f"{_P_MAIN}.init_logger")
@patch(f"{_P_MAIN}.create_data_folders")
@patch(f"{_P_MAIN}.save_config")
@patch(f"{_P_MAIN}.choose_data_root")
@patch(f"{_P_MAIN}.load_config")
@patch(f"{_P_MAIN}.check_macos", return_value=True)
def test_first_launch_creates_app(
    mock_macos,
    mock_load,
    mock_choose,
    mock_save,
    mock_folders,
    mock_logger,
    mock_resolver,
    mock_apple,
    mock_app_cls,
    tmp_path: Path,
) -> None:
    """First launch: choose root → create folders → launch app (setup_done=False)."""
    data_root = str(tmp_path / "data")
    os.makedirs(data_root, exist_ok=True)
    mock_load.return_value = {"data_root": "", "setup_done": False}
    mock_choose.return_value = data_root

    mock_app = MagicMock()
    mock_app_cls.return_value = mock_app

    main([])

    mock_choose.assert_called_once()
    mock_save.assert_called_once()
    mock_folders.assert_called_once_with(data_root)
    mock_app.run.assert_called_once()

    # Verify app was created with setup_done=False
    call_kwargs = mock_app_cls.call_args
    assert call_kwargs.kwargs["setup_done"] is False
    assert call_kwargs.kwargs["tracks_store"] is None
    assert call_kwargs.kwargs["albums_store"] is None


# ── Smoke: subsequent launch (setup_done=True) ────────────────────────────


@patch("music_manager.ui.app.MusicApp")
@patch(f"{_P_MAIN}.Apple")
@patch(f"{_P_MAIN}.Tracks")
@patch(f"{_P_MAIN}.Albums")
@patch("music_manager.services.resolver.configure")
@patch(f"{_P_MAIN}.init_logger")
@patch(f"{_P_MAIN}.create_data_folders")
@patch(f"{_P_MAIN}.load_config")
@patch(f"{_P_MAIN}.check_macos", return_value=True)
def test_subsequent_launch_loads_stores(
    mock_macos,
    mock_load,
    mock_folders,
    mock_logger,
    mock_resolver,
    mock_albums,
    mock_tracks,
    mock_apple,
    mock_app_cls,
    tmp_path: Path,
) -> None:
    """Subsequent launch: loads tracks + albums stores, passes setup_done=True."""
    data_root = str(tmp_path / "data")
    os.makedirs(data_root, exist_ok=True)
    mock_load.return_value = {"data_root": data_root, "setup_done": True}

    mock_app = MagicMock()
    mock_app_cls.return_value = mock_app

    main([])

    # Stores should be loaded (not None)
    mock_tracks.assert_called_once()
    mock_albums.assert_called_once()
    mock_app.run.assert_called_once()
    assert mock_app_cls.call_args.kwargs["setup_done"] is True


# ── Smoke: user cancels data root picker ───────────────────────────────────


@patch(f"{_P_MAIN}.choose_data_root", return_value=None)
@patch(f"{_P_MAIN}.load_config", return_value={"data_root": "", "setup_done": False})
@patch(f"{_P_MAIN}.check_macos", return_value=True)
def test_user_cancels_root_exits_cleanly(mock_macos, mock_load, mock_choose) -> None:
    """User cancels data root picker → sys.exit(0), no crash."""
    with pytest.raises(SystemExit) as exc_info:
        main([])
    assert exc_info.value.code == 0


# ── Smoke: non-macOS → sys.exit with French message ───────────────────────


@patch(f"{_P_MAIN}.check_macos", return_value=False)
def test_non_macos_exits_with_message(mock_macos) -> None:
    """Non-macOS → exit with French error message."""
    with pytest.raises(SystemExit) as exc_info:
        main([])
    assert "macOS" in str(exc_info.value)


# ── Smoke: create_data_folders fails → clean error ────────────────────────


@patch(f"{_P_MAIN}.create_data_folders", side_effect=OSError("Permission denied"))
@patch(f"{_P_MAIN}.load_config")
@patch(f"{_P_MAIN}.check_macos", return_value=True)
def test_disk_full_exits_with_french_error(
    mock_macos, mock_load, mock_folders, tmp_path: Path
) -> None:
    """Disk full / permissions → exit with French error message."""
    mock_load.return_value = {"data_root": str(tmp_path), "setup_done": False}
    with pytest.raises(SystemExit) as exc_info:
        main([])
    assert "Impossible" in str(exc_info.value)
    assert "Permission denied" in str(exc_info.value)


# ── Smoke: app.run() crash → logged + clean exit ─────────────────────────


@patch("music_manager.ui.app.MusicApp")
@patch(f"{_P_MAIN}.Apple")
@patch("music_manager.services.resolver.configure")
@patch(f"{_P_MAIN}.init_logger")
@patch(f"{_P_MAIN}.create_data_folders")
@patch(f"{_P_MAIN}.load_config")
@patch(f"{_P_MAIN}.check_macos", return_value=True)
def test_app_crash_logs_and_exits(
    mock_macos,
    mock_load,
    mock_folders,
    mock_logger,
    mock_resolver,
    mock_apple,
    mock_app_cls,
    tmp_path: Path,
) -> None:
    """App crash during run → logged as 'crash' event + French exit message."""
    data_root = str(tmp_path / "data")
    os.makedirs(data_root, exist_ok=True)
    mock_load.return_value = {"data_root": data_root, "setup_done": False}

    mock_app = MagicMock()
    mock_app.run.side_effect = RuntimeError("Segfault in Textual")
    mock_app_cls.return_value = mock_app

    with patch("music_manager.core.logger.log_event") as mock_log:
        with pytest.raises(SystemExit) as exc_info:
            main([])
        assert "Erreur fatale" in str(exc_info.value)
        # session_start, crash, session_end all logged
        crash_calls = [c for c in mock_log.call_args_list if c[0][0] == "crash"]
        assert len(crash_calls) == 1
        assert crash_calls[0] == call("crash", error="Segfault in Textual")
        # session_end always logged in finally block
        end_calls = [c for c in mock_log.call_args_list if c[0][0] == "session_end"]
        assert len(end_calls) == 1
        assert "duration_ms" in end_calls[0][1]


# ── Exportify conversion ──────────────────────────────────────────────────


def test_convert_exportify_handles_empty_dir(tmp_path: Path) -> None:
    """Empty directory → no crash, no conversion."""
    _convert_all_exportify(str(tmp_path / "nonexistent.csv"), str(tmp_path / "nodir"))
    assert list(tmp_path.iterdir()) == []  # nothing created


def test_convert_exportify_converts_csvs(tmp_path: Path) -> None:
    """CSVs in directory are processed without crash."""
    playlist_dir = tmp_path / "playlists"
    playlist_dir.mkdir()
    csv_path = playlist_dir / "test.csv"
    save_csv(str(csv_path), [{"title": "Song", "artist": "Art", "album": "Al"}])

    _convert_all_exportify("", str(playlist_dir))
    # No crash, CSV still readable
    from music_manager.core.io import load_csv  # noqa: PLC0415

    rows = load_csv(str(csv_path))
    assert len(rows) == 1


# ── Smoke: KeyboardInterrupt → silent exit ────────────────────────────────


@patch("music_manager.ui.app.MusicApp")
@patch(f"{_P_MAIN}.Apple")
@patch("music_manager.services.resolver.configure")
@patch(f"{_P_MAIN}.init_logger")
@patch(f"{_P_MAIN}.create_data_folders")
@patch(f"{_P_MAIN}.load_config")
@patch(f"{_P_MAIN}.check_macos", return_value=True)
def test_keyboard_interrupt_silent_exit(
    mock_macos,
    mock_load,
    mock_folders,
    mock_logger,
    mock_resolver,
    mock_apple,
    mock_app_cls,
    tmp_path: Path,
) -> None:
    """Ctrl+C → no crash, no error message, clean exit."""
    data_root = str(tmp_path / "data")
    os.makedirs(data_root, exist_ok=True)
    mock_load.return_value = {"data_root": data_root, "setup_done": False}

    mock_app = MagicMock()
    mock_app.run.side_effect = KeyboardInterrupt()
    mock_app_cls.return_value = mock_app

    # Should NOT raise SystemExit — just return silently
    assert main([]) is None
    mock_app.run.assert_called_once()


# ── Widget job running → UI refuses before touching stores ─────────────────


@patch(f"{_P_MAIN}.Tracks")
@patch("music_manager.ui.app.MusicApp")
@patch(f"{_P_MAIN}.Apple")
@patch("music_manager.services.resolver.configure")
@patch(f"{_P_MAIN}.init_logger")
@patch(f"{_P_MAIN}.create_data_folders")
@patch(f"{_P_MAIN}.load_config")
@patch(f"{_P_MAIN}.check_macos", return_value=True)
def test_widget_lock_blocks_ui_before_stores_load(
    _mock_macos,
    mock_load,
    _mock_folders,
    _mock_logger,
    _mock_resolver,
    _mock_apple,
    mock_app_cls,
    mock_tracks,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data_root = str(tmp_path / "data")
    os.makedirs(data_root, exist_ok=True)
    mock_load.return_value = {"data_root": data_root, "setup_done": True}
    monkeypatch.setattr(
        "music_manager.cli.lock.is_locked", lambda path: path.endswith(".widget.lock")
    )
    with pytest.raises(SystemExit) as excinfo:
        main([])
    assert "widget" in str(excinfo.value)
    mock_tracks.assert_not_called()
    mock_app_cls.assert_not_called()


# ── Restart requested by the UI ────────────────────────────────────────────


@patch("music_manager.ui.app.MusicApp")
@patch(f"{_P_MAIN}.Apple")
@patch("music_manager.services.resolver.configure")
@patch(f"{_P_MAIN}.init_logger")
@patch(f"{_P_MAIN}.create_data_folders")
@patch(f"{_P_MAIN}.load_config")
@patch(f"{_P_MAIN}.check_macos", return_value=True)
def test_restart_requested_releases_lock_then_execs(
    _mock_macos,
    mock_load,
    _mock_folders,
    _mock_logger,
    _mock_resolver,
    _mock_apple,
    mock_app_cls,
    tmp_path: Path,
) -> None:
    data_root = str(tmp_path / "data")
    os.makedirs(data_root, exist_ok=True)
    mock_load.return_value = {"data_root": data_root, "setup_done": False}
    mock_app = MagicMock()
    mock_app.lock_refusal = ""

    def _run() -> None:
        mock_app.restart_requested = True

    mock_app.run.side_effect = _run
    mock_app_cls.return_value = mock_app
    with patch(f"{_P_MAIN}._restart_app") as restart:
        main([])
    restart.assert_called_once()


def test_restart_app_releases_lock_before_execv(tmp_path: Path) -> None:
    """execv skips atexit: the UI lock must be released first."""
    from music_manager.__main__ import _restart_app  # noqa: PLC0415
    from music_manager.core.config import Paths  # noqa: PLC0415

    order: list[str] = []
    with (
        patch(
            "music_manager.cli.lock.release_lock",
            side_effect=lambda _path: order.append("release"),
        ),
        patch(f"{_P_MAIN}.os.execv", side_effect=lambda *_a: order.append("execv")) as execv,
    ):
        _restart_app(Paths(str(tmp_path)))
    assert order == ["release", "execv"]
    assert execv.call_args[0][1][1:] == ["-m", "music_manager"]


@patch("music_manager.ui.app.MusicApp")
@patch(f"{_P_MAIN}.Apple")
@patch("music_manager.services.resolver.configure")
@patch(f"{_P_MAIN}.init_logger")
@patch(f"{_P_MAIN}.create_data_folders")
@patch(f"{_P_MAIN}.load_config")
@patch(f"{_P_MAIN}.check_macos", return_value=True)
def test_no_restart_without_flag(
    _mock_macos,
    mock_load,
    _mock_folders,
    _mock_logger,
    _mock_resolver,
    _mock_apple,
    mock_app_cls,
    tmp_path: Path,
) -> None:
    data_root = str(tmp_path / "data")
    os.makedirs(data_root, exist_ok=True)
    mock_load.return_value = {"data_root": data_root, "setup_done": False}
    mock_app = MagicMock()
    mock_app.lock_refusal = ""
    mock_app.restart_requested = False
    mock_app_cls.return_value = mock_app
    with patch(f"{_P_MAIN}._restart_app") as restart:
        main([])
    restart.assert_not_called()


@patch("music_manager.ui.app.MusicApp")
@patch(f"{_P_MAIN}.Apple")
@patch("music_manager.services.resolver.configure")
@patch(f"{_P_MAIN}.init_logger")
@patch(f"{_P_MAIN}.create_data_folders")
@patch(f"{_P_MAIN}.load_config")
@patch(f"{_P_MAIN}.check_macos", return_value=True)
def test_regression_truthy_non_bool_flag_never_restarts(
    _mock_macos,
    mock_load,
    _mock_folders,
    _mock_logger,
    _mock_resolver,
    _mock_apple,
    mock_app_cls,
    tmp_path: Path,
) -> None:
    """Regression: a MagicMock app (any attribute truthy) made pytest exec the real app."""
    data_root = str(tmp_path / "data")
    os.makedirs(data_root, exist_ok=True)
    mock_load.return_value = {"data_root": data_root, "setup_done": False}
    mock_app_cls.return_value = MagicMock(lock_refusal="")  # restart_requested = MagicMock
    with patch(f"{_P_MAIN}._restart_app") as restart:
        main([])
    restart.assert_not_called()


def test_conftest_refuses_real_music_manager_child() -> None:
    """Guard: no test may spawn a real `python -m music_manager` (real config/library)."""
    import subprocess  # noqa: PLC0415
    import sys  # noqa: PLC0415

    with pytest.raises(RuntimeError, match="leaked"):
        subprocess.run([sys.executable, "-m", "music_manager", "home"], check=False)
    with pytest.raises(RuntimeError, match="blocked"):
        os.execv(sys.executable, [sys.executable, "-m", "music_manager"])


# ── Stores flushed on exit (Ctrl+C / quit from a sub-view) ──────────────────


def _boot_with_real_stores(tmp_path: Path, run_effect) -> tuple[str, MagicMock]:
    """Run main() with real Tracks/Albums; ``run_effect(app)`` plays the session."""
    data_root = tmp_path / "data"
    (data_root / ".data").mkdir(parents=True)
    tracks_path = data_root / ".data" / "tracks.json"
    tracks_path.write_text('{"A1": {"title": "Été", "artist": "Zaz"}}', encoding="utf-8")

    apps: list[MagicMock] = []

    def _make_app(**kwargs):
        app = MagicMock(lock_refusal="", restart_requested=False)
        app.tracks_store = kwargs["tracks_store"]
        app.albums_store = kwargs["albums_store"]
        app.run.side_effect = lambda: run_effect(app)
        apps.append(app)
        return app

    with (
        patch(f"{_P_MAIN}.check_macos", return_value=True),
        patch(
            f"{_P_MAIN}.load_config",
            return_value={"data_root": str(data_root), "setup_done": True},
        ),
        patch(f"{_P_MAIN}.init_logger"),
        patch("music_manager.services.resolver.configure"),
        patch(f"{_P_MAIN}.Apple"),
        patch("music_manager.ui.app.MusicApp", side_effect=_make_app),
    ):
        main([])
    return str(tracks_path), apps[0]


def test_ctrl_c_flushes_dirty_stores(tmp_path: Path) -> None:
    """Regression: Ctrl+C mid-session lost every unsaved change."""

    def _session(app) -> None:
        app.tracks_store.add("B2", {"title": "Ça & là", "artist": "Mø"})
        app.albums_store.put(7, {"title": "Album"})
        raise KeyboardInterrupt

    tracks_path, _ = _boot_with_real_stores(tmp_path, _session)

    from music_manager.core.io import load_json  # noqa: PLC0415

    assert set(load_json(tracks_path)) == {"A1", "B2"}
    albums = load_json(str(Path(tracks_path).with_name("albums.json")))
    assert "7" in albums or 7 in albums


def test_quit_from_sub_view_flushes_dirty_stores(tmp_path: Path) -> None:
    """Quitting (q) from a sub-view never goes through _switch_view's save."""

    def _session(app) -> None:
        app.tracks_store.update("A1", {"title": "Nouveau"})

    tracks_path, _ = _boot_with_real_stores(tmp_path, _session)

    from music_manager.core.io import load_json  # noqa: PLC0415

    assert load_json(tracks_path)["A1"]["title"] == "Nouveau"


def test_full_disk_on_exit_keeps_original_byte_identical(tmp_path: Path, capsys) -> None:
    """ENOSPC while flushing: no crash, the file on disk is the previous good one."""
    import errno  # noqa: PLC0415

    original: list[bytes] = []

    def _session(app) -> None:
        original.append(Path(app.tracks_store._path).read_bytes())
        app.tracks_store.add("B2", {"title": "x" * 1000})

    def _no_space(_descriptor: int) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    with patch("music_manager.core.io.os.fsync", side_effect=_no_space):
        tracks_path, app = _boot_with_real_stores(tmp_path, _session)

    assert Path(tracks_path).read_bytes() == original[0]
    assert not Path(tracks_path + ".tmp").exists()
    assert "Enregistrement impossible" in capsys.readouterr().err
    assert app.tracks_store._dirty  # still dirty: nothing pretended to be saved


def test_tracks_save_enospc_keeps_file_and_dirty_flag(tmp_path: Path) -> None:
    """Store level: a failed save raises, keeps the old file and the dirty flag."""
    import errno  # noqa: PLC0415

    from music_manager.services.tracks import Tracks  # noqa: PLC0415

    path = tmp_path / "tracks.json"
    path.write_text('{"A1": {"title": "S"}}', encoding="utf-8")
    before = path.read_bytes()
    tracks = Tracks(str(path))
    tracks.add("B2", {"title": "T"})

    with (
        patch(
            "music_manager.core.io.json.dump",
            side_effect=OSError(errno.ENOSPC, "No space left on device"),
        ),
        pytest.raises(OSError),
    ):
        tracks.save()

    assert path.read_bytes() == before
    assert tracks._dirty
    tracks.save()  # disk has room again → the retry writes everything
    assert "B2" in Tracks(str(path)).all()


# ── Single instance ─────────────────────────────────────────────────────────


def test_second_instance_refused(tmp_path: Path, monkeypatch) -> None:
    """A live UI lock → the second launch exits before loading any store."""
    data_root = tmp_path / "data"
    data_root.mkdir()
    monkeypatch.setattr("music_manager.cli.lock.is_locked", lambda path: path.endswith("ui.lock"))
    monkeypatch.setattr("music_manager.cli.lock.lock_owner_pid", lambda _path: 4242)
    with (
        patch(f"{_P_MAIN}.check_macos", return_value=True),
        patch(
            f"{_P_MAIN}.load_config",
            return_value={"data_root": str(data_root), "setup_done": True},
        ),
        patch(f"{_P_MAIN}.init_logger"),
        patch("music_manager.services.resolver.configure"),
        patch(f"{_P_MAIN}.Tracks") as mock_tracks,
        patch("music_manager.ui.app.MusicApp") as mock_app,
        pytest.raises(SystemExit) as excinfo,
    ):
        main([])
    assert "4242" in str(excinfo.value)
    mock_tracks.assert_not_called()
    mock_app.assert_not_called()


# ── CLI dispatch parity ─────────────────────────────────────────────────────


def test_every_cli_command_is_routed_by_dispatch(monkeypatch) -> None:
    """Every name __main__ accepts must reach a real command (no usage fallback)."""
    import importlib  # noqa: PLC0415
    import pkgutil  # noqa: PLC0415

    import music_manager.cli as cli_package  # noqa: PLC0415
    from music_manager.__main__ import _CLI_COMMANDS  # noqa: PLC0415
    from music_manager.cli import dispatch  # noqa: PLC0415

    called: list[tuple[str, list[str]]] = []
    for module_info in pkgutil.iter_modules(cli_package.__path__):
        module = importlib.import_module(f"music_manager.cli.{module_info.name}")
        if callable(getattr(module, "main", None)):
            monkeypatch.setattr(
                module,
                "main",
                lambda rest, _name=module_info.name: called.append((_name, rest)) or 0,
            )

    for name in sorted(_CLI_COMMANDS):
        called.clear()
        assert dispatch([name, "--x"]) == 0, name
        assert len(called) == 1, name
        assert called[0][1] == ["--x"], name


def test_data_moved_during_session_never_recreates_old_folder(tmp_path: Path) -> None:
    """Regression: after "move data", the exit flush recreated old_root/.data."""
    import shutil  # noqa: PLC0415

    def _session(app) -> None:
        app.tracks_store.add("B2", {"title": "Ça", "artist": "Mø"})  # dirty
        data_dir = Path(app.tracks_store._path).parent
        shutil.move(str(data_dir), str(tmp_path / "moved.data"))  # move_data did its job
        app.stores_detached = True

    tracks_path, _ = _boot_with_real_stores(tmp_path, _session)

    assert not Path(tracks_path).parent.exists()
