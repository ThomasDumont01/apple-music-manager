"""`python -m music_manager play-playlist "Playlist Name"` — play a playlist.

``play-playlist --persistent-id <16 hex>`` plays it by persistent ID instead
(our "Découverte" playlist: a user playlist may share its name).

Triggered by the Übersicht widget when the user clicks a playlist row on
the landing screen. Music is launched **fully hidden** via `open -gj`,
then the AppleScript just plays the playlist (no `activate`, no window
flash).
"""

import argparse
import json
import re
import subprocess
import sys
import time

from music_manager.services.apple import _esc, run_applescript

# ── Constants ────────────────────────────────────────────────────────────────

_MUSIC_APP = "/System/Applications/Music.app"
_BOOT_DELAY = 5.0  # seconds — let Music load library + init audio engine
# when freshly launched (first click after reboot)
_PERSISTENT_ID_RE = re.compile(r"^[A-F0-9]{16}$")

# ── Entry point ──────────────────────────────────────────────────────────────


def main(args: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="music_manager play-playlist")
    parser.add_argument("name", nargs="?", default=None, help="exact playlist name")
    parser.add_argument("--persistent-id", default=None, help="16 hex digits")
    parsed = parser.parse_args(args)

    if parsed.persistent_id is not None:
        if parsed.name is not None:
            sys.stdout.write(json.dumps({"error": "name_and_persistent_id"}))
            return 0
        persistent_id = parsed.persistent_id.strip().upper()
        if not _PERSISTENT_ID_RE.match(persistent_id):
            sys.stdout.write(json.dumps({"error": "invalid_persistent_id"}))
            return 0
        # Validated hex only: safe inside the AppleScript string.
        target = f'first user playlist whose persistent ID is "{persistent_id}"'
    else:
        raw_name = (parsed.name or "").strip()
        if not raw_name:
            sys.stdout.write(json.dumps({"error": "empty_name"}))
            return 0
        target = f'user playlist "{_esc(raw_name)}"'

    # Fully silent launch:
    # - `open -gj <Music.app>`:
    #     -g = do NOT bring Music to the foreground,
    #     -j = do NOT show the window (hide the app after launch).
    #   If Music already runs it's an instant no-op; otherwise it starts
    #   in the background, window hidden.
    # - 1s delay only when Music wasn't running yet, to let it load its
    #   library before the AppleScript command.
    # - AppleScript: just `play` (no `activate`, which would bring the
    #   window to the front).
    was_running = _music_was_running()
    subprocess.run(  # noqa: S603, S607
        ["open", "-gj", _MUSIC_APP],
        check=False,
        capture_output=True,
        timeout=5,
    )
    if not was_running:
        time.sleep(_BOOT_DELAY)

    # Robustness loop: after a cold start Music may need a moment to
    # load its library. Wait until the playlist is reachable (max ~3s)
    # before playing.
    script = (
        'tell application "Music"\n'
        "    set retries to 0\n"
        "    repeat while retries < 30\n"
        "        try\n"
        f"            set pl to {target}\n"
        "            exit repeat\n"
        "        on error\n"
        "            delay 0.1\n"
        "            set retries to retries + 1\n"
        "        end try\n"
        "    end repeat\n"
        "    play pl\n"
        "end tell"
    )
    result = run_applescript(script)
    if result is None:
        sys.stdout.write(json.dumps({"error": "applescript_failed"}))
        return 0

    sys.stdout.write(json.dumps({"status": "ok"}))
    return 0


def _music_was_running() -> bool:
    """Return True if a Music process is already running on this system."""
    try:
        result = subprocess.run(  # noqa: S603, S607
            ["pgrep", "-x", "Music"],
            check=False,
            capture_output=True,
            timeout=2,
        )
        return result.returncode == 0
    except (subprocess.TimeoutExpired, OSError):
        return False
