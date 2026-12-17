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


def set_enabled(url: str, enabled: bool) -> None:
    from .stremio_directory import manifest_url

    canonical = manifest_url(url)
    with transaction() as conn:
        if enabled:
            for row in conn.execute("SELECT url FROM addons WHERE status='disabled'").fetchall():
                if manifest_url(row['url']) == canonical:
                    conn.execute("UPDATE addons SET status='unknown', last_error=NULL WHERE url=?", (row['url'],))
        else:
            conn.execute("""INSERT INTO addons(url, status) VALUES (?, 'disabled')
                            ON CONFLICT(url) DO UPDATE SET status='disabled'""", (canonical,))


def install(url: str, manifest: dict, *, source: str = "stremio") -> dict:
    with transaction() as conn:
        existing = conn.execute("SELECT * FROM installed_addons WHERE transport_url=?", (url,)).fetchone()
        if existing:
            return dict(existing) | {"manifest": json.loads(existing["manifest_json"]), "already_installed": True}
        instance_id = str(uuid4())
        row = conn.execute(
            "INSERT INTO installed_addons(instance_id, transport_url, manifest_json, source, installed_at) VALUES (?, ?, ?, ?, datetime('now')) RETURNING *",
            (instance_id, url, json.dumps(manifest, separators=(",", ":")), source),
        ).fetchone()
    set_enabled(url, True)
    return dict(row) | {"manifest": json.loads(row["manifest_json"]), "already_installed": False}


def uninstall(instance_id: str) -> bool:
    with transaction() as conn:
        row = conn.execute("SELECT transport_url FROM installed_addons WHERE instance_id=?", (instance_id,)).fetchone()
        if row is None:
            return False
        conn.execute("DELETE FROM installed_addons WHERE instance_id=?", (instance_id,))
        conn.execute("""INSERT INTO addons(url, status) VALUES (?, 'disabled')
                        ON CONFLICT(url) DO UPDATE SET status='disabled'""", (row['transport_url'],))
        return True


def export_collection() -> dict:
    """Create a portable backup of user-managed addons and source state."""
    from py_stremio.components.addons.factory import load_stremio_import_urls
    from py_stremio.components.addons.official_addons import list_official_addons
    from py_stremio.components.addons.paths import custom_addons_path
    from py_stremio.storage.catalog import get_disabled_addon_urls

    try:
        local_inventory = custom_addons_path().read_text(encoding="utf-8")
    except FileNotFoundError:
        local_inventory = ""
    return {
        "format": "py-stremio-addon-collection",
        "version": 1,
        "stremio_imports": load_stremio_import_urls(),
        "local_inventory": local_inventory,
        "user_addons": [
            {
                "transport_url": addon["transport_url"],
                "source": addon["source"],
                "manifest": addon["manifest"],
            }
            for addon in list_installed()
        ],
        "official_addons": [
            {"id": addon["id"], "enabled": addon["enabled"], "installed": addon["installed"]}
            for addon in list_official_addons()
        ],
        "disabled_sources": sorted(get_disabled_addon_urls()),
    }


def _validate_import_url(value: str) -> str:
    try:
        parts = urlsplit(value.strip())
        port = parts.port
    except (AttributeError, ValueError):
        raise ValueError("The addon collection contains an invalid URL.") from None
    if (
        parts.scheme != "https"
        or not parts.hostname
        or parts.username is not None
        or parts.password is not None
        or port not in (None, 443)
    ):
        raise ValueError("Imported addon URLs must use public HTTPS without embedded userinfo.")
    return normalize_manifest_url(value)


