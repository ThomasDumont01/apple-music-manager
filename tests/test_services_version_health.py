"""Tests for services/health.py and services/version.py (all HTTP mocked)."""

import os
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import requests

from music_manager.services import health, version

# ── Constants ────────────────────────────────────────────────────────────────

_GOOD_URL = (
    f"https://github.com/{version.GITHUB_OWNER}/{version.GITHUB_REPO}"
    "/releases/download/v9.9.9/MusicManager.dmg"
)


def _response(status: int = 200, payload: dict | None = None) -> MagicMock:
    response = MagicMock()
    response.status_code = status
    response.json.return_value = payload or {}
    return response


# ── health ───────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("check", [health.check_deezer, health.check_youtube, health.check_itunes])
def test_health_uses_http_get(check) -> None:  # noqa: ANN001
    with patch("music_manager.services.health.http_get", return_value=_response()) as mock_get:
        assert check() is True
    mock_get.assert_called_once()


@pytest.mark.parametrize("check", [health.check_deezer, health.check_youtube, health.check_itunes])
@pytest.mark.parametrize(
    "error",
    [requests.ConnectionError("x"), requests.Timeout("x"), requests.exceptions.SSLError("x")],
)
def test_health_any_request_error_is_false(check, error) -> None:  # noqa: ANN001
    with patch("music_manager.services.health.http_get", side_effect=error):
        assert check() is False


def test_health_non_200_is_false() -> None:
    with patch("music_manager.services.health.http_get", return_value=_response(503)):
        assert health.check_deezer() is False


# ── version.check_for_update ─────────────────────────────────────────────────


def test_check_for_update_newer() -> None:
    payload = {
        "tag_name": "v99.0.0",
        "assets": [{"name": "MusicManager.dmg", "browser_download_url": _GOOD_URL}],
    }
    with patch("music_manager.services.version.http_get", return_value=_response(200, payload)):
        assert version.check_for_update() == (True, "99.0.0", _GOOD_URL)


def test_check_for_update_untrusted_asset_url_dropped() -> None:
    """Security: an asset URL outside our GitHub releases is never offered."""
    payload = {
        "tag_name": "v99.0.0",
        "assets": [{"name": "x.dmg", "browser_download_url": "https://evil.example/x.dmg"}],
    }
    with patch("music_manager.services.version.http_get", return_value=_response(200, payload)):
        assert version.check_for_update() == (True, "99.0.0", "")


@pytest.mark.parametrize(
    "error", [requests.ConnectionError("x"), requests.exceptions.SSLError("x"), ValueError("x")]
)
def test_check_for_update_silent_on_failure(error) -> None:  # noqa: ANN001
    with patch("music_manager.services.version.http_get", side_effect=error):
        assert version.check_for_update() == (False, "", "")


# ── version.download_and_install ─────────────────────────────────────────────


@pytest.mark.parametrize(
    "url",
    [
        "",
        "http://github.com/x/y/releases/download/v1/a.dmg",
        "https://evil.example/MusicManager.dmg",
        "https://github.com/other/repo/releases/download/v1/a.dmg",
        f"https://github.com/{version.GITHUB_OWNER}/{version.GITHUB_REPO}/archive/a.dmg",
    ],
)
def test_download_refuses_untrusted_url(url: str) -> None:
    with (
        patch("music_manager.services.version.http_get") as mock_get,
        patch("music_manager.services.version.subprocess.run") as mock_run,
    ):
        assert version.download_and_install(url) is False
    mock_get.assert_not_called()
    mock_run.assert_not_called()


def test_download_writes_unique_temp_and_opens(tmp_path: Path) -> None:
    response = _response()
    response.iter_content.return_value = iter([b"dmg", b"data"])
    with (
        patch("music_manager.services.version.http_get", return_value=response),
        patch("music_manager.services.version.subprocess.run") as mock_run,
        patch("music_manager.services.version.tempfile.gettempdir", return_value=str(tmp_path)),
        patch("tempfile.tempdir", str(tmp_path)),
    ):
        assert version.download_and_install(_GOOD_URL) is True
    opened = mock_run.call_args[0][0][1]
    assert opened.endswith(".dmg")
    assert os.path.basename(opened) != "MusicManager-update.dmg"
    assert Path(opened).read_bytes() == b"dmgdata"


def test_download_size_cap_removes_file(tmp_path: Path) -> None:
    response = _response()
    response.iter_content.return_value = iter([b"x" * 1024] * 8)
    with (
        patch("music_manager.services.version.http_get", return_value=response),
        patch("music_manager.services.version.subprocess.run") as mock_run,
        patch("music_manager.services.version._MAX_DMG_BYTES", 2048),
        patch("tempfile.tempdir", str(tmp_path)),
    ):
        assert version.download_and_install(_GOOD_URL) is False
    mock_run.assert_not_called()
    assert list(tmp_path.glob("*.dmg")) == []


def test_download_request_exception_cleans_up(tmp_path: Path) -> None:
    with (
        patch(
            "music_manager.services.version.http_get",
            side_effect=requests.exceptions.ChunkedEncodingError("cut"),
        ),
        patch("tempfile.tempdir", str(tmp_path)),
    ):
        assert version.download_and_install(_GOOD_URL) is False
    assert list(tmp_path.glob("*.dmg")) == []
