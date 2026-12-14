# RC.1 — Owner deployment runbook (D1 migration → Worker deployment)

Status: **preparation only**. Nothing in this repository has touched the owner's Cloudflare
account, and no command in this file was executed against Cloudflare. Every command below is run
by the **owner** (or by the owner watching an operator screen), in the owner's own Cloudflare
account. The engineer never runs them and never holds the credentials to run them.

Aligned with (do not duplicate): `docs/security/PRODUCTION_PROXY.md`, `docs/DEPLOYMENT_GUIDE.md`,
`owner-gateway/README.md`, `docs/CHATGPT_CONNECTION_GUIDE.md`. Behaviour below is grounded in
`owner-gateway/worker.js`, `owner-gateway/schema.sql`, `owner-gateway/migrations/0001_token_jti.sql`,
`owner-gateway/migrations/0002_token_jti_backfill.sql`, `ai_bridge/owngateway.py`,
`ai_bridge/authn.py`, `ai_bridge/server.py`, `ai_bridge/test_d1_migration.py`,
`ai_bridge/test_owner_gateway.py`, `REMAINING_TASKS.md`.

---

## 0. What RC.1 actually changes

| Layer | Change | Consequence |
|---|---|---|
| D1 schema | `clients.token_jti TEXT` added (nullable) | additive only; the deployed Worker (`cfd3354`) does not read it |
| Worker | `/v1/verify` and `/v1/authorize` require the presented `jti` to equal `clients.token_jti` for the `api` credential family | **every API token issued before the upgrade stops working** (`superseded_token`) until the owner rotates that client |
| Worker | refuses with `503 schema_migration_required` when `token_jti` is missing | deploying the Worker **before** the migration bricks integrations instead of silently failing open |
| Worker | OAuth families (`fam != api`) are not judged by the `jti` rule | live OAuth access tokens keep working across the upgrade; refresh goes through the Worker |
| Bridge | `RATE_LIMIT_BACKEND=worker` moves rate counting into the Worker's D1 (`/v1/ratelimit`) | N bridge processes no longer multiply an allowance |
| Bridge | authoritative mode (`OWNER_GATEWAY_URL` + `OWNER_GATEWAY_VERIFY_SECRET`) | one `/v1/authorize` per protected call, no cache, fail closed |

Two facts that drive the whole plan:

1. **Migrate first, deploy second.** Schema-then-Worker is a safe order because the added column is
   nullable and the old Worker ignores it. Worker-then-schema is not: the new Worker answers
   `503 schema_migration_required` to every credential check (proven in
   `ai_bridge/test_d1_migration.py::test_02`).
2. **The migration is not what invalidates credentials — the Worker deployment is.** Between
   `migrations apply` and `wrangler deploy`, old API tokens still verify. The moment the new Worker
   is live, every client whose `token_jti` is `NULL` is refused with `superseded_token`
   (`test_05_legacy_credentials_are_rejected_and_reissued_ones_work`). Rotation is therefore part of
   the deployment, not an afterthought.

### 0.1 Placeholders used in this document

| Placeholder | Meaning | Source |
|---|---|---|
| `<D1_NAME>` | D1 database name | `rfq-owner-gateway` in `owner-gateway/wrangler.toml` |
| `<WORKER_HOST>` | deployed Worker origin, e.g. `https://rfq-owner-gateway.<account>.workers.dev` or the owner's custom host | **REQUIRED INPUT** |
| `<DESK_ORIGIN>` | public HTTPS origin of the engineer-hosted app | **REQUIRED INPUT** |
| `<BACKUP_DIR>` | owner-controlled offline location for exports | **REQUIRED INPUT** |
| `<MAINTENANCE_WINDOW>` | agreed UTC start/end | **REQUIRED INPUT** |
| `<BOOKMARK>` | D1 Time Travel bookmark string | produced by `d1 time-travel info` |
| `<VERSION_ID>` | Worker version to roll back to | produced by `wrangler deployments list` |

### 0.2 Consolidated REQUIRED INPUT (owner must supply; never invented here)

1. `<WORKER_HOST>` and whether it is `workers.dev` or a custom domain behind the owner's DNS.
2. Real `database_id` — `owner-gateway/wrangler.toml` still contains
   `REPLACE_WITH_D1_ID`. Confirm it before any remote command; do not let a deploy create a second
   database.
3. `<DESK_ORIGIN>` (the actual HTTPS origin) and the value the engineer will set as `BRIDGE_ORIGIN`.
4. Cloudflare account access path (which human, which machine, which account, MFA method) — the
   owner's, not the engineer's.
5. Maintenance window and who is on call on each side.
6. Confirmation of the Cloudflare plan (Workers Free = 7-day Time Travel retention,
   Workers Paid = 30 days). Retention bounds every restore option in §10.
7. Whether the owner wants the `enable_chatgpt` / `enable_hermes` / `enable_platforms` settings to
   be treated as safety controls. They are stored by the Worker but only `kill_switch` is enforced
   there (see §8.2) — a decision is needed before anyone relies on them.

