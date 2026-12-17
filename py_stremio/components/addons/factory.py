"""Addon manager construction helpers."""
from hashlib import sha256
from pathlib import Path
from urllib.parse import urlsplit

from py_stremio.components.configs.app_settings import settings
from .base import UrlAddon
from .types.builtin_addons import (
    AIOStreamingAddon,
    AIOStreamsAddon,
    AkumaAddon,
    AnimeKitsuAddon,
    AnimeoAddon,
    AnimepaheAddon,
    AnimesSeasonAddon,
    AnimeStreamAddon,
    ArgentinaTVAddon,
    BrazucaTorrentsAddon,
    CinAddon,
    CineTorrentAddon,
    CometAddon,
    CometElfHostedAddon,
    CometNetAddon,
    EasyNewsPlusAddon,
    ConsumetAddon,
    DebridSearchAddon,
    DubbindoAddon,
    EinthusanAddon,
    FShareAddon,
    FTVStremioAddon,
    FenixFlixAddon,
    FigaroCorsoAddon,
    FlixStreamsAddon,
    FrostStreamAddon,
    GreekTVAddon,
    GuindexAddon,
    HDHubAddon,
    HanimeAddon,
    HiAnimeStreamsAddon,
    JackettioAddon,
    KnightCrawlerAddon,
    LatinMoviesAddon,
    MainelocalnewsAddon,
    MediaFusionAddon,
    MeteorAddon,
    MicoLeaoDubladoAddon,
    MyCineAddon,
    NebulaStreamsAddon,
    NoTorrentAddon,
    NucleusAddon,
    OnePaceAddon,
    OrionAddon,
    PeerflixAddon,
    RicosStremioAddon,
    SkyflixAddon,
    SootioAddon,
    StremifyAddon,
    StremThruAddon,
    StreamViXAddon,
    ThePirateBayPlusAddon,
    TorrentioAddon,
    TvVooAddon,
    TorrentioHindiAddon,
    TorrentioItalianAddon,
    TorrentioLiteAddon,
    TorrentioPortugueseAddon,
    TorrentioSortSeedersAddon,
    TorrentioSpanishAddon,
    TorrentsDBAddon,
    TorrinAddon,
    VidFastProAddon,
    VStremioAddon,
    WatchHubAddon,
    WatchioAddon,
    XtreamProAddon,
    YaStreamAddon,
    YouTubeProAddon,
    YtztvioAddon,
)
from .manager import AddonManager, _addon_url
from .models import StreamInfo
from .paths import custom_addons_path, stremio_addons_path, stremio_imports_path
from .stremio_directory import directory, manifest_url, supports_stream


def load_addons_from_file(filepath: str | Path | None = None) -> list[str]:
    """Load addon URLs from file."""
    filepath = filepath or custom_addons_path()
    try:
        with open(filepath, "r") as f:
            return [line.strip().split(' #', 1)[0].strip() for line in f
                    if line.strip() and not line.lstrip().startswith('#')]
    except FileNotFoundError:
        return []


def _addon_identity(url: str) -> str:
    """Return a dedupe identity for base URLs and final manifest URLs."""
    return manifest_url(url)


def load_addon_urls() -> list[str]:
    """Load clean addon URLs plus final Stremio manifest URLs.

    `addons/addons.txt` remains the editable clean-base source. `addons/stremio.txt` is a
    final-product file where each URL may point directly to `manifest.json`.
    Both are loaded, with duplicates removed by their queryable addon base.
    """
    urls: list[str] = []
    seen: set[str] = set()
    for filepath in (stremio_addons_path(), custom_addons_path()):
        for url in load_addons_from_file(filepath):
            identity = _addon_identity(url)
            if identity in seen:
                continue
            seen.add(identity)
            urls.append(url)
    return urls


def load_stremio_import_urls() -> list[str]:
    """Load user-exported Stremio URLs without decoding configured path data."""
    try:
        lines = stremio_imports_path().read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return []
    return [line.strip() for line in lines if line.strip() and not line.lstrip().startswith("#")]


