# RC.2 backup and restore API

The engineer-hosted bridge exposes two backup surfaces. They share one engine and one archive
format, but they have different callers and different authority:

| Surface | Caller | Transport | Authority |
|---|---|---|---|
| **MCP tools** | a credential the owner issued (`backup.*`, `restore.*` scopes) — the Owner Gateway's console, or the owner's own local backup tool | `POST /mcp`, `Authorization: Bearer <client token>` | the credential's scopes, its platform grant, and a single-use owner approval for the operations named below |
| **Service routes** | the Owner Gateway Worker only | `POST /api/ai/backups…` with the header `x-owner-service-key` | the owner service credential (`OWNER_SERVICE_KEY`, 24+ chars), configured on this machine by the owner |

Neither surface accepts an owner master token or a signing key: those never exist on this
machine (see `docs/INTEGRATION-BOUNDARY.md`). Nothing here reads the owner's Cloudflare D1
database, and no route below writes a backup to it — the archive stays on the engineer's disk
and leaves only through a single-use download link.

Generated from `ai_bridge/backup_api.py` (`_ROUTES`), `ai_bridge/server.py` (tool registry and
`TOOL_SCOPES`) and `ai_bridge/backup_jobs.py`. The package build fails if this table and the
source disagree.

---

## 1. MCP tools

Every tool is registered on the bridge's MCP endpoint and is listed by
`tools/list`, in `generated/tools.json` and in `generated/REGISTRY.md`. `backup.*` scopes are
independent of the record scopes: a credential that can read RFQs cannot take a backup.

| Tool | Scope | Arguments | Returns | Refuses |
|---|---|---|---|---|
| `backup_create` | `backup.create` | `kind` (`full` \| `selective` \| `incremental`), `platforms`, `include_attachments`, `date_field`, `preset`, `date_from`, `date_to`, `parent_id`, `note` | `{job, limits}` — the queued job | 403 `backup_owner_only` for `full`/`incremental` without an owner-kind all-platform credential; 428 `approval_required` for a full or incremental copy; 422 for an incremental with no parent |
| `backup_list` | `backup.read` | `limit` (default 20) | `{items, view, limits, note}` — `view` is `own` or `all` | — |
| `backup_status` | `backup.read` | `id` | `{job, events, limits}` | 404 if the job is not this credential's (unless owner) |
| `backup_cancel` | `backup.create` | `id` | the job summary | 409 if already terminal |
| `backup_verify` | `backup.verify` | `id` | `{ok, sha256, members, …}` — every member's CRC re-read | 409 `job_not_downloadable` if the job has not succeeded |
| `backup_download_link` | `backup.download` | `id` | `{url, token, expires_at, expires_in, sha256, bytes, single_use: true}` | 409/410 when the job is not downloadable or the archive has expired |
| `download_backup` | `backup.download` | `format`, `path` | the archive inline (base64) — kept for the small-archive path | owner-kind credentials only |
| `restore_preview` | `restore.preview` | `path`, `mode`, `platform`, `date_from`, `date_to`, `rfq_ids`, `update_existing` | `{plan, counts, conflicts, dependencies}` — **writes nothing** | 403 for a full-scope restore without an owner credential |
| `restore_apply` | `restore.execute` | `path`, `confirm`, plus the selection arguments above | `{applied, counts, journal}` | 422 unless `confirm` is the archive's own SHA-256; 428 `approval_required` when the gateway is authoritative |

`limits` is the same block on every call: `{concurrent, queued, max_archive_mb,
retention_hours, link_ttl_seconds}`. Defaults: 1 concurrent job, 4 queued, 512 MB per archive,
72 h retention, 600 s link TTL — each overridable with `RFQ_BACKUP_MAX_CONCURRENT`,
`RFQ_BACKUP_MAX_QUEUE`, `RFQ_BACKUP_MAX_ARCHIVE_MB`, `RFQ_BACKUP_RETENTION_HOURS` and
`RFQ_BACKUP_TOKEN_TTL`.

### Job lifecycle

```
queued ──► running ──► succeeded ──► (retention) ──► expired
   │           │
   └───────────┴──────► failed
   └───────────────────► cancelled
```

`backup_status` reports `state`, `progress` (0–100), `stage`, `created_at`, `started_at`,
`finished_at`, `request`, `error`, `attempts`, `client_id`, `cancel_requested` and, on success,
`result` (`bytes`, `sha256`, `files`, `verified`, `counts`, `kind`, `schema_version`,
`parent_id`, `attachments` and the manifest without its per-member digest table).

A job is **not** a download. The archive is written under
`<data-dir>/backups/jobs/<job id>/` and served only through a link; `backup_download_link`
mints a token bound to `(job, expiry, archive sha256, client, nonce)` and signed with this
bridge's backup secret. The link is single-use and short-lived, and the client queue is
bounded, so asking twice costs nothing but does not stack archives.

---

## 2. Service routes (Owner Gateway → bridge)

The Worker calls these with `x-owner-service-key`. They exist so the console can create,
watch, verify and download a backup without holding an MCP client of its own. The service
identity is owner-kind with an all-platform grant — unless the owner narrowed it with
`OWNER_SERVICE_PLATFORMS`, in which case a platform outside the grant is refused rather than
widened.

