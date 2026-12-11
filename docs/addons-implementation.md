# Add-on management implementation note

- UI: extend the existing Vite/React dashboard shell and FastAPI API; no new
  frontend framework or server is introduced.
- Persistence authority: local SQLite, scoped to the existing local installation
  (the dashboard currently has no Stremio account/profile collection gateway).
  Existing addon-health and disabled-addon records remain intact. Official base
  addon enablement/removal state is stored separately from local addon records.
- Provider integration: installed manifest URLs are added to the existing addon
  manager, so stream-capable add-ons participate in normal source search. The
  page also lists providers already active in that manager, including built-ins
  and entries from the existing addon inventory files.
- The Add-ons page validation action runs the existing inventory validator and
  checks each remaining active provider's manifest, falling back to a stream
  probe when the manifest is unavailable. Failed providers are disabled in the
  active registry; manually installed failed descriptors are removed.
- Official base addons come from Stremio's current v2 official descriptor
  collection, documented in `docs/addons.md`. Community discovery is not
  configured; no fabricated community catalog is shown.
- Runtime support includes registered stream resources, Cinemeta metadata, and
  OpenSubtitles v3 fetching. Generic catalog/meta routes, YouTube channel
  catalogs, and the Stremio Local Files HTTP protocol are not implemented;
  py-stremio's own Library scanner handles local media.
- Limitations: other resources declared by a manifest are shown but not claimed
  as functional unless a py-stremio adapter exists.
  Third-party configuration pages, verified share links, remote collection sync,
  encrypted URL storage, and profile switching are not provided by the existing
  infrastructure and are not claimed as supported.
- Configured transport URLs are stored in the local SQLite database, which the
  existing storage layer creates with owner-only permissions; values are not
  encrypted at rest. Treat configured URLs as secrets and protect the host.
- The preview fetcher requires HTTPS, rejects userinfo/nonstandard ports and
  non-public DNS results, checks redirects, and caps body size/time. DNS answers
  are not pinned to the HTTP connection, so this is not a hardened SSRF boundary
  for an API exposed to untrusted remote users. Keep the dashboard on a trusted,
  single-user network until an egress policy can enforce address pinning.
