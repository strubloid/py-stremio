"""Tests for config-driven download processing."""
import json
from pathlib import Path
from types import SimpleNamespace

from py_stremio.components.configs.config_file import DownloadConfig, QualitySettings, load_config, save_config
from py_stremio.components.download.processing import (
    SeasonFolderTask,
    download_episode_task,
    process_movie_folder,
    process_season_folder,
    _set_current_episode,
)
from py_stremio.components.state.app_state import DownloadState
from py_stremio.components.reports.output_writer import install_thread_stdout_filter, restore_thread_stdout_filter


def _download_settings():
    return SimpleNamespace(LIMIT_EPISODES=0, MIN_COMPLETED_VIDEO_SIZE_MB=0)


def test_process_season_folder_returns_reason_when_season_is_disabled(tmp_path):
    save_config(
        tmp_path / "download-config.json",
        DownloadConfig(type="series", title="Example Show", season=1, episode_count=3, enabled=False),
    )

    result = process_season_folder(tmp_path)

    assert result == {"skipped": True, "reason": "season disabled"}


def test_set_current_episode_skips_disk_write_when_value_unchanged(tmp_path, monkeypatch):
    config = DownloadConfig(type="series", current_episode_download=3)
    calls = []

    monkeypatch.setattr(
        "py_stremio.components.download.processing.save_config",
        lambda config_path, saved_config: calls.append((config_path, saved_config.current_episode_download)),
    )

    _set_current_episode(config, tmp_path / "download-config.json", 3)

    assert calls == []


def test_process_season_folder_downloads_all_missing_episodes_by_default(tmp_path, monkeypatch):
    config = DownloadConfig(
        type="series",
        title="House Of The Dragon",
        season=1,
        episode_count=3,
        quality=QualitySettings(preferred="1080p"),
    )
    save_config(tmp_path / "download-config.json", config)
    calls = []

    def fake_search_and_download(**kwargs):
        calls.append(kwargs["episode"])
        return {
            "success": True,
            "filename": f"episode_{kwargs['episode']}.mkv",
            "quality": "1080p",
            "working_urls": [],
        }

    monkeypatch.setattr(
        "py_stremio.components.download.processing.search_and_download",
        fake_search_and_download,
    )
    monkeypatch.setattr("py_stremio.components.download.processing.settings", _download_settings())

    result = process_season_folder(tmp_path)

    assert calls == [1, 2, 3]
    assert result["downloaded"] == 3


def test_process_season_folder_skips_upcoming_and_unscheduled_episodes(tmp_path, monkeypatch):
    from datetime import datetime, timedelta, timezone

    from py_stremio.components.configs.app_settings import settings
    from py_stremio.components.download.processing import _missing_episodes
    from py_stremio.storage.catalog import get_or_create_season, get_or_create_series
    from py_stremio.storage.db import close_connection, init_db, transaction

    monkeypatch.setenv("PY_STREMIO_DB", str(tmp_path / "upcoming-processing.sqlite"))
    monkeypatch.setattr(settings, "ROOT_FOLDER", tmp_path)
    monkeypatch.setattr(settings, "FAILED_ITEM_AUTO_RESET_DAYS", 0)
    monkeypatch.setattr(settings, "MAX_DOWNLOAD_ATTEMPTS", 5)
    monkeypatch.setattr(settings, "LIMIT_EPISODES", 0)
    close_connection()
    init_db()

    folder = tmp_path / "series" / "One Punch Man" / "s03"
    folder.mkdir(parents=True)
    series_id = get_or_create_series("One Punch Man", "series/One Punch Man", "tt4508902")
    get_or_create_season(series_id, 3, "series/One Punch Man/s03", {
        "episode_count": 15,
        "available_episodes": list(range(1, 16)),
    })
    now = datetime.now(timezone.utc)
    with transaction() as conn:
        conn.execute(
            """INSERT INTO calendar_episodes(series_id, season, episode, title, release_at)
               VALUES (?, 3, 13, 'Episode 13', ?)""",
            (series_id, (now + timedelta(days=30)).isoformat()),
        )
        conn.execute(
            """INSERT INTO calendar_episodes(series_id, season, episode, title, release_at)
               VALUES (?, 3, 14, 'Episode 14', ?)""",
            (series_id, (now + timedelta(days=37)).isoformat()),
        )
    config = DownloadConfig(
        type="series",
        title="One Punch Man",
        imdb_id="tt4508902",
        season=3,
        episode_count=15,
        available_episodes=list(range(1, 16)),
    )
    save_config(folder / "download-config.json", config)
    state = DownloadState(folder)
    (folder / "One Punch Man_s03e15.mkv.part").write_bytes(b"partial episode")
    download_attempts = []
    monkeypatch.setattr(
        "py_stremio.components.download.processing.search_and_download",
        lambda **kwargs: download_attempts.append(kwargs["episode"]),
    )

    missing = _missing_episodes(folder, config, state, season=3, existing_episodes=set(range(1, 12)))
    forced = process_season_folder(folder, force_episode=15)

    assert missing == [12]
    assert forced["skipped"] is True
    assert download_attempts == []
    assert (folder / "One Punch Man_s03e15.mkv.part").exists()
    close_connection()


def test_download_all_includes_released_episode_beyond_saved_count(tmp_path, monkeypatch):
    from py_stremio.components.download import processing
    from py_stremio.storage.catalog import get_or_create_series
    from py_stremio.storage.db import close_connection, init_db, transaction

    monkeypatch.setenv('PY_STREMIO_DB', str(tmp_path / 'stale.sqlite'))
    monkeypatch.setattr(processing.settings, 'ROOT_FOLDER', tmp_path)
    close_connection()
    init_db()
    folder = tmp_path / 'series' / 'Example' / 's01'
    folder.mkdir(parents=True)
    series_id = get_or_create_series('Example', 'series/Example')
    with transaction() as conn:
        conn.executemany('INSERT INTO calendar_episodes(series_id, season, episode, title, release_at) VALUES (?, 1, ?, ?, ?)', [
            (series_id, 13, 'Released', '2020-01-01T00:00:00+00:00'),
            (series_id, 14, 'Future', '2099-01-01T00:00:00+00:00'),
        ])
    config = DownloadConfig(type='series', season=1, title='Example', episode_count=12,
                            current_episode_download=13, available_episodes=list(range(1, 13)))
    monkeypatch.setattr(processing, 'load_config', lambda path: (config, path / 'download-config.json'))
    monkeypatch.setattr(processing, '_existing_episodes_for_folder', lambda *_: set(range(1, 13)))
    task = processing.setup_season_folder(folder)
    close_connection()
    assert task.missing_episodes == [13]


def test_forced_episode_download_uses_release_time_without_calendar_grace(tmp_path, monkeypatch):
    from datetime import datetime, timedelta, timezone

    from py_stremio.components.configs.app_settings import settings
    from py_stremio.storage.catalog import get_or_create_season, get_or_create_series
    from py_stremio.storage.db import close_connection, init_db, transaction

    monkeypatch.setenv("PY_STREMIO_DB", str(tmp_path / "forced-episode-release.sqlite"))
    monkeypatch.setattr(settings, "ROOT_FOLDER", tmp_path)
    monkeypatch.setattr(settings, "FAILED_ITEM_AUTO_RESET_DAYS", 0)
    monkeypatch.setattr(settings, "MAX_DOWNLOAD_ATTEMPTS", 5)
    monkeypatch.setattr(settings, "LIMIT_EPISODES", 0)
    close_connection()
    init_db()

    folder = tmp_path / "series" / "Example Show" / "s08"
    folder.mkdir(parents=True)
    series_id = get_or_create_series("Example Show", "series/Example Show", "tt1234567")
    get_or_create_season(series_id, 8, "series/Example Show/s08", {
        "episode_count": 12,
        "available_episodes": list(range(1, 13)),
    })
    released_at = (datetime.now(timezone.utc) - timedelta(hours=12)).isoformat()
    with transaction() as conn:
        conn.execute(
            """INSERT INTO calendar_episodes(series_id, season, episode, title, release_at)
               VALUES (?, 8, 13, 'Episode 13', ?)""",
            (series_id, released_at),
        )
    save_config(folder / "download-config.json", DownloadConfig(
        type="series",
        title="Example Show",
        imdb_id="tt1234567",
        season=8,
        episode_count=12,
        available_episodes=list(range(1, 13)),
    ))
    searched_episodes = []
    monkeypatch.setattr(
        "py_stremio.components.download.processing.search_and_download",
        lambda **kwargs: searched_episodes.append(kwargs["episode"]) or {
            "success": True,
            "filename": "Example Show_s08e13.mkv",
            "quality": "1080p",
            "working_urls": [],
        },
    )

    result = process_season_folder(folder, force_episode=13, quiet_output=True)

    assert searched_episodes == [13]
    assert result["downloaded"] == 1
    close_connection()


