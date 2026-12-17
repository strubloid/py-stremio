"""Dashboard library and watch-state API behavior."""
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from py_stremio.api.main import app
from py_stremio.storage.catalog import (
    get_or_create_season,
    get_or_create_series,
    get_or_create_movie,
    update_movie_artwork,
    update_season_artwork,
    update_series_artwork,
    upsert_files,
    get_season_by_rel_path,
)
from py_stremio.storage.db import close_connection, fetchone, init_db, transaction


def test_page_routes_serve_dashboard_for_series_films_and_settings(monkeypatch):
    from fastapi.responses import PlainTextResponse
    from py_stremio.api import main as api

    monkeypatch.setattr(api, "dashboard", lambda: PlainTextResponse("dashboard shell"))

    with TestClient(app) as client:
        for path in ("/series", "/films", "/settings", "/news"):
            response = client.get(path)
            assert response.status_code == 200
            assert response.text == "dashboard shell"


def test_news_lists_unwatched_downloads_until_they_are_marked_watched(tmp_path, monkeypatch):
    monkeypatch.setenv("PY_STREMIO_DB", str(tmp_path / "news.sqlite"))
    monkeypatch.setenv("PY_STREMIO_API_TOKEN", "test-token")
    monkeypatch.setattr("py_stremio.storage.compat._storage_backend", "sqlite")
    close_connection()

    with TestClient(app) as client:
        series_id = get_or_create_series("Example Show", "series/Example Show")
        season_id = get_or_create_season(
            series_id,
            1,
            "series/Example Show/s01",
            {"episode_count": 3, "available_episodes": [1, 2, 3]},
        )
        movie_id = get_or_create_movie("Example Film", "movies/Example Film")
        upsert_files("season", season_id, [
            {"rel_path": "series/Example Show/s01/Example.Show.S01E01.mkv", "episode": 1, "mtime_ns": 1736942400000000000},
            {"rel_path": "series/Example Show/s01/Example.Show.S01E02.mkv", "episode": 2, "mtime_ns": 1737028800000000000},
            {"rel_path": "series/Example Show/s01/Example.Show.S01E03.mkv", "episode": 3, "mtime_ns": 1704067200000000000},
        ])
        upsert_files("movie", movie_id, [
            {"rel_path": "movies/Example Film/Example.Film.mkv", "episode": None, "mtime_ns": 1737115200000000000},
        ])
        headers = {"Authorization": "Bearer test-token"}

        response = client.get("/api/news", headers=headers)
        assert response.status_code == 200
        assert [(item["kind"], item["episode"]) for item in response.json()["items"]] == [
            ("movie", 0), ("season", 2), ("season", 1), ("season", 3),
        ]

        watched = client.put(
            f"/api/episodes/{season_id}/watch",
            headers=headers,
            json={"kind": "season", "episodes": [1], "watched": True},
        )
        assert watched.status_code == 200
        response = client.get("/api/news", headers=headers)
        assert [(item["kind"], item["episode"]) for item in response.json()["items"]] == [
            ("movie", 0), ("season", 2), ("season", 3),
        ]
    close_connection()


def test_season_episode_metadata_includes_titles_and_thumbnail_artwork(tmp_path, monkeypatch):
    monkeypatch.setenv("PY_STREMIO_DB", str(tmp_path / "episode-artwork.sqlite"))
    monkeypatch.setenv("PY_STREMIO_API_TOKEN", "test-token")
    monkeypatch.setattr("py_stremio.storage.compat._storage_backend", "sqlite")
    monkeypatch.setattr("py_stremio.api.main._schedule_artwork_refresh", lambda: None)
    close_connection()

    with TestClient(app) as client:
        series_id = get_or_create_series("Dexter", "series/Dexter", "tt1234567")
        season_id = get_or_create_season(series_id, 2, "series/Dexter/s02", {
            "episode_count": 5,
            "available_episodes": [1, 2, 3, 4, 5],
        })
        with transaction() as conn:
            conn.execute(
                """INSERT INTO calendar_episodes
                   (id, series_id, season, episode, title, overview, release_at, thumbnail_url)
                   VALUES (17, ?, 2, 5, 'Out of the Past', 'Episode overview', ?, 'https://images.example/episode.jpg')""",
                (series_id, "2026-11-30T00:00:00+00:00"),
            )
            conn.execute(
                """INSERT INTO calendar_episodes
                   (id, series_id, season, episode, title, overview, release_at, thumbnail_url)
                   VALUES (18, ?, 2, 6, 'Panic Attack', 'Upcoming episode', ?, 'https://images.example/upcoming.jpg')""",
                (series_id, "2030-12-07T00:00:00+00:00"),
            )
            conn.execute(
                "INSERT INTO calendar_sync (series_id, refreshed_at) VALUES (?, ?)",
                (series_id, datetime.now(timezone.utc).isoformat()),
            )

        response = client.get(f"/api/library/season/{season_id}/episodes", headers={"Authorization": "Bearer test-token"})
        library_response = client.get("/api/library", headers={"Authorization": "Bearer test-token"})

    assert response.status_code == 200
    assert response.json()["episodes"] == [
        {
            "episode": 5,
            "title": "Out of the Past",
            "release_at": "2026-11-30T00:00:00+00:00",
            "upcoming": False,
            "thumbnail_url": "/api/artwork/calendar/17?variant=thumbnail&v=3",
        },
        {
            "episode": 6,
            "title": "Panic Attack",
            "release_at": "2030-12-07T00:00:00+00:00",
            "upcoming": True,
            "thumbnail_url": "/api/artwork/calendar/18?variant=thumbnail&v=3",
        },
    ]
    season_entry = next(entry for entry in library_response.json()["entries"] if entry["kind"] == "season")
    assert season_entry["total"] == 5
    assert season_entry["catalog_total"] == 6
    assert season_entry["episode_numbers"] == [1, 2, 3, 4, 5, 6]
    assert season_entry["upcoming_episodes"] == [6]
    close_connection()


