"""Tests for stream download resume behavior and language filtering."""

import httpx
import pytest

from py_stremio.utils.cancellation import clear_shutdown


@pytest.fixture(autouse=True)
def _reset_download_shutdown_state():
    """Keep standalone stream tests independent from earlier Ctrl+C tests."""
    clear_shutdown()
    yield
    clear_shutdown()

from py_stremio.components.addons.models import StreamInfo
from py_stremio.components.addons.base import UrlAddon
from py_stremio.components.download import stream_download


class FakeResponse:
    status_code = 206
    headers = {"content-length": "10", "content-range": "bytes 0-9/10"}

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def raise_for_status(self):
        pass

    def iter_bytes(self, chunk_size=8192):
        yield b"ab"
        yield b"cdef"
        yield b"ghij"


class FakeDownloadResponse:
    def __init__(self, body: bytes, headers: dict | None = None, status_code: int = 200):
        self.body = body
        self.headers = headers or {"content-length": str(len(body))}
        self.status_code = status_code

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def raise_for_status(self):
        pass

    def iter_bytes(self, chunk_size=8192):
        yield self.body


class _StallingResponse:
    """Simulates a torrent proxy that returned some bytes and then stalled.

    The body iterator yields a single chunk (so the download makes
    progress past the ``sizing`` phase) and then blocks on
    ``stall_event`` indefinitely.  Used to exercise the
    ``StreamStallError`` translation in ``download_stream_to_file``:
    when ``httpx.ReadTimeout`` fires on the slow iterator, the
    function must convert it into our domain-specific error and clean
    up the partial file.
    """

    def __init__(self, first_chunk: bytes, headers: dict, total_size: int, *, stall_event):
        self.first_chunk = first_chunk
        self.headers = headers
        self.status_code = 200
        self._total_size = total_size
        self._stall_event = stall_event

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def raise_for_status(self):
        pass

    def iter_bytes(self, chunk_size=8192):
        yield self.first_chunk
        # Simulate httpx's read-timeout firing on the next iteration.
        # The real httpx transport raises ReadTimeout from a different
        # layer but the exception class is identical and
        # ``download_stream_to_file`` catches it via ``except
        # httpx.ReadTimeout``.
        import httpx as _httpx
        self._stall_event.set()  # release any waiting test thread
        raise _httpx.ReadTimeout("simulated stall")


def test_meteor_info_hash_prefers_real_debrid_before_local_torrent_proxy(monkeypatch):
    stream = StreamInfo(
        name="Meteor 1080p",
        info_hash="abc123",
        addon_name="Meteor",
    )
    monkeypatch.setattr(stream_download.settings, "REAL_DEBRID_API_KEY", "test-key")
    monkeypatch.setattr(stream_download.settings, "TORRENT_PROXY_URL", "http://torrent-proxy.test")
    monkeypatch.setattr(
        stream_download,
        "resolve_torrent_with_debrid",
        lambda info_hash, file_idx: "https://real-debrid.test/video.mkv",
    )

    assert stream_download.resolve_stream_download_url(stream) == "https://real-debrid.test/video.mkv"


def test_fallback_never_splices_different_releases(tmp_path, monkeypatch):
    monkeypatch.setattr(stream_download.settings, 'MIN_COMPLETED_VIDEO_SIZE_MB', 0)
    monkeypatch.setattr(stream_download.settings, 'VALIDATE_DOWNLOAD_STRUCTURE', False)
    target = tmp_path / 'episode.mkv'
    partial = tmp_path / 'episode.mkv.part'
    partial.write_bytes(b'A' * 80000)
    release = b'B' * 120000

    def serve(method, url, headers, **kwargs):
        if 'Range' not in headers:
            return FakeDownloadResponse(release)
        start = int(headers['Range'][6:-1])
        return FakeDownloadResponse(release[start:], {'content-range': f'bytes {start}-119999/120000'}, 206)

    monkeypatch.setattr(httpx, 'stream', serve)
    stream_download.download_stream_to_file('https://example.test/new', str(target))
    assert target.read_bytes() == release
    assert not partial.exists()


@pytest.mark.parametrize('range_header', ['', 'bytes 1-9/10', 'bytes 0-9/*', 'bytes 0-10/10'])
def test_bad_range_never_changes_partial(tmp_path, monkeypatch, range_header):
    monkeypatch.setattr(stream_download.settings, 'MIN_COMPLETED_VIDEO_SIZE_MB', 0)
    partial = tmp_path / 'episode.mkv.part'
    partial.write_bytes(b'abcd')
    response = FakeDownloadResponse(b'efghij', {'content-range': range_header, 'content-length': '6'}, 206)
    monkeypatch.setattr(httpx, 'stream', lambda *a, **kw: response)
    with pytest.raises(stream_download.InvalidVideoDownloadError):
        stream_download.download_stream_to_file('https://example.test/video', str(tmp_path / 'episode.mkv'))
    assert partial.read_bytes() == b'abcd'


def test_download_stream_to_file_resumes_existing_partial_part_file(tmp_path, monkeypatch):
    monkeypatch.setattr(stream_download.settings, 'VALIDATE_DOWNLOAD_STRUCTURE', False)
    # Disable the minimum file size check for this test (uses small test data)
    monkeypatch.setattr(stream_download.settings, "MIN_COMPLETED_VIDEO_SIZE_MB", 0)
    target = tmp_path / "episode.mkv"
    partial = tmp_path / "episode.mkv.part"
    partial.write_bytes(b"abcd")
    captured = {}

    def fake_stream(method, url, **kwargs):
        captured["method"] = method
        captured["url"] = url
        captured["headers"] = kwargs.get("headers", {})
        captured["follow_redirects"] = kwargs.get("follow_redirects")
        return FakeResponse()

    monkeypatch.setattr(stream_download.httpx, "stream", fake_stream)

    progress_events = []
    stream_download.download_stream_to_file(
        "https://example.test/video.mkv",
        str(target),
        progress_callback=lambda downloaded, total: progress_events.append((downloaded, total)),
    )

    assert captured["headers"]["Range"] == "bytes=0-"
    assert captured["follow_redirects"] is True
    assert target.read_bytes() == b"abcdefghij"
    assert not partial.exists()
    assert progress_events[-1] == (10, 10)


def test_download_stream_to_file_keeps_existing_partial_when_source_ignores_range(tmp_path, monkeypatch):
    monkeypatch.setattr(stream_download.settings, "MIN_COMPLETED_VIDEO_SIZE_MB", 0)
    target = tmp_path / "Michael.mkv"
    partial = tmp_path / "Michael.mkv.part"
    partial.write_bytes(b"already-downloaded")
    captured = {}

    def fake_stream(method, url, **kwargs):
        captured["headers"] = kwargs.get("headers", {})
        return FakeDownloadResponse(b"a-new-full-response", status_code=200)

    monkeypatch.setattr(stream_download.httpx, "stream", fake_stream)

    with pytest.raises(RuntimeError, match="does not support byte-range resume"):
        stream_download.download_stream_to_file(
            "https://example.test/movie.mkv",
            str(target),
            preserve_partial_on_unsupported_range=True,
        )

    assert captured["headers"]["Range"] == "bytes=0-"
    assert partial.read_bytes() == b"already-downloaded"
    assert not target.exists()


def test_download_stream_to_file_preserves_series_partial_when_source_ignores_range(
    tmp_path, monkeypatch
):
    """Regression: a series episode (.mkv) must keep its existing
    .part bytes when the upstream server returns 200 instead of 206.
    The pre-fix code fell through to ``mode="wb"`` for series
    downloads and silently overwrote the partial file, making the
    user watch the download restart from byte zero on every retry.
    """
    monkeypatch.setattr(stream_download.settings, "MIN_COMPLETED_VIDEO_SIZE_MB", 0)
    target = tmp_path / "90 Day Fiance_s04e13.mkv"
    partial = tmp_path / "90 Day Fiance_s04e13.mkv.part"
    partial.write_bytes(b"partial-from-previous-run")
    partial_size = partial.stat().st_size
    captured = {}

    def fake_stream(method, url, **kwargs):
        captured["headers"] = kwargs.get("headers", {})
        # Server returns 200 with the FULL body — does not honour
        # the Range header. This is the case the user reported as
        # "episode 13 restarted from the beginning".
        return FakeDownloadResponse(b"full-new-body", status_code=200)

    monkeypatch.setattr(stream_download.httpx, "stream", fake_stream)

    with pytest.raises(RuntimeError, match="does not support byte-range resume"):
        # No preserve_partial_on_unsupported_range passed — the
        # default (True) must still protect series partials.
        stream_download.download_stream_to_file(
            "https://example.test/episode.mkv",
            str(target),
        )

    assert captured["headers"]["Range"] == "bytes=0-"
    assert partial.read_bytes() == b"partial-from-previous-run", (
        "series partial file must be preserved when the source ignores Range"
    )
    assert not target.exists()


