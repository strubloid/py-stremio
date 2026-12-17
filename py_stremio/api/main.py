"""FastAPI dashboard endpoints backed by the shared application services."""
from __future__ import annotations

import asyncio
import hmac
import hashlib
import json
import os
import queue
import secrets
import shutil
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

from fastapi import BackgroundTasks, FastAPI, Header, HTTPException, Query, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from pydantic import SecretStr

from py_stremio.api.progress import progress_hub
from py_stremio.components.configs.app_settings import settings


app = FastAPI(title="py-stremio API", version="0.1.0")
_job_lock = threading.Lock()
_active_jobs: dict[str, dict] = {}
_completed_job_output: dict[tuple[str, str], list[dict]] = {}
_ALLOWED_JOBS = ("configs", "download", "download-quick", "validate-addons", "discover-addons", "calendar-refresh")
_ARTWORK_URL_VERSION = "3"
_artwork_refresh_lock = threading.Lock()
_artwork_refresh_running = False
_addon_previews: dict[str, tuple[float, str, dict]] = {}
_active_addon_id_key = secrets.token_bytes(32)


@app.exception_handler(Exception)
async def log_unhandled_api_exception(request: Request, exception: Exception) -> JSONResponse:
    from py_stremio.components.errors import report_error

    report_error(
        context=f"api_request({request.method} {request.url.path})",
        exception=exception,
        url=str(request.url),
    )
    return JSONResponse(status_code=500, content={"detail": "Internal server error"})


def _active_addon_id(url: str) -> str:
    return hmac.new(_active_addon_id_key, url.encode("utf-8"), hashlib.sha256).hexdigest()[:32]


def _display_addon_url(url: str) -> str:
    from urllib.parse import urlsplit
    from py_stremio.components.errors.error_reporter import redact_url


    parts = urlsplit(url)
    if parts.query or parts.username or parts.password:
        return f"{parts.scheme}://{parts.netloc}/…"
    path = parts.path or "/"
    if path not in ("/", "/manifest.json"):
        suffix = "/manifest.json" if path.endswith("/manifest.json") else ""
        return f"{parts.scheme}://{parts.netloc}/…{suffix}"
    return redact_url(url)


class ControlRequest(BaseModel):
    threads: int | None = Field(default=None, ge=1, le=16)
    speed_percent: int | None = Field(default=None, ge=1, le=100)
    allow_4k: bool | None = None


class WatchRequest(BaseModel):
    kind: Literal["season", "movie"]
    episodes: list[int] = Field(min_length=1, max_length=1000)
    watched: bool


class LibraryEnabledRequest(BaseModel):
    enabled: bool


class SeasonWatchRequest(BaseModel):
    watched: bool


class AddSeasonRequest(BaseModel):
    season: int = Field(ge=0, le=999)


class RedownloadRequest(BaseModel):
    kind: Literal["season", "movie"]
    episode: int | None = Field(default=None, ge=1)
    addon_url: str | None = Field(default=None, max_length=2048)
    stream_title: str | None = Field(default=None, max_length=500)


class LibraryDownloadRequest(BaseModel):
    addon_url: str | None = Field(default=None, max_length=2048)
    episode: int | None = Field(default=None, ge=1)
    stream_title: str | None = Field(default=None, max_length=500)


class SeriesLanguagePreferences(BaseModel):
    audio_language: str | None = Field(default=None, max_length=40)
    subtitle_languages: list[str] | None = Field(default=None, max_length=15)


class DeleteEpisodeFileRequest(BaseModel):
    episode: int = Field(ge=1)


class AddonPreviewRequest(BaseModel):
    url: str = Field(min_length=1, max_length=2048)


class AddonInstallRequest(BaseModel):
    preview_id: str
    collection: Literal["local", "stremio"] = "stremio"


class StremioAddonEnabledRequest(BaseModel):
    enabled: bool


class AddonCollectionEntry(BaseModel):
    transport_url: str = Field(min_length=1, max_length=2048)
    source: Literal["manual", "stremio"]
    manifest: dict


class OfficialAddonStateEntry(BaseModel):
    id: str
    enabled: bool
    installed: bool


class AddonCollectionDocument(BaseModel):
    format: Literal["py-stremio-addon-collection"]
    version: Literal[1]
    stremio_imports: list[str] = Field(max_length=2000)
    user_addons: list[AddonCollectionEntry] = Field(max_length=2000)
    official_addons: list[OfficialAddonStateEntry] = Field(max_length=20)
    disabled_sources: list[str] = Field(max_length=2000)
    local_inventory: str = Field(max_length=1_000_000)


class RealDebridComparison(BaseModel):
    key: SecretStr


class SettingsUpdate(BaseModel):
    download_threads: int | None = Field(default=None, ge=1, le=16)
    internet_speed_limit: int | None = Field(default=None, ge=1, le=100)
    preferred_languages: list[str] | None = Field(default=None, max_length=15)
    preferred_audio_language: str | None = Field(default=None, max_length=40)
    preferred_subtitle_languages: list[str] | None = Field(default=None, max_length=15)
    max_download_attempts: int | None = Field(default=None, ge=0, le=50)
    configs_cache_hours: float | None = Field(default=None, ge=0, le=168)
    library_layout: Literal["stremio", "netflix", "apple-tv", "plex", "disney-plus", "prime-video"] | None = None
    real_debrid_api_key: SecretStr | None = None
    premiumize_api_key: SecretStr | None = None
    alldebrid_api_key: SecretStr | None = None
    hdhub_debrid_key: SecretStr | None = None
    torrent_proxy_url: SecretStr | None = None
    clear_secrets: list[Literal["real_debrid", "premiumize", "alldebrid", "hdhub", "torrent_proxy"]] = Field(default_factory=list)


def _authorize(authorization: str | None) -> None:
    token = os.environ.get("PY_STREMIO_API_TOKEN")
    if not token:
        return
    supplied = authorization.removeprefix("Bearer ") if authorization else ""
    if not hmac.compare_digest(supplied, token):
        raise HTTPException(status_code=401, detail="Invalid or missing API token")


def _decode_json(value: str | None, fallback):
    if not value:
        return fallback
    try:
        return json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return fallback


@app.on_event("startup")
def initialize_catalog() -> None:
    from py_stremio.components.errors import install_uncaught_exception_hooks
    from py_stremio.storage.db import init_db
    from py_stremio.services.preferences import load_saved_preferences

    install_uncaught_exception_hooks()
    init_db()
    load_saved_preferences()


def _refresh_missing_artwork() -> None:
    global _artwork_refresh_running
    try:
        from py_stremio.services.ensure import EnsureFreshService

        EnsureFreshService().run(quiet=True)
    except Exception as exc:
        from py_stremio.components.errors import report_error

        report_error(context="dashboard_artwork_refresh", exception=exc)
    finally:
        with _artwork_refresh_lock:
            _artwork_refresh_running = False


def _schedule_artwork_refresh() -> None:
    global _artwork_refresh_running
    with _artwork_refresh_lock:
        if _artwork_refresh_running:
            return
        _artwork_refresh_running = True
    threading.Thread(target=_refresh_missing_artwork, name="py-stremio-artwork", daemon=True).start()


def _is_directory_available(path: Path) -> bool:
    try:
        return path.is_dir()
    except OSError:
        return False


@app.get("/api/library")
def library(authorization: str | None = Header(default=None)) -> dict:
    _authorize(authorization)
    from py_stremio.storage.db import fetchall

    seasons = fetchall(
        """SELECT seasons.*, series.id AS series_id, series.title AS series_title, series.imdb_id AS imdb_id,
                  series.poster_url AS series_poster_url, series.background_url AS background_url
           FROM seasons JOIN series ON series.id = seasons.series_id ORDER BY series.title, seasons.season"""
    )
    movies = fetchall("SELECT * FROM movies ORDER BY title")
    calendar_rows = fetchall(
        """SELECT calendar_episodes.series_id, calendar_episodes.season, calendar_episodes.episode,
                  calendar_episodes.release_at
           FROM calendar_episodes JOIN series ON series.id=calendar_episodes.series_id
           ORDER BY calendar_episodes.series_id, calendar_episodes.season, calendar_episodes.episode""",
    )
    seasons_by_series: dict[int, dict[int, set[int]]] = {}
    upcoming_by_season: dict[tuple[int, int], set[int]] = {}
    scheduled_by_season: dict[tuple[int, int], set[int]] = {}
    now = datetime.now(timezone.utc)
    for calendar_row in calendar_rows:
        season_key = (calendar_row["series_id"], calendar_row["season"])
        scheduled_by_season.setdefault(season_key, set()).add(calendar_row["episode"])
        release_at = datetime.fromisoformat(calendar_row["release_at"].replace("Z", "+00:00"))
        if release_at.tzinfo is None:
            release_at = release_at.replace(tzinfo=timezone.utc)
        if release_at <= now:
            seasons_by_series.setdefault(calendar_row["series_id"], {}).setdefault(calendar_row["season"], set()).add(calendar_row["episode"])
        else:
            upcoming_by_season.setdefault(season_key, set()).add(calendar_row["episode"])
    known_seasons = [
        {
            "series_id": series_id,
            "seasons": [
                {
                    "season": season_number,
                    "episode_count": max(episodes),
                    "episode_numbers": sorted(episodes),
                }
                for season_number, episodes in sorted(seasons.items())
            ],
        }
        for series_id, seasons in sorted(seasons_by_series.items())
    ]
    inventory = fetchall(
        """SELECT owner_kind, owner_id,
                  COUNT(DISTINCT CASE WHEN owner_kind='season' THEN episode END) AS episodes,
                  SUM(CASE WHEN owner_kind='movie' THEN 1 ELSE 0 END) AS movies
           FROM files WHERE is_part=0 GROUP BY owner_kind, owner_id"""
    )
    downloaded_by_owner = {
        (row["owner_kind"], row["owner_id"]): row["episodes"] if row["owner_kind"] == "season" else row["movies"]
        for row in inventory
    }
    downloaded_episode_rows = fetchall(
        "SELECT owner_id, episode FROM files WHERE owner_kind='season' AND is_part=0 AND episode IS NOT NULL"
    )
    downloaded_episodes: dict[int, list[int]] = {}
    for row in downloaded_episode_rows:
        downloaded_episodes.setdefault(row["owner_id"], []).append(row["episode"])
    watch_state = fetchall(
        "SELECT owner_kind, owner_id, episode FROM episode_watch_state WHERE watched=1"
    )
    watched_by_owner: dict[tuple[str, int], list[int]] = {}
    for row in watch_state:
        watched_by_owner.setdefault((row["owner_kind"], row["owner_id"]), []).append(row["episode"])
    entries = []
    missing_total = 0
    for row in seasons:
        available = _decode_json(row["available_episodes"], None)
        configured_episodes = set(available or range(1, int(row["episode_count"] or 0) + 1))
        season_key = (row["series_id"], row["season"])
        upcoming = sorted(upcoming_by_season.get(season_key, set()))
        released = seasons_by_series.get(row["series_id"], {}).get(row["season"], set())
        scheduled = scheduled_by_season.get(season_key, set())
        downloaded_episode_set = set(downloaded_episodes.get(row["id"], []))
        if scheduled:
            known_episodes = scheduled | downloaded_episode_set
            download_candidates = released
        else:
            known_episodes = configured_episodes | released | set(upcoming)
            download_candidates = (configured_episodes | released) - set(upcoming)
        episode_total = len(download_candidates | downloaded_episode_set)
        downloaded_count = downloaded_by_owner.get(("season", row["id"]), 0)
        missing_episodes = sorted(download_candidates - downloaded_episode_set)
        missing = len(missing_episodes)
        missing_total += missing
        entries.append({
            "kind": "season", "id": row["id"], "title": row["series_title"],
            "series_id": row["series_id"],
            "season": row["season"], "imdb_id": row["imdb_id"],
            "poster_url": f"/api/artwork/season/{row['id']}?v={_ARTWORK_URL_VERSION}" if row["poster_url"] or row["series_poster_url"] or row["imdb_id"] else None,
            "background_url": f"/api/artwork/series/{row['series_id']}?variant=background&v={_ARTWORK_URL_VERSION}" if row["background_url"] else None,
            "downloaded": downloaded_count, "total": episode_total,
            "missing": missing, "enabled": bool(row["enabled"]),
            "missing_episodes": missing_episodes,
            "season_watched": bool(row["watched"]),
            "folder_exists": _is_directory_available(settings.ROOT_FOLDER / row["rel_path"]),
            "episode_numbers": sorted(known_episodes),
            "catalog_total": len(known_episodes),
            "upcoming_episodes": upcoming,
            "downloaded_episodes": downloaded_episodes.get(row["id"], []),
            "watched_episodes": watched_by_owner.get(("season", row["id"]), []),
            "metadata_due_at": row["metadata_due_at"], "rel_path": row["rel_path"],
        })
    for row in movies:
        downloaded_count = downloaded_by_owner.get(("movie", row["id"]), 0)
        entries.append({
            "kind": "movie", "id": row["id"], "title": row["title"],
            "imdb_id": row["imdb_id"], "downloaded": downloaded_count,
            "poster_url": f"/api/artwork/movie/{row['id']}?v={_ARTWORK_URL_VERSION}" if row["poster_url"] or row["imdb_id"] else None,
            "background_url": f"/api/artwork/movie/{row['id']}?variant=background&v={_ARTWORK_URL_VERSION}" if row["background_url"] else None,
            "release_date": row["release_date"],
            "total": 1, "missing": max(0, 1 - downloaded_count),
            "watched": 0 in watched_by_owner.get(("movie", row["id"]), []),
            "enabled": bool(row["enabled"]), "metadata_due_at": row["metadata_due_at"],
            "rel_path": row["rel_path"],
        })
        missing_total += entries[-1]["missing"]
    if any(not entry.get("poster_url") or (entry["kind"] == "movie" and not entry.get("release_date")) for entry in entries):
        _schedule_artwork_refresh()
    return {
        "entries": entries,
        "series_seasons": len(seasons),
        "movies": len(movies),
        "missing": missing_total,
        "known_seasons": known_seasons,
    }


