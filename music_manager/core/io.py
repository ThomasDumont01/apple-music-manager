"""Atomic JSON read/write for persistent data files."""

import csv
import json
import os
import shutil
import sys
import tempfile
import threading
import time
from collections.abc import Mapping, Sequence
from typing import Any

# ── Constants ──────────────────────────────────────────────────────────────

# Atomic writes share a fixed "<path>.tmp" so load_json() can recover from
# it after a crash. That shared name also means two threads writing the
# same file would fight over one temp file, and the loser's os.replace()
# would die on FileNotFoundError. Serialize writers instead of renaming the
# temp file, which would break the recovery contract.
_WRITE_LOCK = threading.RLock()

_DECODE_ERRORS = (json.JSONDecodeError, UnicodeDecodeError)
_CORRUPT_RETRY_DELAY = 0.1  # seconds before re-reading a file that looked corrupt

_CSV_BASE = ["title", "artist", "album"]
# A spreadsheet runs a cell starting with one of these as a formula.
_FORMULA_TRIGGERS = ("=", "+", "-", "@", "\t", "\r")
_MAX_EXPORT_SUFFIX = 1000
_CSV_EXTRA = ["isrc"]

# Exportify (and Excel) write UTF-8 with a BOM. Reading those as plain "utf-8"
# leaves "﻿" glued to the first header, so "Track Name" never matches and
# every row is dropped — the whole playlist silently imports as empty.
_CSV_ENCODING = "utf-8-sig"

# Where the untouched original is kept when an Exportify CSV is converted in
# place. Hidden so it never shows up in the playlist listings.
_ORIGINALS_DIRNAME = ".originals"

_EXPORTIFY_COLS = {
    "title": ("Track Name", "Nom du titre"),
    "artist": ("Artist Name(s)", "Nom(s) de l'artiste"),
    "album": ("Album Name", "Nom de l'album"),
    "isrc": ("ISRC",),
}
_STANDARD_COLS = {"title": "title", "artist": "artist", "album": "album", "isrc": "isrc"}


# ── Entry point ──────────────────────────────────────────────────────────────


def load_json(path: str) -> dict[str, Any]:
    """Load a JSON file as dict. Returns empty dict if missing.

    Invalid JSON is re-read once after ``_CORRUPT_RETRY_DELAY`` (another
    process may be mid-write). Still invalid → recovery from the .tmp backup
    (only if it parses completely); otherwise {} is returned. Either way the
    corrupt file is first COPIED to ``<path>.corrupt-<timestamp>`` for manual
    rescue and a warning is printed to stderr.

    Raises RuntimeError when the file exists but can't be read (permissions,
    I/O error): returning {} would let the next save erase the real data.
    """
    if not os.path.isfile(path):
        return {}
    try:
        return _read_json_dict(path)
    except _DECODE_ERRORS:
        pass
    except OSError as exc:
        raise RuntimeError(f"Cannot read {path}: {exc}") from exc

    time.sleep(_CORRUPT_RETRY_DELAY)
    try:
        return _read_json_dict(path)
    except _DECODE_ERRORS as exc:
        decode_error: Exception = exc
    except OSError as exc:
        raise RuntimeError(f"Cannot read {path}: {exc}") from exc

    quarantine = _quarantine_copy(path)
    tmp_path = path + ".tmp"
    if os.path.isfile(tmp_path):
        try:
            data = _read_json_dict(tmp_path)
            os.replace(tmp_path, path)
            print(  # stderr on data loss — allowed by CLAUDE.md
                f"WARNING: corrupt JSON at {path}: restored from backup, kept as {quarantine}.",
                file=sys.stderr,
            )
            return data
        except (*_DECODE_ERRORS, OSError):
            pass
    print(  # stderr on data loss — allowed by CLAUDE.md
        f"WARNING: corrupt JSON at {path}: {decode_error}. Kept as {quarantine}.",
        file=sys.stderr,
    )
    return {}


def load_json_readonly(path: str) -> dict[str, Any]:
    """Load a JSON dict for read-only callers (widget CLI): never touches files.

    Missing, unreadable, corrupt or non-dict → {}. No retry, no recovery,
    no quarantine: repairing the store is the app's job, not a reader's.
    """
    try:
        with open(path, encoding="utf-8") as file:
            data = json.load(file)
    except (*_DECODE_ERRORS, OSError):
        return {}
    return data if isinstance(data, dict) else {}