def test_download_stream_to_file_raises_stall_error_when_chunks_stop(
    tmp_path, monkeypatch
):
    """A connection that delivers one chunk then takes too long for
    the next one must trip the in-loop stall check, raise
    ``StreamStallError`` and preserve the partial so the next stream
    can resume. The check sits in the loop body so it fires for any
    gap between chunks (the ``httpx.read`` timeout only fires on
    absolute silence from the server).
    """
    monkeypatch.setattr(stream_download.settings, "MIN_COMPLETED_VIDEO_SIZE_MB", 0)
    target = tmp_path / "Stalled.mkv"

    # Fast-forward the clock manually so the test does not actually
    # sleep. The body of ``iter_bytes`` advances ``fake_now`` past
    # ``stall_timeout`` on each yielded chunk, which is the gap the
    # production code measures.
    fake_now = {"value": 1000.0}

    def fake_monotonic():
        return fake_now["value"]

    monkeypatch.setattr(stream_download.time, "monotonic", fake_monotonic)
    monkeypatch.setattr(
        stream_download.time, "sleep", lambda seconds: fake_now.__setitem__("value", fake_now["value"] + seconds)
    )

    class _TwoChunkResponse:
        status_code = 200
        headers = {"content-length": "100"}

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def raise_for_status(self):
            return None

        def iter_bytes(self, chunk_size=8192):
            # First chunk arrives at t=1000.
            yield b"a" * 32
            # Simulate the network going idle for 30 s (longer than
            # the 5 s ``stall_timeout`` we pass to the downloader).
            fake_now["value"] += 30.0
            # The next yield is the second chunk. The downloader
            # checks the gap from the previous chunk (t=1000) to
            # ``now`` (t=1030) at the top of this iteration, which
            # is exactly 30 s — the stall check fires and the
            # downloader raises ``StreamStallError`` before we even
            # need the next ``yield`` to run.
            yield b"b" * 32

    monkeypatch.setattr(
        stream_download.httpx,
        "stream",
        lambda *a, **kw: _TwoChunkResponse(),
    )

    with pytest.raises(stream_download.StreamStallError, match="No new bytes"):
        stream_download.download_stream_to_file(
            "https://example.test/stalled.mkv",
            str(target),
            stall_timeout=5.0,
        )

    # The .part must survive so the next run can resume from the
    # 32 bytes we did receive.
    assert (tmp_path / "Stalled.mkv.part").exists()
    assert (tmp_path / "Stalled.mkv.part").stat().st_size == 32


def test_download_stream_to_file_legacy_opt_out_still_truncates_partial(
    tmp_path, monkeypatch
):
    """Setting ``preserve_partial_on_unsupported_range=False`` keeps
    the legacy behaviour for callers that explicitly want to discard
    the partial and re-download from byte zero. Documented but
    discouraged.
    """
    monkeypatch.setattr(stream_download.settings, "MIN_COMPLETED_VIDEO_SIZE_MB", 0)
    monkeypatch.setattr(stream_download.settings, 'VALIDATE_DOWNLOAD_STRUCTURE', False)
    target = tmp_path / "Legacy.mkv"
    partial = tmp_path / "Legacy.mkv.part"
    partial.write_bytes(b"old-partial")

    def fake_stream(method, url, **kwargs):
        return FakeDownloadResponse(b"new-full-body", status_code=200)

    monkeypatch.setattr(stream_download.httpx, "stream", fake_stream)

    stream_download.download_stream_to_file(
        "https://example.test/legacy.mkv",
        str(target),
        preserve_partial_on_unsupported_range=False,
    )

    # The .part was overwritten with the new body and renamed to the
    # final file. The previous "old-partial" bytes are gone.
    assert target.read_bytes() == b"new-full-body"
    assert not partial.exists()


def test_download_stream_to_file_rejects_tiny_response_before_writing(tmp_path, monkeypatch):
    monkeypatch.setattr(stream_download.settings, "MIN_COMPLETED_VIDEO_SIZE_MB", 100)
    target = tmp_path / "episode.mkv"

    def fake_stream(method, url, **kwargs):
        return FakeDownloadResponse(
            b"RealDebrid says this video is unavailable",
            headers={"content-length": "42", "content-type": "video/mp4"},
        )

    monkeypatch.setattr(stream_download.httpx, "stream", fake_stream)

    with pytest.raises(stream_download.InvalidVideoDownloadError, match="only 42 bytes"):
        stream_download.download_stream_to_file("https://example.test/error.mp4", str(target))

    assert not target.exists()
    assert not (tmp_path / "episode.mkv.part").exists()


def test_download_stream_to_file_rejects_text_error_response(tmp_path, monkeypatch):
    monkeypatch.setattr(stream_download.settings, "MIN_COMPLETED_VIDEO_SIZE_MB", 100)
    target = tmp_path / "episode.mkv"

    def fake_stream(method, url, **kwargs):
        return FakeDownloadResponse(
            b"{\"error\":\"not available\"}",
            headers={"content-length": "25", "content-type": "application/json"},
        )

    monkeypatch.setattr(stream_download.httpx, "stream", fake_stream)

    with pytest.raises(stream_download.InvalidVideoDownloadError, match="application/json"):
        stream_download.download_stream_to_file("https://example.test/error", str(target))

    assert not target.exists()
    assert not (tmp_path / "episode.mkv.part").exists()


def test_download_stream_to_file_translates_read_timeout_to_stall_error(tmp_path, monkeypatch):
    """When httpx's read timeout fires (the local torrent proxy has no
    peers and the body has stalled), ``download_stream_to_file`` must
    raise ``StreamStallError`` and preserve the partial file so the
    next attempt can resume from the bytes we already received,
    instead of hanging for the full 5-minute request timeout and
    forcing the user to restart from zero.

    Regression: 90 Day Fiance S12E08 was stuck on "waiting for
    download" for many minutes because the local torrent proxy found
    the info hash but had no peers, and the download kept blocking on
    ``iter_bytes`` until httpx's full request timeout fired.  The fix
    threads a per-chunk ``read`` timeout through to httpx and
    translates the resulting ``ReadTimeout`` into a domain-specific
    ``StreamStallError`` so the caller can fall through to the next
    stream in the queue.
    """
    import threading
    from py_stremio.components.download import stream_download

    monkeypatch.setattr(stream_download.settings, "MIN_COMPLETED_VIDEO_SIZE_MB", 0)
    target = tmp_path / "episode.mkv"
    first_chunk = b"x" * 4096  # Above the 1-byte minimum so we get past the
                              # "sizing" phase and into the steady read loop.

    stall_event = threading.Event()
    captured_timeout = {"value": None}

    def fake_stream(method, url, **kwargs):
        captured_timeout["value"] = kwargs.get("timeout")
        return _StallingResponse(
            first_chunk=first_chunk,
            headers={"content-length": "100000", "content-type": "video/mp4"},
            total_size=100000,
            stall_event=stall_event,
        )

    monkeypatch.setattr(stream_download.httpx, "stream", fake_stream)

    with pytest.raises(stream_download.StreamStallError):
        stream_download.download_stream_to_file(
            "https://example.test/stall",
            str(target),
            stall_timeout=0.5,
        )
    # Unblock the test fixture's stall_event so the request thread can
    # exit cleanly even if anything keeps a reference to the response.
    stall_event.set()
    # The stall timeout must be applied as httpx's read timeout so the
    # body read aborts within the configured window, not the 5-minute
    # request timeout.
    assert captured_timeout["value"] is not None
    assert getattr(captured_timeout["value"], "read", None) == 0.5
    # The .part file must SURVIVE the stall so the next attempt can
    # resume from the 4096 bytes we did receive. Dropping the partial
    # on every stall is what caused the user-reported "lost the last
    # file ... now it is starting from 0" loop on 90 Day: The Single
    # Life S03E13.
    assert (tmp_path / "episode.mkv.part").exists()
    assert (tmp_path / "episode.mkv.part").stat().st_size == len(first_chunk)


def test_download_stream_to_file_preserves_existing_partial_on_text_error_response(
    tmp_path, monkeypatch
):
    """Regression: an upstream that returns text/html (RD error page,
    captcha wall, dead resolver) for a stream we were already
    partially downloading must NOT cause the existing ``.part`` to be
    wiped. The pre-fix code called ``_delete_invalid_download`` in the
    pre-write response check, which unlinked the partial the user
    had already paid bandwidth for. The fix leaves the ``.part`` on
    disk so the next stream in the queue can resume it.
    """
    monkeypatch.setattr(stream_download.settings, "MIN_COMPLETED_VIDEO_SIZE_MB", 100)
    target = tmp_path / "90 Day Single Life_s03e13.mkv"
    partial = tmp_path / "90 Day Single Life_s03e13.mkv.part"
    partial.write_bytes(b"previously-downloaded-bytes")

    def fake_stream(method, url, **kwargs):
        # status_code=206 so the existing partial is treated as a
        # valid resume target (the server honoured the Range header
        # but the body is an error page, not a video).
        return FakeDownloadResponse(
            b"<html>error</html>",
            headers={"content-length": "17", "content-type": "text/html"},
            status_code=206,
        )

    monkeypatch.setattr(stream_download.httpx, "stream", fake_stream)

    with pytest.raises(stream_download.InvalidVideoDownloadError, match="text/html"):
        stream_download.download_stream_to_file("https://example.test/error", str(target))

    assert not target.exists()
    assert partial.read_bytes() == b"previously-downloaded-bytes", (
        "existing .part bytes must survive an invalid content-type response"
    )


def test_download_stream_to_file_preserves_existing_partial_on_tiny_response(
    tmp_path, monkeypatch
):
    """Regression: a stream that advertises a Content-Length below
    ``MIN_COMPLETED_VIDEO_SIZE_MB`` must not wipe the partial already
    on disk. The next attempt will reuse the partial bytes instead
    of forcing a full re-download.
    """
    monkeypatch.setattr(stream_download.settings, "MIN_COMPLETED_VIDEO_SIZE_MB", 100)
    target = tmp_path / "episode.mkv"
    partial = tmp_path / "episode.mkv.part"
    partial.write_bytes(b"x" * 2048)

    def fake_stream(method, url, **kwargs):
        # status_code=206 so the range check passes and the
        # content-length check is what triggers the failure.
        return FakeDownloadResponse(
            b"too small",
            headers={"content-length": "8", "content-type": "video/mp4"},
            status_code=206,
        )

    monkeypatch.setattr(stream_download.httpx, "stream", fake_stream)

    with pytest.raises(stream_download.InvalidVideoDownloadError, match="only 2056 bytes"):
        stream_download.download_stream_to_file("https://example.test/tiny", str(target))

    assert not target.exists()
    assert partial.stat().st_size == 2048, (
        "existing .part bytes must survive a too-small response"
    )