---

## 1. Preflight (no changes to production)

Run in `owner-gateway/` on the owner's machine, authenticated as the owner.

```bash
npx wrangler --version            # expect v4.x; the repo pins ^4.173.1 in owner-gateway/package.json
npx wrangler whoami               # correct account, correct identity
npx wrangler d1 list              # <D1_NAME> exists, note its UUID
npx wrangler d1 info <D1_NAME>    # confirm "version: production" (Time Travel requires it)
cd owner-gateway && npx wrangler secret list   # NAMES ONLY: OWNER_TOKEN, SIGNING_KEY, VERIFY_SECRET
```

Checks:

- [ ] `wrangler.toml` `database_id` is the real UUID, not `REPLACE_WITH_D1_ID`.
- [ ] `name` is unchanged (`rfq-owner-gateway`). **Renaming the Worker creates a different Worker
      and loses every secret** — see §7.
- [ ] The three secret names exist. If `VERIFY_SECRET` is missing, the Worker refuses every service
      call (`serviceKeyOk` returns false when the value is absent or equal to `OWNER_TOKEN`,
      `owner-gateway/worker.js`).
- [ ] `<WORKER_HOST>/health` answers `{"ok":true,"service":"rfq-owner-gateway","controls":{...}}`.
- [ ] The bridge reports authoritative mode — `curl -s <DESK_ORIGIN>/api/ai/status` must contain
      `"authorization":{"mode":"authoritative",...}` (`ai_bridge/server.py`, `/api/ai/status`).
      `local_development` means the deployment is not RC.1-ready.
- [ ] Repository state: branch `rc1/session-gh-prep`, base `v19 @ 7673e4c`. Deployed Worker code is
      the last owner-deployed commit (`cfd3354` per `ai_bridge/test_d1_migration.py`).
- [ ] Offline copies of the migration files exist locally
      (`owner-gateway/migrations/0001_token_jti.sql`, `0002_token_jti_backfill.sql`) and their
      checksums are recorded before the window.
- [ ] The engineer has confirmed the bridge data directory is backed up
      (`/srv/rfq-data`, per `docs/DEPLOYMENT_GUIDE.md`). That backup is the engineer's duty, but the
      owner should hear "done" before starting.

Abort the window if any box is unchecked.

---

## 2. Identify the deployed Worker version

```bash
cd owner-gateway
npx wrangler deployments list                    # newest first: version id, author, timestamp, message
npx wrangler deployments status                  # what is serving right now
npx wrangler versions list                       # version ids and creation times
```

Record in the sign-off (§15): deployed `<VERSION_ID>`, its timestamp, and the previous version id
(that is the rollback target). Cross-check with the repository: the deployed code should correspond
to a commit recorded in `qa/RC1_MASTER_STATUS.md`; if the deployed version cannot be matched to a
commit, stop — you cannot reason about a rollback you cannot identify.

Optional, read-only, to correlate traffic with the version:

```bash
npx wrangler tail rfq-owner-gateway --format pretty
```

`/health` does not expose a version string; version identity comes from Wrangler, not HTTP.

---

## 3. D1 schema and migration-history inspection

Read-only. Run before the window and again immediately after `migrations apply`.

```bash
# Tables present
npx wrangler d1 execute <D1_NAME> --remote --json \
  --command "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"

# Does the RC.1 column exist yet? (expect an error before the migration)
npx wrangler d1 execute <D1_NAME> --remote --json --command "PRAGMA table_info(clients)"

# Migration bookkeeping (created by Wrangler on first apply)
npx wrangler d1 execute <D1_NAME> --remote --json \
  --command "SELECT id, name, applied_at FROM d1_migrations ORDER BY id"

# What Wrangler thinks is unapplied
npx wrangler d1 migrations list <D1_NAME> --remote
```

Expected states:

| State | `PRAGMA table_info(clients)` | `d1_migrations` | Correct action |
|---|---|---|---|
| Deployed legacy (`cfd3354`) | no `token_jti` | table absent or empty | normal upgrade: `d1 migrations apply` |
| Already migrated | `token_jti` present | `0001_token_jti.sql`, `0002_token_jti_backfill.sql` | do **not** re-run; verify only |
| `token_jti` present but `d1_migrations` empty | column exists | empty | someone altered the table by hand. Do **not** apply `0001` (it will fail `duplicate column name`); record the deviation, apply only `0002`, and treat the deployment as unverified until reviewed |
| Fresh install | column absent, no data | empty | apply `schema.sql` first, then `d1 migrations apply` (`test_06_fresh_install_and_upgrade_converge`) |

Also capture the security snapshot you will need to compare after the migration. Use the version
without `token_jti` **before** the migration — selecting a column that does not exist yet is a query
error, not a state:

