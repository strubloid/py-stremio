# Calendar-driven episode downloads

## Goal

Make the release calendar the source of *episode candidates* for series downloads, so a user does not have to rescan the media folders just to discover that an episode aired. A refresh should catch up episodes released today and earlier that are still outstanding. The calendar must show whether each release is downloaded, pending, unavailable, or needs attention.

This is a design proposal, not an implementation. The key safety rule is that calendar metadata and download completion are different facts and must have separate persistence semantics.

## Current behavior and constraints

- `py_stremio/services/calendar.py` fetches dated episode metadata from Cinemeta into `calendar_episodes`, keyed uniquely by `(series_id, season, episode)`.
- Calendar refresh currently deletes all rows for a series and inserts the provider response. It therefore cannot safely hold durable per-episode download status: provider omissions, corrections, or refresh failures could destroy that status.
- `calendar_sync` records a refresh timestamp, while `CalendarPage` displays only releases and date information. Calendar rows currently have no downloaded status.
- `DownloadService.run()` gets runnable folders through the scanner when no explicit folders are supplied. `EnsureFreshService` also scans folder inventory, but it already has SQLite catalog inventory and mtime-based syncing to avoid a full inventory read when unchanged.
- `process_season_folder()` and `download_stream_to_file()` own stream search, retry, partial-file, validation, and final-file promotion. A download should be credited only after this existing path reports success and its final file is verified/persisted.
- The SQLite catalog (`series`, `seasons`, `files`, `attempts`) and filesystem are already part of the workflow. Do not replace those identities with title/date keys or use the calendar provider as proof that a file exists.

## Recommended model: schedule cache plus episode ledger

Keep `calendar_episodes` as a replaceable metadata cache and introduce durable per-episode tracking, either as a dedicated `calendar_episode_state` table or equivalent catalog state. Prefer a separate table so provider refresh remains an independent, atomic cache operation.

Suggested logical identity:

```text
(series_id, season, episode)
```

This matches the existing unique calendar key and is stable across schedule-date/title changes. Do not key by release date, episode title, or calendar row `id`, because providers may revise all three. Store a foreign key to series if practical and enforce a unique constraint on the logical identity.

Suggested state fields:

| Field | Meaning |
|---|---|
| `status` | `pending`, `downloading`, `downloaded`, `failed`, `unavailable`, or `needs_review` |
| `first_seen_at` / `last_seen_at` | When the schedule first/latest reported this episode |
| `released_at` | Latest known UTC release timestamp |
| `completed_at` | Time a valid final file was confirmed |
| `file_rel_path` | Relative path of the confirmed final file, nullable |
| `attempt_count` / `last_error` | Retry/reporting context, with secrets redacted |
| `updated_at` | Last state transition time |

The calendar endpoint should join the cache and ledger and expose an explicit status. Missing ledger rows mean `pending`; they should not require a speculative write during a read request. Keep the calendar's upstream metadata intact even if the ledger says downloaded.

## Reconciliation rules

1. **Refresh schedule data non-destructively.** Fetch into memory first; if the provider fails (`None`, timeout, malformed payload), retain the previous cache and last-successful refresh timestamp. On success, validate entries, then upsert metadata in one transaction. Never clear download-state rows during refresh.
2. **Upsert by episode identity.** Schedule changes update `release_at`, title, overview, and thumbnail. Reappearance updates `last_seen_at`. An episode omitted from the newest response is not proof that it was deleted; preserve its ledger/history and mark schedule presence separately if desired.
3. **Use UTC release timestamps directly.** An episode is eligible as soon as its normalized release timestamp is reached. The catalog release date is an eligibility hint, not a guarantee that a provider has a stream available.
4. **Catch up all overdue releases.** Candidate selection includes every non-downloaded eligible episode with `released_at <= now`, including previous dates. It must not only consider “today”. Use a bounded lookback for the *schedule refresh query* only if the provider supports it; never age out pending ledger entries. The current month reload must also carry forward earlier pending episodes from prior months.
5. **Confirm against disk before claiming completion.** Before queueing, reconcile pending candidates against indexed files and, when needed, inspect the expected season folder. A valid matching existing file transitions to downloaded without network work. A `.part` file, failed attempt, or mere stream resolution does not count.
6. **Confirm after download.** Transition to downloaded only after the existing download pipeline has successfully promoted and validated the final file, then store its relative path and completion time. If DB persistence fails after the file is complete, a subsequent inventory reconciliation should repair the ledger from the file rather than redownload it.
7. **Handle human/file changes conservatively.** If a previously downloaded file is missing or no longer valid, move the state back to pending (or `needs_review` if the file was moved ambiguously). Never silently treat a removed file as still downloaded. Keep the catalog's existing inventory reconciliation authoritative for current disk contents.
8. **Make duplicate work impossible.** The candidate query excludes `downloaded` and active `downloading` records. Claim work with a conditional update/transaction so simultaneous UI/cron jobs cannot enqueue the same episode. Use a lease/started timestamp for `downloading`; recover expired leases to pending/failed after a crash.
9. **Record outcome per episode.** Failure leaves the item retryable, records a concise error and attempt time, and does not block other releases. Do not mark `unavailable` merely because no addon has a stream today; reserve it for authoritative catalog information, or expose “no source found” as a retryable failed state.
10. **Respect existing user controls.** Disabled or watched seasons stay excluded as they are today. Manual episode download remains supported and should update the same ledger after success. Existing series/season identity and duplicate-season selection rules remain in effect.

