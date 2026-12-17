from __future__ import annotations

import pytest

from py_stremio.components.addons.management import normalize_manifest_url, validate_manifest


def test_manifest_preview_normalizes_stremio_link_and_validates_required_fields(monkeypatch):
    monkeypatch.setattr(
        "py_stremio.components.addons.management.socket.getaddrinfo",
        lambda *_args, **_kwargs: [(None, None, None, None, ("8.8.8.8", 443))],
    )
    url = normalize_manifest_url("stremio://addons.example/path/manifest.json?profile=one#view")
    manifest = validate_manifest({
        "id": "org.example.catalog",
        "version": "1.0.0",
        "name": "Example Catalog",
        "types": ["movie", "series"],
        "resources": ["catalog", {"name": "meta", "types": ["movie"]}],
        "catalogs": [{"type": "movie", "id": "featured", "name": "Featured"}],
        "behaviorHints": {"configurable": True},
    })

    assert url == "https://addons.example/path/manifest.json?profile=one"
    assert manifest["name"] == "Example Catalog"
    assert manifest["behaviorHints"]["configurationRequired"] is False
    assert manifest["resources"][1]["name"] == "meta"


@pytest.mark.parametrize("url", [
    "http://example.com/manifest.json",
    "https://user:pass@example.com/manifest.json",
    "javascript:alert(1)",
])
def test_manifest_url_rejects_unsafe_or_unsupported_urls(url: str):
    with pytest.raises(ValueError):
        normalize_manifest_url(url)


def test_manifest_validation_rejects_missing_protocol_fields():
    with pytest.raises(ValueError):
        validate_manifest({"id": "org.example", "name": "Broken"})


