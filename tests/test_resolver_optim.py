"""Resolver robustness + perf: LRU cache, failure classes, pagination, prefetch,
parallel edition years, ISRC validation, secure cover download."""

import threading
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import requests

from music_manager.services import resolver
from music_manager.services.albums import Albums

# ── Constants ────────────────────────────────────────────────────────────────

_PATCH = "music_manager.services.resolver"
_JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 64
_PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64


@pytest.fixture(autouse=True)
def _clean_resolver_state():
    resolver._API_CACHE.clear()
    resolver._consecutive_failures = 0
    resolver._circuit_open_until = 0.0
    yield
    resolver._API_CACHE.clear()
    resolver._consecutive_failures = 0
    resolver._circuit_open_until = 0.0


def _response(payload: dict) -> MagicMock:
    response = MagicMock()
    response.status_code = 200
    response.json.return_value = payload
    return response


# ── _API_CACHE true LRU ──────────────────────────────────────────────────────


def test_api_cache_lru_keeps_recently_used() -> None:
    with patch(f"{_PATCH}._CACHE_MAX_SIZE", 2):
        resolver._cache_deezer("/a", {"v": 1})
        resolver._cache_deezer("/b", {"v": 2})
        assert resolver.deezer_get("/a") == {"v": 1}  # hit → most recent
        resolver._cache_deezer("/c", {"v": 3})  # evicts /b (least recent)
    assert "/a" in resolver._API_CACHE
    assert "/b" not in resolver._API_CACHE
    assert "/c" in resolver._API_CACHE


# ── deezer_get failure classes ───────────────────────────────────────────────


@pytest.mark.parametrize(
    "error",
    [
        requests.exceptions.ChunkedEncodingError("cut"),
        requests.exceptions.TooManyRedirects("loop"),
        requests.exceptions.SSLError("ssl"),
    ],
)
def test_deezer_get_request_exceptions_count_as_failures(error: Exception) -> None:
    with patch(f"{_PATCH}._SESSION.get", side_effect=error):
        assert resolver.deezer_get("/track/1") is None
    assert resolver._consecutive_failures == 1
    assert "/track/1" not in resolver._API_CACHE


def test_deezer_get_html_200_counts_as_failure() -> None:
    """HTML maintenance page with HTTP 200 → JSONDecodeError → failure, not cached."""
    response = MagicMock()
    response.status_code = 200
    response.json.side_effect = ValueError("Expecting value")
    with patch(f"{_PATCH}._SESSION.get", return_value=response):
        assert resolver.deezer_get("/track/2") is None
    assert resolver._consecutive_failures == 1
    assert "/track/2" not in resolver._API_CACHE


# ── resolve_by_isrc: unavailable ≠ not found ─────────────────────────────────


def test_resolve_by_isrc_not_found_returns_none(tmp_path: Path) -> None:
    albums = Albums(str(tmp_path / "albums.json"))
    payload = {"error": {"code": 800, "message": "no data"}}
    with patch(f"{_PATCH}._SESSION.get", return_value=_response(payload)):
        assert resolver.resolve_by_isrc("USAB12345678", albums) is None


def test_resolve_by_isrc_network_failure_raises_unavailable(tmp_path: Path) -> None:
    albums = Albums(str(tmp_path / "albums.json"))
    with patch(f"{_PATCH}._SESSION.get", side_effect=requests.ConnectionError("down")):
        with pytest.raises(resolver.DeezerUnavailableError):
            resolver.resolve_by_isrc("USAB12345678", albums)


def test_resolve_by_isrc_circuit_open_raises_unavailable(tmp_path: Path) -> None:
    albums = Albums(str(tmp_path / "albums.json"))
    resolver._consecutive_failures = resolver._CIRCUIT_BREAKER_THRESHOLD
    resolver._circuit_open_until = 10**12
    with patch(f"{_PATCH}._SESSION.get") as mock_get:
        with pytest.raises(resolver.DeezerUnavailableError):
            resolver.resolve_by_isrc("USAB12345678", albums)
    mock_get.assert_not_called()


