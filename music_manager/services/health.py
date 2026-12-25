"""Network health checks — verify external API availability.

Separated from core/checks.py because these require ``requests`` (external lib).
Core modules must not import external dependencies. All calls go through
``resolver.http_get`` (shared session).
"""

import requests

from music_manager.services.resolver import http_get

# ── Constants ────────────────────────────────────────────────────────────────

_HEALTH_TIMEOUT = 5  # seconds

# ── Entry point ──────────────────────────────────────────────────────────────


def check_deezer() -> bool:
    """Return True if Deezer API is reachable."""
    return _is_reachable("https://api.deezer.com/search?q=test")


def check_youtube() -> bool:
    """Return True if YouTube is reachable."""
    return _is_reachable("https://www.youtube.com")


def check_itunes() -> bool:
    """Return True if iTunes Search API is reachable."""
    return _is_reachable("https://itunes.apple.com/search?term=test&limit=1")


# ── Private Functions ────────────────────────────────────────────────────────


def _is_reachable(url: str) -> bool:
    """GET a URL; True on HTTP 200, False on any request error."""
    try:
        return http_get(url, timeout=_HEALTH_TIMEOUT).status_code == 200
    except requests.RequestException:
        return False
