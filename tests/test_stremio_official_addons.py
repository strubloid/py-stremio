from __future__ import annotations

from fastapi.testclient import TestClient

from py_stremio.api.main import app
from py_stremio.components.addons.official_addons import list_official_addons
from py_stremio.storage.db import close_connection


def test_stremio_import_loader_preserves_percent_encoded_config_paths(tmp_path, monkeypatch):
    from py_stremio.components.addons import factory

    inventory = tmp_path / "stremio-imports.txt"
    inventory.write_text("https://addon.example/%7B%7D/manifest.json\n")
    monkeypatch.setattr(factory, "stremio_imports_path", lambda: inventory)

    assert factory.load_stremio_import_urls() == ["https://addon.example/%7B%7D/manifest.json"]


def test_stremio_inventory_uses_directory_names_for_every_listed_url():
    from py_stremio.components.addons.factory import load_addons_from_file
    from py_stremio.components.addons.paths import stremio_addons_path
    from py_stremio.components.addons.stremio_directory import directory_addon_name

    urls = load_addons_from_file(stremio_addons_path())

    assert len(urls) == 51
    assert all(directory_addon_name(url) for url in urls)
    assert directory_addon_name("https://24dfd6fd4287-stremio-tmdb.baby-beamup.club/manifest.json") is None


def test_official_catalog_matches_the_current_stremio_v2_descriptor_collection():
    addons = list_official_addons()

    assert [addon["id"] for addon in addons] == [
        "cinemeta",
        "youtube",
        "watchhub",
        "public-domain-movies",
        "opensubtitles-v3",
        "local-files",
    ]
    assert all(addon["official"] for addon in addons)
    assert {addon["id"] for addon in addons if addon["protected"]} == {"cinemeta", "local-files"}


def test_addons_api_unifies_stremio_sources_and_protects_base_addons(tmp_path, monkeypatch):
    from py_stremio.components.addons.stremio_directory import directory

    monkeypatch.setenv("PY_STREMIO_DB", str(tmp_path / "stremio-addons.sqlite"))
    monkeypatch.setenv("PY_STREMIO_API_TOKEN", "")
    monkeypatch.setattr("py_stremio.storage.compat._storage_backend", "sqlite")
    close_connection()

    with TestClient(app) as client:
        response = client.get("/api/addons/installed")
        addons = response.json()["addons"]
        stremio = [addon for addon in addons if addon["category"] == "stremio"]
        removable_official = [addon for addon in stremio if addon['official'] and addon['removable']]
        assert stremio == addons
        assert all(item['source'] == 'stremio' for item in addons)
        assert set(directory()) <= {item['url'] for item in addons}
        assert len({item['instance_id'] for item in addons}) == len(addons)
        assert len(removable_official) == 4
        assert {addon["instance_id"] for addon in stremio if addon["protected"]} == {"stremio:cinemeta", "stremio:local-files"}

        disabled = client.put("/api/addons/stremio/cinemeta", json={"enabled": False})
        assert disabled.status_code == 200
        refreshed = client.get("/api/addons/installed").json()["addons"]
        cinemeta = next(addon for addon in refreshed if addon["instance_id"] == "stremio:cinemeta")
        assert cinemeta["enabled"] is False

        protected_remove = client.delete("/api/addons/stremio/cinemeta")
        assert protected_remove.status_code == 403

        removable = client.delete("/api/addons/stremio/watchhub")
        assert removable.status_code == 200
        assert removable.json()["installed"] is False

        restored = client.post("/api/addons/stremio/watchhub")
        assert restored.status_code == 200
        assert restored.json()["installed"] is True
    close_connection()


def test_user_stremio_export_is_listed_as_a_stremio_entry_and_can_be_disabled(tmp_path, monkeypatch):
    from py_stremio.components.addons.factory import create_addon_manager

    monkeypatch.setenv("PY_STREMIO_DB", str(tmp_path / "stremio-export.sqlite"))
    monkeypatch.setenv("PY_STREMIO_API_TOKEN", "")
    monkeypatch.setattr("py_stremio.storage.compat._storage_backend", "sqlite")
    monkeypatch.setattr("py_stremio.components.addons.factory.load_stremio_import_urls", lambda: ["https://imported.example/manifest.json"])
    close_connection()

    with TestClient(app) as client:
        addon = next(item for item in client.get('/api/addons/installed').json()['addons'] if item['url'] == 'https://imported.example/manifest.json')
        assert addon["category"] == "stremio"
        assert addon["enabled"] is True

        response = client.put(f"/api/addons/installed/{addon['instance_id']}", json={"enabled": False})
        assert response.status_code == 200
        refreshed = next(item for item in client.get("/api/addons/installed").json()["addons"] if item["instance_id"] == addon["instance_id"])
        assert refreshed["enabled"] is False
        assert all(provider.name != 'imported' for provider in create_addon_manager().addons)
    close_connection()


def test_orion_can_be_disabled_before_configuration(tmp_path, monkeypatch):
    from py_stremio.components.addons.factory import create_addon_manager

    monkeypatch.setenv('PY_STREMIO_DB', str(tmp_path / 'orion.sqlite'))
    monkeypatch.setenv('PY_STREMIO_API_TOKEN', '')
    close_connection()
    with TestClient(app) as client:
        def orion():
            return next(row for row in client.get('/api/addons/installed').json()['addons']
                        if row['url'] == 'https://5a0d1888fa64-orion.baby-beamup.club/manifest.json')

        addon = orion()
        path = '/api/addons/installed/' + addon['instance_id']
        assert addon['configure_url'].endswith('/configure')
        assert client.put(path, json={'enabled': False}).status_code == 200
        assert orion()['enabled'] is False
        assert client.put(path, json={'enabled': True}).status_code == 200
        assert orion()['enabled'] is True
        assert all(provider.transport_url != addon['url'] for provider in create_addon_manager().addons)
    close_connection()