def test_resolve_by_isrc_invalid_isrc_no_call(tmp_path: Path) -> None:
    albums = Albums(str(tmp_path / "albums.json"))
    with patch(f"{_PATCH}._SESSION.get") as mock_get:
        assert resolver.resolve_by_isrc("../album/1", albums) is None
        assert resolver.resolve_by_isrc("", albums) is None
    mock_get.assert_not_called()


def test_resolve_invalid_csv_isrc_skips_isrc_lookup(tmp_path: Path) -> None:
    """Security: a CSV ISRC with path chars never reaches a Deezer URL."""
    albums = Albums(str(tmp_path / "albums.json"))
    with (
        patch(f"{_PATCH}.deezer_get", return_value=None) as mock_get,
        patch(f"{_PATCH}._search_and_match", return_value=resolver.ResolveResult("not_found")),
    ):
        resolver.resolve("Song", "Band", "", "../../album/1?x=", albums)
    assert all("isrc:" not in call.args[0] for call in mock_get.call_args_list)


# ── get_album_tracklist: pagination + single limit ──────────────────────────


def test_get_album_tracklist_follows_next_and_caches(tmp_path: Path) -> None:
    albums = Albums(str(tmp_path / "albums.json"))
    albums.put(7, {"id": 7, "title": "Big", "total_tracks": 3})
    pages = {
        f"/album/7/tracks?limit={resolver._TRACKLIST_LIMIT}": {
            "data": [{"id": 1}, {"id": 2}],
            "next": f"https://api.deezer.com/album/7/tracks?limit={resolver._TRACKLIST_LIMIT}&index=2",
        },
        f"/album/7/tracks?limit={resolver._TRACKLIST_LIMIT}&index=2": {"data": [{"id": 3}]},
    }
    with patch(f"{_PATCH}.deezer_get", side_effect=pages.get):
        tracks = resolver.get_album_tracklist(7, albums)

    assert [track["id"] for track in tracks] == [1, 2, 3]
    cached = albums.get(7)
    assert cached is not None and len(cached["_tracklist"]) == 3
    assert cached["_tracklist_complete"] is True


def test_get_album_tracklist_short_complete_list_not_refetched(tmp_path: Path) -> None:
    """Region-unavailable tracks: paginated list shorter than total → still one call."""
    albums = Albums(str(tmp_path / "albums.json"))
    albums.put(5, {"id": 5, "total_tracks": 10})
    with patch(f"{_PATCH}.deezer_get", return_value={"data": [{"id": 1}]}) as mock_get:
        resolver.get_album_tracklist(5, albums)
        resolver.get_album_tracklist(5, albums)
    mock_get.assert_called_once()


def test_get_album_tracklist_refetches_truncated_cache(tmp_path: Path) -> None:
    """Regression: tracklists cached with limit=50 for 60-track albums."""
    albums = Albums(str(tmp_path / "albums.json"))
    legacy = [{"id": index} for index in range(50)]
    albums.put(8, {"id": 8, "total_tracks": 60, "_tracklist": legacy})
    full = {"data": [{"id": index} for index in range(60)]}
    with patch(f"{_PATCH}.deezer_get", return_value=full) as mock_get:
        assert len(resolver.get_album_tracklist(8, albums)) == 60
    mock_get.assert_called_once()
    with patch(f"{_PATCH}.deezer_get") as mock_get:
        assert len(resolver.get_album_tracklist(8, albums)) == 60
    mock_get.assert_not_called()


def test_get_album_tracklist_short_legacy_cache_trusted(tmp_path: Path) -> None:
    """Shorter-than-total cache (region gaps) is not refetched."""
    albums = Albums(str(tmp_path / "albums.json"))
    albums.put(6, {"id": 6, "total_tracks": 12, "_tracklist": [{"id": 1}]})
    with patch(f"{_PATCH}.deezer_get") as mock_get:
        assert len(resolver.get_album_tracklist(6, albums)) == 1
    mock_get.assert_not_called()