def test_library_ignores_undated_configured_episodes_when_calendar_data_exists(tmp_path, monkeypatch):
    monkeypatch.setenv("PY_STREMIO_DB", str(tmp_path / "calendar-library.sqlite"))
    monkeypatch.setattr("py_stremio.storage.compat._storage_backend", "sqlite")
    monkeypatch.setattr("py_stremio.api.main._schedule_artwork_refresh", lambda: None)
    close_connection()

    with TestClient(app) as client:
        series_id = get_or_create_series("Example Show", "series/Example Show")
        season_id = get_or_create_season(series_id, 1, "series/Example Show/s01", {
            "episode_count": 2,
            "available_episodes": [1, 2],
        })
        with transaction() as conn:
            conn.execute(
                """INSERT INTO calendar_episodes
                   (series_id, season, episode, title, release_at)
                   VALUES (?, 1, 3, 'New Episode', ?)""",
                (series_id, "2020-01-01T00:00:00+00:00"),
            )
        upsert_files("season", season_id, [{
            "rel_path": "Example.Show.S01E01.mkv",
            "episode": 1,
            "is_part": False,
        }])

        response = client.get("/api/library")

    season = next(item for item in response.json()["entries"] if item["id"] == season_id)
    assert season["episode_numbers"] == [1, 3]
    assert season["total"] == 2
    assert season["downloaded"] == 1
    assert season["missing"] == 1
    assert season["missing_episodes"] == [3]
    close_connection()


def test_library_returns_when_media_root_is_unavailable(tmp_path, monkeypatch):
    from py_stremio.api import main as api

    def unavailable_directory(_path):
        raise OSError("drive unavailable")

    monkeypatch.setattr(api.Path, "is_dir", unavailable_directory)
    assert api._is_directory_available(tmp_path / "series") is False


def test_library_does_not_count_configured_upcoming_episode_as_missing(tmp_path, monkeypatch):
    monkeypatch.setenv("PY_STREMIO_DB", str(tmp_path / "upcoming-library.sqlite"))
    monkeypatch.setattr("py_stremio.storage.compat._storage_backend", "sqlite")
    monkeypatch.setattr("py_stremio.api.main._schedule_artwork_refresh", lambda: None)
    close_connection()

    with TestClient(app) as client:
        series_id = get_or_create_series("Shark Tank", "series/Shark Tank")
        season_id = get_or_create_season(series_id, 18, "series/Shark Tank/s18", {
            "episode_count": 8,
            "available_episodes": list(range(1, 9)),
        })
        upsert_files("season", season_id, [{
            "rel_path": f"Shark.Tank.S18E{episode:02d}.mkv",
            "episode": episode,
            "is_part": False,
        } for episode in range(1, 8)])
        with transaction() as conn:
            conn.execute(
                """INSERT INTO calendar_episodes
                   (series_id, season, episode, title, release_at)
                   VALUES (?, 18, 8, 'Upcoming episode', ?)""",
                (series_id, "2030-12-07T00:00:00+00:00"),
            )

        response = client.get("/api/library")

    season = next(item for item in response.json()["entries"] if item["id"] == season_id)
    assert season["total"] == 7
    assert season["missing"] == 0
    assert season["missing_episodes"] == []
    assert season["upcoming_episodes"] == [8]
    close_connection()


def test_complete_calendar_schedule_excludes_undated_configured_episodes_from_queue(tmp_path, monkeypatch):
    monkeypatch.setenv("PY_STREMIO_DB", str(tmp_path / "complete-season-schedule.sqlite"))
    monkeypatch.setattr("py_stremio.storage.compat._storage_backend", "sqlite")
    monkeypatch.setattr("py_stremio.api.main._schedule_artwork_refresh", lambda: None)
    close_connection()
    init_db()
    now = datetime.now(timezone.utc)

    with TestClient(app) as client:
        series_id = get_or_create_series("One Punch Man", "series/One Punch Man", "tt4508902")
        season_id = get_or_create_season(series_id, 3, "series/One Punch Man/s03", {
            "episode_count": 15,
            "available_episodes": list(range(1, 16)),
        })
        with transaction() as conn:
            conn.execute(
                "INSERT INTO calendar_sync(series_id, refreshed_at, coverage) VALUES (?, ?, 'complete')",
                (series_id, now.isoformat()),
            )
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
        upsert_files("season", season_id, [{
            "rel_path": f"One.Punch.Man.S03E{episode:02d}.mkv",
            "episode": episode,
            "size": 100,
            "mtime_ns": episode,
            "is_part": False,
        } for episode in range(1, 13)])

        response = client.get("/api/library")

    season = next(item for item in response.json()["entries"] if item["id"] == season_id)
    assert season["episode_numbers"] == list(range(1, 15))
    assert season["upcoming_episodes"] == [13, 14]
    assert season["total"] == 12
    assert season["downloaded"] == 12
    assert season["missing_episodes"] == []
    close_connection()


