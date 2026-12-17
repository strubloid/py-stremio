# Stremio add-ons: catalog, configuration and download sources

## Using `/addons`

**All sources** combines existing installations and the community directory. Use
**Installed** to manage saved instances, **Available** to browse new ones and
**Disabled** to restore a provider. Search matches the provider name, manifest
ID, description, host, type and resource. Scroll inside the results or drag
the scrollbar to browse every match. The buttons beside **All types** switch
between Table, Grid and List. The browser remembers the layout across visits.
Selecting an add-on's name opens details.

1. For an ordinary add-on, choose **Install**, review the live manifest, then
   confirm. An expired preview must be requested again.
2. For a configurable add-on, choose **Configure** and then **Open [provider]
   settings**. In the new tab, choose your settings. On Torrentio, click
   **Copy Link** below Install. If another provider has no copy button, try
   right-clicking Install and choosing **Copy link address**. Clicking Install
   directly can launch the registered `stremio://` desktop application.
   Return to py-stremio, choose **Paste & preview**, check the provider and host,
   then select **Install in py-stremio**. If the browser blocks clipboard access,
   paste into **Private install link** and select **Preview**. The field masks
   personal configuration data. **Add add-on** also accepts a link you already
   copied. Use the generated HTTPS or `stremio://` manifest, not the settings URL.
3. Different configured URLs create separate installations. If replacing a
   configuration, disable the original after confirming the new one. **Needs
   setup** means that enabling the base entry alone cannot supply streams.
   Orion is an example: its public manifest requires configuration.
4. **Disable** excludes the instance from future searches and keeps it available
   for re-enabling. **Uninstall** in details removes a user installation. An
   underlying inventory entry can still appear as disabled. Official protected
   entries have separate state and cannot be uninstalled.
5. **Refresh** updates directory data. **Validate** checks active providers and
   the custom inventory and can remove failed installations or disable providers.
   Export a backup before cleanup. A backup can include personal configuration
   links; store it privately. Import replaces the saved collection and settings.

These are local py-stremio settings. They do not require a Stremio login or
sync installations with the desktop app.

## Canonical public data

The [community directory](https://stremio-addons.net/) publishes its own
[Stremio manifest](https://stremio-addons.net/api/manifest.json). Its
`addonCatalogs` entry provides type `all` and ID `stremio-addons.net`. Following
the [SDK catalog protocol](https://stremio.github.io/stremio-addon-sdk/api/requests/defineResourceHandler.html)
gives [the JSON feed](https://stremio-addons.net/api/addon_catalog/all/stremio-addons.net.json).
Each descriptor pairs `transportUrl` with `manifest`. Use the former for
requests and `manifest.name` for display. A hashed BeamUp subdomain is normal.
Do not infer that similarly named TMDB providers are interchangeable.

`py_stremio/components/addons/stremio_directory.py` consumes that feed directly.
The retired `/api/addons?page=…` endpoint and the separate CLI discovery
scraper in `components/collect/sources.py` are not part of this UI flow.
The feed can contain several instances per add-on; its size changes over time.
The public snapshot `stremio_directory.json` ships with the Python package.
Regenerate it from the repository root for a release:

```bash
python -m py_stremio.components.addons.stremio_directory
```

`POST /api/addons/refresh` writes the runtime snapshot next to the SQLite
database using the `.stremio-directory.json` suffix. Empty or substantially
truncated responses fail before replacing the cache. A missing cache falls
back to the bundled snapshot. Refreshing does not install the entire directory
or send a media request to every listed server.

## One registry

`factory.stremio_sources(include_available=True)` backs `GET /api/addons/installed`.
Every returned item has category and source `stremio`. The factory merges:

* `official_addons.py` and SQLite `stremio_addon_state` for official services;
* SQLite `installed_addons` for previously saved and newly confirmed manifests;
* existing Python provider adapters, which still handle specialized protocols;
* `addons/stremio.txt` (default installations), `addons/addons.txt` (local
  inventory), `addons/stremio-imports.txt` (personal imports), and
  `addons/experimental.txt` (fallback providers);
* remaining directory entries as available installations.

The canonical identity preserves the configured path, percent encoding and
query string, normalizing the host and final `/manifest.json`. A saved manifest
takes precedence over directory metadata for that instance. Legacy URLs without
metadata use the adapter name or host fallback and assume movie/series streaming.
Use a live preview and install to supply missing manifest data. The public
directory is a catalog, not a guarantee that a particular endpoint works.

### Toggle API and troubleshooting

Use the current `instance_id` from the list, never a cached hostname or a
previous process's active-provider ID. For non-official installed items send
`PUT /api/addons/installed/{instance_id}` with `{"enabled":false}` or
`{"enabled":true}`. Official entries use `PUT /api/addons/stremio/{addon_id}`
without the `stremio:` prefix. Verify the state with a fresh list request.

* **405, Allow: DELETE** means the server knows the path but lacks the PUT
  method. Check the API behind Vite, not just the browser bundle. Restart the
  backend when idle and reload `/addons` for fresh IDs. From `ui/react`, use
  `npm run stop-backend` and `npm run start-backend` for managed background
  processes. For foreground `npm run start-b`, stop it in its terminal and
  relaunch it. Foreground development defaults to Python reload unless overridden.
* **404** can mean a stale ID or a directory entry that has not been installed.
* **409** on install means the provider still requires setup. **410** means the
  five-minute preview expired. **422** indicates an invalid link or manifest,
  an unsupported host, or a failed request.

## Download routing and Real-Debrid

The [SDK manifest rules](https://stremio.github.io/stremio-addon-sdk/api/responses/manifest.html)
determine eligibility. `create_addon_manager()` selects enabled stream providers
that are ready to use. `video_providers()` applies type and ID-prefix filters.
String resources use the manifest's filters. A resource object can declare its
own types and prefixes. A movie-only provider should not receive series queries.
Catalog, metadata and subtitle-only add-ons do not appear as download servers.

Downloads, movie details and episode details all request
`GET /api/library/{movie|season}/{id}/sources/stream`. Seasons require
`?episode=N`. The API builds the video ID, publishes eligible providers, then
streams results as they complete. The picker groups streams by provider.
The Download button selects a server; the downloader applies quality, language
and episode matching within that server's results. It does not pin a specific
file. A provider returning zero usable streams will not have a download button.

The `addon_url` field can be a clean base URL or an opaque `stremio:` reference.
Pass it back unchanged to the download or re-download endpoint. The API checks
eligibility again before queueing. Cached and selected references are resolved
against the current registry, so disabling a source also blocks cached reuse.
Automatic searches keep experimental sources for the fallback stage. Explicit
selection skips unrelated preflight and fallback servers. A folder's verified
server cache is updated only after successful downloads.

For supported providers, the backend applies `REAL_DEBRID_API_KEY` at request
time through the matching adapter or URL configurer. Private configured links
can already contain provider-specific credentials. Preserve their encoded paths
and query strings. Never put a real key in the public snapshot, tests or issue
reports. The absence of a visible key in the picker is expected. For providers
with a custom account or encrypted configuration flow, use their setup page.

## Regression checks

```bash
pytest tests/test_stremio_official_addons.py tests/test_addon_management.py tests/test_api_sources.py tests/test_api_addons.py tests/test_addon_validator.py -q
```

Run `npm run build` from `ui/react`. For a browser check, disable an installed
provider, reload, check **Disabled**, and open a fresh source search. Re-enable
it and repeat with a supported movie or episode. If results are empty, check
the provider's setup flag, stream resource, media types, ID prefixes and the
title's IMDb ID before diagnosing the downloader.