def test_get_album_tracklist_partial_pages_not_marked_complete(tmp_path: Path) -> None:
    """Page 2 fails → page 1 is returned/cached but refetched next time."""
    albums = Albums(str(tmp_path / "albums.json"))
    albums.put(4, {"id": 4, "total_tracks": 150})
    first = f"/album/4/tracks?limit={resolver._TRACKLIST_LIMIT}"
    page1 = {
        "data": [{"id": index} for index in range(100)],
        "next": f"https://api.deezer.com{first}&index=100",
    }
    pages = {first: page1}  # page 2 → None (Deezer failure)
    with patch(f"{_PATCH}.deezer_get", side_effect=pages.get):
        assert len(resolver.get_album_tracklist(4, albums)) == 100
    cached = albums.get(4)
    assert cached is not None
    assert not cached.get("_tracklist_complete")

    pages[f"{first}&index=100"] = {"data": [{"id": index} for index in range(100, 150)]}
    with patch(f"{_PATCH}.deezer_get", side_effect=pages.get):
        assert len(resolver.get_album_tracklist(4, albums)) == 150
    cached = albums.get(4)
    assert cached is not None and cached["_tracklist_complete"] is True


def test_is_truncated_page_sizes() -> None:
    """50 (legacy page) and 100 (current page) lists of bigger albums are suspect."""
    for length in (50, 100):
        assert resolver._is_truncated({"total_tracks": length + 1, "_tracklist": [{}] * length})
    assert not resolver._is_truncated({"total_tracks": 120, "_tracklist": [{}] * 99})
    assert not resolver._is_truncated(
        {"total_tracks": 120, "_tracklist": [{}] * 100, "_tracklist_complete": True}
    )
    assert resolver._is_truncated(
        {"total_tracks": 300, "_tracklist": [{}] * 200, "_tracklist_partial": True}
    )


def test_get_album_tracklist_ignores_foreign_next_url(tmp_path: Path) -> None:
    """Security: a `next` pointing off api.deezer.com is never followed."""
    payload = {"data": [{"id": 1}], "next": "https://evil.example/album/1/tracks"}
    with patch(f"{_PATCH}.deezer_get", return_value=payload) as mock_get:
        assert len(resolver.get_album_tracklist(9, None)) == 1
    mock_get.assert_called_once()


# ── prefetch_albums ──────────────────────────────────────────────────────────


def test_prefetch_albums_parallel_puts_tracklists(tmp_path: Path) -> None:
    albums = Albums(str(tmp_path / "albums.json"))
    threads_seen: set[str] = set()

    def fake_fetch(album_id: int, store: Albums) -> dict:
        threads_seen.add(threading.current_thread().name)
        data = {"id": album_id, "title": f"A{album_id}", "total_tracks": 1}
        store.put(album_id, data)
        return dict(data)

    progress: list[tuple[int, int]] = []
    with (
        patch(f"{_PATCH}.fetch_album_with_cover", side_effect=fake_fetch),
        patch(
            f"{_PATCH}._fetch_tracklist_pages",
            side_effect=lambda album_id: ([{"id": album_id * 10}], True),
        ),
    ):
        resolver.prefetch_albums(
            [1, 2, 3], albums, on_progress=lambda done, total: progress.append((done, total))
        )

    for album_id in (1, 2, 3):
        cached = albums.get(album_id)
        assert cached is not None
        assert cached["_tracklist"] == [{"id": album_id * 10}]
    assert progress[-1] == (3, 3)


def test_prefetch_albums_empty_noop(tmp_path: Path) -> None:
    albums = Albums(str(tmp_path / "albums.json"))
    with patch(f"{_PATCH}.fetch_album_with_cover") as mock_fetch:
        resolver.prefetch_albums([], albums, on_progress=None)
    mock_fetch.assert_not_called()


# ── search_album_editions: parallel years, same order ───────────────────────