def _register_builtin_addons(manager: AddonManager) -> None:
    """Register all built-in stream-providing addons."""

    # ── Torrentio family ──────────────────────────────────────────────────
    manager.register(TorrentioAddon())
    manager.register(TorrentioSortSeedersAddon())
    manager.register(TorrentioPortugueseAddon())
    manager.register(TorrentioSpanishAddon())
    manager.register(TorrentioItalianAddon())
    manager.register(TorrentioHindiAddon())
    manager.register(TorrentioLiteAddon())
    manager.register(TorrentsDBAddon())

    manager.register(MediaFusionAddon())
    manager.register(KnightCrawlerAddon())
    manager.register(CometAddon())
    manager.register(CometElfHostedAddon())
    manager.register(CometNetAddon())
    manager.register(CinAddon())
    manager.register(EasyNewsPlusAddon())
    manager.register(PeerflixAddon())
    manager.register(NucleusAddon())
    manager.register(OrionAddon())
    manager.register(DebridSearchAddon())
    manager.register(StremifyAddon())
    manager.register(JackettioAddon())
    manager.register(AIOStreamsAddon())
    manager.register(CineTorrentAddon())
    manager.register(TorrinAddon())
    manager.register(ThePirateBayPlusAddon())
    manager.register(StreamViXAddon())
    manager.register(FlixStreamsAddon())
    manager.register(FrostStreamAddon())
    manager.register(YtztvioAddon())
    manager.register(VidFastProAddon())
    manager.register(MyCineAddon())
    manager.register(NebulaStreamsAddon())

    # ── Comet-family addons (base64 config) ──────────────────────────────
    manager.register(MeteorAddon())
    manager.register(SootioAddon())

    # ── Brazilian / Portuguese ────────────────────────────────────────────
    manager.register(BrazucaTorrentsAddon())
    manager.register(HDHubAddon())

    # ── Anime ─────────────────────────────────────────────────────────────
    manager.register(AnimeKitsuAddon())
    manager.register(AkumaAddon())
    manager.register(AnimepaheAddon())
    manager.register(AnimeoAddon())
    manager.register(OnePaceAddon())
    manager.register(HanimeAddon())
    manager.register(AnimesSeasonAddon())
    manager.register(HiAnimeStreamsAddon())
    manager.register(AnimeStreamAddon())
    manager.register(YaStreamAddon())

    # ── Free hosters / no-debrid ──────────────────────────────────────────
    manager.register(WatchHubAddon())
    manager.register(SkyflixAddon())
    manager.register(ArgentinaTVAddon())
    manager.register(GreekTVAddon())
    manager.register(XtreamProAddon())
    manager.register(AIOStreamingAddon())
    manager.register(WatchioAddon())
    manager.register(TvVooAddon())

    # ── Regional ──────────────────────────────────────────────────────────
    manager.register(LatinMoviesAddon())
    manager.register(RicosStremioAddon())
    # manager.register(KinopubAddon())  # removed 2026-06 — Russian-only
    manager.register(FTVStremioAddon())
    manager.register(FigaroCorsoAddon())
    manager.register(EinthusanAddon())
    manager.register(VStremioAddon())
    manager.register(DubbindoAddon())
    manager.register(MainelocalnewsAddon())
    manager.register(FenixFlixAddon())
    manager.register(MicoLeaoDubladoAddon())

    # ── Other backends ────────────────────────────────────────────────────
    manager.register(NoTorrentAddon())
    manager.register(StremThruAddon())
    manager.register(GuindexAddon())
    manager.register(YouTubeProAddon())
    manager.register(FShareAddon())
    manager.register(ConsumetAddon())


