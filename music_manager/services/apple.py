"""Apple Music service — read via iTunesLibrary, write via AppleScript.

Manages the in-memory library cache. Supports background scanning
for subsequent launches (menu displays immediately).
Write operations (import, update, delete, playlists) use AppleScript.
"""

import dataclasses
import os
import re
import subprocess
import threading
from collections.abc import Callable
from typing import Any, NamedTuple

from music_manager.core.logger import log_event
from music_manager.core.models import LibraryEntry

# ── Constants ────────────────────────────────────────────────────────────────

# No match → Music raises -1728 ("can't get") instead of returning {}: caught.
# Unknown property → compile error -2753: not caught, caller tries the next one.
_FAVORITE_PROPERTIES = ("favorited", "loved")
# osascript compile errors for an unknown property (EN / FR system languages).
_UNKNOWN_PROPERTY_MARKERS = ("-2753", "not defined", "n’est pas définie", "n'est pas définie")
_TRACK_MISSING_ERROR = -1728  # "Can't get …": the only proof a track is gone
_LAST_SCAN_FAVORITES: set[str] | None = None

_FAVORITES_SCRIPT = """
tell application "Music"
    try
        set ids to persistent ID of every track of library playlist 1 whose {prop} is true
    on error number -1728
        set ids to {{}}
    end try
end tell
set AppleScript's text item delimiters to linefeed
return ids as text
"""

# Apple Music persistent IDs: 16 uppercase hex chars. Anything else is
# refused before reaching an AppleScript string literal.
_APPLE_ID_RE = re.compile(r"^[A-F0-9]{16}$")

# Record / field separators for dumps: control chars a playlist name can't
# carry once sanitized, so a name with newlines can't forge entries.
_RECORD_SEP = "\x1e"
_FIELD_SEP = "\x1f"
_ID_LIST_SEP = ","

_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]")

_ITUNES_LIBRARY_BUNDLE = "/System/Library/Frameworks/iTunesLibrary.framework"
_MEDIA_KIND_SONG = 2

_APPLESCRIPT_TIMEOUT = 30  # seconds, base timeout
_SECONDS_PER_TRACK = 0.5  # extra timeout per track for per-track loops
_ARTWORK_SECONDS_PER_TRACK = 1.0  # artwork writes are slower (image data per track)
# Adding to a playlist looks each track up in the whole library: ~2 s per
# track on a cold Music (20 adds overran a 41 s timeout).
_ADD_SECONDS_PER_TRACK = 3.0
_PROCESS_MARGIN = 10  # seconds osascript gets beyond the AppleScript timeout
# Importing copies the file into the media folder: a big file on a slow or
# network disk takes well over 30 s. Cutting it short left Music importing in
# the background → the caller retried → duplicate tracks.
_IMPORT_TIMEOUT = 180  # seconds
_IMPORT_LOOKUP_WINDOW = 900  # seconds: tracks added this recently may be ours
_IMPORT_DURATION_TOLERANCE = 2.0  # seconds

# Track field → AppleScript property name
_FIELD_MAP = {
    "title": "name",
    "artist": "artist",
    "album": "album",
    "genre": "genre",
    "year": "year",
    "track_number": "track number",
    "total_tracks": "track count",
    "disk_number": "disc number",
    "album_artist": "album artist",
}

# One record per plain user playlist: pid US name US parent US id,id,… RS.
# `special kind ... is none` drops folders (whose tracks are their children's),
# Purchased, Genius… An empty playlist raises -1728 → empty id list.
_PLAYLIST_DUMP_SCRIPT = """
set recordSep to (character id 30)
set fieldSep to (character id 31)
set output to ""
tell application "Music"
    repeat with p in user playlists
        if smart of p is false and special kind of p is none then
            set parentName to ""
            try
                set parentName to name of parent of p
            end try
            set idText to ""
            try
                set trackIds to persistent ID of every track of p
                set AppleScript's text item delimiters to ","
                set idText to trackIds as text
                set AppleScript's text item delimiters to ""
            on error errMsg number errNum
                set AppleScript's text item delimiters to ""
                if errNum is not -1728 then error errMsg number errNum
            end try
            set output to output & (persistent ID of p) & fieldSep & (name of p) ¬
                & fieldSep & parentName & fieldSep & idText & recordSep
        end if
    end repeat
end tell
return output
"""

_PLAYLIST_LIST_SCRIPT = """
set recordSep to (character id 30)
set fieldSep to (character id 31)
set output to ""
tell application "Music"
    repeat with p in user playlists
        if smart of p is false and special kind of p is none then
            set parentName to ""
            try
                set parentName to name of parent of p
            end try
            set output to output & (name of p) & fieldSep & (count of tracks of p) ¬
                & fieldSep & parentName & recordSep
        end if
    end repeat
end tell
return output
"""

# ── Result types ─────────────────────────────────────────────────────────────


class PlaylistInfo(NamedTuple):
    """A non-smart user playlist and its ordered track persistent IDs."""

    pid: str
    name: str
    parent: str
    track_ids: list[str]


# ── Entry point ──────────────────────────────────────────────────────────────


class Apple:
    """In-memory cache of the Apple Music library with background scan support."""

    def __init__(self) -> None:
        self._cache: dict[str, LibraryEntry] = {}
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()

    def scan(
        self, on_progress: Callable[[int, int], None] | None = None
    ) -> dict[str, LibraryEntry]:
        """Scan library (blocking). Returns {apple_id: LibraryEntry}."""
        self._cache = _scan_with_favorites(on_progress)
        self._ready.set()
        return self._cache

    def scan_background(self) -> None:
        """Launch library scan in a background thread."""
        self._ready.clear()
        self._thread = threading.Thread(target=self._background_scan, daemon=True)
        self._thread.start()

    def wait(self) -> None:
        """Block until background scan is complete."""
        self._ready.wait()

    def is_ready(self) -> bool:
        """Return True if scan is complete (or no scan running)."""
        return self._ready.is_set()

    def get_all(self) -> dict[str, LibraryEntry]:
        """Return cached library (shallow copy). Waits for background scan if needed."""
        self.wait()
        return dict(self._cache)

    def record_conversion(self, old_id: str, new_id: str, old_deleted: bool) -> None:
        """Mirror an MP3 → M4A swap in the cache (until the next scan).

        The new entry copies the old one with the new id; its file path is
        unknown until the next scan. The old entry goes only if it was deleted.
        """
        self.wait()
        old_entry = self._cache.get(old_id)
        if old_entry is None:
            return
        self._cache[new_id] = dataclasses.replace(old_entry, apple_id=new_id, file_path="")
        if old_deleted:
            self._cache.pop(old_id, None)

    def _background_scan(self) -> None:
        """Run scan and signal completion."""
        self._cache = _scan_with_favorites(None)
        self._ready.set()


