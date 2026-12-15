"""ScanService — folder scanning and auto-create missing seasons."""
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from py_stremio.components.configs.app_settings import settings
from py_stremio.components.library.library_scanner import Scanner, FolderType, ScannedFolder
from py_stremio.utils.media import parse_season_from_folder


def _format_duration(seconds: float) -> str:
    """Format a duration in seconds into a human-readable string.

    Examples:
        0.4    -> "0.4s"
        3.2    -> "3.2s"
        65     -> "1m 5s"
        3725   -> "1h 2m 5s"
    """
    if seconds < 60:
        return f"{seconds:.1f}s"
    minutes, secs = divmod(int(seconds), 60)
    if minutes < 60:
        return f"{minutes}m {secs}s"
    hours, mins = divmod(minutes, 60)
    return f"{hours}h {mins}m {secs}s"


class ScanService:
    """Scan local folders, identify series/movies, auto-create current-year seasons."""

    def __init__(self):
        self.scanner = Scanner()

    def run(self, progress_callback: Callable[[str], None] | None = None) -> list[ScannedFolder]:
        """Run the full scan: ensure folders exist, auto-create seasons, scan."""
        start = time.monotonic()
        if progress_callback:
            progress_callback("Checking library folders")
        self.scanner.ensure_folders()
        if progress_callback:
            progress_callback("Library folders ready")
        self._create_current_year_season_folders(self.scanner, progress_callback=progress_callback)
        if progress_callback:
            progress_callback("Current-year season check complete")
        if progress_callback:
            progress_callback("Scanning series seasons and movies")
        folders = self.scanner.scan()
        if progress_callback:
            progress_callback(f"Folder scan complete: {len(folders)} managed folder(s)")
        self._last_scan_elapsed = time.monotonic() - start
        return folders

    def run_with_metadata(self, metadata: Any, quiet: bool = False) -> list[ScannedFolder]:
        """Run the combined library-sync path used by the full run.

        The interactive "run all" flow should feel like one library preparation
        step instead of a silent scan followed by a second metadata phase.  Keep
        the standalone scan/update actions separate, but for full runs update
        metadata as soon as the scan result is available and return that same
        folder list to the downloader.
        """
        folders = self.run()
        metadata.run(folders=folders, quiet=quiet, use_cache=True)
        self.sync_catalog(folders)
        return folders

    def sync_catalog(
        self,
        folders: list[ScannedFolder],
        progress_callback: Callable[[str], None] | None = None,
    ) -> None:
        from py_stremio.services.library_catalog import sync_catalog_from_folders

        sync_catalog_from_folders(folders, progress_callback=progress_callback)

    def scan_only(self) -> list[ScannedFolder]:
        """Just scan existing folders without auto-creating seasons."""
        self.scanner.ensure_folders()
        return self.scanner.scan()

    @property
    def last_scan_elapsed(self) -> float | None:
        """Time the most recent ``run()`` took, in seconds. None until run() fires."""
        return getattr(self, "_last_scan_elapsed", None)

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _current_year(self) -> int:
        return datetime.now().year

    def _existing_series_seasons(self, series_path) -> set[int]:
        return {
            season
            for season in (parse_season_from_folder(path.name) for path in series_path.iterdir() if path.is_dir())
            if season is not None
        }

    def _latest_season_metadata_is_fresh(self, season_path) -> bool:
        from py_stremio.components.configs.config_file import load_config

        config, _ = load_config(season_path)
        checked_text = config.metadata_last_checked
        cache_hours = max(0.0, float(getattr(settings, "CONFIGS_CACHE_HOURS", 1)))
        if not checked_text or cache_hours == 0:
            return False
        try:
            checked_at = datetime.fromisoformat(str(checked_text).replace("Z", "+00:00"))
        except ValueError:
            return False
        if checked_at.tzinfo is None:
            checked_at = checked_at.replace(tzinfo=timezone.utc)
        return datetime.now(timezone.utc) - checked_at < timedelta(hours=cache_hours)

    def _create_current_year_season_folders(
        self,
        scanner: Scanner,
        quiet: bool = False,
        progress_callback: Callable[[str], None] | None = None,
    ) -> list[ScannedFolder]:
        """Create missing current-year season folders for already tracked series."""
        from py_stremio.components.stremio.stremio_metadata import get_current_year_series_seasons

        created: list[ScannedFolder] = []
        year = self._current_year()
        if not scanner.series_root.exists():
            return created

        excluded_seasons_by_series: dict[str, set[int]] = {}
        from py_stremio.storage.db import fetchall, get_db_path, init_db

        if get_db_path().is_file():
            init_db()
            for row in fetchall(
                """SELECT series.rel_path, series.imdb_id, seasons.season FROM seasons
                   JOIN series ON series.id=seasons.series_id WHERE seasons.enabled=0"""
            ):
                excluded_seasons_by_series.setdefault(row["rel_path"].casefold(), set()).add(row["season"])
                if row["imdb_id"]:
                    excluded_seasons_by_series.setdefault(row["imdb_id"], set()).add(row["season"])

        for series_path in scanner.series_root.iterdir():
            if not series_path.is_dir():
                continue
            existing = self._existing_series_seasons(series_path)
            latest_existing = max(existing) if existing else 0
            latest_path = next(
                (
                    path for path in series_path.iterdir()
                    if path.is_dir() and parse_season_from_folder(path.name) == latest_existing
                ),
                None,
            )
            if latest_path is not None and self._latest_season_metadata_is_fresh(latest_path):
                continue
            series_rel_path = str(series_path.relative_to(scanner.root))
            season_infos = get_current_year_series_seasons(series_path.name, year)
            for season_info in season_infos:
                season = int(season_info.get("season") or 0)
                if season <= latest_existing or season in existing:
                    continue
                excluded_seasons = excluded_seasons_by_series.get(series_rel_path.casefold(), set())
                imdb_id = season_info.get("imdb_id")
                if imdb_id:
                    excluded_seasons = excluded_seasons | excluded_seasons_by_series.get(imdb_id, set())
                if season in excluded_seasons:
                    if progress_callback:
                        progress_callback(f"Skipping excluded season: {series_path.name} S{season:02d}")
                    continue
                # Guard against placeholder/future seasons with too few
                # episodes listed (Cinemeta may return S04E01 placeholder for
                # an announced season that hasn't actually aired).
                episode_count = season_info.get("episode_count") or 0
                if episode_count < 1:
                    continue
                season_path = series_path / f"s{season:02d}"
                season_path.mkdir(parents=True, exist_ok=True)
                folder = scanner._create_series_folder(season_path)
                if folder:
                    created.append(folder)
                if not quiet:
                    title = season_info.get("title") or series_path.name
                    print(f"  + created {title} S{season:02d}")
        return created