def stremio_sources(*, include_available: bool = False) -> list[dict]:
    """Merge by transport, since one host or manifest ID can have several configurations."""
    from .management import list_installed
    from .experimental import load_experimental_urls
    from .official_addons import list_official_addons
    from py_stremio.storage.catalog import get_disabled_addon_urls
    from py_stremio.storage.db import init_db

    init_db()
    catalog = directory()
    disabled = {manifest_url(url) for url in get_disabled_addon_urls()}
    official = {manifest_url(d['transport_url']): d for d in list_official_addons()}
    saved = {manifest_url(d['transport_url']): d for d in list_installed()}
    adapters = AddonManager()
    _register_builtin_addons(adapters)
    providers = {}
    for provider in adapters.addons:
        clean = provider.base_url if isinstance(provider, HDHubAddon) else _addon_url(provider)
        providers.setdefault(manifest_url(clean), provider)
    imported = {manifest_url(url) for url in load_stremio_import_urls()}
    urls = dict.fromkeys([*official, *saved, *providers, *map(manifest_url, load_addon_urls()), *sorted(imported)])
    installed = set(urls)
    experimental = set(map(manifest_url, load_experimental_urls())) - installed
    urls.update(dict.fromkeys(sorted(experimental)))
    if include_available:
        urls.update(dict.fromkeys(catalog))

    sources = []
    for url in urls:
        parts = urlsplit(url)
        if not parts.hostname or parts.scheme not in ('http', 'https') or parts.username is not None:
            continue
        base = official.get(url, {})
        record = saved.get(url, {}) if not base else {}
        provider = providers.get(url) or UrlAddon(url)
        manifest = base.get('manifest') or record.get('manifest') or catalog.get(url)
        key = sha256(url.encode()).hexdigest()[:32]
        if not manifest:
            manifest = {
                'id': f'stremio.{key}', 'name': provider.name, 'types': ['movie', 'series'],
                'resources': ['stream'], 'behaviorHints': {'configurationRequired': False, 'configurable': False},
            }
        if not provider.enabled and not record:
            manifest = {**manifest, 'behaviorHints': {'configurable': True, 'configurationRequired': True}}
        is_installed = base.get('installed', url in installed or url in experimental)
        enabled = is_installed and base.get('enabled', url not in disabled)
        provider.transport_url = url
        provider.manifest = manifest
        provider.name = manifest['name']
        provider.enabled = enabled
        if isinstance(provider, UrlAddon) and url not in official and (parts.query or parts.path != '/manifest.json'):
            provider.source_ref = f'stremio:{key}'
        else:
            provider.source_ref = url.removesuffix('/manifest.json')
        if parts.scheme == 'https' and (not provider.source_ref.startswith('stremio:') or url in providers):
            provider.api_key = settings.REAL_DEBRID_API_KEY
        sources.append({
            'instance_id': f"stremio:{base['id']}" if base else record.get('instance_id', key),
            'transport_url': url, 'manifest': manifest, 'provider': provider,
            'official': bool(base), 'managed': bool(record),
            'public': url in catalog or bool(base), 'protected': base.get('protected', False),
            'removable': base.get('removable', bool(record)), 'runtime_note': base.get('runtime_note'),
            'installed': is_installed, 'enabled': enabled, 'experimental': url in experimental,
        })
    return sources


def create_addon_manager() -> AddonManager:
    manager = AddonManager()
    for source in stremio_sources():
        source['provider'].experimental = source['experimental']
        if source['enabled'] and source['instance_id'] != 'stremio:local-files' and supports_stream(source['manifest']):
            manager.register(source['provider'])
    return manager


def create_addon_manager_from_urls(urls: list[str]) -> AddonManager:
    """A cached or selected provider must still be installed and enabled."""
    manager = create_addon_manager()
    active = {_addon_url(addon): addon for addon in manager.addons}
    requested = dict.fromkeys(url.rstrip('/').removesuffix('/manifest.json') for url in urls)
    manager.addons = [active[url] for url in requested if url in active]
    return manager


def search_addons(type_: str, id_: str, max_addons: int = 3) -> list[StreamInfo]:
    """Search all addons for streams."""
    manager = create_addon_manager()
    return manager.search_all(type_, id_, max_addons)
