"""`music-manager install-widget` — ship the Übersicht widget to its folder."""

from pathlib import Path
from unittest.mock import patch

from music_manager.cli import install_widget

_PATCH = "music_manager.cli.install_widget"


def test_bundled_widget_ships_with_the_package() -> None:
    """The JSX must be inside the package, or the wheel won't carry it."""
    source = install_widget.bundled_widget_path()
    assert source.is_file()
    assert source.read_text(encoding="utf-8").startswith("// music-manager.jsx")


def test_installs_into_the_ubersicht_folder(tmp_path: Path) -> None:
    """Copies the widget next to the other Übersicht widgets."""
    widgets = tmp_path / "widgets"
    widgets.mkdir()
    with patch(f"{_PATCH}._widget_dir", return_value=str(widgets)):
        assert install_widget.main([]) == 0

    installed = widgets / "music-manager.jsx"
    assert installed.is_file()
    assert installed.read_text(encoding="utf-8") == (
        install_widget.bundled_widget_path().read_text(encoding="utf-8")
    )


def test_missing_ubersicht_folder_is_not_an_error_crash(tmp_path: Path) -> None:
    """Übersicht not installed → clear failure, no traceback."""
    with patch(f"{_PATCH}._widget_dir", return_value=str(tmp_path / "nope")):
        assert install_widget.main([]) == 1


def test_existing_different_widget_is_backed_up(tmp_path: Path) -> None:
    """Never silently discard a widget the user edited by hand."""
    widgets = tmp_path / "widgets"
    widgets.mkdir()
    target = widgets / "music-manager.jsx"
    target.write_text("// mes modifs perso\n", encoding="utf-8")

    with patch(f"{_PATCH}._widget_dir", return_value=str(widgets)):
        assert install_widget.main([]) == 0

    (backup,) = widgets.glob("music-manager.jsx.*.bak")
    assert backup.read_text(encoding="utf-8") == "// mes modifs perso\n"
    assert target.read_text(encoding="utf-8").startswith("// music-manager.jsx")


def test_reinstalling_the_same_content_writes_no_backup(tmp_path: Path) -> None:
    """An unchanged reinstall must not litter the folder with .bak files."""
    widgets = tmp_path / "widgets"
    widgets.mkdir()
    (widgets / "music-manager.jsx").write_text(
        install_widget.bundled_widget_path().read_text(encoding="utf-8"), encoding="utf-8"
    )

    with patch(f"{_PATCH}._widget_dir", return_value=str(widgets)):
        assert install_widget.main([]) == 0

    assert list(widgets.glob("*.bak")) == []


def test_backups_are_timestamped_and_capped(tmp_path: Path) -> None:
    """Each reinstall over a hand-edited widget keeps a backup; only 5 survive."""
    import os  # noqa: PLC0415

    widgets = tmp_path / "widgets"
    widgets.mkdir()
    target = widgets / "music-manager.jsx"
    for index in range(7):
        old = widgets / f"music-manager.jsx.2020010{index}-000000.bak"
        old.write_text(f"old {index}", encoding="utf-8")
        os.utime(old, (1_600_000_000 + index, 1_600_000_000 + index))
    target.write_text("// edited\n", encoding="utf-8")
    os.utime(target, (1_500_000_000, 1_500_000_000))  # edited long ago: still kept

    with patch(f"{_PATCH}._widget_dir", return_value=str(widgets)):
        assert install_widget.main([]) == 0

    backups = sorted(widgets.glob("music-manager.jsx.*.bak"))
    assert len(backups) == 5
    contents = {path.read_text(encoding="utf-8") for path in backups}
    assert "// edited\n" in contents  # the newest backup survives
    assert "old 0" not in contents and "old 1" not in contents and "old 2" not in contents
    assert [path.name for path in widgets.iterdir() if path.suffix == ".tmp"] == []


def test_symlinked_widget_is_refused(tmp_path: Path) -> None:
    """Security: never write through a symlink (it could point at any file)."""
    widgets = tmp_path / "widgets"
    widgets.mkdir()
    victim = tmp_path / "victim.txt"
    victim.write_text("do not touch", encoding="utf-8")
    (widgets / "music-manager.jsx").symlink_to(victim)

    with patch(f"{_PATCH}._widget_dir", return_value=str(widgets)):
        assert install_widget.main([]) == 1

    assert victim.read_text(encoding="utf-8") == "do not touch"
    assert (widgets / "music-manager.jsx").is_symlink()
    assert list(widgets.glob("*.bak")) == []
