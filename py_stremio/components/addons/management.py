"""Local add-on manifest validation and persistence."""
from __future__ import annotations

import ipaddress
import json
import socket
import time
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4

import httpx

from py_stremio.storage.db import fetchall, transaction

MAX_MANIFEST_BYTES = 1024 * 1024


def normalize_manifest_url(value: str) -> str:
    """Validate a public HTTPS manifest URL and normalize Stremio links."""
    if not isinstance(value, str) or len(value) > 2048:
        raise ValueError("Enter a valid manifest URL.")
    value = value.strip()
    parts = urlsplit(value)
    if parts.scheme == "stremio":
        if not parts.netloc:
            raise ValueError("The Stremio link must include a host.")
        parts = parts._replace(scheme="https")
    elif parts.scheme != "https":
        raise ValueError("Only HTTPS manifest URLs and stremio:// links are supported.")
    if not parts.hostname or parts.username is not None or parts.password is not None:
        raise ValueError("The URL must have a valid host and cannot contain credentials.")
    if parts.port not in (None, 443):
        raise ValueError("Only the standard HTTPS port is supported.")
    try:
        addresses = {entry[4][0].split("%")[0] for entry in socket.getaddrinfo(parts.hostname, parts.port or 443, type=socket.SOCK_STREAM)}
    except (OSError, UnicodeError):
        raise ValueError("The manifest host could not be resolved.") from None
    if not addresses or any(not ipaddress.ip_address(address).is_global for address in addresses):
        raise ValueError("This manifest host resolves to a non-public address and is blocked.")
    return urlunsplit(("https", parts.netloc, parts.path or "/manifest.json", parts.query, ""))


def validate_manifest(value: object) -> dict:
    if not isinstance(value, dict):
        raise ValueError("The manifest must be a JSON object.")
    if not all(isinstance(value.get(key), str) and value[key].strip() for key in ("id", "version", "name")):
        raise ValueError("The manifest must include id, version and name.")
    if not isinstance(value.get("types"), list) or not value["types"] or not all(isinstance(item, str) and item for item in value["types"]):
        raise ValueError("The manifest must include supported media types.")
    resources = value.get("resources")
    if not isinstance(resources, list) or not all(isinstance(item, str) or isinstance(item, dict) and isinstance(item.get("name"), str) for item in resources):
        raise ValueError("The manifest must include valid resources.")
    catalogs = value.get("catalogs", [])
    if not isinstance(catalogs, list) or not all(isinstance(item, dict) and isinstance(item.get("type"), str) and isinstance(item.get("id"), str) for item in catalogs):
        raise ValueError("The manifest catalogs are invalid.")
    hints = value.get("behaviorHints") or {}
    if not isinstance(hints, dict):
        raise ValueError("The manifest behaviorHints must be an object.")
    manifest = {**value, "behaviorHints": {**hints, "configurable": bool(hints.get("configurable", False)), "configurationRequired": bool(hints.get("configurationRequired", False))}}
    for image_key in ("logo", "background"):
        image_url = manifest.get(image_key)
        if image_url:
            try:
                manifest[image_key] = normalize_manifest_url(image_url) if isinstance(image_url, str) else None
            except ValueError:
                manifest[image_key] = None
    return manifest


def preview_manifest(url: str) -> tuple[str, dict]:
    url = normalize_manifest_url(url)
    current = url
    deadline = time.monotonic() + 15
    with httpx.Client(timeout=httpx.Timeout(15, connect=5), follow_redirects=False) as client:
        for redirect_count in range(4):
            if time.monotonic() >= deadline:
                raise ValueError("The manifest request timed out.")
            current = normalize_manifest_url(current)
            with client.stream("GET", current, headers={"Accept": "application/json"}) as response:
                if response.is_redirect:
                    if redirect_count >= 3:
                        raise ValueError("The manifest redirected too many times.")
                    location = response.headers.get("location")
                    if not location:
                        raise ValueError("The manifest server returned an invalid redirect.")
                    current = str(response.request.url.join(location))
                    continue
                if not response.is_success:
                    raise ValueError(f"The manifest server returned HTTP {response.status_code}.")
                body = bytearray()
                for chunk in response.iter_bytes():
                    if time.monotonic() >= deadline:
                        raise ValueError("The manifest request timed out.")
                    body.extend(chunk)
                    if len(body) > MAX_MANIFEST_BYTES:
                        raise ValueError("The manifest exceeds the 1 MiB size limit.")
                try:
                    return url, validate_manifest(json.loads(body))
                except (json.JSONDecodeError, UnicodeDecodeError):
                    raise ValueError("The manifest response was not valid JSON.") from None
    raise ValueError("The manifest redirected too many times.")


def list_installed() -> list[dict]:
    return [dict(row) | {"manifest": json.loads(row["manifest_json"])} for row in fetchall("SELECT * FROM installed_addons ORDER BY installed_at, instance_id")]


def install(url: str, manifest: dict) -> dict:
    with transaction() as conn:
        existing = conn.execute("SELECT * FROM installed_addons WHERE transport_url=?", (url,)).fetchone()
        if existing:
            return dict(existing) | {"manifest": json.loads(existing["manifest_json"]), "already_installed": True}
        instance_id = str(uuid4())
        row = conn.execute(
            "INSERT INTO installed_addons(instance_id, transport_url, manifest_json, source, installed_at) VALUES (?, ?, ?, ?, datetime('now')) RETURNING *",
            (instance_id, url, json.dumps(manifest, separators=(",", ":")), "manual"),
        ).fetchone()
        conn.execute("UPDATE addons SET status='unknown', last_error=NULL WHERE url=? AND status='disabled'", (url,))
    return dict(row) | {"manifest": json.loads(row["manifest_json"]), "already_installed": False}


def uninstall(instance_id: str) -> bool:
    with transaction() as conn:
        row = conn.execute("SELECT transport_url FROM installed_addons WHERE instance_id=?", (instance_id,)).fetchone()
        if row is None:
            return False
        conn.execute("DELETE FROM installed_addons WHERE instance_id=?", (instance_id,))
        conn.execute("UPDATE addons SET status='disabled' WHERE url=?", (row["transport_url"],))
        return True