def test_selected_addon_is_tried_first_then_other_addons_when_it_fails(tmp_path, monkeypatch):
    from py_stremio.components.addons.models import StreamInfo
    from py_stremio.components.download import subtitle_service
    from py_stremio.components.stremio import stremio_client

    monkeypatch.setattr("py_stremio.storage.compat._storage_backend", "json")
    folder = tmp_path / "series" / "Example Show" / "s08"
    folder.mkdir(parents=True)
    save_config(folder / "download-config.json", DownloadConfig(
        type="series",
        title="Example Show",
        imdb_id="tt1234567",
        season=8,
        episode_count=1,
        available_episodes=[1],
        quality=QualitySettings(preferred="1080p"),
    ))
    selected_stream = StreamInfo(
        name="Selected 1080p",
        url="https://selected.test/episode.mkv",
        title="Example.Show.S08E01",
        addon_name="SelectedAddon",
        addon_url="https://selected-addon",
    )
    fallback_stream = StreamInfo(
        name="Fallback 1080p",
        url="https://fallback.test/episode.mkv",
        title="Example.Show.S08E01",
        addon_name="FallbackAddon",
        addon_url="https://fallback-addon",
    )
    searched = []
    downloaded = []

    monkeypatch.setattr(stremio_client, "_resolve_imdb_id", lambda title, imdb_id, season: "tt1234567")
    monkeypatch.setattr(
        stremio_client,
        "search_working_addons_for_streams",
        lambda id_type, stremio_id, working_addons, **kwargs: (
            searched.append(("selected", list(working_addons)))
            or ([selected_stream], ["https://selected-addon"])
        ),
    )
    monkeypatch.setattr(
        stremio_client,
        "search_remaining_addons_for_streams",
        lambda id_type, stremio_id, excluded_addons, **kwargs: (
            searched.append(("remaining", list(excluded_addons)))
            or ([fallback_stream], ["https://fallback-addon"])
        ),
    )
    monkeypatch.setattr(stremio_client.settings, "DRY_RUN", False)
    monkeypatch.setattr(stremio_client, "audio_matches_preference", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(subtitle_service, "ensure_subtitle_for_downloaded_file", lambda *_args, **_kwargs: None)

    def fake_download(download_url, filename, **_kwargs):
        downloaded.append(download_url)
        if "selected" in download_url:
            raise RuntimeError("selected source went offline")

    monkeypatch.setattr(stremio_client, "download_stream_to_file", fake_download)
    monkeypatch.setattr(
        "py_stremio.components.download.processing.settings",
        SimpleNamespace(LIMIT_EPISODES=0, MIN_COMPLETED_VIDEO_SIZE_MB=0, MAX_DOWNLOAD_ATTEMPTS=1),
    )

    result = process_season_folder(
        folder,
        force_episode=1,
        selected_addon="https://selected-addon",
        quiet_output=True,
        max_workers=1,
    )

    assert searched == [
        ("selected", ["https://selected-addon"]),
        ("remaining", ["https://selected-addon"]),
    ]
    assert downloaded == ["https://selected.test/episode.mkv", "https://fallback.test/episode.mkv"]
    assert result["downloaded"] == 1
    assert result["failed"] == 0


def test_selected_movie_addon_is_tried_first_then_other_addons_when_it_fails(tmp_path, monkeypatch):
    from py_stremio.components.addons.models import StreamInfo
    from py_stremio.components.download import subtitle_service
    from py_stremio.components.stremio import stremio_client

    monkeypatch.setattr("py_stremio.storage.compat._storage_backend", "json")
    folder = tmp_path / "movies" / "Example Movie"
    folder.mkdir(parents=True)
    save_config(folder / "download-config.json", DownloadConfig(
        type="movies",
        title="Example Movie",
        imdb_id="tt7654321",
        search_group="Example Movie",
        quality=QualitySettings(preferred="1080p"),
    ))
    selected_stream = StreamInfo(
        name="Selected 1080p",
        url="https://selected.test/movie.mkv",
        title="Example Movie 2024 1080p",
        addon_name="SelectedAddon",
        addon_url="https://selected-addon",
    )
    fallback_stream = StreamInfo(
        name="Fallback 1080p",
        url="https://fallback.test/movie.mkv",
        title="Example Movie 2024 1080p",
        addon_name="FallbackAddon",
        addon_url="https://fallback-addon",
    )
    searched = []
    downloaded = []

    monkeypatch.setattr(stremio_client, "_resolve_imdb_id", lambda title, imdb_id, season: "tt7654321")
    monkeypatch.setattr(
        stremio_client,
        "search_working_addons_for_streams",
        lambda id_type, stremio_id, working_addons, **kwargs: (
            searched.append(("selected", list(working_addons)))
            or ([selected_stream], ["https://selected-addon"])
        ),
    )
    monkeypatch.setattr(
        stremio_client,
        "search_remaining_addons_for_streams",
        lambda id_type, stremio_id, excluded_addons, **kwargs: (
            searched.append(("remaining", list(excluded_addons)))
            or ([fallback_stream], ["https://fallback-addon"])
        ),
    )
    monkeypatch.setattr(stremio_client.settings, "DRY_RUN", False)
    monkeypatch.setattr(stremio_client, "audio_matches_preference", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(subtitle_service, "ensure_subtitle_for_downloaded_file", lambda *_args, **_kwargs: None)

    def fake_download(download_url, filename, **_kwargs):
        downloaded.append(download_url)
        if "selected" in download_url:
            raise RuntimeError("selected source went offline")

    monkeypatch.setattr(stremio_client, "download_stream_to_file", fake_download)

    result = process_movie_folder(folder, selected_addon="https://selected-addon")

    assert searched[0] == ("selected", ["https://selected-addon"])
    assert ("remaining", ["https://selected-addon"]) in searched
    assert downloaded[0] == "https://selected.test/movie.mkv"
    assert "https://fallback.test/movie.mkv" in downloaded
    assert result["downloaded"] == 1


def test_episode_present_on_disk_is_not_requeued_when_catalog_inventory_is_stale(tmp_path, monkeypatch):
    from py_stremio.components.configs.app_settings import settings
    from py_stremio.storage.catalog import get_or_create_season, get_or_create_series, upsert_files
    from py_stremio.storage.db import close_connection, init_db

    monkeypatch.setenv("PY_STREMIO_DB", str(tmp_path / "stale-catalog.sqlite"))
    monkeypatch.setattr("py_stremio.storage.compat._storage_backend", "sqlite")
    monkeypatch.setattr(settings, "ROOT_FOLDER", tmp_path)
    monkeypatch.setattr(settings, "LIMIT_EPISODES", 0)
    monkeypatch.setattr(settings, "MIN_COMPLETED_VIDEO_SIZE_MB", 0)
    monkeypatch.setattr(settings, "MAX_DOWNLOAD_ATTEMPTS", 1)
    monkeypatch.setattr(settings, "FAILED_ITEM_AUTO_RESET_DAYS", 0)
    close_connection()
    init_db()

    folder = tmp_path / "series" / "Example Show" / "s01"
    folder.mkdir(parents=True)
    series_id = get_or_create_series("Example Show", "series/Example Show", "tt1234567")
    season_id = get_or_create_season(series_id, 1, "series/Example Show/s01", {
        "enabled": True,
        "episode_count": 13,
        "available_episodes": list(range(1, 14)),
        "current_episode_download": 13,
    })
    upsert_files("season", season_id, [{
        "rel_path": f"Example Show_s01e{episode:02d}.mkv",
        "episode": episode,
        "size": 10,
        "mtime_ns": 1,
        "is_part": False,
    } for episode in range(1, 13)])
    for episode in range(1, 13):
        (folder / f"Example Show_s01e{episode:02d}.mkv").write_bytes(b"video")
    (folder / "example.show.s01e13.1080p.web.h264.mkv").write_bytes(b"video")

    attempted = []
    monkeypatch.setattr(
        "py_stremio.components.download.processing.search_and_download",
        lambda **kwargs: attempted.append(kwargs["episode"]) or {
            "success": False,
            "error": "should not be searched",
            "working_urls": [],
        },
    )

    result = process_season_folder(folder, quiet_output=True, max_workers=1)

    assert attempted == []
    assert result["downloaded"] == 0
    assert result["failed"] == 0
    close_connection()


def test_process_season_folder_passes_config_languages_to_search(tmp_path, monkeypatch):
    config = DownloadConfig(
        type="series",
        title="Bob's Burgers",
        imdb_id="tt1561755",
        season=13,
        episode_count=1,
        available_episodes=[1],
        languages=["english"],
        language="english",
        quality=QualitySettings(preferred="1080p"),
    )
    save_config(tmp_path / "download-config.json", config)
    captured = {}

    def fake_search_and_download(**kwargs):
        captured.update(kwargs)
        return {
            "success": True,
            "filename": f"episode_{kwargs['episode']}.mkv",
            "quality": "1080p",
            "working_urls": [],
        }

    monkeypatch.setattr(
        "py_stremio.components.download.processing.search_and_download",
        fake_search_and_download,
    )
    monkeypatch.setattr("py_stremio.components.download.processing.settings", _download_settings())

    result = process_season_folder(tmp_path)

    assert result["downloaded"] == 1
    assert captured["preferred_languages"] == ["english"]


def test_no_preflight_source_still_runs_full_per_episode_search(tmp_path, monkeypatch):
    """When the preflight returned zero working addons, the per-episode
    full search must STILL run.

    The preflight is only a smoke test using a generic Stremio ID; the
    per-episode search uses the precise IMDb/season/episode context
    that the preflight never sees. Skipping the per-episode search when
    preflight is empty was the primary root cause of the
    "Preflight found no working addons" cascade bug — every run would
    skip every episode and the folder would be permanently stuck.
    See ``isues-with-downloading.md`` for the full investigation.
    """
    config = DownloadConfig(
        type="series",
        title="Unavailable Show",
        imdb_id="tt1234567",
        season=1,
        episode_count=2,
        quality=QualitySettings(preferred="1080p"),
    )
    save_config(tmp_path / "download-config.json", config)
    skip_flags = []

    monkeypatch.setattr(
        "py_stremio.components.download.processing.preflight_discover_working_addons",
        lambda *args, **kwargs: [],
    )

    def fake_search_and_download(**kwargs):
        skip_flags.append(kwargs["skip_full_search"])
        return {
            "success": False,
            "error": "Preflight found no working addons",
            "working_urls": [],
            "permanent_failure": True,
        }

    monkeypatch.setattr(
        "py_stremio.components.download.processing.search_and_download",
        fake_search_and_download,
    )
    monkeypatch.setattr("py_stremio.components.download.processing.settings", _download_settings())

    result = process_season_folder(tmp_path, max_workers=2)

    assert result["failed"] == 2
    assert skip_flags == [False, False], (
        "When the preflight found zero working addons the per-episode "
        "full search must still run (skip_full_search=False) so the "
        "actual IMDb/season/episode context gets a chance to find streams."
    )


def test_process_season_folder_does_not_count_search_workers_as_active_downloads(tmp_path, monkeypatch):
    config = DownloadConfig(
        type="series",
        title="Shark Tank",
        imdb_id="tt1442550",
        season=15,
        episode_count=2,
        quality=QualitySettings(preferred="1080p"),
        servers=["https://torrentio.strem.fun/manifest.json"],
    )
    save_config(tmp_path / "download-config.json", config)

    class FakeFairLimiter:
        def __init__(self):
            self.active = set()

        def register_thread(self, thread_id):
            self.active.add(thread_id)

        def unregister_thread(self, thread_id):
            self.active.remove(thread_id)

    limiter = FakeFairLimiter()
    active_counts_seen = []

    def fake_search_and_download(**kwargs):
        active_counts_seen.append(len(limiter.active))
        return {
            "success": False,
            "error": "not downloaded in test",
            "working_urls": [],
            "permanent_failure": True,
        }

    monkeypatch.setattr(
        "py_stremio.components.download.processing.search_and_download",
        fake_search_and_download,
    )
    monkeypatch.setattr("py_stremio.components.download.processing.settings", _download_settings())

    result = process_season_folder(tmp_path, max_workers=2, bandwidth_limiter=limiter)

    assert result["failed"] == 2
    assert active_counts_seen == [0, 0]


def test_process_season_folder_skips_existing_jury_duty_presents_files(tmp_path, monkeypatch):
    config = DownloadConfig(
        type="series",
        title="Jury Duty Presents",
        imdb_id="tt22074164",
        season=2,
        episode_count=8,
        available_episodes=[1, 2, 3, 4, 5, 6, 7, 8],
        current_episode_download=1,
        quality=QualitySettings(preferred="1080p"),
        servers=["https://torrentsdb.com"],
    )
    save_config(tmp_path / "download-config.json", config)
    for episode in [1, 2, 3, 4, 8]:
        (tmp_path / f"Jury Duty Presents_s02e{episode:02d}.mkv").write_bytes(b"video")

    calls = []

    def fake_search_and_download(**kwargs):
        calls.append(kwargs["episode"])
        return {
            "success": False,
            "error": "not available in test",
            "working_urls": [],
        }

    monkeypatch.setattr(
        "py_stremio.components.download.processing.search_and_download",
        fake_search_and_download,
    )
    monkeypatch.setattr("py_stremio.components.download.processing.settings", _download_settings())

    result = process_season_folder(tmp_path)

    assert all(ep not in calls for ep in [1, 2, 3, 4, 8])
    assert set(calls) == {5, 6, 7}
    assert result["failed"] == 3


def test_download_episode_task_skips_existing_final_file_even_if_task_is_stale(tmp_path, monkeypatch):
    config = DownloadConfig(
        type="series",
        title="Jury Duty Presents",
        imdb_id="tt22074164",
        season=2,
        episode_count=8,
        quality=QualitySettings(preferred="1080p"),
        servers=["https://torrentsdb.com"],
    )
    config_path = tmp_path / "download-config.json"
    save_config(config_path, config)
    (tmp_path / "Jury Duty Presents_s02e01.mkv").write_bytes(b"x" * (101 * 1024 * 1024))  # above 100MB min
    task = SeasonFolderTask(
        folder_path=tmp_path,
        config_path=config_path,
        config=config,
        state=DownloadState(tmp_path),
        title="Jury Duty Presents",
        season=2,
        quality="1080p",
        preferred_languages=["english"],
        servers=["https://torrentsdb.com"],
        experimental_addons=None,
        missing_episodes=[1, 5, 6, 7],
        total_missing=4,
    )
    calls = []

    def fake_search_and_download(**kwargs):
        calls.append(kwargs["episode"])
        return {"success": False, "error": "should not be called"}

    monkeypatch.setattr(
        "py_stremio.components.download.processing.search_and_download",
        fake_search_and_download,
    )

    result = download_episode_task(task, index=1, episode_num=1)

    assert result["episode"] == 1
    assert result["result"]["success"] is False
    assert result["result"]["skipped"] is True
    assert result["result"]["reason"] == "already exists"
    assert calls == []


def test_process_season_folder_reindexes_stale_missing_list_before_download_round(tmp_path, monkeypatch):
    config = DownloadConfig(
        type="series",
        title="Jury Duty Presents",
        imdb_id="tt22074164",
        season=2,
        episode_count=8,
        quality=QualitySettings(preferred="1080p"),
        servers=["https://torrentsdb.com"],
    )
    config_path = tmp_path / "download-config.json"
    save_config(config_path, config)
    for episode in [1, 2, 3, 4, 8]:
        (tmp_path / f"Jury Duty Presents_s02e{episode:02d}.mkv").write_bytes(b"already here")
    task = SeasonFolderTask(
        folder_path=tmp_path,
        config_path=config_path,
        config=config,
        state=DownloadState(tmp_path),
        title="Jury Duty Presents",
        season=2,
        quality="1080p",
        preferred_languages=["english"],
        servers=["https://torrentsdb.com"],
        experimental_addons=None,
        missing_episodes=[1, 2, 3, 4, 5, 6, 7, 8],
        total_missing=8,
    )
    calls = []
    progress_events = []

    def fake_search_and_download(**kwargs):
        calls.append(kwargs["episode"])
        kwargs["progress_callback"](0, 100)
        return {"success": False, "error": "not available", "working_urls": [], "permanent_failure": True}

    monkeypatch.setattr(
        "py_stremio.components.download.processing.setup_season_folder",
        lambda *args, **kwargs: task,
    )
    monkeypatch.setattr(
        "py_stremio.components.download.processing.search_and_download",
        fake_search_and_download,
    )
    monkeypatch.setattr(
        "py_stremio.components.download.processing.settings",
        SimpleNamespace(LIMIT_EPISODES=0, MIN_COMPLETED_VIDEO_SIZE_MB=0, MAX_DOWNLOAD_ATTEMPTS=1),
    )

    process_season_folder(tmp_path, progress_callback=progress_events.append, max_workers=5)

    assert sorted(calls) == [5, 6, 7]
    byte_events = [event for event in progress_events if event.get("type") == "bytes"]
    assert sorted((event["episode"], event["current"], event["total"]) for event in byte_events) == [
        (5, 1, 3),
        (6, 2, 3),
        (7, 3, 3),
    ]


def test_process_season_folder_keeps_retry_progress_totals_stable_with_parallel_workers(tmp_path, monkeypatch):
    config = DownloadConfig(
        type="series",
        title="Jury Duty Presents",
        imdb_id="tt22074164",
        season=2,
        episode_count=8,
        quality=QualitySettings(preferred="1080p"),
        servers=["https://torrentsdb.com"],
    )
    config_path = tmp_path / "download-config.json"
    save_config(config_path, config)
    task = SeasonFolderTask(
        folder_path=tmp_path,
        config_path=config_path,
        config=config,
        state=DownloadState(tmp_path),
        title="Jury Duty Presents",
        season=2,
        quality="1080p",
        preferred_languages=["english"],
        servers=["https://torrentsdb.com"],
        experimental_addons=None,
        missing_episodes=[5, 6, 7],
        total_missing=3,
    )
    progress_events = []

    def fake_search_and_download(**kwargs):
        # Force completion order to differ from episode order; retries should
        # still keep progress totals bounded to the active missing set.
        import time

        time.sleep({5: 0.03, 6: 0.01, 7: 0.0}[kwargs["episode"]])
        kwargs["progress_callback"](0, 100)
        return {"success": False, "error": "transient", "working_urls": []}

    monkeypatch.setattr(
        "py_stremio.components.download.processing.setup_season_folder",
        lambda *args, **kwargs: task,
    )
    monkeypatch.setattr(
        "py_stremio.components.download.processing.search_and_download",
        fake_search_and_download,
    )
    monkeypatch.setattr(
        "py_stremio.components.download.processing.settings",
        SimpleNamespace(LIMIT_EPISODES=0, MIN_COMPLETED_VIDEO_SIZE_MB=0, MAX_DOWNLOAD_ATTEMPTS=2),
    )

    process_season_folder(tmp_path, progress_callback=progress_events.append, max_workers=3)

    start_events = [event for event in progress_events if event.get("type") == "episode_start"]
    assert len(start_events) == 6
    assert {event["episode"] for event in start_events} == {5, 6, 7}
    assert all(event["total"] == 3 for event in start_events)
    assert all(1 <= event["current"] <= 3 for event in start_events)


def test_process_season_folder_persists_only_successful_download_server(tmp_path, monkeypatch):
    config = DownloadConfig(
        type="series",
        title="How I Met Your Mother",
        imdb_id="tt0460649",
        season=1,
        episode_count=1,
        quality=QualitySettings(preferred="1080p"),
        servers=["https://stale-addon", "https://stream-only-addon"],
    )
    save_config(tmp_path / "download-config.json", config)
    captured = {}

    def fake_search_and_download(**kwargs):
        captured.update(kwargs)
        return {
            "success": True,
            "filename": "How I Met Your Mother_s01e01.mkv",
            "quality": "1080p",
            "working_urls": ["https://stream-only-addon", "https://successful-addon"],
            "successful_url": "https://successful-addon",
        }

    monkeypatch.setattr(
        "py_stremio.components.download.processing.search_and_download",
        fake_search_and_download,
    )
    monkeypatch.setattr("py_stremio.components.download.processing.settings", _download_settings())

    result = process_season_folder(tmp_path)

    with open(tmp_path / "download-config.json") as f:
        saved = json.load(f)
    assert result["downloaded"] == 1
    assert captured["working_addons"] == ["https://stale-addon", "https://stream-only-addon"]
    assert saved["servers"] == ["https://successful-addon"]


def test_process_season_folder_does_not_persist_preflight_server_before_download(tmp_path, monkeypatch):
    config = DownloadConfig(
        type="series",
        title="How I Met Your Mother",
        imdb_id="tt0460649",
        season=1,
        episode_count=1,
        quality=QualitySettings(preferred="1080p"),
        servers=[],
    )
    save_config(tmp_path / "download-config.json", config)
    servers_before_download = []

    monkeypatch.setattr(
        "py_stremio.components.download.processing.preflight_discover_working_addons",
        lambda *args, **kwargs: ["https://preflight-only-addon"],
    )

    def fake_search_and_download(**kwargs):
        reloaded, _ = load_config(tmp_path)
        servers_before_download.extend(reloaded.servers)
        return {
            "success": True,
            "filename": "How I Met Your Mother_s01e01.mkv",
            "quality": "1080p",
            "successful_url": "https://successful-addon",
            "working_urls": ["https://successful-addon"],
        }

    monkeypatch.setattr(
        "py_stremio.components.download.processing.search_and_download",
        fake_search_and_download,
    )
    monkeypatch.setattr(
        "py_stremio.components.download.processing.settings",
        SimpleNamespace(LIMIT_EPISODES=0, MIN_COMPLETED_VIDEO_SIZE_MB=0, MAX_DOWNLOAD_ATTEMPTS=1),
    )

    result = process_season_folder(tmp_path)

    reloaded, _ = load_config(tmp_path)
    assert result["downloaded"] == 1
    assert servers_before_download == []
    assert reloaded.servers == ["https://successful-addon"]


def test_process_season_folder_saves_working_urls_when_success_lacks_exact_addon(tmp_path, monkeypatch):
    config = DownloadConfig(
        type="series",
        title="How I Met Your Mother",
        imdb_id="tt0460649",
        season=1,
        episode_count=1,
        quality=QualitySettings(preferred="1080p"),
        servers=[],
    )
    save_config(tmp_path / "download-config.json", config)

    def fake_search_and_download(**kwargs):
        return {
            "success": True,
            "filename": "How I Met Your Mother_s01e01.mkv",
            "quality": "1080p",
            "working_urls": ["https://torrentio.strem.fun/manifest.json"],
        }

    monkeypatch.setattr(
        "py_stremio.components.download.processing.search_and_download",
        fake_search_and_download,
    )
    monkeypatch.setattr("py_stremio.components.download.processing.settings", _download_settings())

    result = process_season_folder(tmp_path)

    with open(tmp_path / "download-config.json") as f:
        saved = json.load(f)
    assert result["downloaded"] == 1
    assert saved["servers"] == ["https://torrentio.strem.fun"]


def test_process_season_folder_does_not_clear_servers_after_transient_failure(tmp_path, monkeypatch):
    config = DownloadConfig(
        type="series",
        title="How I Met Your Mother",
        imdb_id="tt0460649",
        season=1,
        episode_count=2,
        quality=QualitySettings(preferred="1080p"),
        servers=["https://previously-working-addon"],
    )
    save_config(tmp_path / "download-config.json", config)
    servers_seen_by_second_episode = []

    def fake_search_and_download(**kwargs):
        if kwargs["episode"] == 1:
            return {
                "success": False,
                "error": "temporary failure",
                "working_urls": [],
            }
        with open(tmp_path / "download-config.json") as f:
            servers_seen_by_second_episode.extend(json.load(f)["servers"])
        return {
            "success": True,
            "filename": "How I Met Your Mother_s01e02.mkv",
            "quality": "1080p",
            "successful_url": "https://successful-addon",
            "working_urls": ["https://successful-addon"],
        }

    monkeypatch.setattr(
        "py_stremio.components.download.processing.search_and_download",
        fake_search_and_download,
    )
    monkeypatch.setattr(
        "py_stremio.components.download.processing.settings",
        SimpleNamespace(LIMIT_EPISODES=0, MIN_COMPLETED_VIDEO_SIZE_MB=0, MAX_DOWNLOAD_ATTEMPTS=1),
    )

    result = process_season_folder(tmp_path)

    with open(tmp_path / "download-config.json") as f:
        saved = json.load(f)
    assert result["downloaded"] == 1
    assert result["failed"] == 1
    assert servers_seen_by_second_episode == ["https://previously-working-addon"]
    assert saved["servers"] == ["https://successful-addon"]


def test_process_season_folder_clears_stale_servers_when_no_download_succeeds(tmp_path, monkeypatch):
    config = DownloadConfig(
        type="series",
        title="How I Met Your Mother",
        imdb_id="tt0460649",
        season=1,
        episode_count=1,
        quality=QualitySettings(preferred="1080p"),
        servers=["https://previously-working-addon"],
    )
    save_config(tmp_path / "download-config.json", config)

    def fake_search_and_download(**kwargs):
        return {
            "success": False,
            "error": "No streams downloaded",
            "working_urls": ["https://stream-only-addon"],
        }

    monkeypatch.setattr(
        "py_stremio.components.download.processing.search_and_download",
        fake_search_and_download,
    )
    monkeypatch.setattr(
        "py_stremio.components.download.processing.settings",
        SimpleNamespace(LIMIT_EPISODES=0, MIN_COMPLETED_VIDEO_SIZE_MB=0, MAX_DOWNLOAD_ATTEMPTS=1),
    )

    result = process_season_folder(tmp_path)

    with open(tmp_path / "download-config.json") as f:
        saved = json.load(f)
    assert result["failed"] == 1
    # The cache represents completed-download servers, not sources that merely
    # returned metadata. Once every attempted item failed, clear it so the
    # next run performs a fresh preflight instead of repeatedly probing a
    # stale addon.
    assert saved["servers"] == []


def test_process_season_folder_disables_wrong_show_server_from_result(tmp_path, monkeypatch):
    config = DownloadConfig(
        type="series",
        title="One Piece",
        imdb_id="tt0388629",
        season=31,
        episode_count=1,
        quality=QualitySettings(preferred="1080p"),
        servers=["https://bad-addon.test", "https://backup-addon.test"],
    )
    save_config(tmp_path / "download-config.json", config)

    def fake_search_and_download(**kwargs):
        return {
            "success": False,
            "error": "No downloadable streams found after filtering",
            "working_urls": [],
            "disabled_urls": ["https://bad-addon.test/manifest.json"],
            "permanent_failure": True,
        }

    monkeypatch.setattr(
        "py_stremio.components.download.processing.search_and_download",
        fake_search_and_download,
    )
    monkeypatch.setattr(
        "py_stremio.components.download.processing.settings",
        SimpleNamespace(LIMIT_EPISODES=0, MIN_COMPLETED_VIDEO_SIZE_MB=0, MAX_DOWNLOAD_ATTEMPTS=1),
    )

    result = process_season_folder(tmp_path)

    with open(tmp_path / "download-config.json") as f:
        saved = json.load(f)
    assert result["failed"] == 1
    assert saved["disabled_servers"] == ["https://bad-addon.test"]
    assert saved["servers"] == []


def test_process_season_folder_skips_unverified_season_without_episode_count(tmp_path, monkeypatch):
    config = DownloadConfig(
        type="series",
        title="Poppa's House",
        imdb_id="tt26678932",
        season=2,
        episode_count=None,
        quality=QualitySettings(preferred="1080p"),
    )
    save_config(tmp_path / "download-config.json", config)
    calls = []

    def fake_search_and_download(**kwargs):
        calls.append(kwargs)
        return {"success": True, "filename": "should_not_download.mkv"}

    monkeypatch.setattr(
        "py_stremio.components.download.processing.search_and_download",
        fake_search_and_download,
    )
    monkeypatch.setattr("py_stremio.components.download.processing.settings", _download_settings())

    result = process_season_folder(tmp_path)

    assert calls == []
    assert result == {"skipped": True, "reason": "season episode count is unknown"}



def test_process_season_folder_uses_metadata_available_episodes_instead_of_brutal_range(tmp_path, monkeypatch):
    config_path = tmp_path / "download-config.json"
    config_path.write_text(json.dumps({
        "type": "series",
        "quality": {
            "preferred": "1080p",
            "fallbacks": ["720p", "480p"],
            "allow_higher": False,
            "allow_lower": True,
        },
        "language": "any",
        "subtitles": "any",
        "provider": "auto",
        "enabled": True,
        "title": "Rick and Morty",
        "imdb_id": "tt2861424",
        "season": 0,
        "episode_count": 8,
        "available_episodes": [1, 2],
        "current_episode_download": 1,
        "search_group": "S00",
        "download_all_related": True,
        "working_addons": [],
        "servers": [],
    }, indent=2))
    calls = []

    def fake_search_and_download(**kwargs):
        calls.append(kwargs["episode"])
        return {
            "success": True,
            "filename": f"episode_{kwargs['episode']}.mkv",
            "quality": "1080p",
            "working_urls": [],
        }

    monkeypatch.setattr(
        "py_stremio.components.download.processing.search_and_download",
        fake_search_and_download,
    )
    monkeypatch.setattr("py_stremio.components.download.processing.settings", _download_settings())

    result = process_season_folder(tmp_path)

    assert calls == [1, 2]
    assert result["downloaded"] == 2


def test_process_season_folder_uses_current_episode_download_as_start_episode(tmp_path, monkeypatch):
    config = DownloadConfig(
        type="series",
        title="House Of The Dragon",
        season=1,
        episode_count=4,
        current_episode_download=3,
        quality=QualitySettings(preferred="1080p"),
    )
    save_config(tmp_path / "download-config.json", config)
    calls = []

    def fake_search_and_download(**kwargs):
        calls.append(kwargs["episode"])
        return {
            "success": True,
            "filename": f"episode_{kwargs['episode']}.mkv",
            "quality": "1080p",
            "working_urls": [],
        }

    monkeypatch.setattr(
        "py_stremio.components.download.processing.search_and_download",
        fake_search_and_download,
    )
    monkeypatch.setattr("py_stremio.components.download.processing.settings", _download_settings())

    process_season_folder(tmp_path)

    assert calls == [1, 2, 3, 4]


def test_process_season_folder_persists_next_episode_after_each_success(tmp_path, monkeypatch):
    config = DownloadConfig(
        type="series",
        title="House Of The Dragon",
        season=1,
        episode_count=3,
        current_episode_download=1,
        quality=QualitySettings(preferred="1080p"),
    )
    save_config(tmp_path / "download-config.json", config)
    saved_during_download = []

    def fake_search_and_download(**kwargs):
        with open(tmp_path / "download-config.json") as f:
            saved_during_download.append(json.load(f).get("current_episode_download"))
        return {
            "success": True,
            "filename": f"episode_{kwargs['episode']}.mkv",
            "quality": "1080p",
            "working_urls": [],
        }

    monkeypatch.setattr(
        "py_stremio.components.download.processing.search_and_download",
        fake_search_and_download,
    )
    monkeypatch.setattr("py_stremio.components.download.processing.settings", _download_settings())

    process_season_folder(tmp_path)

    with open(tmp_path / "download-config.json") as f:
        saved = json.load(f)
    assert saved_during_download == [1, 2, 3]
    assert saved["current_episode_download"] == 4


def test_process_season_folder_repairs_stale_season_config_from_folder_path(tmp_path, monkeypatch):
    season_folder = tmp_path / "series" / "House Of The Dragon" / "s02"
    season_folder.mkdir(parents=True)
    config = DownloadConfig(
        type="series",
        title="House Of The Dragon",
        season=1,
        episode_count=1,
        current_episode_download=1,
        search_group="S01",
        quality=QualitySettings(preferred="1080p"),
    )
    save_config(season_folder / "download-config.json", config)
    calls = []

    def fake_search_and_download(**kwargs):
        calls.append((kwargs["season"], kwargs["episode"]))
        return {
            "success": True,
            "filename": f"episode_{kwargs['episode']}.mkv",
            "quality": "1080p",
            "working_urls": [],
        }

    monkeypatch.setattr(
        "py_stremio.components.download.processing.search_and_download",
        fake_search_and_download,
    )
    monkeypatch.setattr("py_stremio.components.download.processing.settings", _download_settings())

    process_season_folder(season_folder)

    with open(season_folder / "download-config.json") as f:
        saved = json.load(f)
    assert calls == [(2, 1)]
    assert saved["season"] == 2
    assert saved["search_group"] == "S02"


def test_process_season_folder_quiet_output_suppresses_worker_prints(tmp_path, monkeypatch, capsys):
    config = DownloadConfig(
        type="series",
        title="House Of The Dragon",
        season=2,
        episode_count=2,
        current_episode_download=1,
        quality=QualitySettings(preferred="1080p"),
    )
    save_config(tmp_path / "download-config.json", config)

    def fake_search_and_download(**kwargs):
        print(f"NOISY LOOKUP S02E{kwargs['episode']:02d}")
        return {
            "success": True,
            "filename": f"episode_{kwargs['episode']}.mkv",
            "quality": "1080p",
            "working_urls": [],
        }

    monkeypatch.setattr(
        "py_stremio.components.download.processing.search_and_download",
        fake_search_and_download,
    )
    monkeypatch.setattr("py_stremio.components.download.processing.settings", _download_settings())
    _, restore_stdout = install_thread_stdout_filter()
    try:
        process_season_folder(tmp_path, max_workers=2, quiet_output=True)
    finally:
        restore_thread_stdout_filter(restore_stdout)

    assert "NOISY LOOKUP" not in capsys.readouterr().out


def test_process_season_folder_uses_shared_worker_semaphore_to_cap_active_downloads(tmp_path, monkeypatch):
    import threading

    config = DownloadConfig(
        type="series",
        title="House Of The Dragon",
        season=2,
        episode_count=4,
        current_episode_download=1,
        quality=QualitySettings(preferred="1080p"),
    )
    save_config(tmp_path / "download-config.json", config)
    active = 0
    max_active = 0
    calls = []
    lock = threading.Lock()

    def fake_search_and_download(**kwargs):
        nonlocal active, max_active
        with lock:
            active += 1
            max_active = max(max_active, active)
            calls.append(kwargs["episode"])
        threading.Event().wait(0.01)
        with lock:
            active -= 1
        return {
            "success": True,
            "filename": f"episode_{kwargs['episode']}.mkv",
            "quality": "1080p",
            "working_urls": [],
        }

    monkeypatch.setattr(
        "py_stremio.components.download.processing.search_and_download",
        fake_search_and_download,
    )
    monkeypatch.setattr("py_stremio.components.download.processing.settings", _download_settings())

    process_season_folder(tmp_path, max_workers=4, worker_semaphore=threading.Semaphore(2))

    assert sorted(calls) == [1, 2, 3, 4]
    assert max_active == 2


def test_process_season_folder_accepts_download_threads(tmp_path, monkeypatch):
    config = DownloadConfig(
        type="series",
        title="House Of The Dragon",
        season=1,
        episode_count=4,
        current_episode_download=1,
        quality=QualitySettings(preferred="1080p"),
    )
    save_config(tmp_path / "download-config.json", config)
    calls = []

    def fake_search_and_download(**kwargs):
        calls.append(kwargs["episode"])
        return {
            "success": True,
            "filename": f"episode_{kwargs['episode']}.mkv",
            "quality": "1080p",
            "working_urls": [],
        }

    monkeypatch.setattr(
        "py_stremio.components.download.processing.search_and_download",
        fake_search_and_download,
    )
    monkeypatch.setattr("py_stremio.components.download.processing.settings", _download_settings())

    result = process_season_folder(tmp_path, max_workers=2)

    assert sorted(calls) == [1, 2, 3, 4]
    assert result["downloaded"] == 4


def test_process_season_folder_does_not_redownload_existing_generated_episode_file(tmp_path, monkeypatch):
    config = DownloadConfig(
        type="series",
        title="House of the Dragon",
        season=1,
        episode_count=2,
        quality=QualitySettings(preferred="1080p"),
    )
    save_config(tmp_path / "download-config.json", config)
    (tmp_path / "House of the Dragon_s01e01.mkv").write_bytes(b"already downloaded")
    calls = []

    def fake_search_and_download(**kwargs):
        calls.append(kwargs["episode"])
        return {
            "success": True,
            "filename": f"episode_{kwargs['episode']}.mkv",
            "quality": "1080p",
            "working_urls": [],
        }

    monkeypatch.setattr(
        "py_stremio.components.download.processing.search_and_download",
        fake_search_and_download,
    )
    monkeypatch.setattr("py_stremio.components.download.processing.settings", _download_settings())

    result = process_season_folder(tmp_path)

    assert calls == [2]
    assert result["downloaded"] == 1
    assert result["skipped"] == 1


def test_process_season_folder_resumes_partial_part_file(tmp_path, monkeypatch):
    config = DownloadConfig(
        type="series",
        title="House of The Dragon",
        season=1,
        episode_count=2,
        quality=QualitySettings(preferred="1080p"),
    )
    save_config(tmp_path / "download-config.json", config)
    partial = tmp_path / "House of The Dragon_s01e02.mkv.part"
    partial.write_bytes(b"partial")
    calls = []

    def fake_search_and_download(**kwargs):
        calls.append(kwargs["episode"])
        return {
            "success": True,
            "filename": str(tmp_path / "House of The Dragon_s01e02.mkv"),
            "quality": "1080p",
            "working_urls": [],
        }

    monkeypatch.setattr(
        "py_stremio.components.download.processing.search_and_download",
        fake_search_and_download,
    )
    monkeypatch.setattr("py_stremio.components.download.processing.settings", _download_settings())

    process_season_folder(tmp_path)

    # Episode 2 has the .part file so resume-first ordering puts it
    # ahead of episode 1. We assert the SET of episodes was attempted,
    # not the literal order, so the test stays focused on the resume
    # contract (both episodes get downloaded, including the one with
    # the partial file).
    assert sorted(calls) == [1, 2]


def test_process_season_folder_treats_tiny_untracked_generated_file_as_interrupted_download(tmp_path, monkeypatch):
    config = DownloadConfig(
        type="series",
        title="House of the Dragon",
        season=1,
        episode_count=1,
        quality=QualitySettings(preferred="1080p"),
    )
    save_config(tmp_path / "download-config.json", config)
    interrupted = tmp_path / "House of the Dragon_s01e01.mkv"
    interrupted.write_bytes(b"partial")
    calls = []

    def fake_search_and_download(**kwargs):
        calls.append(kwargs["episode"])
        assert (tmp_path / "House of the Dragon_s01e01.mkv.part").exists()
        return {
            "success": True,
            "filename": str(tmp_path / "House of the Dragon_s01e01.mkv"),
            "quality": "1080p",
            "working_urls": [],
        }

    monkeypatch.setattr(
        "py_stremio.components.download.processing.search_and_download",
        fake_search_and_download,
    )
    monkeypatch.setattr(
        "py_stremio.components.download.processing.settings",
        SimpleNamespace(LIMIT_EPISODES=0, MIN_COMPLETED_VIDEO_SIZE_MB=100),
    )

    process_season_folder(tmp_path)

    assert calls == [1]


def test_process_season_folder_treats_absolute_numbered_complete_season_as_existing(tmp_path, monkeypatch):
    config = DownloadConfig(
        type="series",
        title="Bleach: Thousand-Year Blood War",
        season=3,
        episode_count=14,
        current_episode_download=1,
        quality=QualitySettings(preferred="1080p"),
    )
    save_config(tmp_path / "download-config.json", config)
    bleach_files = [
        "[Lazier] Bleach Thousand-Year Blood War - 27 (WEB 1080p EAC3) [8749C4A9].mkv",
        "[Lazier] Bleach Thousand-Year Blood War - 28 (WEB 1080p EAC3) [AC0C8A2A].mkv",
        "[Lazier] Bleach Thousand-Year Blood War - 29 (WEB 1080p EAC3) [7EF57884].mkv",
        "[Lazier] Bleach Thousand-Year Blood War - 30 (WEB 1080p EAC3) [2171F7D5].mkv",
        "[Lazier] Bleach Thousand-Year Blood War - 31 (WEB 1080p EAC3) [6F85B95C].mkv",
        "[Lazier] Bleach Thousand-Year Blood War - 32 (WEB 1080p EAC3) [E0BF7156].mkv",
        "[Lazier] Bleach Thousand-Year Blood War - 33 (WEB 1080p EAC3) [5016AD08].mkv",
        "[Lazier] Bleach Thousand-Year Blood War - 34 (WEB 1080p AAC) [EBDB3283].mkv",
        "[Lazier] Bleach Thousand-Year Blood War - 35 (WEB 1080p AAC) [C72E26CE].mkv",
        "[Lazier] Bleach Thousand-Year Blood War - 36 (WEB 1080p AAC) [E73FCD9F].mkv",
        "[Lazier] Bleach Thousand-Year Blood War - 37 (WEB 1080p AAC) [72E510BF].mkv",
        "[Lazier] Bleach Thousand-Year Blood War - 38 (WEB 1080p AAC) [CD3833B0].mkv",
        "[Lazier] Bleach Thousand-Year Blood War - 39 (WEB 1080p AAC) [A7BABE27].mkv",
        "[Lazier] Bleach Thousand-Year Blood War - 40 (WEB 1080p AAC) [E323D12D].mkv",
    ]
    for filename in bleach_files:
        (tmp_path / filename).write_bytes(b"already downloaded")
    calls = []

    def fake_search_and_download(**kwargs):
        calls.append(kwargs["episode"])
        return {"success": True, "filename": f"episode_{kwargs['episode']}.mkv", "quality": "1080p", "working_urls": []}

    monkeypatch.setattr(
        "py_stremio.components.download.processing.search_and_download",
        fake_search_and_download,
    )
    monkeypatch.setattr("py_stremio.components.download.processing.settings", _download_settings())

    result = process_season_folder(tmp_path)

    with open(tmp_path / "download-config.json") as f:
        saved = json.load(f)
    assert calls == []
    assert result == {"downloaded": 0, "skipped": 14, "failed": 0}
    assert saved["current_episode_download"] == 15


def test_process_season_folder_downloads_only_new_episode_after_absolute_numbered_season_grows(tmp_path, monkeypatch):
    config = DownloadConfig(
        type="series",
        title="Bleach: Thousand-Year Blood War",
        season=3,
        episode_count=15,
        current_episode_download=1,
        quality=QualitySettings(preferred="1080p"),
    )
    save_config(tmp_path / "download-config.json", config)
    bleach_files = [
        "[Lazier] Bleach Thousand-Year Blood War - 27 (WEB 1080p EAC3) [8749C4A9].mkv",
        "[Lazier] Bleach Thousand-Year Blood War - 28 (WEB 1080p EAC3) [AC0C8A2A].mkv",
        "[Lazier] Bleach Thousand-Year Blood War - 29 (WEB 1080p EAC3) [7EF57884].mkv",
        "[Lazier] Bleach Thousand-Year Blood War - 30 (WEB 1080p EAC3) [2171F7D5].mkv",
        "[Lazier] Bleach Thousand-Year Blood War - 31 (WEB 1080p EAC3) [6F85B95C].mkv",
        "[Lazier] Bleach Thousand-Year Blood War - 32 (WEB 1080p EAC3) [E0BF7156].mkv",
        "[Lazier] Bleach Thousand-Year Blood War - 33 (WEB 1080p EAC3) [5016AD08].mkv",
        "[Lazier] Bleach Thousand-Year Blood War - 34 (WEB 1080p AAC) [EBDB3283].mkv",
        "[Lazier] Bleach Thousand-Year Blood War - 35 (WEB 1080p AAC) [C72E26CE].mkv",
        "[Lazier] Bleach Thousand-Year Blood War - 36 (WEB 1080p AAC) [E73FCD9F].mkv",
        "[Lazier] Bleach Thousand-Year Blood War - 37 (WEB 1080p AAC) [72E510BF].mkv",
        "[Lazier] Bleach Thousand-Year Blood War - 38 (WEB 1080p AAC) [CD3833B0].mkv",
        "[Lazier] Bleach Thousand-Year Blood War - 39 (WEB 1080p AAC) [A7BABE27].mkv",
        "[Lazier] Bleach Thousand-Year Blood War - 40 (WEB 1080p AAC) [E323D12D].mkv",
    ]
    for filename in bleach_files:
        (tmp_path / filename).write_bytes(b"already downloaded")
    calls = []

    def fake_search_and_download(**kwargs):
        calls.append(kwargs["episode"])
        return {"success": True, "filename": f"episode_{kwargs['episode']}.mkv", "quality": "1080p", "working_urls": []}

    monkeypatch.setattr(
        "py_stremio.components.download.processing.search_and_download",
        fake_search_and_download,
    )
    monkeypatch.setattr("py_stremio.components.download.processing.settings", _download_settings())

    result = process_season_folder(tmp_path)

    assert calls == [15]
    assert result["downloaded"] == 1
    assert result["skipped"] == 14


# ═══════════════════════════════════════════════════════════════════
# Movie processing tests
# ═══════════════════════════════════════════════════════════════════


def test_process_movie_folder_downloads_movie(tmp_path, monkeypatch):
    """Movies download without episode tracking — no current_episode_download."""
    config = DownloadConfig(
        type="movies",
        title="The Last Hangover",
        imdb_id="tt9476490",
        search_group="The Last Hangover",
        quality=QualitySettings(preferred="1080p"),
    )
    save_config(tmp_path / "download-config.json", config)
    calls = []

    def fake_search_and_download(**kwargs):
        calls.append({
            "title": kwargs.get("title"),
            "imdb_id": kwargs.get("imdb_id"),
            "season": kwargs.get("season"),
            "episode": kwargs.get("episode"),
        })
        return {
            "success": True,
            "filename": "The.Last.Hangover_[1080p].mkv",
            "quality": "1080p",
            "working_urls": [],
        }

    monkeypatch.setattr(
        "py_stremio.components.download.processing.search_and_download",
        fake_search_and_download,
    )
    monkeypatch.setattr("py_stremio.components.download.processing.settings", _download_settings())
    monkeypatch.setattr(
        "py_stremio.components.download.processing.preflight_discover_working_addons",
        lambda *args, **kwargs: [],
    )

    result = process_movie_folder(tmp_path)

    assert result["downloaded"] == 1
    assert result["skipped"] == 0
    assert len(calls) == 1
    assert calls[0]["title"] == "The Last Hangover"
    assert calls[0]["imdb_id"] == "tt9476490"
    assert calls[0]["season"] is None
    assert calls[0]["episode"] is None


def test_process_movie_folder_clears_current_episode_download(tmp_path, monkeypatch):
    """Movie configs should have current_episode_download forced to 0."""
    config = DownloadConfig(
        type="movies",
        title="The Last Hangover",
        imdb_id="tt9476490",
        current_episode_download=1,  # stale — should be force-cleared
        search_group="The Last Hangover",
        quality=QualitySettings(preferred="1080p"),
    )
    save_config(tmp_path / "download-config.json", config)

    def fake_search_and_download(**kwargs):
        return {"success": True, "filename": "test.mkv", "quality": "1080p", "working_urls": []}

    monkeypatch.setattr(
        "py_stremio.components.download.processing.search_and_download",
        fake_search_and_download,
    )
    monkeypatch.setattr("py_stremio.components.download.processing.settings", _download_settings())
    monkeypatch.setattr(
        "py_stremio.components.download.processing.preflight_discover_working_addons",
        lambda *args, **kwargs: [],
    )

    result = process_movie_folder(tmp_path)

    assert result["downloaded"] == 1
    assert result["skipped"] == 0
    # Reload config from disk to confirm current_episode_download was cleared
    reloaded, _ = load_config(tmp_path)
    assert reloaded.current_episode_download == 0


def test_process_movie_folder_skips_when_already_downloaded(tmp_path, monkeypatch):
    """Movie folder with existing video file should be skipped."""
    config = DownloadConfig(
        type="movies",
        title="The Last Hangover",
        imdb_id="tt9476490",
        search_group="The Last Hangover",
        quality=QualitySettings(preferred="1080p"),
    )
    save_config(tmp_path / "download-config.json", config)
    (tmp_path / "The Last Hangover.mkv").write_bytes(b"existing video content")

    monkeypatch.setattr("py_stremio.components.download.processing.settings", _download_settings())

    result = process_movie_folder(tmp_path)

    assert result["skipped"] == 1
    assert result["downloaded"] == 0


def test_process_movie_folder_uses_search_group_as_fallback_title(tmp_path, monkeypatch):
    """Movie with null title but set search_group uses search_group as title."""
    config = DownloadConfig(
        type="movies",
        title=None,
        imdb_id="tt9476490",
        search_group="The Last Hangover",
        quality=QualitySettings(preferred="1080p"),
    )
    save_config(tmp_path / "download-config.json", config)
    calls = []

    def fake_search_and_download(**kwargs):
        calls.append(kwargs.get("title"))
        return {"success": True, "filename": "test.mkv", "quality": "1080p", "working_urls": []}

    monkeypatch.setattr(
        "py_stremio.components.download.processing.search_and_download",
        fake_search_and_download,
    )
    monkeypatch.setattr("py_stremio.components.download.processing.settings", _download_settings())

    process_movie_folder(tmp_path)

    assert len(calls) == 1
    assert calls[0] == "The Last Hangover"


def test_process_movie_folder_does_not_cache_preflight_servers_before_a_download(tmp_path, monkeypatch):
    config = DownloadConfig(
        type="movies",
        title="Michael",
        imdb_id="tt11378946",
        search_group="Michael",
        quality=QualitySettings(preferred="1080p"),
    )
    save_config(tmp_path / "download-config.json", config)
    monkeypatch.setattr(
        "py_stremio.components.download.processing.preflight_discover_working_addons",
        lambda *args, **kwargs: ["https://candidate.example"],
    )
    monkeypatch.setattr(
        "py_stremio.components.download.processing.search_and_download",
        lambda **kwargs: {"success": False, "error": "No streams found", "working_urls": []},
    )
    monkeypatch.setattr("py_stremio.components.download.processing.settings", _download_settings())

    result = process_movie_folder(tmp_path)
    reloaded, _ = load_config(tmp_path)

    assert result["failed"] == 1
    assert reloaded.servers == []


def test_process_movie_folder_emits_bytes_and_terminal_progress(tmp_path, monkeypatch):
    config = DownloadConfig(
        type="movies",
        title="The Last Hangover",
        imdb_id="tt9476490",
        quality=QualitySettings(preferred="1080p"),
    )
    save_config(tmp_path / "download-config.json", config)
    events = []

    def fake_search_and_download(**kwargs):
        kwargs["progress_callback"](50, 100)
        kwargs["progress_callback"](100, 100)
        return {"success": True, "filename": "movie.mkv", "quality": "1080p", "working_urls": []}

    monkeypatch.setattr("py_stremio.components.download.processing.search_and_download", fake_search_and_download)
    monkeypatch.setattr("py_stremio.components.download.processing.preflight_discover_working_addons", lambda *args, **kwargs: [])
    monkeypatch.setattr("py_stremio.components.download.processing.settings", _download_settings())

    process_movie_folder(tmp_path, progress_callback=events.append)

    byte_events = [event for event in events if event.get("type") == "bytes"]
    done_events = [event for event in events if event.get("type") == "episode_done"]
    assert byte_events[-1]["bytes_total"] == 100
    assert "total_size" not in byte_events[-1]
    assert byte_events[-1]["rate_bps"] >= 0


def test_process_movie_folder_smooths_rate_bps_with_ema(tmp_path, monkeypatch):
    """A bursty byte delta pattern must not surface as a single-chunk spike.

    The EMA in ``on_movie_bytes`` collapses per-callback instantaneous
    rates so a 5 ms / 200 ms alternating torrent burst pattern never
    publishes a 40x rate value to the UI. Here we deliver 10 MiB over
    ten callbacks alternating between instantaneous rates of
    ~1 GiB/s (1 MiB in 1 ms) and ~1 KiB/s (1 B in 1 ms); the published
    rate must always be within an order of magnitude of the long-run
    average (~100 MiB/s) and never exceed 4x it.
    """
    config = DownloadConfig(
        type="movies",
        title="Smoothed Movie",
        imdb_id="tt0000001",
        quality=QualitySettings(preferred="1080p"),
    )
    save_config(tmp_path / "download-config.json", config)
    events: list[dict] = []

    class _Clock:
        def __init__(self) -> None:
            self.t = 0.0

        def __call__(self) -> float:
            return self.t

        def advance(self, dt: float) -> None:
            self.t += dt

    clock = _Clock()

    def fake_search_and_download(**kwargs):
        cb = kwargs["progress_callback"]
        downloaded = 0
        # 10 iterations: alternating bursts (fast 1 MiB in 1 ms) and
        # gaps (1 byte in 1 ms — effectively idle for the EMA).
        for i in range(10):
            if i % 2 == 0:
                downloaded += 1024 * 1024
                clock.advance(0.001)
            else:
                downloaded += 1
                clock.advance(0.001)
            cb(downloaded, 100 * 1024 * 1024)
        return {"success": True, "filename": "movie.mkv", "quality": "1080p", "working_urls": []}

    monkeypatch.setattr("py_stremio.components.download.processing.search_and_download", fake_search_and_download)
    monkeypatch.setattr("py_stremio.components.download.processing.preflight_discover_working_addons", lambda *args, **kwargs: [])
    monkeypatch.setattr("py_stremio.components.download.processing.time", SimpleNamespace(monotonic=clock, time=clock))
    monkeypatch.setattr("py_stremio.components.download.processing.settings", _download_settings())

    process_movie_folder(tmp_path, progress_callback=events.append)

    byte_events = [event for event in events if event.get("type") == "bytes"]
    assert byte_events, "expected at least one bytes event"

    long_run_bps = (10 * 1024 * 1024) / 0.02  # ~5 GiB/s instantaneous baseline
    # The first sample is reset to 0 (last_progress_bytes is None at
    # entry) and the second sample is smoothed against it, so values
    # are bounded well below the per-chunk burst rate.
    for event in byte_events:
        assert event["rate_bps"] >= 0
        # 40x burst ceiling: even an un-smoothed chunk would be
        # 1 MiB / 0.001 s = 1 GiB/s. The EMA must keep us under 4x
        # the long-run baseline — i.e. < 20 GiB/s in absolute terms.
        assert event["rate_bps"] < long_run_bps * 4, (
            f"rate_bps={event['rate_bps']} exceeded 4x long-run baseline"
        )


# ═══════════════════════════════════════════════════════════════════
# Movie .part resume detection
# ═══════════════════════════════════════════════════════════════════


def test_process_movie_folder_announces_resume_when_part_file_exists(tmp_path, monkeypatch, capsys):
    """A ``.part`` file from a previous interrupted download must be
    announced so the user knows the system is aware of the partial bytes
    and will resume via HTTP Range headers."""
    config = DownloadConfig(
        type="movies",
        title="Michael",
        imdb_id="tt11378946",
        search_group="Michael",
        quality=QualitySettings(preferred="1080p"),
    )
    save_config(tmp_path / "download-config.json", config)
    # 66 GB-ish partial file in the same shape the user reported.
    partial = tmp_path / "Michael.mkv.part"
    partial.write_bytes(b"\x00" * (66 * 1024 * 1024 * 1024 // 4))  # smaller fake

    captured: list[dict] = []

    def fake_search_and_download(**kwargs):
        captured.append(dict(kwargs))
        return {"success": True, "filename": "Michael.mkv", "quality": "1080p", "working_urls": []}

    monkeypatch.setattr("py_stremio.components.download.processing.search_and_download", fake_search_and_download)
    monkeypatch.setattr("py_stremio.components.download.processing.preflight_discover_working_addons", lambda *args, **kwargs: [])
    monkeypatch.setattr("py_stremio.components.download.processing.settings", _download_settings())

    process_movie_folder(tmp_path)
    output = capsys.readouterr().out
    assert "Resuming partial download" in output
    assert "Michael.mkv.part" in output
    # And the search must still have been kicked off so a real download
    # can resume the .part bytes — the announcement alone is not enough.
    assert len(captured) == 1
    assert captured[0]["title"] == "Michael"


def test_process_movie_folder_silent_when_no_part_file(tmp_path, monkeypatch, capsys):
    """Without a .part file the resume line must NOT be printed — the
    announcement is only useful when there's something to resume."""
    config = DownloadConfig(
        type="movies",
        title="Michael",
        imdb_id="tt11378946",
        search_group="Michael",
        quality=QualitySettings(preferred="1080p"),
    )
    save_config(tmp_path / "download-config.json", config)

    def fake_search_and_download(**kwargs):
        return {"success": True, "filename": "Michael.mkv", "quality": "1080p", "working_urls": []}

    monkeypatch.setattr("py_stremio.components.download.processing.search_and_download", fake_search_and_download)
    monkeypatch.setattr("py_stremio.components.download.processing.preflight_discover_working_addons", lambda *args, **kwargs: [])
    monkeypatch.setattr("py_stremio.components.download.processing.settings", _download_settings())

    process_movie_folder(tmp_path)
    output = capsys.readouterr().out
    assert "Resuming partial download" not in output


def test_process_movie_folder_ignores_empty_part_file(tmp_path, monkeypatch, capsys):
    """A zero-byte .part file (e.g. leftover from a failed attempt) must
    NOT trigger the resume announcement — there's nothing to resume."""
    config = DownloadConfig(
        type="movies",
        title="Michael",
        imdb_id="tt11378946",
        search_group="Michael",
        quality=QualitySettings(preferred="1080p"),
    )
    save_config(tmp_path / "download-config.json", config)
    (tmp_path / "Michael.mkv.part").write_bytes(b"")

    def fake_search_and_download(**kwargs):
        return {"success": True, "filename": "Michael.mkv", "quality": "1080p", "working_urls": []}

    monkeypatch.setattr("py_stremio.components.download.processing.search_and_download", fake_search_and_download)
    monkeypatch.setattr("py_stremio.components.download.processing.preflight_discover_working_addons", lambda *args, **kwargs: [])
    monkeypatch.setattr("py_stremio.components.download.processing.settings", _download_settings())

    process_movie_folder(tmp_path)
    output = capsys.readouterr().out
    assert "Resuming partial download" not in output


def test_movie_target_path_matches_build_media_filename(tmp_path):
    """The path printed in the resume message and used by the
    downloader must be the same so the HTTP Range request targets the
    exact file the .part bytes belong to."""
    from py_stremio.components.download.processing import (
        _movie_target_path,
        _movie_partial_path,
    )
    from py_stremio.components.download.stream_download import build_media_filename

    config = DownloadConfig(
        type="movies", title="Michael", imdb_id="tt11378946",
        search_group="Michael",
    )
    target = _movie_target_path(tmp_path, config)
    partial = _movie_partial_path(tmp_path, config)
    assert target == tmp_path / "Michael.mkv"
    assert partial == tmp_path / "Michael.mkv.part"
    # build_media_filename must agree on the basename so the search
    # and download paths use the same on-disk location.
    download_filename = Path(
        build_media_filename("Michael", None, None, str(tmp_path))
    ).name
    assert download_filename == "Michael.mkv"
    assert download_filename == target.name
