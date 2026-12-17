from fastapi.testclient import TestClient

from py_stremio.api import main as api
from py_stremio.api.main import app
from py_stremio.components.configs.app_settings import settings
from py_stremio.components.state.app_state import load_state, save_state
from py_stremio.storage.catalog import get_or_create_season, get_or_create_series
from py_stremio.storage.db import close_connection, fetchall, init_db, transaction


def _seed_season(tmp_path, monkeypatch, filename, episode):
    monkeypatch.setenv("PY_STREMIO_DB", str(tmp_path / "delete-file.sqlite"))
    monkeypatch.setenv("PY_STREMIO_API_TOKEN", "")
    monkeypatch.setattr(settings, "ROOT_FOLDER", tmp_path)
    monkeypatch.setattr(api, "_active_jobs", {})
    close_connection()

    season_folder = tmp_path / "series" / "The Circle" / "s08"
    season_folder.mkdir(parents=True)

    init_db()
    series_id = get_or_create_series("The Circle", "series/The Circle", "tt9581768")
    season_id = get_or_create_season(series_id, 8, "series/The Circle/s08", {"episode_count": 16})
    with transaction() as conn:
        conn.execute(
            """INSERT INTO files (owner_kind, owner_id, rel_path, episode, size, mtime_ns, is_part)
               VALUES ('season', ?, ?, ?, 5, 1, 0)""",
            (season_id, filename, episode),
        )
    state = load_state(season_folder)
    state.add_download(filename, "1080p", "stremio")
    save_state(season_folder, state)
    return season_folder, season_id


def test_delete_episode_clears_stale_catalog_entry_when_file_is_already_gone(tmp_path, monkeypatch):
    filename = "The Circle_s08e14.mkv"
    season_folder, season_id = _seed_season(tmp_path, monkeypatch, filename, 14)

    try:
        with TestClient(app) as client:
            response = client.request("DELETE", f"/api/episodes/{season_id}/file", json={"episode": 14})

        assert response.status_code == 200, response.text
        assert response.json()["removed"] == []
        assert fetchall("SELECT id FROM files WHERE owner_kind='season' AND owner_id=?", (season_id,)) == []
        assert filename not in load_state(season_folder).items
    finally:
        close_connection()


def test_delete_episode_removes_leftover_redownload_backup_and_partial(tmp_path, monkeypatch):
    filename = "The Circle_s08e14.mkv"
    season_folder, season_id = _seed_season(tmp_path, monkeypatch, filename, 14)
    backup = season_folder / f"{filename}.py-stremio-redownload-abc123.backup"
    partial = season_folder / f"{filename}.part"
    backup.write_bytes(b"original episode")
    partial.write_bytes(b"partial")

    try:
        with TestClient(app) as client:
            response = client.request("DELETE", f"/api/episodes/{season_id}/file", json={"episode": 14})

        assert response.status_code == 200, response.text
        assert sorted(response.json()["removed"]) == sorted([backup.name, partial.name])
        assert not backup.exists()
        assert not partial.exists()
    finally:
        close_connection()


def test_delete_episode_refuses_while_a_redownload_is_running(tmp_path, monkeypatch):
    filename = "The Circle_s08e14.mkv"
    season_folder, season_id = _seed_season(tmp_path, monkeypatch, filename, 14)
    (season_folder / filename).write_bytes(b"video")
    monkeypatch.setattr(api, "_active_jobs", {
        f"redownload:season:{season_id}:14": {
            "job": "redownload", "status": "running",
            "owner_id": season_id, "kind": "season", "episode": 14,
        },
    })

    try:
        with TestClient(app) as client:
            response = client.request("DELETE", f"/api/episodes/{season_id}/file", json={"episode": 14})

        assert response.status_code == 409, response.text
        assert (season_folder / filename).exists()
    finally:
        close_connection()


def test_interrupted_redownload_backup_is_restored_before_a_new_redownload(tmp_path):
    folder = tmp_path / "series" / "The Circle" / "s08"
    folder.mkdir(parents=True)
    backup = folder / "The Circle_s08e14.mkv.py-stremio-redownload-abc123.backup"
    backup.write_bytes(b"original episode")
    legacy_backup = folder / ".py-stremio-redownload-legacyid.backup"
    legacy_backup.write_bytes(b"unattributable")

    api._restore_orphaned_redownload_backups(folder)

    assert (folder / "The Circle_s08e14.mkv").read_bytes() == b"original episode"
    assert not backup.exists()
    assert legacy_backup.exists()


def test_delete_episode_finds_disk_file_when_catalog_filename_is_stale(tmp_path, monkeypatch):
    monkeypatch.setenv("PY_STREMIO_DB", str(tmp_path / "delete-file.sqlite"))
    monkeypatch.setenv("PY_STREMIO_API_TOKEN", "")
    monkeypatch.setattr(settings, "ROOT_FOLDER", tmp_path)
    close_connection()

    season_folder = tmp_path / "series" / "Dexter Resurrection" / "s02"
    season_folder.mkdir(parents=True)
    filename = "Dexter_ Resurrection_s02e05.mkv"
    (season_folder / filename).write_bytes(b"video")
    (season_folder / "Dexter_ Resurrection_s02e05.en.srt").write_text("subtitle")

    init_db()
    series_id = get_or_create_series("Dexter Resurrection", "series/Dexter Resurrection")
    season_id = get_or_create_season(series_id, 2, "series/Dexter Resurrection/s02", {"episode_count": 5})
    with transaction() as conn:
        conn.execute(
            """INSERT INTO files (owner_kind, owner_id, rel_path, episode, size, mtime_ns, is_part)
               VALUES ('season', ?, ?, 4, 5, 1, 0)""",
            (season_id, filename),
        )
    state = load_state(season_folder)
    state.add_download(filename, "1080p", "stremio")
    save_state(season_folder, state)

    try:
        with TestClient(app) as client:
            response = client.request("DELETE", f"/api/episodes/{season_id}/file", json={"episode": 5})

        assert response.status_code == 200, response.text
        assert response.json()["removed"] == [filename]
        assert not (season_folder / filename).exists()
        assert not (season_folder / "Dexter_ Resurrection_s02e05.en.srt").exists()
        assert fetchall("SELECT id FROM files WHERE owner_kind='season' AND owner_id=?", (season_id,)) == []
        assert filename not in load_state(season_folder).items
    finally:
        close_connection()
