"""Version check + auto-update — compare local version against GitHub Releases.

Non-blocking check at startup. Download + install on user confirmation.
"""

import os
import subprocess  # nosec B404
import tempfile

import requests

import music_manager
from music_manager.services.resolver import http_get

# ── Constants ────────────────────────────────────────────────────────────────

GITHUB_OWNER = "ThomasDumont01"
GITHUB_REPO = "apple-music-manager"

_CHECK_TIMEOUT = 3  # seconds — fast, non-blocking
_DOWNLOAD_TIMEOUT = 120  # seconds — DMG download
_MAX_DMG_BYTES = 300 * 1024 * 1024  # refuse absurd downloads
_DOWNLOAD_CHUNK = 64 * 1024
_RELEASE_URL_PREFIX = f"https://github.com/{GITHUB_OWNER}/{GITHUB_REPO}/releases/download/"


# ── Entry point ──────────────────────────────────────────────────────────────


def check_for_update() -> tuple[bool, str, str]:
    """Check GitHub for a newer release.

    Returns (has_update, latest_version, dmg_url).
    Silent on any failure — returns (False, "", "") if unreachable.
    """
    try:
        response = http_get(
            f"https://api.github.com/repos/{GITHUB_OWNER}/{GITHUB_REPO}/releases/latest",
            timeout=_CHECK_TIMEOUT,
            headers={"Accept": "application/vnd.github.v3+json"},
        )
        if response.status_code != 200:
            return False, "", ""

        data = response.json()
        tag = data.get("tag_name", "")
        latest = tag.lstrip("v")  # "v1.0.1" → "1.0.1"

        if not latest or not _is_newer(latest, music_manager.__version__):
            return False, "", ""

        # Find the .dmg asset in the release
        dmg_url = ""
        for asset in data.get("assets", []):
            if asset.get("name", "").endswith(".dmg"):
                candidate = str(asset.get("browser_download_url") or "")
                dmg_url = candidate if _is_trusted_release_url(candidate) else ""
                break

        return True, latest, dmg_url
    except (requests.RequestException, ValueError, KeyError, AttributeError):
        return False, "", ""


def download_and_install(dmg_url: str) -> bool:
    """Download DMG from GitHub and open it for the user.

    Only URLs under this repo's GitHub release downloads are accepted. The
    DMG goes to a unique temp file (mkstemp), streamed with a size cap, then
    opened (macOS mounts it); the user runs the installer inside — same flow
    as first install. Returns True if DMG opened successfully.

    TODO: verify a checksum/signature of the DMG — needs a release-process
    decision (publish SHA-256 alongside the asset).
    """
    if not _is_trusted_release_url(dmg_url):
        return False

    file_descriptor, dmg_path = tempfile.mkstemp(prefix="MusicManager-", suffix=".dmg")
    try:
        response = http_get(dmg_url, timeout=_DOWNLOAD_TIMEOUT, stream=True)
        response.raise_for_status()
        size = 0
        with os.fdopen(file_descriptor, "wb") as file_handle:
            file_descriptor = -1
            for chunk in response.iter_content(chunk_size=_DOWNLOAD_CHUNK):
                size += len(chunk)
                if size > _MAX_DMG_BYTES:
                    raise ValueError("update too large")
                file_handle.write(chunk)

        # Open DMG (macOS mounts and shows Finder window)
        subprocess.run(["open", dmg_path], check=True, timeout=10)  # nosec B603 B607
        return True
    except (requests.RequestException, OSError, ValueError, subprocess.SubprocessError):
        if file_descriptor >= 0:
            os.close(file_descriptor)
        try:
            os.remove(dmg_path)
        except OSError:
            pass
        return False


# ── Private Functions ────────────────────────────────────────────────────────


def _is_trusted_release_url(url: str) -> bool:
    """True for an https asset URL under this repo's GitHub release downloads."""
    return isinstance(url, str) and url.startswith(_RELEASE_URL_PREFIX) and ".." not in url


def _is_newer(remote: str, local: str) -> bool:
    """Compare semver strings. Returns True if remote > local."""
    try:
        remote_parts = [int(part) for part in remote.split(".")]
        local_parts = [int(part) for part in local.split(".")]
        return remote_parts > local_parts
    except (ValueError, AttributeError):
        return False