def test_download_stream_to_file_preserves_existing_partial_on_content_length_mismatch(
    tmp_path, monkeypatch
):
    """Regression: when the server promises more bytes than it sends
    (premature close, spoofed Content-Length, truncated torrent
    payload), the partial already on disk must be preserved so the
    next attempt can resume. Pre-fix this code path also called
    ``_delete_invalid_download`` and forced a restart from zero.
    """
    import threading
    from py_stremio.components.download import stream_download as sd

    monkeypatch.setattr(sd.settings, "MIN_COMPLETED_VIDEO_SIZE_MB", 0)
    target = tmp_path / "90 Day Single Life_s03e13.mkv"
    partial = tmp_path / "90 Day Single Life_s03e13.mkv.part"
    partial.write_bytes(b"a" * 1024)

    class _TruncatedResponse:
        status_code = 206
        headers = {"content-length": "10000", "content-type": "video/mp4", "content-range": "bytes 0-9999/10000"}

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def raise_for_status(self):
            return None

        def iter_bytes(self, chunk_size=8192):
            yield b'a' * 1024
            yield b"b" * 2048

    monkeypatch.setattr(sd.httpx, "stream", lambda *a, **kw: _TruncatedResponse())

    with pytest.raises(sd.InvalidVideoDownloadError, match="sent only"):
        sd.download_stream_to_file("https://example.test/truncated", str(target))

    assert not target.exists()
    assert partial.exists()
    # The new bytes are appended on top of the previous 1024, so the
    # .part grows to 1024 + 2048 = 3072 bytes.
    assert partial.stat().st_size == 1024 + 2048, (
        "existing .part bytes must survive a content-length mismatch"
    )


def test_parse_streams_extracts_hash_and_file_idx_from_torrentio_rd_proxy_url():
    addon = UrlAddon("https://torrentio.strem.fun")
    streams = addon.parse_streams([
        {
            "name": "[RD+] Torrentio\n1080p",
            "title": "Show.S01E01.1080p.mkv",
            "url": "https://torrentio.strem.fun/resolve/realdebrid/SECRET/"
                   "106e91b93321f9c8aeeeb32ea6c92317327e7b3b/null/7/Show.mkv",
            "behaviorHints": {
                "bingeGroup": "torrentio|106e91b93321f9c8aeeeb32ea6c92317327e7b3b",
                "filename": "Show.S01E01.1080p.mkv",
            },
        }
    ])

    assert streams[0].info_hash == "106e91b93321f9c8aeeeb32ea6c92317327e7b3b"
    assert streams[0].file_idx == 7


def test_parse_streams_drops_hls_manifest_with_notWebReady():
    """HDHub and similar addons return notWebReady HLS playlists whose
    body is a 480-byte #EXTM3U playlist — not a downloadable file. The
    downloader must skip these so the retry queue does not waste a pass
    on a manifest that fails size validation."""

    addon = UrlAddon("https://hdhub.thevolecitor.qzz.io")

    streams = addon.parse_streams([
        {
            "name": "Hdhub CJ 1080p",
            "title": "90 Day Fiance S5E1 1080p",
            "url": "http://hdhub.thevolecitor.qzz.io/resolve/cj/tmdb/90046/1080p.m3u8",
            "behaviorHints": {"notWebReady": True, "bingeGroup": "cinejoy-90046"},
        },
        {
            "name": "Hdhub CJ 720p",
            "title": "90 Day Fiance S5E1 720p",
            "url": "http://hdhub.thevolecitor.qzz.io/resolve/cj/tmdb/90046/720p.m3u8",
            "behaviorHints": {"notWebReady": True, "bingeGroup": "cinejoy-90046"},
        },
        {
            # Donation nag row — already filtered without URL.
            "name": "Donation needed.",
        },
    ])

    assert streams == [], "notWebReady HLS manifests must be filtered out"


def test_parse_streams_keeps_mp4_even_when_notWebReady():
    """A notWebReady MP4 (rare but possible — some addons tag debrid-only
    direct files with this hint) must NOT be filtered, only HLS manifests."""

    addon = UrlAddon("https://example.test")

    streams = addon.parse_streams([
        {
            "name": "DebridOnly 1080p",
            "title": "Show.S01E01.1080p.mkv",
            "url": "https://example.test/video.mkv",
            "behaviorHints": {"notWebReady": True},
        },
    ])

    assert len(streams) == 1
    assert streams[0].url == "https://example.test/video.mkv"


def test_parse_streams_prefers_explicit_info_hash_and_file_idx():
    addon = UrlAddon("https://example.test")
    streams = addon.parse_streams([
        {
            "name": "Direct",
            "url": "https://example.test/video.mkv",
            "infoHash": "abc123",
            "fileIdx": "4",
        }
    ])

    assert streams[0].info_hash == "abc123"
    assert streams[0].file_idx == 4


def test_parse_streams_extracts_imdb_id_and_seeders():
    addon = UrlAddon("https://example.test")
    streams = addon.parse_streams([
        {
            "name": "Direct",
            "url": "https://example.test/video.mkv",
            "title": "One.Piece.S31E01.1080p.mkv",
            "seeders": "42",
            "behaviorHints": {"imdbId": "tt0388629"},
        }
    ])

    assert streams[0].seeders == 42
    assert streams[0].imdb_id == "tt0388629"


def test_parse_streams_preserves_tracker_sources_for_local_torrent_proxy():
    addon = UrlAddon("https://torrentsdb.com")
    streams = addon.parse_streams([
        {
            "name": "TorrentsDB\n1080p",
            "infoHash": "a480e87c450a7f581e771a00f28ea95f8db25e0a",
            "fileIdx": 0,
            "sources": [
                "tracker:udp://tracker.opentrackr.org:1337/announce",
                "tracker:udp://open.stealth.si:80/announce",
                "dht:opentrackr.org",
            ],
        }
    ])

    assert streams[0].sources == [
        "tracker:udp://tracker.opentrackr.org:1337/announce",
        "tracker:udp://open.stealth.si:80/announce",
        "dht:opentrackr.org",
    ]


def test_build_torrent_proxy_url_includes_tracker_sources():
    stream = StreamInfo(
        name="TorrentsDB\n1080p",
        info_hash="a480e87c450a7f581e771a00f28ea95f8db25e0a",
        file_idx=0,
        sources=[
            "tracker:udp://tracker.opentrackr.org:1337/announce",
            "tracker:udp://open.stealth.si:80/announce",
            "dht:opentrackr.org",
        ],
    )

    url = stream_download.build_torrent_proxy_url("http://127.0.0.1:11470/", stream)

    assert url.startswith("http://127.0.0.1:11470/a480e87c450a7f581e771a00f28ea95f8db25e0a/0?")
    assert "tr=tracker%3Audp%3A%2F%2Ftracker.opentrackr.org%3A1337%2Fannounce" in url
    assert "tr=tracker%3Audp%3A%2F%2Fopen.stealth.si%3A80%2Fannounce" in url
    assert "tr=dht%3Aopentrackr.org" in url


def test_resolve_real_debrid_proxy_url_timeout_logs_and_falls_back(monkeypatch):
    """RD proxy timeouts should not crash because of stale refactor imports."""
    logged = []

    def fake_get(*args, **kwargs):
        request = httpx.Request("GET", args[0])
        raise httpx.ReadTimeout("The read operation timed out", request=request)

    monkeypatch.setattr(stream_download.httpx, "get", fake_get)
    monkeypatch.setattr(
        "py_stremio.components.errors.error_logger.log_error",
        lambda context, exception, details="": logged.append((context, type(exception), details)),
    )

    url = "https://torrentio.strem.fun/resolve/realdebrid/SECRET/hash/null/0/file.mkv"

    assert stream_download.resolve_real_debrid_proxy_url(url) is None
    assert logged == [("resolve_rd_proxy", httpx.ReadTimeout, url)]


class FakeStreamInfo:
    """Minimal StreamInfo-like object for testing title matching."""
    def __init__(self, title="", name="", filename=""):
        self.title = title
        self.name = name
        self.filename = filename


# Tests for _matches_show_title removed:
# The helper function was removed along with _filter_streams_by_title because
# title matching caused false rejections. The IMDb ID is the authoritative identifier.


class TestDetectLanguages:
    """Unit tests for the _detect_languages helper."""

    def test_detects_english(self):
        found = stream_download._detect_languages("1080p WEBRip x264 English AC3")
        assert "english" in found

    def test_detects_russian_cyrillic(self):
        found = stream_download._detect_languages("1080p WEBRip x264 Русский AC3")
        assert "russian" in found

    def test_detects_russian_latin(self):
        found = stream_download._detect_languages("S01E01 1080p Russian AAC")
        assert "russian" in found

    def test_detects_multi(self):
        found = stream_download._detect_languages("S01E01 1080p Multi Audio AAC")
        assert "multi" in found

    def test_detects_no_language(self):
        found = stream_download._detect_languages("S01E01 1080p WEBRip x264 AAC")
        assert found == set()

    def test_detects_multiple_languages(self):
        found = stream_download._detect_languages("English + Spanish Dual Audio")
        assert "english" in found
        assert "spanish" in found

    def test_detects_russian_cyrillic_text(self):
        """Title in Cyrillic should be detected as Russian."""
        found = stream_download._detect_languages(
            "Закусочная Боба / Bob's Burgers / Сезон: 13 / Серии: 1-22 из 22"
        )
        assert "russian" in found

    def test_detects_cyrillic_with_english_text(self):
        """Mixed Cyrillic+English should still detect Russian."""
        found = stream_download._detect_languages(
            "русская озвучка Bob's Burgers S13E01"
        )
        assert "russian" in found

    def test_no_false_positive_on_pure_latin(self):
        """Pure Latin text should not falsely detect Russian."""
        found = stream_download._detect_languages(
            "Bob's Burgers S13E01 1080p WEB-DL x264 English"
        )
        assert "russian" not in found


