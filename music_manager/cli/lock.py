"""File-based locks for CLI ↔ UI coordination.

Exclusivity is kernel-backed (``fcntl.flock`` on a descriptor held for the
process lifetime): concurrent acquirers cannot both win and a crashed
holder's lock is released by the kernel. Each lock file still records the
holder's PID and start time, for display and to honour locks written by
older versions (PID alive *and* same start time — macOS recycles PIDs).

Used by:
- ``ui/app.py`` to advertise that the Textual UI is running (so the widget
  CLI refuses to import in parallel and corrupt tracks.json).
- ``cli/import_cmd.py`` to prevent two widget imports from running at once.
"""

import fcntl
import json
import os
import subprocess
import threading
import time

# ── Constants ────────────────────────────────────────────────────────────────

_PS_TIMEOUT = 5
_ACQUIRE_ATTEMPTS = 5

# path → descriptor holding the flock (kept open for the process lifetime).
_HELD: dict[str, int] = {}
_HELD_GUARD = threading.RLock()


# ── Entry point ──────────────────────────────────────────────────────────────


def acquire_lock(path: str) -> bool:
    """Try to acquire the lock at ``path``.

    Exclusivity comes from ``flock(LOCK_EX|LOCK_NB)`` on a descriptor kept
    open for the life of the process: the kernel arbitrates concurrent
    attempts (no check-then-act race) and releases the lock when the holder
    dies (no PID-reuse window). The JSON payload (PID + start time) stays for
    display and for compatibility with locks written by older versions.

    Returns True if the caller now owns it, False if another holder exists
    (including this very process).
    """
    with _HELD_GUARD:
        if path in _HELD or _legacy_holder_alive(path):
            return False
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        for _attempt in range(_ACQUIRE_ATTEMPTS):
            fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                os.close(fd)
                return False
            # The file may have been unlinked/replaced between open and flock
            # (release or stale sweep): a lock on a dead inode protects nothing.
            if not _same_inode(fd, path):
                os.close(fd)
                continue
            _write_payload(fd)
            _HELD[path] = fd
            return True
        return False


def handover_lock(path: str) -> int | None:
    """Detach the held lock's descriptor so a child process can inherit it.

    The flock belongs to the open file description, shared with any child
    that inherits the descriptor: the lock never goes free between parent
    and worker. The caller passes the fd to the child (``pass_fds``) then
    closes its own copy. Returns None if this process does not hold ``path``.
    """
    with _HELD_GUARD:
        fd = _HELD.pop(path, None)
        if fd is None:
            return None
        os.set_inheritable(fd, True)
        return fd


def adopt_lock(path: str, fd: int) -> bool:
    """Take ownership of a lock descriptor inherited from the parent.

    Verifies the descriptor is the file currently at ``path`` and that it
    holds (or can take) the flock, then records our PID. False otherwise —
    the caller must then refuse to run.
    """
    with _HELD_GUARD:
        if path in _HELD:
            return False
        try:
            if not _same_inode(fd, path):
                return False
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            _write_payload(fd)
        except OSError:
            return False
        _HELD[path] = fd
        return True


def release_lock(path: str) -> None:
    """Release the lock at ``path`` if this process holds it. Never raises."""
    with _HELD_GUARD:
        fd = _HELD.pop(path, None)
        if fd is None:
            return
        try:
            # Unlink while still holding the flock: a waiter that opened the
            # old inode notices the inode change and retries on a fresh file.
            os.remove(path)
        except OSError:
            pass
        try:
            os.close(fd)
        except OSError:
            pass


def is_locked(path: str) -> bool:
    """Return True if a live process holds ``path`` (this one included)."""
    with _HELD_GUARD:
        if path in _HELD:
            return True
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return False
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return True
        fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)
    return _legacy_holder_alive(path)


def lock_owner_pid(path: str) -> int | None:
    """Return the PID stored in ``path`` (alive or not), or None if absent."""
    return _read_pid(path)


