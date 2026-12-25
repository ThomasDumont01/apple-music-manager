"""Tests for options/export.py — playlist export to CSV."""

from pathlib import Path

from music_manager.core.io import load_csv
from music_manager.options.export import export_playlist


def test_export_playlist_writes_csv(tmp_path: Path) -> None:
    """Tracks are exported with all metadata fields."""
    filepath = str(tmp_path / "playlist.csv")
    tracks = [
        {
            "title": "Song 1",
            "artist": "Artist 1",
            "album": "Album 1",
            "genre": "Rock",
            "year": "1975",
            "duration": "354",
            "track_number": "11",
            "disk_number": "1",
            "album_artist": "Artist 1",
            "isrc": "ISRC123",
        },
        {
            "title": "Song 2",
            "artist": "Artist 2",
            "album": "Album 2",
        },
    ]

    count, _path = export_playlist(tracks, filepath)

    assert count == 2
    rows = load_csv(filepath)
    assert len(rows) == 2
    assert rows[0]["title"] == "Song 1"
    assert rows[0]["artist"] == "Artist 1"
    assert rows[1]["title"] == "Song 2"


def test_export_empty_list(tmp_path: Path) -> None:
    """Exporting empty list creates CSV with headers only."""
    filepath = str(tmp_path / "empty.csv")
    count, _path = export_playlist([], filepath)

    assert count == 0
    rows = load_csv(filepath)
    assert len(rows) == 0


def test_export_preserves_special_chars(tmp_path: Path) -> None:
    """Special characters (accents, quotes) survive roundtrip."""
    filepath = str(tmp_path / "special.csv")
    tracks = [{"title": "L'été indien", "artist": "Joe Dassin", "album": 'L"album'}]

    export_playlist(tracks, filepath)
    rows = load_csv(filepath)

    assert rows[0]["title"] == "L'été indien"
    assert rows[0]["artist"] == "Joe Dassin"


# ── Robustness / security ────────────────────────────────────────────────────


def test_export_keeps_every_field(tmp_path: Path) -> None:
    """Regression: save_csv kept title/artist/album/isrc only (genre, year… lost)."""
    import csv  # noqa: PLC0415

    from music_manager.options.export import EXPORT_FIELDS  # noqa: PLC0415

    filepath = str(tmp_path / "full.csv")
    track = {
        "title": "Song",
        "artist": "Art",
        "album": "Al",
        "genre": "Rock",
        "year": "1975",
        "duration": 354,
        "track_number": 0,
        "disk_number": None,
        "album_artist": "Art",
        "isrc": "USRC17607839",
    }
    export_playlist([track], filepath)

    with open(filepath, encoding="utf-8", newline="") as file:
        reader = csv.DictReader(file)
        assert reader.fieldnames == EXPORT_FIELDS
        (row,) = list(reader)
    assert row["genre"] == "Rock"
    assert row["duration"] == "354"
    assert row["track_number"] == "0"  # numeric 0 kept
    assert row["disk_number"] == ""  # None → empty


def test_export_neutralizes_formulas(tmp_path: Path) -> None:
    """Security: a crafted title must not run as a spreadsheet formula."""
    import csv  # noqa: PLC0415

    filepath = str(tmp_path / "evil.csv")
    tracks = [
        {
            "title": '=HYPERLINK("http://x","clic")',
            "artist": "+1+1",
            "album": "@SUM(A1)",
            "genre": "\tTab",
            "year": "\rCR",
            "isrc": "-2",
        },
        {"title": "-M-", "artist": "Ça & là", "album": "Normal = fine"},
    ]
    export_playlist(tracks, filepath)

    with open(filepath, encoding="utf-8", newline="") as file:
        rows = list(csv.DictReader(file))
    assert rows[0]["title"] == '\'=HYPERLINK("http://x","clic")'
    assert rows[0]["artist"] == "'+1+1"
    assert rows[0]["album"] == "'@SUM(A1)"
    assert rows[0]["genre"] == "'\tTab"
    assert rows[0]["year"] == "'\rCR"
    assert rows[0]["isrc"] == "'-2"
    assert rows[1]["title"] == "'-M-"
    assert rows[1]["artist"] == "Ça & là"  # untouched
    assert rows[1]["album"] == "Normal = fine"  # only a LEADING trigger counts


def test_export_never_overwrites(tmp_path: Path) -> None:
    """Security: an existing export (or any file) is never replaced."""
    filepath = tmp_path / "Mix.csv"
    filepath.write_text("precious")
    (tmp_path / "Mix (2).csv").write_text("also precious")

    _count, written = export_playlist(
        [{"title": "New", "artist": "Art", "album": "Al"}], str(filepath)
    )

    assert written == str(tmp_path / "Mix (3).csv")  # the UI shows this path
    assert filepath.read_text() == "precious"
    assert (tmp_path / "Mix (2).csv").read_text() == "also precious"
    rows = load_csv(str(tmp_path / "Mix (3).csv"))
    assert rows[0]["title"] == "New"
    assert [path.name for path in tmp_path.iterdir() if path.name.endswith(".tmp")] == []


def test_export_write_failure_leaves_no_partial_file(tmp_path: Path, monkeypatch) -> None:
    import os  # noqa: PLC0415

    import pytest  # noqa: PLC0415

    def _no_space(_descriptor: int) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(os, "fsync", _no_space)
    with pytest.raises(OSError):
        export_playlist([{"title": "S"}], str(tmp_path / "x.csv"))
    assert list(tmp_path.iterdir()) == []


def test_export_without_hard_links_falls_back_to_exclusive_copy(
    tmp_path: Path, monkeypatch
) -> None:
    """Filesystem refusing os.link (exFAT, network share) → plain exclusive copy."""
    import errno  # noqa: PLC0415
    import os  # noqa: PLC0415

    def _no_links(_source: str, _target: str) -> None:
        raise OSError(errno.ENOTSUP, "Operation not supported")

    monkeypatch.setattr(os, "link", _no_links)
    count, written = export_playlist(
        [{"title": "Été", "artist": "Zaz & Co"}], str(tmp_path / "Mix.csv")
    )

    assert count == 1
    assert written == str(tmp_path / "Mix.csv")
    assert load_csv(written)[0]["title"] == "Été"
    assert sorted(path.name for path in tmp_path.iterdir()) == ["Mix.csv"]  # no .tmp left


def test_export_copy_fallback_never_overwrites(tmp_path: Path, monkeypatch) -> None:
    """Security: name taken between the free-name check and the copy → error, file kept."""
    import errno  # noqa: PLC0415
    import os  # noqa: PLC0415

    import pytest  # noqa: PLC0415

    from music_manager.core import io  # noqa: PLC0415

    target = tmp_path / "Mix.csv"

    def _no_links(_source: str, _target: str) -> None:
        target.write_text("precious")  # someone else wrote it meanwhile
        raise OSError(errno.ENOTSUP, "Operation not supported")

    monkeypatch.setattr(os, "link", _no_links)
    monkeypatch.setattr(io, "_free_path", lambda path: path)
    with pytest.raises(FileExistsError):
        export_playlist([{"title": "New"}], str(target))
    assert target.read_text() == "precious"
    assert sorted(path.name for path in tmp_path.iterdir()) == ["Mix.csv"]
