"""Validate addon URLs from addons/addons.txt by testing manifest + stream endpoints.

Addon URLs are tested with the RealDebrid key injected (if configured in .env),
so the validator tests the same URL the app would use at runtime.

Usage:
    validate_and_update("addons/addons.txt")   # Test all URLs, comment out failing ones
    validate_all_addons("addons/addons.txt")   # Test all URLs, return (working, failed) lists
"""

from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import unquote
from urllib.parse import urlsplit, urlunsplit
from collections.abc import Callable

import httpx

from .base import UrlAddon
from py_stremio.components.configs.app_settings import settings
from py_stremio.utils.atomic_write import atomic_write_text
from py_stremio.utils.cancellation import request_shutdown, shutdown_executor_now, shutdown_requested

# ── Test target ──────────────────────────────────────────────────────────
# Game of Thrones S01E01 — almost universally available across addons
TEST_TYPE = "series"
TEST_ID = "tt0944947:1:1"

VALIDATION_TIMEOUT = 10          # seconds per addon
VALIDATION_CONCURRENCY = 10      # parallel checks


# ── Helpers ──────────────────────────────────────────────────────────────

def _addon_label(url: str, max_len: int = 55) -> str:
    """Short human-friendly label from a URL (domain + last path segment)."""
    base = url.rstrip("/").replace("/manifest.json", "")
    # Strip query params for display
    clean = base.split("?")[0]
    if len(clean) <= max_len:
        return clean
    # Show last N chars so the meaningful part isn't lost
    return f"\u2026{clean[-max_len:]}"  # … (ellipsis char)


def _extract_lines(filepath: str) -> tuple[list[str], list[tuple[str, int, str]]]:
    """Read file, return (all_lines, [(unquoted_url, lineno, original_line), ...]).

    Only non-comment lines starting with ``http`` are included.
    """
    with open(filepath, "r") as f:
        all_lines = f.readlines()
    candidates: list[tuple[str, int, str]] = []
    for i, line in enumerate(all_lines):
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and stripped.startswith("http"):
            candidates.append((unquote(stripped), i, stripped))
    return all_lines, candidates


# ── Single-addon test ────────────────────────────────────────────────────

def check_addon_url(url: str, api_key: str | None = None) -> dict:
    """Test a single addon URL.

    When ``api_key`` is provided (from .env REAL_DEBRID_API_KEY), the URL
    is first passed through ``UrlAddon.get_url(api_key)`` to inject the
    debrid key — exactly as the app does at runtime.  This ensures the
    validator tests real-world URLs, not the clean-but-unusable file version.

    Checks:
      1. ``{base}/manifest.json`` returns 200 + parseable JSON
      2. ``{base}/stream/{type}/{id}.json`` returns parseable JSON with streams

    Returns dict with keys: *url*, *manifest_ok*, *streams_found*, *error*.
    """
    original_url = url

    # Inject RD key via the addon framework so we test the same URL
    # the app would actually query at runtime.
    if api_key:
        try:
            url = UrlAddon(url).get_url(api_key)
        except Exception:
            pass  # fall back to raw URL on any framework error

    base = url.rstrip("/").replace("/manifest.json", "")
    result = {"url": original_url, "manifest_ok": False, "streams_found": 0, "error": None}

    headers = {
        "User-Agent": "Stremio/4.4.168",
        "Accept": "application/json",
    }

    # ── 1. Manifest check ────────────────────────────────────────────────
    try:
        resp = httpx.get(
            f"{base}/manifest.json",
            timeout=VALIDATION_TIMEOUT,
            headers=headers,
            follow_redirects=True,
        )
        if resp.is_success:
            data = resp.json()
            # Any manifest-shaped JSON qualifies: has at least one of
            # these standard keys OR it's a dict with content
            if isinstance(data, dict) and (
                "id" in data or "name" in data
                or "resources" in data or "types" in data
                or "streams" in data
            ):
                result["manifest_ok"] = True
    except Exception as exc:
        result["error"] = str(exc)[:100]

    # ── 2. Stream query ──────────────────────────────────────────────────
    try:
        resp = httpx.get(
            f"{base}/stream/{TEST_TYPE}/{TEST_ID}.json",
            timeout=VALIDATION_TIMEOUT,
            headers=headers,
            follow_redirects=True,
        )
        if resp.is_success:
            data = resp.json()
            streams = data.get("streams", [])
            if isinstance(streams, list):
                result["streams_found"] = len(streams)
    except Exception:
        pass

    return result


# ── Batch validation ─────────────────────────────────────────────────────

