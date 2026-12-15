# Local RFQ MCP bridge

From `E:/ux/ui/rfq-shadcn-admin`:

```bash
python -m ai_bridge --port 8791 --data-dir E:/ux/ui/rfq-ai-private --ui-origin http://127.0.0.1:8788
python -m unittest ai_bridge.test_bridge -v
```

No installation was performed. Uses the installed official MCP SDK 2.3.0 `MCPServer` (not FastMCP), Starlette, Uvicorn and SQLite. The service binds **127.0.0.1 only**. No tunnels, account connections, browser-data migrations, mail or publishing connectors exist.

## Owner access

Open `E:/ux/ui/rfq-ai-private/owner-access.html` locally. It contains a single-use owner bootstrap link valid for 15 minutes. Opening it consumes the code and redirects to `http://127.0.0.1:8788/rfq?view=ai`. Never copy the code into chat, reports, screenshots or ZIPs. Restart creates a fresh link and overwrites the previous bootstrap. Bootstrap creates a separate 12-hour HttpOnly SameSite=Strict cookie scoped to `/api/ai`; it is intentionally not Secure because this strictly loopback service uses HTTP. Only one owner session is active at a time. Keep the private data directory restricted to your Windows account; POSIX chmod is not a Windows ACL hardening guarantee.

New stores begin with intake disabled. Use owner configuration to enable it. Enabled state, proposals and hashed agent/owner secrets persist across restarts. `POST /api/ai/agent-key` with `{}` rotates the singleton agent key and returns `{token,endpoint}` once. Do not persist the raw token in UI storage. Agent keys never grant owner permissions. An owner can edit approved or rejected content; each edit clears review metadata and returns `pending_review`. Agent edits are restricted to pending content.

Owner fetches use `credentials:'include'`. Every owner POST/PATCH requires exact Origin `http://127.0.0.1:8788`, `X-RFQ-Review: 1`, JSON Content-Type, and owner cookie. Only that origin receives credentialed CORS access. Host must be `127.0.0.1:<service-port>`. Cookies cannot be replaced with Bearer agent authorization.

## MCP

Endpoint `http://127.0.0.1:8791/mcp`, opaque `Authorization: Bearer <agent-key>`. Official Streamable HTTP transport, stateless and JSON responses. Tools:

- `rfq_list_requests {}` returns `{items:Proposal[]}`
- `rfq_get_request {id}` returns Proposal
- `rfq_submit_request {data:Submission}` returns Proposal
- `rfq_update_request {id,revision,data:Submission}` returns Proposal

No approval, deletion or publishing tools exist. Business errors inside JSON-RPC tool calls are MCP `isError` results, not HTTP error responses; HTTP owner errors use the frozen `{error:...}` contract. SDK v2 currently serializes these dict tool results as JSON text content; consumers should parse MCP text content if structured content is absent.

Submission rejects unknown fields including status/html, defaults optional contacts to empty strings, preserves plain text and escapes descriptions into bounded bilingual HTML. Source labels are unverified caller metadata. Same normalized original payload/external_id returns the current proposal, even after later review/edit; changing the original submitted payload under that id conflicts. external_id cannot be changed on edits.

## Owner console REST surface (RC.2)

The Owner Gateway Worker calls these server-to-server routes with `x-owner-service-key` (the same
`OWNER_SERVICE_KEY` value the Worker holds, at least 24 characters; `RFQ_OWNER_SERVICE_KEY` is
accepted as an alias). The header is the only authority for them: a request carrying a wrong key
is `403 owner_service_denied`, one carrying none is `403 owner_service_credential_required`, and
neither falls back to the owner session cookie. Every route delegates to the MCP tool of the same
name, so the scopes are the tools' scopes and the refusals are the tools' refusals.

| Method + path | Tool | Scope | Success |
|---|---|---|---|
| `GET /api/ai/platforms` | `list_platforms` | `platforms.read` | `200 {items,count}` |
| `GET /api/ai/backups` | `backup_list` | `backup.read` | `200 {items,...}` |
| `POST /api/ai/backups` | `backup_create` | `backup.create` | `202 job` (`428` without an owner approval for a full copy) |
| `GET /api/ai/backups/{id}` | `backup_status` | `backup.read` | `200 job + events` |
| `POST /api/ai/backups/{id}/cancel` | `backup_cancel` | `backup.create` | `200 job` |
| `POST /api/ai/backups/{id}/verify` | `backup_verify` | `backup.verify` | `200 {verified,sha256}` |
| `POST /api/ai/backups/{id}/download` | `backup_download_link` | `backup.download` | `200 {url,expires_at,...}` |
| `POST /api/ai/backups/{id}/restore/preview` | `restore_preview` | `restore.preview` | `200 plan` |
| `POST /api/ai/backups/{id}/restore` | `restore_execute` | `restore.execute` | `200 restore` |

`GET /api/ai/platforms` is also the owner session's route; the service credential is checked
first and only decides the answer when the header is present. `OWNER_SERVICE_SCOPES` narrows the
credential (space or comma separated); by default it holds the eight scopes above plus
`mcp.access`, and a narrowed credential gets the tool's own `403 Missing scope <scope>`.

`POST /api/ai/backups` takes `{kind: "full"|"selective", platforms, range}` where `range` is the
console's Africa/Cairo request (`preset`, `start_date`, `end_date`, `timezone`, `utc_from`,
`utc_to`). This layer records the requested range in the job history but forwards no range to the
job, so a console job covers its whole scope rather than the window the console displayed (the
response says so: `range_mode: "snapshot"`); the archive manifest still records the bounds it was
built with, and counts every record it could not date under `excluded`. The MCP tool
`backup_create` takes the range itself (`date_field`, `preset`, `date_from`, `date_to`), and there
the range does filter rows. The download route returns a signed single-use link to
`/backup/download`; no archive bytes pass through this surface.

A job archive is the RC.2-A portable artifact, not a copy of this layer's own making: it carries
`checksums.sha256`, a manifest with a `schema_version`, the Africa/Cairo range it really covered,
and - for an incremental - the parent it continues and the deletions it recorded. `backup_create`
honours `kind` (`full`, `selective`, `incremental`); an incremental with no live parent is refused
rather than built as a full copy. `restore_preview` and `restore_execute` accept that artifact
directly: an archive already in the engine's own intake layout is passed through untouched, and a
portable one is verified and re-shaped for the engine in a throw-away directory, with an `intake`
block saying what was carried and what was not. The confirmation argument stays the SHA-256 of the
file the owner downloaded.

## Security and tests

Body limit 256 KiB, including streamed bodies. SQLite mutations use parameterized SQL and `BEGIN IMMEDIATE`; revision conflicts and idempotency decisions happen in the same transaction. Data directories within the resolved project tree are refused, including public/dist and symlink-resolved descendants. API responses are no-store; no bootstrap query/access logging. The private file is replaced by a consumed notice after use.

Tests create isolated scratch under `E:/ux/ui/rfq-ai-test-scratch`, never the user's data directory. Real TCP Uvicorn plus the official MCP HTTP client exercise initialize, discovery, submit, get, list, update and denied actions. Unit tests include concurrent duplicate submission, stale revisions, approval reset, decision protection, schema limits and persistence. No personal browser or external services are used.

Limitations: local same-user filesystem compromise is outside the authentication boundary; the private directory's inherited Windows ACL must be reviewed by the owner. Human UI/browser integration is owned and tested separately. Do not expose this HTTP service remotely or use it as an Internet authentication design.
