"""Source discovery streams provider results to the UI as they complete."""
import json
import threading
from types import SimpleNamespace

from fastapi.testclient import TestClient

from py_stremio.api.main import app
from py_stremio.storage.db import close_connection


def test_incremental_addon_search_reports_fast_provider_before_slow_provider_finishes(monkeypatch):
    from py_stremio.components.addons.manager import AddonManager

    fast_finished = threading.Event()
    fast_reported = threading.Event()
    release_slow = threading.Event()
    received = []

    class Addon:
        def __init__(self, name, url):
            self.name = name
            self.url = url

        def get_url(self, _api_key=None):
            return self.url

        def get_streams(self, _type, _id):
            if self.name == "SlowAddon":
                release_slow.wait(timeout=2)
                return []
            fast_finished.set()
            return [SimpleNamespace(addon_url=None)]

    manager = AddonManager()
    manager.register(Addon("FastAddon", "https://fast.example"))
    manager.register(Addon("SlowAddon", "https://slow.example"))
    monkeypatch.setattr("py_stremio.components.addons.manager.SEARCH_CONCURRENCY", 2)

    def on_result(addon, streams, _done, _total, _status):
        received.append((addon.name, streams))
        if addon.name == "FastAddon":
            fast_reported.set()

    search = threading.Thread(target=lambda: manager.search_all_addons_incremental("movie", "tt1234567", on_result))
    try:
        search.start()
        assert fast_finished.wait(timeout=1)
        assert fast_reported.wait(timeout=1)
        assert received[0][0] == "FastAddon"
        assert search.is_alive()
    finally:
        release_slow.set()
        search.join(timeout=2)


def test_source_search_emits_provider_results_and_completion(tmp_path, monkeypatch):
    from py_stremio.api import main as api

    monkeypatch.setenv("PY_STREMIO_DB", str(tmp_path / "source-search.sqlite"))
    monkeypatch.setenv("PY_STREMIO_API_TOKEN", "")
    close_connection()

    class Addon:
        def __init__(self, name, url):
            self.name = name
            self.url = url

        def get_url(self, _api_key=None):
            return self.url

    class Manager:
        addons = [
            Addon("FastAddon", "https://fast.example/manifest.json"),
            Addon("SlowAddon", "https://slow.example/manifest.json"),
        ]

        def search_all_addons_incremental(self, type_, id_, callback):
            assert type_ == "series"
            assert id_ == "tt1234567:2:5"
            callback(self.addons[0], [SimpleNamespace(
                name="1080p",
                title="Example Show S02E05.mkv",
                filename=None,
                seeders=42,
                audio_tracks=[],
                subtitle_tracks=[],
            )], 1, 2, "complete")
            callback(self.addons[1], [], 2, 2, "complete")
            return [], []

    monkeypatch.setattr("py_stremio.storage.db.fetchone", lambda sql, *_args: None if 'calendar_episodes' in sql else {
        "title": "Example Show", "imdb_id": "tt1234567", "season": 2, 'series_id': 1,
    })
    monkeypatch.setattr("py_stremio.components.addons.factory.create_addon_manager", Manager)
    monkeypatch.setattr("py_stremio.components.stremio.stremio_ids.build_stremio_id", lambda *_args: "tt1234567:2:5")

    try:
        with TestClient(app) as client:
            response = client.get("/api/library/season/9/sources/stream?episode=5")

        assert response.status_code == 200
        events = [
            json.loads(line.removeprefix("data: "))
            for line in response.text.splitlines()
            if line.startswith("data: ")
        ]
        assert [event["type"] for event in events] == ["search_started", "provider_result", "provider_result", "search_complete"]
        assert events[1]["name"] == "FastAddon"
        assert events[1]["streams"][0]["title"] == "Example Show S02E05.mkv"
        assert events[2]["name"] == "SlowAddon"
        assert events[2]["streams"] == []
    finally:
        close_connection()


def test_configured_server_selection_is_private_and_respects_manifest_and_toggle(tmp_path, monkeypatch):
    from py_stremio.api import main as api
    from py_stremio.components.addons import factory, management
    from py_stremio.components.addons.base import UrlAddon
    from py_stremio.storage.catalog import get_or_create_movie, get_or_create_season, get_or_create_series

    monkeypatch.setenv('PY_STREMIO_DB', str(tmp_path / 'source.sqlite'))
    monkeypatch.setenv('PY_STREMIO_API_TOKEN', '')
    monkeypatch.setattr(factory, '_register_builtin_addons', lambda manager: None)
    monkeypatch.setattr(factory, 'load_addon_urls', lambda: [])
    monkeypatch.setattr('py_stremio.components.addons.experimental.load_experimental_urls', lambda: [])
    monkeypatch.setattr('py_stremio.components.addons.official_addons.list_official_addons', lambda: [])
    monkeypatch.setattr(api, '_queue_library_download', lambda tasks, data: data)
    manifest = {'id': 'test', 'name': 'Cinema', 'version': '1.0', 'types': ['movie', 'series'],
                'resources': [{'name': 'stream', 'types': ['movie'], 'idPrefixes': ['tt']}],
                'behaviorHints': {'configurable': True, 'configurationRequired': False}}
    url = 'https://videos.example/nested/personal%2Fconfig/manifest.json?profile=private'
    monkeypatch.setattr(management, 'preview_manifest', lambda raw: (url, manifest))
    seen = []
    monkeypatch.setattr(UrlAddon, 'fetch_streams', lambda self, query: seen.append(query) or [
        {'name': 'HD', 'title': 'Sample', 'url': 'https://videos.example/sample.mp4'}])
    close_connection()
    with TestClient(app) as client:
        preview = client.post('/api/addons/preview', json={'url': url}).json()
        installed = client.post('/api/addons/install', json={'preview_id': preview['preview_id']}).json()
        path = '/api/addons/installed/' + installed['instance_id']
        movie = get_or_create_movie('Movie', 'movies/Movie', 'tt1234567')
        series = get_or_create_series('Series', 'series/Series', 'tt1234567')
        season = get_or_create_season(series, 1, 'series/Series/s01', {'episode_count': 1})
        assert not client.get(f'/api/library/season/{season}/sources?episode=1').json()['sources']
        endpoint = f'/api/library/movie/{movie}'
        search = client.get(endpoint + '/sources/stream')
        assert 'private' not in search.text and 'personal' not in search.text
        assert seen == ['https://videos.example/nested/personal%2Fconfig/stream/movie/tt1234567.json?profile=private']
        result = json.loads(search.text.splitlines()[2][6:])
        assert result['name'] == 'Cinema' and result['streams']
        ref = result['addon_url']
        assert client.post(endpoint + '/download', json={'addon_url': ref}).json()['addon_url'] == ref
        assert factory.create_addon_manager_from_urls([ref]).addons[0].query_stream_url('movie', 'tt1234567') == seen[0]
        assert client.put(path, json={'enabled': False}).is_success
        assert client.post(endpoint + '/download', json={'addon_url': ref}).status_code == 400
        assert not factory.create_addon_manager_from_urls([ref]).addons
        assert client.put(path, json={'enabled': True}).is_success
        assert client.get(endpoint + '/sources').json()['sources'][0]['addon_url'] == ref
    close_connection()