@app.get("/api/library/season/{season_id}/episodes")
def library_season_episodes(season_id: int, authorization: str | None = Header(default=None)) -> dict:
    _authorize(authorization)
    from py_stremio.storage.db import fetchall, fetchone

    season = fetchone(
        """SELECT seasons.series_id, seasons.season, series.imdb_id
           FROM seasons JOIN series ON series.id=seasons.series_id WHERE seasons.id=?""",
        (season_id,),
    )
    if season is None:
        raise HTTPException(status_code=404, detail="Library season not found")
    if season["imdb_id"]:
        from py_stremio.services.calendar import refresh_series_calendar

        now_iso = datetime.now(timezone.utc).isoformat()
        future = fetchone(
            "SELECT COUNT(*) AS count FROM calendar_episodes WHERE series_id=? AND season=? AND release_at>?",
            (season["series_id"], season["season"], now_iso),
        )
        latest = fetchone("SELECT MAX(season) AS season FROM seasons WHERE series_id=?", (season["series_id"],))
        season_has_no_known_upcoming = not future or future["count"] == 0
        is_latest_season = latest is not None and latest["season"] == season["season"]
        refresh_series_calendar(
            season["series_id"],
            season["imdb_id"],
            force=season_has_no_known_upcoming and is_latest_season,
        )
    rows = fetchall(
        """SELECT id, episode, title, release_at, thumbnail_url FROM calendar_episodes
           WHERE series_id=? AND season=? ORDER BY episode""",
        (season["series_id"], season["season"]),
    )
    now = datetime.now(timezone.utc)

    def is_upcoming(release_at: str) -> bool:
        released = datetime.fromisoformat(release_at.replace("Z", "+00:00"))
        if released.tzinfo is None:
            released = released.replace(tzinfo=timezone.utc)
        return released > now

    return {"episodes": [{
        "episode": row["episode"],
        "title": row["title"],
        "release_at": row["release_at"],
        "upcoming": is_upcoming(row["release_at"]),
        "thumbnail_url": f"/api/artwork/calendar/{row['id']}?variant=thumbnail&v={_ARTWORK_URL_VERSION}" if row["thumbnail_url"] else None,
    } for row in rows]}


@app.get("/api/library/series/{series_id}/preferences")
def get_series_language_preferences(series_id: int, authorization: str | None = Header(default=None)) -> dict:
    _authorize(authorization)
    from py_stremio.storage.db import fetchone
    from py_stremio.storage.catalog import get_runtime_setting

    row = fetchone("SELECT rel_path FROM series WHERE id=?", (series_id,))
    if not row:
        raise HTTPException(status_code=404, detail="Series not found")
    raw = _decode_json(get_runtime_setting(f"series_language_preferences:{row['rel_path']}"), {})
    return {"audio_language": raw.get("audio_language"), "subtitle_languages": raw.get("subtitle_languages")}


@app.put("/api/library/series/{series_id}/preferences")
def set_series_language_preferences(series_id: int, request: SeriesLanguagePreferences, authorization: str | None = Header(default=None)) -> dict:
    _authorize(authorization)
    from py_stremio.storage.db import fetchone
    from py_stremio.storage.catalog import set_runtime_setting

    row = fetchone("SELECT rel_path FROM series WHERE id=?", (series_id,))
    if not row:
        raise HTTPException(status_code=404, detail="Series not found")
    audio = (request.audio_language or "").strip() or None
    subtitles = None if request.subtitle_languages is None else list(dict.fromkeys(item.strip().lower() for item in request.subtitle_languages if item.strip()))
    set_runtime_setting(f"series_language_preferences:{row['rel_path']}", json.dumps({"audio_language": audio, "subtitle_languages": subtitles}))
    return {"audio_language": audio, "subtitle_languages": subtitles}


@app.delete("/api/episodes/{owner_id}/file")
def delete_episode_file(owner_id: int, request: DeleteEpisodeFileRequest, authorization: str | None = Header(default=None)) -> dict:
    _authorize(authorization)
    from py_stremio.storage.db import fetchall, fetchone, transaction
    from py_stremio.utils.media import parse_episode_number, parse_season_from_folder

    owner = fetchone(
        """SELECT seasons.rel_path, seasons.season, series.rel_path AS series_rel_path
           FROM seasons JOIN series ON series.id=seasons.series_id WHERE seasons.id=?""",
        (owner_id,),
    )
    if not owner:
        raise HTTPException(status_code=404, detail="Season not found")
    root = settings.ROOT_FOLDER.resolve()
    folder = (root / owner["rel_path"]).resolve()
    series_folder = (root / owner["series_rel_path"]).resolve()
    if not folder.is_relative_to(root) or not series_folder.is_relative_to(root):
        raise HTTPException(status_code=400, detail="Media folder is outside the configured root")
    season_folders = []
    if series_folder.is_dir():
        season_folders = [
            child.resolve()
            for child in series_folder.iterdir()
            if child.is_dir()
            and not child.is_symlink()
            and parse_season_from_folder(child.name) == int(owner["season"])
        ]
    if len(season_folders) == 1:
        folder = season_folders[0]
    if not folder.is_dir() or not folder.is_relative_to(root):
        raise HTTPException(status_code=404, detail="Season folder not found under the configured media root")

    with _job_lock:
        redownload_running = any(
            job.get("job") == "redownload" and job.get("owner_id") == owner_id and job.get("episode") == request.episode
            for job in _active_jobs.values()
        )
        download_running = any(name in _active_jobs for name in ("download", "download-quick"))
    if redownload_running or download_running:
        raise HTTPException(
            status_code=409,
            detail="A download is in progress for this episode. Wait for it to finish or stop downloads, then delete the file.",
        )

    inventory = fetchall(
        "SELECT rel_path FROM files WHERE owner_kind='season' AND owner_id=? AND (episode=? OR episode IS NULL) AND is_part=0",
        (owner_id, request.episode),
    )
    candidates: dict[str, Path] = {}
    for entry in inventory:
        target = (folder / entry["rel_path"]).resolve()
        if target.parent == folder and target.is_file():
            candidates[target.name] = target
    # The disk is authoritative: catalog inventory can lag behind scans or
    # contain an old filename, so also match the episode token in the files.
    video_suffixes = {".mkv", ".mp4", ".avi", ".mov", ".wmv", ".m4v"}
    for target in folder.iterdir():
        if not target.is_file():
            continue
        name = target.name
        if target.suffix.lower() in video_suffixes and parse_episode_number(name) == request.episode:
            candidates[name] = target
        elif name.endswith(".part") and parse_episode_number(name[: -len(".part")]) == request.episode:
            candidates[name] = target
        elif name.endswith(".backup") and ".py-stremio-redownload-" in name:
            # An interrupted re-download parks the original file under
            # "<name>.py-stremio-redownload-<id>.backup"; it is still this
            # episode's file as far as the user is concerned.
            original_name = name.split(".py-stremio-redownload-", 1)[0]
            if parse_episode_number(original_name) == request.episode:
                candidates[name] = target

    removed = []
    for target in candidates.values():
        target.unlink()
        removed.append(target.name)
        if target.suffix.lower() in video_suffixes:
            for sidecar in folder.glob(f"{target.stem}.*.srt"):
                sidecar.unlink(missing_ok=True)
            (folder / f"{target.stem}.srt").unlink(missing_ok=True)
    with transaction() as conn:
        conn.execute("DELETE FROM files WHERE owner_kind='season' AND owner_id=? AND episode=?", (owner_id, request.episode))
        for filename in removed:
            conn.execute("DELETE FROM files WHERE owner_kind='season' AND owner_id=? AND rel_path=?", (owner_id, filename))
        conn.execute("DELETE FROM attempts WHERE owner_kind='season' AND owner_id=? AND episode=?", (owner_id, request.episode))
        conn.execute("DELETE FROM episode_watch_state WHERE owner_kind='season' AND owner_id=? AND episode=?", (owner_id, request.episode))
    from py_stremio.components.state.app_state import load_state, save_state

    state = load_state(folder)
    for name in list(state.items):
        if name in removed or parse_episode_number(name) == request.episode:
            state.items.pop(name, None)
    for mapping in (state.failed_items, state.in_progress, state.started, state.preflight_indeterminate):
        for key in list(mapping):
            if key == f"episode_{request.episode}" or key.startswith(f"episode_{request.episode}."):
                mapping.pop(key, None)
    save_state(folder, state)
    return {"removed": removed, "episode": request.episode, "already_missing": not removed}