def test_search_album_editions_years_fetched_and_order_kept() -> None:
    search = {
        "data": [
            {"id": 1, "title": "Album", "artist": {"name": "Band"}, "nb_tracks": 10},
            {"id": 2, "title": "Album (Deluxe)", "artist": {"name": "Band"}, "nb_tracks": 15},
            {"id": 3, "title": "Album", "artist": {"name": "Band"}, "nb_tracks": 11},
        ]
    }
    years = {"/album/1": "2001", "/album/2": "2011", "/album/3": "2003"}

    def fake_get(endpoint: str) -> dict | None:
        if endpoint.startswith("/search/album"):
            return search
        return {"release_date": f"{years[endpoint]}-01-01"}

    with patch(f"{_PATCH}.deezer_get", side_effect=fake_get):
        results = resolver.search_album_editions("Album", "Band")

    assert [(item["album_id"], item["year"]) for item in results] == [
        (1, "2001"),
        (3, "2003"),
        (2, "2011"),
    ]


# ── download_cover_file: secure download ────────────────────────────────────


def _stream_response(chunks: list[bytes], content_type: str = "image/jpeg") -> MagicMock:
    response = MagicMock()
    response.status_code = 200
    response.headers = {"content-type": content_type}
    response.iter_content.return_value = iter(chunks)
    response.raise_for_status = MagicMock()
    response.url = "https://e-cdns-images.dzcdn.net/images/cover/x.jpg"
    return response


def test_download_cover_success_writes_atomically(tmp_path: Path) -> None:
    with patch(f"{_PATCH}._SESSION.get", return_value=_stream_response([_JPEG])):
        path = resolver.download_cover_file(
            "https://e-cdns-images.dzcdn.net/images/cover/x.jpg", str(tmp_path), "cov"
        )
    assert path.endswith("cov.jpg")
    assert Path(path).read_bytes() == _JPEG
    assert not list(tmp_path.glob("*.part"))


def test_download_cover_png_extension(tmp_path: Path) -> None:
    with patch(f"{_PATCH}._SESSION.get", return_value=_stream_response([_PNG], "image/png")):
        path = resolver.download_cover_file(
            "https://is1-ssl.mzstatic.com/image/x.png", str(tmp_path), "cov"
        )
    assert path.endswith("cov.png")


@pytest.mark.parametrize(
    "url",
    [
        "http://e-cdns-images.dzcdn.net/x.jpg",
        "https://evil.example/x.jpg",
        "https://dzcdn.net.evil.example/x.jpg",
        "file:///etc/passwd",
        "https://localhost/x.jpg",
    ],
)
def test_download_cover_refuses_untrusted_urls(tmp_path: Path, url: str) -> None:
    with patch(f"{_PATCH}._SESSION.get") as mock_get:
        assert resolver.download_cover_file(url, str(tmp_path), "cov") == ""
    mock_get.assert_not_called()


def test_download_cover_rejects_non_image(tmp_path: Path) -> None:
    """Corrupt/HTML body → no file left (would be reused for the whole album)."""
    response = _stream_response([b"<html>maintenance</html>"])
    with patch(f"{_PATCH}._SESSION.get", return_value=response):
        assert (
            resolver.download_cover_file("https://cdn-images.dzcdn.net/x.jpg", str(tmp_path), "c")
            == ""
        )
    assert list(tmp_path.iterdir()) == []


def test_download_cover_size_cap(tmp_path: Path) -> None:
    big_chunks = [_JPEG] + [b"\x00" * (1024 * 1024)] * 11
    with patch(f"{_PATCH}._SESSION.get", return_value=_stream_response(big_chunks)):
        assert (
            resolver.download_cover_file("https://cdn-images.dzcdn.net/x.jpg", str(tmp_path), "c")
            == ""
        )
    assert list(tmp_path.iterdir()) == []


def test_download_cover_redirect_to_foreign_host_refused(tmp_path: Path) -> None:
    response = _stream_response([_JPEG])
    response.url = "https://evil.example/x.jpg"
    with patch(f"{_PATCH}._SESSION.get", return_value=response):
        assert (
            resolver.download_cover_file("https://cdn-images.dzcdn.net/x.jpg", str(tmp_path), "c")
            == ""
        )
    assert list(tmp_path.iterdir()) == []


def _redirect(location: str) -> MagicMock:
    response = MagicMock()
    response.status_code = 302
    response.headers = {"Location": location}
    return response