def test_disabling_official_stream_addon_removes_it_from_runtime_manager(tmp_path, monkeypatch):
    from py_stremio.components.addons.factory import create_addon_manager
    from py_stremio.components.addons.manager import _addon_url
    from py_stremio.components.addons.official_addons import set_official_addon_state
    from py_stremio.storage.db import close_connection, init_db

    monkeypatch.setenv("PY_STREMIO_DB", str(tmp_path / "official-manager.sqlite"))
    monkeypatch.setattr("py_stremio.storage.compat._storage_backend", "sqlite")
    close_connection()
    init_db()
    monkeypatch.setattr("py_stremio.components.addons.factory._register_builtin_addons", lambda _manager: None)
    monkeypatch.setattr("py_stremio.components.addons.factory.load_addon_urls", lambda: [])
    set_official_addon_state("watchhub", enabled=False)

    manager = create_addon_manager()

    assert all("watchhub.strem.io" not in _addon_url(addon) for addon in manager.addons)
    assert any("publicdomainmovies.now.sh" in _addon_url(addon) for addon in manager.addons)
    close_connection()


def test_stremio_imports_receive_real_debrid_configuration(tmp_path, monkeypatch):
    from py_stremio.components.addons.factory import create_addon_manager
    from py_stremio.storage.db import init_db

    imports = tmp_path / "stremio-imports.txt"
    imports.write_text("https://torrentio.strem.fun/manifest.json\n")
    monkeypatch.setenv("PY_STREMIO_DB", str(tmp_path / "stremio-import-rd.sqlite"))
    monkeypatch.setattr("py_stremio.storage.compat._storage_backend", "sqlite")
    monkeypatch.setattr("py_stremio.components.addons.factory._register_builtin_addons", lambda _manager: None)
    monkeypatch.setattr("py_stremio.components.addons.factory.load_addon_urls", lambda: [])
    monkeypatch.setattr("py_stremio.components.addons.factory.load_stremio_import_urls", lambda: [
        "https://torrentio.strem.fun/manifest.json"
    ])
    monkeypatch.setattr("py_stremio.components.addons.factory.settings.REAL_DEBRID_API_KEY", "test-rd-key")
    close_connection()
    init_db()

    manager = create_addon_manager()

    assert any("realdebrid=test-rd-key" in addon.get_url(addon.api_key) for addon in manager.addons)
    close_connection()


def test_ui_installed_stremio_addons_receive_real_debrid_configuration(tmp_path, monkeypatch):
    from py_stremio.components.addons.factory import create_addon_manager
    from py_stremio.components.addons.management import install
    from py_stremio.storage.db import init_db

    addon_url = "https://torrentio.strem.fun/manifest.json"
    monkeypatch.setenv("PY_STREMIO_DB", str(tmp_path / "installed-addon-rd.sqlite"))
    monkeypatch.setattr("py_stremio.storage.compat._storage_backend", "sqlite")
    monkeypatch.setattr("py_stremio.components.addons.factory._register_builtin_addons", lambda _manager: None)
    monkeypatch.setattr("py_stremio.components.addons.factory.load_addon_urls", lambda: [])
    monkeypatch.setattr("py_stremio.components.addons.factory.load_stremio_import_urls", lambda: [])
    monkeypatch.setattr("py_stremio.components.addons.factory.settings.REAL_DEBRID_API_KEY", "test-rd-key")
    close_connection()
    init_db()
    install(addon_url, {
        "id": "org.example.torrentio",
        "version": "1.0.0",
        "name": "Torrentio",
        "types": ["movie", "series"],
        "resources": ["stream"],
    })

    manager = create_addon_manager()

    assert any("realdebrid=test-rd-key" in addon.get_url(addon.api_key) for addon in manager.addons)
    close_connection()


def test_disabling_cinemeta_and_subtitle_addons_stops_their_runtime_requests(tmp_path, monkeypatch):
    from py_stremio.components.addons.official_addons import set_official_addon_state
    from py_stremio.components.download import subtitle_service
    from py_stremio.components.stremio.stremio_metadata import _get_with_retry
    from py_stremio.storage.db import close_connection, init_db

    monkeypatch.setenv("PY_STREMIO_DB", str(tmp_path / "official-runtime.sqlite"))
    monkeypatch.setattr("py_stremio.storage.compat._storage_backend", "sqlite")
    close_connection()
    init_db()
    set_official_addon_state("cinemeta", enabled=False)
    set_official_addon_state("opensubtitles-v3", enabled=False)
    requests = []
    monkeypatch.setattr(subtitle_service, "_http_get", lambda url, **_kwargs: requests.append(url))
    monkeypatch.setattr("py_stremio.components.stremio.stremio_metadata.httpx.get", lambda *args, **kwargs: requests.append(args[0]))

    response = _get_with_retry("https://v3-cinemeta.strem.io/meta/movie/tt1234567.json")
    subtitle, addon_url = subtitle_service.fetch_subtitle_url("movie", "tt1234567", ("eng",))

    assert response.status_code == 503
    assert subtitle is None
    assert addon_url == ""
    assert requests == []
    close_connection()