@app.get("/api/news")
def download_news(authorization: str | None = Header(default=None)) -> dict:
    _authorize(authorization)
    from py_stremio.storage.db import fetchall

    items = fetchall(
        """WITH downloaded_files AS (
               SELECT owner_kind, owner_id, episode, MAX(mtime_ns) AS mtime_ns
               FROM files WHERE is_part=0 GROUP BY owner_kind, owner_id, episode
           ), successful_downloads AS (
               SELECT owner_kind, owner_id, episode, MAX(completed_at) AS completed_at
               FROM attempts WHERE success=1 AND completed_at IS NOT NULL
               GROUP BY owner_kind, owner_id, episode
           )
           SELECT 'season' AS kind, seasons.id AS owner_id, series.title,
                  seasons.season, downloaded_files.episode,
                  COALESCE(successful_downloads.completed_at,
                           strftime('%Y-%m-%dT%H:%M:%fZ', downloaded_files.mtime_ns / 1000000000.0, 'unixepoch')) AS downloaded_at,
                  CASE WHEN seasons.poster_url IS NOT NULL OR series.poster_url IS NOT NULL
                       THEN '/api/artwork/season/' || seasons.id ELSE NULL END AS poster_url
           FROM downloaded_files
           JOIN seasons ON downloaded_files.owner_kind='season' AND seasons.id=downloaded_files.owner_id
           JOIN series ON series.id=seasons.series_id
           LEFT JOIN successful_downloads ON successful_downloads.owner_kind='season'
                AND successful_downloads.owner_id=seasons.id AND successful_downloads.episode=downloaded_files.episode
           LEFT JOIN episode_watch_state ON episode_watch_state.owner_kind='season'
                AND episode_watch_state.owner_id=seasons.id AND episode_watch_state.episode=downloaded_files.episode
           WHERE downloaded_files.episode IS NOT NULL AND seasons.watched=0
                AND COALESCE(episode_watch_state.watched, 0)=0
           UNION ALL
           SELECT 'movie' AS kind, movies.id AS owner_id, movies.title,
                  NULL AS season, 0 AS episode,
                  COALESCE(successful_downloads.completed_at,
                           strftime('%Y-%m-%dT%H:%M:%fZ', downloaded_files.mtime_ns / 1000000000.0, 'unixepoch')) AS downloaded_at,
                  CASE WHEN movies.poster_url IS NOT NULL
                       THEN '/api/artwork/movie/' || movies.id ELSE NULL END AS poster_url
           FROM downloaded_files
           JOIN movies ON downloaded_files.owner_kind='movie' AND movies.id=downloaded_files.owner_id
           LEFT JOIN successful_downloads ON successful_downloads.owner_kind='movie'
                AND successful_downloads.owner_id=movies.id AND successful_downloads.episode IS NULL
           LEFT JOIN episode_watch_state ON episode_watch_state.owner_kind='movie'
                AND episode_watch_state.owner_id=movies.id AND episode_watch_state.episode=0
           WHERE COALESCE(episode_watch_state.watched, 0)=0
           ORDER BY downloaded_at DESC, title"""
    )
    return {"items": [dict(item) for item in items]}


@app.put("/api/library/{kind}/{item_id}/enabled")
def set_library_item_enabled(
    kind: Literal["season", "movie"],
    item_id: int,
    request: LibraryEnabledRequest,
    authorization: str | None = Header(default=None),
) -> dict:
    _authorize(authorization)
    from py_stremio.components.library.library_scanner import FolderType, ScannedFolder
    from py_stremio.storage.db import fetchone

    if kind == "season":
        row = fetchone(
            """SELECT seasons.rel_path, seasons.season, seasons.episode_count,
                      seasons.available_episodes, seasons.current_episode_download,
                      seasons.servers, series.title AS series_title, series.imdb_id
               FROM seasons JOIN series ON series.id=seasons.series_id WHERE seasons.id=?""",
            (item_id,),
        )
    else:
        row = fetchone("SELECT rel_path, title, imdb_id FROM movies WHERE id=?", (item_id,))
    if not row:
        raise HTTPException(status_code=404, detail="Library item not found")
    from py_stremio.components.configs.config_file import load_config, save_config

    root = settings.ROOT_FOLDER.resolve()
    folder_path = root / row["rel_path"]
    resolved_folder_path = folder_path.resolve()
    if resolved_folder_path == root or not resolved_folder_path.is_relative_to(root) or folder_path.is_symlink():
        raise HTTPException(status_code=400, detail="Library folder is outside the configured media root")
    restored_folder = kind == "season" and request.enabled and not folder_path.exists()
    if restored_folder:
        folder_path.mkdir(parents=True, exist_ok=True)
    config, config_path = load_config(folder_path)
    if restored_folder:
        config.type = "series"
        config.title = row["series_title"]
        config.imdb_id = row["imdb_id"]
        config.season = row["season"]
        config.episode_count = row["episode_count"]
        config.available_episodes = _decode_json(row["available_episodes"], None)
        config.current_episode_download = row["current_episode_download"] or 1
        config.servers = _decode_json(row["servers"], [])
    config.enabled = request.enabled
    save_config(config_path, config)
    if restored_folder:
        from py_stremio.storage.db import transaction

        with transaction() as conn:
            for table in ("files", "attempts", "episode_watch_state", "owner_state"):
                conn.execute(f"DELETE FROM {table} WHERE owner_kind='season' AND owner_id=?", (item_id,))
            conn.execute("UPDATE seasons SET watched=0, sync_mtime_ns=NULL WHERE id=?", (item_id,))
        from py_stremio.storage.catalog import set_season_metadata_due

        set_season_metadata_due(item_id)
    from py_stremio.services.library_catalog import sync_catalog_from_folders
    from py_stremio.utils.media import parse_season_from_folder

    folder_path = config_path.parent
    folder_type = FolderType.SERIES if kind == "season" else FolderType.MOVIES
    sync_catalog_from_folders([
        ScannedFolder(
            path=folder_path,
            folder_type=folder_type,
            parent_folder=folder_path.parent,
            season_number=parse_season_from_folder(folder_path.name) if kind == "season" else None,
        )
    ], remove_missing=False)
    return {"kind": kind, "id": item_id, "enabled": request.enabled}


@app.put("/api/library/season/{item_id}/watched")
def set_season_watched(
    item_id: int,
    request: SeasonWatchRequest,
    authorization: str | None = Header(default=None),
) -> dict:
    _authorize(authorization)
    from py_stremio.storage.db import fetchone, transaction

    if fetchone("SELECT id FROM seasons WHERE id=?", (item_id,)) is None:
        raise HTTPException(status_code=404, detail="Season not found")
    with transaction() as conn:
        conn.execute("UPDATE seasons SET watched=? WHERE id=?", (int(request.watched), item_id))
    return {"id": item_id, "watched": request.watched}


@app.put("/api/library/series/{series_id}/seasons/{season_number}/watched")
def set_known_season_watched(
    series_id: int,
    season_number: int,
    request: SeasonWatchRequest,
    authorization: str | None = Header(default=None),
) -> dict:
    _authorize(authorization)
    from py_stremio.storage.catalog import get_or_create_season, update_series_latest_season
    from py_stremio.storage.db import fetchall, fetchone, transaction

    series = fetchone("SELECT title, imdb_id, rel_path FROM series WHERE id=?", (series_id,))
    if not series:
        raise HTTPException(status_code=404, detail="Series not found")
    row = fetchone("SELECT id FROM seasons WHERE series_id=? AND season=?", (series_id, season_number))
    if row:
        season_id = row["id"]
    else:
        now = datetime.now(timezone.utc).isoformat()
        episodes = fetchall(
            """SELECT episode FROM calendar_episodes
               WHERE series_id=? AND season=? AND release_at<=? ORDER BY episode""",
            (series_id, season_number, now),
        )
        episode_numbers = sorted({item["episode"] for item in episodes})
        season_id = get_or_create_season(
            series_id,
            season_number,
            f"{series['rel_path']}/s{season_number:02d}",
            {
                "episode_count": max(episode_numbers) if episode_numbers else None,
                "available_episodes": episode_numbers,
                "enabled": False,
            },
        )
        with transaction() as conn:
            conn.execute("UPDATE seasons SET enabled=0 WHERE id=?", (season_id,))
        update_series_latest_season(series_id, season_number)
    with transaction() as conn:
        conn.execute("UPDATE seasons SET watched=? WHERE id=?", (int(request.watched), season_id))
    return {"id": season_id, "season": season_number, "watched": request.watched}


@app.post("/api/library/series/{series_id}/seasons", status_code=201)
def add_series_season(
    series_id: int,
    request: AddSeasonRequest,
    authorization: str | None = Header(default=None),
) -> dict:
    _authorize(authorization)
    from py_stremio.components.configs.config_file import load_config, save_config
    from py_stremio.components.library.library_scanner import FolderType, ScannedFolder
    from py_stremio.services.library_catalog import sync_catalog_from_folders
    from py_stremio.storage.catalog import get_or_create_season, get_season_by_rel_path, set_season_metadata_due, update_series_latest_season
    from py_stremio.storage.db import fetchone, transaction

    series = fetchone("SELECT title, imdb_id, rel_path FROM series WHERE id=?", (series_id,))
    if not series:
        raise HTTPException(status_code=404, detail="Series not found")
    root = settings.ROOT_FOLDER.resolve()
    series_path = (root / series["rel_path"]).resolve()
    if series_path == root or not series_path.is_relative_to(root):
        raise HTTPException(status_code=400, detail="Series path is outside the configured media root")
    season_path = series_path / f"s{request.season:02d}"
    resolved_season_path = season_path.resolve()
    if not resolved_season_path.is_relative_to(root) or season_path.is_symlink():
        raise HTTPException(status_code=400, detail="Season path is outside the configured media root")
    rel_path = str(season_path.relative_to(root))
    existing = get_season_by_rel_path(rel_path)
    if existing and existing["enabled"] and season_path.is_dir():
        raise HTTPException(status_code=409, detail="This season is already in the library")
    season_path.mkdir(parents=True, exist_ok=True)
    config, config_path = load_config(season_path)
    config.type = "series"
    config.title = series["title"]
    config.imdb_id = series["imdb_id"]
    config.season = request.season
    config.enabled = True
    save_config(config_path, config)
    season_id = get_or_create_season(
        series_id,
        request.season,
        rel_path,
        {
            "episode_count": config.episode_count,
            "available_episodes": config.available_episodes,
            "current_episode_download": config.current_episode_download,
            "enabled": True,
            "quality": {
                "preferred": config.quality.preferred,
                "fallbacks": config.quality.fallbacks,
                "allow_higher": config.quality.allow_higher,
                "allow_lower": config.quality.allow_lower,
            } if config.quality else None,
            "languages": config.languages,
            "subtitles": config.subtitles,
            "provider": config.provider,
            "search_group": config.search_group,
            "download_all_related": config.download_all_related,
            "servers": config.servers,
            "disabled_servers": config.disabled_servers,
            "working_addons": config.working_addons,
            "experimental_addons_enabled": config.experimental_addons_enabled,
            "metadata_last_checked": config.metadata_last_checked,
        },
    )
    with transaction() as conn:
        conn.execute("UPDATE seasons SET enabled=1, watched=0 WHERE id=?", (season_id,))
        conn.execute("DELETE FROM episode_watch_state WHERE owner_kind='season' AND owner_id=?", (season_id,))
        conn.execute("DELETE FROM attempts WHERE owner_kind='season' AND owner_id=?", (season_id,))
        conn.execute("DELETE FROM owner_state WHERE owner_kind='season' AND owner_id=?", (season_id,))
    update_series_latest_season(series_id, request.season)
    set_season_metadata_due(season_id)
    folder = ScannedFolder(season_path, FolderType.SERIES, series_path, season_number=request.season)
    sync_catalog_from_folders([folder], remove_missing=False)
    season = fetchone("SELECT * FROM seasons WHERE id=?", (season_id,))
    return {
        "id": season_id,
        "season": request.season,
        "enabled": True,
        "watched": bool(season["watched"]) if season is not None else False,
    }