def test_season_episode_endpoint_refreshes_stale_calendar_before_returning_upcoming(tmp_path, monkeypatch):
    monkeypatch.setenv("PY_STREMIO_DB", str(tmp_path / "stale-calendar.sqlite"))
    monkeypatch.setenv("PY_STREMIO_API_TOKEN", "test-token")
    monkeypatch.setattr("py_stremio.storage.compat._storage_backend", "sqlite")
    monkeypatch.setattr("py_stremio.api.main._schedule_artwork_refresh", lambda: None)
    monkeypatch.setattr("py_stremio.services.calendar.get_series_calendar_episodes", lambda _imdb: [{
        "season": 2,
        "episode": 6,
        "title": "Panic Attack",
        "overview": None,
        "release_at": "2030-12-07T04:00:00+00:00",
        "thumbnail_url": "https://images.example/upcoming.jpg",
    }])
    close_connection()

    with TestClient(app) as client:
        series_id = get_or_create_series("Dexter", "series/Dexter", "tt1234567")
        season_id = get_or_create_season(series_id, 2, "series/Dexter/s02", {
            "episode_count": 5,
            "available_episodes": [1, 2, 3, 4, 5],
        })
        response = client.get(f"/api/library/season/{season_id}/episodes", headers={"Authorization": "Bearer test-token"})

    assert response.status_code == 200
    assert response.json()["episodes"] == [{
        "episode": 6,
        "title": "Panic Attack",
        "release_at": "2030-12-07T04:00:00+00:00",
        "upcoming": True,
        "thumbnail_url": "/api/artwork/calendar/1?variant=thumbnail&v=3",
    }]
    close_connection()


def test_calendar_returns_versioned_proxy_artwork_for_home_featured_titles(tmp_path, monkeypatch):
    monkeypatch.setenv("PY_STREMIO_DB", str(tmp_path / "calendar-artwork.sqlite"))
    monkeypatch.setenv("PY_STREMIO_API_TOKEN", "test-token")
    monkeypatch.setattr("py_stremio.storage.compat._storage_backend", "sqlite")
    monkeypatch.setattr("py_stremio.api.main._schedule_calendar_refresh", lambda: None)
    close_connection()

    with TestClient(app) as client:
        series_id = get_or_create_series("The Circle", "series/The Circle", "tt9581768")
        update_series_artwork(series_id, "https://images.metahub.space/poster/small/tt9581768/img")
        get_or_create_season(series_id, 8, "series/The Circle/s08", {"episode_count": 9})
        with transaction() as conn:
            conn.execute(
                """INSERT INTO calendar_episodes
                   (id, series_id, season, episode, title, release_at, thumbnail_url)
                   VALUES (43, ?, 8, 9, 'TBA', '2026-12-03T00:00:00+00:00', 'https://episodes.metahub.space/tt9581768/8/9/w780.jpg')""",
                (series_id,),
            )
        response = client.get("/api/calendar?year=2026&month=12", headers={"Authorization": "Bearer test-token"})

    assert response.status_code == 200
    event = response.json()["events"][0]
    assert event["poster_url"] == f"/api/artwork/series/{series_id}?v=3"
    assert event["image_url"] == "/api/artwork/calendar/43?variant=thumbnail&v=3"
    close_connection()


def test_dashboard_groups_season_and_persists_episode_watch_state(tmp_path, monkeypatch):
    monkeypatch.setenv("PY_STREMIO_DB", str(tmp_path / "dashboard.sqlite"))
    monkeypatch.setenv("PY_STREMIO_API_TOKEN", "test-token")
    close_connection()


def test_missing_disabled_library_entry_can_be_enabled_from_dashboard(tmp_path, monkeypatch):
    monkeypatch.setenv("PY_STREMIO_DB", str(tmp_path / "enable-library-item.sqlite"))
    monkeypatch.setenv("PY_STREMIO_API_TOKEN", "test-token")
    monkeypatch.setattr("py_stremio.storage.compat._storage_backend", "sqlite")
    monkeypatch.setattr("py_stremio.api.main._schedule_artwork_refresh", lambda: None)
    close_connection()

    with TestClient(app) as client:
        series_id = get_or_create_series("Example Show", "series/Example Show")
        season_id = get_or_create_season(
            series_id,
            1,
            "series/Example Show/s01",
            {"episode_count": 2, "available_episodes": [1, 2], "enabled": False},
        )
        assert fetchone("SELECT enabled FROM seasons WHERE id=?", (season_id,))["enabled"] == 0
        headers = {"Authorization": "Bearer test-token"}
        before = client.get("/api/library", headers=headers).json()
        season = next(entry for entry in before["entries"] if entry["kind"] == "season")
        assert season["missing"] == 2
        assert season["enabled"] is False

        response = client.put(
            f"/api/library/season/{season_id}/enabled",
            headers=headers,
            json={"enabled": True},
        )
        assert response.status_code == 200
        after = client.get("/api/library", headers=headers).json()
        season = next(entry for entry in after["entries"] if entry["kind"] == "season")
        assert season["missing"] == 2
        assert season["enabled"] is True
    close_connection()