## Refresh and download flow

Recommended `Update library` / download behavior:

```text
1. Ensure library catalog identities are current (existing scan/catalog sync path).
2. Refresh Cinemeta schedule for tracked series if stale; force-refresh current month on explicit Update library.
3. Reconcile scheduled episodes with known on-disk inventory; update completion ledger.
4. Select all released, non-downloaded episodes, including overdue episodes.
5. Claim each candidate; enqueue normal episode download work with explicit season + episode.
6. On success, validate final file and atomically mark downloaded; on failure, persist retryable failure.
7. Refresh the calendar/API response so status changes appear without a page reload.
```

The existing calendar source `get_series_calendar_episodes()` currently returns all dated videos exposed by Cinemeta. Fetch it on explicit update for tracked series, but avoid repeatedly hitting Cinemeta for every download. Keep the normal freshness TTL for automatic checks and make manual refresh bypass it. Force-refresh should mean “fetch upstream now”, not “delete known episodes”.

The selector should query persistent ledger/cache data, not infer what to download from folder naming or `episode_count`. The folder is still the destination and the existing media inventory remains necessary to verify files; the change is to stop using a fresh whole-library folder scan as the *discovery mechanism* for new releases. Catalog identity setup and missing/deleted-folder detection still need an explicit reconciliation path.

### Important boundary: metadata availability

Cinemeta may omit dates, revise dates, expose only some episodes, or return a response that is syntactically valid but incomplete. Therefore:

- Treat the calendar as the authoritative candidate feed only for episodes it reports, not as a complete season manifest.
- Continue supporting configured/manual episodes and existing `available_episodes` for non-calendar or undated cases. Calendar-driven mode should not delete or rewrite those config values.
- Never interpret a successful empty response as proof that every cached future/pending episode is canceled. Preserve known ledger entries and decide explicitly whether a schedule snapshot is complete before pruning display-only rows.
- Show last successful refresh time and stale/error indication so “no calendar entries” is not confused with “no episodes exist”.

## Download state transitions

```text
pending ──claim──> downloading ──verified final file──> downloaded
   ▲                    │
   │                    ├──retryable failure/crash──> failed ──retry──> pending
   │                    └──cancel/shutdown──────────> pending
downloaded ──file missing/invalid──> pending (or needs_review)

pending ──authoritative unavailable metadata──> unavailable
any state ──conflicting identity/file evidence──> needs_review
```

Use one transaction for each state transition. The filesystem cannot participate in the SQLite transaction, so order operations to be recoverable: promote/validate the file first, then persist downloaded; on restart reconcile files before queuing. A crash between those steps should cause a local file match to repair state, not trigger a second download.

## Month behavior

- When the calendar page opens, load the selected month from cache as today.
- When the user explicitly updates the library, refresh current-month schedules for all eligible tracked series (and any provider-required adjacent range), then query all outstanding releases up to now—not just items whose release date falls inside the current month.
- Preserve older overdue ledger entries even when the user navigates to another month. Calendar month navigation is a view filter, never a state-retention boundary.
- To prevent missing an episode released near a month boundary, refresh the current month plus the previous month on update. If using provider feed data with no date-range filter, reconcile all returned entries and retain all pending records independent of month.
- Download eligibility is based on the release timestamp, not the client’s local calendar month. UI grouping uses local dates only for display.

