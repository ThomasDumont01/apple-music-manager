"""Maintenance operations (§14)."""

import os
import shutil
import tempfile

from music_manager.services.tracks import Tracks

# ── Constants ────────────────────────────────────────────────────────────────

_DATA_ITEMS = (".data", ".tmp", "playlists", "raccourcis", "requetes.csv")
_STAGING_PREFIX = ".mm_move_"
_REPLACED_DIR = ".replaced"


# ── Entry point ──────────────────────────────────────────────────────────────


def reset_failed(tracks_store: Tracks) -> int:
    """Reset all failed tracks to pending (status=None). Returns count reset."""
    count = 0
    for apple_id, entry in list(tracks_store.all().items()):
        if entry.get("status") == "failed":
            tracks_store.update(apple_id, {"status": None, "fail_reason": ""})
            count += 1
    if count > 0:
        tracks_store.save()
    return count


class MoveDataError(RuntimeError, OSError):
    """move_data refused or failed — nothing was lost (message says why).

    Also an OSError, so callers that only expect filesystem errors still
    catch it.
    """


class MoveDataConflict(MoveDataError):
    """The destination already holds Music Manager data: ask before overwriting.

    Retry with ``overwrite_confirmed=True`` once the user agreed.
    """


def move_data(old_root: str, new_root: str, overwrite_confirmed: bool) -> bool:
    """Move project data from old_root to new_root. Returns True on success.

    False = nothing to do (no source folder, same folder). Safety order:
    copy into a staging folder inside the destination → verify every file
    (paths + sizes) → put in place → update config → only then delete the
    source. Any failure before the config update leaves the source intact
    and the destination as it was.

    Refused (MoveDataError): destination inside the source; source being
    one of the items the destination would receive (``/x/playlists`` →
    ``/x``). MoveDataConflict: destination already holding Music Manager
    data (``.data``, ``playlists``, …) unless ``overwrite_confirmed`` — the
    replaced items are then deleted only at the very end.
    """
    from music_manager.core.config import save_config  # noqa: PLC0415

    if not os.path.isdir(old_root):
        return False
    real_old = os.path.realpath(old_root)
    real_new = os.path.realpath(new_root)
    if real_old == real_new:
        return False
    if os.path.commonpath([real_old, real_new]) == real_old:
        raise MoveDataError(f"destination {new_root} is inside the data folder {old_root}")

    names = _data_item_names(old_root)
    # e.g. old_root = /x/playlists, new_root = /x: placing "playlists" would
    # replace the source folder itself.
    if any(real_old == os.path.join(real_new, name) for name in {*names, *_DATA_ITEMS}):
        raise MoveDataError(f"data folder {old_root} would be overwritten by its own data")
    conflicts = [name for name in names if os.path.lexists(os.path.join(new_root, name))]
    if conflicts and not overwrite_confirmed:
        raise MoveDataConflict(
            f"destination {new_root} already holds Music Manager data: {', '.join(conflicts)}"
        )

    try:
        os.makedirs(new_root, exist_ok=True)
        staging = tempfile.mkdtemp(prefix=_STAGING_PREFIX, dir=new_root)
    except OSError as exc:
        raise MoveDataError(f"cannot write to {new_root}: {exc}") from exc

    try:
        _copy_and_verify(old_root, staging, names)
        placed = _put_in_place(staging, new_root, names)
    except (OSError, shutil.Error) as exc:
        shutil.rmtree(staging, ignore_errors=True)
        raise MoveDataError(f"copy to {new_root} failed, nothing moved: {exc}") from exc

    try:
        save_config({"data_root": new_root})
    except (OSError, RuntimeError) as exc:
        _undo_placement(staging, new_root, placed)
        shutil.rmtree(staging, ignore_errors=True)
        raise MoveDataError(f"config update failed, data left in {old_root}: {exc}") from exc

    # Data is safe at the destination and the config points there.
    for name in names:
        _remove_path(os.path.join(old_root, name))
    shutil.rmtree(staging, ignore_errors=True)  # holds the confirmed-overwritten items
    return True


def delete_all(data_root: str) -> bool:
    """Delete all Music Manager data (.data/ and config). Returns True if deleted."""
    from music_manager.core.config import CONFIG_DIR  # noqa: PLC0415

    deleted = False
    data_dir = os.path.join(data_root, ".data")
    if os.path.isdir(data_dir):
        shutil.rmtree(data_dir)
        deleted = True
    if os.path.isdir(CONFIG_DIR):
        shutil.rmtree(CONFIG_DIR)
        deleted = True
    return deleted


# ── Private Functions ────────────────────────────────────────────────────────


def _data_item_names(old_root: str) -> list[str]:
    """Known data items present in ``old_root`` + every root-level CSV."""
    names = [name for name in _DATA_ITEMS if os.path.lexists(os.path.join(old_root, name))]
    for name in sorted(os.listdir(old_root)):
        if name.lower().endswith(".csv") and name not in names:
            names.append(name)
    return names


def _copy_and_verify(old_root: str, staging: str, names: list[str]) -> None:
    """Copy each item into ``staging`` and check every file arrived whole."""
    for name in names:
        source = os.path.join(old_root, name)
        target = os.path.join(staging, name)
        if os.path.isdir(source) and not os.path.islink(source):
            shutil.copytree(source, target, symlinks=True)
        else:
            shutil.copy2(source, target, follow_symlinks=False)
        if _tree_signature(source) != _tree_signature(target):
            raise OSError(f"copy of {name} differs from the original")


def _tree_signature(path: str) -> dict[str, int]:
    """{relative path: size} of every file under ``path`` (or of the file)."""
    if not os.path.isdir(path) or os.path.islink(path):
        return {"": os.lstat(path).st_size}
    signature: dict[str, int] = {}
    for folder, _dirs, files in os.walk(path):
        for file_name in files:
            full = os.path.join(folder, file_name)
            signature[os.path.relpath(full, path)] = os.lstat(full).st_size
    return signature


def _put_in_place(staging: str, new_root: str, names: list[str]) -> list[str]:
    """Rename staged items into ``new_root`` (same disk: atomic per item).

    An existing item is first parked in ``staging/.replaced`` (restorable).
    On failure everything already placed is undone before re-raising.
    """
    replaced_dir = os.path.join(staging, _REPLACED_DIR)
    os.makedirs(replaced_dir, exist_ok=True)
    placed: list[str] = []
    try:
        for name in names:
            destination = os.path.join(new_root, name)
            if os.path.lexists(destination):
                os.replace(destination, os.path.join(replaced_dir, name))
            os.replace(os.path.join(staging, name), destination)
            placed.append(name)
    except OSError:
        _undo_placement(staging, new_root, placed)
        raise
    return placed


def _undo_placement(staging: str, new_root: str, placed: list[str]) -> None:
    """Take placed copies back out and restore what they replaced (best effort)."""
    replaced_dir = os.path.join(staging, _REPLACED_DIR)
    for name in placed:
        _remove_path(os.path.join(new_root, name))
    if not os.path.isdir(replaced_dir):
        return
    for name in os.listdir(replaced_dir):
        try:
            os.replace(os.path.join(replaced_dir, name), os.path.join(new_root, name))
        except OSError:
            pass


def _remove_path(path: str) -> None:
    """Delete a file or folder, ignoring absence."""
    try:
        if os.path.isdir(path) and not os.path.islink(path):
            shutil.rmtree(path)
        elif os.path.lexists(path):
            os.remove(path)
    except OSError:
        pass
