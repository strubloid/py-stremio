# Stremio addon inventory

The repository did not contain `docs/addons.md`; this file records the verified
baseline used by the Add-ons page.

## Source and classification

The baseline is the current `@stremio/stremio-official-addons` v2 descriptor
collection (`addons.json`), checked on 2026-12-08. The collection marks each
entry `official`; its trusted `flags.protected` value identifies entries which
cannot be removed. The entries below are defaults, not display-only mock data.

| Protected Stremio base addon | Manifest ID | Version | Resources |
|---|---|---:|---|
| Cinemeta | `com.linvo.cinemeta` | 3.0.14 | catalog, meta, addon_catalog |
| Local Files (without catalog support) | `org.stremio.local` | 1.10.0 | meta, stream |

The other official descriptors are also part of the Stremio source. Upstream
marks them removable; they are not protected base entries:

| Official addon | Manifest ID | Version | Resources |
|---|---|---:|---|
| YouTube | `com.linvo.stremiochannels` | 1.30.7 | catalog, meta |
| WatchHub | `org.stremio.watchhub` | 1.15.0 | stream |
| Public Domain Movies | `org.stremio.pubdomainmovies` | 1.0.0 | catalog, stream |
| OpenSubtitles v3 | `org.stremio.opensubtitlesv3` | 1.0.0 | subtitles |

This follows the upstream v2 collection; the legacy v1 collection also lists
OpenSubtitles v1, which is not present in the current v2 package and is not
added as an extra default.

## Page filters

- **All** combines Stremio-sourced entries, built-in providers, and manual/local
  entries.
- **Stremio** shows the official descriptors and the user's credential-free
  exported Stremio URLs. Protected official entries and imported export entries
  can be enabled/disabled but not removed from this page.
- **Built-in** shows providers registered from py-stremio's own provider classes.
- **Manual** shows descriptors added through **Add addon** and entries in
  `addons/addons.txt`.
- **Installed / Disabled / Available** describes state, independently of source;
  it is shown as a neutral status label, not as a source color.

Credential-free URLs from the user's supplied export are kept in the
gitignored, owner-only `addons/stremio-imports.txt`. Addon URLs that embed keys
or other private configuration are not put in that file: use **Add to Stremio**
in the manual preview flow instead. Their full configured URL is hidden in the
details dialog until **Reveal configured URL** is selected.

**Export** downloads a versioned JSON backup containing Stremio enablement,
Stremio-import URLs, `addons/addons.txt`, local addon descriptors, and disabled
provider state.
**Import** validates the backup and replaces those user-managed lists in one
confirmed operation; built-in provider definitions and the media library are
left alone. Exported JSON can contain configured URLs with credentials, so keep
the file private.

## Runtime support

Stream-capable official descriptors join the existing stream manager when
enabled. Cinemeta is already used for metadata and follows its enablement state;
OpenSubtitles v3 follows its state in the subtitle fetch path. This application
does not currently route YouTube channel catalogs, generic Stremio catalog and
meta resources, or the Local Files HTTP addon protocol. Local media remains
managed by py-stremio's Library scanner. These entries are listed with their
official capabilities, but unsupported resource types are not advertised as
working py-stremio routes.

## References

- [Current official addon descriptors (v2)](https://unpkg.com/@stremio/stremio-official-addons@latest/addons.json)
- [Official addon collection repository](https://github.com/Stremio/stremio-official-addons)
- [Stremio addon manifest contract](https://stremio.github.io/stremio-addon-sdk/api/responses/manifest.html)
- [Stremio HTTP protocol](https://github.com/Stremio/stremio-addon-sdk/blob/master/docs/protocol.md)
