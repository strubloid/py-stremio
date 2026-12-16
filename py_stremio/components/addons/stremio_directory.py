"""Display names copied from the Stremio Addons community directory."""

from urllib.parse import urlsplit, urlunsplit

_DIRECTORY_NAMES = {
    "https://torrentio.strem.fun": "Torrentio",
    "https://anime-kitsu.strem.fun": "Anime Kitsu",
    "https://mediafusion.elfhosted.com": "MediaFusion | ElfHosted",
    "https://27a5b2bfe3c0-stremio-brazilian-addon.baby-beamup.club": "Mico-Leão Dublado 🇧🇷",
    "https://addon.notorrent2.workers.dev": "NoTorrent",
    "https://watchhub.strem.io": "WatchHub",
    "https://comet.feels.legal": "Comet | ElfHosted",
    "https://comet.elfhosted.com": "Comet | ElfHosted",
    "https://easynewsplus.elfhosted.com": "Easynews+",
    "https://jackettio.elfhosted.com": "Jackettio",
    "https://peerflix.mov": "Peerflix",
    "https://5a0d1888fa64-orion.baby-beamup.club": "Orion",
    "https://68d69db7dc40-debrid-search.baby-beamup.club": "Debrid Search",
    "https://150203dd784e-cinetorrent-addon.baby-beamup.club": "CineTorrent",
    "https://5db836ec3ef8-thepiratebay-ctl.baby-beamup.club": "ThePirateBay Catalog",
    "https://b89262c192b0-stremio-easynews-addon.baby-beamup.club": "Easynews+",
    "https://addon.peario.xyz": "Peario",
    "https://94c8cb9f702d-tmdb-addon.baby-beamup.club": "The Movie Database Addon",
    "https://7a625ac658ec-animeo.baby-beamup.club": "animeo",
    "https://animestream-addon.keypop3750.workers.dev": "AnimeStream",
    "https://2ecbbd610840-opensubtitles.baby-beamup.club": "opensubtitles.org subtitles by dexter21767",
    "https://2ecbbd610840-yifysubtitles.baby-beamup.club": "yifysubtitles subtitles by dexter21767",
    "https://opensubtitlesv3-pro.dexter21767.com": "opensubtitles PRO",
    "https://2ecbbd610840-podnapisi.baby-beamup.club": "podnapisi subtitles by dexter21767",
    "https://1fe84bc728af-imdb-catalogs.baby-beamup.club": "IMDB Catalogs",
    "https://1fe84bc728af-stremio-mdblist.baby-beamup.club": "MDBList",
    "https://61ab9c85a149-tmdb-collections.baby-beamup.club": "TMDB Collections",
    "https://72059fbbd1e5-stremio-addon-ratings.baby-beamup.club": "Ratings",
    "https://7a82163c306e-stremio-netflix-catalog-addon.baby-beamup.club": "Streaming Catalogs",
    "https://cinemeta.ratingposterdb.com": "Cinemeta (with ratings)",
    "https://serializd.almosteffective.com": "stremio-serializd",
    "https://stremio-simkl-backend.nktfh100.com": "Simkl Watchlists",
    "https://1fe84bc728af-rpdb.baby-beamup.club": "RPDB Catalogs",
    "https://7a82163c306e-rottentomatoes.baby-beamup.club": "Rotten Tomatoes",
    "https://1fe84bc728af-stremio-radios.baby-beamup.club": "Radios",
    "https://b89262c192b0-stremio-consumet-addon.baby-beamup.club": "Consumet",
    "https://dindz-addon.onrender.com": "Pinoy Movies",
    "https://mal-stremio.vercel.app": "MAL-Stremio Addon",
    "https://letterbot-main-rgvilis-projects.vercel.app": "letterboxed",
    "https://stremioaddon.vercel.app": "israel tv for stremio",
    "https://mubi2stremio.adiba.ro": "Mubi Catalog",
    "https://subtito.com": "Subtito",
    "https://56bca7d190fc-syncribullet.baby-beamup.club": "syncribullet",
    "https://2ecbbd610840-napflix.baby-beamup.club": "Napflix | Siesta Video Platform. by dexter21767",
    "https://ce8c71dcef3b-filtorrent.baby-beamup.club": "Filtorrent",
    "https://flixnest.app/flix-streams": "Flix-Streams",
    "https://liteaio.com": "LiteAIO",
    "https://addon.bettermetadata.com": "Better Metadata",
    "https://mytrakt.elfhosted.com": "MyTrakt Sync | ElfHosted",
    "https://stremio.yukistreams.xyz": "Yukistreams",
    "https://yastream.tamthai.de": "yastream",
}


def directory_addon_name(url: str) -> str | None:
    """Return the directory's current display name for a listed manifest URL."""
    parts = urlsplit(url)
    path = parts.path.rstrip("/")
    if path.endswith("/manifest.json"):
        path = path.removesuffix("/manifest.json").rstrip("/")
    identity = urlunsplit((parts.scheme, parts.netloc, path, "", ""))
    return _DIRECTORY_NAMES.get(identity)
