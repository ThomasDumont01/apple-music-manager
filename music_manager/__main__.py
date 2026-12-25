"""Music Manager entry point — minimal pre-Textual setup.

Platform check, config, data root, and folder creation happen here.
All other checks run inside Textual screens for visual feedback.
"""

import os
import sys
from typing import TextIO

from music_manager import __version__
from music_manager.core.checks import check_macos
from music_manager.core.config import Paths, load_config, save_config
from music_manager.core.logger import init_logger
from music_manager.core.setup import choose_data_root, create_data_folders
from music_manager.services.albums import Albums
from music_manager.services.apple import Apple
from music_manager.services.tracks import Tracks

# ── Constants ────────────────────────────────────────────────────────────────

WIDGET_BUSY_MESSAGE = (
    "Un import ou une découverte du widget est en cours."
    " Attends la fin (ou annule-le depuis le widget) avant d'ouvrir l'application."
)

# ── Entry point ──────────────────────────────────────────────────────────────


_CLI_COMMANDS = frozenset(
    {
        "search",
        "search-playlists",
        "playlist-tracks",
        "import-isrcs",
        "import-status",
        "import-failures",
        "play",
        "play-playlist",
        "shuffle",
        "home",
        "exportify-process-csv",
        "playlist-local-tracks",
        "import-cancel",
        "install-widget",
        "discovery-refresh",
    }
)


def _print_usage(stream: TextIO | None = None) -> None:
    """Print the top-level usage, including every CLI sub-command."""
    out = stream if stream is not None else sys.stdout
    print(
        f"music-manager {__version__}\n"
        "\n"
        "Sans argument : lance l'application.\n"
        "\n"
        "Options :\n"
        "  -h, --help     affiche cette aide\n"
        "  -V, --version  affiche la version\n"
        "\n"
        "Sous-commandes (destinées au widget et aux scripts) :\n"
        "  " + "\n  ".join(sorted(_CLI_COMMANDS)),
        file=out,
    )


def main(argv: list[str] | None = None) -> None:
    """Launch Music Manager (or dispatch a CLI sub-command)."""
    args = sys.argv[1:] if argv is None else argv

    # ── CLI fast path (widget / scripts) ─────────────────
    # Sub-commands skip the Textual UI entirely. Zero overhead for normal
    # launches: the import below only runs when a sub-command was requested.
    if args and args[0] in _CLI_COMMANDS:
        from music_manager.cli import dispatch  # noqa: PLC0415

        sys.exit(dispatch(args))

    # ── Options, not sub-commands ────────────────────────
    # Anything starting with "-" is a request for information or a typo.
    # Falling through to the UI left the user in a full-screen app with no
    # idea why `--help` had not printed anything.
    if args and args[0].startswith("-"):
        if args[0] in ("-h", "--help"):
            _print_usage()
            sys.exit(0)
        if args[0] in ("-V", "--version"):
            print(f"music-manager {__version__}")
            sys.exit(0)
        print(f"Option inconnue : {args[0]}\n", file=sys.stderr)
        _print_usage(stream=sys.stderr)
        sys.exit(2)

    _run_ui()


def _run_ui() -> None:
    """Boot the Textual application."""
    # ── Platform ─────────────────────────────────────────
    if not check_macos():
        sys.exit("Music Manager nécessite macOS.")

    config = load_config()

    # ── Data root ────────────────────────────────────────
    if not config["data_root"] or not os.path.isdir(str(config["data_root"])):
        data_root = choose_data_root()
        if not data_root:
            sys.exit(0)
        config["data_root"] = data_root
        save_config({"data_root": data_root})

    data_root = str(config["data_root"])

    # ── Folders + Paths + Logger ─────────────────────────
    try:
        create_data_folders(data_root)
    except OSError as exc:
        sys.exit(f"Impossible de créer les dossiers de données : {exc}")

    paths = Paths(data_root)
    init_logger(paths.logs_path)

    # ── Configure services ────────────────────────────────
    from music_manager.services.resolver import configure as configure_resolver  # noqa: PLC0415

    configure_resolver("fr")

    if config.get("youtube_cookies"):
        from music_manager.services.youtube import set_use_cookies  # noqa: PLC0415

        set_use_cookies(True)

    # ── Session start log ────────────────────��───────────
    from music_manager.core.logger import log_event  # noqa: PLC0415

    _log_session_start(log_event, config, paths)

    # ── Single-instance guard (before any store is loaded) ──
    # Two UIs — or the UI and a widget worker — writing tracks.json in
    # parallel would corrupt the stores. The UI lock is acquired by
    # ``MusicApp.on_mount``; here we refuse to start while another holder
    # (UI or detached widget job) is alive.
    from music_manager.cli.lock import (  # noqa: PLC0415
        clear_stale_lock,
        is_locked,
        lock_owner_pid,
    )

    # A lock left behind by a crashed instance must be dropped now.
    clear_stale_lock(paths.ui_lock_path)
    clear_stale_lock(paths.widget_lock_path)

    if is_locked(paths.ui_lock_path):
        other_pid = lock_owner_pid(paths.ui_lock_path)
        sys.exit(
            "Music Manager est déjà en cours d'exécution"
            f" (PID {other_pid}). Ferme l'autre instance avant de relancer."
        )
    if is_locked(paths.widget_lock_path):
        sys.exit(WIDGET_BUSY_MESSAGE)

    # ── Convert Exportify CSVs before UI ─────────────────
    _convert_all_exportify(paths.requests_path, paths.playlists_dir)

    # ── Stores (loaded if setup already done) ────────────
    apple = Apple()
    tracks = Tracks(paths.tracks_path) if config["setup_done"] else None
    albums = Albums(paths.albums_path) if config["setup_done"] else None

    # ── Launch Textual UI ────────────────────────────────
    from music_manager.ui.app import MusicApp  # noqa: PLC0415

    app = MusicApp(
        setup_done=bool(config["setup_done"]),
        tracks_store=tracks,
        albums_store=albums,
        paths=paths,
        apple=apple,
        requests_path=paths.requests_path,
        playlists_dir=paths.playlists_dir,
    )

    import time as _time  # noqa: PLC0415

    _session_t0 = _time.monotonic()

    restart = False
    try:
        app.run()
        # Strict ``is True``: only an explicit request relaunches the process.
        restart = getattr(app, "restart_requested", False) is True
        if getattr(app, "lock_refusal", "") == "widget_busy":
            sys.exit(WIDGET_BUSY_MESSAGE)
    except KeyboardInterrupt:
        pass
    except Exception as exc:
        log_event("crash", error=str(exc))
        sys.exit(f"Erreur fatale : {exc}")
    finally:
        # Ctrl+C or quitting from a sub-view skips the view switch that
        # normally saves: flush whatever is still dirty (lock still held).
        _flush_stores(app, log_event)
        session_ms = int((_time.monotonic() - _session_t0) * 1000)
        log_event("session_end", duration_ms=session_ms)
        # Cleanup temp files left by interrupted operations
        # Never while a widget job runs: its downloads live in .tmp/ too.
        if (
            hasattr(paths, "tmp_dir")
            and os.path.isdir(paths.tmp_dir)
            and not is_locked(paths.widget_lock_path)
        ):
            import shutil  # noqa: PLC0415

            try:
                shutil.rmtree(paths.tmp_dir, ignore_errors=True)
            except OSError:
                pass

    if restart:
        _restart_app(paths)