def save_json(path: str, data: Mapping[str, object]) -> None:
    """Write dict to JSON atomically and durably. Thread-safe.

    tmp file → flush + fsync → os.replace → fsync of the directory. A failed
    dump (full disk…) removes the partial tmp and re-raises: the existing
    file is left byte-identical.
    """
    with _WRITE_LOCK:
        directory = os.path.dirname(path)
        os.makedirs(directory, exist_ok=True)
        tmp_path = path + ".tmp"
        try:
            with open(tmp_path, "w", encoding="utf-8") as file:
                json.dump(data, file, ensure_ascii=False, indent=2)
                file.flush()
                os.fsync(file.fileno())
        except BaseException:
            _remove_quietly(tmp_path)
            raise
        os.replace(tmp_path, path)
        _fsync_directory(directory)


def load_csv(path: str) -> list[dict[str, str]]:
    """Load a CSV file. Required columns: title, artist. Album and isrc optional.

    Returns a list of dicts with keys: title, artist, album, isrc.
    Rows missing title or artist are skipped.
    """
    try:
        with open(path, encoding=_CSV_ENCODING) as file:
            return _extract_rows(csv.DictReader(file), dict(_STANDARD_COLS))
    except (FileNotFoundError, UnicodeDecodeError, csv.Error):
        return []


def save_csv(path: str, rows: list[dict[str, str]]) -> None:
    """Write rows to CSV atomically. Auto-detects extra columns from data."""
    extra = [col for col in _CSV_EXTRA if any(col in row for row in rows)]
    fieldnames = _CSV_BASE + extra

    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp_path = path + ".tmp"
    try:
        with open(tmp_path, "w", encoding="utf-8", newline="") as file:
            writer = csv.DictWriter(file, fieldnames=fieldnames, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(rows)
            file.flush()
            os.fsync(file.fileno())
    except BaseException:
        _remove_quietly(tmp_path)
        raise
    os.replace(tmp_path, path)


def export_csv(path: str, rows: list[dict], fieldnames: list[str]) -> str:
    """Write an export CSV for spreadsheets; returns the path actually written.

    Never overwrites: an existing ``name.csv`` becomes ``name (2).csv``,
    ``name (3).csv``… Cells starting with a formula trigger (= + - @ tab CR)
    get a leading ``'`` so Excel/Numbers show them as text instead of
    running them (CSV injection). Every column in ``fieldnames`` is kept.
    """
    folder = os.path.dirname(path)
    if folder:
        os.makedirs(folder, exist_ok=True)
    target = _free_path(path)
    descriptor, tmp_path = tempfile.mkstemp(dir=folder or ".", suffix=".csv.tmp")
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="") as file:
            writer = csv.DictWriter(file, fieldnames=fieldnames, extrasaction="ignore")
            writer.writeheader()
            for row in rows:
                writer.writerow({key: _neutralize_formula(value) for key, value in row.items()})
            file.flush()
            os.fsync(file.fileno())
        # link() fails if the name was taken meanwhile: never replace a file.
        try:
            os.link(tmp_path, target)
        except FileExistsError:
            raise
        except OSError:
            # No hard links here (exFAT, some network shares): exclusive copy.
            _copy_exclusive(tmp_path, target)
    finally:
        _remove_quietly(tmp_path)
    return target


def read_csv_flexible(path: str) -> list[dict[str, str]]:
    """Read a CSV in either Exportify or standard format. Does not modify the file.

    Detects Exportify column names (``Track Name``, ``Artist Name(s)``, etc.)
    or falls back to standard names (``title``, ``artist``, ``album``,
    ``isrc``). Returns rows in the standard shape so callers don't have to
    care which format they have.
    """
    try:
        with open(path, encoding=_CSV_ENCODING) as file:
            reader = csv.DictReader(file)
            fieldnames = reader.fieldnames or []
            col_map = _exportify_columns(fieldnames)
            for key, default_col in _STANDARD_COLS.items():
                if not col_map.get(key):
                    col_map[key] = default_col if default_col in fieldnames else None
            return _extract_rows(reader, col_map)
    except (OSError, UnicodeDecodeError, csv.Error):
        return []