## API and UI implications

Extend `/api/calendar` events with `status`, `completed_at`, and optionally `file_exists`/retry metadata suitable for display. Do not return filesystem absolute paths or raw exceptions. Keep existing fields and types backward compatible where possible.

The calendar agenda should visibly distinguish at least:

- **Downloaded** — verified file exists (completed badge/check).
- **Available to download** — released, overdue, not completed.
- **Upcoming** — release timestamp is in the future.
- **Retry needed** — previous attempt failed; expose a deliberate retry action if the page supports actions.
- **Schedule stale** — calendar refresh has failed/staled; do not imply the title has no releases.

The library update action should report schedule refresh, candidates found, successful downloads, failures, and skipped/already-present items. A page refresh/poll should show the stored ledger state, not derive a temporary success from the job output.

## Safe rollout

1. Add schema migration for the ledger and indexes. Preserve `calendar_episodes` and all existing catalog/config/state files. Make migration additive and idempotent.
2. Backfill `downloaded` states from catalog `files`/existing filesystem inventory only when a season/episode match is unambiguous and the file passes the project's existing completed-file validation. Leave uncertain cases pending; do not assume an episode is downloaded from a high `current_episode_download` counter.
3. Add tests around pure eligibility/reconciliation behavior and database state transitions before wiring automatic downloads.
4. First ship calendar status display and read-only candidate preview. Compare proposed candidates with the current scan-based download list; log/report differences without starting duplicate downloads.
5. Enable calendar candidate selection for an explicit update action; retain existing folder/config fallback for episodes absent from the calendar.
6. Only after several reliable runs should calendar selection become the default scheduled download source. Keep the ability to re-run folder inventory reconciliation independently.

## Required regression scenarios

- A release today and a release from several days ago are both queued when not downloaded.
- A downloaded event remains downloaded after a successful refresh, changed date/title, provider omission, or failed refresh.
- A failed stream attempt remains retryable and is not marked downloaded.
- A valid existing file is reconciled as downloaded without network access; `.part`, tiny, or invalid files are not.
- A crash after final-file promotion but before DB update is repaired from inventory on next run.
- Two simultaneous update/download jobs cannot claim the same episode.
- Disabled/watched season, season/episode number zero, duplicate calendar records, malformed dates, timezone offsets, and month/year boundaries are handled safely.
- An episode whose release date moves into the future returns to upcoming if it has not downloaded; a previously verified download remains complete unless its file is missing/invalid.
- A new series or missing season folder is handled without silently dropping calendar candidates or writing outside the configured library root.
- The old config-driven/manual download path still works for episodes not supplied by the calendar.

## Acceptance criteria

- Explicit library update refreshes the current month's release schedule and discovers eligible overdue episodes without requiring a rescan solely to notice new episode numbers.
- Every candidate has a durable, queryable status keyed by series/season/episode.
- “Downloaded” always means a validated final file was found or produced, and can be repaired from disk after a crash.
- Refreshes cannot erase completion history; failures cannot masquerade as empty schedules or successful downloads.
- Re-running update is idempotent: already-downloaded episodes are not downloaded again, and concurrent runs cannot duplicate work.
- Manual/config-driven download and filesystem inventory reconciliation continue to work as fallback and verification mechanisms.

## Repository touchpoints

Likely implementation areas:

- `py_stremio/services/calendar.py` — safe cache upsert, refresh freshness, candidate query/reconciliation.
- `py_stremio/storage/db.py` — additive schema migration and constraints/indexes.
- `py_stremio/storage/catalog.py` and `services/ensure.py` — inventory/file reconciliation integration.
- `py_stremio/services/download.py` and `components/download/processing.py` — explicit episode task input and confirmed completion callback.
- `py_stremio/api/main.py` — update job orchestration and calendar event status fields.
- `ui/react/src/calendar/CalendarPage.tsx` — status presentation and update/retry affordance.
- `tests/` — database migrations, calendar refresh/reconciliation, job concurrency, and download outcome behavior.

Keep responsibilities narrow: calendar service decides eligibility and state, download processing decides whether a file genuinely succeeded, and inventory reconciliation repairs state from disk. Avoid making the API route itself responsible for database bookkeeping or letting the UI infer completion.