def import_file(filepath: str, *, exclude_ids: set[str]) -> str:
    """Import an audio file into Apple Music. Returns the persistent apple_id.

    Raises RuntimeError if import fails, quoting what Apple Music said.
    Going through ``run_applescript`` here dropped that text, so a broken
    media folder — Apple Music copies the file there before adding it —
    surfaced only as a missing ID and looked like our bug.

    On timeout Music may still finish the import: the track is looked up
    (same title + artist, added just now, same duration) before giving up,
    so a retry never creates a duplicate. ``exclude_ids``: tracks that existed
    before (the swapped-out id, ids already in the store) — never returned
    by that lookup, even when they look like the new file.
    """
    abs_path = os.path.abspath(filepath)
    script = (
        'tell application "Music"\n'
        f'    set t to add POSIX file "{_esc(abs_path)}"\n'
        "    return persistent ID of t\n"
        "end tell"
    )
    ok, apple_id, error = run_applescript_result(
        _with_timeout(script, _IMPORT_TIMEOUT), timeout=_IMPORT_TIMEOUT + _PROCESS_MARGIN
    )
    if not ok and _is_timeout(error):
        found = find_imported_track(abs_path, exclude_ids=exclude_ids)
        if found:
            log_event("apple_import_found_after_timeout", apple_id=found)
            return found
    if not ok:
        raise RuntimeError(f"Apple Music refused {filepath}: {error}")
    if not apple_id:
        # `add` exited cleanly but returned nothing: Apple Music accepted the
        # command and added no track. The usual cause is a media folder it
        # can no longer write to.
        raise RuntimeError(
            f"Apple Music refused {filepath} without a message. "
            "Check Music > Settings > Files > Music Media folder location."
        )
    return apple_id


def find_imported_track(filepath: str, *, exclude_ids: set[str]) -> str | None:
    """Persistent ID of the track Music just made from ``filepath`` (None if none).

    Matches title + artist (file tags, file name as Music does without a
    title), added in the last few minutes, duration within 2 s, not in
    ``exclude_ids`` (tracks that existed before the import). Ambiguous
    (several matches) → None: better a reported failure than a wrong id.
    """
    excluded = {_upper_id(apple_id) for apple_id in exclude_ids}
    title, artist, duration = _file_identity(filepath)
    if not title:
        return None
    artist_clause = f' and artist is "{_esc(artist)}"' if artist else ""
    script = (
        'tell application "Music"\n'
        f"    set cutoff to (current date) - {_IMPORT_LOOKUP_WINDOW}\n"
        "    try\n"
        "        set found to (every track of library playlist 1"
        f' whose name is "{_esc(title)}"{artist_clause} and date added > cutoff)\n'
        f"    on error number {_TRACK_MISSING_ERROR}\n"
        '        return ""\n'
        "    end try\n"
        '    set output to ""\n'
        "    repeat with t in found\n"
        "        set output to output & (persistent ID of t) & tab"
        " & ((duration of t) as string) & linefeed\n"
        "    end repeat\n"
        "    return output\n"
        "end tell"
    )
    ok, output, _ = run_applescript_result(script)
    if not ok:
        return None
    matches = []
    for line in output.splitlines():
        apple_id, _, length_text = line.partition("\t")
        apple_id = _upper_id(apple_id)
        if not is_valid_apple_id(apple_id) or apple_id in excluded:
            continue
        length = _parse_seconds(length_text)
        if duration and length and abs(length - duration) > _IMPORT_DURATION_TOLERANCE:
            continue
        matches.append(apple_id)
    return matches[0] if len(matches) == 1 else None


def set_favorited(apple_id: str) -> bool:
    """Like a track (``favorited``, then ``loved`` on older macOS). True on success."""
    apple_id = _upper_id(apple_id)
    if not _check_apple_id(apple_id, "set_favorited"):
        return False
    for prop in _FAVORITE_PROPERTIES:
        script = (
            'tell application "Music"\n'
            "    set t to first track of library playlist 1"
            f' whose persistent ID is "{apple_id}"\n'
            f"    set {prop} of t to true\n"
            "end tell"
        )
        ok, _, error = run_applescript_result(script)
        if ok:
            return True
        if not any(marker in (error or "") for marker in _UNKNOWN_PROPERTY_MARKERS):
            return False
    return False


def update_track(apple_id: str, fields: dict) -> bool:
    """Update metadata fields on a track in Apple Music.

    Supported fields: title, artist, album, genre, year, track_number,
    total_tracks, disk_number, album_artist. Returns False if the track
    couldn't be updated (invalid apple_id included).
    """
    return update_tracks_batch({apple_id: fields})


def update_tracks_batch(updates: dict[str, dict]) -> bool:
    """Update metadata fields on multiple tracks in a single AppleScript call.

    updates: {apple_id: {field: value, ...}, ...}. Unknown fields ignored.
    Returns True only if every requested track was updated: an invalid
    apple_id, a missing track or a failed/timed-out call → False.
    Nothing to write (empty input / only unknown fields) → True.
    """
    all_valid = True
    blocks = []
    for apple_id, fields in updates.items():
        if not _check_apple_id(apple_id, "update_tracks_batch"):
            all_valid = False
            continue
        sets = []
        for key, value in fields.items():
            apple_field = _FIELD_MAP.get(key)
            if not apple_field:
                continue
            if isinstance(value, int) and not isinstance(value, bool):
                sets.append(f"set {apple_field} of t to {value}")
            else:
                sets.append(f'set {apple_field} of t to "{_esc(str(value))}"')
        if sets:
            body = "\n        ".join(sets)
            blocks.append(
                "    try\n"
                "        set t to first track of library playlist 1"
                f' whose persistent ID is "{apple_id}"\n'
                f"        {body}\n"
                "    on error\n"
                "        set failedCount to failedCount + 1\n"
                "    end try"
            )

    if not blocks:
        return all_valid

    script = (
        'tell application "Music"\n'
        "    set failedCount to 0\n" + "\n".join(blocks) + "\n    return failedCount\nend tell"
    )
    timeout = _scaled_timeout(len(blocks), _SECONDS_PER_TRACK)
    ok, output, error = run_applescript_result(
        _with_timeout(script, timeout), timeout + _PROCESS_MARGIN
    )
    if not ok or output != "0":
        log_event("apple_update_failed", count=len(blocks), output=output[:40], error=error[:200])
        return False
    return all_valid


