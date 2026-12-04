from fastapi.testclient import TestClient

from py_stremio.api.main import app
from py_stremio.components.configs.app_settings import settings
from py_stremio.components.state.app_state import load_state, save_state
from py_stremio.storage.catalog import get_or_create_season, get_or_create_series
from py_stremio.storage.db import close_connection, fetchall, init_db, transaction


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
