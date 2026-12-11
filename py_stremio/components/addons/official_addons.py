"""Pinned Stremio-owned addon descriptors and local enablement state."""
from __future__ import annotations

from copy import deepcopy

from py_stremio.storage.db import fetchall, fetchone, transaction

OFFICIAL_ADDONS: tuple[dict, ...] = (
    {
        "id": "cinemeta",
        "transport_url": "https://v3-cinemeta.strem.io/manifest.json",
        "protected": True,
        "manifest": {
            "id": "com.linvo.cinemeta", "version": "3.0.14", "name": "Cinemeta",
            "description": "The official addon for movie and series catalogs",
            "types": ["movie", "series"], "resources": ["catalog", "meta", "addon_catalog"],
        },
    },
    {
        "id": "youtube",
        "transport_url": "https://v3-channels.strem.io/manifest.json",
        "protected": False,
        "runtime_note": "Channel catalogs are not routed by py-stremio.",
        "manifest": {
            "id": "com.linvo.stremiochannels", "version": "1.30.7", "name": "YouTube",
            "description": "Watch your favourite YouTube channels ad-free and get notified when they upload new videos.",
            "types": ["channel"], "resources": ["catalog", "meta"],
        },
    },
    {
        "id": "watchhub",
        "transport_url": "https://watchhub.strem.io/manifest.json",
        "protected": False,
        "manifest": {
            "id": "org.stremio.watchhub", "version": "1.15.0", "name": "WatchHub",
            "description": "Find where to stream movies and shows from supported services.",
            "types": ["movie", "series"], "resources": ["stream"],
            "logo": "https://www.strem.io/images/watchhub-logo.png",
        },
    },
    {
        "id": "public-domain-movies",
        "transport_url": "https://caching.stremio.net/publicdomainmovies.now.sh/manifest.json",
        "protected": False,
        "manifest": {
            "id": "org.stremio.pubdomainmovies", "version": "1.0.0", "name": "Public Domain Movies",
            "description": "A catalog of public-domain movies with stream links.",
            "types": ["movie"], "resources": ["catalog", "stream"],
            "logo": "https://johnserv531.github.io/gh-images/1586344884.jpg",
        },
    },
    {
        "id": "opensubtitles-v3",
        "transport_url": "https://opensubtitles-v3.strem.io/manifest.json",
        "protected": False,
        "manifest": {
            "id": "org.stremio.opensubtitlesv3", "version": "1.0.0", "name": "OpenSubtitles v3",
            "description": "OpenSubtitles v3 addon for Stremio.",
            "types": ["movie", "series"], "resources": ["subtitles"],
            "logo": "http://www.strem.io/images/addons/opensubtitles-logo.png",
        },
    },
    {
        "id": "local-files",
        "transport_url": "http://127.0.0.1:11470/local-addon/manifest.json",
        "protected": True,
        "runtime_note": "Local media is managed in Library; py-stremio does not call Stremio's localhost addon endpoint.",
        "manifest": {
            "id": "org.stremio.local", "version": "1.10.0", "name": "Local Files (without catalog support)",
            "description": "Stremio's native local file addon. py-stremio handles local media through its Library.",
            "types": ["movie", "series", "other"],
            "resources": [
                {"name": "meta", "types": ["other"], "idPrefixes": ["local:", "bt:"]},
                {"name": "stream", "types": ["movie", "series"], "idPrefixes": ["tt"]},
            ],
        },
    },
)


def list_official_addons() -> list[dict]:
    try:
        states = {row["addon_id"]: dict(row) for row in fetchall("SELECT * FROM stremio_addon_state")}
    except Exception:
        states = {}
    addons = []
    for descriptor in OFFICIAL_ADDONS:
        state = states.get(descriptor["id"], {})
        addons.append({
            **deepcopy(descriptor),
            "category": "stremio",
            "source": "stremio",
            "official": True,
            "removable": not descriptor["protected"],
            "runtime_note": descriptor.get("runtime_note") or ("Official Stremio addon" if not descriptor["protected"] else None),
            "enabled": bool(state.get("enabled", True)),
            "installed": bool(state.get("installed", True)),
        })
    return addons


def is_official_addon_enabled(addon_id: str) -> bool:
    descriptor = next((item for item in OFFICIAL_ADDONS if item["id"] == addon_id), None)
    if descriptor is None:
        return False
    try:
        row = fetchone("SELECT enabled, installed FROM stremio_addon_state WHERE addon_id=?", (addon_id,))
    except Exception:
        row = None
    return bool(row["enabled"] and row["installed"]) if row else True


def set_official_addon_state(addon_id: str, *, enabled: bool | None = None, installed: bool | None = None) -> dict:
    descriptor = next((item for item in OFFICIAL_ADDONS if item["id"] == addon_id), None)
    if descriptor is None:
        raise ValueError("Unknown Stremio official add-on.")
    if installed is False and descriptor["protected"]:
        raise PermissionError("This Stremio base add-on cannot be removed; disable it instead.")
    current = next((item for item in list_official_addons() if item["id"] == addon_id), descriptor)
    next_enabled = current["enabled"] if enabled is None else enabled
    next_installed = current["installed"] if installed is None else installed
    with transaction() as conn:
        conn.execute(
            """INSERT INTO stremio_addon_state(addon_id, enabled, installed) VALUES (?, ?, ?)
               ON CONFLICT(addon_id) DO UPDATE SET enabled=excluded.enabled, installed=excluded.installed""",
            (addon_id, int(next_enabled), int(next_installed)),
        )
    return {"id": addon_id, "enabled": next_enabled, "installed": next_installed}