def replace_collection(collection: dict) -> dict:
    """Validate and replace the local user-managed addon collection."""
    from py_stremio.components.addons.official_addons import OFFICIAL_ADDONS
    from py_stremio.components.addons.paths import custom_addons_path, stremio_imports_path
    from py_stremio.utils.atomic_write import atomic_write_text

    official_by_id = {addon["id"]: addon for addon in OFFICIAL_ADDONS}
    stremio_imports: list[str] = []
    seen_imports: set[str] = set()
    for raw_url in collection["stremio_imports"]:
        url = _validate_import_url(raw_url)
        if url in seen_imports:
            continue
        seen_imports.add(url)
        stremio_imports.append(url)

    user_addons: list[tuple[str, str, str]] = []
    seen_user_urls: set[str] = set()
    for addon in collection["user_addons"]:
        url = _validate_import_url(addon["transport_url"])
        if url in seen_user_urls:
            raise ValueError("The addon collection contains duplicate user addons.")
        if addon["source"] not in {"manual", "stremio"}:
            raise ValueError("The addon collection contains an unsupported source.")
        manifest = validate_manifest(addon["manifest"])
        if len(json.dumps(manifest, separators=(",", ":"), ensure_ascii=False).encode("utf-8")) > MAX_MANIFEST_BYTES:
            raise ValueError("An addon manifest in the collection exceeds the 1 MiB size limit.")
        seen_user_urls.add(url)
        user_addons.append((url, addon["source"], json.dumps(manifest, separators=(",", ":"), ensure_ascii=False)))

    official_states: list[tuple[str, int, int]] = []
    for state in collection["official_addons"]:
        descriptor = official_by_id.get(state["id"])
        if descriptor is None:
            raise ValueError("The addon collection contains an unknown Stremio addon.")
        if descriptor["protected"] and not state["installed"]:
            raise ValueError("The collection attempts to remove a protected Stremio addon.")
        official_states.append((state["id"], int(state["enabled"]), int(state["installed"])))

    disabled_sources = sorted({_validate_import_url(url) for url in collection["disabled_sources"]})
    if len(stremio_imports) + len(user_addons) > 2000 or len(disabled_sources) > 2000:
        raise ValueError("The addon collection exceeds the supported entry limit.")

    inventory_path = stremio_imports_path()
    inventory_text = "".join(f"{url}\n" for url in stremio_imports)
    local_inventory = collection["local_inventory"]
    if len(local_inventory.encode("utf-8")) > 1024 * 1024:
        raise ValueError("The local addon inventory exceeds the 1 MiB size limit.")
    from urllib.parse import unquote

    for line in local_inventory.splitlines():
        value = unquote(line.strip())
        if value.startswith(("http://", "https://")):
            _validate_import_url(value)
    with transaction() as conn:
        conn.execute("DELETE FROM installed_addons")
        for url, source, manifest_json in user_addons:
            conn.execute(
                "INSERT INTO installed_addons(instance_id, transport_url, manifest_json, source, installed_at) VALUES (?, ?, ?, ?, datetime('now'))",
                (str(uuid4()), url, manifest_json, source),
            )
        for addon_id, enabled, installed in official_states:
            conn.execute(
                """INSERT INTO stremio_addon_state(addon_id, enabled, installed) VALUES (?, ?, ?)
                   ON CONFLICT(addon_id) DO UPDATE SET enabled=excluded.enabled, installed=excluded.installed""",
                (addon_id, enabled, installed),
            )
        conn.execute("UPDATE addons SET status='unknown', last_error=NULL WHERE status='disabled'")
        for url in disabled_sources:
            conn.execute(
                """INSERT INTO addons(url, status, last_error) VALUES (?, 'disabled', 'disabled in imported collection')
                   ON CONFLICT(url) DO UPDATE SET status='disabled', last_error='disabled in imported collection'""",
                (url,),
            )
        atomic_write_text(inventory_path, inventory_text)
        local_path = custom_addons_path()
        atomic_write_text(local_path, local_inventory)
        try:
            inventory_path.chmod(0o600)
            local_path.chmod(0o600)
        except OSError:
            pass
    return {
        "stremio_imports": len(stremio_imports),
        "user_addons": len(user_addons),
        "disabled_sources": len(disabled_sources),
    }