def get_favorited_ids() -> set[str] | None:
    """Return persistent IDs of liked tracks, or None if Music could not answer.

    ITLibMediaItem exposes no "loved" flag, so likes are read via AppleScript:
    ``favorited`` (macOS 14.4+), then ``loved`` (older macOS). Two separate
    calls: an unknown property is a compile error that would sink the whole
    script. None ≠ empty set — callers must not read a failure as "nothing liked".
    """
    for prop in _FAVORITE_PROPERTIES:
        ok, output, error = run_applescript_result(_FAVORITES_SCRIPT.format(prop=prop))
        if ok:
            return {line.strip().upper() for line in output.splitlines() if line.strip()}
        # Only "this property does not exist here" justifies the older name;
        # any other failure (Music busy, timeout…) means "unknown".
        if not any(marker in (error or "") for marker in _UNKNOWN_PROPERTY_MARKERS):
            return None
    return None


def last_scan_favorites() -> set[str] | None:
    """Likes read by the last library scan (None = unknown / no scan yet)."""
    return None if _LAST_SCAN_FAVORITES is None else set(_LAST_SCAN_FAVORITES)


def delete_tracks(apple_ids: list[str]) -> int:
    """Delete tracks from Apple Music by persistent ID. Returns count deleted."""
    return len(delete_tracks_detailed(apple_ids) or set())


def delete_tracks_detailed(apple_ids: list[str]) -> set[str] | None:
    """Delete tracks by persistent ID. Returns the set actually deleted.

    None means AppleScript itself failed (nothing known) — callers must then
    keep their records. Invalid/empty ids are never sent; only requested ids
    can appear in the result.
    """
    valid_ids = _valid_ids(apple_ids, "delete_tracks")
    if not valid_ids:
        return set()

    script = (
        'tell application "Music"\n'
        f"    set idsToDelete to {_as_list(valid_ids)}\n"
        '    set output to ""\n'
        "    repeat with targetId in idsToDelete\n"
        "        try\n"
        "            delete (first track of library playlist 1"
        " whose persistent ID is (targetId as string))\n"
        "            set output to output & (targetId as string) & linefeed\n"
        "        end try\n"
        "    end repeat\n"
        "    return output\n"
        "end tell"
    )
    ok, output, error = run_applescript_result(
        script, timeout=_scaled_timeout(len(valid_ids), _SECONDS_PER_TRACK)
    )
    if not ok:
        log_event("apple_delete_failed", count=len(valid_ids), error=error[:200])
        return None
    requested = set(valid_ids)
    return {line.strip() for line in output.splitlines() if line.strip() in requested}


def refresh_tracks(apple_ids: list[str]) -> bool:
    """Ask Apple Music to re-read file tags of tracks (one AppleScript call).

    Needed after writing tags with mutagen (explicit flag, converted files):
    Apple Music caches metadata in its DB. Returns False on AppleScript failure.
    """
    valid_ids = _valid_ids(apple_ids, "refresh_tracks")
    if not valid_ids:
        return True
    script = (
        'tell application "Music"\n'
        f"    set idsToRefresh to {_as_list(valid_ids)}\n"
        "    repeat with targetId in idsToRefresh\n"
        "        try\n"
        "            set t to first track of library playlist 1"
        " whose persistent ID is (targetId as string)\n"
        "            refresh t\n"
        "        end try\n"
        "    end repeat\n"
        "end tell"
    )
    ok, _, error = run_applescript_result(
        script, timeout=_scaled_timeout(len(valid_ids), _SECONDS_PER_TRACK)
    )
    if not ok:
        log_event("apple_refresh_failed", count=len(valid_ids), error=error[:200])
    return ok


def read_playlists() -> list[PlaylistInfo] | None:
    """Read every non-smart user playlist with its ordered track IDs.

    One AppleScript call (``persistent ID of every track`` + text item
    delimiters: ~10x faster than a per-track loop on big playlists).
    None means Apple Music couldn't be read — never "no playlists".
    """
    ok, output, error = run_applescript_result(
        _PLAYLIST_DUMP_SCRIPT, timeout=_APPLESCRIPT_TIMEOUT * 4
    )
    if not ok:
        log_event("apple_read_playlists_failed", error=error[:200])
        return None
    return _parse_playlist_dump(output)


def rebuild_playlist_by_pid(playlist_pid: str, apple_ids: list[str]) -> bool:
    """Rewrite a playlist (targeted by persistent ID) to exactly ``apple_ids``.

    Same-name playlists are never confused. See ``rebuild_playlist`` for the
    atomicity guarantees. Returns True only if the final count matches.
    """
    if not _check_apple_id(playlist_pid, "rebuild_playlist"):
        return False
    return _rebuild(_pid_ref(playlist_pid), apple_ids)


def sanitize_playlist_name(name: str) -> str:
    """Replace each control char (newline, tab, separators) with a space.

    Nothing else changes (no trimming, no collapsing): the result must still
    match the real playlist name when the original had no control chars.
    """
    return _CONTROL_CHARS_RE.sub(" ", name or "")


def open_itunes_library() -> object | None:
    """Open the local library via iTunesLibrary.framework (PyObjC).

    Shared loader for the scan, playlist covers and local playlist reads.
    Returns the ITLibrary instance, or None if PyObjC/the framework is
    unavailable or the library can't be opened.
    """
    try:
        import objc  # noqa: PLC0415
    except ImportError:
        return None
    try:
        objc.loadBundle(  # type: ignore[attr-defined]
            "iTunesLibrary", {}, bundle_path=_ITUNES_LIBRARY_BUNDLE
        )
        library_class = objc.lookUpClass("ITLibrary")  # type: ignore[attr-defined]
        return library_class.alloc().initWithAPIVersion_error_("1.1", None)
    except Exception:  # noqa: BLE001
        return None


def is_valid_apple_id(apple_id: object) -> bool:
    """True for a well-formed persistent ID (16 uppercase hex chars)."""
    return isinstance(apple_id, str) and bool(_APPLE_ID_RE.match(apple_id))


def set_artwork(apple_id: str, image_path: str) -> bool:
    """Set artwork on a track in Apple Music from an image file (False on failure)."""
    return set_artwork_batch([apple_id], image_path)