def validate_all_addons(
    filepath: str | None = None,
    *,
    quiet: bool = False,
) -> tuple[list[str], list[str]]:
    """Test every uncommented URL in *filepath*.

    Returns ``(working_urls, failed_urls)``.
    """
    import sys
    import itertools

    if filepath is None:
        from .paths import custom_addons_path
        filepath = str(custom_addons_path())
    lines, candidates = _extract_lines(filepath)

    if not candidates:
        print("  No addon URLs found to validate.")
        return [], []

    api_key = settings.REAL_DEBRID_API_KEY
    working: list[str] = []
    failed: list[str] = []
    total = len(candidates)
    spinner = itertools.cycle(["⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏"])
    done_count = 0

    print(f"    Testing {total} addon URLs...", end="", flush=True)

    executor = ThreadPoolExecutor(max_workers=VALIDATION_CONCURRENCY)
    futures = {}
    try:
        futures = {
            executor.submit(check_addon_url, url, api_key): (lineno, url, orig_line)
            for url, lineno, orig_line in candidates
        }
        for future in as_completed(futures):
            if shutdown_requested():
                break
            done_count += 1
            char = next(spinner)
            sys.stdout.write(f"\r    {char} Testing addons ({done_count}/{total})")
            sys.stdout.flush()

            lineno, url, orig_line = futures[future]
            try:
                result = future.result(timeout=VALIDATION_TIMEOUT + 5)
            except Exception as exc:
                result = {
                    "url": url,
                    "manifest_ok": False,
                    "streams_found": 0,
                    "error": f"future exception: {exc}",
                }

            ok = result["manifest_ok"] or result["streams_found"] > 0
            if ok:
                working.append(url)
            else:
                failed.append(url)
    except KeyboardInterrupt:
        request_shutdown()
        shutdown_executor_now(executor, futures.keys())
        raise
    else:
        executor.shutdown(wait=True)

    # Clear the spinner line
    print()

    return working, failed


def update_addons_file(
    filepath: str | None = None,
    *,
    working: list[str] | None = None,
    failed: list[str] | None = None,
) -> int:
    """Rewrite *filepath*, removing any URL in *failed*.

    Failed URLs are deleted outright (not commented) so the file
    stays clean — dead addons can always be rediscovered by a future
    ``Find more addons`` run.

    Preserves all existing comments, section headers, blank lines,
    and previously-commented-out URLs.  URLs in *working* are left
    untouched.  Returns number of lines removed.
    """
    if filepath is None:
        from .paths import custom_addons_path
        filepath = str(custom_addons_path())
    working_set = set(working or [])
    failed_set = set(failed or [])

    with open(filepath, "r") as f:
        original = f.read()

    new_lines: list[str] = []
    changes = 0

    for line in original.splitlines(keepends=True):
        stripped = line.strip()
        if (
            stripped
            and not stripped.startswith("#")
            and stripped.startswith("http")
        ):
            url = unquote(stripped)
            if url in failed_set and url not in working_set:
                changes += 1
                continue
            # Working URL — keep as-is
            new_lines.append(line)
        else:
            # Already a comment, blank, section header — keep untouched
            new_lines.append(line)

    active_count = sum(
        1
        for line in new_lines
        if line.strip().startswith(("http://", "https://"))
    )
    has_summary = any(
        line.strip().startswith((
            "# Active URLs:",
            "# Total active:",
            "# Total commented (dead):",
            "# Total lines:",
            "# Grand total lines:",
        ))
        for line in new_lines
    )
    if changes or has_summary:
        cleaned: list[str] = []
        for line in new_lines:
            stripped = line.strip()
            if stripped.startswith("# Total commented (dead):"):
                continue
            if stripped.startswith("# Grand total lines:"):
                continue
            cleaned.append(line)
        total_lines = len(cleaned)
        for index, line in enumerate(cleaned):
            stripped = line.strip()
            if stripped.startswith("# Active URLs:"):
                cleaned[index] = f"# Active URLs: {active_count} (last validated)\n"
            elif stripped.startswith("# Total active:"):
                cleaned[index] = f"# Total active: {active_count}\n"
            elif stripped.startswith("# Total lines:"):
                cleaned[index] = f"# Total lines: {total_lines}\n"
            elif stripped.startswith("# Grand total lines:"):
                cleaned[index] = f"# Grand total lines: {total_lines}\n"
        atomic_write_text(filepath, "".join(cleaned))

    return changes


