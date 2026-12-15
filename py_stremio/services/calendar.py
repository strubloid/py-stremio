"""Release schedule synchronization and calendar-driven episode queueing."""
from __future__ import annotations

import json
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from typing import Any, cast
from uuid import uuid4

from py_stremio.components.stremio.stremio_metadata import get_series_calendar_episodes
from py_stremio.storage.db import fetchall, fetchone, init_db, transaction


CALENDAR_REFRESH_HOURS = 12
CALENDAR_RELEASE_GRACE_HOURS = 24
CALENDAR_CLAIM_LEASE_MINUTES = 180
_refresh_locks_guard = threading.Lock()
_refresh_locks: dict[int, threading.Lock] = {}


def _refresh_lock(series_id: int) -> threading.Lock:
    with _refresh_locks_guard:
        return _refresh_locks.setdefault(series_id, threading.Lock())


def _parse_release(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("Release timestamp must include a timezone")
    return parsed.astimezone(timezone.utc)


def _validated_episodes(episodes: object) -> list[dict]:
    if not isinstance(episodes, list):
        raise ValueError("Calendar response did not contain an episode list")
    normalized: dict[tuple[int, int], dict] = {}
    for episode in episodes:
        if not isinstance(episode, dict):
            continue
        season = int(episode.get("season") or 0)
        number = int(episode.get("episode") or 0)
        if season < 0 or number < 0 or not episode.get("release_at"):
            continue
        try:
            released = _parse_release(str(episode["release_at"]))
        except (TypeError, ValueError):
            continue
        identity = (season, number)
        normalized_episode = {
            "season": season,
            "episode": number,
            "title": episode.get("title"),
            "overview": episode.get("overview"),
            "release_at": released.isoformat(),
            "thumbnail_url": episode.get("thumbnail_url"),
        }
        previous = normalized.get(identity)
        if previous and previous["release_at"] != normalized_episode["release_at"]:
            raise ValueError("Calendar response contains conflicting release dates for one episode")
        normalized[identity] = normalized_episode
    return list(normalized.values())


def _is_stale(sync, now: datetime, force: bool) -> bool:
    if force or not sync or not sync["refreshed_at"]:
        return True
    try:
        refreshed = datetime.fromisoformat(sync["refreshed_at"].replace("Z", "+00:00"))
        if refreshed.tzinfo is None:
            refreshed = refreshed.replace(tzinfo=timezone.utc)
        return refreshed <= now - timedelta(hours=CALENDAR_REFRESH_HOURS)
    except (AttributeError, TypeError, ValueError):
        return True


def refresh_series_calendar(series_id: int, imdb_id: str, force: bool = False) -> bool:
    """Refresh one series without deleting known schedule history on omission/failure."""
    init_db()
    with _refresh_lock(series_id):
        now = datetime.now(timezone.utc)
        sync = fetchone("SELECT * FROM calendar_sync WHERE series_id=?", (series_id,))
        if not _is_stale(sync, now, force):
            return False
        attempted_at = datetime.now(timezone.utc).isoformat()
        try:
            response = get_series_calendar_episodes(imdb_id)
            if response is None:
                raise ValueError("Calendar provider request failed")
            episodes = _validated_episodes(response)
            if response and not episodes:
                raise ValueError("Calendar provider returned no valid dated episodes")
        except Exception as exc:
            with transaction() as conn:
                conn.execute(
                    """INSERT INTO calendar_sync(series_id, refreshed_at, attempted_at, last_error, coverage)
                       VALUES (?, COALESCE((SELECT refreshed_at FROM calendar_sync WHERE series_id=?), ''), ?, ?, 'stale')
                       ON CONFLICT(series_id) DO UPDATE SET attempted_at=excluded.attempted_at,
                       last_error=excluded.last_error, coverage='stale'""",
                    (series_id, series_id, attempted_at, type(exc).__name__),
                )
            return False

        refreshed_at = datetime.now(timezone.utc).isoformat()
        with transaction() as conn:
            conn.executemany(
                """INSERT INTO calendar_episodes
                   (series_id, season, episode, title, overview, release_at, thumbnail_url)
                   VALUES (?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(series_id, season, episode) DO UPDATE SET
                   title=excluded.title, overview=excluded.overview,
                   release_at=excluded.release_at, thumbnail_url=excluded.thumbnail_url""",
                [(
                    series_id, item["season"], item["episode"], item["title"], item["overview"],
                    item["release_at"], item["thumbnail_url"],
                ) for item in episodes],
            )
            conn.execute(
                """INSERT INTO calendar_sync(series_id, refreshed_at, attempted_at, last_error, coverage)
                   VALUES (?, ?, ?, NULL, 'complete') ON CONFLICT(series_id) DO UPDATE SET
                   refreshed_at=excluded.refreshed_at, attempted_at=excluded.attempted_at,
                   last_error=NULL, coverage='complete'""",
                (series_id, refreshed_at, attempted_at),
            )
        return True


def refresh_calendar(force: bool = False) -> dict[str, int]:
    """Refresh stale tracked series with bounded upstream concurrency."""
    init_db()
    now = datetime.now(timezone.utc)
    series = fetchall("SELECT id, imdb_id FROM series WHERE imdb_id IS NOT NULL ORDER BY id")
    stale = [item for item in series if _is_stale(
        fetchone("SELECT refreshed_at FROM calendar_sync WHERE series_id=?", (item["id"],)), now, force
    )]
    if not stale:
        return {"checked": 0, "updated": 0, "failed": 0}
    with ThreadPoolExecutor(max_workers=min(8, len(stale))) as executor:
        updated = list(executor.map(
            lambda item: refresh_series_calendar(item["id"], item["imdb_id"], force=True), stale
        ))
    count_updated = sum(updated)
    return {"checked": len(stale), "updated": count_updated, "failed": len(stale) - count_updated}


def _season_folder(series_rel_path: str, season: int, configured_rel_path: str) -> str:
    return configured_rel_path or f"{series_rel_path}/s{season:02d}"


def _retry_delay_minutes(attempt_count: int) -> int:
    return min(15 * (2 ** max(0, attempt_count - 1)), 24 * 60)


def _sanitize_error(message: object) -> str:
    from py_stremio.components.errors.error_reporter import redact_url

    return redact_url(str(message))[:500]


def update_calendar_downloads(
    *,
    force_refresh: bool = True,
    grace_hours: float | None = None,
    max_items: int = 100,
    progress_callback=None,
) -> dict[str, int]:
    """Refresh schedules and process a bounded backlog through the existing episode downloader."""
    from py_stremio.components.configs.app_settings import settings
    from py_stremio.components.download.processing import process_season_folder
    from py_stremio.components.library.library_scanner import FolderType, ScannedFolder
    from py_stremio.services.library_catalog import sync_catalog_from_folders
    from py_stremio.components.download.stream_download import _validate_video_structure
    from py_stremio.utils.cancellation import shutdown_requested

    refresh = refresh_calendar(force=force_refresh)
    if grace_hours is None:
        grace_hours = settings.CALENDAR_RELEASE_GRACE_HOURS
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(hours=max(0.0, grace_hours))
    root = settings.ROOT_FOLDER.resolve()
    downloaded_states = fetchall(
        """SELECT series_id, season, episode, file_rel_path FROM episode_download_state
           WHERE status='downloaded' AND file_rel_path IS NOT NULL"""
    )
    for state in downloaded_states:
        candidate = (root / state["file_rel_path"]).resolve()
        if not candidate.is_relative_to(root):
            continue
        try:
            if not candidate.parent.is_dir() or not os.access(candidate.parent, os.R_OK):
                continue
            valid = candidate.is_file() and candidate.stat().st_size >= max(
                0, int(settings.MIN_COMPLETED_VIDEO_SIZE_MB)
            ) * 1024 * 1024
            if valid and settings.VALIDATE_DOWNLOAD_STRUCTURE:
                valid = _validate_video_structure(candidate)
        except OSError:
            continue
        verified_at = datetime.now(timezone.utc).isoformat()
        with transaction() as conn:
            if valid:
                conn.execute(
                    "UPDATE episode_download_state SET verified_at=?, updated_at=? WHERE series_id=? AND season=? AND episode=? AND status='downloaded'",
                    (verified_at, verified_at, state["series_id"], state["season"], state["episode"]),
                )
            else:
                conn.execute(
                    """UPDATE episode_download_state SET status='pending', verified_at=NULL,
                       next_attempt_at=NULL, last_error_code='file_missing',
                       last_error_message='Previously verified file is missing or invalid', updated_at=?
                       WHERE series_id=? AND season=? AND episode=? AND status='downloaded'""",
                    (verified_at, state["series_id"], state["season"], state["episode"]),
                )
    scheduled_candidates = fetchall(
        """SELECT e.series_id, e.season, e.episode, e.release_at, s.rel_path AS series_path,
                  sn.id AS season_id, sn.rel_path AS season_path, sn.enabled, sn.watched,
                  sn.available_episodes, sn.episode_count, sn.current_episode_download,
                  COALESCE(d.attempt_count, 0) AS attempt_count
           FROM calendar_episodes e JOIN series s ON s.id=e.series_id
           JOIN seasons sn ON sn.series_id=e.series_id AND sn.season=e.season
           LEFT JOIN episode_download_state d ON d.series_id=e.series_id AND d.season=e.season AND d.episode=e.episode
           WHERE sn.enabled=1 AND sn.watched=0 AND e.release_at<=?
             AND (d.status IS NULL OR d.status IN ('pending','failed'))
             AND (d.next_attempt_at IS NULL OR d.next_attempt_at<=?)
           ORDER BY e.release_at, e.series_id, e.season, e.episode LIMIT ?""",
        (cutoff.isoformat(), now.isoformat(), max(1, max_items)),
    )
    candidates: list[dict[str, Any]] = [
        cast(dict[str, Any], dict(row) | {"origin": "calendar"})
        for row in scheduled_candidates
    ]
    scheduled_ids = {(row["series_id"], row["season"], row["episode"]) for row in scheduled_candidates}
    upcoming_ids = {
        (row["series_id"], row["season"], row["episode"])
        for row in fetchall(
            "SELECT series_id, season, episode FROM calendar_episodes WHERE release_at>?",
            (cutoff.isoformat(),),
        )
    }
    calendar_seasons = {
        (row["series_id"], row["season"])
        for row in fetchall("SELECT DISTINCT series_id, season FROM calendar_episodes")
    }
    configured_seasons = fetchall(
        """SELECT s.id AS series_id, s.rel_path AS series_path, sn.id AS season_id,
                  sn.season, sn.rel_path AS season_path, sn.enabled, sn.watched,
                  sn.available_episodes, sn.episode_count
           FROM seasons sn JOIN series s ON s.id=sn.series_id
           WHERE sn.enabled=1 AND sn.watched=0 ORDER BY s.id, sn.season"""
    )
    for season_row in configured_seasons:
        if (season_row["series_id"], season_row["season"]) in calendar_seasons:
            continue
        try:
            configured = json.loads(season_row["available_episodes"] or "null")
        except (TypeError, json.JSONDecodeError):
            configured = None
        if configured is not None and not isinstance(configured, list):
            configured = None
        episode_numbers = configured or range(1, int(season_row["episode_count"] or 0) + 1)
        for episode in episode_numbers:
            identity = (season_row["series_id"], season_row["season"], int(episode))
            if identity in scheduled_ids or identity in upcoming_ids or int(episode) < 0:
                continue
            episode_state = fetchone(
                "SELECT status, next_attempt_at, attempt_count FROM episode_download_state WHERE series_id=? AND season=? AND episode=?",
                identity,
            )
            if episode_state and (episode_state["status"] not in {"pending", "failed"} or
                                  (episode_state["next_attempt_at"] and episode_state["next_attempt_at"] > now.isoformat())):
                continue
            candidates.append(cast(dict[str, Any], {
                **dict(season_row),
                "episode": int(episode),
                "origin": "configuration",
                "attempt_count": episode_state["attempt_count"] if episode_state else 0,
            }))
            scheduled_ids.add(identity)
    candidates.sort(key=lambda row: (row.get("release_at") or "", row["series_id"], row["season"], row["episode"]))
    candidates = candidates[:max(1, max_items)]
    result = {"refreshed": refresh["updated"], "refresh_failed": refresh["failed"], "evaluated": len(candidates),
              "already_present": 0, "admitted": 0, "already_active": 0, "completed": 0,
              "failed": 0, "excluded": 0, "needs_review": 0}
    if settings.DRY_RUN:
        result["dry_run"] = 1
        return result
    for row in candidates:
        if shutdown_requested():
            break
        if row["season"] < 0 or row["episode"] < 0:
            result["excluded"] += 1
            continue
        folder = (root / _season_folder(row["series_path"], row["season"], row["season_path"])).resolve()
        if not folder.is_relative_to(root):
            result["needs_review"] += 1
            continue
        if not folder.is_dir() or not os.access(folder, os.R_OK | os.W_OK):
            result["needs_review"] += 1
            continue
        token = uuid4().hex
        timestamp = datetime.now(timezone.utc).isoformat()
        with transaction() as conn:
            conn.execute(
                """INSERT INTO episode_download_state(series_id, season, episode, status, created_at, updated_at,
                   queued_at, claim_token, lease_expires_at)
                   VALUES (?, ?, ?, 'downloading', ?, ?, ?, ?, ?)
                   ON CONFLICT(series_id, season, episode) DO UPDATE SET status='downloading', updated_at=excluded.updated_at,
                   queued_at=COALESCE(episode_download_state.queued_at, excluded.queued_at),
                   claim_token=excluded.claim_token, lease_expires_at=excluded.lease_expires_at
                   WHERE episode_download_state.status IN ('pending','failed')
                     AND (episode_download_state.next_attempt_at IS NULL OR episode_download_state.next_attempt_at<=?)""",
                (row["series_id"], row["season"], row["episode"], timestamp, timestamp, timestamp, token,
                 (datetime.now(timezone.utc) + timedelta(minutes=CALENDAR_CLAIM_LEASE_MINUTES)).isoformat(), timestamp),
            )
            claimed = conn.execute(
                "SELECT claim_token FROM episode_download_state WHERE series_id=? AND season=? AND episode=?",
                (row["series_id"], row["season"], row["episode"]),
            ).fetchone()
            if not claimed or claimed["claim_token"] != token:
                result["already_active"] += 1
                continue

        indexed_files = fetchall(
            "SELECT rel_path, size FROM files WHERE owner_kind='season' AND owner_id=? AND episode=? AND is_part=0",
            (row["season_id"], row["episode"]),
        )
        verified_file = None
        minimum_size = max(0, int(settings.MIN_COMPLETED_VIDEO_SIZE_MB)) * 1024 * 1024
        for indexed in indexed_files:
            candidate = (folder / indexed["rel_path"]).resolve()
            if not candidate.is_relative_to(folder) or not candidate.is_file():
                continue
            try:
                if candidate.stat().st_size < minimum_size:
                    continue
                if settings.VALIDATE_DOWNLOAD_STRUCTURE and not _validate_video_structure(candidate):
                    continue
            except OSError:
                continue
            verified_file = candidate
            break
        if verified_file:
            verified_rel_path = verified_file.relative_to(root).as_posix()
            with transaction() as conn:
                conn.execute(
                    """UPDATE episode_download_state SET status='downloaded', completed_at=?, verified_at=?,
                       file_rel_path=?, claim_token=NULL, lease_expires_at=NULL, updated_at=?
                       WHERE series_id=? AND season=? AND episode=? AND claim_token=?""",
                    (timestamp, timestamp, verified_rel_path, timestamp, row["series_id"], row["season"], row["episode"], token),
                )
            result["already_present"] += 1
            if progress_callback:
                progress_callback({"type": "calendar_episode_already_present", "series_id": row["series_id"],
                                   "season": row["season"], "episode": row["episode"]})
            continue

        task = ScannedFolder(folder, FolderType.SERIES, folder.parent, season_number=row["season"])
        result["admitted"] += 1
        if progress_callback:
            progress_callback({"type": "calendar_episode_started", "series_id": row["series_id"],
                               "season": row["season"], "episode": row["episode"]})
        try:
            outcome = process_season_folder(folder, max_workers=1, quiet_output=True, force_episode=row["episode"])
            sync_catalog_from_folders([task], remove_missing=False)
            file_row = fetchone(
                "SELECT rel_path FROM files WHERE owner_kind='season' AND owner_id=? AND episode=? AND is_part=0 ORDER BY mtime_ns DESC LIMIT 1",
                (row["season_id"], row["episode"]),
            )
            downloaded_path = (folder / file_row["rel_path"]).resolve() if file_row else None
            success = False
            if downloaded_path is not None and downloaded_path.is_relative_to(folder) and downloaded_path.is_file():
                success = downloaded_path.stat().st_size >= minimum_size
            if success and downloaded_path is not None and settings.VALIDATE_DOWNLOAD_STRUCTURE:
                success = _validate_video_structure(downloaded_path)
            if not success and shutdown_requested():
                with transaction() as conn:
                    conn.execute(
                        """UPDATE episode_download_state SET status='pending', claim_token=NULL,
                           lease_expires_at=NULL, updated_at=?
                           WHERE series_id=? AND season=? AND episode=? AND claim_token=?""",
                        (datetime.now(timezone.utc).isoformat(), row["series_id"], row["season"], row["episode"], token),
                    )
                break
            file_rel_path = f"{row['season_path']}/{file_row['rel_path']}" if file_row else None
            ended = datetime.now(timezone.utc).isoformat()
            failure_message = None if success else _sanitize_error(
                outcome.get("failed_reasons", ["Download failed"])[0]
            )
            with transaction() as conn:
                conn.execute(
                    """INSERT INTO attempts(owner_kind, owner_id, episode, started_at, completed_at, success, error)
                       VALUES ('season', ?, ?, ?, ?, ?, ?)""",
                    (row["season_id"], row["episode"], timestamp, ended, int(success), failure_message),
                )
                conn.execute(
                    """UPDATE episode_download_state SET status=?, attempt_count=attempt_count+1,
                       last_attempt_at=?, completed_at=CASE WHEN ? THEN ? ELSE completed_at END,
                       verified_at=CASE WHEN ? THEN ? ELSE verified_at END,
                       file_rel_path=CASE WHEN ? THEN ? ELSE file_rel_path END,
                       last_error_code=?, last_error_message=?, claim_token=NULL, lease_expires_at=NULL,
                       next_attempt_at=?, updated_at=?
                       WHERE series_id=? AND season=? AND episode=? AND claim_token=?""",
                    ("downloaded" if success else "failed", ended, int(success), ended, int(success), ended,
                     int(success), file_rel_path,
                      None if success else "download_failed", failure_message,
                      None if success else (datetime.now(timezone.utc) + timedelta(
                          minutes=_retry_delay_minutes(row["attempt_count"] + 1)
                      )).isoformat(), ended,
                     row["series_id"], row["season"], row["episode"], token),
                )
            result["completed" if success else "failed"] += 1
            if progress_callback:
                progress_callback({"type": f"calendar_episode_{'completed' if success else 'failed'}",
                                   "series_id": row["series_id"], "season": row["season"],
                                   "episode": row["episode"]})
        except Exception as exc:
            if shutdown_requested():
                with transaction() as conn:
                    conn.execute(
                        """UPDATE episode_download_state SET status='pending', claim_token=NULL,
                           lease_expires_at=NULL, updated_at=?
                           WHERE series_id=? AND season=? AND episode=? AND claim_token=?""",
                        (datetime.now(timezone.utc).isoformat(), row["series_id"], row["season"], row["episode"], token),
                    )
                break
            failed_at = datetime.now(timezone.utc)
            failure_message = _sanitize_error(exc)
            with transaction() as conn:
                conn.execute(
                    """INSERT INTO attempts(owner_kind, owner_id, episode, started_at, completed_at, success, error)
                       VALUES ('season', ?, ?, ?, ?, 0, ?)""",
                    (row["season_id"], row["episode"], timestamp, failed_at.isoformat(), failure_message),
                )
                conn.execute(
                    """UPDATE episode_download_state SET status='failed', attempt_count=attempt_count+1,
                       last_attempt_at=?, next_attempt_at=?, last_error_code=?, last_error_message=?,
                       claim_token=NULL, lease_expires_at=NULL, updated_at=?
                       WHERE series_id=? AND season=? AND episode=? AND claim_token=?""",
                    (failed_at.isoformat(), (failed_at + timedelta(
                        minutes=_retry_delay_minutes(row["attempt_count"] + 1)
                    )).isoformat(), type(exc).__name__,
                     failure_message, failed_at.isoformat(), row["series_id"], row["season"], row["episode"], token),
                )
            result["failed"] += 1
            if progress_callback:
                progress_callback({"type": "calendar_episode_failed", "series_id": row["series_id"],
                                   "season": row["season"], "episode": row["episode"]})
    return result


def get_calendar_month(year: int, month: int) -> dict:
    from py_stremio.components.configs.app_settings import settings

    init_db()
    start = datetime(year, month, 1, tzinfo=timezone.utc)
    end = datetime(year + (month == 12), 1 if month == 12 else month + 1, 1, tzinfo=timezone.utc)
    events = fetchall(
        """SELECT e.*, s.title AS series_title, s.poster_url AS poster_url,
                  d.status AS execution_status, d.completed_at, d.verified_at,
                  d.next_attempt_at, d.last_error_code
           FROM calendar_episodes e JOIN series s ON s.id=e.series_id
           LEFT JOIN episode_download_state d ON d.series_id=e.series_id AND d.season=e.season AND d.episode=e.episode
           WHERE e.release_at>=? AND e.release_at<?
           ORDER BY e.release_at, s.title, e.season, e.episode""",
        (start.isoformat(), end.isoformat()),
    )
    sync_rows = fetchall(
        """SELECT calendar_sync.series_id, series.title AS series_title, calendar_sync.refreshed_at,
                  calendar_sync.attempted_at, calendar_sync.last_error, calendar_sync.coverage
           FROM calendar_sync JOIN series ON series.id=calendar_sync.series_id"""
    )
    sync_times = [row["refreshed_at"] for row in sync_rows if row["refreshed_at"]]
    last_refreshed = max(sync_times) if sync_times else None
    series_count = fetchall("SELECT COUNT(*) AS count FROM series WHERE imdb_id IS NOT NULL")[0]["count"]
    cutoff = datetime.now(timezone.utc) - timedelta(hours=CALENDAR_REFRESH_HOURS)
    stale = False
    for row in sync_rows:
        if row["coverage"] == "stale":
            stale = True
            break
        try:
            if row["refreshed_at"]:
                refreshed = datetime.fromisoformat(row["refreshed_at"].replace("Z", "+00:00"))
                if refreshed.tzinfo is None:
                    refreshed = refreshed.replace(tzinfo=timezone.utc)
                if refreshed.astimezone(timezone.utc) <= cutoff:
                    stale = True
                    break
        except ValueError:
            stale = True
            break
    needs_refresh = series_count > len(sync_rows) or stale
    now = datetime.now(timezone.utc)
    output = []
    for row in events:
        event = dict(row)
        status = event.pop("execution_status")
        released_at = _parse_release(event["release_at"])
        grace = timedelta(hours=max(0.0, settings.CALENDAR_RELEASE_GRACE_HOURS))
        if status == "downloaded":
            display_status = "downloaded"
        elif status in {"downloading", "queued"}:
            display_status = status
        elif released_at + grace > now:
            display_status = "upcoming"
        elif status in {"failed", "needs_review", "unavailable"}:
            display_status = status
        else:
            display_status = "available"
        event["status"] = status
        event["display_status"] = display_status
        event["schedule_stale"] = needs_refresh
        event["verification_status"] = "previously_verified" if event.get("verified_at") else "unknown"
        output.append(event)
    return {
        "year": year, "month": month, "events": output,
        "last_refreshed": last_refreshed, "needs_refresh": needs_refresh,
        "refresh_status": [{
            "series_id": row["series_id"],
            "series_title": row["series_title"],
            "last_refreshed": row["refreshed_at"] or None,
            "last_attempted": row["attempted_at"],
            "error_code": row["last_error"],
            "coverage": row["coverage"],
        } for row in sync_rows],
    }
