"""Tests for scanner module."""
import pytest
from pathlib import Path
import tempfile
import shutil

from py_stremio.components.library.library_scanner import Scanner, FolderType, ScannedFolder


class TestScanner:
    @pytest.fixture
    def temp_root(self):
        tmpdir = tempfile.mkdtemp()
        yield Path(tmpdir)
        shutil.rmtree(tmpdir)

    @pytest.fixture
    def scanner(self, temp_root):
        scanner = Scanner()
        scanner.root = temp_root
        scanner.series_root = temp_root / "series"
        scanner.movies_root = temp_root / "movies"
        return scanner

    def test_ensure_folders_creates_directories(self, scanner, temp_root):
        scanner.ensure_folders()
        assert scanner.series_root.exists()
        assert scanner.movies_root.exists()

    def test_scan_empty_root(self, scanner):
        folders = scanner.scan()
        assert folders == []

    def test_scan_finds_series_folders(self, scanner, temp_root):
        (temp_root / "series" / "MyShow" / "s01").mkdir(parents=True)
        (temp_root / "series" / "MyShow" / "s02").mkdir(parents=True)
        folders = scanner.scan()
        assert len(folders) == 2
        assert all(f.folder_type == FolderType.SERIES for f in folders)

    def test_scan_finds_movie_folders(self, scanner, temp_root):
        (temp_root / "movies" / "Action").mkdir(parents=True)
        (temp_root / "movies" / "Comedy").mkdir(parents=True)
        folders = scanner.scan()
        assert len(folders) == 2
        assert all(f.folder_type == FolderType.MOVIES for f in folders)

    def test_scan_extracts_season_number(self, scanner, temp_root):
        (temp_root / "series" / "Show" / "s05").mkdir(parents=True)
        folders = scanner.scan()
        assert folders[0].season_number == 5

    def test_scan_ignores_non_matching_folders(self, scanner, temp_root):
        (temp_root / "series" / "Show").mkdir(parents=True)
        (temp_root / "series" / "Show" / "season1").mkdir(parents=True)
        (temp_root / "series" / "Show" / "fall").mkdir(parents=True)
        folders = scanner.scan()
        assert len(folders) == 0

    def test_current_year_lookup_skips_recently_checked_latest_season(self, scanner, temp_root, monkeypatch):
        from datetime import datetime, timezone

        from py_stremio.components.configs.app_settings import settings
        from py_stremio.components.configs.config_file import DownloadConfig, save_config
        from py_stremio.services.scanner import ScanService

        latest_season = scanner.series_root / "Example Show" / "s03"
        latest_season.mkdir(parents=True)
        save_config(latest_season / "download-config.json", DownloadConfig(
            type="series",
            title="Example Show",
            season=3,
            metadata_last_checked=datetime.now(timezone.utc).isoformat(),
        ))
        monkeypatch.setattr(settings, "CONFIGS_CACHE_HOURS", 1)
        monkeypatch.setattr("py_stremio.storage.db.get_db_path", lambda: temp_root / "not-created.sqlite")
        lookups = []
        monkeypatch.setattr(
            "py_stremio.components.stremio.stremio_metadata.get_current_year_series_seasons",
            lambda title, year: lookups.append((title, year)) or [],
        )
        service = ScanService()
        monkeypatch.setattr(service, "_current_year", lambda: 2026)

        created = service._create_current_year_season_folders(scanner)

        assert created == []
        assert lookups == []

    def test_current_year_lookup_runs_again_after_metadata_cache_expires(self, scanner, temp_root, monkeypatch):
        from datetime import datetime, timedelta, timezone

        from py_stremio.components.configs.app_settings import settings
        from py_stremio.components.configs.config_file import DownloadConfig, save_config
        from py_stremio.services.scanner import ScanService

        latest_season = scanner.series_root / "Example Show" / "s03"
        latest_season.mkdir(parents=True)
        save_config(latest_season / "download-config.json", DownloadConfig(
            type="series",
            title="Example Show",
            season=3,
            metadata_last_checked=(datetime.now(timezone.utc) - timedelta(hours=2)).isoformat(),
        ))
        monkeypatch.setattr(settings, "CONFIGS_CACHE_HOURS", 1)
        monkeypatch.setattr("py_stremio.storage.db.get_db_path", lambda: temp_root / "not-created.sqlite")
        lookups = []
        monkeypatch.setattr(
            "py_stremio.components.stremio.stremio_metadata.get_current_year_series_seasons",
            lambda title, year: lookups.append((title, year)) or [],
        )
        service = ScanService()
        monkeypatch.setattr(service, "_current_year", lambda: 2026)

        service._create_current_year_season_folders(scanner)

        assert lookups == [("Example Show", 2026)]