def clear_stale_lock(path: str) -> bool:
    """Delete ``path`` if no live process holds it. Returns True if removed.

    The file is unlinked while we hold its flock, so a concurrent acquirer
    can never end up "owning" the deleted inode.
    """
    if not os.path.isfile(path) or is_locked(path):
        return False
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return False
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return False
        if not _same_inode(fd, path):
            return False
        try:
            os.remove(path)
        except OSError:
            return False
        return True
    finally:
        os.close(fd)


# ── Private Functions ────────────────────────────────────────────────────────


def _write_payload(fd: int) -> None:
    """Record holder PID + when it took the lock (``flock`` marks a kernel lock).

    No ``ps`` call here: flock-era records are never compared against the
    process start time (the kernel lock is authoritative), so the timestamp
    is for display only.
    """
    payload = json.dumps(
        {"pid": os.getpid(), "started_at": time.strftime("%a %b %d %H:%M:%S %Y"), "flock": True}
    )
    os.ftruncate(fd, 0)
    os.pwrite(fd, payload.encode("utf-8"), 0)


def _same_inode(fd: int, path: str) -> bool:
    """True if ``fd`` still refers to the file currently at ``path``."""
    try:
        return os.fstat(fd).st_ino == os.stat(path).st_ino
    except OSError:
        return False


def _legacy_holder_alive(path: str) -> bool:
    """Lock written by a pre-flock version: honour it while its PID lives.

    A PID recorded with a start time must still match it (recycled PIDs).
    Our own PID never counts here: if we held it, ``_HELD`` would say so.
    """
    record = _read_record(path)
    if record is None or record.get("flock"):
        return False  # flock-era record: the kernel lock is the only truth
    pid = record.get("pid")
    if not isinstance(pid, int) or not _pid_alive(pid):
        return False
    recorded_start = record.get("started_at")
    if not recorded_start:
        return True
    current_start = _process_start_time(pid)
    if not current_start:
        return True
    return current_start == recorded_start


def _read_record(path: str) -> dict | None:
    """Return the lock payload, or None if absent/unreadable.

    Accepts the legacy format (a bare PID as text) so an upgrade doesn't
    invalidate a lock held by a running instance.
    """
    try:
        with open(path, encoding="utf-8") as file:
            content = file.read().strip()
    except (OSError, FileNotFoundError):
        return None
    if not content:
        return None
    try:
        data = json.loads(content)
    except json.JSONDecodeError:
        data = None
    if isinstance(data, dict):
        return data
    # Legacy format: the file held a bare PID. Note that `json.loads` parses
    # that into an int rather than failing, so both paths must be handled.
    try:
        return {"pid": int(content), "started_at": ""}
    except ValueError:
        return None


def _read_pid(path: str) -> int | None:
    """Return the PID stored in the lock file, or None on any failure."""
    record = _read_record(path)
    if record is None:
        return None
    pid = record.get("pid")
    return pid if isinstance(pid, int) else None


def _pid_alive(pid: int) -> bool:
    """Check if ``pid`` corresponds to a running process on this machine."""
    if pid <= 0:
        return False
    try:
        # Signal 0 doesn't send anything — it just probes for existence.
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        # Process exists but belongs to another user — still "alive".
        return True
    return True


def _process_start_time(pid: int) -> str:
    """Return the start time of ``pid`` as reported by ps ("" if unknown)."""
    if pid <= 0:
        return ""
    try:
        result = subprocess.run(
            ["ps", "-p", str(pid), "-o", "lstart="],
            capture_output=True,
            text=True,
            timeout=_PS_TIMEOUT,
            check=False,
        )
    except (subprocess.SubprocessError, OSError, ValueError, TypeError):
        return ""  # best-effort: display/compat only, never blocks locking
    if result.returncode != 0:
        return ""
    return result.stdout.strip()