def test_remove_season_deletes_its_folder_and_catalog_item(tmp_path, monkeypatch):
    root = tmp_path / "media"
    series_folder = root / "series" / "Example Show"
    existing_season_folder = series_folder / "s08"
    season_folder = series_folder / "s12"
    existing_season_folder.mkdir(parents=True)
    season_folder.mkdir(parents=True)
    (season_folder / "Example.Show.S01E01.mkv").write_bytes(b"video")
    monkeypatch.setattr("py_stremio.components.configs.app_settings.settings.ROOT_FOLDER", root)
    monkeypatch.setenv("PY_STREMIO_DB", str(tmp_path / "remove-season.sqlite"))
    monkeypatch.setenv("PY_STREMIO_API_TOKEN", "test-token")
    monkeypatch.setattr("py_stremio.storage.compat._storage_backend", "sqlite")
    close_connection()

    try:
        with TestClient(app) as client:
            series_id = get_or_create_series("Example Show", "series/Example Show", "tt1234567")
            season_id = get_or_create_season(
                series_id,
                12,
                "series/Example Show/s12",
                {"episode_count": 10, "available_episodes": list(range(1, 11)), "enabled": True},
            )
            get_or_create_season(
                series_id,
                8,
                "series/Example Show/s08",
                {"episode_count": 10, "available_episodes": list(range(1, 11)), "enabled": True},
            )
            watched = client.put(
                f"/api/library/season/{season_id}/watched",
                headers={"Authorization": "Bearer test-token"},
                json={"watched": True},
            )
            assert watched.status_code == 200

            response = client.delete(
                f"/api/library/season/{season_id}",
                headers={"Authorization": "Bearer test-token"},
            )

            assert response.status_code == 200
            assert response.json()["folder_deleted"] is True
            assert not season_folder.exists()
            removed_season = get_season_by_rel_path("series/Example Show/s12")
            assert removed_season is not None
            assert removed_season["enabled"] == 0
            assert removed_season["watched"] == 1

            monkeypatch.setattr(
                "py_stremio.components.stremio.stremio_metadata.get_current_year_series_seasons",
                lambda _title, _year: [{"season": 12, "episode_count": 10}],
            )
            from py_stremio.components.library.library_scanner import Scanner
            from py_stremio.services.scanner import ScanService

            scanner = Scanner()
            scanner.series_root = root / "series"
            created = ScanService()._create_current_year_season_folders(scanner)
            assert created == []
            assert not season_folder.exists()
            monkeypatch.setattr(
                "py_stremio.services.ensure.get_current_year_series_seasons",
                lambda _title, _year: [{"season": 12, "episode_count": 10}],
            )
            from py_stremio.services.ensure import EnsureFreshService

            assert EnsureFreshService()._create_new_seasons(root, quiet=True) == []
            assert not season_folder.exists()

            restored = client.put(
                f"/api/library/season/{season_id}/enabled",
                headers={"Authorization": "Bearer test-token"},
                json={"enabled": True},
            )
            assert restored.status_code == 200
            assert season_folder.is_dir()
            restored_season = get_season_by_rel_path("series/Example Show/s12")
            assert restored_season["enabled"] == 1
            assert restored_season["watched"] == 0

            added = client.post(
                f"/api/library/series/{series_id}/seasons",
                headers={"Authorization": "Bearer test-token"},
                json={"season": 13},
            )
            assert added.status_code == 201
            assert (series_folder / "s13").is_dir()
            added_season = get_season_by_rel_path("series/Example Show/s13")
            assert added_season["enabled"] == 1
            assert added_season["watched"] == 0
    finally:
        close_connection()


def test_watched_missing_season_is_suppressed_until_explicitly_added(tmp_path, monkeypatch):
    root = tmp_path / "media"
    existing_season = root / "series" / "Example Show" / "s08"
    existing_season.mkdir(parents=True)
    monkeypatch.setattr("py_stremio.components.configs.app_settings.settings.ROOT_FOLDER", root)
    monkeypatch.setenv("PY_STREMIO_DB", str(tmp_path / "missing-season.sqlite"))
    monkeypatch.setenv("PY_STREMIO_API_TOKEN", "test-token")
    monkeypatch.setattr("py_stremio.storage.compat._storage_backend", "sqlite")
    close_connection()

    try:
        with TestClient(app) as client:
            series_id = get_or_create_series("Example Show", "series/Example Show", "tt1234567")
            get_or_create_season(
                series_id,
                8,
                "series/Example Show/s08",
                {"episode_count": 10, "available_episodes": list(range(1, 11)), "enabled": True},
            )
            with transaction() as conn:
                conn.execute(
                    """INSERT INTO calendar_episodes
                       (series_id, season, episode, title, release_at)
                       VALUES (?, 12, 1, 'Premiere', '2026-01-01T00:00:00+00:00')""",
                    (series_id,),
                )

            library = client.get("/api/library", headers={"Authorization": "Bearer test-token"}).json()
            known = next(item for item in library["known_seasons"] if item["series_id"] == series_id)
            assert any(season["season"] == 12 for season in known["seasons"])

            watched = client.put(
                f"/api/library/series/{series_id}/seasons/12/watched",
                headers={"Authorization": "Bearer test-token"},
                json={"watched": True},
            )
            assert watched.status_code == 200
            placeholder = get_season_by_rel_path("series/Example Show/s12")
            assert placeholder["enabled"] == 0
            assert placeholder["watched"] == 1
            assert not (existing_season.parent / "s12").exists()

            monkeypatch.setattr(
                "py_stremio.components.stremio.stremio_metadata.get_current_year_series_seasons",
                lambda _title, _year: [{"season": 12, "episode_count": 10}],
            )
            from py_stremio.components.library.library_scanner import Scanner
            from py_stremio.services.scanner import ScanService

            scanner = Scanner()
            scanner.series_root = root / "series"
            assert ScanService()._create_current_year_season_folders(scanner) == []
            assert not (existing_season.parent / "s12").exists()

            added = client.post(
                f"/api/library/series/{series_id}/seasons",
                headers={"Authorization": "Bearer test-token"},
                json={"season": 12},
            )
            assert added.status_code == 201
            restored = get_season_by_rel_path("series/Example Show/s12")
            assert restored["enabled"] == 1
            assert restored["watched"] == 0
            assert (existing_season.parent / "s12").is_dir()
    finally:
        close_connection()