| Method | Path | Body | Answers |
|---|---|---|---|
| `GET` | `/api/ai/platforms` | — | `{items, count}` |
| `GET` | `/api/ai/backups` | — | `{items, view, limits, note}` (`limit` query/body, default 50) |
| `POST` | `/api/ai/backups` | `{kind, platforms, range, attachments}` | **202** with the job view plus `range`, `range_mode: snapshot` |
| `GET` | `/api/ai/backups/{id}` | — | the job view |
| `POST` | `/api/ai/backups/{id}/cancel` | — | the job view |
| `POST` | `/api/ai/backups/{id}/verify` | — | the verify report |
| `POST` | `/api/ai/backups/{id}/download` | — | `{url, token, expires_at, expires_in, sha256, bytes, single_use}` |
| `POST` | `/api/ai/backups/{id}/restore/preview` | the restore selection | the plan |
| `POST` | `/api/ai/backups/{id}/restore` | the selection plus `confirm` | the applied batch |

Rules the route layer enforces, all visible in the code path:

* `kind` is `full` or `selective` on this surface; `selective` requires a non-empty
  `platforms`, `full` refuses one (one body, one request, one approval digest).
* Unknown body fields are refused with 422 rather than ignored.
* The range is recorded in the job history and the note says so: the archive is a
  point-in-time snapshot of the requested scope, not a row-level date filter.
* `/api/ai/backups…` is *only* reachable with the service credential. Without the header the
  path answers 403 `owner_service_credential_required` instead of falling through to the
  owner-console handler, so a cookie session can never be mistaken for the gateway.

`POST /api/ai/backups` reaches the same `backup_create` tool body, so the owner-approval rule
applies here too: a full copy through the console needs a grant, exactly like a client's.

---

## 3. Approvals

These operations are owner decisions even when the credential is an owner-kind client:

```
delete_rfq, restore_rfq, send_email, send_rfq_email, resume_email_sending,
download_backup, backup_create (full/incremental), delete_attachment,
export_sensitive, publish_rfq, unpublish_rfq, restore_apply
```

An approval is bound to `(client, tool, target, params digest)` and expires in 15 minutes
(`DEFAULT_TTL`). It is consumed atomically by the operation it names, so it cannot be replayed
and it cannot authorise a different job: an approval for a `full` copy is not an approval for
an `incremental` of it, and the digest covers the normalised request — the same normalisation
`backup_create` applies.

The dialogue is always the same three steps:

```text
1. the operation refuses              428 approval_required: backup_create on database needs
                                      an owner approval (request one for params <digest>)
2. the credential files the request   POST /api/ai/approvals
                                      {tool: "backup_create", target: "database",
                                       params: {kind: "full", attachments: true}}
3. the owner decides                  POST /api/ai/approvals/{id}/decision
                                      {decision: "approve"}      (owner session, not a client)
                                      GET  /api/ai/approvals      (pending list)
```

When the owner gateway is authoritative (`OWNER_GATEWAY_URL` + `OWNER_GATEWAY_VERIFY_SECRET`,
`OWNER_GATEWAY_REQUIRED=1`) the decision is the Worker's: this bridge may request and consume,
and it refuses to decide its own request (`403 owner_gateway_decision_required`). The local
`approvals` table is then a cache of pending requests, never an authority.

---

## 4. Archive format and restore

An archive is a zip with `manifest.json` (per-file size and SHA-256, table counts, timestamp,
format version), `data/rfq.sqlite3` (a consistent snapshot taken with SQLite's backup API) and
`data/blobs/…` (content-addressed attachment bytes). `scripts/backup.py` writes the same
format offline; `scripts/restore.py` reads both. Layout, retention and the drill procedure are
in `docs/BACKUP-RESTORE.md`.

`restore_preview` verifies the archive's members and digests, then reports what would be
created, updated and skipped per table plus every conflict. `restore_apply` requires
`confirm` to be the archive's own SHA-256 and imports nothing that could grant authority:

* restored records land **pending review**, with no targets, no approval hash and no delivery;
* restored email is held, never sent;
* no credential, secret, approval or kill-switch row is ever imported.

An RC.2-A portable archive (`backup_create`'s own output) is verified and re-shaped for the
restore engine in a throw-away directory first; an archive already in the engine's intake
layout is passed through untouched.

---

## 5. Errors

| Status | Code | Meaning |
|---|---|---|
| 401 | `owner session required` | an owner-console route was called without a session |
| 403 | `backup_owner_only` | a `full`/`incremental` copy from a scoped credential |
| 403 | `owner_service_denied` / `owner_service_unconfigured` | the `x-owner-service-key` header was wrong, or no key is configured (503) |
| 403 | `owner_service_credential_required` | a console route was called on `/api/ai/backups…` without the service header |
| 404 | `unknown_backup` | no such job, or not this credential's |
| 409 | `job_not_downloadable` / `approval_already_consumed` | wrong state for the call |
| 410 | `archive_expired` / `approval_expired` | the artifact or the grant is gone |
| 422 | `unknown_backup_kind`, `platforms_required`, `invalid_request` | a body the contract does not define |
| 428 | `approval_required` | the operation needs an unspent owner approval |
| 503 | `owner_service_unconfigured` | this bridge has no `OWNER_SERVICE_KEY` of 24+ characters |

Every state change above is audited (`backup.create`, `backup.verify`, `backup.download`,
`restore.execute`, …) with the client id and the outcome.
