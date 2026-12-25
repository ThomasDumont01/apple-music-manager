"""`python -m music_manager install-widget` — install the Übersicht widget.

The widget JSX ships inside the package so it always matches the installed
app version. This copies it next to the user's other Übersicht widgets,
which is also where the cover cache lives (WebKit refuses `file://` URLs
pointing outside the widget's own folder).
"""

import argparse
import os
import shutil
import sys
import tempfile
from datetime import datetime
from pathlib import Path

from music_manager.cli.home import _widget_covers_dir

# ── Constants ────────────────────────────────────────────────────────────────

_WIDGET_FILENAME = "music-manager.jsx"
_BACKUP_SUFFIX = ".bak"  # Übersicht only loads *.jsx: backups stay inert
_BACKUPS_KEPT = 5


# ── Entry point ──────────────────────────────────────────────────────────────


def main(args: list[str]) -> int:
    """Copy the bundled widget into the Übersicht widgets folder."""
    parser = argparse.ArgumentParser(prog="music_manager install-widget")
    parser.parse_args(args)

    source = bundled_widget_path()
    if not source.is_file():
        print(f"✗  Widget introuvable dans le paquet : {source}", file=sys.stderr)
        return 1

    widgets_dir = _widget_dir()
    if not os.path.isdir(widgets_dir):
        print(
            "✗  Dossier de widgets Übersicht introuvable.\n"
            "   Installe Übersicht (https://tracesof.net/uebersicht/), lance-le une "
            "fois, puis relance cette commande.",
            file=sys.stderr,
        )
        return 1

    target = Path(widgets_dir) / _WIDGET_FILENAME
    if target.is_symlink():
        # Writing would follow the link and overwrite whatever it points to.
        print(f"✗  {target} est un lien symbolique : installation refusée.", file=sys.stderr)
        return 1
    new_content = source.read_text(encoding="utf-8")

    # Never discard a widget the user edited by hand — but don't litter the
    # folder with backups when the content is already identical.
    if target.is_file():
        current = target.read_text(encoding="utf-8", errors="replace")
        if current == new_content:
            print(f"✓  Widget déjà à jour : {target}")
            return 0
        backup = _backup(target)
        print(f"·  Version précédente sauvegardée : {backup}")

    _write_atomically(target, new_content)
    print(f"✓  Widget installé : {target}")
    print("   Übersicht le charge automatiquement (sinon : menu Übersicht → Refresh).")
    return 0


def bundled_widget_path() -> Path:
    """Path to the JSX shipped inside the package."""
    return Path(__file__).resolve().parent.parent / "widget" / _WIDGET_FILENAME


# ── Private Functions ────────────────────────────────────────────────────────


def _widget_dir() -> str:
    """Übersicht's widgets folder — the parent of the cover cache."""
    return os.path.dirname(_widget_covers_dir())


def _backup(target: Path) -> Path:
    """Timestamped copy of ``target``; only the newest _BACKUPS_KEPT are kept."""
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup = target.with_name(f"{target.name}.{stamp}{_BACKUP_SUFFIX}")
    counter = 2
    while backup.exists():
        backup = target.with_name(f"{target.name}.{stamp}-{counter}{_BACKUP_SUFFIX}")
        counter += 1
    shutil.copyfile(target, backup)  # fresh mtime: the newest backup is never pruned
    backups = sorted(
        (
            path
            for path in target.parent.glob(f"{target.name}.*{_BACKUP_SUFFIX}")
            if not path.is_symlink()
        ),
        key=lambda path: (path.stat().st_mtime, path.name),
    )
    for old_backup in backups[:-_BACKUPS_KEPT]:
        old_backup.unlink(missing_ok=True)
    return backup


def _write_atomically(target: Path, content: str) -> None:
    """Write through a temp file + rename: never a half-written widget."""
    descriptor, tmp_path = tempfile.mkstemp(dir=target.parent, suffix=".tmp")
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as file:
            file.write(content)
        os.replace(tmp_path, target)
    except BaseException:
        Path(tmp_path).unlink(missing_ok=True)
        raise