def convert_exportify(path: str) -> bool:
    """Detect and convert an Exportify/Spotify CSV to standard format.

    The original is copied into a hidden ``.originals/`` folder next to it
    first: the conversion keeps only title/artist/album/isrc, so it used to
    destroy every other Exportify column (added date, duration, popularity…)
    of a file the user had produced by hand.

    Returns True if a conversion was performed.
    """
    try:
        with open(path, encoding=_CSV_ENCODING) as file:
            reader = csv.DictReader(file)
            col_map = _exportify_columns(reader.fieldnames or [])
            if not col_map["title"] or not col_map["artist"]:
                return False
            tracks = _extract_rows(reader, col_map)
    except (OSError, UnicodeDecodeError, csv.Error):
        return False

    _backup_original(path)
    save_csv(path, tracks)
    return True


# ── Private Functions ────────────────────────────────────────────────────────


def _exportify_columns(fieldnames: Sequence[str]) -> dict[str, str | None]:
    """Map standard keys to the Exportify column present (None if absent)."""
    return {
        key: next((col for col in candidates if col in fieldnames), None)
        for key, candidates in _EXPORTIFY_COLS.items()
    }


def _extract_rows(reader: csv.DictReader, col_map: Mapping[str, str | None]) -> list[dict]:
    """Rows in standard shape; rows without title or artist are skipped."""
    rows: list[dict] = []
    for row in reader:
        title = (row.get(col_map.get("title") or "") or "").strip()
        artist = (row.get(col_map.get("artist") or "") or "").strip()
        if not title or not artist:
            continue
        entry: dict = {
            "title": title,
            "artist": artist,
            "album": (row.get(col_map.get("album") or "") or "").strip(),
        }
        isrc = (row.get(col_map.get("isrc") or "") or "").strip()
        if isrc:
            entry["isrc"] = isrc
        rows.append(entry)
    return rows


def _read_json_dict(path: str) -> dict[str, Any]:
    """Parse a JSON file; a non-dict top level counts as empty."""
    with open(path, encoding="utf-8") as file:
        data = json.load(file)
    return data if isinstance(data, dict) else {}


def _quarantine_copy(path: str) -> str:
    """Copy a corrupt file aside (the original is never moved). Returns its path."""
    quarantine = f"{path}.corrupt-{time.strftime('%Y%m%d-%H%M%S')}"
    try:
        shutil.copy2(path, quarantine)
    except OSError:
        return "(could not copy aside)"
    return quarantine


def _copy_exclusive(source: str, target: str) -> None:
    """Copy ``source`` to a new file ``target`` (O_EXCL: never replaces one).

    A partial copy (disk full…) is removed before re-raising.
    """
    descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
    try:
        with os.fdopen(descriptor, "wb") as out_file, open(source, "rb") as in_file:
            shutil.copyfileobj(in_file, out_file)
            out_file.flush()
            os.fsync(out_file.fileno())
    except OSError:
        _remove_quietly(target)
        raise


def _remove_quietly(path: str) -> None:
    """Delete a file, ignoring errors (temp cleanup)."""
    try:
        os.remove(path)
    except OSError:
        pass


def _fsync_directory(directory: str) -> None:
    """fsync a directory so a rename survives power loss (best-effort)."""
    try:
        directory_fd = os.open(directory, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(directory_fd)
    except OSError:
        pass
    finally:
        os.close(directory_fd)


def _backup_original(path: str) -> None:
    """Keep an untouched copy of ``path`` before rewriting it. Best-effort."""
    try:
        originals = os.path.join(os.path.dirname(path), _ORIGINALS_DIRNAME)
        os.makedirs(originals, exist_ok=True)
        target = os.path.join(originals, os.path.basename(path))
        if not os.path.exists(target):
            shutil.copy2(path, target)
    except OSError:
        pass


def _neutralize_formula(value: object) -> object:
    """Prefix ``'`` to a text cell a spreadsheet would run as a formula."""
    if isinstance(value, str) and value.startswith(_FORMULA_TRIGGERS):
        return f"'{value}"
    return value


def _free_path(path: str) -> str:
    """``path`` if unused, else the first free ``stem (N)ext``."""
    if not os.path.lexists(path):
        return path
    stem, extension = os.path.splitext(path)
    for number in range(2, _MAX_EXPORT_SUFFIX):
        candidate = f"{stem} ({number}){extension}"
        if not os.path.lexists(candidate):
            return candidate
    raise RuntimeError(f"no free file name for {path}")