def set_artwork_batch(apple_ids: list[str], image_path: str) -> bool:
    """Set artwork on multiple tracks in a single AppleScript call.

    Returns True only if every requested track got the artwork: an invalid
    apple_id, a missing track or a failed/timed-out call → False.
    Empty input → True (nothing to do).
    """
    valid_ids = _valid_ids(apple_ids, "set_artwork")
    if not valid_ids:
        return not apple_ids
    abs_path = os.path.abspath(image_path)
    fmt = "«class PNG »" if abs_path.endswith(".png") else "«class JPEG»"
    script = (
        'tell application "Music"\n'
        f'    set imgData to (read POSIX file "{_esc(abs_path)}" as {fmt})\n'
        f"    set idsToSet to {_as_list(valid_ids)}\n"
        "    set failedCount to 0\n"
        "    repeat with targetId in idsToSet\n"
        "        try\n"
        "            set t to first track of library playlist 1"
        " whose persistent ID is (targetId as string)\n"
        "            set data of artwork 1 of t to imgData\n"
        "        on error\n"
        "            set failedCount to failedCount + 1\n"
        "        end try\n"
        "    end repeat\n"
        "    return failedCount\n"
        "end tell"
    )
    timeout = _scaled_timeout(len(valid_ids), _ARTWORK_SECONDS_PER_TRACK)
    ok, output, error = run_applescript_result(
        _with_timeout(script, timeout), timeout + _PROCESS_MARGIN
    )
    if not ok or output != "0":
        log_event(
            "apple_artwork_failed", count=len(valid_ids), output=output[:40], error=error[:200]
        )
        return False
    return len(valid_ids) == len(apple_ids)


def apple_ids_exist(apple_ids: list[str]) -> set[str]:
    """Return the subset of ``apple_ids`` that still exist in Apple Music.

    Used by the widget CLI to detect orphaned ``tracks.json`` entries (tracks
    the user deleted from the Apple Music app but that we didn't yet purge
    from our store). A single AppleScript call walks the candidate IDs via
    ``whose persistent ID is …`` which is fast for small lists.

    Empty input returns an empty set without spawning a subprocess.
    """
    _, alive = apple_ids_exist_checked(apple_ids)
    return alive


def apple_ids_exist_checked(apple_ids: list[str]) -> tuple[bool, set[str]]:
    """Same as ``apple_ids_exist`` but reports whether the query itself worked.

    ``apple_ids_exist`` returns an empty set both when Apple Music says "none
    of these exist" and when AppleScript couldn't run at all. Callers that act
    on the absence of a track need to tell those apart, or an unavailable
    Apple Music turns every known track into a missing one.
    """
    valid_ids = _valid_ids(apple_ids, "apple_ids_exist")
    if not valid_ids:
        return True, set()
    # Only error -1728 ("can't get") proves a track is gone; any other error
    # is reported and makes the whole answer unusable.
    script = (
        'tell application "Music"\n'
        f"    set targetIds to {_as_list(valid_ids)}\n"
        '    set output to ""\n'
        "    repeat with tid in targetIds\n"
        "        try\n"
        "            set _t to first track of library playlist 1"
        " whose persistent ID is (tid as string)\n"
        "            set output to output & (tid as string) & linefeed\n"
        "        on error number errNum\n"
        f"            if errNum is not {_TRACK_MISSING_ERROR} then\n"
        '                set output to output & "ERROR:" & errNum & linefeed\n'
        "            end if\n"
        "        end try\n"
        "    end repeat\n"
        "    return output\n"
        "end tell"
    )
    ok, result, _ = run_applescript_result(
        script, timeout=_scaled_timeout(len(valid_ids), _SECONDS_PER_TRACK)
    )
    if not ok:
        return False, set()
    lines = [line.strip() for line in result.split("\n") if line.strip()]
    if any(line.startswith("ERROR:") for line in lines):
        return False, set()
    return True, set(lines)


def set_playlist_artwork(playlist_name: str, image_path: str) -> tuple[bool, str]:
    """Best-effort: set the artwork of a user playlist from an image file.

    Returns ``(ok, error)``. Apple Music's AppleScript surface for playlist
    artwork isn't fully documented and behaviour shifts between macOS
    releases; callers must treat a False return as "playlist exists but
    artwork couldn't be set" rather than a hard error. The playlist itself is
    untouched on failure. ``error`` carries the AppleScript message so a
    failure is diagnosable instead of a silent False.
    """
    if not playlist_name or not image_path:
        return False, "missing_argument"
    abs_path = os.path.abspath(image_path)
    if not os.path.isfile(abs_path):
        return False, "image_not_found"
    fmt = "«class PNG »" if abs_path.endswith(".png") else "«class JPEG»"
    escaped_name = _esc(sanitize_playlist_name(playlist_name))
    script = (
        'tell application "Music"\n'
        f'    set p to user playlist "{escaped_name}"\n'
        f'    set imgData to (read POSIX file "{_esc(abs_path)}" as {fmt})\n'
        "    try\n"
        "        delete artworks of p\n"
        "    end try\n"
        "    tell p\n"
        "        make new artwork at end of artworks"
        " with properties {data:imgData}\n"
        "    end tell\n"
        "end tell"
    )
    ok, _, error = run_applescript_result(script)
    return ok, error


def rebuild_playlist(playlist_name: str, apple_ids: list[str]) -> bool:
    """Rewrite a playlist (by name) to exactly ``apple_ids``, in order.

    Atomic as far as AppleScript allows: the wanted tracks are appended
    first, the original entries removed only once every append worked
    (otherwise the appended ones are rolled back and the playlist is left
    as it was), then the final count is verified. An empty or fully invalid
    list never clears a playlist. Returns True on verified success.
    Prefer ``rebuild_playlist_by_pid`` (same-name playlists).
    """
    return _rebuild(f'user playlist "{_esc(sanitize_playlist_name(playlist_name))}"', apple_ids)


def list_playlists(exclude_folder: str | None = None) -> list[tuple[str, int]]:
    """List user playlists. Returns ``[(name, track_count), ...]`` sorted by name.

    If ``exclude_folder`` is given, playlists whose parent folder bears
    that name are omitted from the result.
    """
    ok, output, _ = run_applescript_result(_PLAYLIST_LIST_SCRIPT)
    if not ok or not output:
        return []

    playlists: list[tuple[str, int]] = []
    for record in output.split(_RECORD_SEP):
        fields = record.split(_FIELD_SEP)
        if len(fields) < 2:
            continue
        try:
            count = int(fields[1].strip())
        except ValueError:
            continue
        parent_name = fields[2] if len(fields) > 2 else ""
        if exclude_folder and parent_name == exclude_folder:
            continue
        playlists.append((fields[0], count))
    return sorted(playlists, key=lambda playlist: playlist[0].lower())


def get_playlist_tracks(playlist_name: str) -> list[str]:
    """Get all track persistent IDs from a playlist (by name), in order."""
    return _read_track_ids(f'user playlist "{_esc(sanitize_playlist_name(playlist_name))}"') or []


