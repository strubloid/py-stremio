"""Artwork proxy requests full-size media while remaining compatible with fallbacks."""
import hashlib

import httpx

from py_stremio.api.artwork_cache import get_cached_artwork


def test_background_artwork_is_requested_in_large_resolution(tmp_path, monkeypatch):
    monkeypatch.setenv("PY_STREMIO_DB", str(tmp_path / "artwork.sqlite"))
    requested = []

    def get(url, **_kwargs):
        requested.append(url)
        return httpx.Response(
            200,
            headers={"content-type": "image/jpeg"},
            content=b"large-background",
            request=httpx.Request("GET", url),
        )

    monkeypatch.setattr("py_stremio.api.artwork_cache.httpx.get", get)

    artwork = get_cached_artwork("https://images.metahub.space/background/medium/tt33043892/img")

    assert requested == ["https://images.metahub.space/background/large/tt33043892/img"]
    assert artwork.path.read_bytes() == b"large-background"


def test_artwork_falls_back_to_original_resolution_when_large_variant_is_missing(tmp_path, monkeypatch):
    monkeypatch.setenv("PY_STREMIO_DB", str(tmp_path / "fallback-artwork.sqlite"))
    requested = []

    def get(url, **_kwargs):
        requested.append(url)
        response = httpx.Response(
            404 if "/original/" in url else 200,
            headers={"content-type": "image/jpeg"},
            content=b"original-artwork",
            request=httpx.Request("GET", url),
        )
        return response

    monkeypatch.setattr("py_stremio.api.artwork_cache.httpx.get", get)

    artwork = get_cached_artwork("https://images.metahub.space/poster/small/tt33043892/img")

    assert requested == [
        "https://images.metahub.space/poster/original/tt33043892/img",
        "https://images.metahub.space/poster/small/tt33043892/img",
    ]
    assert artwork.path.read_bytes() == b"original-artwork"


def test_artwork_skips_existing_low_resolution_cache_entries(tmp_path, monkeypatch):
    monkeypatch.setenv("PY_STREMIO_DB", str(tmp_path / "versioned-artwork.sqlite"))
    url = "https://images.metahub.space/background/medium/tt33043892/img"
    cache_dir = tmp_path / "artwork"
    cache_dir.mkdir()
    old_key = hashlib.sha256(url.encode("utf-8")).hexdigest()
    (cache_dir / f"{old_key}.jpg").write_bytes(b"old-low-resolution")
    requested = []

    def get(candidate, **_kwargs):
        requested.append(candidate)
        return httpx.Response(
            200,
            headers={"content-type": "image/jpeg"},
            content=b"new-high-resolution",
            request=httpx.Request("GET", candidate),
        )

    monkeypatch.setattr("py_stremio.api.artwork_cache.httpx.get", get)

    artwork = get_cached_artwork(url)

    assert requested == ["https://images.metahub.space/background/large/tt33043892/img"]
    assert artwork.path.read_bytes() == b"new-high-resolution"


def test_episode_thumbnail_uses_large_variant(tmp_path, monkeypatch):
    monkeypatch.setenv("PY_STREMIO_DB", str(tmp_path / "episode-artwork.sqlite"))
    requested = []

    def get(url, **_kwargs):
        requested.append(url)
        return httpx.Response(
            200,
            headers={"content-type": "image/jpeg"},
            content=b"episode-thumbnail",
            request=httpx.Request("GET", url),
        )

    monkeypatch.setattr("py_stremio.api.artwork_cache.httpx.get", get)

    get_cached_artwork("https://episodes.metahub.space/tt33043892/2/6/w780.jpg")

    assert requested == ["https://episodes.metahub.space/tt33043892/2/6/w1280.jpg"]


def test_metahub_poster_uses_original_instead_of_card_sized_variant(tmp_path, monkeypatch):
    monkeypatch.setenv("PY_STREMIO_DB", str(tmp_path / "poster-artwork.sqlite"))
    requested = []

    def get(url, **_kwargs):
        requested.append(url)
        return httpx.Response(
            200,
            headers={"content-type": "image/jpeg"},
            content=b"original-poster",
            request=httpx.Request("GET", url),
        )

    monkeypatch.setattr("py_stremio.api.artwork_cache.httpx.get", get)

    artwork = get_cached_artwork("https://images.metahub.space/poster/small/tt9581768/img")

    assert requested == ["https://images.metahub.space/poster/original/tt9581768/img"]
    assert artwork.path.read_bytes() == b"original-poster"