class TestFilterStreamsByLanguage:
    """Integration tests for filter_streams_by_language."""

    def make_stream(self, title: str, name: str = "Torrentio RD") -> StreamInfo:
        return StreamInfo(name=name, title=title, url="https://example.test/video.mkv")

    def test_keeps_english_stream(self, monkeypatch):
        monkeypatch.setattr(
            stream_download.settings, "PREFERRED_LANGUAGES", ["english"]
        )
        streams = [self.make_stream("1080p WEBRip x264 English AC3 5.1")]
        result = stream_download.filter_streams_by_language(streams)
        assert len(result) == 1

    def test_keeps_russian_stream(self, monkeypatch):
        monkeypatch.setattr(
            stream_download.settings, "PREFERRED_LANGUAGES", ["english"]
        )
        streams = [self.make_stream("1080p WEBRip x264 Русский AC3 5.1")]
        result = stream_download.filter_streams_by_language(streams)
        assert len(result) == 1

    def test_keeps_russian_rus_marker(self, monkeypatch):
        """'rus.' marker should not discard potentially usable streams."""
        monkeypatch.setattr(
            stream_download.settings, "PREFERRED_LANGUAGES", ["english"]
        )
        streams = [self.make_stream("1080p WEBRip x264 Rus. AC3 5.1")]
        result = stream_download.filter_streams_by_language(streams)
        assert len(result) == 1

    def test_filters_russian_ru_bracket_passes_without_aggressive_ru_pattern(self, monkeypatch):
        """'[RU]' is no longer a reliable Russian marker — too many false positives
        from release group names and abbreviations. Only 'rus', 'russian', 'rudub',
        and cyrillic are used now."""
        monkeypatch.setattr(
            stream_download.settings, "PREFERRED_LANGUAGES", ["english"]
        )
        streams = [self.make_stream("Show S01E01 1080p WEBRip [RU] AC3")]
        result = stream_download.filter_streams_by_language(streams)
        assert len(result) == 1

    def test_keeps_russian_rudub_marker(self, monkeypatch):
        """'RuDub' marker should not discard potentially usable streams."""
        monkeypatch.setattr(
            stream_download.settings, "PREFERRED_LANGUAGES", ["english"]
        )
        streams = [self.make_stream("Show S01E01 1080p WEBRip RuDub x264")]
        result = stream_download.filter_streams_by_language(streams)
        assert len(result) == 1

    def test_keeps_cyrillic_title(self, monkeypatch):
        """Title with Cyrillic text should not be filtered before download attempts."""
        monkeypatch.setattr(
            stream_download.settings, "PREFERRED_LANGUAGES", ["english"]
        )
        streams = [self.make_stream(
            "Закусочная Боба / Bob's Burgers / Сезон: 13 / Серии: 1-22 из 22 [1080p] MVO"
        )]
        result = stream_download.filter_streams_by_language(streams)
        assert len(result) == 1

    def test_keeps_rd_cached_cyrillic_pack_when_filename_matches_english_target(self, monkeypatch):
        """Torrentio RD+ season packs can have Cyrillic pack metadata while the
        actual selected file is an English/Latin filename for the target episode.
        Do not discard those playable cached streams before resolution.
        """
        monkeypatch.setattr(
            stream_download.settings, "PREFERRED_LANGUAGES", ["english"]
        )
        stream = StreamInfo(
            name="[RD+] Torrentio\n1080p",
            title=(
                "Быть присяжным / Jury Duty / Сезон: 2 / Серии: 1-8 из 8 "
                "[2026 WEB-DL 1080p] MVO"
            ),
            filename="Jury.Duty.S02E05.1080p.WEBDL.RGzsRutracker.mkv",
            url="https://torrentio.strem.fun/resolve/realdebrid/key/hash/null/4/Jury.Duty.S02E05.1080p.WEBDL.RGzsRutracker.mkv",
            info_hash="5df1645cf455834a4c7cc686c3e9d481c755849f",
            file_idx=4,
        )
        result = stream_download.filter_streams_by_language([stream])
        assert result == [stream]

    def test_passes_english_stream_with_cyrillic_in_name(self, monkeypatch):
        """Addon name with non-language cyrillic shouldn't break English detection."""
        monkeypatch.setattr(
            stream_download.settings, "PREFERRED_LANGUAGES", ["english"]
        )
        streams = [StreamInfo(
            name="Torrentio",
            title="1080p WEBRip x264 English AC3 5.1",
            url="https://example.test/video.mkv",
        )]
        result = stream_download.filter_streams_by_language(streams)
        assert len(result) == 1

    def test_keeps_multi_language_stream(self, monkeypatch):
        monkeypatch.setattr(
            stream_download.settings, "PREFERRED_LANGUAGES", ["english"]
        )
        streams = [self.make_stream("1080p WEBRip Multi Audio AC3 5.1")]
        result = stream_download.filter_streams_by_language(streams)
        assert len(result) == 1

    def test_keeps_stream_with_no_language_info(self, monkeypatch):
        monkeypatch.setattr(
            stream_download.settings, "PREFERRED_LANGUAGES", ["english"]
        )
        streams = [self.make_stream("1080p WEBRip x264 AAC 5.1")]
        result = stream_download.filter_streams_by_language(streams)
        assert len(result) == 1

    def test_keeps_stream_with_russian_marker_even_if_english_is_detected(self, monkeypatch):
        """Russian markers can still include English audio; do not discard them."""
        monkeypatch.setattr(
            stream_download.settings, "PREFERRED_LANGUAGES", ["english"]
        )
        streams = [self.make_stream("The Russian S01E01 1080p WEBRip x264 English AAC")]
        result = stream_download.filter_streams_by_language(streams)
        assert len(result) == 1

    def test_skip_filtering_when_any_is_preferred(self, monkeypatch):
        monkeypatch.setattr(
            stream_download.settings, "PREFERRED_LANGUAGES", ["any"]
        )
        streams = [self.make_stream("1080p WEBRip x264 Русский AC3 5.1")]
        result = stream_download.filter_streams_by_language(streams)
        assert len(result) == 1

    def test_dual_language_including_english_passes(self, monkeypatch):
        monkeypatch.setattr(
            stream_download.settings, "PREFERRED_LANGUAGES", ["english"]
        )
        streams = [self.make_stream("English + French Dual Audio")]
        result = stream_download.filter_streams_by_language(streams)
        assert len(result) == 1

    def test_keeps_russian_even_when_english_is_also_marked(self, monkeypatch):
        """Russian/English dual releases are allowed because they may include English audio."""
        monkeypatch.setattr(
            stream_download.settings, "PREFERRED_LANGUAGES", ["english"]
        )
        streams = [self.make_stream("Bob's Burgers S13E01 1080p English Russian Dual Audio")]
        result = stream_download.filter_streams_by_language(streams)
        assert len(result) == 1

    def test_filters_russian_even_when_multi_audio_is_marked(self, monkeypatch):
        """Multi-audio releases marked only with '[RU]' are no longer blocked — the
        'ru' standalone pattern was too aggressive (release groups, abbreviations)."""
        monkeypatch.setattr(
            stream_download.settings, "PREFERRED_LANGUAGES", ["english"]
        )
        streams = [self.make_stream("Bob's Burgers S13E01 1080p Multi Audio [RU]")]
        result = stream_download.filter_streams_by_language(streams)
        assert len(result) == 1  # [RU] alone no longer triggers Russian filter

    def test_eng_marker_counts_as_english_preference(self, monkeypatch):
        monkeypatch.setattr(
            stream_download.settings, "PREFERRED_LANGUAGES", ["english"]
        )
        streams = [self.make_stream("Bob's Burgers S13E01 1080p WEB-DL ENG AAC")]
        result = stream_download.filter_streams_by_language(streams)
        assert len(result) == 1

    def test_can_use_download_config_languages_instead_of_global_settings(self, monkeypatch):
        monkeypatch.setattr(
            stream_download.settings, "PREFERRED_LANGUAGES", ["any"]
        )
        streams = [
            self.make_stream("Bob's Burgers S13E01 1080p Russian AAC"),
            self.make_stream("Bob's Burgers S13E01 1080p ENG AAC"),
            self.make_stream("Bob's Burgers S13E01 1080p French AAC"),
        ]
        result = stream_download.filter_streams_by_language(streams, preferred_languages=["english"])
        assert len(result) == 2
        assert "Russian" in result[0].title
        assert "ENG" in result[1].title

    def test_spanish_preferred_keeps_spanish_and_russian_but_filters_english_only(self, monkeypatch):
        monkeypatch.setattr(
            stream_download.settings, "PREFERRED_LANGUAGES", ["spanish"]
        )
        es = self.make_stream("1080p WEBRip x264 Español AC3 5.1")
        ru = self.make_stream("1080p WEBRip x264 Russian AC3 5.1")
        en = self.make_stream("1080p WEBRip x264 English AC3 5.1")
        result = stream_download.filter_streams_by_language([es, ru, en])
        assert result == [es, ru]