# ── Private Functions ────────────────────────────────────────────────────────


def _flush_stores(app: object, log_fn: object) -> None:
    """Save the app's tracks/albums stores if dirty. Never raises.

    Reads them from the app (setup replaces the stores it started with).
    A failed write (full disk) leaves the file on disk untouched and says so.
    Skipped when the app moved the data elsewhere (``stores_detached``): the
    stores still point to the old folder, a save would recreate it.
    """
    from collections.abc import Callable  # noqa: PLC0415
    from typing import Any  # noqa: PLC0415

    log: Callable[..., Any] = log_fn  # type: ignore[assignment]
    if getattr(app, "stores_detached", False) is True:
        return
    for name in ("tracks_store", "albums_store"):
        save = getattr(getattr(app, name, None), "save", None)
        if not callable(save):
            continue
        try:
            save()
        except OSError as exc:
            log("save_failed", store=name, error=str(exc)[:200], on_exit=True)
            print(f"Enregistrement impossible ({name}) : {exc}", file=sys.stderr)


def _restart_app(paths: Paths) -> None:
    """Relaunch Music Manager in place (UI asked for it, e.g. after an update).

    The UI lock is released first: the new process must be able to take it,
    and ``execv`` skips atexit handlers.
    """
    from music_manager.cli.lock import release_lock  # noqa: PLC0415

    release_lock(paths.ui_lock_path)
    os.execv(sys.executable, [sys.executable, "-m", "music_manager"])  # noqa: S606


def _log_session_start(
    log_fn: object,
    config: dict,
    paths: object,
) -> None:
    """Log session_start with app version + store sizes."""
    from collections.abc import Callable  # noqa: PLC0415
    from typing import Any  # noqa: PLC0415

    log: Callable[..., Any] = log_fn  # type: ignore[assignment]

    try:
        from music_manager import __version__  # noqa: PLC0415

        version = __version__
    except ImportError:
        version = "unknown"

    track_count = 0
    album_count = 0
    if config.get("setup_done"):
        try:
            # Count lines in JSON stores without loading full objects
            import json  # noqa: PLC0415

            tracks_path = getattr(paths, "tracks_path", "")
            albums_path = getattr(paths, "albums_path", "")
            if tracks_path and os.path.isfile(tracks_path):
                with open(tracks_path) as fh:
                    data = json.load(fh)
                    track_count = len(data) if isinstance(data, dict) else 0
            if albums_path and os.path.isfile(albums_path):
                with open(albums_path) as fh:
                    data = json.load(fh)
                    album_count = len(data) if isinstance(data, dict) else 0
        except Exception:  # noqa: BLE001
            pass

    log("session_start", version=version, track_count=track_count, album_count=album_count)


def _convert_all_exportify(requests_path: str, playlists_dir: str) -> None:
    """Convert any Exportify CSVs to standard format before menu display."""
    from music_manager.core.io import convert_exportify  # noqa: PLC0415

    if requests_path and os.path.isfile(requests_path):
        convert_exportify(requests_path)
    if playlists_dir and os.path.isdir(playlists_dir):
        for name in os.listdir(playlists_dir):
            if name.endswith(".csv"):
                convert_exportify(os.path.join(playlists_dir, name))


# ── Run script ───────────────────────────────────────────────────────────────

if __name__ == "__main__":
    main()