@app.delete("/api/library/{kind}/{item_id}")
def remove_library_item(
    kind: Literal["series", "season", "movie"],
    item_id: int,
    authorization: str | None = Header(default=None),
) -> dict:
    """Remove a library item and its tracking data; season removal deletes its folder."""
    _authorize(authorization)
    from py_stremio.storage.db import fetchone, transaction

    if kind == "season":
        with _job_lock:
            if any(name in _active_jobs for name in ("download", "download-quick", "configs")):
                raise HTTPException(status_code=409, detail="Wait for the active library or download job before removing a season")
        season = fetchone("SELECT id, series_id, rel_path, watched FROM seasons WHERE id=?", (item_id,))
        if not season:
            raise HTTPException(status_code=404, detail="Season not found")
        root = settings.ROOT_FOLDER.resolve()
        folder_path = root / season["rel_path"]
        resolved_path = folder_path.resolve()
        if resolved_path == root or not resolved_path.is_relative_to(root) or folder_path.is_symlink():
            raise HTTPException(status_code=400, detail="Season folder is outside the configured media root")
        if folder_path.exists() and not folder_path.is_dir():
            raise HTTPException(status_code=409, detail="Season path is not a directory")
        if folder_path.exists():
            try:
                shutil.rmtree(folder_path)
            except OSError as exc:
                raise HTTPException(status_code=500, detail="Could not delete the season folder") from exc

        with transaction() as conn:
            conn.execute("DELETE FROM files WHERE owner_kind='season' AND owner_id=?", (item_id,))
            conn.execute("DELETE FROM attempts WHERE owner_kind='season' AND owner_id=?", (item_id,))
            conn.execute("DELETE FROM episode_watch_state WHERE owner_kind='season' AND owner_id=?", (item_id,))
            conn.execute("DELETE FROM owner_state WHERE owner_kind='season' AND owner_id=?", (item_id,))
            conn.execute("UPDATE seasons SET enabled=0, sync_mtime_ns=NULL WHERE id=?", (item_id,))
        return {
            "removed": True,
            "kind": kind,
            "id": item_id,
            "folder_deleted": True,
            "watched": bool(season["watched"]),
            "excluded": True,
        }

    with transaction() as conn:
        if kind == "series":
            season_rows = conn.execute("SELECT id FROM seasons WHERE series_id = ?", (item_id,)).fetchall()
            if not conn.execute("SELECT 1 FROM series WHERE id = ?", (item_id,)).fetchone():
                raise HTTPException(status_code=404, detail="Series not found")
            season_ids = [row["id"] for row in season_rows]
            for season_id in season_ids:
                for table in ("files", "attempts", "episode_watch_state", "owner_state"):
                    conn.execute(f"DELETE FROM {table} WHERE owner_kind = 'season' AND owner_id = ?", (season_id,))
            conn.execute("DELETE FROM episode_download_state WHERE series_id = ?", (item_id,))
            conn.execute("DELETE FROM calendar_episodes WHERE series_id = ?", (item_id,))
            conn.execute("DELETE FROM calendar_sync WHERE series_id = ?", (item_id,))
            conn.execute("DELETE FROM seasons WHERE series_id = ?", (item_id,))
            conn.execute("DELETE FROM series WHERE id = ?", (item_id,))
        else:
            if not conn.execute("SELECT 1 FROM movies WHERE id = ?", (item_id,)).fetchone():
                raise HTTPException(status_code=404, detail="Movie not found")
            for table in ("files", "attempts", "episode_watch_state", "owner_state"):
                conn.execute(f"DELETE FROM {table} WHERE owner_kind = 'movie' AND owner_id = ?", (item_id,))
            conn.execute("DELETE FROM movies WHERE id = ?", (item_id,))
    return {"removed": True, "kind": kind, "id": item_id}


@app.get("/api/jobs")
def jobs(authorization: str | None = Header(default=None)) -> dict:
    _authorize(authorization)
    from py_stremio.storage.catalog import get_recent_job_runs
    from py_stremio.services.job_log import read_job_runs

    with _job_lock:
        active = [
            {**job, "progress": list(job.get("progress", {}).values())}
            for job in _active_jobs.values()
        ]
    history = get_recent_job_runs()
    known = {(row["job"], row["started_at"]) for row in history}
    for record in read_job_runs(limit=100):
        key = (record.get("job"), record.get("started_at"))
        if key in known:
            continue
        record["id"] = f"{key[0]}:{key[1]}"
        record["detail"] = record.get("error")
        history.append(record)
    with _job_lock:
        for record in history:
            record["output"] = _completed_job_output.get(
                (record.get("job", ""), record.get("started_at", "")), []
            )
    from py_stremio.components.errors.error_reporter import redact_url

    for record in history:
        if record.get("detail"):
            record["detail"] = redact_url(record["detail"])
        if record.get("error"):
            record["error"] = redact_url(record["error"])
    history.sort(key=lambda row: row.get("started_at", ""), reverse=True)
    return {"active": active, "history": history[:100]}


@app.get("/api/episodes/{owner_id}")
def episode_history(
    owner_id: int,
    kind: str = "season",
    authorization: str | None = Header(default=None),
) -> dict:
    _authorize(authorization)
    if kind not in ("season", "movie"):
        raise HTTPException(status_code=400, detail="kind must be season or movie")
    from py_stremio.storage.db import fetchall

    files = fetchall(
        "SELECT rel_path, episode, size, mtime_ns, is_part FROM files WHERE owner_kind=? AND owner_id=? ORDER BY episode, rel_path",
        (kind, owner_id),
    )
    attempts = fetchall(
        "SELECT episode, started_at, completed_at, success, server_url, error, bytes, quality FROM attempts WHERE owner_kind=? AND owner_id=? ORDER BY started_at DESC",
        (kind, owner_id),
    )
    watched_rows = fetchall(
        "SELECT episode FROM episode_watch_state WHERE owner_kind=? AND owner_id=? AND watched=1",
        (kind, owner_id),
    )
    from py_stremio.components.errors.error_reporter import redact_url

    safe_attempts = []
    for row in attempts:
        attempt = dict(row)
        attempt["server_url"] = redact_url(attempt["server_url"])
        attempt["error"] = redact_url(attempt["error"])
        safe_attempts.append(attempt)
    return {
        "files": [dict(row) for row in files],
        "attempts": safe_attempts,
        "watched_episodes": [row["episode"] for row in watched_rows],
    }


@app.put("/api/episodes/{owner_id}/watch")
def set_watched(
    owner_id: int,
    request: WatchRequest,
    authorization: str | None = Header(default=None),
) -> dict:
    _authorize(authorization)
    from py_stremio.storage.db import fetchone, transaction

    if request.kind == "season":
        owner = fetchone("SELECT episode_count, available_episodes FROM seasons WHERE id=?", (owner_id,))
        if owner is None:
            raise HTTPException(status_code=404, detail="Season not found")
        available = _decode_json(owner["available_episodes"], None)
        known = set(available or range(1, int(owner["episode_count"] or 0) + 1))
        if any(episode not in known for episode in request.episodes):
            raise HTTPException(status_code=422, detail="Episode is outside this season")
    else:
        if fetchone("SELECT id FROM movies WHERE id=?", (owner_id,)) is None:
            raise HTTPException(status_code=404, detail="Movie not found")
        if request.episodes != [0]:
            raise HTTPException(status_code=422, detail="Movies use episode 0 for watch state")

    now = datetime.now(timezone.utc).isoformat()
    with transaction() as conn:
        if request.watched:
            conn.executemany(
                """INSERT OR REPLACE INTO episode_watch_state
                   (owner_kind, owner_id, episode, watched, updated_at) VALUES (?, ?, ?, 1, ?)""",
                [(request.kind, owner_id, episode, now) for episode in request.episodes],
            )
        else:
            conn.executemany(
                "DELETE FROM episode_watch_state WHERE owner_kind=? AND owner_id=? AND episode=?",
                [(request.kind, owner_id, episode) for episode in request.episodes],
            )
    return {"owner_id": owner_id, "kind": request.kind, "episodes": request.episodes, "watched": request.watched}


def _restore_orphaned_redownload_backups(folder: Path) -> None:
    """Put back files an interrupted re-download left parked as a backup.

    Backups are named ``<original name>.py-stremio-redownload-<id>.backup`` so
    the original filename can be recovered. Older backups without that prefix
    cannot be attributed to a file and are left untouched.
    """
    for backup in folder.glob("*.py-stremio-redownload-*.backup"):
        original_name = backup.name.split(".py-stremio-redownload-", 1)[0]
        if not original_name or original_name.startswith("."):
            continue
        original = folder / original_name
        if not original.exists():
            shutil.move(backup, original)


def _run_redownload(
    owner_id: int,
    kind: str,
    episode: int | None,
    job_key: str,
    addon_url: str | None = None,
    stream_title: str | None = None,
) -> None:
    from py_stremio.storage.catalog import record_job_run
    from py_stremio.storage.db import fetchall, fetchone

    started = datetime.now(timezone.utc).isoformat()
    status = "failed"
    detail = None
    backups: list[tuple[Path, Path]] = []
    root = settings.ROOT_FOLDER.resolve()
    with _job_lock:
        _active_jobs[job_key] = {
            "job": "redownload", "status": "running", "started_at": started,
            "owner_id": owner_id, "kind": kind, "episode": episode,
        }
    try:
        if kind == "season":
            row = fetchone("SELECT rel_path FROM seasons WHERE id=?", (owner_id,))
            if row is None:
                raise ValueError("Season not found")
            folder = (root / row["rel_path"]).resolve()
            targets = fetchall(
                "SELECT rel_path FROM files WHERE owner_kind='season' AND owner_id=? AND episode=? AND is_part=0",
                (owner_id, episode),
            )
        else:
            row = fetchone("SELECT rel_path FROM movies WHERE id=?", (owner_id,))
            if row is None:
                raise ValueError("Movie not found")
            folder = (root / row["rel_path"]).resolve()
            targets = fetchall(
                "SELECT rel_path FROM files WHERE owner_kind='movie' AND owner_id=? AND is_part=0",
                (owner_id,),
            )
        if not folder.is_relative_to(root):
            raise ValueError("Media path is outside the configured root")
        _restore_orphaned_redownload_backups(folder)
        for target in targets:
            original = (folder / target["rel_path"]).resolve()
            if original.parent != folder or not original.is_file():
                continue
            backup = folder / f"{original.name}.py-stremio-redownload-{uuid4().hex}.backup"
            shutil.move(original, backup)
            backups.append((original, backup))

        if kind == "season":
            from py_stremio.components.download.processing import process_season_folder

            result = process_season_folder(
                folder,
                max_workers=1,
                quiet_output=True,
                force_episode=episode,
                selected_addon=addon_url,
                selected_stream=stream_title,
            )
        else:
            from py_stremio.components.download.processing import process_movie_folder

            result = process_movie_folder(
                folder,
                force_redownload=True,
                selected_addon=addon_url,
                selected_stream=stream_title,
            )
        if result.get("downloaded", 0):
            status = "ok"
            for _original, backup in backups:
                backup.unlink(missing_ok=True)
        else:
            from py_stremio.components.errors.error_reporter import redact_url

            detail = redact_url(result.get("error") or "No replacement download completed; restored the previous file.")
            for original, backup in backups:
                if backup.exists():
                    shutil.move(backup, original)
        from py_stremio.services.ensure import EnsureFreshService

        EnsureFreshService().run(quiet=True)
    except Exception as exc:
        from py_stremio.components.errors import report_error, redact_url

        report_error(context="api_redownload", exception=exc)
        detail = redact_url(str(exc))
        for original, backup in backups:
            if backup.exists() and not original.exists():
                shutil.move(backup, original)
    finally:
        ended = datetime.now(timezone.utc).isoformat()
        try:
            record_job_run("redownload", status, started, ended, detail=detail)
        finally:
            with _job_lock:
                _active_jobs.pop(job_key, None)