class TestSelectQualityStreamsWithLanguage:
    """Verify select_quality_streams applies language/media filtering."""

    def _make_stream(
        self,
        title: str,
        name: str = "Torrentio",
        url: str | None = "https://dl.test",
        info_hash: str | None = None,
        file_idx: int | None = None,
        filename: str | None = None,
    ) -> StreamInfo:
        return StreamInfo(
            name=name,
            title=title,
            url=url,
            info_hash=info_hash,
            file_idx=file_idx,
            filename=filename,
        )

    def test_keeps_russian_with_english_default(self, monkeypatch):
        monkeypatch.setattr(
            stream_download.settings, "PREFERRED_LANGUAGES", ["english"]
        )
        streams = [
            self._make_stream("S01E01 1080p WEBRip Русский AAC"),
            self._make_stream("S01E01 1080p WEBRip English AAC"),
        ]
        result = stream_download.select_quality_streams(streams, "1080p")
        assert len(result) == 2
        assert "русский" in result[0].title.lower()
        assert "english" in result[1].title.lower()

    def test_keeps_russian_by_addon_name_too(self, monkeypatch):
        """Russian detected in stream.name is not a discard reason."""
        monkeypatch.setattr(
            stream_download.settings, "PREFERRED_LANGUAGES", ["english"]
        )
        streams = [
            self._make_stream("S01E01 1080p AAC", name="Torrentio Russian"),
            self._make_stream("S01E01 1080p AAC", name="Torrentio English"),
        ]
        result = stream_download.select_quality_streams(streams, "1080p")
        assert len(result) == 2
        assert "Russian" in result[0].name
        assert "English" in result[1].name

    def test_english_subtitles_do_not_satisfy_english_audio_preference(self, monkeypatch):
        monkeypatch.setattr(stream_download.settings, "PREFERRED_LANGUAGES", ["any"])
        french_audio = StreamInfo(
            name="Torrentio 1080p",
            title="Dexter.Resurrection.S02E05",
            url="https://dl.test/french.mkv",
            audio_tracks=[{"language": "fra"}],
            subtitle_tracks=[{"flag": "eng", "label": "English"}],
        )

        result = stream_download.select_quality_streams(
            [french_audio],
            "1080p",
            preferred_languages=[],
            preferred_audio_language="english",
            preferred_subtitle_languages=["english"],
            target_season=2,
            target_episode=5,
            title="Dexter Resurrection",
        )

        assert result == []

    def test_stream_must_match_audio_and_one_requested_subtitle(self, monkeypatch):
        monkeypatch.setattr(stream_download.settings, "PREFERRED_LANGUAGES", ["any"])
        english_audio_french_subtitles = StreamInfo(
            name="Torrentio 1080p",
            title="Dexter.Resurrection.S02E05",
            url="https://dl.test/french-subs.mkv",
            audio_tracks=[{"language": "eng"}],
            subtitle_tracks=[{"flag": "fre", "label": "French"}],
        )
        english_audio_subtitles = StreamInfo(
            name="Comet 1080p",
            title="Dexter.Resurrection.S02E05",
            url="https://dl.test/english.mkv",
            audio_tracks=[{"language": "eng"}],
            subtitle_tracks=[{"flag": "eng", "label": "English"}],
        )

        result = stream_download.select_quality_streams(
            [english_audio_french_subtitles, english_audio_subtitles],
            "1080p",
            preferred_languages=[],
            preferred_audio_language="english",
            preferred_subtitle_languages=["english", "spanish"],
            target_season=2,
            target_episode=5,
            title="Dexter Resurrection",
        )

        assert result == [english_audio_subtitles]

    def test_target_episode_filter_removes_unrelated_bobs_burgers_movie(self, monkeypatch):
        monkeypatch.setattr(
            stream_download.settings, "PREFERRED_LANGUAGES", ["english"]
        )
        movie = self._make_stream(
            "The.Bobs.Burgers.Movie.2022.2160p.UHD.BluRay.x265"
        )
        episode = self._make_stream(
            "Bobs Burgers S13 1080p WEB-DL Bobs.Burgers.S13E13.mkv",
            url=None,
            info_hash="abc123",
            file_idx=12,
        )
        result = stream_download.select_quality_streams(
            [movie, episode],
            "1080p",
            target_season=13,
            target_episode=13,
        )
        assert result == [episode]

    def test_target_episode_filter_uses_behavior_hint_filename(self, monkeypatch):
        monkeypatch.setattr(
            stream_download.settings, "PREFERRED_LANGUAGES", ["english"]
        )
        episode = self._make_stream(
            "[RD] Torz 1080p",
            filename="Bobs.Burgers.S13E20.1080p.WEB-DL.mkv",
        )
        result = stream_download.select_quality_streams(
            [episode],
            "1080p",
            target_season=13,
            target_episode=20,
        )
        assert result == [episode]

    def test_target_episode_filter_removes_advisory_addon_messages(self, monkeypatch):
        monkeypatch.setattr(
            stream_download.settings, "PREFERRED_LANGUAGES", ["english"]
        )
        advisory = self._make_stream(
            "ℹ Kindly configure this addon to access streams.",
            url="https://addon.example/playback/not-a-video",
        )
        episode = self._make_stream(
            "Bobs.Burgers.S13E13.1080p.WEB-DL.mkv",
            url=None,
            info_hash="def456",
            file_idx=12,
        )
        result = stream_download.select_quality_streams(
            [advisory, episode],
            "1080p",
            target_season=13,
            target_episode=13,
        )
        assert result == [episode]
    def test_target_episode_filter_rejects_wrong_movie_with_generated_episode_suffix(self, monkeypatch):
        monkeypatch.setattr(
            stream_download.settings, "PREFERRED_LANGUAGES", ["any"]
        )
        wrong_movie = self._make_stream(
            "Na.Mira.2022.1080p.WEB-DL.x264.DUAL",
            name="[RD] GuIndex WEB-DL",
            filename="Na.Mira.2022.1080p.WEB-DL.x264.DUAL 2.24 GB E05 - starck_filmes",
        )

        result = stream_download.select_quality_streams(
            [wrong_movie],
            "1080p",
            target_season=2,
            target_episode=5,
            title="Jury Duty Presents",
        )

        assert result == []


class TestSearchCrossValidation:
    """Defend against wrong-show downloads.

    Addons occasionally return streams whose episode numbers happen to
    match the request but whose show content is completely unrelated
    (e.g. South Park returned for a One Piece query).  Two signals are
    checked together: IMDB ID cross-validation rejects streams whose
    metadata IMDB ID does not match the target, and show-title
    containment rejects streams whose release name does not contain the
    show title.  Together they ensure that even loose addons can not
    leak wrong content past the filter.
    """

    def _make_stream(
        self,
        title: str,
        name: str = "Torrentio",
        url: str | None = "https://dl.test",
        imdb_id: str | None = None,
    ) -> StreamInfo:
        return StreamInfo(
            name=name,
            title=title,
            url=url,
            imdb_id=imdb_id,
        )

    def test_rejects_stream_with_mismatched_imdb_id(self):
        """Streams whose metadata IMDB ID is set but does not match are rejected."""
        wrong_show = self._make_stream(
            "South.Park.S01E01.1080p.WEB-DL.mkv",
            imdb_id="tt0121955",  # South Park
        )
        result = stream_download._filter_streams_by_target_episode(
            [wrong_show],
            target_season=1,
            target_episode=1,
            title="One Piece",
            target_imdb_id="tt0388629",  # One Piece
        )
        assert result == []

    def test_keeps_stream_with_matching_imdb_id(self):
        """Streams whose metadata IMDB ID matches the target pass."""
        target = self._make_stream(
            "One.Piece.S31E01.1080p.WEB-DL.mkv",
            imdb_id="tt0388629",
        )
        result = stream_download._filter_streams_by_target_episode(
            [target],
            target_season=31,
            target_episode=1,
            title="One Piece",
            target_imdb_id="tt0388629",
        )
        assert result == [target]

    def test_keeps_stream_without_imdb_id_when_target_set(self):
        """Streams without metadata IMDB ID are kept (defensive default).

        Many addons don't include imdb_id on stream objects.  We allow
        those through and rely on title containment + post-download
        validation as the second line of defense.
        """
        stream_without_imdb = self._make_stream(
            "One.Piece.S31E01.1080p.WEB-DL.mkv",
            imdb_id=None,
        )
        result = stream_download._filter_streams_by_target_episode(
            [stream_without_imdb],
            target_season=31,
            target_episode=1,
            title="One Piece",
            target_imdb_id="tt0388629",
        )
        assert result == [stream_without_imdb]

    def test_rejects_wrong_show_with_matching_episode_numbers(self):
        """South Park S31E01 must not pass for a One Piece S31E1 query."""
        south_park = self._make_stream(
            "South.Park.S31E01.1080p.WEB-DL.mkv",
            imdb_id="tt0121955",
        )
        cop_show = self._make_stream(
            "COPS.S31E01.1080p.WEB-DL.mkv",
            imdb_id="tt0080317",
        )
        result = stream_download.select_quality_streams(
            [south_park, cop_show],
            "1080p",
            target_season=31,
            target_episode=1,
            title="One Piece",
            target_imdb_id="tt0388629",
        )
        assert south_park not in result
        assert cop_show not in result

    def test_title_check_normalizes_dots_in_stream_filename(self):
        """Stream titles like 'one.piece.s31e01' must match 'One Piece'."""
        target = self._make_stream(
            "one.piece.s31e01.1080p.web-dl.mkv",
        )
        result = stream_download.select_quality_streams(
            [target],
            "1080p",
            target_season=31,
            target_episode=1,
            title="One Piece",
        )
        assert result == [target]

    def test_title_check_allows_hyphen_variants(self):
        """Show-name matching tolerates dashes in the release name."""
        target = self._make_stream(
            "Bobs-Burgers.S13E13.1080p.WEB-DL.mkv",
        )
        result = stream_download.select_quality_streams(
            [target],
            "1080p",
            target_season=13,
            target_episode=13,
            title="Bobs Burgers",
        )
        assert result == [target]

    def test_title_check_rejects_completely_unrelated_show(self):
        """A stream whose release name does not contain the show title is rejected."""
        wrong = self._make_stream(
            "Random.S01E01.1080p.WEB-DL.mkv",
        )
        result = stream_download.select_quality_streams(
            [wrong],
            "1080p",
            target_season=1,
            target_episode=1,
            title="One Piece",
        )
        assert result == []

    def test_target_mismatch_addon_urls_flags_wrong_show_servers(self):
        wrong = self._make_stream(
            "South.Park.S31E01.1080p.WEB-DL.mkv",
            imdb_id="tt0121955",
        )
        wrong.addon_url = "https://bad-addon.test/manifest.json"
        result = stream_download.target_mismatch_addon_urls(
            [wrong],
            target_season=31,
            target_episode=1,
            title="One Piece",
            target_imdb_id="tt0388629",
        )
        assert result == ["https://bad-addon.test"]

    def test_imdb_id_check_does_not_block_when_no_target_imdb(self):
        """When no target IMDB is known we don't reject streams for IMDB mismatch."""
        stream_with_unrelated_imdb = self._make_stream(
            "One.Piece.S31E01.1080p.WEB-DL.mkv",
            imdb_id="tt0121955",  # some other IMDB
        )
        result = stream_download._filter_streams_by_target_episode(
            [stream_with_unrelated_imdb],
            target_season=31,
            target_episode=1,
            title="One Piece",
            target_imdb_id=None,  # not known
        )
        # Falls back to title check; this stream would still pass it
        assert result == [stream_with_unrelated_imdb]

    def test_select_quality_streams_accepts_target_imdb_id_kwarg(self, monkeypatch):
        """select_quality_streams must accept and forward target_imdb_id."""
        monkeypatch.setattr(
            stream_download.settings, "PREFERRED_LANGUAGES", ["english"]
        )
        target = self._make_stream(
            "Bobs.Burgers.S13E13.1080p.WEB-DL.mkv",
            imdb_id="tt2225764",
        )
        result = stream_download.select_quality_streams(
            [target],
            "1080p",
            target_season=13,
            target_episode=13,
            title="Bobs Burgers",
            target_imdb_id="tt2225764",
        )
        assert result == [target]


