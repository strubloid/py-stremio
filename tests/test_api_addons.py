"""Failed addons can be removed from future searches."""
from fastapi.testclient import TestClient

from py_stremio.api.main import app
from py_stremio.storage.db import close_connection


def test_removing_failed_addon_excludes_it_from_future_manager_searches(tmp_path, monkeypatch):
    from py_stremio.storage.catalog import upsert_addon

    addon_url = "https://invalid.example/manifest.json"
    monkeypatch.setenv("PY_STREMIO_DB", str(tmp_path / "disabled-addon.sqlite"))
    monkeypatch.setenv("PY_STREMIO_API_TOKEN", "test-token")
    monkeypatch.setattr("py_stremio.storage.compat._storage_backend", "sqlite")
    close_connection()

    with TestClient(app) as client:
        addon_id = upsert_addon(addon_url, status="failed", error="manifest unavailable")
        response = client.delete(f"/api/addons/{addon_id}", headers={"Authorization": "Bearer test-token"})

        assert response.status_code == 200
        assert response.json() == {"id": addon_id, "status": "disabled"}
        assert next(addon for addon in client.get("/api/addons", headers={"Authorization": "Bearer test-token"}).json()["addons"] if addon["id"] == addon_id)["status"] == "disabled"

        monkeypatch.setattr("py_stremio.components.addons.factory._register_builtin_addons", lambda _manager: None)
        monkeypatch.setattr("py_stremio.components.addons.factory.load_addon_urls", lambda: [addon_url])
        from py_stremio.components.addons.factory import create_addon_manager

        from py_stremio.components.addons.manager import _addon_url

        assert all(_addon_url(addon) != addon_url.removesuffix("/manifest.json") for addon in create_addon_manager().addons)
        listed = client.get("/api/addons/installed", headers={"Authorization": "Bearer test-token"}).json()["addons"]
        assert all(addon["url"] != addon_url or not addon['enabled'] for addon in listed)

    close_connection()


def test_dashboard_addon_validation_records_failed_status_for_remove_action(tmp_path, monkeypatch):
    from py_stremio.api import main as api

    monkeypatch.setenv("PY_STREMIO_DB", str(tmp_path / "validate-addons.sqlite"))
    monkeypatch.setenv("PY_STREMIO_API_TOKEN", "")
    close_connection()
    received = []
    received_active_validation = []

    def validate(*, track_status=False):
        received.append(track_status)
        return 1, 1

    monkeypatch.setattr("py_stremio.components.addons.addon_validator.validate_and_update", validate)
    monkeypatch.setattr(
        "py_stremio.components.addons.addon_validator.validate_active_addons",
        lambda **_kwargs: (received_active_validation.append(True) or (1, 0)),
    )
    monkeypatch.setattr(api, "_active_jobs", {})
    monkeypatch.setattr(api, "_completed_job_output", {})

    try:
        with TestClient(app) as client:
            response = client.post("/api/jobs/validate-addons")

        assert response.status_code == 202
        assert received == [True]
        assert received_active_validation == [True]
    finally:
        close_connection()