def test_configuration_required_preview_returns_public_setup_link(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from py_stremio.api.main import app
    from py_stremio.components.addons import management
    from py_stremio.storage.db import close_connection

    monkeypatch.setenv('PY_STREMIO_DB', str(tmp_path / 'configuration.sqlite'))
    monkeypatch.setenv('PY_STREMIO_API_TOKEN', '')
    close_connection()
    manifest = validate_manifest({'id': 'example', 'name': 'Example', 'version': '1', 'types': ['movie'],
                                  'resources': ['stream'], 'behaviorHints': {'configurationRequired': True}})
    url = 'https://example.org/manifest.json'
    monkeypatch.setattr(management, 'preview_manifest', lambda _: (url, manifest))
    with TestClient(app) as client:
        preview = client.post('/api/addons/preview', json={'url': url}).json()
        assert preview['configure_url'] == 'https://example.org/configure'
        assert client.post('/api/addons/install', json={'preview_id': preview['preview_id']}).status_code == 409
    close_connection()


def test_manifest_asset_urls_resolving_to_private_addresses_are_omitted(monkeypatch):
    monkeypatch.setattr(
        "py_stremio.components.addons.management.socket.getaddrinfo",
        lambda *_args, **_kwargs: [(None, None, None, None, ("127.0.0.1", 443))],
    )
    manifest = validate_manifest({
        "id": "org.example", "version": "1.0", "name": "Example",
        "types": ["movie"], "resources": ["catalog"],
        "logo": "https://assets.example/logo.png", "background": "https://assets.example/bg.jpg",
    })

    assert manifest["logo"] is None
    assert manifest["background"] is None


def test_installed_descriptors_are_idempotent_and_keep_distinct_configurations(tmp_path, monkeypatch):
    from py_stremio.storage.db import close_connection, init_db
    from py_stremio.components.addons.management import install, list_installed

    monkeypatch.setenv("PY_STREMIO_DB", str(tmp_path / "addons.sqlite"))
    close_connection()
    init_db()
    manifest = validate_manifest({
        "id": "org.example.catalog", "version": "1.0.0", "name": "Example",
        "types": ["movie"], "resources": ["catalog"],
    })
    install("https://example.com/one/manifest.json?config=a", manifest)
    duplicate = install("https://example.com/one/manifest.json?config=a", manifest)
    install("https://example.com/one/manifest.json?config=b", manifest)

    assert duplicate["already_installed"] is True
    assert len(list_installed()) == 2
    close_connection()


def test_api_requires_preview_confirmation_before_install_and_removes_installed_entry(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from py_stremio.api import main as api
    from py_stremio.components.addons import management
    from py_stremio.storage.db import close_connection

    monkeypatch.setenv("PY_STREMIO_DB", str(tmp_path / "api-addons.sqlite"))
    monkeypatch.setenv("PY_STREMIO_API_TOKEN", "")
    monkeypatch.setattr("py_stremio.storage.compat._storage_backend", "sqlite")
    close_connection()
    manifest = validate_manifest({
        "id": "org.example.catalog", "version": "1.0.0", "name": "Example",
        "types": ["movie"], "resources": ["catalog"],
    })
    configured_url = "https://example.com/config=unit-test-secret/manifest.json"
    monkeypatch.setattr(management, "preview_manifest", lambda _url: (configured_url, manifest))

    with TestClient(api.app) as client:
        preview = client.post("/api/addons/preview", json={"url": configured_url}).json()
        assert not any(item["managed"] for item in client.get("/api/addons/installed").json()["addons"])

        installed = client.post("/api/addons/install", json={"preview_id": preview["preview_id"]})
        assert installed.status_code == 200
        instance_id = installed.json()["instance_id"]
        assert sum(item["managed"] for item in client.get("/api/addons/installed").json()["addons"]) == 1

        removed = client.delete(f"/api/addons/installed/{instance_id}")
        assert removed.status_code == 200
        assert not any(item["managed"] for item in client.get("/api/addons/installed").json()["addons"])

        stremio_preview = client.post("/api/addons/preview", json={"url": configured_url}).json()
        stremio_install = client.post("/api/addons/install", json={"preview_id": stremio_preview["preview_id"], "collection": "stremio"})
        assert stremio_install.json()["source"] == "stremio"
        secret_url = client.get(f"/api/addons/installed/{stremio_install.json()['instance_id']}/private-url")
        assert secret_url.json()["url"] == configured_url
    close_connection()


def test_api_lists_and_disables_existing_active_provider_registry(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from py_stremio.api import main as api
    from py_stremio.components.addons.factory import create_addon_manager_from_urls
    from py_stremio.storage.db import close_connection

    monkeypatch.setenv("PY_STREMIO_DB", str(tmp_path / "active-addons.sqlite"))
    monkeypatch.setenv("PY_STREMIO_API_TOKEN", "")
    monkeypatch.setattr("py_stremio.storage.compat._storage_backend", "sqlite")
    close_connection()
    url = 'https://active.example/manifest.json'
    monkeypatch.setattr('py_stremio.components.addons.factory.load_addon_urls', lambda: [url])

    with TestClient(api.app) as client:
        response = client.get("/api/addons/installed")
        active = next(item for item in response.json()['addons'] if item['url'] == url)
        assert active['category'] == 'stremio'
        assert active["manifest"]["name"] == "active"
        assert active["managed"] is False
        assert active["manifest"]["resources"] == ["stream"]
        assert active["manifest"]["behaviorHints"] == {"configurable": False, "configurationRequired": False}

        path = f"/api/addons/installed/{active['instance_id']}"
        disabled = client.put(path, json={'enabled': False})
        assert disabled.status_code == 200
        assert not create_addon_manager_from_urls([url]).addons
        assert client.put(path, json={'enabled': True}).is_success
        assert len(create_addon_manager_from_urls([url]).addons) == 1
    close_connection()


def test_validate_active_addons_removes_failed_providers_from_registry(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from py_stremio.components.addons import addon_validator
    from py_stremio.storage.catalog import get_disabled_addon_urls
    from py_stremio.storage.db import close_connection

    monkeypatch.setenv("PY_STREMIO_DB", str(tmp_path / "validate-active.sqlite"))
    monkeypatch.setattr("py_stremio.storage.compat._storage_backend", "sqlite")
    close_connection()

    providers = [
        SimpleNamespace(name="healthy", get_url=lambda *_args: "https://healthy.example"),
        SimpleNamespace(name="unavailable", get_url=lambda *_args: "https://unavailable.example"),
    ]
    monkeypatch.setattr("py_stremio.components.addons.factory.create_addon_manager", lambda: SimpleNamespace(addons=providers))
    monkeypatch.setattr(addon_validator, "_check_active_addon", lambda addon: addon.name == "healthy")

    assert addon_validator.validate_active_addons() == (1, 1)
    assert "https://unavailable.example" in get_disabled_addon_urls()
    assert "https://healthy.example" not in get_disabled_addon_urls()
    close_connection()


def test_addon_collection_export_import_replaces_user_addons_and_restores_state(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from py_stremio.api import main as api
    from py_stremio.components.addons.management import install, list_installed, uninstall, validate_manifest
    from py_stremio.components.addons.official_addons import list_official_addons, set_official_addon_state
    from py_stremio.storage.db import close_connection

    monkeypatch.setenv("PY_STREMIO_DB", str(tmp_path / "addon-collection.sqlite"))
    monkeypatch.setenv("PY_STREMIO_API_TOKEN", "")
    monkeypatch.setattr("py_stremio.storage.compat._storage_backend", "sqlite")
    monkeypatch.setattr(
        "py_stremio.components.addons.management.socket.getaddrinfo",
        lambda *_args, **_kwargs: [(None, None, None, None, ("8.8.8.8", 443))],
    )
    stremio_imports = tmp_path / "stremio-imports.txt"
    monkeypatch.setattr("py_stremio.components.addons.factory.stremio_imports_path", lambda: stremio_imports)
    monkeypatch.setattr("py_stremio.components.addons.paths.stremio_imports_path", lambda: stremio_imports)
    local_inventory = tmp_path / "addons.txt"
    monkeypatch.setattr("py_stremio.components.addons.paths.custom_addons_path", lambda: local_inventory)
    close_connection()
    manifest = validate_manifest({
        "id": "org.example.catalog", "version": "1.0.0", "name": "Example",
        "types": ["movie"], "resources": ["catalog"],
    })

    with TestClient(api.app) as client:
        install("https://provider.example/manifest.json", manifest)
        stremio_imports.write_text("https://exported.example/manifest.json\n")
        local_inventory.write_text("# local\nhttps://local.example/manifest.json\n")
        set_official_addon_state("cinemeta", enabled=False)
        exported = client.get("/api/addons/export")
        assert exported.status_code == 200
        assert "attachment" in exported.headers["content-disposition"]
        backup = exported.json()

        uninstall(list_installed()[0]["instance_id"])
        stremio_imports.write_text("https://stale.example/manifest.json\n")
        local_inventory.write_text("https://stale-local.example/manifest.json\n")
        set_official_addon_state("cinemeta", enabled=True)

        restored = client.post("/api/addons/import", json=backup)
        assert restored.status_code == 200
        assert restored.json()["user_addons"] == 1
        assert [item["transport_url"] for item in list_installed()] == ["https://provider.example/manifest.json"]
        assert stremio_imports.read_text() == "https://exported.example/manifest.json\n"
        assert local_inventory.read_text() == "# local\nhttps://local.example/manifest.json\n"
        assert next(item for item in list_official_addons() if item["id"] == "cinemeta")["enabled"] is False
    close_connection()