class TestSearchAndDownloadIdFallback:
    """Verify the search-and-download uses both IMDB-based and title-based IDs."""

    def test_series_strategies_include_title_fallback(self):
        """When IMDB is available, the title-based strategy must still be tried
        if the IMDB-based strategy doesn't yield a successful download.
        """
        from py_stremio.components.stremio.stremio_client import search_and_download

        attempted_strategies = []

        def fake_resolve(title, imdb_id, season):
            return "tt0388629"  # known One Piece ID

        def fake_search_single_id(*, title, stremio_id, id_type, **kwargs):
            attempted_strategies.append(stremio_id)
            if "tt0388629" in stremio_id:
                return {"success": False, "error": "no streams", "working_urls": []}
            return {
                "success": True,
                "filename": "test.mkv",
                "quality": "1080p",
                "working_urls": [],
                "successful_url": "https://example.test",
            }

        import py_stremio.components.stremio.stremio_client as stremio_client
        monkey = __import__("pytest").MonkeyPatch()
        monkey.setattr(stremio_client, "_resolve_imdb_id", fake_resolve)
        monkey.setattr(stremio_client, "_search_single_id", fake_search_single_id)
        try:
            result = search_and_download(
                title="One Piece",
                season=22,
                episode=120,
            )
            # Both IMDB-based and title-based should have been attempted
            assert len(attempted_strategies) == 2
            assert any("tt0388629" in s for s in attempted_strategies)
            assert any("tt0388629" not in s for s in attempted_strategies)
            assert result.get("success") is True
        finally:
            monkey.undo()

    def test_movie_strategies_include_title_fallback(self):
        """Movies with a known IMDB ID must also fall back to title-based."""
        from py_stremio.components.stremio.stremio_client import search_and_download

        attempted_strategies = []

        def fake_resolve(title, imdb_id, season):
            return "tt2914114"  # some movie ID

        def fake_search_single_id(*, title, stremio_id, id_type, **kwargs):
            attempted_strategies.append((id_type, stremio_id))
            if "tt2914114" in stremio_id:
                return {"success": False, "error": "no streams", "working_urls": []}
            return {
                "success": True,
                "filename": "test.mkv",
                "quality": "720p",
                "working_urls": [],
                "successful_url": "https://example.test",
            }

        import py_stremio.components.stremio.stremio_client as stremio_client
        monkey = __import__("pytest").MonkeyPatch()
        monkey.setattr(stremio_client, "_resolve_imdb_id", fake_resolve)
        monkey.setattr(stremio_client, "_search_single_id", fake_search_single_id)
        try:
            result = search_and_download(
                title="Bob's Burgers Movie",
                content_type="movie",
            )
            assert len(attempted_strategies) == 2
            assert result.get("success") is True
        finally:
            monkey.undo()


class TestStreamInfoCarriesImdbId:
    """Verify the StreamInfo model carries IMDB IDs from addon responses."""

    def test_query_addon_parsing_extracts_imdb_id(self, monkeypatch):
        """query_addon_for_streams must propagate imdb_id from addon responses."""
        from py_stremio.components.addons.addon_search_service import (
            query_addon_for_streams,
        )

        fake_response = {
            "streams": [
                {
                    "name": "Comet 1080p",
                    "url": "https://example.test/video.mkv",
                    "title": "Show.S01E01.1080p.mkv",
                    "imdb_id": "tt1234567",
                },
            ]
        }

        def fake_addon_get(url, timeout=10):
            return fake_response

        monkeypatch.setattr(
            "py_stremio.components.addons.cloudscraper_client.addon_get",
            fake_addon_get,
        )

        streams = query_addon_for_streams(
            "https://example.test",
            "series",
            "tt1234567:1:1",
        )
        assert len(streams) == 1
        assert streams[0].imdb_id == "tt1234567"


