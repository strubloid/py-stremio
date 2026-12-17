import json
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import httpx

from py_stremio.storage.db import get_db_path
from py_stremio.utils.atomic_write import atomic_write_text

CATALOG = 'https://stremio-addons.net/api/addon_catalog/all/stremio-addons.net.json'
SNAPSHOT = Path(__file__).with_suffix('.json')


def manifest_url(url: str) -> str:
    parts = urlsplit(url.strip())
    path = parts.path.rstrip('/').removesuffix('/manifest.json').rstrip('/')
    scheme = 'https' if parts.scheme == 'stremio' else parts.scheme
    return urlunsplit((scheme, parts.netloc.lower(), path + '/manifest.json', parts.query, ''))


def supports_stream(manifest: dict, kind: str | None = None, video_id: str | None = None) -> bool:
    if (manifest.get('behaviorHints') or {}).get('configurationRequired'):
        return False
    for resource in manifest.get('resources', []):
        if resource == 'stream':
            scope = manifest
        elif isinstance(resource, dict) and resource.get('name') == 'stream':
            scope = resource
        else:
            continue
        types = scope.get('types', manifest.get('types')) or []
        if kind and kind not in types:
            continue
        prefixes = scope.get('idPrefixes')
        if prefixes is not None and video_id and not any(
            isinstance(prefix, str) and video_id.startswith(prefix) for prefix in prefixes
        ):
            continue
        return True
    return False


def fetch_directory() -> dict[str, dict]:
    response = httpx.get(CATALOG, timeout=25)
    response.raise_for_status()
    result = {}
    for entry in response.json()['addons']:
        url = entry['transportUrl']
        parts = urlsplit(url)
        if (parts.scheme != 'https' or not parts.hostname or parts.username is not None
                or parts.port not in (None, 443) or not parts.path.endswith('/manifest.json')):
            continue
        data = entry['manifest']
        if not all(isinstance(data[k], str) and data[k] for k in ('name', 'id', 'version')):
            continue
        if not all(isinstance(data[k], list) for k in ('types', 'resources')):
            continue
        if not all(isinstance(t, str) for t in data['types']):
            continue
        if not all(isinstance(r, str) or isinstance(r, dict) and isinstance(r.get('name'), str)
                   for r in data['resources']):
            continue
        hints = data.get('behaviorHints') or {}
        manifest = {k: data[k] for k in ('id', 'name', 'version', 'types', 'resources', 'idPrefixes',
                                         'description', 'logo', 'background') if k in data}
        manifest['behaviorHints'] = {k: bool(hints.get(k)) for k in ('configurable', 'configurationRequired', 'adult')}
        result[manifest_url(url)] = manifest
    if not result:
        raise ValueError('Empty Stremio directory')
    return result


def cache_path() -> Path:
    return get_db_path().with_suffix('.stremio-directory.json')


@lru_cache(maxsize=2)
def _load(path: Path, modified: int) -> dict[str, dict]:
    return json.loads(path.read_text(encoding='utf-8'))


def directory() -> dict[str, dict]:
    path = cache_path()
    try:
        return _load(path, path.stat().st_mtime_ns)
    except (OSError, ValueError):
        return _load(SNAPSHOT, SNAPSHOT.stat().st_mtime_ns)


def directory_addon_name(url: str) -> str | None:
    return directory().get(manifest_url(url), {}).get('name')


def refresh_directory(path: Path | None = None) -> int:
    data = fetch_directory()
    if path is None and len(data) < len(directory()) // 2:
        raise ValueError('Incomplete Stremio directory')
    rows = [json.dumps(url) + ':' + json.dumps(value, ensure_ascii=False, separators=(',', ':'))
            for url, value in data.items()]
    atomic_write_text(path or cache_path(), '{\n' + ',\n'.join(rows) + '\n}\n')
    _load.cache_clear()
    return len(data)


if __name__ == '__main__':
    print(f'Bundled {refresh_directory(SNAPSHOT)} Stremio manifests')
