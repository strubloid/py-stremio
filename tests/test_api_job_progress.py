"""Dashboard background jobs retain their progress output after completion."""
import asyncio
from types import SimpleNamespace

from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from py_stremio.api.main import app
from py_stremio.storage.db import close_connection


def test_progress_keepalive_stops_cleanly_after_client_disconnect(monkeypatch):
    from py_stremio.api import main as api

    monkeypatch.setenv("PY_STREMIO_API_TOKEN", "")

    async def subscribe():
        yield asyncio.Queue()

    async def wait_until_timeout(awaitable, **_kwargs):
        awaitable.close()
        raise asyncio.TimeoutError

    class DisconnectedWebSocket:
        query_params = {}

        async def accept(self):
            pass

        async def send_json(self, _message):
            raise WebSocketDisconnect(code=1006)

    monkeypatch.setattr(api.progress_hub, "subscribe", subscribe)
    monkeypatch.setattr(api.asyncio, "wait_for", wait_until_timeout)

    asyncio.run(api.progress(DisconnectedWebSocket()))


def test_download_report_shows_why_a_folder_was_skipped(monkeypatch):
    from py_stremio.api import main as api

    job = {"output": []}
    monkeypatch.setattr(api, "_active_jobs", {"download-quick": job})
    monkeypatch.setattr(api.progress_hub, "publish", lambda _event: None)
    report = SimpleNamespace(
        total_downloaded=0,
        total_failed=0,
        skipped_folders=1,
        folders=[{
            "type": "series",
            "path": "/library/Example Show/s08",
            "skipped": True,
            "reason": "setup returned no task",
        }],
    )

    api._publish_download_report("download-quick", report)

    messages = [line["message"] for line in job["output"]]
    assert "Download report: 0 downloaded · 0 failed · 1 skipped" in messages
    assert "↷ Skipped: Example Show s08 · setup returned no task" in messages


def test_completed_library_update_returns_progress_lines(tmp_path, monkeypatch):
    monkeypatch.setenv("PY_STREMIO_DB", str(tmp_path / "job-progress.sqlite"))
    monkeypatch.setenv("PY_STREMIO_API_TOKEN", "")
    monkeypatch.setattr("py_stremio.api.main._active_jobs", {})
    monkeypatch.setattr("py_stremio.api.main._completed_job_output", {})
    close_connection()

    class Scanner:
        def run(self, progress_callback):
            progress_callback("Scanning series seasons and movies")
            return ["Example Show S01"]

        def sync_catalog(self, folders, progress_callback):
            progress_callback(f"Catalog updated: {folders[0]} · 0 file(s)")

    class Metadata:
        def run(self, folders, quiet, progress_callback, item_callback):
            progress_callback("Refreshing series metadata: Example Show S01")
            item_callback({
                "title": "Example Show",
                "season": "S01",
                "episodes": "8",
                "imdb_id": "tt1234567",
                "status": "✓",
            })
            progress_callback("Updated series metadata: Example Show S01")
            return 1

    def run_calendar_downloads(*_args, **_kwargs):
        raise AssertionError("a configs refresh must not start downloads")

    monkeypatch.setattr(
        "py_stremio.app.AppService",
        lambda: SimpleNamespace(scanner=Scanner(), metadata=Metadata(), run_calendar_downloads=run_calendar_downloads),
    )

    try:
        with TestClient(app) as client:
            started = client.post("/api/jobs/configs")
            assert started.status_code == 202

            jobs = client.get("/api/jobs").json()
            completed = next(run for run in jobs["history"] if run["job"] == "configs")
            messages = [line["message"] for line in completed["output"]]
            assert "Scanning series seasons and movies" in messages
            assert "Refreshing series metadata: Example Show S01" in messages
            assert any("Library update complete (1 metadata record(s) updated)" == message for message in messages)
            assert not any(message.startswith("S01E01:") for message in messages)
            assert "✓ Job completed" in messages
            metadata_row = next(line["item"] for line in completed["output"] if line.get("item"))
            assert metadata_row["title"] == "Example Show"
            assert metadata_row["episodes"] == "8"
    finally:
        close_connection()