def test_download_cover_follows_trusted_redirect_hop_by_hop(tmp_path: Path) -> None:
    hops = [_redirect("https://is1-ssl.mzstatic.com/x.jpg"), _stream_response([_JPEG])]
    with patch(f"{_PATCH}._SESSION.get", side_effect=hops) as mock_get:
        path = resolver.download_cover_file(
            "https://cdn-images.dzcdn.net/x.jpg", str(tmp_path), "c"
        )
    assert path.endswith("c.jpg")
    assert all(call.kwargs["allow_redirects"] is False for call in mock_get.call_args_list)
    assert mock_get.call_args_list[1].args[0] == "https://is1-ssl.mzstatic.com/x.jpg"


def test_download_cover_redirect_hop_to_foreign_host_never_requested(tmp_path: Path) -> None:
    """Security: each hop is validated BEFORE being requested (no SSRF via redirect)."""
    with patch(
        f"{_PATCH}._SESSION.get", side_effect=[_redirect("http://169.254.169.254/latest")]
    ) as mock_get:
        assert (
            resolver.download_cover_file("https://cdn-images.dzcdn.net/x.jpg", str(tmp_path), "c")
            == ""
        )
    assert mock_get.call_count == 1
    assert list(tmp_path.iterdir()) == []


def test_download_cover_redirect_loop_bounded(tmp_path: Path) -> None:
    loop = [_redirect("https://cdn-images.dzcdn.net/x.jpg") for _ in range(10)]
    with patch(f"{_PATCH}._SESSION.get", side_effect=loop) as mock_get:
        assert (
            resolver.download_cover_file("https://cdn-images.dzcdn.net/x.jpg", str(tmp_path), "c")
            == ""
        )
    assert mock_get.call_count <= 4


def test_remote_cover_dimensions_untrusted_url_not_requested() -> None:
    with patch(f"{_PATCH}._SESSION.get") as mock_get:
        assert resolver.get_remote_cover_dimensions("https://cover.jpg") == (0, 0)
        assert resolver.get_remote_cover_dimensions("http://cdn-images.dzcdn.net/x") == (0, 0)
    mock_get.assert_not_called()


def test_remote_cover_dimensions_trusted_url() -> None:
    with (
        patch(f"{_PATCH}._SESSION.get", return_value=_stream_response([_JPEG])) as mock_get,
        patch("music_manager.services.tagger.parse_image_dimensions", return_value=(600, 600)),
    ):
        assert resolver.get_remote_cover_dimensions("https://cdn-images.dzcdn.net/x.jpg") == (
            600,
            600,
        )
    assert mock_get.call_args.kwargs["allow_redirects"] is False


def test_download_cover_network_error(tmp_path: Path) -> None:
    for error in (requests.ConnectionError("x"), requests.Timeout("x"), requests.HTTPError("x")):
        with patch(f"{_PATCH}._SESSION.get", side_effect=error):
            assert (
                resolver.download_cover_file(
                    "https://cdn-images.dzcdn.net/x.jpg", str(tmp_path), "c"
                )
                == ""
            )


# ── iTunes pacing shared across threads ─────────────────────────────────────


def test_itunes_calls_share_one_global_limiter() -> None:
    """prefetch threads must not each pace independently (4 threads = 4x rate)."""
    response = MagicMock(status_code=200)
    response.json.return_value = {"results": []}
    with (
        patch(f"{_PATCH}._ITUNES_LIMITER") as mock_limiter,
        patch(f"{_PATCH}._SESSION.get", return_value=response),
        patch(f"{_PATCH}.http_get", return_value=response),
    ):
        resolver._itunes_cover("Album", "Artist")
        resolver.search_itunes_covers("Album", "Artist")
    assert mock_limiter.acquire.call_count == 2


def test_itunes_limiter_paces_across_threads() -> None:
    limiter = resolver._RateLimiter(1, 0.05)
    stamps: list[float] = []
    lock = threading.Lock()

    def call() -> None:
        limiter.acquire()
        with lock:
            stamps.append(time.monotonic())

    threads = [threading.Thread(target=call) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    stamps.sort()
    assert stamps[-1] - stamps[0] >= 0.05 * 3 * 0.9
