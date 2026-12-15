"""MetadataService — enrich series folders with Cinemeta/IMDb metadata."""
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

from py_stremio.components.configs.app_settings import settings
from py_stremio.components.configs.config_file import load_config, save_config
from py_stremio.components.library.library_scanner import Scanner, FolderType, ScannedFolder
from py_stremio.components.library.media_file import infer_next_episode_download
from py_stremio.components.stremio.stremio_client import get_series_imdb_id
from py_stremio.components.stremio.stremio_metadata import get_movie_metadata, get_series_metadata
from py_stremio.services.progress import ACCENT, GREEN, YELLOW, RED, RESET, build_table
from py_stremio.utils.media import parse_season_from_folder
from py_stremio.utils.atomic_write import atomic_write_json
from py_stremio.utils.cancellation import clear_shutdown, request_shutdown, shutdown_executor_now, shutdown_requested
from py_stremio.storage.compat import use_sqlite
from py_stremio.storage.catalog import (
    get_movie_by_rel_path,
    get_season_by_rel_path,
    get_series_by_rel_path,
    update_movie_artwork,
    update_season_artwork,
    update_series_artwork,
)


def _c(text: str, color: str) -> str:
    return f"{color}{text}{RESET}"


def _latest_series_seasons(folders: list[ScannedFolder]) -> list[ScannedFolder]:
    latest_by_series: dict[Path, int] = {}
    season_by_folder: dict[Path, int | None] = {}
    for folder in folders:
        if folder.folder_type != FolderType.SERIES:
            continue
        season = folder.season_number
        if season is None:
            season = parse_season_from_folder(folder.path.name)
        season_by_folder[folder.path] = season
        if season is not None:
            series_path = folder.path.parent
            latest_by_series[series_path] = max(latest_by_series.get(series_path, season), season)

    return [
        folder
        for folder in folders
        if folder.folder_type != FolderType.SERIES
        or season_by_folder.get(folder.path) is None
        or season_by_folder[folder.path] == latest_by_series.get(folder.path.parent)
    ]


def _persist_config(config_path, config_model, config_data: dict) -> None:
    if use_sqlite():
        for key, value in config_data.items():
            if key != "quality" and hasattr(config_model, key):
                setattr(config_model, key, value)
        save_config(config_path, config_model)
    else:
        atomic_write_json(config_path, config_data, indent=2)


def _persist_artwork(folder, kind: str, metadata: dict | None) -> None:
    from py_stremio.storage.db import get_db_path, init_db

    if not metadata or not get_db_path().is_file():
        return
    init_db()
    root = settings.ROOT_FOLDER
    rel_path = str(folder.path.relative_to(root))
    if kind == "season":
        series_rel_path = str(folder.path.parent.relative_to(root))
        series = get_series_by_rel_path(series_rel_path)
        season = get_season_by_rel_path(rel_path)
        if series:
            update_series_artwork(series["id"], metadata.get("poster_url"), metadata.get("background_url"))
        if season:
            update_season_artwork(season["id"], metadata.get("season_poster_url") or metadata.get("poster_url"))
    else:
        movie = get_movie_by_rel_path(rel_path)
        if movie:
            update_movie_artwork(
                movie["id"], metadata.get("poster_url"), metadata.get("background_url"), metadata.get("release_date")
            )


def _folder_artwork_missing(folder_path) -> bool:
    from py_stremio.storage.db import get_db_path, init_db

    if not get_db_path().is_file():
        return False
    init_db()
    root = settings.ROOT_FOLDER
    rel_path = str(folder_path.relative_to(root))
    if folder_path.parent.parent.name == "series":
        season = get_season_by_rel_path(rel_path)
        series = get_series_by_rel_path(str(folder_path.parent.relative_to(root)))
        return not (season and season["poster_url"]) or not (series and series["poster_url"])
    movie = get_movie_by_rel_path(rel_path)
    return not (movie and movie["poster_url"] and movie["release_date"])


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


_METADATA_WORKERS = 4