def test_download_job_accepts_legacy_backend_report(tmp_path, monkeypatch):
    from py_stremio.api import main as api

    monkeypatch.setenv("PY_STREMIO_DB", str(tmp_path / "legacy-download-job.sqlite"))
    monkeypatch.setenv("PY_STREMIO_API_TOKEN", "")
    monkeypatch.setattr(api, "_active_jobs", {})
    monkeypatch.setattr(api, "_completed_job_output", {})
    close_connection()
    report = SimpleNamespace(
        total_downloaded=1,
        total_failed=0,
        skipped_folders=0,
        folders=[{
            "type": "series",
            "path": "/media/series/Example Show/s01",
            "downloaded": ["Example.Show.S01E01.mkv"],
            "failed": [],
            "failed_reasons": [],
            "downloaded_count": 1,
            "failed_count": 0,
        }],
    )

    class AppService:
        def run_calendar_downloads(self, **_kwargs):
            return {"legacy_report": report}

    monkeypatch.setattr("py_stremio.app.AppService", lambda: AppService())

    try:
        with TestClient(app) as client:
            started = client.post("/api/jobs/download")
            assert started.status_code == 202

            completed = next(run for run in client.get("/api/jobs").json()["history"] if run["job"] == "download")
            messages = [line["message"] for line in completed["output"]]
            assert completed["status"] == "ok"
            assert "Download report: 1 downloaded · 0 failed · 0 skipped" in messages
            assert "✓ Downloaded: Example Show s01 · Example.Show.S01E01.mkv" in messages
    finally:
        close_connection()


def test_dashboard_download_sends_progress_to_web_clients_without_terminal_ui(tmp_path, monkeypatch):
    from py_stremio.api import main as api

    monkeypatch.setenv("PY_STREMIO_DB", str(tmp_path / "download-progress.sqlite"))
    monkeypatch.setenv("PY_STREMIO_API_TOKEN", "")
    monkeypatch.setattr(api, "_active_jobs", {})
    monkeypatch.setattr(api, "_completed_job_output", {})
    close_connection()
    observed = []
    scanned_folder = object()

    class Scanner:
        def scan_only(self):
            return [scanned_folder]

    class Downloader:
        def run(self, **kwargs):
            assert kwargs["terminal_output"] is False
            assert kwargs["folders"] == [scanned_folder]
            event = {
                "type": "bytes",
                "title": "Below Deck",
                "season": 13,
                "episode": 6,
                "downloaded": 65,
                "bytes_total": 100,
                "rate_bps": 4_000_000,
            }
            kwargs["progress_callback"](event)
            active = api.jobs()["active"]
            observed.extend(active[0]["progress"])
            return SimpleNamespace(
                total_downloaded=1,
                total_failed=0,
                skipped_folders=0,
                folders=[{
                    "type": "series",
                    "path": "/media/series/Below Deck/s13",
                    "downloaded": ["Below Deck_s13e06.mkv"],
                    "failed": [],
                    "failed_reasons": [],
                    "downloaded_count": 1,
                    "failed_count": 0,
                }],
            )

    monkeypatch.setattr("py_stremio.app.AppService", lambda: SimpleNamespace(scanner=Scanner(), downloader=Downloader()))

    try:
        with TestClient(app) as client:
            response = client.post("/api/jobs/download-quick")
            assert response.status_code == 202
            assert observed[0]["title"] == "Below Deck"
            assert observed[0]["episode"] == 6
            assert observed[0]["downloaded"] == 65
            completed = next(run for run in api.jobs()["history"] if run["job"] == "download-quick")
            messages = [line["message"] for line in completed["output"]]
            assert "Found 1 managed folder(s) to check for downloads" in messages
            assert "Download report: 1 downloaded · 0 failed · 0 skipped" in messages
            assert "✓ Downloaded: Below Deck s13 · Below Deck_s13e06.mkv" in messages
    finally:
        close_connection()


def test_quick_download_can_be_limited_to_one_library_item(tmp_path, monkeypatch):
    from py_stremio.api import main as api
    from py_stremio.components.configs.app_settings import settings

    monkeypatch.setenv("PY_STREMIO_DB", str(tmp_path / "single-item-download.sqlite"))
    monkeypatch.setenv("PY_STREMIO_API_TOKEN", "")
    monkeypatch.setattr(api, "_active_jobs", {})
    monkeypatch.setattr(api, "_completed_job_output", {})
    monkeypatch.setattr(settings, "ROOT_FOLDER", tmp_path)
    close_connection()

    selected_folder = tmp_path / "series" / "Example Show" / "s02"
    selected_folder.mkdir(parents=True)
    received = {}

    class Scanner:
        def scan(self):
            raise AssertionError("a single-item download must not scan the full library")

    class Downloader:
        def run(self, **kwargs):
            received.update(kwargs)
            return SimpleNamespace(total_downloaded=0, total_failed=0, skipped_folders=0, folders=[])

    monkeypatch.setattr(
        "py_stremio.app.AppService",
        lambda: SimpleNamespace(scanner=Scanner(), downloader=Downloader()),
    )
    monkeypatch.setattr(
        "py_stremio.storage.db.fetchone",
        lambda _query, _params: {"rel_path": "series/Example Show/s02", "enabled": 1, "season": 2},
    )

    try:
        with TestClient(app) as client:
            response = client.post("/api/library/season/42/download")

        assert response.status_code == 202
        assert len(received["folders"]) == 1
        assert received["folders"][0].path == selected_folder
    finally:
        close_connection()