```bash
# before the migration (no token_jti column yet)
npx wrangler d1 execute <D1_NAME> --remote --json --command \
  "SELECT id, revoked, enabled, platform_mode, scopes, platforms FROM clients ORDER BY id"

# after the migration, add the generation marker
npx wrangler d1 execute <D1_NAME> --remote --json --command \
  "SELECT id, revoked, enabled, platform_mode, scopes, platforms, token_jti IS NULL AS no_jti FROM clients ORDER BY id"

npx wrangler d1 execute <D1_NAME> --remote --json --command "SELECT key, value FROM settings ORDER BY key"
npx wrangler d1 execute <D1_NAME> --remote --json --command \
  "SELECT (SELECT COUNT(*) FROM clients) clients, (SELECT COUNT(*) FROM approvals) approvals, \
          (SELECT COUNT(*) FROM oauth_grants) grants, (SELECT COUNT(*) FROM oauth_codes) codes, \
          (SELECT COUNT(*) FROM revoked_tokens) revoked_tokens, \
          (SELECT COUNT(*) FROM revoked_families) revoked_families, \
          (SELECT COUNT(*) FROM admin_sessions) sessions, (SELECT COUNT(*) FROM audit) audit"
```

Store these outputs in `<BACKUP_DIR>` with the timestamp. They are the diff baseline.

---

## 4. Backup and Time Travel bookmark

**Take both.** The SQL export is the portable record; the bookmark is the fast in-place restore.

```bash
mkdir -p <BACKUP_DIR>
npx wrangler d1 export <D1_NAME> --remote --output=<BACKUP_DIR>/<D1_NAME>-pre-rc1-<UTC>.sql --skip-confirmation
sha256sum <BACKUP_DIR>/<D1_NAME>-pre-rc1-<UTC>.sql | tee <BACKUP_DIR>/<D1_NAME>-pre-rc1-<UTC>.sha256

npx wrangler d1 time-travel info <D1_NAME>
# ⚠️ note the "current bookmark" and the exact `restore` line it prints
```

Record `<BOOKMARK>` somewhere **outside** the Cloudflare account and outside the repository
(password manager entry, offline note). A bookmark you cannot read during an incident is not a
backup. Note also that the export blocks other database requests while it runs — do it before the
window opens, not inside it.

Important limits of Time Travel (Cloudflare D1 documentation):

- restore is **in place and destructive** — it overwrites the whole database;
- retention is **7 days on Workers Free, 30 days on Workers Paid**;
- bookmarks advance during Cloudflare maintenance without any write from you, so a newer bookmark
  does not mean the data changed;
- the restore call returns a `previous_bookmark` that lets you undo the restore. **Capture it.**

The SQL export is the only artefact that survives beyond the retention window, and the only one you
can inspect before restoring. Keep it for at least the length of the rollback policy.

---

## 5. Maintenance window

| Item | Value |
|---|---|
| Duration (recommended) | 60–90 minutes: backup 15, migration 5, deploy 10, rotate clients 20–30, bridge restart 10, verification 20 |
| Freeze | no client issuance, no scope/grant changes, no bridge deploys, no other D1 writes |
| User impact | MCP/integration calls fail closed (`503 gateway_unavailable` or `superseded_token`) from deploy until rotation completes; the owner UI and owner console stay up |
| Announcement | to the engineer and to any integration owner (ChatGPT workspace admin) in advance: "integrations fail closed, owner UI unaffected" |
| Hard stop | `POST /v1/controls {"key":"kill_switch","value":true}` with the Owner Master token, or abandon before §6 step 3 |

Two-person rule: the owner executes; the engineer watches the bridge log and reports only
(`/api/ai/status`, `/mcp` challenge, `503 gateway_unavailable`). Neither party alone can complete a
production write.

---

## 6. Exact order: migration, then Worker, then rotation, then bridge

### 6.1 Migration (D1 first)

```bash
cd owner-gateway
npx wrangler d1 migrations apply <D1_NAME> --remote
```

Expect `0001_token_jti.sql` and `0002_token_jti_backfill.sql` to be applied in order.