@app.post("/api/episodes/{owner_id}/redownload", status_code=202)
def redownload_episode(
    owner_id: int,
    request: RedownloadRequest,
    background_tasks: BackgroundTasks,
    authorization: str | None = Header(default=None),
) -> dict:
    _authorize(authorization)
    from py_stremio.storage.db import fetchone

    if request.kind == "season" and request.episode is None:
        raise HTTPException(status_code=422, detail="A season episode number is required")
    if request.kind == "season":
        season = fetchone("SELECT episode_count, available_episodes FROM seasons WHERE id=?", (owner_id,))
        if season is None:
            raise HTTPException(status_code=404, detail="Season not found")
        known = set(_decode_json(season["available_episodes"], None) or range(1, int(season["episode_count"] or 0) + 1))
        if request.episode not in known:
            raise HTTPException(status_code=422, detail="Episode is outside this season")
    elif request.episode is not None:
        raise HTTPException(status_code=422, detail="Movies do not have episode numbers")
    elif fetchone("SELECT id FROM movies WHERE id=?", (owner_id,)) is None:
        raise HTTPException(status_code=404, detail="Movie not found")
    if request.addon_url:
        _check_selected_source(request.addon_url, request.kind, owner_id, request.episode)
    job_key = f"redownload:{request.kind}:{owner_id}:{request.episode or 0}"
    with _job_lock:
        if any(key in _active_jobs for key in ("download", "download-quick")) or any(key.startswith("redownload:") for key in _active_jobs):
            raise HTTPException(status_code=409, detail="A download job is already running")
        if job_key in _active_jobs:
            raise HTTPException(status_code=409, detail="This item is already being re-downloaded")
        _active_jobs[job_key] = {"job": "redownload", "status": "queued", "started_at": datetime.now(timezone.utc).isoformat()}
    background_tasks.add_task(_run_redownload, owner_id, request.kind, request.episode, job_key, request.addon_url, request.stream_title)
    return {"job": "redownload", "status": "queued", "owner_id": owner_id, "episode": request.episode}


@app.get("/api/addons")
def addons(authorization: str | None = Header(default=None)) -> dict:
    _authorize(authorization)
    from py_stremio.storage.db import fetchall

    from py_stremio.components.errors.error_reporter import redact_url

    items = []
    for row in fetchall("SELECT * FROM addons ORDER BY downloads_completed DESC, url"):
        item = dict(row)
        item["url"] = _display_addon_url(item["url"])
        item["last_error"] = redact_url(item["last_error"])
        items.append(item)
    return {"addons": items}


@app.delete("/api/addons/{addon_id:int}")
def remove_failed_addon(addon_id: int, authorization: str | None = Header(default=None)) -> dict:
    _authorize(authorization)
    from py_stremio.storage.db import fetchone
    from py_stremio.storage.catalog import disable_addon

    addon = fetchone("SELECT id, url, status FROM addons WHERE id=?", (addon_id,))
    if addon is None:
        raise HTTPException(status_code=404, detail="Addon not found")
    if addon["status"] != "failed":
        raise HTTPException(status_code=409, detail="Only failed addons can be removed")
    disable_addon(addon["url"])
    return {"id": addon_id, "status": "disabled"}


def _configure_url(url: str, manifest: dict) -> str | None:
    from urllib.parse import urlsplit
    from py_stremio.components.addons.stremio_directory import directory

    hints = manifest.get('behaviorHints') or {}
    if not url.startswith('https://') or not (hints.get('configurable') or hints.get('configurationRequired')):
        return None
    if url in directory():
        return url.removesuffix('/manifest.json') + '/configure'
    parts = urlsplit(url)
    for public_url, meta in directory().items():
        if meta['id'] == manifest['id'] and parts.netloc == urlsplit(public_url).netloc:
            return public_url.removesuffix('/manifest.json') + '/configure'
    return f'https://{parts.netloc}/configure'


@app.get("/api/addons/installed")
def installed_addons(authorization: str | None = Header(default=None)) -> dict:
    _authorize(authorization)
    from py_stremio.components.addons.factory import stremio_sources

    items = []
    for row in stremio_sources(include_available=True):
        url = row['transport_url']
        item = {key: row[key] for key in ('instance_id', 'official', 'managed', 'protected', 'removable',
                                          'enabled', 'installed', 'runtime_note', 'manifest')}
        item.update(category='stremio', source='stremio', url=url if row['public'] else _display_addon_url(url))
        item['configure_url'] = _configure_url(url, item['manifest'])
        items.append(item)
    return {"addons": items}


@app.post('/api/addons/refresh')
def refresh_addon_directory(authorization: str | None = Header(default=None)) -> dict:
    _authorize(authorization)
    import httpx
    from py_stremio.components.addons.stremio_directory import refresh_directory

    try:
        return {'count': refresh_directory()}
    except (OSError, ValueError, KeyError, TypeError, httpx.HTTPError):
        raise HTTPException(status_code=502, detail='Could not refresh the directory. Using the saved catalog.') from None


@app.put('/api/addons/installed/{instance_id}')
def set_addon_enabled(instance_id: str, request: StremioAddonEnabledRequest,
                      authorization: str | None = Header(default=None)) -> dict:
    _authorize(authorization)
    from py_stremio.components.addons.factory import stremio_sources
    from py_stremio.components.addons.management import set_enabled

    for row in stremio_sources():
        if row['instance_id'] == instance_id and row['installed'] and not row['official']:
            set_enabled(row['transport_url'], request.enabled)
            return {'instance_id': instance_id, 'enabled': request.enabled}
    raise HTTPException(status_code=404, detail='Installed add-on not found.')


@app.get("/api/addons/export")
def export_addon_collection(authorization: str | None = Header(default=None)) -> JSONResponse:
    _authorize(authorization)
    from py_stremio.components.addons.management import export_collection

    return JSONResponse(
        content=export_collection(),
        headers={
            "Cache-Control": "no-store",
            "Content-Disposition": 'attachment; filename="py-stremio-addons.json"',
        },
    )


@app.post("/api/addons/import")
def import_addon_collection(
    request: AddonCollectionDocument,
    authorization: str | None = Header(default=None),
) -> dict:
    _authorize(authorization)
    import json
    from py_stremio.components.addons.management import replace_collection

    document = request.model_dump()
    if len(json.dumps(document, separators=(",", ":"), ensure_ascii=False).encode("utf-8")) > 5 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="The addon collection exceeds the 5 MiB size limit.")
    try:
        result = replace_collection(document)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    except Exception:
        raise HTTPException(status_code=422, detail="The addon collection could not be applied safely.") from None
    return {"status": "replaced", **result}


@app.put("/api/addons/stremio/{addon_id}")
def set_stremio_addon_enabled(
    addon_id: str,
    request: StremioAddonEnabledRequest,
    authorization: str | None = Header(default=None),
) -> dict:
    _authorize(authorization)
    from py_stremio.components.addons.official_addons import set_official_addon_state

    try:
        state = set_official_addon_state(addon_id, enabled=request.enabled)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from None
    return {"instance_id": f"stremio:{addon_id}", **state}


@app.delete("/api/addons/stremio/{addon_id}")
def uninstall_stremio_addon(addon_id: str, authorization: str | None = Header(default=None)) -> dict:
    _authorize(authorization)
    from py_stremio.components.addons.official_addons import set_official_addon_state

    try:
        state = set_official_addon_state(addon_id, enabled=False, installed=False)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from None
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from None
    return {"instance_id": f"stremio:{addon_id}", **state}


@app.post("/api/addons/stremio/{addon_id}")
def install_stremio_addon(addon_id: str, authorization: str | None = Header(default=None)) -> dict:
    _authorize(authorization)
    from py_stremio.components.addons.official_addons import set_official_addon_state

    try:
        state = set_official_addon_state(addon_id, enabled=True, installed=True)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from None
    return {"instance_id": f"stremio:{addon_id}", **state}


@app.put("/api/addons/stremio/import/{provider_id}")
def set_imported_stremio_addon_enabled(
    provider_id: str,
    request: StremioAddonEnabledRequest,
    authorization: str | None = Header(default=None),
) -> dict:
    _authorize(authorization)
    from py_stremio.components.addons.base import UrlAddon
    from py_stremio.components.addons.factory import load_stremio_import_urls
    from py_stremio.components.addons.manager import _addon_url
    from py_stremio.storage.catalog import disable_addon, upsert_addon

    for source_url in load_stremio_import_urls():
        url = _addon_url(UrlAddon(source_url))
        if not hmac.compare_digest(_active_addon_id(url), provider_id):
            continue
        if request.enabled:
            upsert_addon(url, status="unknown")
        elif not disable_addon(url):
            upsert_addon(url, status="disabled", error="disabled in Stremio imports")
        return {"instance_id": f"stremio-import:{provider_id}", "enabled": request.enabled}
    raise HTTPException(status_code=404, detail="Imported Stremio add-on not found.")


@app.get("/api/addons/active/{provider_id}/private-url")
def reveal_active_addon_url(
    provider_id: str,
    response: Response,
    authorization: str | None = Header(default=None),
) -> dict:
    _authorize(authorization)
    from py_stremio.components.addons.factory import create_addon_manager
    from py_stremio.components.addons.manager import _addon_url

    for provider in create_addon_manager().addons:
        url = _addon_url(provider)
        if hmac.compare_digest(_active_addon_id(url), provider_id):
            response.headers["Cache-Control"] = "no-store"
            return {"url": url}
    raise HTTPException(status_code=404, detail="Active add-on not found.")


@app.get("/api/addons/installed/{instance_id}/private-url")
def reveal_installed_addon_url(
    instance_id: str,
    response: Response,
    authorization: str | None = Header(default=None),
) -> dict:
    _authorize(authorization)
    from py_stremio.components.addons.management import list_installed

    addon = next((item for item in list_installed() if item["instance_id"] == instance_id), None)
    if addon is None:
        raise HTTPException(status_code=404, detail="Installed add-on not found.")
    response.headers["Cache-Control"] = "no-store"
    return {"url": addon["transport_url"]}


@app.post("/api/addons/preview")
def preview_addon(request: AddonPreviewRequest, authorization: str | None = Header(default=None)) -> dict:
    _authorize(authorization)
    from py_stremio.components.addons.management import preview_manifest

    try:
        url, manifest = preview_manifest(request.url)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    except Exception:
        raise HTTPException(status_code=422, detail="The manifest could not be fetched safely.") from None
    preview_id = str(uuid4())
    _addon_previews[preview_id] = (time.monotonic() + 300, url, manifest)
    for key, value in tuple(_addon_previews.items()):
        if value[0] < time.monotonic():
            _addon_previews.pop(key, None)
    from py_stremio.components.addons.management import list_installed
    already_installed = any(item["transport_url"] == url for item in list_installed())
    from py_stremio.components.addons.stremio_directory import directory
    return {'preview_id': preview_id, 'url': url if url in directory() else _display_addon_url(url),
            'manifest': manifest, 'already_installed': already_installed, 'configure_url': _configure_url(url, manifest)}


