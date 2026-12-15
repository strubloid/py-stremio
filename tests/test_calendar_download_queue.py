from datetime import datetime, timedelta, timezone
from concurrent.futures import ThreadPoolExecutor
import threading
import time

from py_stremio.services import calendar
from py_stremio.storage.catalog import get_or_create_season, get_or_create_series, upsert_files
from py_stremio.storage.db import close_connection, fetchall, fetchone, init_db, transaction


def test_calendar_update_catches_up_and_does_not_repeat_completed_episode(tmp_path, monkeypatch):
    from py_stremio.components.configs.app_settings import settings
    from py_stremio.services import library_catalog
    from py_stremio.storage import catalog as catalog_storage

    monkeypatch.setenv("PY_STREMIO_DB", str(tmp_path / "episode-queue.sqlite"))
    monkeypatch.setattr("py_stremio.storage.compat._storage_backend", "sqlite")
    monkeypatch.setattr(settings, "ROOT_FOLDER", tmp_path / "media")
    monkeypatch.setattr(settings, "CALENDAR_RELEASE_GRACE_HOURS", 0)
    monkeypatch.setattr(settings, "MIN_COMPLETED_VIDEO_SIZE_MB", 0)
    monkeypatch.setattr(settings, "VALIDATE_DOWNLOAD_STRUCTURE", False)
    close_connection()
    init_db()

    root = settings.ROOT_FOLDER
    season_folder = root / "series" / "Example Show" / "s01"
    season_folder.mkdir(parents=True)
    series_id = get_or_create_series("Example Show", "series/Example Show", "tt1234567")
    season_id = get_or_create_season(series_id, 1, "series/Example Show/s01", {
        "enabled": True,
        "episode_count": 2,
        "available_episodes": [1, 2],
    })
    existing_files = []
    for episode in (1, 2):
        media = season_folder / f"Example.Show.S01E{episode:02d}.mkv"
        media.write_bytes(b"verified video")
        existing_files.append({
            "rel_path": media.name,
            "episode": episode,
            "size": media.stat().st_size,
            "mtime_ns": media.stat().st_mtime_ns,
            "is_part": False,
        })
    upsert_files("season", season_id, existing_files)
    release_at = (datetime.now(timezone.utc) - timedelta(days=40)).isoformat()
    monkeypatch.setattr(calendar, "get_series_calendar_episodes", lambda _imdb: [{
        "season": 1,
        "episode": 3,
        "title": "Overdue",
        "release_at": release_at,
    }])
    downloads = []

    def process(folder, **kwargs):
        downloads.append(kwargs["force_episode"])
        (folder / "Example.Show.S01E03.mkv").write_bytes(b"verified video")
        return {"downloaded": 1, "failed": 0}

    monkeypatch.setattr("py_stremio.components.download.processing.process_season_folder", process)
    def sync_catalog(_folders, **_kwargs):
        video = season_folder / "Example.Show.S01E03.mkv"
        upsert_files("season", season_id, existing_files + [{
            "rel_path": video.name,
            "episode": 3,
            "size": video.stat().st_size,
            "mtime_ns": video.stat().st_mtime_ns,
            "is_part": False,
        }])

    monkeypatch.setattr(library_catalog, "sync_catalog_from_folders", sync_catalog)
    monkeypatch.setattr(catalog_storage, "get_downloaded_episodes", lambda _kind, _owner: {3})

    first = calendar.update_calendar_downloads(force_refresh=True)
    second = calendar.update_calendar_downloads(force_refresh=True)

    state = fetchone(
        "SELECT status, attempt_count, completed_at, file_rel_path FROM episode_download_state WHERE series_id=? AND season=1 AND episode=3",
        (series_id,),
    )
    assert first["completed"] == 1
    assert second["evaluated"] == 0
    assert downloads == [3]
    assert state is not None
    assert state["status"] == "downloaded"
    assert state["attempt_count"] == 1
    assert state["completed_at"] is not None
    assert state["file_rel_path"] == "series/Example Show/s01/Example.Show.S01E03.mkv"
    close_connection()


def test_configuration_fallback_does_not_queue_episode_with_future_calendar_release(tmp_path, monkeypatch):
    from py_stremio.components.configs.app_settings import settings

    monkeypatch.setenv("PY_STREMIO_DB", str(tmp_path / "future-calendar-episode.sqlite"))
    monkeypatch.setattr("py_stremio.storage.compat._storage_backend", "sqlite")
    monkeypatch.setattr(settings, "DRY_RUN", True)
    close_connection()
    init_db()
    series_id = get_or_create_series("One Punch Man", "series/One Punch Man", "tt4508902")
    get_or_create_season(series_id, 3, "series/One Punch Man/s03", {
        "enabled": True,
        "episode_count": 13,
        "available_episodes": [13],
    })
    release_at = (datetime.now(timezone.utc) + timedelta(days=30)).isoformat()
    with transaction() as conn:
        conn.execute(
            """INSERT INTO calendar_episodes(series_id, season, episode, title, release_at)
               VALUES (?, 3, 13, 'Episode 13', ?)""",
            (series_id, release_at),
        )
    monkeypatch.setattr(calendar, "refresh_calendar", lambda **_kwargs: {"updated": 0, "failed": 0})

    result = calendar.update_calendar_downloads(force_refresh=False)

    assert result["evaluated"] == 0
    assert fetchone(
        "SELECT status FROM episode_download_state WHERE series_id=? AND season=3 AND episode=13",
        (series_id,),
    ) is None
    close_connection()


