"""Tests for music_manager.cli.exportify_process_csv (drop-zone handler)."""

import json

import pytest

from music_manager.cli import exportify_process_csv


def _stub_deezer(found: dict[str, dict] | None = None):
    """Return a deezer_get_checked stub: /track/isrc:XXX → (status, found dict)."""
    found = found or {}

    def fake(endpoint: str) -> tuple[str, dict | None]:
        prefix = "/track/isrc:"
        if not endpoint.startswith(prefix):
            return "not_found", None
        data = found.get(endpoint[len(prefix) :])
        return ("ok" if data else "not_found"), data

    return fake


def _dz_track(
    title: str = "Bad Guy",
    artist: str = "Billie",
    cover: str = "https://e/c.jpg",
    preview: str = "https://e/p.mp3",
) -> dict:
    return {
        "title": title,
        "artist": {"name": artist},
        "album": {"cover_medium": cover},
        "preview": preview,
    }


def test_processes_standard_csv(
    tmp_path, capsys: pytest.CaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    csv = tmp_path / "Workout.csv"
    csv.write_text(
        "title,artist,album,isrc\n"
        "Bad Guy,Billie,When We All,USX111111111\n"
        "Other,Else,Album,USX222222222\n"
    )
    monkeypatch.setattr(exportify_process_csv, "load_config", lambda: {"data_root": ""})
    monkeypatch.setattr(
        exportify_process_csv,
        "deezer_get_checked",
        _stub_deezer(
            {
                "USX111111111": _dz_track(cover="https://c1.jpg", preview="https://p1.mp3"),
                "USX222222222": _dz_track(cover="https://c2.jpg", preview="https://p2.mp3"),
            }
        ),
    )
    monkeypatch.setattr(exportify_process_csv, "apple_ids_exist", lambda _ids: set())
    exit_code = exportify_process_csv.main([str(csv)])
    assert exit_code == 0
    out = json.loads(capsys.readouterr().out)
    assert out["name"] == "Workout"
    assert len(out["tracks"]) == 2
    assert out["tracks"][0]["isrc"] == "USX111111111"
    assert out["tracks"][0]["cover_url"] == "https://c1.jpg"
    assert out["tracks"][0]["preview_url"] == "https://p1.mp3"
    assert out["tracks"][0]["in_library"] is False
    assert out["tracks"][0]["apple_id"] == ""
    assert out["skipped_no_isrc"] == 0
    assert out["skipped_not_on_deezer"] == 0


def test_processes_exportify_csv_without_modifying(
    tmp_path, capsys: pytest.CaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    csv = tmp_path / "Liked.csv"
    original = (
        "Track Name,Artist Name(s),Album Name,ISRC\n"
        "Bad Guy,Billie Eilish,When We All,USX111111111\n"
    )
    csv.write_text(original)
    monkeypatch.setattr(exportify_process_csv, "load_config", lambda: {"data_root": ""})
    monkeypatch.setattr(
        exportify_process_csv,
        "deezer_get_checked",
        _stub_deezer({"USX111111111": _dz_track()}),
    )
    monkeypatch.setattr(exportify_process_csv, "apple_ids_exist", lambda _ids: set())
    exportify_process_csv.main([str(csv)])
    # The source file MUST NOT be modified.
    assert csv.read_text() == original
    out = json.loads(capsys.readouterr().out)
    assert len(out["tracks"]) == 1
    assert out["tracks"][0]["title"] == "Bad Guy"


def test_skips_tracks_without_isrc(
    tmp_path, capsys: pytest.CaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    csv = tmp_path / "Mixed.csv"
    csv.write_text("title,artist,album,isrc\nA,B,C,USX111111111\nD,E,F,\nG,H,I,USX222222222\n")
    monkeypatch.setattr(exportify_process_csv, "load_config", lambda: {"data_root": ""})
    monkeypatch.setattr(
        exportify_process_csv,
        "deezer_get_checked",
        _stub_deezer({"USX111111111": _dz_track(), "USX222222222": _dz_track()}),
    )
    monkeypatch.setattr(exportify_process_csv, "apple_ids_exist", lambda _ids: set())
    exportify_process_csv.main([str(csv)])
    out = json.loads(capsys.readouterr().out)
    assert len(out["tracks"]) == 2
    assert out["skipped_no_isrc"] == 1
    assert out["skipped_not_on_deezer"] == 0


def test_counts_not_on_deezer(
    tmp_path, capsys: pytest.CaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    csv = tmp_path / "Mix.csv"
    csv.write_text("title,artist,album,isrc\nA,B,C,USX111111111\nD,E,F,USX999999999\n")
    monkeypatch.setattr(exportify_process_csv, "load_config", lambda: {"data_root": ""})
    # Only USX111111111 is in Deezer; USX999999999 returns None.
    monkeypatch.setattr(
        exportify_process_csv,
        "deezer_get_checked",
        _stub_deezer({"USX111111111": _dz_track()}),
    )
    monkeypatch.setattr(exportify_process_csv, "apple_ids_exist", lambda _ids: set())
    exportify_process_csv.main([str(csv)])
    out = json.loads(capsys.readouterr().out)
    assert len(out["tracks"]) == 1
    assert out["tracks"][0]["isrc"] == "USX111111111"
    assert out["skipped_not_on_deezer"] == 1


def test_deduplicates_isrcs(
    tmp_path, capsys: pytest.CaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    csv = tmp_path / "Dups.csv"
    csv.write_text(
        "title,artist,album,isrc\nA,B,C,usx111111111\nA,B,C,USX111111111\nD,E,F,USX222222222\n"
    )
    monkeypatch.setattr(exportify_process_csv, "load_config", lambda: {"data_root": ""})
    monkeypatch.setattr(
        exportify_process_csv,
        "deezer_get_checked",
        _stub_deezer({"USX111111111": _dz_track(), "USX222222222": _dz_track()}),
    )
    monkeypatch.setattr(exportify_process_csv, "apple_ids_exist", lambda _ids: set())
    exportify_process_csv.main([str(csv)])
    out = json.loads(capsys.readouterr().out)
    isrcs = [t["isrc"] for t in out["tracks"]]
    assert isrcs == ["USX111111111", "USX222222222"]


def test_enriches_in_library(
    tmp_path, capsys: pytest.CaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_root = tmp_path / "music"
    (data_root / ".data").mkdir(parents=True)
    (data_root / ".data" / "tracks.json").write_text(
        '{"ABCDEF0123456789": {"isrc": "USX111111111", "apple_id": "ABCDEF0123456789"}}'
    )
    csv = tmp_path / "L.csv"
    csv.write_text("title,artist,album,isrc\nA,B,C,USX111111111\n")
    monkeypatch.setattr(
        exportify_process_csv,
        "load_config",
        lambda: {"data_root": str(data_root)},
    )
    monkeypatch.setattr(
        exportify_process_csv,
        "deezer_get_checked",
        _stub_deezer({"USX111111111": _dz_track()}),
    )
    monkeypatch.setattr(
        exportify_process_csv, "apple_ids_exist", lambda _ids: {"ABCDEF0123456789"}
    )
    exportify_process_csv.main([str(csv)])
    out = json.loads(capsys.readouterr().out)
    assert out["tracks"][0]["in_library"] is True
    assert out["tracks"][0]["apple_id"] == "ABCDEF0123456789"


def test_rejects_relative_path(
    capsys: pytest.CaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(exportify_process_csv, "load_config", lambda: {"data_root": ""})
    exit_code = exportify_process_csv.main(["./relative.csv"])
    assert exit_code == 1
    out = json.loads(capsys.readouterr().out)
    assert out["error"] == "invalid_path"


def test_rejects_non_csv(
    tmp_path, capsys: pytest.CaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    other = tmp_path / "data.json"
    other.write_text("{}")
    monkeypatch.setattr(exportify_process_csv, "load_config", lambda: {"data_root": ""})
    exit_code = exportify_process_csv.main([str(other)])
    assert exit_code == 1
    out = json.loads(capsys.readouterr().out)
    assert out["error"] == "invalid_path"


def test_not_found(
    tmp_path, capsys: pytest.CaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(exportify_process_csv, "load_config", lambda: {"data_root": ""})
    exit_code = exportify_process_csv.main([str(tmp_path / "nope.csv")])
    assert exit_code == 1
    out = json.loads(capsys.readouterr().out)
    assert out["error"] == "not_found"


def test_empty_csv(
    tmp_path, capsys: pytest.CaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    csv = tmp_path / "Empty.csv"
    csv.write_text("title,artist,album,isrc\n")
    monkeypatch.setattr(exportify_process_csv, "load_config", lambda: {"data_root": ""})
    exit_code = exportify_process_csv.main([str(csv)])
    assert exit_code == 1
    out = json.loads(capsys.readouterr().out)
    assert out["error"] == "empty_csv"


def test_source_path_included(
    tmp_path, capsys: pytest.CaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    csv = tmp_path / "X.csv"
    csv.write_text("title,artist,album,isrc\nA,B,C,USX111111111\n")
    monkeypatch.setattr(exportify_process_csv, "load_config", lambda: {"data_root": ""})
    monkeypatch.setattr(
        exportify_process_csv,
        "deezer_get_checked",
        _stub_deezer({"USX111111111": _dz_track()}),
    )
    monkeypatch.setattr(exportify_process_csv, "apple_ids_exist", lambda _ids: set())
    exportify_process_csv.main([str(csv)])
    out = json.loads(capsys.readouterr().out)
    assert out["source_path"] == str(csv)


def test_malformed_isrc_never_reaches_deezer(
    tmp_path, capsys: pytest.CaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Security: CSV ISRCs with path/query chars are skipped, not sent to Deezer."""
    csv = tmp_path / "Evil.csv"
    csv.write_text(
        "title,artist,album,isrc\nA,B,C,../album/1\nD,E,F,USX1?x=1\nG,H,I,USX111111111\n"
    )
    requested: list[str] = []

    def fake(endpoint: str) -> tuple[str, dict | None]:
        requested.append(endpoint)
        return "ok", _dz_track()

    monkeypatch.setattr(exportify_process_csv, "load_config", lambda: {"data_root": ""})
    monkeypatch.setattr(exportify_process_csv, "deezer_get_checked", fake)
    monkeypatch.setattr(exportify_process_csv, "apple_ids_exist", lambda _ids: set())
    exportify_process_csv.main([str(csv)])
    out = json.loads(capsys.readouterr().out)
    assert requested == ["/track/isrc:USX111111111"]
    assert out["skipped_no_isrc"] == 2


def test_deezer_outage_counted_separately(
    tmp_path, capsys: pytest.CaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Deezer down ≠ "not on Deezer": the widget must not tell the user it's absent."""
    csv = tmp_path / "Out.csv"
    csv.write_text(
        "title,artist,album,isrc\nA,B,C,USX111111111\nD,E,F,USX222222222\nG,H,I,USX333333333\n"
    )

    def fake(endpoint: str) -> tuple[str, dict | None]:
        if endpoint.endswith("USX111111111"):
            return "ok", _dz_track()
        if endpoint.endswith("USX222222222"):
            return "not_found", None
        return "unavailable", None

    monkeypatch.setattr(exportify_process_csv, "load_config", lambda: {"data_root": ""})
    monkeypatch.setattr(exportify_process_csv, "deezer_get_checked", fake)
    monkeypatch.setattr(exportify_process_csv, "apple_ids_exist", lambda _ids: set())
    exportify_process_csv.main([str(csv)])
    out = json.loads(capsys.readouterr().out)
    assert len(out["tracks"]) == 1
    assert out["skipped_not_on_deezer"] == 1
    assert out["skipped_deezer_unavailable"] == 1