Verify (must match §3's "already migrated" row):

```bash
npx wrangler d1 execute <D1_NAME> --remote --json --command "PRAGMA table_info(clients)"
npx wrangler d1 execute <D1_NAME> --remote --json --command "SELECT id, name FROM d1_migrations ORDER BY id"
npx wrangler d1 execute <D1_NAME> --remote --json --command "SELECT COUNT(*) AS with_jti FROM clients WHERE token_jti IS NOT NULL"
```

- Re-running `migrations apply` immediately must change nothing (`test_04_repeating_the_migration_is_safe`).
- `with_jti` must be `0`. A backfill is deliberately excluded
  (`0002_token_jti_backfill.sql` is a no-op `SELECT 1`): writing a `jti` into an existing row would
  sanction a credential the owner never reissued.
- The old Worker is still serving and still accepts API tokens. This is the safe window.

### 6.2 Worker deployment

Only after 6.1 verifies:

```bash
npx wrangler deploy
# or, if the owner uses versions explicitly:
# npx wrangler versions upload && npx wrangler versions deploy <VERSION_ID>@100
```

Then, immediately:

```bash
curl -s <WORKER_HOST>/health
curl -s -o /dev/null -w '%{http_code}\n' <WORKER_HOST>/v1/verify -X POST \
  -H 'content-type: application/json' -d '{"token":"invalid"}'
```

Expected: `/health` 200; `/v1/verify` **401 `invalid_token`** — 401 proves the schema probe
succeeded (an unmigrated database answers `503 schema_migration_required`, never 401). A `503` here
means stop and go to §9.

`wrangler deploy` preserves the existing secrets of the same Worker name; it does not print them.

### 6.3 Rotate every API client (this is the step people forget)

The new Worker now requires `token_jti`. Every existing `api` credential is `superseded_token`.

For each client that must keep working:

```bash
# list, then rotate one by one — the token is returned exactly once
curl -s -H "authorization: Bearer $OWNER_TOKEN" <WORKER_HOST>/v1/clients
curl -s -X POST -H "authorization: Bearer $OWNER_TOKEN" <WORKER_HOST>/v1/clients/<CLIENT_ID>/rotate
```

- The response carries the new `token` **once**; store it in the owner's password manager and hand it
  to the integration owner through the channel agreed in `docs/rc1/CREDENTIAL_HANDOFF.md`.
- The previous token dies the moment the new `jti` is stored — that is the point of the change.
- Clients that should not keep working: `POST /v1/clients/<ID>/revoke` instead of rotating.
- OAuth clients are **not** rotated here; they are re-enabled and granted in §12.3.

Do not use the bridge's owner API-Key screen for this. In authoritative mode that screen still
lists and edits *local* SQLite clients, which the Worker ignores
(`REMAINING_TASKS.md`, "Known gap introduced by P0-2"). Credentials are managed at the Worker or not
at all.

### 6.4 Bridge settings and restart (engineer executes, owner verifies)

The engineer sets, in the bridge environment (not in git):

```
APP_ENV=production
OWNER_GATEWAY_URL=<WORKER_HOST>
OWNER_GATEWAY_VERIFY_SECRET=<service secret handed over per CREDENTIAL_HANDOFF.md>
OWNER_GATEWAY_REQUIRED=1
RATE_LIMIT_BACKEND=worker
RFQ_COOKIE_SECURE=1
RFQ_ALLOW_HTTPS_ORIGIN=1
```

Notes grounded in code:

- `OWNER_GATEWAY_URL` must be absolute `https`; in production the bridge's outbound guard allows only
  ports **443 and 8443** (`ai_bridge/owngateway.py`, netguard ports).
- `OWNER_GATEWAY_VERIFY_SECRET` must not equal `OWNER_TOKEN`; the bridge refuses to start if it does.
- `RATE_LIMIT_BACKEND=worker` refuses to start unless the gateway is authoritative — a shared limiter
  needs a shared store.
- `APP_ENV=production` refuses to start without `RFQ_COOKIE_SECURE=1`.
- `RFQ_REQUIRE_WORKER=1` is **not** a runtime setting: it is read only by the test harness
  (`ai_bridge/test_owner_gateway.py`) and by the acceptance gate
  (`tools/run-acceptance.sh`, `REMAINING_TASKS.md`). Set it in the pre-deploy verification run; it
  does nothing to a running bridge. Do not record it as a production runtime variable.

Restart the bridge, then:

```bash
curl -s <DESK_ORIGIN>/api/ai/status
# expect "authorization":{"mode":"authoritative","url_configured":true,"secret_configured":true,"cache":"none"}
```

### 6.5 Order summary

1. Backups and bookmark (§4) → 2. `d1 migrations apply` (§6.1) → 3. verify column +
`d1_migrations` + `with_jti=0` → 4. `wrangler deploy` (§6.2) → 5. `/health` 200 and
`/v1/verify` 401 → 6. rotate/revoke every API client (§6.3) → 7. bridge env + restart (§6.4) →
8. full verification matrix (`docs/rc1/PRODUCTION_VERIFICATION_MATRIX.md`) → 9. sign-off (§15).

---

## 7. Secret preservation

| Secret | Where it lives | Survives `wrangler deploy`? | Survives `wrangler rollback`? | Survives Worker rename/delete? |
|---|---|---|---|---|
| `OWNER_TOKEN` | Worker secret | yes | yes (secret is Worker-level, not version-level) | **no** |
| `SIGNING_KEY` | Worker secret | yes | yes | **no** |
| `VERIFY_SECRET` | Worker secret | yes | yes | **no** |
| `TOKEN_TTL_SECONDS`, `AUDIENCE`, `BRIDGE_ORIGIN` | `[vars]` / dashboard vars | yes (from config) | only if present in the rolled-back config | no |
| D1 data | D1 | yes (different service) | yes | deleting the Worker does not delete D1 |

Rules:

- `npx wrangler secret list` (run in `owner-gateway/`) shows **names only** — that is the audit, not
  the values. Never `secret put` "to be safe" during the window; re-putting is a rotation, and a
  rotation of `SIGNING_KEY` invalidates every token and every admin session at once.
- Do not change `name` in `wrangler.toml` while deploying. A rename publishes a new Worker with no
  secrets and no D1 binding, and it will look like a total outage.
- A rollback restores **code**, not secret values and not data. If you rotated a secret before
  rolling back, the old code runs with the new secret.
- `BRIDGE_ORIGIN` is a Worker var used by the consent page to redirect back to
  `…/api/ai/oauth/consent-callback`. It must be the real HTTPS `<DESK_ORIGIN>` with no trailing
  slash and no path. If it is empty, consent returns `503 bridge_not_configured`.
- Keep a sealed record of **which** secrets exist and when they were last rotated (dates only, no
  values) next to the sign-off.

---

## 8. Post-deploy verification

### 8.1 Minimum smoke set (run in this order)

```bash
# 1. Worker alive, controls readable
curl -s <WORKER_HOST>/health

# 2. schema is ready (401 invalid_token, not 503)
curl -s -X POST -H 'content-type: application/json' -d '{"token":"x"}' <WORKER_HOST>/v1/verify

# 3. a rotated credential works
curl -s -X POST -H 'content-type: application/json' \
  -d '{"token":"<ROTATED_TOKEN>","scope":"mcp.access"}' <WORKER_HOST>/v1/verify

# 4. the superseded one does not
curl -s -X POST -H 'content-type: application/json' \
  -d '{"token":"<PRE_ROTATION_TOKEN>","scope":"mcp.access"}' <WORKER_HOST>/v1/verify
# expect 401 superseded_token

# 5. bridge is authoritative and fail-closed
curl -s <DESK_ORIGIN>/api/ai/status

# 6. MCP endpoint challenges an unauthenticated caller
curl -s -o /dev/null -w '%{http_code}\n' <DESK_ORIGIN>/mcp
# expect 401

# 7. audit is recording
curl -s -H "authorization: Bearer $OWNER_TOKEN" '<WORKER_HOST>/v1/audit' | head -c 400
```

### 8.2 Controls that are stored but not enforced at the Worker

`GET /v1/controls` returns `kill_switch`, `enable_gateway`, `enable_mcp`, `enable_chatgpt`,
`enable_hermes`, `enable_platforms`. In `owner-gateway/worker.js` only **`kill_switch`** changes
behaviour on the Worker side; `/v1/recover` also restores `enable_gateway` and `enable_mcp` to `1`.
Toggling `enable_chatgpt` is recorded and audited but does not by itself stop ChatGPT traffic in
authoritative mode. To stop a ChatGPT client, **revoke or disable the client**, or arm the kill
switch. Treat the `enable_*` flags as bookkeeping until the enforcement gap is closed — do not put
them in an incident runbook as if they worked.

---

## 9. Rollback criteria and commands

Roll back the **Worker code** (not the schema) when any of these is true:

- `/health` non-200 for more than 2 minutes after deploy, or the deploy itself failed;
- `/v1/verify` answers `503 schema_migration_required` (§6.1 was skipped or failed);
- a valid client cannot be made to work after rotation and the error is not a credential error
  (`gateway_error`, 5xx on `/v1/authorize`);
- consent/OAuth routes regress in a way that blocks the owner (not just an integration).

```bash
cd owner-gateway
npx wrangler deployments list                 # confirm the target <VERSION_ID>
npx wrangler rollback <VERSION_ID>            # or: npx wrangler rollback --version-id <VERSION_ID>
npx wrangler deployments status
curl -s <WORKER_HOST>/health
```

What a rollback does and does not fix:

- It restores the previous Worker **code**. The `token_jti` column stays — additive and nullable, so
  the old Worker keeps working (`test_03` proves the migration preserves every row and control).
- Rotated credentials stay rotated. Tokens issued by the new Worker remain valid under the old code
  (same `SIGNING_KEY`), which is acceptable; the reverse (old token under new code) is what the
  rollout was enforcing.
- It does **not** undo the migration. Schema rollback means a D1 restore (§10) and carries the
  credential-revival risk in §11.
- If the rollback target’s config lacks `BRIDGE_ORIGIN`, consent will return `503
  bridge_not_configured` — a code rollback can regress configuration, so re-check `/health` and one
  consent page after rolling back.

Do not roll back merely because legacy API tokens stopped verifying. That is the intended RC.1
behaviour; fix it by rotating clients (§6.3).

---

## 10. Database restore procedures

Two ways back. Both are destructive and both require §11 afterwards.

### 10.1 Time Travel (fast, in place)

```bash
npx wrangler d1 time-travel info <D1_NAME>                       # current bookmark
npx wrangler d1 time-travel info <D1_NAME> --timestamp=<RFC3339>  # nearest bookmark at/before a time
npx wrangler d1 time-travel restore <D1_NAME> --bookmark=<BOOKMARK>
# capture the printed "to undo this operation, restore to the previous bookmark: <PREV>"
```

- In-flight queries and transactions are cancelled; the Worker will return errors for the duration.
- Retention: 7 days (Free) / 30 days (Paid). A bookmark older than the window cannot be used.
- Undo = restore to `<PREV>`. Capture it before you do anything else.

### 10.2 SQL export re-import (portable, explicit)

```bash
npx wrangler d1 execute <D1_NAME> --remote --file=<BACKUP_DIR>/<D1_NAME>-pre-rc1-<UTC>.sql
```

Use this when the export is inside the retention window but the bookmark is not, or when you need to
restore into a **different** database first and inspect it. Importing a full dump into a database
that already has rows will collide on primary keys; the honest path is a fresh database, inspect,
then decide — and a fresh database means a new `database_id` in `wrangler.toml` and a re-check of the
migration state (§3).

### 10.3 After either restore

The Worker keeps serving against the restored data immediately. That is exactly why §11 exists.

---

## 11. DANGER: restoring an older D1 snapshot revives revoked credentials and grants

A D1 restore is a **point-in-time rollback of the authorization database itself**. Every security
decision the owner made after the bookmark is undone. Concretely, from
`owner-gateway/schema.sql` and `owner-gateway/worker.js`:

| Restored state | Effect |
|---|---|
| `clients.revoked` back to `0` | a revoked client verifies again |
| `clients.enabled` back to `1` | a disabled client verifies again |
| `clients.token_jti` back to an older generation | the **older API token becomes valid again** — its signature never expired and now matches again |
| `clients.scopes` / `platforms` / `platform_mode` back | wider authority than the owner currently intends |
| `revoked_tokens` / `revoked_families` rows gone | revoked OAuth access tokens and refresh families work until their own expiry |
| `oauth_grants.used` back to `0` | an already-spent grant can mint again; `oauth_codes.used` likewise |
| `recovery.used` back to `0` | an already-redeemed recovery code can clear the kill switch and re-enable the gateway/MCP |
| `admin_sessions.revoked` back to `0` | an old owner-console cookie works again |
| `settings.kill_switch` back to an older value | the switch is off even if the owner armed it afterwards |
| `approvals.decision`/`consumed` back | an already-consumed approval can be replayed until it expires |
| `owner_login.locked_until` back | a brute-force lockout is cleared |

Assuming the restore fixed the problem and reopening ordinary access is the dangerous part.

### 11.1 Reconciliation — in this order, before any ordinary client is allowed

1. **Close the door first.** Arm the switch with the Owner Master token over HTTPS from a trusted
   machine:

   ```bash
   curl -s -X POST -H "authorization: Bearer $OWNER_TOKEN" -H 'content-type: application/json' \
     -d '{"key":"kill_switch","value":true}' <WORKER_HOST>/v1/controls
   ```

   While it is on, `/v1/verify`, `/v1/authorize`, `/v1/oauth/*`, `/v1/approvals/*` and
   `/v1/ratelimit` answer `503 kill_switch_active`; the owner console, login, session, consent,
   recovery and administration routes stay reachable under their own authentication. That is the
   documented behaviour (`owner-gateway/README.md`, `killSwitchVerdict`).

2. **Hard stop the integration side too.** Ask the engineer to stop the bridge process. The kill
   switch is the only *remote* lever the owner has; a stopped bridge cannot be talked into a cached
   or half-restored decision. The owner UI will be down until it is restarted — say so out loud.

3. **Invalidate every credential at once.** Rotate `SIGNING_KEY`:

   ```bash
   npx wrangler secret put SIGNING_KEY        # paste a fresh value generated offline
   ```

   Consequence, state it before doing it: every API token and every OAuth access token stops working
   (their signatures no longer verify). Admin session cookies are **not** derived from
   `SIGNING_KEY` (`owner-gateway/worker.js::adminSession` looks up only the stored hash), so they
   survive this rotation — they must be cleared explicitly in step 6. This is the only single action
   that neutralises a restored `token_jti` generation without an inventory of every client.

4. **Re-establish revocation state** for every client that must stay dead:

   ```bash
   curl -s -H "authorization: Bearer $OWNER_TOKEN" <WORKER_HOST>/v1/clients
   curl -s -X POST -H "authorization: Bearer $OWNER_TOKEN" <WORKER_HOST>/v1/clients/<ID>/revoke
   curl -s -X POST -H "authorization: Bearer $OWNER_TOKEN" -H 'content-type: application/json' \
     -d '{"enabled":false}' <WORKER_HOST>/v1/clients/<ID>/enable
   ```

   Compare against the pre-restore export (`<BACKUP_DIR>/…-pre-rc1-<UTC>.sql`) and against the
   §3 snapshot. The export is the record of what the owner *intended*; the restored database is what
   exists now.

5. **Reissue only what must work**: `POST /v1/clients/<ID>/rotate` per surviving client, and create
   fresh OAuth clients (§12.3). Old tokens are dead already after step 3; rotation gives the new
   generation a `jti` that the Worker will accept.

6. **Clear resurrected one-shot state** (owner-run, in the owner's own database):

   ```sql
   DELETE FROM admin_sessions;   -- old console cookies
   DELETE FROM recovery;         -- old single-use owner recovery codes
   DELETE FROM oauth_codes;      -- unused/again-usable authorization codes
   DELETE FROM oauth_grants;     -- spent grants that came back as unused
   DELETE FROM approvals WHERE consumed=1 OR decision='approved';  -- replayable approvals
   DELETE FROM authorizations WHERE at < '<RESTORE_TIME_ISO>';     -- stale request-id memory
   ```

   Keep `audit`: it is the append-only evidence trail, and deleting it destroys the incident record.

7. **Verify before reopening.** With the switch still on, run the matrix cases that must deny
   (`docs/rc1/PRODUCTION_VERIFICATION_MATRIX.md` §B–D). Only then:

   ```bash
   curl -s -X POST -H "authorization: Bearer $OWNER_TOKEN" -H 'content-type: application/json' \
     -d '{"key":"kill_switch","value":false}' <WORKER_HOST>/v1/controls
   ```

8. **Write the incident note**: what was restored, to which bookmark, which credentials were
   reissued, what was lost from `audit` after the bookmark, and the time ordinary access resumed.

### 11.2 What a restore can never give back

- `audit` rows written after the bookmark are gone. If the export is newer than the bookmark, it is
  the better record.
- A revoked client whose row is restored is not "half revoked": it is fully live again until step 4.
- An OAuth family revoked after the bookmark is restored as unrevoked; only step 3 (or waiting for
  token expiry) closes that.
- Nobody can tell you which of the restored rows were the *intended* state except the pre-restore
  export. That is why §4 takes one.

---

## 12. Credential reissuance

### 12.1 API clients (kind `engineer`, `hermes`, `employee`, `reporting`)

1. `GET /v1/clients` at the Worker, and compare with the §3 snapshot.
2. For each client that should live: `POST /v1/clients/<ID>/rotate`; capture the token **once**.
3. For each client that should die: `POST /v1/clients/<ID>/revoke`.
4. Confirm each new token with `/v1/verify` and the intended scope; confirm an old one gives
   `superseded_token`.
5. Deliver tokens by the process in `docs/rc1/CREDENTIAL_HANDOFF.md` — never in git, chat, a ticket,
   or an email body.

### 12.2 Owner Master credential (`OWNER_TOKEN`)

Rotate it after the window if it was typed into a shell on a shared machine, or as part of incident
response. It is not a client token: no integration may hold it, and changing it does not affect
client tokens. It does invalidate nothing else — so rotate `SIGNING_KEY` when you need a global
invalidation.

### 12.3 OAuth clients (ChatGPT / MCP connectors)

The bridge registers an OAuth client **inactive** (`owner_activation_required: true`), the owner
activates it, and only then can a token be minted:

```bash
curl -s -X POST -H "authorization: Bearer $OWNER_TOKEN" -H 'content-type: application/json' \
  -d '{"enabled":true}' <WORKER_HOST>/v1/clients/<OAUTH_CLIENT_ID>/enable
curl -s -X POST -H "authorization: Bearer $OWNER_TOKEN" -H 'content-type: application/json' \
  -d '{"platform_mode":"selected","platforms":["<PLATFORM_ID>"]}' \
  <WORKER_HOST>/v1/clients/<OAUTH_CLIENT_ID>/platforms
```

Never grant an OAuth client `rfq.approve`, `rfq.publish`, `clients.admin` or `controls.admin`
(`docs/CHATGPT_CONNECTION_GUIDE.md`).

### 12.4 Service credential (`VERIFY_SECRET`)

Owner-only. Rotated by the owner, handed to the engineer per `docs/rc1/CREDENTIAL_HANDOFF.md`, set in
the bridge environment as `OWNER_GATEWAY_VERIFY_SECRET`. There is exactly one value — rotation has no
overlap, so expect a fail-closed gap and schedule it.

---

## 13. OAuth compatibility checks (owner-side)

Run these after the Worker deploy; record results in §15.

| Check | Command / action | Expected |
|---|---|---|
| Registration is inactive | `POST /api/ai/oauth/register` through `<DESK_ORIGIN>` (engineer-side client) | `client_id` returned, `owner_activation_required: true`; no token yet |
| Activation gate | token request before `enable` | refusal, no token |
| Consent happens at the Worker origin | authorization redirect lands on `<WORKER_HOST>/owner/consent`, never on the bridge | 302 to the Worker origin |
| Consent needs owner auth | open consent while signed out | `401 owner_authentication_required` |
| Consent needs CSRF | POST consent without `csrf` | `403 csrf_required` |
| Single-use grant | approve once, replay the callback | `409 transaction_already_decided`, no second grant |
| Redirect URI exactness | request a redirect URI not registered for the client | refusal `redirect_uri mismatch` (`ai_bridge/oauth.py::authorize`; the Worker also checks its own `oauth_redirects` rows) |
| PKCE S256 | challenge/verifier mismatch | refusal, no code |
| Refresh rotation | refresh once | new token; old refresh token refused |
| Reuse detection | replay the consumed refresh token | family revoked, subsequent refresh refused |
| Revocation | revoke one token | that token dies; sibling family only if `include_family` |
| `BRIDGE_ORIGIN` set | approve consent | redirect to `<DESK_ORIGIN>/api/ai/oauth/consent-callback`; empty var ⇒ `503 bridge_not_configured` |

**Known compatibility blocker for a public ChatGPT connector (not solved by configuration):** the
bridge builds its OAuth metadata from a hardcoded issuer, `http://127.0.0.1:<port>`
(`ai_bridge/server.py`, `issuer = f'http://127.0.0.1:{port}'`), and
`ai_bridge/oauth.py::authorization_server_metadata` publishes that issuer in
`/.well-known/oauth-authorization-server` and `/.well-known/oauth-protected-resource`. A public client
performing discovery at `<DESK_ORIGIN>/mcp` will see a loopback issuer that does not match the
resource origin. There is no environment variable for it in this build. **REQUIRED INPUT:** the owner
and engineer must decide whether RC.1 adds a public-issuer option (code change, RC.1 scope) or
whether ChatGPT connects with a bearer credential instead (see `docs/rc1/CHATGPT_MCP_GUIDE.md`).
Do not claim OAuth works publicly until this is resolved and re-verified.

Also note the Host guard: the bridge accepts only `Host: 127.0.0.1:<port>` (`ai_bridge/server.py`),
so the proxy must preserve that Host (`docs/security/PRODUCTION_PROXY.md` sets
`proxy_set_header Host 127.0.0.1:8798`). The `--public-host` flag mentioned in that document does
**not** exist in `ai_bridge/__main__.py`; do not plan a deployment around it.

---

## 14. Handoff to the engineer

Before the window the owner sends only what `docs/rc1/CREDENTIAL_HANDOFF.md` allows: the **service
secret**, out of band, with an expiry date for the handoff. Never `OWNER_TOKEN`, never `SIGNING_KEY`,
never Cloudflare account access, never a client token that belongs to someone else.

During the window the engineer reports only: `/api/ai/status` authorisation block, `/mcp`
challenge code, and whether protected calls return `503 gateway_unavailable`. The engineer does not
receive D1 output, bookmarks, or console screenshots containing tokens.

---

## 15. Sign-off record (copy per deployment)

```
RC.1 owner deployment — <DATE> <UTC>
Operator:                     <NAME> (owner)
Observer (engineer):          <NAME> (read-only)
Repository base:              v19 @ 7673e4c ; branch rc1/session-gh-prep
Worker before:                <VERSION_ID> deployed <TIMESTAMP>
Worker after:                 <VERSION_ID> deployed <TIMESTAMP>
D1 export:                    <BACKUP_DIR>/<FILE> sha256=<HASH>
Time Travel bookmark:         <BOOKMARK> (captured <UTC>)
Migration applied:            0001_token_jti.sql, 0002_token_jti_backfill.sql
with_jti count after migrate: 0
Clients rotated:              <ID>…   Clients revoked: <ID>…
OAuth clients re-enabled:     <ID>…
Verification matrix cases:    <PASS/FAIL per ID>
Kill switch exercised:        yes/no
Rollback used:                no | yes <VERSION_ID> because <REASON>
Secrets rotated:              none | VERIFY_SECRET | SIGNING_KEY | OWNER_TOKEN (dates, never values)
Customer/integration impact:  <DURATION> fail-closed on MCP; owner UI unaffected
Open REQUIRED INPUT:          <list> or none
```

---

## Appendix A — command index (all placeholders, nothing executed here)

```bash
# identity / preflight
npx wrangler --version ; npx wrangler whoami ; npx wrangler d1 list ; npx wrangler d1 info <D1_NAME>
npx wrangler secret list          # run in owner-gateway/
npx wrangler deployments list ; npx wrangler deployments status ; npx wrangler versions list

# inspect
npx wrangler d1 execute <D1_NAME> --remote --json --command "PRAGMA table_info(clients)"
npx wrangler d1 execute <D1_NAME> --remote --json --command "SELECT id,name FROM d1_migrations ORDER BY id"
npx wrangler d1 migrations list <D1_NAME> --remote

# backup
npx wrangler d1 export <D1_NAME> --remote --output=<BACKUP_DIR>/pre-rc1.sql --skip-confirmation
npx wrangler d1 time-travel info <D1_NAME>

# change
npx wrangler d1 migrations apply <D1_NAME> --remote
npx wrangler deploy

# rollback / restore
npx wrangler rollback <VERSION_ID>
npx wrangler d1 time-travel restore <D1_NAME> --bookmark=<BOOKMARK>

# secrets
npx wrangler secret put VERIFY_SECRET
npx wrangler secret put SIGNING_KEY
```

Wrangler flags move between minor versions. Before the window, run
`npx wrangler <command> --help` for the four destructive commands and correct this page if reality
differs — the repository pins `^4.173.1`, so the owner's installed version may be newer.