def add_to_playlist(playlist_name: str, apple_ids: list[str] | str) -> int | None:
    """Append missing tracks to a playlist, in order. Never removes anything.

    1. Locate the playlist (create it if missing)
    2. Collect the IDs already in it
    3. Append the requested tracks that aren't there yet, in the given order

    Returns the count of NEW tracks (not previously in the playlist), or
    None when Music failed or timed out (logged) — never confused with
    "everything was already there".

    Deliberately append-only: the previous implementation cleared the playlist
    and rebuilt it to enforce list order, which meant an AppleScript failure
    between the delete and the re-add destroyed the user's playlist — and a
    Deezer playlist that happened to share a name with a personal one silently
    took it over. On a first import the playlist is empty, so the resulting
    order is identical; later syncs append instead of reordering.

    Use ``rebuild_playlist`` when a full, ordered rewrite really is intended.
    """
    if isinstance(apple_ids, str):
        apple_ids = [apple_ids]
    clean_name = _esc(sanitize_playlist_name(playlist_name))
    if not clean_name:
        return 0
    return _append_missing(f'user playlist "{clean_name}"', apple_ids, clean_name)


class UserPlaylist(NamedTuple):
    """A plain (non-smart, non-folder) user playlist, addressed by persistent ID."""

    persistent_id: str
    name: str
    parent: str  # name of the enclosing folder, "" at the root
    track_ids: list[str]


def list_user_playlists() -> list[UserPlaylist] | None:
    """Every plain user playlist with its parent folder and track IDs.

    Built on ``read_playlists`` (RS/US-separated dump: a name containing a
    newline can't forge entries). Folders, smart and special playlists are
    skipped. None if Music could not answer — deletion decisions must never
    read a failure as "this track is in no playlist".
    """
    playlists = read_playlists()
    if playlists is None:
        return None
    return [
        UserPlaylist(info.pid, info.name, info.parent, list(info.track_ids)) for info in playlists
    ]


def user_playlist_named_exists(name: str) -> bool | None:
    """True if any user playlist (plain, smart or folder) is named ``name``.

    None if Music could not answer: callers must then refuse to create.
    """
    clean = _sanitize_name(name)
    if not clean:
        return None
    script = (
        'tell application "Music"\n'
        f'    return ((count of (user playlists whose name is "{_esc(clean)}")) > 0) as string\n'
        "end tell"
    )
    ok, output, _ = run_applescript_result(script)
    if not ok:
        return None
    answer = output.strip().lower()
    if answer not in {"true", "false"}:
        return None
    return answer == "true"


def create_user_playlist(name: str) -> str | None:
    """Create a plain playlist at the library root. Returns its persistent ID."""
    clean = _sanitize_name(name)
    if not clean:
        return None
    script = (
        'tell application "Music"\n'
        f'    set p to make new user playlist with properties {{name:"{_esc(clean)}"}}\n'
        "    return persistent ID of p\n"
        "end tell"
    )
    ok, output, _ = run_applescript_result(script)
    playlist_id = output.strip().upper() if ok else ""
    return playlist_id if is_valid_apple_id(playlist_id) else None


def rebuild_playlist_by_id(
    playlist_id: str, apple_ids: list[str], managed_ids: set[str]
) -> int | None:
    """Make plain playlist ``playlist_id`` hold ``apple_ids`` (+ tracks we don't manage).

    Only tracks listed in ``managed_ids`` (ours) are ever removed: a track the
    user added to the playlist by hand stays.

    Targets the playlist by persistent ID only and refuses (None) smart,
    folder or special playlists. Adds the missing tracks first (in the given
    order), then removes the unwanted ones from the playlist (tracks stay in
    the library): a failure halfway never leaves the playlist emptied.
    Invalid IDs are dropped before reaching AppleScript. Returns the track
    count afterwards (the caller compares it), None on failure.
    """
    playlist_id = _upper_id(playlist_id)
    if not _check_apple_id(playlist_id, "rebuild_playlist_by_id"):
        return None
    wanted = _unique_valid_ids(apple_ids, "rebuild_playlist_by_id")
    managed = _unique_valid_ids(sorted(managed_ids), "rebuild_playlist_by_id")
    script = (
        'tell application "Music"\n'
        f"    set p to {_pid_ref(playlist_id)}\n"
        f"    set managedIds to {_as_list(managed)}\n"
        "    if class of p is folder playlist or smart of p is true"
        " or special kind of p is not none then\n"
        '        error "not a plain user playlist"\n'
        "    end if\n"
        f"    set wantedIds to {_as_list(wanted)}\n"
        # An empty playlist raises -1728 here instead of returning {}.
        "    set existingIds to {}\n"
        "    try\n"
        "        set existingIds to persistent ID of every track of p\n"
        "    end try\n"
        "    repeat with targetId in wantedIds\n"
        "        if existingIds does not contain (targetId as string) then\n"
        "            try\n"
        "                duplicate (first track of library playlist 1"
        " whose persistent ID is (targetId as string)) to p\n"
        "            end try\n"
        "        end if\n"
        "    end repeat\n"
        "    repeat with i from (count of tracks of p) to 1 by -1\n"
        "        set t to track i of p\n"
        "        set tid to persistent ID of t\n"
        "        if managedIds contains tid and wantedIds does not contain tid then\n"
        "            delete t\n"
        "        end if\n"
        "    end repeat\n"
        "    return count of tracks of p\n"
        "end tell"
    )
    budget = _scaled_timeout(len(wanted), _ADD_SECONDS_PER_TRACK)
    ok, output, error = run_applescript_result(
        _with_timeout(script, _APPLESCRIPT_TIMEOUT), timeout=budget + _PROCESS_MARGIN
    )
    if not ok:
        log_event("apple_playlist_rebuild_failed", count=len(wanted), error=error[:200])
        return None
    try:
        return int(output.strip())
    except ValueError:
        return None


def track_location(apple_id: str) -> str | None:
    """POSIX path of the file behind track ``apple_id`` (None if unknown)."""
    apple_id = _upper_id(apple_id)
    if not _check_apple_id(apple_id, "track_location"):
        return None
    script = (
        'tell application "Music"\n'
        "    set t to first track of library playlist 1"
        f' whose persistent ID is "{apple_id}"\n'
        "    return POSIX path of (location of t)\n"
        "end tell"
    )
    ok, output, _ = run_applescript_result(script)
    path = output.strip() if ok else ""
    return path or None


def media_folder_path() -> str | None:
    """Apple Music's media folder (iTunesLibrary), None if unknown."""
    library: Any = open_itunes_library()
    if library is None:
        return None
    try:
        location = library.mediaFolderLocation()
        path = str(location.path()) if location is not None else ""
    except Exception:  # noqa: BLE001
        return None
    return path or None