class MetadataService:
    """Fetch and update IMDb IDs, episode counts, and titles for series folders."""

    def __init__(self):
        self.scanner = Scanner()

    def run(
        self,
        folders: list | None = None,
        quiet: bool = False,
        use_cache: bool = False,
        cache_hours: float | None = None,
        progress_callback: Callable[[str], None] | None = None,
        item_callback: Callable[[dict], None] | None = None,
        clear_shutdown_flag: bool = True,
    ) -> int:
        """Update metadata for all series and movie folders. Returns number of configs updated.

        ``cache_hours`` overrides the freshness window used when
        ``use_cache`` is True.  When None, the full-run window
        (``METADATA_CACHE_HOURS``) is used; the cron ``configs`` and
        ``download`` jobs pass ``CONFIGS_CACHE_HOURS`` instead.
        """
        if clear_shutdown_flag:
            clear_shutdown()
        if folders is None:
            folders = self.scanner.scan()
        updated = 0
        rows: list[list[str]] = []

        series_folders = _latest_series_seasons([f for f in folders if f.folder_type == FolderType.SERIES])
        movie_folders = [f for f in folders if f.folder_type == FolderType.MOVIES]

        def report_folder(folder, phase: str) -> None:
            if progress_callback is None:
                return
            label = folder.path.parent.name if folder.folder_type == FolderType.SERIES else folder.path.name
            season = getattr(folder, "season_number", None)
            if season is not None:
                label += f" S{season:02d}"
            progress_callback(f"{phase}: {label}")

        def update_series_folder(folder):
            if item_callback:
                season = getattr(folder, "season_number", None)
                item_callback({
                    "title": folder.path.parent.name,
                    "season": f"S{season:02d}" if season is not None else "Season",
                    "episodes": "—",
                    "imdb_id": "—",
                    "status": "Checking",
                })
            try:
                result = self._update_folder_metadata(
                    folder, quiet, use_cache=use_cache, cache_hours=cache_hours
                )
            except Exception:
                report_folder(folder, "Failed series metadata")
                if item_callback:
                    season = getattr(folder, "season_number", None)
                    item_callback({
                        "title": folder.path.parent.name,
                        "season": f"S{season:02d}" if season is not None else "Season",
                        "episodes": "—",
                        "imdb_id": "—",
                        "status": "Failed",
                    })
                raise
            report_folder(folder, "Updated series metadata" if result[0] else "Checked series metadata")
            if item_callback and result[1]:
                title, season, episodes, imdb_id, status = result[1]
                item_callback({
                    "title": title,
                    "season": season,
                    "episodes": episodes,
                    "imdb_id": imdb_id,
                    "status": status,
                })
            return result

        # ── Series metadata ────────────────────────────────────────────────
        series_start = time.monotonic()
        if len(series_folders) > 1:
            executor = ThreadPoolExecutor(max_workers=min(_METADATA_WORKERS, len(series_folders)))
            future_map = {}
            try:
                future_map = {
                    executor.submit(
                        update_series_folder,
                        folder,
                    ): folder
                    for folder in series_folders
                }
                for future in as_completed(future_map):
                    if shutdown_requested():
                        break
                    folder = future_map[future]
                    try:
                        changed, status = future.result()
                        if changed:
                            updated += 1
                            if status:
                                rows.append(status)
                    except Exception as e:
                        from py_stremio.components.errors import report_error

                        report_error(context="metadata_update_series", exception=e, url=str(folder.path / 'download-config.json'))
            except KeyboardInterrupt:
                request_shutdown()
                shutdown_executor_now(executor, future_map.keys())
                raise
            else:
                executor.shutdown(wait=True)
        else:
            for folder in series_folders:
                if shutdown_requested():
                    break
                try:
                    changed, status = update_series_folder(folder)
                    if changed:
                        updated += 1
                        if status:
                            rows.append(status)
                except Exception as e:
                    from py_stremio.components.errors import report_error

                    report_error(context="metadata_update_series_seq", exception=e, url=str(folder.path / 'download-config.json'))
        series_elapsed = time.monotonic() - series_start

        # ── Movie metadata ──────────────────────────────────────────────────
        movie_start = time.monotonic()
        for folder in movie_folders:
            if shutdown_requested():
                break
            try:
                report_folder(folder, "Refreshing movie metadata")
                if item_callback:
                    item_callback({
                        "title": folder.path.name,
                        "season": "Movie",
                        "episodes": "1",
                        "imdb_id": "—",
                        "status": "Checking",
                    })
                changed = self._update_movie_metadata(folder, use_cache=use_cache, cache_hours=cache_hours)
                report_folder(folder, "Updated movie metadata" if changed else "Checked movie metadata")
                if item_callback:
                    config_model, _ = load_config(folder.path)
                    item_callback({
                        "title": config_model.title or folder.path.name,
                        "season": "Movie",
                        "episodes": "1",
                        "imdb_id": config_model.imdb_id or "—",
                        "status": "✓" if changed else "Checked",
                    })
                if changed:
                    updated += 1
            except Exception as e:
                report_folder(folder, "Failed movie metadata")
                if item_callback:
                    item_callback({
                        "title": folder.path.name,
                        "season": "Movie",
                        "episodes": "1",
                        "imdb_id": "—",
                        "status": "Failed",
                    })
                from py_stremio.components.errors import report_error

                report_error(context="metadata_update_movie", exception=e, url=str(folder.path / 'download-config.json'))
        movie_elapsed = time.monotonic() - movie_start

        if not quiet and rows:
            print()
            print(build_table(
                ["Series", "Season", "Episodes", "IMDb", "Status"],
                rows,
                colors=[ACCENT],
            ))

        if not quiet:
            # Show total elapsed time for the metadata refresh so the
            # user can see how long the "Update library" step took.
            total_elapsed = series_elapsed + movie_elapsed
            duration = _format_duration(total_elapsed)
            print(_c(f"  ✓ Metadata refresh complete ({updated} updated) in {duration}", GREEN))
        return updated

    def _resolve_cache_hours(self, cache_hours: float | None) -> float:
        """Resolve the freshness window in hours.

        ``cache_hours`` (explicit) wins; otherwise fall back to the
        full-run ``METADATA_CACHE_HOURS`` setting.
        """
        if cache_hours is not None:
            return max(0.0, float(cache_hours))
        return max(0.0, float(getattr(settings, "METADATA_CACHE_HOURS", 24)))

    def _update_folder_metadata(self, folder, quiet: bool, use_cache: bool = False, cache_hours: float | None = None) -> tuple[bool, list[str] | None]:
        """Update a single folder's download-config.json. Returns (changed, status_row)."""
        config_model, config_path = load_config(folder.path)
        config = {
            "type": config_model.type,
            "quality": {
                "preferred": config_model.quality.preferred,
                "fallbacks": config_model.quality.fallbacks,
                "allow_higher": config_model.quality.allow_higher,
                "allow_lower": config_model.quality.allow_lower,
            } if config_model.quality else None,
            "languages": config_model.languages,
            "language": config_model.language,
            "subtitles": config_model.subtitles,
            "provider": config_model.provider,
            "enabled": config_model.enabled,
            "title": config_model.title,
            "imdb_id": config_model.imdb_id,
            "season": config_model.season,
            "episode_count": config_model.episode_count,
            "available_episodes": config_model.available_episodes,
            "current_episode_download": config_model.current_episode_download,
            "search_group": config_model.search_group,
            "download_all_related": config_model.download_all_related,
            "working_addons": config_model.working_addons,
            "servers": config_model.servers,
            "disabled_servers": config_model.disabled_servers,
            "metadata_last_checked": config_model.metadata_last_checked,
        }

        changed = False

        # Inject preferred languages from settings if config doesn't have them
        if settings.PREFERRED_LANGUAGES and not config.get("languages"):
            config["languages"] = list(settings.PREFERRED_LANGUAGES)
            changed = True

        next_existing_episode = infer_next_episode_download(folder.path, config.get("episode_count"))
        if next_existing_episode and next_existing_episode > int(config.get("current_episode_download") or 1):
            config["current_episode_download"] = next_existing_episode
            config_model.current_episode_download = next_existing_episode
            changed = True

        title = config.get("title")
        season = config.get("season")

        if not title:
            title = folder.path.parent.name.replace("-", " ").replace("_", " ").title()
            config["title"] = title
            changed = True

        if season is None:
            parsed_season = parse_season_from_folder(folder.path.name)
            season = parsed_season if parsed_season is not None else (folder.season_number if folder.season_number is not None else 1)
            config["season"] = season
            changed = True

        # Build display status row (used in table if not quiet)
        status_row: list[str] | None = None
        folder_title = folder.path.parent.name.replace("-", " ").replace("_", " ").title()
        canonical_title = config.get("title") or folder_title
        season_label = f"S{season:02d}"

        if use_cache and self._metadata_cache_fresh(config, cache_hours=cache_hours) and not _folder_artwork_missing(folder.path):
            if changed:
                _persist_config(config_path, config_model, config)
            ep_display = str(config.get("episode_count") or "?")
            imdb_display = config.get("imdb_id") or "--"
            return changed, [canonical_title, season_label, ep_display, imdb_display, "cached"]

        metadata = get_series_metadata(title, season)
        checked_at = datetime.now(timezone.utc).isoformat()
        _persist_artwork(folder, "season", metadata)
        if metadata:
            imdb_id = metadata.get("imdb_id")
            if imdb_id:
                config["imdb_id"] = imdb_id
                config["type"] = "series"
                changed = True
            canonical_title = metadata.get("title") or canonical_title
            if metadata.get("title") and config.get("title") != metadata.get("title"):
                config["title"] = metadata.get("title")
                changed = True
            season_exists = metadata.get("season_exists")
            episode_count = metadata.get("episode_count")
            current_episode_count = config.get("episode_count")
            if season_exists is False:
                # Don't touch enabled/episode_count/available_episodes — those are
                # user preferences and manual overrides. The data source
                # (Cinemeta / IMDb TSV) sometimes doesn't list seasons for
                # long-running anime (e.g. One Piece), so disabling the config
                # would be destructive.
                status_row = [canonical_title, season_label, "--", "--", "not found"]
            else:
                # When Cinemeta shrinks the available-episodes list to a
                # count LOWER than the user-set episode_count, it usually
                # means the next episode(s) have not yet been indexed
                # (e.g. an episode aired but Cinemeta still shows TBA).
                # Overwriting the user's value with the smaller count
                # silently removes the new episode from the missing list.
                # Keep the larger value in that case so the next metadata
                # refresh — when Cinemeta catches up — does not need the
                # user to re-edit the config.
                new_episode_count = episode_count
                if (
                    current_episode_count is not None
                    and new_episode_count is not None
                    and new_episode_count < current_episode_count
                ):
                    new_episode_count = current_episode_count
                if new_episode_count and config.get("episode_count") != new_episode_count:
                    config["episode_count"] = new_episode_count
                    changed = True
                new_available = metadata.get("available_episodes")
                if isinstance(new_available, list):
                    unavailable_episodes = {
                        int(ep)
                        for ep in [
                            *(metadata.get("upcoming_episodes") or []),
                            *(metadata.get("unavailable_episodes") or []),
                        ]
                    }
                    current_available = config.get("available_episodes")
                    if (
                        current_episode_count is not None
                        and current_available is not None
                    ):
                        # Keep any episode number the user has already
                        # declared wanted, even if Cinemeta dropped it.
                        union = sorted((set(current_available) | set(new_available)) - unavailable_episodes)
                        cap = new_episode_count or current_episode_count
                        union = [ep for ep in union if 1 <= ep <= cap]
                        if union != new_available:
                            new_available = union
                    elif unavailable_episodes:
                        new_available = [ep for ep in new_available if int(ep) not in unavailable_episodes]
                    if config.get("available_episodes") != new_available:
                        config["available_episodes"] = new_available
                        changed = True
                ep_display = str(config.get("episode_count")) if config.get("episode_count") else "?"
                imdb_display = config.get("imdb_id") or "--"
                status_row = [canonical_title, season_label, ep_display, imdb_display, "✓"]
        else:
            imdb_id = get_series_imdb_id(title, season)
            if imdb_id:
                config["imdb_id"] = imdb_id
                config["type"] = "series"
                changed = True
                status_row = [canonical_title, season_label, "--", imdb_id, "not found"]
            else:
                status_row = [canonical_title, season_label, "--", "--", "not found"]

        config["metadata_last_checked"] = checked_at
        changed = True

        next_existing_episode = infer_next_episode_download(folder.path, config.get("episode_count"))
        if next_existing_episode and next_existing_episode > int(config.get("current_episode_download") or 1):
            config["current_episode_download"] = next_existing_episode
            changed = True

        if changed:
            _persist_config(config_path, config_model, config)

        return changed, status_row

    def _update_movie_metadata(self, folder, use_cache: bool = False, cache_hours: float | None = None) -> bool:
        """Update a single movie folder's download-config.json with IMDb ID and title.

        Returns True if the config was changed.
        """
        config_model, config_path = load_config(folder.path)
        config = {
            "type": config_model.type,
            "quality": {
                "preferred": config_model.quality.preferred,
                "fallbacks": config_model.quality.fallbacks,
                "allow_higher": config_model.quality.allow_higher,
                "allow_lower": config_model.quality.allow_lower,
            } if config_model.quality else None,
            "languages": config_model.languages,
            "language": config_model.language,
            "subtitles": config_model.subtitles,
            "provider": config_model.provider,
            "enabled": config_model.enabled,
            "title": config_model.title,
            "imdb_id": config_model.imdb_id,
            "season": config_model.season,
            "episode_count": config_model.episode_count,
            "available_episodes": config_model.available_episodes,
            "current_episode_download": config_model.current_episode_download,
            "search_group": config_model.search_group,
            "download_all_related": config_model.download_all_related,
            "working_addons": config_model.working_addons,
            "servers": config_model.servers,
            "disabled_servers": config_model.disabled_servers,
            "metadata_last_checked": config_model.metadata_last_checked,
        }

        changed = False

        # Movies don't track episode download progress — null it out
        if config.get("current_episode_download", 0) > 0:
            config["current_episode_download"] = 0
            config_model.current_episode_download = 0
            changed = True

        title = config.get("title") or config.get("search_group") or folder.path.name
        checked_text = config.get("metadata_last_checked")
        use_cached = False
        if use_cache and config.get("imdb_id") and title and checked_text:
            try:
                checked_at = datetime.fromisoformat(str(checked_text).replace("Z", "+00:00"))
                if checked_at.tzinfo is None:
                    checked_at = checked_at.replace(tzinfo=timezone.utc)
                use_cached = datetime.now(timezone.utc) - checked_at < timedelta(hours=self._resolve_cache_hours(cache_hours))
            except ValueError:
                pass

        if use_cached and not _folder_artwork_missing(folder.path):
            if changed:
                _persist_config(config_path, config_model, config)
            return changed

        metadata = get_movie_metadata(title, config.get("imdb_id"))
        _persist_artwork(folder, "movie", metadata)
        if metadata:
            imdb_id = metadata.get("imdb_id")
            if imdb_id and config.get("imdb_id") != imdb_id:
                config["imdb_id"] = imdb_id
                changed = True
            canonical_title = metadata.get("title")
            if canonical_title and config.get("title") != canonical_title:
                config["title"] = canonical_title
                changed = True
            imdb_languages = metadata.get("languages") or []
            if imdb_languages and config.get("languages") != imdb_languages:
                config["languages"] = imdb_languages
                changed = True
        elif not config.get("title") and title:
            config["title"] = title
            changed = True

        # Earlier versions copied the global series preference into every movie.
        # Remove only that inherited value when IMDb did not provide a replacement.
        if (
            not (metadata or {}).get("languages")
            and settings.PREFERRED_LANGUAGES
            and [str(language).casefold() for language in config.get("languages") or []]
            == [str(language).casefold() for language in settings.PREFERRED_LANGUAGES]
        ):
            config["languages"] = None
            changed = True

        checked_at = datetime.now(timezone.utc).isoformat()
        config["metadata_last_checked"] = checked_at
        if (metadata or {}).get("imdb_id"):
            changed = True

        if changed:
            _persist_config(config_path, config_model, config)

        return changed

    def _metadata_cache_fresh(self, config: dict, cache_hours: float | None = None) -> bool:
        """Return True when cached metadata is complete and recent enough for full runs."""
        if not config.get("title") or not config.get("imdb_id") or config.get("season") is None:
            return False
        if not config.get("episode_count"):
            return False
        checked_text = config.get("metadata_last_checked")
        if not checked_text:
            return False
        try:
            checked_at = datetime.fromisoformat(str(checked_text).replace("Z", "+00:00"))
        except ValueError:
            return False
        if checked_at.tzinfo is None:
            checked_at = checked_at.replace(tzinfo=timezone.utc)
        return datetime.now(timezone.utc) - checked_at < timedelta(hours=self._resolve_cache_hours(cache_hours))