@app.post("/api/addons/install")
def install_addon(request: AddonInstallRequest, authorization: str | None = Header(default=None)) -> dict:
    _authorize(authorization)
    preview = _addon_previews.pop(request.preview_id, None)
    if preview is None or preview[0] < time.monotonic():
        raise HTTPException(status_code=410, detail="This preview expired. Preview the manifest again.")
    _, url, manifest = preview
    if manifest["behaviorHints"]["configurationRequired"]:
        raise HTTPException(status_code=409, detail="Configure this add-on first, then paste its configured manifest link.")
    from py_stremio.components.addons.management import install
    descriptor = install(url, manifest, source="stremio")
    return {
        "instance_id": descriptor["instance_id"],
        "already_installed": descriptor["already_installed"],
        "manifest": descriptor["manifest"],
        "source": descriptor["source"],
        "url": _display_addon_url(url),
    }


@app.delete("/api/addons/installed/{instance_id}")
def uninstall_addon(instance_id: str, authorization: str | None = Header(default=None)) -> dict:
    _authorize(authorization)
    from py_stremio.components.addons.management import uninstall

    if not uninstall(instance_id):
        raise HTTPException(status_code=404, detail="Installed add-on not found.")
    return {"instance_id": instance_id, "status": "removed"}


@app.delete("/api/addons/active/{provider_id}")
def disable_active_addon(provider_id: str, authorization: str | None = Header(default=None)) -> dict:
    _authorize(authorization)
    from py_stremio.components.addons.factory import create_addon_manager
    from py_stremio.components.addons.manager import _addon_url
    from py_stremio.storage.catalog import disable_addon, upsert_addon

    for provider in create_addon_manager().addons:
        url = _addon_url(provider)
        if hmac.compare_digest(_active_addon_id(url), provider_id):
            if not disable_addon(url):
                upsert_addon(url, status="disabled")
            return {"instance_id": provider_id, "status": "disabled"}
    raise HTTPException(status_code=404, detail="Active provider not found.")


@app.get("/api/calendar")
def calendar(
    year: int = Query(ge=1900, le=2200),
    month: int = Query(ge=1, le=12),
    authorization: str | None = Header(default=None),
) -> dict:
    _authorize(authorization)
    from py_stremio.services.calendar import get_calendar_month

    data = get_calendar_month(year, month)
    for event in data["events"]:
        if event.get("poster_url"):
            event["poster_url"] = f"/api/artwork/series/{event['series_id']}?v={_ARTWORK_URL_VERSION}"
        if event.get("thumbnail_url"):
            event["image_url"] = f"/api/artwork/calendar/{event['id']}?variant=thumbnail&v={_ARTWORK_URL_VERSION}"
        elif event.get("poster_url"):
            event["image_url"] = f"/api/artwork/series/{event['series_id']}?v={_ARTWORK_URL_VERSION}"
        else:
            event["image_url"] = None
    if data["needs_refresh"]:
        _schedule_calendar_refresh()
    return data


@app.get("/api/spotlight")
def spotlight(
    days: int = Query(default=14, ge=1, le=90),
    authorization: str | None = Header(default=None),
) -> dict:
    _authorize(authorization)
    from py_stremio.services.calendar import get_calendar_month
    from py_stremio.storage.db import fetchall

    now = datetime.now(timezone.utc)
    cutoff = (now.date() - timedelta(days=days)).isoformat()
    today = now.date().isoformat()
    calendar_cache = get_calendar_month(now.year, now.month)
    if calendar_cache["needs_refresh"]:
        _schedule_calendar_refresh()

    recent_episodes = fetchall(
        """SELECT series.id AS series_id, series.title, series.poster_url, series.background_url,
                  calendar_episodes.id AS calendar_episode_id, calendar_episodes.season,
                  calendar_episodes.episode, calendar_episodes.title AS episode_title,
                  calendar_episodes.release_at, calendar_episodes.thumbnail_url
           FROM calendar_episodes JOIN series ON series.id=calendar_episodes.series_id
           WHERE substr(calendar_episodes.release_at, 1, 10)>=?
             AND substr(calendar_episodes.release_at, 1, 10)<=?
           ORDER BY calendar_episodes.release_at DESC""",
        (cutoff, today),
    )
    items = []
    seen_series: set[int] = set()
    for row in recent_episodes:
        if row["series_id"] in seen_series:
            continue
        seen_series.add(row["series_id"])
        items.append({
            "kind": "series",
            "id": row["series_id"],
            "series_id": row["series_id"],
            "title": row["title"],
            "poster_url": f"/api/artwork/series/{row['series_id']}?v={_ARTWORK_URL_VERSION}" if row["poster_url"] else None,
            "background_url": f"/api/artwork/series/{row['series_id']}?variant=background&v={_ARTWORK_URL_VERSION}" if row["background_url"] else None,
            "episode_image_url": f"/api/artwork/calendar/{row['calendar_episode_id']}?variant=thumbnail&v={_ARTWORK_URL_VERSION}" if row["thumbnail_url"] else None,
            "season": row["season"],
            "episode": row["episode"],
            "episode_title": row["episode_title"],
            "release_at": row["release_at"],
        })

    recent_movies = fetchall(
        """SELECT id, title, release_date, poster_url, background_url FROM movies
           WHERE release_date>=? AND release_date<=? ORDER BY release_date DESC, title""",
        (cutoff, today),
    )
    items.extend({
        "kind": "movie",
        "id": row["id"],
        "title": row["title"],
        "poster_url": f"/api/artwork/movie/{row['id']}?v={_ARTWORK_URL_VERSION}" if row["poster_url"] else None,
        "background_url": f"/api/artwork/movie/{row['id']}?variant=background&v={_ARTWORK_URL_VERSION}" if row["background_url"] else None,
        "release_at": row["release_date"],
    } for row in recent_movies)
    items.sort(key=lambda item: item["release_at"], reverse=True)
    return {"days": days, "items": items, "refreshed_at": calendar_cache["last_refreshed"]}


@app.get("/api/artwork/{kind}/{owner_id}", include_in_schema=False)
def artwork(
    kind: Literal["series", "season", "movie", "calendar"],
    owner_id: int,
    variant: Literal["poster", "background", "thumbnail"] = "poster",
) -> FileResponse:
    from py_stremio.api.artwork_cache import get_cached_artwork
    from py_stremio.storage.db import fetchone

    if kind == "series":
        field = "background_url" if variant == "background" else "poster_url"
        row = fetchone(f"SELECT {field} AS image_url, imdb_id FROM series WHERE id=?", (owner_id,))
    elif kind == "season":
        row = fetchone(
            """SELECT COALESCE(seasons.poster_url, series.poster_url) AS image_url, series.imdb_id
               FROM seasons JOIN series ON series.id=seasons.series_id WHERE seasons.id=?""",
            (owner_id,),
        )
    elif kind == "movie":
        field = "background_url" if variant == "background" else "poster_url"
        row = fetchone(f"SELECT {field} AS image_url, imdb_id FROM movies WHERE id=?", (owner_id,))
    else:
        field = "thumbnail_url" if variant == "thumbnail" else "NULL"
        row = fetchone(f"SELECT {field} AS image_url FROM calendar_episodes WHERE id=?", (owner_id,))
    image_url = row["image_url"] if row else None
    image_urls = [image_url] if image_url else []
    if kind in {"series", "season", "movie"} and variant == "poster" and row and row["imdb_id"]:
        imdb_poster_url = f"https://images.metahub.space/poster/medium/{row['imdb_id']}/img"
        if imdb_poster_url not in image_urls:
            image_urls.append(imdb_poster_url)
    if not image_urls:
        raise HTTPException(status_code=404, detail="Artwork is not available")
    cached = None
    artwork_error = None
    for candidate_url in image_urls:
        try:
            cached = get_cached_artwork(candidate_url)
            break
        except Exception as exc:
            artwork_error = exc
    if cached is None:
        from py_stremio.components.errors import report_error

        report_error(context="load_artwork", exception=artwork_error, url=image_urls[-1])
        raise HTTPException(status_code=502, detail="Artwork could not be loaded") from artwork_error
    return FileResponse(cached.path, media_type=cached.media_type, headers={"Cache-Control": "public, max-age=86400"})


@app.get("/api/settings")
def get_settings(authorization: str | None = Header(default=None)) -> dict:
    _authorize(authorization)
    from py_stremio.services.preferences import get_preferences

    return get_preferences()


@app.post('/api/settings/real-debrid/compare')
def compare_real_debrid_key(request: RealDebridComparison, authorization: str | None = Header(default=None)) -> dict:
    _authorize(authorization)
    from py_stremio.components.configs.app_settings import settings

    active = settings.REAL_DEBRID_API_KEY
    if not active:
        raise HTTPException(status_code=409, detail='No Real-Debrid key is configured.')
    return {'matches': hmac.compare_digest(active.encode(), request.key.get_secret_value().encode())}


@app.put("/api/settings")
def update_settings(
    request: SettingsUpdate,
    authorization: str | None = Header(default=None),
) -> dict:
    _authorize(authorization)
    from py_stremio.services.preferences import save_preferences, save_service_secrets

    payload = request.model_dump(exclude_none=True)
    secret_names = {
        "real_debrid_api_key": "real_debrid",
        "premiumize_api_key": "premiumize",
        "alldebrid_api_key": "alldebrid",
        "hdhub_debrid_key": "hdhub",
        "torrent_proxy_url": "torrent_proxy",
    }
    secrets = {}
    for field_name, preference_name in secret_names.items():
        secret = payload.pop(field_name, None)
        if secret is not None:
            secrets[preference_name] = secret.get_secret_value()
    clear_secrets = payload.pop("clear_secrets", [])
    preferences = save_preferences(payload)
    if secrets or clear_secrets:
        preferences = save_service_secrets(secrets, clear_secrets)
    return preferences


@app.get("/api/controls")
def get_controls(authorization: str | None = Header(default=None)) -> dict | None:
    _authorize(authorization)
    from py_stremio.services.session_controls import apply_session_controls

    current = apply_session_controls()
    if current is None:
        return None
    return current


@app.post("/api/controls")
def update_controls(
    controls: ControlRequest,
    authorization: str | None = Header(default=None),
) -> dict:
    _authorize(authorization)
    from py_stremio.services.session_controls import apply_session_controls

    current = apply_session_controls(
        workers=controls.threads,
        speed_percent=controls.speed_percent,
        allow_4k=controls.allow_4k,
    )
    if current is None:
        raise HTTPException(status_code=409, detail="No download session is active")
    return current


def _publish_job_output(name: str, message: str, item: dict | None = None) -> None:
    status = "failed" if message.startswith("✗") else (
        "running" if message.startswith(("Starting", "Scanning", "Checking", "Refreshing", "Found")) else "complete"
    )
    line: dict[str, Any] = {
        "message": message,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "status": status,
    }
    if item:
        line["item"] = item
    with _job_lock:
        job = _active_jobs.get(name)
        if job is not None:
            job.setdefault("output", []).append(line)
    progress_hub.publish({"type": "job_output", "job": name, **line})