def validate_and_update(
    filepath: str | None = None,
    *,
    quiet: bool = False,
    track_status: bool = False,
) -> tuple[int, int]:
    """Validate all addon URLs and remove failing ones from the file.

    Failed URLs are deleted outright, not commented.  Returns
    ``(working_count, failed_count)``.
    """
    if filepath is None:
        from .paths import custom_addons_path
        filepath = str(custom_addons_path())
    print()
    print(f"\033[96m🛠  Validate addons\033[0m")
    if not quiet:
        print(f"  File: {filepath}")

    working, failed = validate_all_addons(filepath, quiet=quiet)
    changes = update_addons_file(filepath, working=working, failed=failed)

    from py_stremio.storage.compat import use_sqlite

    if use_sqlite() or track_status:
        from py_stremio.storage.db import init_db
        from py_stremio.storage.repositories import AddonRepo

        init_db()
        for url in working:
            AddonRepo.mark_tested_working(url)
        for url in failed:
            AddonRepo.mark_failed(url, "validation failed")

    if changes:
        print(f"  Removed {changes} non-working URL(s) from {filepath}")

    if not failed:
        print(f"\n  \033[92m✓ All {len(working)} addon(s) working\033[0m")
    else:
        print(
            f"\n  \033[93m{len(working)} working, "
            f"{len(failed)} failed "
            f"({changes} removed from {filepath})\033[0m"
        )

    return len(working), len(failed)


def _check_active_addon(addon) -> bool:
    """Check the registered provider's actual manifest or stream endpoint."""
    try:
        try:
            url = addon.get_url(getattr(addon, "api_key", None))
        except TypeError:
            url = addon.get_url()
        parsed = urlsplit(url)
        path = parsed.path.rstrip("/")
        if not path.endswith("/manifest.json"):
            path = f"{path}/manifest.json"
        response = httpx.get(
            urlunsplit((parsed.scheme, parsed.netloc, path, parsed.query, "")),
            timeout=VALIDATION_TIMEOUT,
            headers={"User-Agent": "Stremio/4.4.168", "Accept": "application/json"},
            follow_redirects=True,
        )
        if response.is_success:
            manifest = response.json()
            if isinstance(manifest, dict) and any(key in manifest for key in ("id", "name", "resources", "types")):
                return True
        return bool(addon.get_streams(TEST_TYPE, TEST_ID))
    except Exception:
        return False


def _active_url_identity(url: str) -> str:
    parsed = urlsplit(url)
    path = parsed.path.rstrip("/")
    if path.endswith("/manifest.json"):
        path = path.removesuffix("/manifest.json").rstrip("/")
    return urlunsplit((parsed.scheme, parsed.netloc, path, parsed.query, ""))


def validate_active_addons(
    *,
    on_progress: Callable[[str, int, int, bool], None] | None = None,
) -> tuple[int, int]:
    """Validate every provider currently registered and disable unavailable ones."""
    from py_stremio.components.addons.factory import create_addon_manager
    from py_stremio.components.addons.management import list_installed, uninstall
    from py_stremio.components.addons.official_addons import list_official_addons, set_official_addon_state
    from py_stremio.storage.catalog import disable_addon, upsert_addon
    from py_stremio.storage.db import init_db

    init_db()
    providers = create_addon_manager().addons
    if not providers:
        return 0, 0
    installed_by_url = {
        _active_url_identity(descriptor["transport_url"]): descriptor
        for descriptor in list_installed()
    }
    official = {_active_url_identity(item['transport_url']): item['id'] for item in list_official_addons()}
    results: dict[int, bool] = {}
    with ThreadPoolExecutor(max_workers=min(VALIDATION_CONCURRENCY, len(providers))) as executor:
        futures = {executor.submit(_check_active_addon, addon): addon for addon in providers}
        for done, future in enumerate(as_completed(futures), start=1):
            addon = futures[future]
            try:
                working = future.result()
            except Exception:
                working = False
            results[id(addon)] = working
            if on_progress is not None:
                try:
                    on_progress(getattr(addon, "name", "add-on"), done, len(providers), working)
                except Exception:
                    pass

    working_count = 0
    failed_count = 0
    for addon in providers:
        if results.get(id(addon), False):
            working_count += 1
            continue
        url = getattr(addon, 'transport_url', None) or addon.get_url(None)
        official_id = official.get(_active_url_identity(url))
        if official_id:
            set_official_addon_state(official_id, enabled=False)
            failed_count += 1
            continue
        descriptor = installed_by_url.get(_active_url_identity(url))
        if descriptor:
            uninstall(descriptor["instance_id"])
        if not disable_addon(url):
            upsert_addon(url, status="disabled", error="validation failed")
        failed_count += 1
    return working_count, failed_count