def test_configuration_fallback_still_queues_missing_episode_without_future_date(tmp_path, monkeypatch):
    from py_stremio.components.configs.app_settings import settings

    monkeypatch.setenv("PY_STREMIO_DB", str(tmp_path / "unlisted-calendar-episode.sqlite"))
    monkeypatch.setattr("py_stremio.storage.compat._storage_backend", "sqlite")
    monkeypatch.setattr(settings, "DRY_RUN", True)
    close_connection()
    init_db()
    series_id = get_or_create_series("Example", "series/Example", "tt1234567")
    get_or_create_season(series_id, 1, "series/Example/s01", {
        "enabled": True,
        "episode_count": 2,
        "available_episodes": [1, 2],
    })
    monkeypatch.setattr(calendar, "refresh_calendar", lambda **_kwargs: {"updated": 0, "failed": 0})

    result = calendar.update_calendar_downloads(force_refresh=False)

    assert result["evaluated"] == 2
    close_connection()


def test_calendar_schedule_does_not_fallback_to_undated_configured_episodes(tmp_path, monkeypatch):
    from py_stremio.components.configs.app_settings import settings

    monkeypatch.setenv("PY_STREMIO_DB", str(tmp_path / "complete-season-calendar.sqlite"))
    monkeypatch.setattr("py_stremio.storage.compat._storage_backend", "sqlite")
    monkeypatch.setattr(settings, "DRY_RUN", True)
    close_connection()
    init_db()
    now = datetime.now(timezone.utc)
    series_id = get_or_create_series("One Punch Man", "series/One Punch Man", "tt4508902")
    get_or_create_season(series_id, 3, "series/One Punch Man/s03", {
        "enabled": True,
        "episode_count": 15,
        "available_episodes": list(range(1, 16)),
    })
    with transaction() as conn:
        conn.executemany(
            """INSERT INTO calendar_episodes(series_id, season, episode, title, release_at)
               VALUES (?, 3, ?, ?, ?)""",
            [
                (series_id, episode, f"Episode {episode}", (now - timedelta(days=1)).isoformat())
                for episode in range(1, 13)
            ] + [
                (series_id, 13, "Episode 13", (now + timedelta(days=14)).isoformat()),
                (series_id, 14, "Episode 14", (now + timedelta(days=21)).isoformat()),
            ],
        )
    monkeypatch.setattr(calendar, "refresh_calendar", lambda **_kwargs: {"updated": 0, "failed": 0})

    result = calendar.update_calendar_downloads(force_refresh=False)

    assert result["evaluated"] == 12
    assert fetchone(
        "SELECT status FROM episode_download_state WHERE series_id=? AND season=3 AND episode=15",
        (series_id,),
    ) is None
    close_connection()


def test_failed_calendar_refresh_preserves_cached_schedule_and_success_timestamp(tmp_path, monkeypatch):
    monkeypatch.setenv("PY_STREMIO_DB", str(tmp_path / "calendar-preserve.sqlite"))
    monkeypatch.setattr("py_stremio.storage.compat._storage_backend", "sqlite")
    close_connection()
    init_db()
    series_id = get_or_create_series("Example Show", "series/Example Show", "tt1234567")
    monkeypatch.setattr(calendar, "get_series_calendar_episodes", lambda _imdb: [{
        "season": 1,
        "episode": 4,
        "title": "Known release",
        "release_at": "2025-02-01T12:00:00+00:00",
    }])
    assert calendar.refresh_series_calendar(series_id, "tt1234567", force=True)
    original_sync_row = fetchone("SELECT refreshed_at FROM calendar_sync WHERE series_id=?", (series_id,))
    assert original_sync_row is not None
    original_sync = original_sync_row["refreshed_at"]
    monkeypatch.setattr(calendar, "get_series_calendar_episodes", lambda _imdb: None)

    assert not calendar.refresh_series_calendar(series_id, "tt1234567", force=True)

    event = fetchone("SELECT title FROM calendar_episodes WHERE series_id=?", (series_id,))
    sync = fetchone("SELECT refreshed_at, last_error, coverage FROM calendar_sync WHERE series_id=?", (series_id,))
    assert event is not None
    assert sync is not None
    assert event["title"] == "Known release"
    assert sync["refreshed_at"] == original_sync
    assert sync["last_error"] == "ValueError"
    assert sync["coverage"] == "stale"
    close_connection()


