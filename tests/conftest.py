"""Pytest configuration — auto-skip integration tests on non-macOS."""

import os
import platform

import pytest


@pytest.fixture(autouse=True)
def _sandbox_config_dir(tmp_path_factory, monkeypatch):
    """Point CONFIG_DIR at a throwaway folder for every test.

    Why: ``Paths`` derives the lock, status and failure files from
    ``core.config.CONFIG_DIR``. A test that forgot to sandbox it therefore
    operated on the user's real ``~/.config/music_manager/`` — and the
    startup sweep that drops crash-orphaned locks happily deleted the real
    ``.ui.lock``. Tests that need their own directory still override this
    (their monkeypatch runs after ours and wins).
    """
    sandbox = tmp_path_factory.mktemp("config_dir")
    monkeypatch.setattr("music_manager.core.config.CONFIG_DIR", str(sandbox))
    monkeypatch.setattr("music_manager.core.config.CONFIG_PATH", str(sandbox / "config.json"))
    return sandbox


@pytest.fixture(autouse=True)
def _fresh_yt_dlp_version(monkeypatch):
    """``yt-dlp --version`` answers today's date instantly (fresh install).

    Why: every check probing the real binaries (PATH, ~/.local/bin, brew)
    spawned a subprocess per candidate — seconds across the suite, and the
    result depended on the machine. Tests covering the probe patch it
    themselves (their patch wins).
    """
    from datetime import date  # noqa: PLC0415

    fresh = date.today().strftime("%Y.%m.%d")
    monkeypatch.setattr("music_manager.core.checks._probe_version", lambda _executable: fresh)


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Skip integration tests when not running on macOS."""
    if platform.system() == "Darwin":
        return

    skip_marker = pytest.mark.skip(reason="Integration tests require macOS + Apple Music")
    for item in items:
        if "integration" in item.keywords:
            item.add_marker(skip_marker)


@pytest.fixture(autouse=True)
def _block_process_replacement(monkeypatch):
    """Raise on any real ``os.exec*`` — it would replace pytest by the real app.

    Why: the UI restart path calls ``os.execv(sys.executable, "-m",
    "music_manager")``. A MagicMock app answers truthy to any attribute, so a
    smoke test once turned pytest into a real Music Manager session running on
    the user's real config (real lock, real logs). Tests that exercise the
    restart patch ``os.execv`` themselves; their patch wins.
    """

    def _refuse(*_args, **_kwargs):
        raise RuntimeError("os.exec* blocked in tests")

    for name in ("execv", "execve", "execl", "execvp", "execvpe"):
        monkeypatch.setattr(f"os.{name}", _refuse)


@pytest.fixture(autouse=True)
def _block_real_osascript(request, monkeypatch):
    """Raise on any real osascript call — forgotten mocks pollute the user's Apple Music.

    Why: a test that mocks one helper while the code under test calls a
    neighbouring one lets real AppleScript through, and the suite then
    edits the user's actual library — creating playlists or importing
    files that outlive the run.

    Tests that drive osascript verbs explicitly patch `run_applescript`
    themselves; that per-test patch overrides this guard. Integration
    tests (PyObjC `Apple().scan`, not osascript) are unaffected.
    """
    if "integration" in request.keywords:
        yield
        return

    def _refuse(*_args, **_kwargs) -> str | None:
        raise RuntimeError(
            "Real osascript call leaked from a test — mock the apple service "
            "function (e.g. import_file) instead."
        )

    monkeypatch.setattr("music_manager.services.apple.run_applescript", _refuse)
    # Both entry points must be sealed: `run_applescript_result` is the one
    # that actually spawns osascript, and helpers built on it (playlist
    # artwork, apple_ids_exist_checked) would otherwise slip past the guard.
    monkeypatch.setattr("music_manager.services.apple.run_applescript_result", _refuse)

    # The library scan goes through PyObjC, not osascript, so it slipped past
    # the guard above: unit tests were reading the user's real Apple Music
    # library, which made their outcome depend on what happens to be in it.
    def _refuse_scan(*_args, **_kwargs):
        raise RuntimeError(
            "Real Apple Music library scan leaked from a test — patch the "
            "caller (e.g. options.import_tracks._live_apple_ids) instead."
        )

    monkeypatch.setattr("music_manager.services.apple._scan_itunes_library", _refuse_scan)
    # Same for the shared ITLibrary loader (playlist covers, local playlists):
    # behave as "library unavailable" instead of reading the user's library.
    monkeypatch.setattr("music_manager.services.apple.open_itunes_library", lambda: None)

    # Same for the other PyObjC entry point: the Finder Trash (a leaked call
    # would move a real file to the user's Trash). The media folder lookup
    # goes through open_itunes_library, sealed above.
    def _refuse_pyobjc(*_args, **_kwargs):
        raise RuntimeError("Real PyObjC call (iTunesLibrary / NSFileManager) leaked from a test")

    monkeypatch.setattr("music_manager.services.apple._trash_via_file_manager", _refuse_pyobjc)
    yield


class RealNetworkBlockedError(AssertionError):
    """A unit test tried to reach the real network (not a RequestException)."""


@pytest.fixture(autouse=True)
def _block_real_network(request, monkeypatch):
    """Fail loudly on any real HTTP request from a unit test.

    Why: tests that mocked one resolver helper while the code under test
    called a neighbour reached the real Deezer/iTunes APIs — slow, flaky and
    dependent on the network. The error is NOT a RequestException (code
    paths must not mistake it for "offline"), and attempts are recorded so a
    broad ``except Exception`` can't hide them: the test fails at teardown.
    Tests that need responses patch ``_SESSION.get`` / ``http_get``.
    Integration tests are unaffected.
    """
    if "integration" in request.keywords:
        yield
        return

    import requests  # noqa: PLC0415

    attempts: list[str] = []
    request.node.network_attempts = attempts  # the guard's own test resets it

    def _refuse_network(_session, method, url, *_args, **_kwargs):
        attempts.append(f"{method} {url}")
        raise RealNetworkBlockedError(f"Real network call in a unit test: {method} {url}")

    monkeypatch.setattr(requests.Session, "request", _refuse_network)
    yield
    if attempts:
        pytest.fail(f"Unit test reached the real network: {attempts[:3]}")


@pytest.fixture(autouse=True)
def _reset_resolver_state(monkeypatch):
    """Fresh resolver state per test: no circuit breaker / API cache leaking."""
    from music_manager.services import resolver  # noqa: PLC0415

    monkeypatch.setattr(resolver, "_consecutive_failures", 0)
    monkeypatch.setattr(resolver, "_circuit_open_until", 0.0)
    resolver.clear_api_cache()
    yield
    resolver.clear_api_cache()


@pytest.fixture(autouse=True)
def _no_corrupt_retry_delay(monkeypatch):
    """load_json's re-read delay (other process mid-write) is instant in tests."""
    monkeypatch.setattr("music_manager.core.io._CORRUPT_RETRY_DELAY", 0)