def trash_file(file_path: str, allowed_root: str) -> bool:
    """Move an audio file to the macOS Trash (recoverable). True on success.

    Refused unless it is a regular file located inside ``allowed_root`` (the
    Music media folder), after resolving symlinks. NSFileManager keeps
    Finder's "Put Back" available and needs no Finder automation prompt.
    """
    if not file_path or not allowed_root or not os.path.isfile(file_path):
        return False
    if os.path.islink(file_path):
        return False  # never follow a link out of (or around) the media folder
    real_file = os.path.realpath(file_path)
    real_root = os.path.realpath(allowed_root)
    if os.path.commonpath([real_file, real_root]) != real_root or real_file == real_root:
        return False
    try:
        return _trash_via_file_manager(real_file)
    except Exception:  # noqa: BLE001
        return False


# ── Public helpers ───────────────────────────────────────────────────────────


def run_applescript(script: str) -> str | None:
    """Execute an AppleScript and return stdout. Returns None on error."""
    ok, output, _ = run_applescript_result(script)
    return output if ok else None


def run_applescript_result(
    script: str, timeout: float = _APPLESCRIPT_TIMEOUT
) -> tuple[bool, str, str]:
    """Execute an AppleScript and return ``(ok, stdout, stderr)``.

    ``run_applescript`` throws the error text away, which is why every
    AppleScript failure in the logs came without a cause. Callers that report
    failures to the user should use this variant. ``timeout`` in seconds.
    """
    try:
        result = subprocess.run(
            ["osascript", "-e", script],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return False, "", "osascript timeout"
    except FileNotFoundError:
        return False, "", "osascript not found"
    if result.returncode != 0:
        return False, "", result.stderr.strip()
    return True, result.stdout.strip(), ""


def open_url_over_music(url: str) -> None:
    """Open a URL in Safari, filling the available screen space (dock-aware).

    https only: anything else (file://, javascript:, http) is refused.
    """
    if not isinstance(url, str) or not url.startswith("https://"):
        log_event("open_url_refused", url=str(url)[:200])
        return
    safe_url = _esc(url)
    run_applescript(f'''
        -- Screen dimensions
        tell application "Finder"
            set db to bounds of window of desktop
            set sw to item 3 of db
            set sh to item 4 of db
        end tell

        -- Dock height
        set dockH to 0
        try
            set dh to do shell script "defaults read com.apple.dock autohide 2>/dev/null || echo 0"
            if dh is "0" then
                set ds to (do shell script ¬
                    "defaults read com.apple.dock tilesize 2>/dev/null || echo 48") as integer
                set dockH to ds + 16
            end if
        end try

        set mb to 25
        set safariBounds to {{0, mb, sw, sh - dockH}}

        -- Open URL in Safari (reuse window, no start tab)
        tell application "Safari"
            if (count of windows) > 0 then
                set URL of current tab of front window to "{safe_url}"
            else
                make new document with properties {{URL:"{safe_url}"}}
            end if
            delay 0.5
            if (count of windows) > 0 then
                set bounds of front window to safariBounds
            end if
            activate
        end tell
    ''')


def _esc(value: str) -> str:
    """Escape a string for safe inclusion in AppleScript."""
    return (
        value.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\n", "\\n")
        .replace("\r", "\\r")
        .replace("\0", "")
    )


# ── Private Functions ────────────────────────────────────────────────────────


def _check_apple_id(apple_id: object, operation: str) -> bool:
    """Validate a persistent ID; log and return False when malformed."""
    if is_valid_apple_id(apple_id):
        return True
    log_event("apple_id_refused", operation=operation, apple_id=str(apple_id)[:40])
    return False


def _valid_ids(apple_ids: list[str], operation: str) -> list[str]:
    """Keep well-formed persistent IDs (order and duplicates preserved)."""
    return [apple_id for apple_id in apple_ids if _check_apple_id(apple_id, operation)]


def _as_list(apple_ids: list[str]) -> str:
    """AppleScript list literal of validated IDs (escaped for defense in depth)."""
    return "{" + ", ".join(f'"{_esc(apple_id)}"' for apple_id in apple_ids) + "}"


def _scaled_timeout(count: int, seconds_per_track: float) -> float:
    """AppleScript timeout growing with the number of per-track operations."""
    return _APPLESCRIPT_TIMEOUT + count * seconds_per_track


def _with_timeout(script: str, seconds: float) -> str:
    """Wrap a script so each Apple event may take up to ``seconds`` (not 2 min)."""
    return f"with timeout of {int(seconds)} seconds\n{script}\nend timeout"


def _pid_ref(playlist_pid: str) -> str:
    """AppleScript reference to a user playlist by (validated) persistent ID."""
    return f'(first user playlist whose persistent ID is "{playlist_pid}")'


def _parse_playlist_dump(output: str) -> list[PlaylistInfo]:
    """Parse ``_PLAYLIST_DUMP_SCRIPT`` output (RS records, US fields).

    osascript output is stripped, so trailing empty fields may be missing.
    A name containing a field separator keeps pid first and ids/parent last.
    Records with a malformed pid are dropped, malformed ids skipped.
    """
    playlists: list[PlaylistInfo] = []
    for record in output.split(_RECORD_SEP):
        if not record:
            continue
        fields = record.split(_FIELD_SEP)
        if len(fields) < 2 or not is_valid_apple_id(fields[0]):
            continue
        fields += [""] * (4 - len(fields))
        name = _FIELD_SEP.join(fields[1:-2])
        parent = fields[-2]
        track_ids = [
            track_id.strip("\n")
            for track_id in fields[-1].split(_ID_LIST_SEP)
            if is_valid_apple_id(track_id.strip("\n"))
        ]
        playlists.append(PlaylistInfo(fields[0], name, parent, track_ids))
    return playlists


def _read_track_ids(playlist_ref: str) -> list[str] | None:
    """Ordered track IDs of a playlist reference, one AppleScript call.

    Empty playlist → [] (Music raises -1728 on ``every track`` of an empty
    playlist: caught). None when the playlist couldn't be read at all.
    """
    script = (
        'tell application "Music"\n'
        f"    set p to {playlist_ref}\n"
        '    set idText to ""\n'
        "    try\n"
        "        set trackIds to persistent ID of every track of p\n"
        '        set AppleScript\'s text item delimiters to ","\n'
        "        set idText to trackIds as text\n"
        '        set AppleScript\'s text item delimiters to ""\n'
        "    on error errMsg number errNum\n"
        '        set AppleScript\'s text item delimiters to ""\n'
        "        if errNum is not -1728 then error errMsg number errNum\n"
        "    end try\n"
        "    return idText\n"
        "end tell"
    )
    ok, output, _ = run_applescript_result(script)
    if not ok:
        return None
    if not output:
        return []
    return [
        track_id.strip()
        for track_id in output.split(_ID_LIST_SEP)
        if is_valid_apple_id(track_id.strip())
    ]


def _rebuild(playlist_ref: str, apple_ids: list[str]) -> bool:
    """Rewrite a playlist to ``apple_ids``; only the part after the common prefix.

    1. Read the current IDs (unreadable → nothing touched)
    2. Keep the longest common prefix, append the wanted suffix, then delete
       the old suffix (rolled back if any append or the delete fails)
    3. Timeout / unknown failure → re-read and repair (drop what was
       appended after the untouched originals)
    """
    valid_ids = _valid_ids(apple_ids, "rebuild_playlist")
    if not valid_ids:
        return False
    original = _read_track_ids(playlist_ref)
    if original is None:
        log_event("playlist_rebuild_failed", error="playlist_unreadable")
        return False
    keep = _common_prefix_length(original, valid_ids)
    if keep == len(original) == len(valid_ids):
        return True

    to_add = valid_ids[keep:]
    timeout = _scaled_timeout(len(to_add) + len(original) - keep, _SECONDS_PER_TRACK)
    script = _with_timeout(_rebuild_script(playlist_ref, len(original), keep, to_add), timeout)
    ok, output, error = run_applescript_result(script, timeout=timeout + _PROCESS_MARGIN)
    if ok and output.startswith("OK:"):
        return _count_matches(output[3:], len(valid_ids))
    if ok and output.startswith("ERR:missing:"):
        log_event(
            "playlist_rebuild_missing_tracks",
            reason="not in library playlist 1 or not addable",
            apple_ids=output[len("ERR:missing:") :].split(_ID_LIST_SEP)[:50],
        )
        return False
    log_event("playlist_rebuild_failed", error=(error or output)[:200])
    if not ok:
        return _repair_after_failure(playlist_ref, original, valid_ids)
    return False


def _rebuild_script(playlist_ref: str, original_count: int, keep: int, to_add: list[str]) -> str:
    """AppleScript body for ``_rebuild`` (append suffix, delete old suffix)."""
    return (
        'tell application "Music"\n'
        f"    set p to {playlist_ref}\n"
        "    set originalCount to count of tracks of p\n"
        f'    if originalCount is not {original_count} then return "ERR:changed"\n'
        f"    set idsToAdd to {_as_list(to_add)}\n"
        "    set missingIds to {}\n"
        "    repeat with targetId in idsToAdd\n"
        "        try\n"
        "            set t to first track of library playlist 1"
        " whose persistent ID is (targetId as string)\n"
        "            duplicate t to p\n"
        "        on error\n"
        "            set end of missingIds to (targetId as string)\n"
        "        end try\n"
        "    end repeat\n"
        "    if (count of missingIds) > 0 then\n"
        "        if (count of tracks of p) > originalCount then\n"
        "            delete (tracks (originalCount + 1) thru -1 of p)\n"
        "        end if\n"
        '        set AppleScript\'s text item delimiters to ","\n'
        "        set missingText to missingIds as text\n"
        '        set AppleScript\'s text item delimiters to ""\n'
        '        return "ERR:missing:" & missingText\n'
        "    end if\n"
        f"    if originalCount > {keep} then\n"
        "        try\n"
        f"            delete (tracks {keep + 1} thru originalCount of p)\n"
        "        on error errMsg\n"
        "            if (count of tracks of p) > originalCount then\n"
        "                delete (tracks (originalCount + 1) thru -1 of p)\n"
        "            end if\n"
        '            return "ERR:delete:" & errMsg\n'
        "        end try\n"
        "    end if\n"
        '    return "OK:" & (count of tracks of p)\n'
        "end tell"
    )


def _repair_after_failure(playlist_ref: str, original: list[str], wanted: list[str]) -> bool:
    """After a timeout/unknown failure: detect the state and restore originals.

    Finished anyway → True. Originals intact + extra tracks appended → the
    extras are deleted (head re-checked inside the script). Anything else is
    logged, never guessed at.
    """
    current = _read_track_ids(playlist_ref)
    if current == wanted:
        return True
    if current is None or len(current) <= len(original) or current[: len(original)] != original:
        if current != original:
            log_event("playlist_rebuild_unrepaired", playlist=playlist_ref[:80])
        return False
    # Compared as text: a 1-track range yields text, not a list, and list
    # equality on Music references is unreliable (checked on a real library).
    head_check = (
        '    set AppleScript\'s text item delimiters to ","\n'
        f"    set headText to (persistent ID of tracks 1 thru {len(original)} of p) as text\n"
        '    set AppleScript\'s text item delimiters to ""\n'
        f'    if headText is not "{_ID_LIST_SEP.join(original)}" then return "ERR:changed"\n'
        if original
        else ""
    )
    script = (
        'tell application "Music"\n'
        f"    set p to {playlist_ref}\n"
        f'    if (count of tracks of p) is not {len(current)} then return "ERR:changed"\n'
        + head_check
        + f"    delete (tracks {len(original) + 1} thru -1 of p)\n"
        '    return "REPAIRED"\n'
        "end tell"
    )
    timeout = _scaled_timeout(len(current), _SECONDS_PER_TRACK)
    ok, output, error = run_applescript_result(
        _with_timeout(script, timeout), timeout + _PROCESS_MARGIN
    )
    log_event(
        "playlist_rebuild_repair", ok=ok and output == "REPAIRED", error=(error or output)[:200]
    )
    return False


def _common_prefix_length(first: list[str], second: list[str]) -> int:
    """Number of leading positions where both lists hold the same ID."""
    length = 0
    for left, right in zip(first, second, strict=False):
        if left != right:
            break
        length += 1
    return length


def _count_matches(count_text: str, expected: int) -> bool:
    """Verify the final playlist size reported by AppleScript."""
    try:
        final_count = int(count_text)
    except ValueError:
        return False
    if final_count != expected:
        log_event("playlist_rebuild_count_mismatch", expected=expected, got=final_count)
        return False
    return True


def _append_missing(playlist_ref: str, apple_ids: list[str], create_name: str) -> int | None:
    """Append tracks not already in a playlist (created as ``create_name`` if missing).

    Each Apple event gets the base timeout (a hung Music fails fast); only the
    process budget grows with the number of tracks. None on failure.
    """
    valid_ids = _valid_ids(apple_ids, "add_to_playlist")
    if not valid_ids:
        return 0
    locate = (
        "    try\n"
        f"        set p to {playlist_ref}\n"
        "    on error\n"
        "        set p to make new user playlist with properties "
        f'{{name:"{create_name}"}}\n'
        "    end try\n"
    )
    script = (
        'tell application "Music"\n' + locate + "    set existingIDs to {}\n"
        "    try\n"
        "        set existingIDs to persistent ID of every track of p\n"
        "    end try\n"
        f"    set targetIDs to {_as_list(valid_ids)}\n"
        "    set addedCount to 0\n"
        "    repeat with targetId in targetIDs\n"
        "        if existingIDs does not contain (targetId as string) then\n"
        "            try\n"
        "                set t to first track of library playlist 1"
        " whose persistent ID is (targetId as string)\n"
        "                duplicate t to p\n"
        "                set end of existingIDs to (targetId as string)\n"
        "                set addedCount to addedCount + 1\n"
        "            end try\n"
        "        end if\n"
        "    end repeat\n"
        "    return addedCount\n"
        "end tell"
    )
    budget = _scaled_timeout(len(valid_ids), _ADD_SECONDS_PER_TRACK)
    ok, result, error = run_applescript_result(
        _with_timeout(script, _APPLESCRIPT_TIMEOUT), timeout=budget + _PROCESS_MARGIN
    )
    try:
        added = int(result.strip()) if ok else None
    except ValueError:
        added = None
    if added is None:
        log_event(
            "apple_playlist_add_failed",
            count=len(valid_ids),
            output=result[:40],
            error=error[:200],
        )
    return added


def _scan_with_favorites(
    on_progress: Callable[[int, int], None] | None,
) -> dict[str, LibraryEntry]:
    """Scan via iTunesLibrary, then flag liked tracks (one AppleScript call)."""
    global _LAST_SCAN_FAVORITES  # noqa: PLW0603 — read back by last_scan_favorites()
    library = _scan_itunes_library(on_progress)
    favorites = get_favorited_ids()
    _LAST_SCAN_FAVORITES = favorites
    if favorites:
        for apple_id in favorites & library.keys():
            library[apple_id].loved = True
    return library


def _scan_itunes_library(
    on_progress: Callable[[int, int], None] | None = None,
) -> dict[str, LibraryEntry]:
    """Fast scan using iTunesLibrary.framework (PyObjC)."""
    library: Any = open_itunes_library()
    if library is None:
        raise RuntimeError("Failed to initialize ITLibrary")

    all_items = [item for item in library.allMediaItems() if item.mediaKind() == _MEDIA_KIND_SONG]
    total = len(all_items)
    result: dict[str, LibraryEntry] = {}

    for index, item in enumerate(all_items):
        album_obj = item.album()
        artist_obj = item.artist()
        location = item.location()
        apple_id = format(item.persistentID(), "016X")  # 16-char hex, matches AppleScript

        last_played_date = item.lastPlayedDate()
        added_date = item.addedDate()

        result[apple_id] = LibraryEntry(
            apple_id=apple_id,
            title=str(item.title() or ""),
            artist=str(artist_obj.name()) if artist_obj else "",
            album=str(album_obj.title()) if album_obj else "",
            year=str(item.year()) if item.year() else "",
            genre=str(item.genre() or ""),
            track_number=item.trackNumber() or None,
            total_tracks=album_obj.trackCount() if album_obj else None,
            disk_number=item.albumDiscNumber() or 0,
            album_artist=str(album_obj.albumArtist() or "") if album_obj else "",
            duration=item.totalTime() / 1000.0 if item.totalTime() else 0.0,
            explicit=bool(item.lyricsContentRating()),
            has_artwork=bool(item.hasArtworkAvailable()),
            file_path=str(location.path()) if location else "",
            loved=False,  # set by _scan_with_favorites (ITLib has no such flag)
            play_count=int(item.playCount() or 0),
            skip_count=int(item.skipCount() or 0),
            last_played=str(last_played_date.description()) if last_played_date else "",
            added_date=str(added_date.description()) if added_date else "",
        )

        if on_progress and index % 50 == 0:
            on_progress(index + 1, total)

    if on_progress:
        on_progress(total, total)

    return result


def _trash_via_file_manager(file_path: str) -> bool:
    """``NSFileManager.trashItemAtURL`` — the Finder "Put Back" stays available."""
    import objc  # noqa: PLC0415

    manager = objc.lookUpClass("NSFileManager").defaultManager()  # type: ignore[attr-defined]
    url = objc.lookUpClass("NSURL").fileURLWithPath_(file_path)  # type: ignore[attr-defined]
    result = manager.trashItemAtURL_resultingItemURL_error_(url, None, None)
    # With full Foundation metadata PyObjC returns (ok, url, error); bare BOOL otherwise.
    return bool(result[0]) if isinstance(result, tuple) else bool(result)


def _sanitize_name(name: str) -> str:
    """``sanitize_playlist_name`` + trimmed (names we create ourselves)."""
    return sanitize_playlist_name(name).strip()


def _upper_id(value: object) -> str:
    """Uppercased, stripped persistent ID candidate ("" when not a string)."""
    return value.strip().upper() if isinstance(value, str) else ""


def _unique_valid_ids(apple_ids: list[str], operation: str) -> list[str]:
    """Uppercased, validated, de-duplicated IDs in their original order."""
    return list(dict.fromkeys(_valid_ids([_upper_id(raw) for raw in apple_ids], operation)))


def _is_timeout(error: str) -> bool:
    """True for an osascript kill or an Apple event timeout (-1712)."""
    return "timeout" in (error or "").lower() or "-1712" in (error or "")


def _file_identity(filepath: str) -> tuple[str, str, float]:
    """(title, artist, duration s) of an audio file, as Music will read them."""
    title, artist, duration = "", "", 0.0
    try:
        from mutagen import File as MutagenFile  # noqa: PLC0415, I001  # pyright: ignore[reportPrivateImportUsage]

        audio: Any = MutagenFile(filepath, easy=True)
    except Exception:  # noqa: BLE001 — unreadable file: fall back on its name
        audio = None
    if audio is not None:
        title = str((audio.get("title") or [""])[0])
        artist = str((audio.get("artist") or [""])[0])
        duration = float(getattr(audio.info, "length", 0.0) or 0.0)
    if not title:
        title = os.path.splitext(os.path.basename(filepath))[0]
    return title, artist, duration


def _parse_seconds(text: str) -> float:
    """AppleScript real → float (accepts a decimal comma, FR locale)."""
    try:
        return float(text.strip().replace(",", "."))
    except ValueError:
        return 0.0