def _job_stop_requested(name: str) -> bool:
    with _job_lock:
        return bool(_active_jobs.get(name, {}).get("stop_requested"))


def _publish_download_report(name: str, report) -> None:
    downloaded = int(getattr(report, "total_downloaded", 0) or 0)
    failed = int(getattr(report, "total_failed", 0) or 0)
    skipped = int(getattr(report, "skipped_folders", 0) or 0)
    with _job_lock:
        job = _active_jobs.get(name)
        if job is not None:
            job["download_report_published"] = True
    _publish_job_output(name, f"Download report: {downloaded} downloaded · {failed} failed · {skipped} skipped")
    for entry in getattr(report, "folders", []):
        folder_path = Path(str(entry.get("path") or ""))
        label = f"{folder_path.parent.name} {folder_path.name}" if entry.get("type") == "series" else folder_path.name
        if entry.get("skipped"):
            _publish_job_output(name, f"↷ Skipped: {label} · {entry.get('reason') or 'no reason provided'}")
            continue
        for filename in entry.get("downloaded", []):
            _publish_job_output(name, f"✓ Downloaded: {label} · {filename}")
        failures = entry.get("failed_reasons") or entry.get("failed") or []
        for failure in failures:
            _publish_job_output(name, f"✗ Failed: {label} · {failure}")
        if entry.get("failed_count") and not failures:
            _publish_job_output(name, f"✗ Failed: {label} · {entry['failed_count']} item(s)")


def _store_download_progress(name: str, event: dict) -> None:
    title = str(event.get("title") or "Download")
    season = event.get("season")
    episode = event.get("episode")
    key = (title, season, episode)
    with _job_lock:
        job = _active_jobs.get(name)
        if job is not None:
            job.setdefault("progress", {})[key] = {
                **event,
                "updated_at": datetime.now(timezone.utc).isoformat(),
            }


def _run_job(name: str, library_item: dict | None = None) -> None:
    from py_stremio.storage.catalog import record_job_run

    started = datetime.now(timezone.utc).isoformat()
    with _job_lock:
        job = _active_jobs.setdefault(name, {"job": name, "output": []})
        job.update({"job": name, "status": "stopping" if job.get("stop_requested") else "running", "started_at": started})
        job.setdefault("progress", {})
    status = "ok"
    detail = None
    try:
        from py_stremio.app import AppService

        service = AppService()
        _publish_job_output(name, f"Starting {name.replace('-', ' ')} job")
        if name == "configs":
            _publish_job_output(name, "Scanning folders and checking for new seasons")
            folders = service.scanner.run(progress_callback=lambda message: _publish_job_output(name, message))
            _publish_job_output(name, f"Found {len(folders)} managed folder(s); refreshing metadata")
            updated = service.metadata.run(
                folders=folders,
                quiet=True,
                progress_callback=lambda message: _publish_job_output(name, message),
                item_callback=lambda item: _publish_job_output(
                    name,
                    f"{item['status']}: {item['title']} {item['season']}",
                    item=item,
                ),
            )
            service.scanner.sync_catalog(
                folders,
                progress_callback=lambda message: _publish_job_output(name, message),
            )
            _publish_job_output(name, f"Library update complete ({updated} metadata record(s) updated)")
        elif name == "download":
            _publish_job_output(name, "Refreshing release schedules and checking overdue episodes")
            result = service.run_calendar_downloads(
                quiet=True,
                force_refresh=True,
                progress_callback=lambda event: _publish_job_output(
                    name,
                    f"S{event['season']:02d}E{event['episode']:02d}: {event['type'].removeprefix('calendar_episode_')}",
                    item=event,
                ),
            )
            if "legacy_report" in result:
                _publish_download_report(name, result["legacy_report"])
            else:
                _publish_job_output(
                    name,
                    "Calendar download summary: "
                    f"{result['refreshed']} series refreshed · {result['refresh_failed']} refresh failures · "
                    f"{result['evaluated']} candidates · {result['admitted']} admitted · "
                    f"{result['already_active']} already active · {result['completed']} completed · "
                    f"{result['failed']} retryable failures · {result['already_present']} already present · "
                    f"{result['needs_review']} needs review",
                )
        elif name == "download-quick":
            _publish_job_output(name, "Preparing the requested download")
            from py_stremio.components.reports.output_writer import suppress_all_output

            folders = None
            if library_item is None:
                folders = service.scanner.scan_only()
                _publish_job_output(name, f"Found {len(folders)} managed folder(s) to check for downloads")
            if library_item is not None:
                from py_stremio.storage.db import fetchone
                from py_stremio.components.library.library_scanner import FolderType, ScannedFolder

                kind = library_item["kind"]
                table = "seasons" if kind == "season" else "movies"
                season_column = ", season" if kind == "season" else ""
                row = fetchone(f"SELECT rel_path, enabled{season_column} FROM {table} WHERE id=?", (library_item["id"],))
                if row is None:
                    raise ValueError("Library item no longer exists")
                if not row["enabled"]:
                    raise ValueError("This library item is disabled")
                root = settings.ROOT_FOLDER.resolve()
                folder_path = (root / row["rel_path"]).resolve()
                if not folder_path.is_relative_to(root):
                    raise ValueError("Library folder is outside the configured media root")
                if not folder_path.is_dir():
                    raise ValueError("Library folder is missing from disk")
                folder_type = FolderType.SERIES if kind == "season" else FolderType.MOVIES
                folders = [ScannedFolder(
                    path=folder_path,
                    folder_type=folder_type,
                    parent_folder=folder_path.parent,
                    season_number=int(row["season"]) if kind == "season" else None,
                )]
                _publish_job_output(name, f"Downloading selected {kind} only: {folder_path.name}")

            with suppress_all_output():
                report = service.downloader.run(
                    folders=folders,
                    quiet=True,
                    max_workers=settings.DOWNLOAD_THREADS,
                    progress_callback=lambda event: _store_download_progress(name, event),
                    terminal_output=False,
                    clear_shutdown_flag=False,
                    catalog_progress_callback=lambda message: _publish_job_output(name, message),
                    selected_addon=(library_item or {}).get("addon_url"),
                    selected_episode=(library_item or {}).get("episode"),
                    selected_stream=(library_item or {}).get("stream_title"),
                )
            _publish_download_report(name, report)
        elif name == "validate-addons":
            from py_stremio.components.addons.addon_validator import validate_active_addons, validate_and_update

            from py_stremio.components.addons.paths import custom_addons_path
            if custom_addons_path().is_file():
                validate_and_update(track_status=True)
            working, failed = validate_active_addons(
                on_progress=lambda addon_name, done, total, is_working: _publish_job_output(
                    name,
                    f"{done}/{total}: {addon_name} {'responding' if is_working else 'removed as unavailable'}",
                )
            )
            _publish_job_output(name, f"Validation complete: {working} active add-on(s) responding; {failed} removed.")
        elif name == "calendar-refresh":
            from py_stremio.services.calendar import refresh_calendar

            result = refresh_calendar(force=True)
            if result["failed"]:
                status = "failed"
                detail = f"Calendar refreshed for {result['updated']} series; {result['failed']} failed."
        else:
            from py_stremio.components.collect import discover_new_addons

            discover_new_addons()
    except Exception as exc:
        status = "failed"
        from py_stremio.components.errors import report_error, redact_url

        report_error(context=f"api_job({name})", exception=exc)
        detail = redact_url(str(exc))
        _publish_job_output(name, f"✗ Job failed: {detail}")
    finally:
        if _job_stop_requested(name) and status == "ok":
            status = "interrupted"
        if status == "interrupted":
            with _job_lock:
                has_report = bool(_active_jobs.get(name, {}).get("download_report_published"))
            if name in ("download", "download-quick") and not has_report:
                _publish_download_report(name, None)
            _publish_job_output(name, "Download stopped. You can now edit the library.")
        if status == "ok":
            _publish_job_output(name, "✓ Job completed")
        ended = datetime.now(timezone.utc).isoformat()
        try:
            record_job_run(name, status, started, ended, detail=detail)
        finally:
            with _job_lock:
                output = _active_jobs.get(name, {}).get("output", [])
                _completed_job_output[(name, started)] = list(output)
                if len(_completed_job_output) > 50:
                    oldest = next(iter(_completed_job_output))
                    _completed_job_output.pop(oldest, None)
                _active_jobs.pop(name, None)


def _schedule_calendar_refresh() -> None:
    with _job_lock:
        if "calendar-refresh" in _active_jobs:
            return
        _active_jobs["calendar-refresh"] = {
            "job": "calendar-refresh",
            "status": "queued",
            "started_at": datetime.now(timezone.utc).isoformat(),
        }
    threading.Thread(target=_run_job, args=("calendar-refresh",), name="py-stremio-calendar", daemon=True).start()


def _queue_library_download(background_tasks: BackgroundTasks, item_data: dict) -> dict:
    with _job_lock:
        redownload_active = any(key.startswith("redownload:") for key in _active_jobs)
        download_active = any(key in _active_jobs for key in ("download", "download-quick"))
        if "download-quick" in _active_jobs or redownload_active or download_active:
            raise HTTPException(status_code=409, detail="A download job is already running")
        from py_stremio.utils.cancellation import clear_shutdown

        clear_shutdown()
        _active_jobs["download-quick"] = {
            "job": "download-quick",
            "status": "queued",
            "started_at": datetime.now(timezone.utc).isoformat(),
            "output": [],
            "progress": {},
            "library_item": item_data,
        }
    background_tasks.add_task(_run_job, "download-quick", item_data)
    return {"job": "download-quick", "status": "queued", "library_item": item_data}


def _reject_upcoming_episode(series_id: int, season: int, episode: int) -> None:
    from py_stremio.storage.db import fetchone

    scheduled = fetchone(
        "SELECT release_at FROM calendar_episodes WHERE series_id=? AND season=? AND episode=?",
        (series_id, season, episode),
    )
    if scheduled is None:
        season_schedule = fetchone(
            "SELECT 1 FROM calendar_episodes WHERE series_id=? AND season=? LIMIT 1",
            (series_id, season),
        )
        if season_schedule:
            raise HTTPException(status_code=409, detail="This episode is not in the current release schedule")
        return
    try:
        release_at = datetime.fromisoformat(scheduled["release_at"].replace("Z", "+00:00"))
    except (AttributeError, TypeError, ValueError):
        raise HTTPException(status_code=409, detail="This episode has an invalid scheduled release date") from None
    if release_at.tzinfo is None:
        release_at = release_at.replace(tzinfo=timezone.utc)
    if release_at > datetime.now(timezone.utc):
        raise HTTPException(status_code=409, detail="This episode has not been released yet")


def _check_selected_source(source: str, kind: str, item_id: int, episode: int | None) -> None:
    from py_stremio.components.addons.factory import create_addon_manager
    from py_stremio.components.addons.manager import _addon_url, video_providers
    from py_stremio.components.stremio.stremio_ids import build_stremio_id
    from py_stremio.storage.db import fetchone

    if kind == 'season':
        row = fetchone('SELECT series.title, series.imdb_id, seasons.season FROM seasons '
                       'JOIN series ON series.id=seasons.series_id WHERE seasons.id=?', (item_id,))
    else:
        row = fetchone('SELECT title, imdb_id, NULL AS season FROM movies WHERE id=?', (item_id,))
    if not row:
        raise HTTPException(status_code=404, detail='Library item not found')
    video_id = build_stremio_id(row['imdb_id'], row['title'], row['season'], episode)
    providers = video_providers(create_addon_manager().addons, 'series' if kind == 'season' else 'movie', video_id)
    if not any(_addon_url(provider) == source for provider in providers):
        raise HTTPException(status_code=400, detail='This source is no longer enabled for this title. Refresh the sources.')