@pytest.fixture(autouse=True)
def _block_real_app_subprocess(tmp_path_factory, monkeypatch):
    """Refuse any child process running Music Manager; sandbox every child's HOME.

    Why: a detached-worker test that forgot to patch ``Popen`` would start a
    real ``python -m music_manager …`` on the user's real config and library.
    Every other child (lock races, ffmpeg stubs…) gets a throwaway HOME so it
    cannot reach ``~/.config/music_manager`` either. Tests patching
    ``subprocess.Popen`` themselves override this guard.
    """
    import subprocess  # noqa: PLC0415

    real_popen = subprocess.Popen
    sandbox_home = str(tmp_path_factory.mktemp("child_home"))

    class _GuardedPopen(real_popen):  # type: ignore[misc, valid-type]
        def __init__(self, args, *rest, **kwargs):
            argv = [args] if isinstance(args, (str, bytes)) else list(args)
            parts = [str(part) for part in argv]
            text = " ".join(parts)
            runs_app = any(
                left == "-m" and right.startswith("music_manager")
                for left, right in zip(parts, parts[1:], strict=False)
            ) or any(
                part.endswith(("music_manager/__main__.py", "music-manager")) for part in parts
            )
            if runs_app or text.startswith("python -m music_manager"):
                raise RuntimeError(f"Real Music Manager child process leaked from a test: {text}")
            env = dict(kwargs.get("env") or os.environ)
            env["HOME"] = sandbox_home
            kwargs["env"] = env
            super().__init__(args, *rest, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", _GuardedPopen)


# ── FakeMusic — stateful Apple Music stand-in ───────────────────────────────


class FakeMusic:
    """In-memory Apple Music: a library + ordered playlists + likes.

    Implements the apple-service functions the pipelines call, with Music's
    real semantics: deleting a track also removes it from every playlist; a
    playlist can't hold an id the library doesn't have. ``fail`` holds the
    names of operations that must fail (e.g. ``{"rebuild_playlist_by_pid"}``).
    """

    def __init__(self) -> None:
        self.library: dict[str, dict] = {}
        self.playlists: dict[str, tuple[str, list[str]]] = {}  # pid → (name, track_ids)
        self.favorited: set[str] = set()
        self.fail: set[str] = set()
        self.calls: list[str] = []
        self._next_id = 1

    # ── Setup helpers ──
    def add_track(self, apple_id: str = "", **fields: object) -> str:
        """Put a track in the library; returns its persistent ID."""
        apple_id = apple_id or self._new_id()
        self.library[apple_id] = dict(fields)
        return apple_id

    def add_playlist(self, name: str, track_ids: list[str]) -> str:
        """Create a playlist; returns its persistent ID."""
        pid = f"{0xF000000000000000 + len(self.playlists) + 1:016X}"
        self.playlists[pid] = (name, list(track_ids))
        return pid

    def playlist(self, name: str) -> list[str]:
        """Track ids of the (first) playlist called ``name``."""
        return next(ids for pl_name, ids in self.playlists.values() if pl_name == name)

    # ── Apple service API ──
    def import_file(self, filepath: str, *, exclude_ids: set[str]) -> str:
        self.calls.append("import_file")
        if "import_file" in self.fail:
            raise RuntimeError(f"Apple Music refused {filepath}: fake failure")
        return self.add_track(file_path=filepath)

    def delete_tracks_detailed(self, apple_ids: list[str]) -> set[str] | None:
        self.calls.append("delete_tracks_detailed")
        if "delete_tracks_detailed" in self.fail:
            return None
        deleted = {apple_id for apple_id in apple_ids if apple_id in self.library}
        for apple_id in deleted:
            del self.library[apple_id]
        for pid, (name, ids) in self.playlists.items():
            self.playlists[pid] = (name, [track_id for track_id in ids if track_id not in deleted])
        self.favorited -= deleted
        return deleted

    def delete_tracks(self, apple_ids: list[str]) -> int:
        return len(self.delete_tracks_detailed(apple_ids) or set())

    def read_playlists(self) -> list:
        from music_manager.services.apple import PlaylistInfo  # noqa: PLC0415

        self.calls.append("read_playlists")
        if "read_playlists" in self.fail:
            return None  # type: ignore[return-value]
        return [
            PlaylistInfo(pid, name, "", list(ids)) for pid, (name, ids) in self.playlists.items()
        ]

    def rebuild_playlist_by_pid(self, playlist_pid: str, apple_ids: list[str]) -> bool:
        self.calls.append("rebuild_playlist_by_pid")
        if "rebuild_playlist_by_pid" in self.fail or playlist_pid not in self.playlists:
            return False
        if any(apple_id not in self.library for apple_id in apple_ids):
            return False
        name, _ = self.playlists[playlist_pid]
        self.playlists[playlist_pid] = (name, list(apple_ids))
        return True

    def add_to_playlist(self, playlist_name: str, apple_ids: list[str] | str) -> int:
        """Append ids not already in the playlist (created when missing)."""
        self.calls.append("add_to_playlist")
        wanted = [apple_ids] if isinstance(apple_ids, str) else list(apple_ids)
        pid = next((pid for pid, (name, _) in self.playlists.items() if name == playlist_name), "")
        if not pid:
            pid = self.add_playlist(playlist_name, [])
        name, ids = self.playlists[pid]
        added = 0
        for apple_id in wanted:
            if apple_id in self.library and apple_id not in ids:
                ids.append(apple_id)
                added += 1
        return added

    def apple_ids_exist_checked(self, apple_ids: list[str]) -> tuple[bool, set[str]]:
        return True, {apple_id for apple_id in apple_ids if apple_id in self.library}

    def apple_ids_exist(self, apple_ids: list[str]) -> set[str]:
        return self.apple_ids_exist_checked(apple_ids)[1]

    def get_favorited_ids(self) -> set[str] | None:
        return None if "get_favorited_ids" in self.fail else set(self.favorited)

    def set_favorited(self, apple_id: str) -> bool:
        if "set_favorited" in self.fail or apple_id not in self.library:
            return False
        self.favorited.add(apple_id)
        return True

    def refresh_tracks(self, apple_ids: list[str]) -> bool:
        return True

    def track_location(self, apple_id: str) -> str | None:
        # Music copies imports into its media folder: never the download path.
        return f"/Music/Media/{apple_id}.m4a" if apple_id in self.library else None

    def update_tracks_batch(self, updates: dict[str, dict]) -> bool:
        for apple_id, fields in updates.items():
            if apple_id in self.library:
                self.library[apple_id].update(fields)
        return True

    def _new_id(self) -> str:
        apple_id = f"{self._next_id:016X}"
        self._next_id += 1
        return apple_id


_FAKE_MUSIC_API = (
    "import_file",
    "delete_tracks_detailed",
    "delete_tracks",
    "read_playlists",
    "rebuild_playlist_by_pid",
    "add_to_playlist",
    "apple_ids_exist_checked",
    "apple_ids_exist",
    "get_favorited_ids",
    "set_favorited",
    "refresh_tracks",
    "track_location",
    "update_tracks_batch",
)


@pytest.fixture()
def fake_music(monkeypatch) -> FakeMusic:
    """Replace the apple service by a FakeMusic everywhere it was imported.

    Patches ``services.apple`` itself (lazy imports resolve there) and every
    already-loaded ``music_manager`` module holding the original function
    (``from …apple import x`` at module level).
    """
    import importlib  # noqa: PLC0415
    import pkgutil  # noqa: PLC0415
    import sys  # noqa: PLC0415

    import music_manager  # noqa: PLC0415
    from music_manager.services import apple  # noqa: PLC0415

    # Load every business module first: one imported lazily *while* patched
    # would bind the fake for good and leak it into later tests.
    for module_info in pkgutil.walk_packages(music_manager.__path__, "music_manager."):
        if ".ui" in module_info.name or module_info.name.endswith("__main__"):
            continue
        importlib.import_module(module_info.name)

    fake = FakeMusic()
    originals = {name: getattr(apple, name) for name in _FAKE_MUSIC_API}
    for module_name, module in list(sys.modules.items()):
        if not module_name.startswith("music_manager") or module is None:
            continue
        for name, original in originals.items():
            if getattr(module, name, None) is original:
                monkeypatch.setattr(module, name, getattr(fake, name))
    return fake