def test_library_source_and_download_requests_reject_future_calendar_episode(tmp_path, monkeypatch):
    from datetime import datetime, timedelta, timezone

    from py_stremio.api import main as api
    from py_stremio.storage.catalog import get_or_create_season, get_or_create_series
    from py_stremio.storage.db import init_db, transaction

    monkeypatch.setenv("PY_STREMIO_DB", str(tmp_path / "future-episode-api.sqlite"))
    monkeypatch.setenv("PY_STREMIO_API_TOKEN", "")
    monkeypatch.setattr(api, "_active_jobs", {})
    close_connection()
    init_db()
    series_id = get_or_create_series("One Punch Man", "series/One Punch Man", "tt4508902")
    season_id = get_or_create_season(series_id, 3, "series/One Punch Man/s03", {
        "enabled": True,
        "episode_count": 13,
        "available_episodes": list(range(1, 14)),
    })
    release_at = (datetime.now(timezone.utc) + timedelta(days=30)).isoformat()
    with transaction() as conn:
        conn.execute(
            """INSERT INTO calendar_episodes(series_id, season, episode, title, release_at)
               VALUES (?, 3, 13, 'Episode 13', ?)""",
            (series_id, release_at),
        )

    try:
        with TestClient(app) as client:
            source_response = client.get(f"/api/library/season/{season_id}/sources/stream?episode=13")
            download_response = client.post(f"/api/library/season/{season_id}/download", json={"episode": 13})
            unlisted_source_response = client.get(f"/api/library/season/{season_id}/sources/stream?episode=15")
            unlisted_download_response = client.post(f"/api/library/season/{season_id}/download", json={"episode": 15})

        assert source_response.status_code == 409
        assert download_response.status_code == 409
        assert "not been released" in source_response.json()["detail"]
        assert "not been released" in download_response.json()["detail"]
        assert unlisted_source_response.status_code == 409
        assert unlisted_download_response.status_code == 409
        assert "not in the current release schedule" in unlisted_source_response.json()["detail"]
        assert "not in the current release schedule" in unlisted_download_response.json()["detail"]
        assert api.jobs()["active"] == []
    finally:
        close_connection()


def test_download_all_reports_unavailable_media_root_before_queueing(tmp_path, monkeypatch):
    from py_stremio.api import main as api
    from py_stremio.components.configs.app_settings import settings
    from py_stremio.storage.catalog import get_or_create_season, get_or_create_series
    from py_stremio.storage.db import close_connection

    monkeypatch.setenv("PY_STREMIO_DB", str(tmp_path / "unavailable-root.sqlite"))
    monkeypatch.setenv("PY_STREMIO_API_TOKEN", "")
    monkeypatch.setattr("py_stremio.storage.compat._storage_backend", "sqlite")
    monkeypatch.setattr(api, "_active_jobs", {})
    monkeypatch.setattr(settings, "ROOT_FOLDER", tmp_path / "unmounted-drive")
    close_connection()

    try:
        with TestClient(app) as client:
            series_id = get_or_create_series("Example Show", "series/Example Show")
            get_or_create_season(series_id, 1, "series/Example Show/s01", {
                "episode_count": 2,
                "available_episodes": [1, 2],
            })

            response = client.post("/api/jobs/download-quick")

        assert response.status_code == 409
        assert "Reconnect or remount the media drive" in response.json()["detail"]
        assert api.jobs()["active"] == []
    finally:
        close_connection()


def test_stop_download_endpoint_requests_cooperative_cancellation(tmp_path, monkeypatch):
    from py_stremio.api import main as api
    from py_stremio.utils.cancellation import clear_shutdown, shutdown_requested

    monkeypatch.setenv("PY_STREMIO_DB", str(tmp_path / "stop-download.sqlite"))
    monkeypatch.setenv("PY_STREMIO_API_TOKEN", "")
    monkeypatch.setattr(api, "_active_jobs", {
        "download-quick": {
            "job": "download-quick",
            "status": "running",
            "output": [],
            "progress": {},
        },
    })
    clear_shutdown()

    try:
        with TestClient(app) as client:
            response = client.post("/api/jobs/download/stop")

        assert response.status_code == 202
        assert response.json() == {"job": "download-quick", "status": "stopping"}
        assert api._active_jobs["download-quick"]["status"] == "stopping"
        assert api._active_jobs["download-quick"]["stop_requested"] is True
        assert shutdown_requested()
    finally:
        clear_shutdown()