def test_calendar_response_projects_ledger_status_without_mutating_it(tmp_path, monkeypatch):
    monkeypatch.setenv("PY_STREMIO_DB", str(tmp_path / "calendar-status.sqlite"))
    monkeypatch.setattr("py_stremio.storage.compat._storage_backend", "sqlite")
    close_connection()
    init_db()
    now = datetime.now(timezone.utc)
    release_at = (now - timedelta(days=3)).isoformat()
    series_id = get_or_create_series("Example Show", "series/Example Show", "tt1234567")
    with transaction() as conn:
        conn.execute(
            "INSERT INTO calendar_episodes(series_id, season, episode, title, release_at) VALUES (?, 1, 2, 'Episode', ?)",
            (series_id, release_at),
        )
        conn.execute(
            """INSERT INTO episode_download_state(series_id, season, episode, status, created_at, updated_at)
               VALUES (?, 1, 2, 'failed', ?, ?)""",
            (series_id, now.isoformat(), now.isoformat()),
        )
    month = calendar.get_calendar_month(now.year, now.month)

    event = next(item for item in month["events"] if item["series_id"] == series_id)
    state = fetchone("SELECT status FROM episode_download_state WHERE series_id=?", (series_id,))
    assert state is not None
    assert event["status"] == "failed"
    assert event["display_status"] == "failed"
    assert state["status"] == "failed"
    close_connection()


def test_schema_v7_migration_adds_episode_ledger_and_refresh_health(tmp_path, monkeypatch):
    monkeypatch.setenv("PY_STREMIO_DB", str(tmp_path / "calendar-migration.sqlite"))
    monkeypatch.setattr("py_stremio.storage.compat._storage_backend", "sqlite")
    close_connection()
    init_db()
    with transaction() as conn:
        conn.execute("DROP TABLE episode_download_state")
        conn.execute("ALTER TABLE calendar_sync DROP COLUMN coverage")
        conn.execute("ALTER TABLE calendar_sync DROP COLUMN last_error")
        conn.execute("ALTER TABLE calendar_sync DROP COLUMN attempted_at")
        conn.execute("UPDATE meta SET value='7' WHERE key='schema_version'")

    init_db()

    columns = {row["name"] for row in fetchall("SELECT name FROM pragma_table_info('episode_download_state')")}
    calendar_columns = {
        row["name"] for row in fetchall("SELECT name FROM pragma_table_info('calendar_sync')")
    }
    assert {"claim_token", "lease_expires_at", "completed_at", "file_rel_path"} <= columns
    assert {"attempted_at", "last_error", "coverage"} <= calendar_columns
    close_connection()


def test_concurrent_calendar_updates_claim_episode_once(tmp_path, monkeypatch):
    from py_stremio.components.configs.app_settings import settings
    from py_stremio.services import library_catalog

    monkeypatch.setenv("PY_STREMIO_DB", str(tmp_path / "calendar-concurrency.sqlite"))
    monkeypatch.setattr("py_stremio.storage.compat._storage_backend", "sqlite")
    monkeypatch.setattr(settings, "ROOT_FOLDER", tmp_path / "media")
    monkeypatch.setattr(settings, "CALENDAR_RELEASE_GRACE_HOURS", 0)
    monkeypatch.setattr(settings, "MIN_COMPLETED_VIDEO_SIZE_MB", 0)
    monkeypatch.setattr(settings, "VALIDATE_DOWNLOAD_STRUCTURE", False)
    close_connection()
    init_db()
    season_folder = settings.ROOT_FOLDER / "series" / "Example" / "s01"
    season_folder.mkdir(parents=True)
    series_id = get_or_create_series("Example", "series/Example", "tt1234567")
    season_id = get_or_create_season(series_id, 1, "series/Example/s01", {
        "enabled": True, "episode_count": 1, "available_episodes": [1],
    })
    monkeypatch.setattr(calendar, "get_series_calendar_episodes", lambda _imdb: [{
        "season": 1, "episode": 1, "title": "One",
        "release_at": (datetime.now(timezone.utc) - timedelta(days=2)).isoformat(),
    }])
    process_calls = []
    process_lock = threading.Lock()

    def process(folder, **_kwargs):
        with process_lock:
            process_calls.append(1)
        time.sleep(0.05)
        video = folder / "Example.S01E01.mkv"
        video.write_bytes(b"verified video")
        return {"downloaded": 1}

    def sync_catalog(_folders, **_kwargs):
        video = season_folder / "Example.S01E01.mkv"
        upsert_files("season", season_id, [{
            "rel_path": video.name, "episode": 1, "size": video.stat().st_size,
            "mtime_ns": video.stat().st_mtime_ns, "is_part": False,
        }])

    monkeypatch.setattr("py_stremio.components.download.processing.process_season_folder", process)
    monkeypatch.setattr(library_catalog, "sync_catalog_from_folders", sync_catalog)

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(lambda _index: calendar.update_calendar_downloads(force_refresh=True), range(2)))

    assert len(process_calls) == 1
    assert sum(item["completed"] for item in results) == 1
    state = fetchone(
        "SELECT status FROM episode_download_state WHERE series_id=? AND season=1 AND episode=1", (series_id,)
    )
    assert state is not None
    assert state["status"] == "downloaded"
    close_connection()