class TestInfoHashOnlyStreamFiltering:
    """CIN and similar addons return info-hash streams whose name/title is
    a generic label (``"CIN 4K"``) with no show name or S/E pattern.
    The episode filter must still accept them when the request context
    is present, and reject them when it isn't.
    """

    def test_cin_infohash_stream_passes_for_correct_season_episode(self):
        """CIN-style info-hash stream is kept when the target S/E is supplied."""
        from py_stremio.components.addons.models import StreamInfo

        cin_stream = StreamInfo(
            name="CIN 4K",
            title=None,
            url=None,
            info_hash="598974fc04f0344822b34411a2d9f0a5219d47b1",
            file_idx=0,
            sources=[
                "tracker:udp://tracker.opentrackr.org:1337/announce",
                "dht:598974fc04f0344822b34411a2d9f0a5219d47b1",
            ],
            filename=None,
            addon_name="CIN",
            addon_url="https://cinnn.vercel.app/manifest.json",
        )
        result = stream_download.select_quality_streams(
            [cin_stream],
            "1080p",
            target_season=23,
            target_episode=3,
            title="One Piece",
            target_imdb_id="tt0388629",
        )
        assert result == [cin_stream]

    def test_cin_infohash_stream_rejected_when_no_target_season(self):
        """Without a target S/E the episode check can't validate, and the
        stream has no title signal — it should still pass (per the
        'no-signal' rule) because we have no contradicting evidence.
        """
        from py_stremio.components.addons.models import StreamInfo

        cin_stream = StreamInfo(
            name="CIN 4K",
            title=None,
            url=None,
            info_hash="598974fc04f0344822b34411a2d9f0a5219d47b1",
            file_idx=0,
            sources=["dht:598974fc04f0344822b34411a2d9f0a5219d47b1"],
            filename=None,
            addon_name="CIN",
            addon_url="https://cinnn.vercel.app/manifest.json",
        )
        result = stream_download._filter_streams_by_target_episode(
            [cin_stream],
            title="One Piece",
        )
        assert result == [cin_stream]

    def test_infohash_stream_with_wrong_title_still_rejected(self):
        """A stream with a contradicting show name must still be rejected,
        even when the metadata lacks a clear S/E token.
        """
        from py_stremio.components.addons.models import StreamInfo

        wrong = StreamInfo(
            name="South Park 1080p",
            title="South.Park.S23E03.1080p.WEB-DL.mkv",
            url="https://dl.test/file.mkv",
            addon_name="Bad",
        )
        result = stream_download._filter_streams_by_target_episode(
            [wrong],
            target_season=23,
            target_episode=3,
            title="One Piece",
        )
        assert result == []

    def test_cin_infohash_stream_with_release_group_passes(self):
        """CIN info-hash streams with a release-group token in the title
        (e.g. "MeGusta", "EDITH", "TRB") must still pass the filter.
        Release-group names are torrent technical metadata, not show
        names — they must not be treated as title signals that would
        cause the filter to reject the stream.

        Regression: 90 Day Fiance S12E8 was being rejected because the
        filter counted "MeGusta" as a show-title signal and then failed
        to find "90 Day Fiance" in the torrent description.
        """
        from py_stremio.components.addons.models import StreamInfo

        cin_stream = StreamInfo(
            name="CIN 📺 1080p",
            title="🧲 Torrent\n🎞️ x265\n💾 1.17 GB • 🌱 41\n🛠️ MeGusta",
            url=None,
            info_hash="8b71f3ea0ef0c3da4f7dc3cae58f9955e54c01db",
            file_idx=0,
            sources=["dht:8b71f3ea0ef0c3da4f7dc3cae58f9955e54c01db"],
            filename=None,
            addon_name="CIN",
            addon_url="https://cinnn.vercel.app/manifest.json",
        )
        result = stream_download.select_quality_streams(
            [cin_stream],
            "1080p",
            target_season=12,
            target_episode=8,
            title="90 Day Fiance",
            target_imdb_id="tt3469050",
        )
        assert result == [cin_stream]

    def test_accented_title_matches_unaccented_stream(self):
        """Title check must be diacritics-insensitive.

        Regression: 90 Day Fiance S12E8 was being rejected with
        "No downloadable streams found after filtering" when the
        user's folder title was "90 Day Fiancé" (with the é) because
        torrent release names drop the accent ("90.Day.Fiance"), so
        the substring match failed.  Most scene releases drop accents
        from foreign-language words, so the title comparison must
        normalise both sides.
        """
        from py_stremio.components.addons.models import StreamInfo

        kod_stream = StreamInfo(
            name="KOD | 720P",
            title="90.Day.Fiance.S12E08.720p.HEVC.x265-MeGusta\n👤 69 💾 780.34 MB ⚙️ TorrentGalaxy",
            info_hash="01c477b01ed57fecb3e4673ed3711a1e3053b986",
            file_idx=0,
            filename="90.Day.Fiance.S12E08.720p.HEVC.x265-MeGusta.mkv",
            addon_name="KOD",
            addon_url="https://kod-three.vercel.app/manifest.json",
        )
        for title in (
            "90 Day Fiancé",
            "90 day fiancé",
            "90 Day FIANCÉ",
            "90  Day  Fiancé",  # double spaces
            " 90 Day Fiancé ",  # surrounding whitespace
        ):
            result = stream_download.select_quality_streams(
                [kod_stream],
                "1080p",
                target_season=12,
                target_episode=8,
                title=title,
                target_imdb_id="tt3469050",
            )
            assert result == [kod_stream], f"title={title!r} got {len(result)} streams"

    def test_colon_in_library_title_matches_dotted_release_name(self):
        """A title colon must not reject a valid scene-style release name.

        Regression: Meteor returned a verified, playable S05E01 stream for
        ``90 Day Fiancé: The Other Way`` but the title filter rejected it
        because the release used ``90.Day.Fiance.The.Other.Way``.
        """
        meteor_stream = StreamInfo(
            name="[RD] Meteor",
            title="90.Day.Fiance.The.Other.Way.S05E01.XviD-AFG",
            url="https://example.com/episode.mp4",
            filename="90.Day.Fiance.The.Other.Way.S05E01.XviD-AFG.avi",
            addon_name="MeteorForTheWeebs",
            addon_url="https://meteorfortheweebs.midnightignite.me",
        )

        result = stream_download.select_quality_streams(
            [meteor_stream],
            "1080p",
            preferred_languages=["english"],
            target_season=5,
            target_episode=1,
            title="90 Day Fiancé: The Other Way",
            target_imdb_id="tt9170070",
        )

        assert result == [meteor_stream]

    def test_accented_wrong_show_still_rejected(self):
        """Diacritics-insensitive title matching must not weaken the
        wrong-show defense.  An accented title for a show that is NOT
        present in the stream text must still cause the stream to be
        rejected.
        """
        from py_stremio.components.addons.models import StreamInfo

        op_stream = StreamInfo(
            name="KOD | 720P",
            title="One.Piece.S12E08.720p.HEVC.x265-MeGusta",
            info_hash="abc",
            file_idx=0,
            filename="One.Piece.S12E08.720p.HEVC.x265-MeGusta.mkv",
            addon_name="KOD",
            addon_url="https://kod-three.vercel.app/manifest.json",
        )
        # "90 Day Fiancé" should NOT match "One Piece"
        result = stream_download.select_quality_streams(
            [op_stream],
            "1080p",
            target_season=12,
            target_episode=8,
            title="90 Day Fiancé",
            target_imdb_id="tt3469050",
        )
        assert result == []


class TestQualityPriorityFilter:
    """Verify the configured quality priority (preferred + fallbacks) is
    respected by ``select_quality_streams`` and the ``allow_higher`` /
    ``allow_lower`` flags filter or rerank streams accordingly.

    Regression: 4K-only movies (e.g. ``Michael`` tt11378946) used to be
    silently picked despite the user having ``preferred: 1080p`` and
    ``allow_higher: false`` because the legacy sort always ranked 4K
    first regardless of the configured quality.
    """

    def _make_stream(
        self,
        title: str,
        name: str = "Torrentio",
        url: str | None = "https://dl.test",
        info_hash: str | None = None,
        file_idx: int | None = None,
        filename: str | None = None,
    ) -> StreamInfo:
        return StreamInfo(
            name=name,
            title=title,
            url=url,
            info_hash=info_hash,
            file_idx=file_idx,
            filename=filename,
        )

    def test_4k_filtered_when_allow_higher_false(self, monkeypatch):
        """1080p preferred with allow_higher=False must drop 4K streams."""
        monkeypatch.setattr(
            stream_download.settings, "PREFERRED_LANGUAGES", ["english"]
        )
        four_k = self._make_stream("Michael.2026.2160p.UHD.BluRay.x265-GROUP")
        ten_eighty = self._make_stream("Michael.2026.1080p.BluRay.x264-GROUP")
        result = stream_download.select_quality_streams(
            [four_k, ten_eighty],
            "1080p",
            quality_fallbacks=["720p", "480p"],
            allow_higher=False,
            allow_lower=True,
            title="Michael",
            target_imdb_id="tt11378946",
        )
        assert four_k not in result
        assert ten_eighty in result

    def test_4k_filtered_when_only_4k_available(self, monkeypatch):
        """With only 4K streams and allow_higher=False, the result is empty
        (the user must opt in to 4K by setting allow_higher=True)."""
        monkeypatch.setattr(
            stream_download.settings, "PREFERRED_LANGUAGES", ["english"]
        )
        four_k_1 = self._make_stream("Michael.2026.2160p.UHD.BluRay.x265-A")
        four_k_2 = self._make_stream("Michael.2026.4K.WEB-DL.DV.HDR-GROUP")
        result = stream_download.select_quality_streams(
            [four_k_1, four_k_2],
            "1080p",
            quality_fallbacks=["720p", "480p"],
            allow_higher=False,
            allow_lower=True,
            title="Michael",
            target_imdb_id="tt11378946",
        )
        assert result == []

    def test_4k_kept_and_sorted_last_when_allow_higher_true(self, monkeypatch):
        """With allow_higher=True, 4K streams are kept and tried after
        all configured priorities (preferred + fallbacks)."""
        monkeypatch.setattr(
            stream_download.settings, "PREFERRED_LANGUAGES", ["english"]
        )
        four_k = self._make_stream("Michael.2026.2160p.UHD.BluRay.x265-GROUP")
        ten_eighty = self._make_stream("Michael.2026.1080p.BluRay.x264-GROUP")
        seven_twenty = self._make_stream("Michael.2026.720p.BluRay.x264-GROUP")
        result = stream_download.select_quality_streams(
            [four_k, seven_twenty, ten_eighty],
            "1080p",
            quality_fallbacks=["720p", "480p"],
            allow_higher=True,
            allow_lower=True,
            title="Michael",
            target_imdb_id="tt11378946",
        )
        assert result[0] is ten_eighty
        assert result[1] is seven_twenty
        assert result[-1] is four_k

    def test_priority_order_within_same_quality(self, monkeypatch):
        """1080p > 720p > 480p ordering must match the configured priority."""
        monkeypatch.setattr(
            stream_download.settings, "PREFERRED_LANGUAGES", ["english"]
        )
        four_eighty = self._make_stream("Show.S01E01.480p.WEB-DL")
        seven_twenty = self._make_stream("Show.S01E01.720p.WEB-DL")
        ten_eighty = self._make_stream("Show.S01E01.1080p.WEB-DL")
        # Pass in reverse-priority order to confirm sorting, not just filtering
        result = stream_download.select_quality_streams(
            [four_eighty, ten_eighty, seven_twenty],
            "1080p",
            quality_fallbacks=["720p", "480p"],
            allow_higher=False,
            allow_lower=True,
            target_season=1,
            target_episode=1,
            title="Show",
            target_imdb_id="tt0000001",
        )
        assert [s.title for s in result] == [
            "Show.S01E01.1080p.WEB-DL",
            "Show.S01E01.720p.WEB-DL",
            "Show.S01E01.480p.WEB-DL",
        ]

    def test_below_fallback_filtered_when_allow_lower_false(self, monkeypatch):
        """360p streams are filtered out when allow_lower=False and 360p
        is not in the configured fallbacks."""
        monkeypatch.setattr(
            stream_download.settings, "PREFERRED_LANGUAGES", ["english"]
        )
        three_sixty = self._make_stream("Show.S01E01.360p.WEB-DL")
        ten_eighty = self._make_stream("Show.S01E01.1080p.WEB-DL")
        result = stream_download.select_quality_streams(
            [three_sixty, ten_eighty],
            "1080p",
            quality_fallbacks=["720p", "480p"],
            allow_higher=False,
            allow_lower=False,
            target_season=1,
            target_episode=1,
            title="Show",
            target_imdb_id="tt0000001",
        )
        assert three_sixty not in result
        assert ten_eighty in result

    def test_unknown_quality_kept_with_allow_lower_true(self, monkeypatch):
        """Streams with no detectable quality are kept when at least one
        of allow_higher/allow_lower is true (no useful signal to filter)."""
        monkeypatch.setattr(
            stream_download.settings, "PREFERRED_LANGUAGES", ["english"]
        )
        unknown = self._make_stream("Show.S01E01.WEB-DL")  # no resolution marker
        ten_eighty = self._make_stream("Show.S01E01.1080p.WEB-DL")
        result = stream_download.select_quality_streams(
            [unknown, ten_eighty],
            "1080p",
            quality_fallbacks=["720p", "480p"],
            allow_higher=False,
            allow_lower=True,
            target_season=1,
            target_episode=1,
            title="Show",
            target_imdb_id="tt0000001",
        )
        assert ten_eighty in result
        assert unknown in result
        # 1080p is preferred, so it sorts before the unknown stream
        assert result[0] is ten_eighty

    def test_cin_4k_addon_label_does_not_filter_stream(self, monkeypatch):
        """The addon's display name (e.g. ``"CIN 4K"``) must not be used
        as a quality signal. CIN's info-hash streams are commonly tagged
        with the addon's quality category regardless of the actual file
        quality, so treating "4K" in the name as a hard 4K signal would
        silently drop valid 1080p/720p releases.
        """
        monkeypatch.setattr(
            stream_download.settings, "PREFERRED_LANGUAGES", ["english"]
        )
        from py_stremio.components.addons.models import StreamInfo

        cin_stream = StreamInfo(
            name="CIN 4K",
            title=None,
            url=None,
            info_hash="598974fc04f0344822b34411a2d9f0a5219d47b1",
            file_idx=0,
            sources=[
                "tracker:udp://tracker.opentrackr.org:1337/announce",
                "dht:598974fc04f0344822b34411a2d9f0a5219d47b1",
            ],
            filename=None,
            addon_name="CIN",
            addon_url="https://cinnn.vercel.app/manifest.json",
        )
        result = stream_download.select_quality_streams(
            [cin_stream],
            "1080p",
            quality_fallbacks=["720p", "480p"],
            allow_higher=False,
            allow_lower=True,
            target_season=23,
            target_episode=3,
            title="One Piece",
            target_imdb_id="tt0388629",
        )
        assert result == [cin_stream]