@app.post("/api/library/{kind}/{item_id}/download", status_code=202)
def start_library_item_download(
    kind: Literal["season", "movie"],
    item_id: int,
    background_tasks: BackgroundTasks,
    request: LibraryDownloadRequest | None = None,
    authorization: str | None = Header(default=None),
) -> dict:
    _authorize(authorization)
    from py_stremio.storage.db import fetchone

    table = "seasons" if kind == "season" else "movies"
    season_column = ", season, series_id" if kind == "season" else ""
    row = fetchone(f"SELECT id, enabled{season_column} FROM {table} WHERE id=?", (item_id,))
    if row is None:
        raise HTTPException(status_code=404, detail="Library item not found")
    if not row["enabled"]:
        raise HTTPException(status_code=409, detail="This library item is disabled")
    addon_url = request.addon_url if request else None
    if addon_url:
        _check_selected_source(addon_url, kind, item_id, request.episode)
    if request and request.episode is not None and kind != "season":
        raise HTTPException(status_code=400, detail="Episode selection only applies to seasons")
    if request and request.episode is not None:
        _reject_upcoming_episode(row["series_id"], row["season"], request.episode)
    return _queue_library_download(background_tasks, {
        "kind": kind,
        "id": item_id,
        "addon_url": addon_url,
        "episode": request.episode if request else None,
        "stream_title": request.stream_title if request else None,
    })


@app.get("/api/library/{kind}/{item_id}/sources/stream")
def library_item_sources_stream(
    kind: Literal["season", "movie"],
    item_id: int,
    episode: int | None = Query(default=None, ge=1),
    authorization: str | None = Header(default=None),
) -> StreamingResponse:
    _authorize(authorization)
    from py_stremio.storage.db import fetchone
    from py_stremio.components.addons.factory import create_addon_manager
    from py_stremio.components.addons.manager import _addon_url, video_providers
    from py_stremio.components.stremio.stremio_ids import build_stremio_id

    if kind == "season":
        row = fetchone(
            "SELECT series.id AS series_id, series.title AS title, series.imdb_id AS imdb_id, seasons.season AS season FROM seasons JOIN series ON series.id=seasons.series_id WHERE seasons.id=?",
            (item_id,),
        )
        if row is None:
            raise HTTPException(status_code=404, detail="Library item not found")
        if episode is None:
            raise HTTPException(status_code=400, detail="An episode number is required for a season source search")
        _reject_upcoming_episode(row["series_id"], row["season"], episode)
        kind_name = "series"
        stremio_id = build_stremio_id(row["imdb_id"], row["title"], row["season"], episode)
    else:
        row = fetchone("SELECT title, imdb_id FROM movies WHERE id=?", (item_id,))
        if row is None:
            raise HTTPException(status_code=404, detail="Library item not found")
        kind_name = "movie"
        stremio_id = build_stremio_id(row["imdb_id"], row["title"], None, None)

    manager = create_addon_manager()
    manager.addons = video_providers(manager.addons, kind_name, stremio_id)
    names = {_addon_url(addon): addon.name for addon in manager.addons}
    urls = {_addon_url(addon): addon for addon in manager.addons}
    search_id = str(uuid4())

    def events():
        messages: queue.Queue[dict | None] = queue.Queue()
        messages.put({
            "type": "search_started",
            "request_id": search_id,
            "total": len(manager.addons),
            "providers": [
                {"addon_url": addon_url, "name": addon.name}
                for addon_url, addon in urls.items()
            ],
        })

        def search():
            try:
                def provider_result(addon, streams, done, total, status):
                    addon_url = _addon_url(addon)
                    messages.put({
                        "type": "provider_result",
                        "request_id": search_id,
                        "addon_url": addon_url,
                        "name": names.get(addon_url, addon.name),
                        "status": status,
                        "done": done,
                        "total": total,
                        "streams": [{
                            "name": stream.name,
                            "title": stream.title or stream.filename or "Stream",
                            "quality": stream.name or "Source stream",
                            "seeders": stream.seeders,
                            "audio_tracks": stream.audio_tracks or [],
                            "subtitle_tracks": stream.subtitle_tracks or [],
                        } for stream in streams],
                    })

                manager.search_all_addons_incremental(kind_name, stremio_id, provider_result)
            except Exception as exc:
                from py_stremio.components.errors import report_error

                report_error(context="library_source_search", exception=exc, url=f"{kind_name}/{stremio_id}")
                messages.put({"type": "search_error", "request_id": search_id, "message": "Source search failed."})
            finally:
                messages.put({"type": "search_complete", "request_id": search_id})
                messages.put(None)

        worker = threading.Thread(target=search, name=f"source-search-{search_id[:8]}", daemon=True)
        worker.start()
        while True:
            message = messages.get()
            if message is None:
                break
            yield f"data: {json.dumps(message, separators=(',', ':'))}\n\n"

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.get("/api/library/{kind}/{item_id}/sources")
def library_item_sources(
    kind: Literal["season", "movie"],
    item_id: int,
    episode: int | None = Query(default=None, ge=1),
    authorization: str | None = Header(default=None),
) -> dict:
    _authorize(authorization)
    from py_stremio.storage.db import fetchone
    from py_stremio.components.addons.factory import create_addon_manager
    from py_stremio.components.addons.manager import _addon_url
    from py_stremio.components.stremio.stremio_ids import build_stremio_id

    if kind == "season":
        row = fetchone(
            "SELECT series.id AS series_id, series.title AS title, series.imdb_id AS imdb_id, seasons.season AS season FROM seasons JOIN series ON series.id=seasons.series_id WHERE seasons.id=?",
            (item_id,),
        )
        if row is None:
            raise HTTPException(status_code=404, detail="Library item not found")
        if episode is None:
            raise HTTPException(status_code=400, detail="An episode number is required for a season source search")
        _reject_upcoming_episode(row['series_id'], row['season'], episode)
        kind_name = "series"
        stremio_id = build_stremio_id(row["imdb_id"], row["title"], row["season"], episode)
    else:
        row = fetchone("SELECT title, imdb_id FROM movies WHERE id=?", (item_id,))
        if row is None:
            raise HTTPException(status_code=404, detail="Library item not found")
        kind_name = "movie"
        stremio_id = build_stremio_id(row["imdb_id"], row["title"], None, None)

    manager = create_addon_manager()
    names = {_addon_url(addon): addon.name for addon in manager.addons}
    streams, _ = manager.search_all_addons_and_collect_working(kind_name, stremio_id)
    grouped: dict[str, list] = {}
    for stream in streams:
        if stream.addon_url:
            grouped.setdefault(stream.addon_url, []).append(stream)
    sources = []
    for addon_url, addon_streams in grouped.items():
        sources.append({
            "addon_url": addon_url,
            "name": names.get(addon_url, addon_streams[0].addon_name or "Addon"),
            "streams": [{
                "name": stream.name,
                "title": stream.title or stream.filename or "Stream",
                "quality": stream.name or "Source stream",
                "seeders": stream.seeders,
                "audio_tracks": stream.audio_tracks or [],
                "subtitle_tracks": stream.subtitle_tracks or [],
            } for stream in addon_streams],
        })
    return {"sources": sources}


@app.post("/api/jobs/{name}", status_code=202)
def start_job(
    name: str,
    background_tasks: BackgroundTasks,
    authorization: str | None = Header(default=None),
) -> dict:
    _authorize(authorization)
    if name not in _ALLOWED_JOBS:
        raise HTTPException(status_code=404, detail="Unknown job")
    if name == "download-quick":
        from py_stremio.storage.db import fetchone, get_db_path, init_db

        if get_db_path().is_file():
            init_db()
            tracked_items = fetchone(
                "SELECT (SELECT COUNT(*) FROM seasons) + (SELECT COUNT(*) FROM movies) AS count"
            )
            if tracked_items and tracked_items["count"] and not _is_directory_available(settings.ROOT_FOLDER):
                raise HTTPException(
                    status_code=409,
                    detail=(
                        f"Media root is unavailable: {settings.ROOT_FOLDER}. "
                        "Reconnect or remount the media drive before downloading."
                    ),
                )
    with _job_lock:
        redownload_active = any(key.startswith("redownload:") for key in _active_jobs)
        download_active = any(key in _active_jobs for key in ("download", "download-quick"))
        if name in _active_jobs or (name in ("download", "download-quick") and (redownload_active or download_active)):
            raise HTTPException(status_code=409, detail="Job is already running")
        if name in ("download", "download-quick"):
            from py_stremio.utils.cancellation import clear_shutdown

            clear_shutdown()
        _active_jobs[name] = {
            "job": name,
            "status": "queued",
            "started_at": datetime.now(timezone.utc).isoformat(),
            "output": [],
            "progress": {},
        }
    background_tasks.add_task(_run_job, name)
    return {"job": name, "status": "queued"}


@app.post("/api/jobs/{name}/stop", status_code=202)
def stop_job(name: str, authorization: str | None = Header(default=None)) -> dict:
    _authorize(authorization)
    if name not in ("download", "download-quick"):
        raise HTTPException(status_code=404, detail="This job cannot be stopped here")
    with _job_lock:
        job_name = name
        job = _active_jobs.get(job_name)
        if job is None and name == "download":
            job_name = "download-quick"
            job = _active_jobs.get(job_name)
        if job is None:
            raise HTTPException(status_code=409, detail="No download job is active")
        if job.get("stop_requested"):
            return {"job": job_name, "status": "stopping"}
        job["stop_requested"] = True
        job["status"] = "stopping"
    from py_stremio.utils.cancellation import request_shutdown

    request_shutdown()
    _publish_job_output(job_name, "Stop requested; finishing active download cleanup")
    return {"job": job_name, "status": "stopping"}


@app.websocket("/api/progress")
async def progress(websocket: WebSocket) -> None:
    token = os.environ.get("PY_STREMIO_API_TOKEN")
    if token and not hmac.compare_digest(websocket.query_params.get("token", ""), token):
        await websocket.close(code=4401)
        return
    await websocket.accept()
    async for queue in progress_hub.subscribe():
        try:
            while True:
                event = await asyncio.wait_for(queue.get(), timeout=20)
                await websocket.send_json(event)
        except asyncio.TimeoutError:
            try:
                await websocket.send_json({"type": "keepalive"})
            except WebSocketDisconnect:
                return
        except WebSocketDisconnect:
            return


@app.get("/", include_in_schema=False)
def dashboard() -> FileResponse:
    index = Path(__file__).resolve().parent / "static" / "index.html"
    if not index.exists():
        raise HTTPException(status_code=404, detail="Dashboard assets are not built. Run npm run build in ui/react.")
    return FileResponse(index)


@app.get("/libray", include_in_schema=False)
@app.get("/library", include_in_schema=False)
@app.get("/series", include_in_schema=False)
@app.get("/films", include_in_schema=False)
@app.get("/movies", include_in_schema=False)
@app.get("/settings", include_in_schema=False)
@app.get("/download", include_in_schema=False)
@app.get("/addons", include_in_schema=False)
@app.get("/news", include_in_schema=False)
def library_dashboard() -> FileResponse:
    return dashboard()


assets = Path(__file__).resolve().parent / "static" / "assets"
if assets.exists():
    app.mount("/assets", StaticFiles(directory=assets), name="assets")
