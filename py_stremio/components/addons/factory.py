"""Addon manager construction helpers."""
from pathlib import Path
from urllib.parse import unquote, urlparse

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


def load_addons_from_file(filepath: str | Path | None = None) -> list[str]:
    """Load addon URLs from file."""
    filepath = filepath or custom_addons_path()
    try:
        with open(filepath, "r") as f:
            return [unquote(line.strip()) for line in f if line.strip() and not line.startswith("#")]
    except FileNotFoundError:
        return []


def _addon_identity(url: str) -> str:
    """Return a dedupe identity for base URLs and final manifest URLs."""
    return unquote(url.strip()).rstrip("/").removesuffix("/manifest.json")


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


def _is_covered_by_builtin(url: str, manager: AddonManager) -> bool:
    """Check if a URL from addons/addons.txt is already covered by a built-in addon.

    Uses host (netloc) comparison so that Torrentio variants etc. loaded
    from file are skipped in favour of the built-in class, which handles
    RD key injection correctly.
    """
    url_clean = url.rstrip("/").replace("/manifest.json", "")
    parsed = urlparse(url_clean)

    for addon in manager.addons:
        addon_clean = addon.get_url(None).rstrip("/")
        addon_parsed = urlparse(addon_clean)
        if parsed.netloc == addon_parsed.netloc:
            return True
    return False


def _apply_api_key(manager: AddonManager, api_key: str | None) -> None:
    for addon in manager.addons:
        addon.api_key = api_key


def _remove_disabled_addons(manager: AddonManager) -> None:
    """Keep explicitly removed addon URLs out of all future searches."""
    from py_stremio.components.stremio.stremio_url import normalize_manifest_url
    from py_stremio.storage.catalog import get_disabled_addon_urls
    from py_stremio.components.addons.official_addons import list_official_addons

    try:
        disabled = {normalize_manifest_url(url) for url in get_disabled_addon_urls()}
        from py_stremio.components.addons.management import list_installed

        installed = {normalize_manifest_url(item["transport_url"]) for item in list_installed()}
        disabled.update(
            normalize_manifest_url(item["transport_url"])
            for item in list_official_addons()
            if not item["installed"] or not item["enabled"]
        )
    except Exception:
        return
    if disabled:
        manager.addons = [
            addon for addon in manager.addons
            if normalize_manifest_url(_addon_url(addon)) not in disabled
            or normalize_manifest_url(_addon_url(addon)) in installed
        ]


def create_addon_manager() -> AddonManager:
    """Create and configure addon manager with all available addons.

    Strategy:
      1. Always register built-in addons (Torrentio, MediaFusion, Comet,
         etc.) — they handle RD key injection in their own get_url().
      2. Supplement with addons from addons/stremio.txt and addons/addons.txt
         already covered by built-ins.
      3. Apply the RD key from settings to every addon.
    """
    api_key = settings.REAL_DEBRID_API_KEY
    manager = AddonManager()

    # 1. Always register built-in addons (correct RD injection)
    _register_builtin_addons(manager)

    # 2. Supplement with file addons, skipping duplicates by host
    addon_urls = load_addon_urls()
    if addon_urls:
        skipped = 0
        for url in addon_urls:
            if _is_covered_by_builtin(url, manager):
                skipped += 1
                continue
            try:
                addon = UrlAddon(url)
                addon.api_key = api_key
                manager.register(addon)
            except Exception as exc:
                from py_stremio.components.errors.error_logger import log_error

                log_error("load_addon_from_file", exc, url)
        file_total = len(addon_urls) - skipped
        if file_total:
            print(f"    Loaded {file_total} addon(s) from addon file(s)"
                  f" ({skipped} skipped, covered by built-in)")
        else:
            print(f"    All {skipped} addon(s) from addon file(s) covered by built-ins — skipped")

    # 3. Apply the RD key to all addons
    _apply_api_key(manager, api_key)
    from py_stremio.components.addons.management import list_installed
    from py_stremio.components.addons.official_addons import list_official_addons

    registered_urls = {_addon_url(addon) for addon in manager.addons}
    for descriptor in list_installed():
        url = descriptor["transport_url"]
        resources = descriptor["manifest"].get("resources", [])
        supports_streams = any(
            resource == "stream" if isinstance(resource, str) else isinstance(resource, dict) and resource.get("name") == "stream"
            for resource in resources
        )
        if supports_streams and url not in registered_urls:
            manager.register(UrlAddon(url))
            registered_urls.add(url)
    registered_identities = {_addon_identity(url) for url in registered_urls}
    for descriptor in list_official_addons():
        if descriptor["id"] == "local-files" or not descriptor["installed"] or not descriptor["enabled"]:
            continue
        resources = descriptor["manifest"].get("resources", [])
        supports_streams = any(
            resource == "stream" if isinstance(resource, str) else isinstance(resource, dict) and resource.get("name") == "stream"
            for resource in resources
        )
        url = descriptor["transport_url"]
        identity = _addon_identity(url)
        if supports_streams and identity not in registered_identities:
            manager.register(UrlAddon(url))
            registered_identities.add(identity)
    for url in load_stremio_import_urls():
        addon = UrlAddon(url)
        addon.api_key = api_key
        identity = addon.get_url(None).rstrip("/").removesuffix("/manifest.json")
        if identity not in registered_identities:
            manager.register(addon)
            registered_identities.add(identity)
    _remove_disabled_addons(manager)
    return manager


def create_addon_manager_from_urls(urls: list[str]) -> AddonManager:
    """Create addon manager from specific URLs."""
    manager = AddonManager()
    api_key = settings.REAL_DEBRID_API_KEY

    for url in urls:
        try:
            addon = UrlAddon(url)
            addon.api_key = api_key
            manager.register(addon)
        except Exception as exc:
            from py_stremio.components.errors.error_logger import log_error

            log_error("create_manager_from_urls", exc, url)

    _remove_disabled_addons(manager)
    return manager


def search_addons(type_: str, id_: str, max_addons: int = 3) -> list[StreamInfo]:
    """Search all addons for streams."""
    manager = create_addon_manager()
    return manager.search_all(type_, id_, max_addons)