# Title filtering is kept in the active pipeline because loose addon searches can
# return streams from unrelated shows with the same S/E number.


# ── English subtitle enforcement tests ──────────────────────────────────


class TestDetectLanguagesAnimePatterns:
    """Test anime-specific language markers in release names."""

    def test_detects_vostfr(self):
        found = stream_download._detect_languages("[SubGroup] One Piece - 05 [1080p] [VOSTFR]")
        assert "french" in found

    def test_detects_vosten(self):
        found = stream_download._detect_languages("[SubGroup] One Piece - 05 [1080p] [VOSTEN]")
        assert "english" in found

    def test_detects_ita_marker(self):
        found = stream_download._detect_languages("One Piece S23E11 1080p ITA sub")
        assert "italian" in found

    def test_detects_fra_marker(self):
        found = stream_download._detect_languages("One Piece S23E05 1080p FRA sub")
        assert "french" in found

    def test_detects_spa_marker(self):
        found = stream_download._detect_languages("One Piece S23E05 1080p SPA sub")
        assert "spanish" in found

    def test_detects_ger_marker(self):
        found = stream_download._detect_languages("One Piece S23E05 1080p GER sub")
        assert "german" in found

    def test_detects_subit_bracket(self):
        found = stream_download._detect_languages("[SubIT] One Piece - 05 [1080p]")
        assert "italian" in found

    def test_detects_eng_marker(self):
        found = stream_download._detect_languages("One Piece S23E05 1080p ENG sub")
        assert "english" in found


class TestHasEnglishSubtitle:
    """Tests for the has_english_subtitle function."""

    def make_stream(self, title: str, name: str = "Torrentio",
                    subtitle_tracks: list[dict] | None = None) -> StreamInfo:
        return StreamInfo(
            name=name, title=title,
            url="https://example.test/video.mkv",
            subtitle_tracks=subtitle_tracks,
        )

    def test_english_in_title(self):
        stream = self.make_stream("One Piece S23E05 1080p English AC3")
        assert stream_download.has_english_subtitle(stream) is True

    def test_english_in_subtitle_tracks(self):
        tracks = [{"url": "https://sub.test/eng.srt", "label": "English [en]", "flag": "eng"}]
        stream = self.make_stream("One Piece S23E05 1080p", subtitle_tracks=tracks)
        assert stream_download.has_english_subtitle(stream) is True

    def test_english_via_flag_code(self):
        tracks = [{"url": "https://sub.test/sub.srt", "label": "Default", "flag": "eng"}]
        stream = self.make_stream("One Piece S23E05 1080p", subtitle_tracks=tracks)
        assert stream_download.has_english_subtitle(stream) is True

    def test_multi_audio_accepted(self):
        stream = self.make_stream("One Piece S23E05 1080p Multi Audio")
        assert stream_download.has_english_subtitle(stream) is True

    def test_french_only_rejected(self):
        stream = self.make_stream("One Piece S23E05 1080p VOSTFR")
        assert stream_download.has_english_subtitle(stream) is False

    def test_french_subtitle_tracks_rejected(self):
        tracks = [{"url": "https://sub.test/fra.srt", "label": "French [fr]", "flag": "fra"}]
        stream = self.make_stream("One Piece S23E05 1080p", subtitle_tracks=tracks)
        assert stream_download.has_english_subtitle(stream) is False

    def test_italian_only_rejected(self):
        stream = self.make_stream("One Piece S23E11 1080p ITA sub")
        assert stream_download.has_english_subtitle(stream) is False

    def test_no_language_info_accepted(self):
        stream = self.make_stream("One Piece S23E05 1080p WEBRip x264")
        assert stream_download.has_english_subtitle(stream) is True

    def test_english_plus_french_accepted(self):
        tracks = [
            {"url": "https://sub.test/eng.srt", "label": "English", "flag": "eng"},
            {"url": "https://sub.test/fra.srt", "label": "French", "flag": "fra"},
        ]
        stream = self.make_stream("One Piece S23E05 1080p", subtitle_tracks=tracks)
        assert stream_download.has_english_subtitle(stream) is True

    def test_vosten_accepted(self):
        stream = self.make_stream("[SubGroup] One Piece - 05 [1080p] [VOSTEN]")
        assert stream_download.has_english_subtitle(stream) is True

    def test_dual_audio_accepted(self):
        stream = self.make_stream("One Piece S23E05 1080p Dual Audio")
        assert stream_download.has_english_subtitle(stream) is True

    def test_no_subtitle_tracks_no_language_accepted(self):
        stream = self.make_stream("1080p WEBRip x264 AAC")
        assert stream_download.has_english_subtitle(stream) is True


class TestFilterForEnglishSubtitles:
    """Tests for the filter_for_english_subtitles function."""

    def make_stream(self, title: str, subtitle_tracks: list[dict] | None = None) -> StreamInfo:
        return StreamInfo(
            name="Torrentio", title=title,
            url="https://example.test/video.mkv",
            subtitle_tracks=subtitle_tracks,
        )

    def test_keeps_english_streams(self):
        streams = [
            self.make_stream("One Piece S23E05 1080p English AC3"),
            self.make_stream("One Piece S23E05 1080p VOSTFR"),
            self.make_stream("One Piece S23E05 1080p ITA sub"),
        ]
        result = stream_download.filter_for_english_subtitles(streams)
        assert len(result) == 1
        assert "English" in result[0].title

    def test_keeps_multi_audio(self):
        streams = [
            self.make_stream("One Piece S23E05 1080p Multi Audio"),
            self.make_stream("One Piece S23E05 1080p VOSTFR"),
        ]
        result = stream_download.filter_for_english_subtitles(streams)
        assert len(result) == 1
        assert "Multi" in result[0].title

    def test_keeps_no_language_info(self):
        streams = [
            self.make_stream("One Piece S23E05 1080p WEBRip x264"),
            self.make_stream("One Piece S23E05 1080p VOSTFR"),
        ]
        result = stream_download.filter_for_english_subtitles(streams)
        assert len(result) == 1
        assert "WEBRip" in result[0].title

    def test_keeps_english_subtitle_tracks(self):
        tracks = [{"url": "https://sub.test/eng.srt", "label": "English", "flag": "eng"}]
        streams = [
            self.make_stream("One Piece S23E05 1080p", subtitle_tracks=tracks),
            self.make_stream("One Piece S23E05 1080p VOSTFR"),
        ]
        result = stream_download.filter_for_english_subtitles(streams)
        assert len(result) == 1

    def test_empty_list(self):
        result = stream_download.filter_for_english_subtitles([])
        assert result == []


class TestParseSubtitleTracks:
    """Tests for _parse_subtitle_tracks in base.py."""

    def test_parses_subtitle_array(self):
        from py_stremio.components.addons.base import _parse_subtitle_tracks
        stream = {
            "subtitles": [
                {"url": "https://sub.test/eng.srt", "label": "English [en]", "flag": "eng"},
                {"url": "https://sub.test/fra.srt", "label": "French [fr]", "flag": "fra"},
            ]
        }
        result = _parse_subtitle_tracks(stream)
        assert result is not None
        assert len(result) == 2
        assert result[0]["flag"] == "eng"
        assert result[1]["flag"] == "fra"

    def test_returns_none_when_missing(self):
        from py_stremio.components.addons.base import _parse_subtitle_tracks
        result = _parse_subtitle_tracks({})
        assert result is None

    def test_returns_none_for_empty_list(self):
        from py_stremio.components.addons.base import _parse_subtitle_tracks
        result = _parse_subtitle_tracks({"subtitles": []})
        assert result is None

    def test_skips_non_dict_entries(self):
        from py_stremio.components.addons.base import _parse_subtitle_tracks
        stream = {"subtitles": [{"flag": "eng"}, "invalid", 42]}
        result = _parse_subtitle_tracks(stream)
        assert result is not None
        assert len(result) == 1
        assert result[0]["flag"] == "eng"