def test_watched_season_exclusion_survives_series_path_capitalization_difference(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from py_stremio.components.library.library_scanner import Scanner
    from py_stremio.services.scanner import ScanService

    root = tmp_path / "media"
    series_path = root / "series" / "House of the Dragon"
    (series_path / "s01").mkdir(parents=True)
    test_settings = SimpleNamespace(
        ROOT_FOLDER=root,
        SERIES_FOLDER=root / "series",
        MOVIES_FOLDER=root / "movies",
    )
    monkeypatch.setattr("py_stremio.components.configs.app_settings.settings", test_settings)
    monkeypatch.setattr("py_stremio.components.library.library_scanner.settings", test_settings)
    monkeypatch.setattr("py_stremio.services.scanner.settings", test_settings)
    monkeypatch.setenv("PY_STREMIO_DB", str(tmp_path / "watched-capitalization.sqlite"))
    monkeypatch.setattr("py_stremio.storage.compat._storage_backend", "sqlite")
    close_connection()
    init_db()

    series_id = get_or_create_series("House of the Dragon", "series/House of The Dragon", "tt11198330")
    season_id = get_or_create_season(
        series_id,
        3,
        "series/House of The Dragon/s03",
        {"enabled": False},
    )
    with transaction() as conn:
        conn.execute("UPDATE seasons SET watched=1 WHERE id=?", (season_id,))

    monkeypatch.setattr(ScanService, "_current_year", lambda self: 2026)
    monkeypatch.setattr(
        "py_stremio.components.stremio.stremio_metadata.get_current_year_series_seasons",
        lambda _title, _year: [{
            "season": 3,
            "episode_count": 8,
        }],
    )

    scanner = Scanner()
    service = ScanService()
    assert service._create_current_year_season_folders(scanner) == []
    assert not (series_path / "s03").exists()
    close_connection()


def test_library_queues_background_artwork_refresh_for_missing_poster(tmp_path, monkeypatch):
    monkeypatch.setenv("PY_STREMIO_DB", str(tmp_path / "artwork-refresh.sqlite"))
    monkeypatch.setenv("PY_STREMIO_API_TOKEN", "test-token")
    monkeypatch.setattr("py_stremio.storage.compat._storage_backend", "sqlite")
    close_connection()


    refresh_requests = []
    monkeypatch.setattr("py_stremio.api.main._schedule_artwork_refresh", lambda: refresh_requests.append(True))

    with TestClient(app) as client:
        series_id = get_or_create_series("No Poster Show", "series/No Poster Show")
        get_or_create_season(
            series_id,
            1,
            "series/No Poster Show/s01",
            {"episode_count": 1, "available_episodes": [1], "enabled": True},
        )
        response = client.get("/api/library", headers={"Authorization": "Bearer test-token"})

        assert response.status_code == 200
        assert refresh_requests == [True]
    close_connection()

    with TestClient(app) as client:
        series_id = get_or_create_series("Example Show", "series/Example Show", "tt1234567")
        season_id = get_or_create_season(
            series_id,
            1,
            "series/Example Show/s01",
            {"episode_count": 2, "available_episodes": [1, 2], "enabled": True},
        )
        update_series_artwork(series_id, "https://images.example/show.jpg", "https://images.example/backdrop.jpg")
        update_season_artwork(season_id, "https://images.example/season.jpg")
        upsert_files("season", season_id, [{
            "rel_path": "Example.Show.S01E01.mkv",
            "episode": 1,
            "size": 100,
            "mtime_ns": 1,
            "is_part": False,
        }])
        headers = {"Authorization": "Bearer test-token"}

        library = client.get("/api/library", headers=headers).json()
        season = next(entry for entry in library["entries"] if entry["kind"] == "season")
        assert season["series_id"] == series_id
        assert season["episode_numbers"] == [1, 2]
        assert season["poster_url"] == f"/api/artwork/season/{season_id}"
        assert season["background_url"] == f"/api/artwork/series/{series_id}?variant=background"
        poster_file = tmp_path / "poster.jpg"
        poster_file.write_bytes(b"poster-image")
        from py_stremio.api.artwork_cache import CachedArtwork

        monkeypatch.setattr(
            "py_stremio.api.artwork_cache.get_cached_artwork",
            lambda _url: CachedArtwork(poster_file, "image/jpeg"),
        )
        poster_response = client.get(season["poster_url"])
        assert poster_response.status_code == 200
        assert poster_response.content == b"poster-image"

        initial = client.get(f"/api/episodes/{season_id}?kind=season", headers=headers).json()
        assert initial["watched_episodes"] == []

        response = client.put(
            f"/api/episodes/{season_id}/watch",
            headers=headers,
            json={"kind": "season", "episodes": [1, 2], "watched": True},
        )
        assert response.status_code == 200
        watched = client.get(f"/api/episodes/{season_id}?kind=season", headers=headers).json()
        assert watched["watched_episodes"] == [1, 2]

        client.put(
            f"/api/episodes/{season_id}/watch",
            headers=headers,
            json={"kind": "season", "episodes": [1, 2], "watched": False},
        )
        unwatched = client.get(f"/api/episodes/{season_id}?kind=season", headers=headers).json()
        assert unwatched["watched_episodes"] == []

    close_connection()


def test_artwork_falls_back_to_imdb_poster_when_stored_poster_fails(tmp_path, monkeypatch):
    monkeypatch.setenv("PY_STREMIO_DB", str(tmp_path / "imdb-artwork.sqlite"))
    monkeypatch.setattr("py_stremio.storage.compat._storage_backend", "sqlite")
    close_connection()
    from py_stremio.api import artwork_cache
    from py_stremio.api.main import artwork

    requested = []
    image = tmp_path / "poster.jpg"
    image.write_bytes(b"poster")

    def get_cached_artwork(url):
        requested.append(url)
        if url == "https://images.example/stale.jpg":
            raise ValueError("Stored artwork is unavailable")
        return artwork_cache.CachedArtwork(path=image, media_type="image/jpeg")

    monkeypatch.setattr(artwork_cache, "get_cached_artwork", get_cached_artwork)

    with TestClient(app) as client:
        series_id = get_or_create_series("The Circle", "series/The Circle", "tt9581768")
        update_series_artwork(series_id, "https://images.example/stale.jpg")
        season_id = get_or_create_season(
            series_id,
            1,
            "series/The Circle/s01",
            {"episode_count": 1, "available_episodes": [1], "enabled": True},
        )

        library = client.get("/api/library").json()
        entry = next(item for item in library["entries"] if item["id"] == season_id)
        response = artwork("season", season_id)

    assert entry["poster_url"].startswith(f"/api/artwork/season/{season_id}?")
    assert response.path == image
    assert requested == [
        "https://images.example/stale.jpg",
        "https://images.metahub.space/poster/medium/tt9581768/img",
    ]
    close_connection()


def _redownload_fixture(tmp_path, monkeypatch):
    root = tmp_path / "media"
    season_folder = root / "series" / "Example Show" / "s01"
    season_folder.mkdir(parents=True)
    media_file = season_folder / "Example.Show.S01E01.mkv"
    media_file.write_bytes(b"old file")
    monkeypatch.setattr("py_stremio.components.configs.app_settings.settings.ROOT_FOLDER", root)
    monkeypatch.setenv("PY_STREMIO_DB", str(tmp_path / "redownload.sqlite"))
    monkeypatch.setenv("PY_STREMIO_API_TOKEN", "test-token")
    close_connection()
    return root, season_folder, media_file


def test_redownload_replaces_existing_file_only_after_success(tmp_path, monkeypatch):
    _root, _folder, media_file = _redownload_fixture(tmp_path, monkeypatch)
    import py_stremio.components.download.processing as processing

    def successful_download(folder, **kwargs):
        assert kwargs["force_episode"] == 1
        media_file.write_bytes(b"replacement")
        return {"downloaded": 1}

    monkeypatch.setattr(processing, "process_season_folder", successful_download)
    with TestClient(app) as client:
        series_id = get_or_create_series("Example Show", "series/Example Show")
        season_id = get_or_create_season(
            series_id,
            1,
            "series/Example Show/s01",
            {"episode_count": 1, "available_episodes": [1], "enabled": True},
        )
        upsert_files("season", season_id, [{
            "rel_path": media_file.name, "episode": 1, "size": 8, "mtime_ns": 1, "is_part": False,
        }])
        response = client.post(
            f"/api/episodes/{season_id}/redownload",
            headers={"Authorization": "Bearer test-token"},
            json={"kind": "season", "episode": 1},
        )
        assert response.status_code == 202
        assert media_file.read_bytes() == b"replacement"
        assert not list(media_file.parent.glob(".py-stremio-redownload-*.backup"))
        assert fetchone("SELECT status FROM job_runs WHERE job='redownload'")["status"] == "ok"
    close_connection()


def test_failed_redownload_restores_original_file(tmp_path, monkeypatch):
    _root, _folder, media_file = _redownload_fixture(tmp_path, monkeypatch)
    import py_stremio.components.download.processing as processing

    monkeypatch.setattr(
        processing,
        "process_season_folder",
        lambda *_args, **_kwargs: {"downloaded": 0, "failed": 1, "error": "no source"},
    )
    with TestClient(app) as client:
        series_id = get_or_create_series("Example Show", "series/Example Show")
        season_id = get_or_create_season(
            series_id,
            1,
            "series/Example Show/s01",
            {"episode_count": 1, "available_episodes": [1], "enabled": True},
        )
        upsert_files("season", season_id, [{
            "rel_path": media_file.name, "episode": 1, "size": 8, "mtime_ns": 1, "is_part": False,
        }])
        response = client.post(
            f"/api/episodes/{season_id}/redownload",
            headers={"Authorization": "Bearer test-token"},
            json={"kind": "season", "episode": 1},
        )
        assert response.status_code == 202
        assert media_file.read_bytes() == b"old file"
        assert not list(media_file.parent.glob(".py-stremio-redownload-*.backup"))
        assert fetchone("SELECT status FROM job_runs WHERE job='redownload'")["status"] == "failed"
    close_connection()


def test_calendar_refresh_caches_upcoming_cinemeta_events(tmp_path, monkeypatch):
    monkeypatch.setenv("PY_STREMIO_DB", str(tmp_path / "calendar.sqlite"))
    monkeypatch.setenv("PY_STREMIO_API_TOKEN", "test-token")
    close_connection()
    from py_stremio.services import calendar as calendar_service

    init_db()
    series_id = get_or_create_series("Example Show", "series/Example Show", "tt1234567")
    monkeypatch.setattr(calendar_service, "get_series_calendar_episodes", lambda _imdb: [{
        "season": 2,
        "episode": 4,
        "title": "The Return",
        "overview": "A new chapter.",
        "release_at": "2027-02-11T18:00:00+00:00",
        "thumbnail_url": "https://images.example/episode.jpg",
    }])

    result = calendar_service.refresh_calendar(force=True)
    month = calendar_service.get_calendar_month(2027, 2)

    assert result == {"checked": 1, "updated": 1, "failed": 0}
    assert month["events"][0]["series_id"] == series_id
    assert month["events"][0]["episode"] == 4

    with TestClient(app) as client:
        response = client.get(
            "/api/calendar?year=2027&month=2",
            headers={"Authorization": "Bearer test-token"},
        )
        assert response.status_code == 200
        assert response.json()["events"][0]["series_title"] == "Example Show"
    close_connection()


def test_spotlight_returns_recent_series_episodes_and_movies(tmp_path, monkeypatch):
    from datetime import datetime, timezone

    from py_stremio.storage.db import execute

    monkeypatch.setenv("PY_STREMIO_DB", str(tmp_path / "spotlight.sqlite"))
    monkeypatch.setenv("PY_STREMIO_API_TOKEN", "test-token")
    close_connection()
    today = datetime.now(timezone.utc).date()
    release_at = f"{today.isoformat()}T23:59:59+00:00"
    movie_release = today.isoformat()
    monkeypatch.setattr(
        "py_stremio.services.calendar.get_calendar_month",
        lambda _year, _month: {"needs_refresh": False, "last_refreshed": release_at},
    )

    with TestClient(app) as client:
        series_id = get_or_create_series("Recent Show", "series/Recent Show", "tt1234567")
        update_series_artwork(series_id, "https://images.example/show.jpg", "https://images.example/backdrop.jpg")
        execute(
            """INSERT INTO calendar_episodes
               (series_id, season, episode, title, release_at, thumbnail_url)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (series_id, 2, 4, "The Return", release_at, "https://images.example/episode.jpg"),
        )
        movie_id = get_or_create_movie("Recent Film", "movies/Recent Film", "tt7654321")
        update_movie_artwork(
            movie_id,
            "https://images.example/film.jpg",
            "https://images.example/film-backdrop.jpg",
            movie_release,
        )

        response = client.get("/api/spotlight", headers={"Authorization": "Bearer test-token"})

        assert response.status_code == 200
        items = response.json()["items"]
        series_item = next(item for item in items if item["kind"] == "series")
        movie_item = next(item for item in items if item["kind"] == "movie")
        episode_id = fetchone("SELECT id FROM calendar_episodes")['id']
        assert (series_item["title"], series_item["season"], series_item["episode"]) == ("Recent Show", 2, 4)
        assert series_item["episode_image_url"] == f"/api/artwork/calendar/{episode_id}?variant=thumbnail"
        assert movie_item["release_at"] == movie_release
        assert movie_item["poster_url"] == f"/api/artwork/movie/{movie_id}"
    close_connection()


def test_real_debrid_key_comparison_does_not_replace_or_return_key(tmp_path, monkeypatch):
    from py_stremio.components.configs.app_settings import settings

    monkeypatch.setenv('PY_STREMIO_DB', str(tmp_path / 'check-key.sqlite'))
    monkeypatch.setenv('PY_STREMIO_API_TOKEN', 'test-token')
    monkeypatch.setenv('REAL_DEBRID_API_KEY', '')
    monkeypatch.setattr(settings, 'REAL_DEBRID_API_KEY', None)
    close_connection()
    headers = {'Authorization': 'Bearer test-token'}
    path = '/api/settings/real-debrid/compare'
    with TestClient(app) as client:
        assert client.post(path, json={'key': 'test'}).status_code == 401
        assert client.post(path, headers=headers, json={'key': 'test'}).status_code == 409
        saved = client.put('/api/settings', headers=headers, json={'real_debrid_api_key': 'test-key-1234'})
        assert saved.json()['real_debrid_suffix'] == '1234'
        for key, matches in [('other-key-1234', False), ('test-key-1234', True)]:
            response = client.post(path, headers=headers, json={'key': key})
            assert response.json() == {'matches': matches}
        assert settings.REAL_DEBRID_API_KEY == 'test-key-1234'
        assert 'test-key-1234' not in client.get('/api/settings', headers=headers).text
        cleared = client.put('/api/settings', headers=headers, json={'clear_secrets': ['real_debrid']})
        assert cleared.json()['real_debrid_suffix'] is None
    close_connection()


def test_settings_api_persists_preferences_but_never_returns_secret_values(tmp_path, monkeypatch):
    monkeypatch.setenv("PY_STREMIO_DB", str(tmp_path / "settings.sqlite"))
    monkeypatch.setenv("PY_STREMIO_API_TOKEN", "test-token")
    monkeypatch.setenv("REAL_DEBRID_API_KEY", "")
    monkeypatch.setattr("py_stremio.components.configs.app_settings.settings.REAL_DEBRID_API_KEY", None)
    close_connection()

    with TestClient(app) as client:
        inactive_controls = client.get("/api/controls", headers={"Authorization": "Bearer test-token"})
        assert inactive_controls.status_code == 200
        assert inactive_controls.json() is None
        response = client.put(
            "/api/settings",
            headers={"Authorization": "Bearer test-token"},
            json={
                "download_threads": 6,
                "preferred_languages": ["english", "spanish"],
                "library_layout": "disney-plus",
                "real_debrid_api_key": "runtime-only-key",
            },
        )
        assert response.status_code == 200
        body = response.json()
        assert body["download_threads"] == 6
        assert body["preferred_languages"] == ["english", "spanish"]
        assert body["library_layout"] == "disney-plus"
        assert body["secrets_configured"]["real_debrid"] is True
        assert "runtime-only-key" not in response.text

        stored = client.get("/api/settings", headers={"Authorization": "Bearer test-token"}).json()
        assert stored["internet_speed_limit"] == body["internet_speed_limit"]
        assert "real_debrid_api_key" not in stored

    from py_stremio.services.preferences import load_saved_preferences
    from py_stremio.components.configs.app_settings import settings

    monkeypatch.setattr("py_stremio.components.configs.app_settings.settings.DOWNLOAD_THREADS", 2)
    monkeypatch.setattr("py_stremio.components.configs.app_settings.settings.REAL_DEBRID_API_KEY", None)
    load_saved_preferences()
    assert settings.DOWNLOAD_THREADS == 6
    assert settings.REAL_DEBRID_API_KEY == "runtime-only-key"


def test_library_layout_defaults_to_stremio_and_migrates_saved_layout_ids(tmp_path, monkeypatch):
    import json

    from py_stremio.services.preferences import get_preferences
    from py_stremio.storage.catalog import set_runtime_setting

    monkeypatch.setenv("PY_STREMIO_DB", str(tmp_path / "layout-preferences.sqlite"))
    close_connection()
    init_db()

    assert get_preferences()["library_layout"] == "stremio"

    set_runtime_setting("ui_pref_library_layout", json.dumps("cinematic"))
    assert get_preferences()["library_layout"] == "netflix"

    set_runtime_setting("ui_pref_library_layout", json.dumps("mosaic"))
    assert get_preferences()["library_layout"] == "disney-plus"
    close_connection()


def test_remove_series_from_library_keeps_media_file(tmp_path, monkeypatch):
    monkeypatch.setenv("PY_STREMIO_DB", str(tmp_path / "remove-library.sqlite"))
    monkeypatch.setenv("PY_STREMIO_API_TOKEN", "test-token")
    close_connection()
    media = tmp_path / "episode.mkv"
    media.write_bytes(b"video")

    with TestClient(app) as client:
        series_id = get_or_create_series("Duplicate Show", "series/Duplicate Show")
        season_id = get_or_create_season(series_id, 1, "series/Duplicate Show/s01")
        upsert_files("season", season_id, [{
            "rel_path": str(media),
            "episode": 1,
            "size": media.stat().st_size,
            "mtime_ns": media.stat().st_mtime_ns,
            "is_part": False,
        }])

        response = client.delete(
            f"/api/library/series/{series_id}",
            headers={"Authorization": "Bearer test-token"},
        )

        assert response.status_code == 200
        assert fetchone("SELECT id FROM series WHERE id = ?", (series_id,)) is None
        assert fetchone("SELECT id FROM seasons WHERE id = ?", (season_id,)) is None
        assert fetchone("SELECT id FROM files WHERE owner_id = ?", (season_id,)) is None
        assert media.read_bytes() == b"video"
    close_connection()


def test_session_controls_ignore_non_interactive_download_ui(monkeypatch):
    from py_stremio.services import session_controls

    monkeypatch.setenv("PY_STREMIO_API_TOKEN", "test-token")
    ui = object()
    monkeypatch.setattr(session_controls, "_active_ui", None)

    session_controls.register_download_ui(ui)

    assert session_controls.apply_session_controls() is None
    assert session_controls.apply_session_controls(workers=4) is None
    with TestClient(app) as client:
        headers = {"Authorization": "Bearer test-token"}
        response = client.get("/api/controls", headers=headers)
        assert response.status_code == 200
        assert response.json() is None

        response = client.post(
            "/api/controls",
            headers=headers,
            json={"threads": 4, "speed_percent": 50, "allow_4k": False},
        )
        assert response.status_code == 409
