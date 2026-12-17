# Owner deployment, migration and rollback runbook — RC.1 (D1 + owner gateway Worker + bridge)

**This is the one runbook.** `docs/rc1/OWNER_DEPLOYMENT_RUNBOOK.md` was a parallel draft of the
same procedure written against an earlier plan; it now only points here. Rationale: the migration
file is the deeper procedure (schema/bookkeeping repair, restore-revival analysis, reconciliation),
the test suites already cite it by section, and keeping two copies is what let the draft drift —
it still described a hardcoded loopback OAuth issuer that the code no longer has.

Scope: moving an owner deployment from the pre-RC.1 credential model to the RC.1 model (a stored
credential generation per client, `clients.token_jti`, plus Owner-Gateway enforcement in the bridge)
and getting back out of it safely. Bridge environment, OAuth checks, credential reissuance and the
sign-off record are sections 9–13.

> **For the RC.2 deployment itself, read `docs/rc2/RC2-PRODUCTION-UPGRADE.md` instead of this
> file.** This document is the RC.1 *credential-model* migration and remains the reference for the
> bookkeeping repair (section 8a) and the restore-revival reconciliation (section 8c). The RC.2
> document is the **in-place** upgrade of the existing `rfq-owner-gateway` / `rfq-owner-control`
> deployment: preflight, export, `d1 migrations apply`, deploy from the owner package, secret
> preservation, verification matrix, rollback — and it corrects three things in
> `owner-gateway/package/DEPLOYMENT.md` that this runbook inherits by reference:
>
> 1. `DEPLOYMENT.md` is a **fresh-install** guide. Its `wrangler d1 create` and
>    `d1 execute --remote --file=schema.sql` steps must never be run against an existing database
>    (they create a second database / apply an ALTER without creating `d1_migrations`).
> 2. `npx wrangler deploy` on an existing Worker **deletes its plaintext vars** unless `--keep-vars`
>    is passed (wrangler 4 behaviour). Secrets are not affected; vars are.
> 3. `npx wrangler rollback` without a version id is not the rollback this plan records — §9a of the
>    RC.2 document uses the positional `wrangler rollback <VERSION_ID>`.

Everything below is written with placeholders. No command in this document was executed while
writing it, and no real account, database, worker or secret identifier appears here. Replace every
`<...>` token with the owner's own value at the time of the change, and never paste a secret into a
ticket, a chat or this file.

Placeholders used:

| Placeholder | Meaning |
| --- | --- |
| `<ACCOUNT_ID>` | Cloudflare account that owns the gateway |
| `<DATABASE_NAME>` | D1 database name, as in `owner-gateway/wrangler.toml` (`database_name`) |
| `<DATABASE_ID>` | D1 database id, as in `owner-gateway/wrangler.toml` (`database_id`) |
| `<WORKER_NAME>` | deployed Worker name (`name` in `wrangler.toml`) |
| `<WORKER_URL>` | the Worker's own origin, e.g. `https://<WORKER_NAME>.<subdomain>.workers.dev` |
| `<CONSOLE_URL>` | `<WORKER_URL>/owner`, the independent owner console |
| `<PRE_MIGRATION_BACKUP>` | export file taken before the migration |
| `<POST_CHANGE_EXPORT>` | export file taken after any incident, before any restore |
| `<BOOKMARK_ID>` | D1 Time Travel bookmark id returned by the CLI |
| `<TIMESTAMP_UTC>` | an ISO-8601 UTC instant, e.g. `2026-01-01T00:00:00Z` |
| `<TICKET_ID>` | the change record for this work |
| `<OPERATOR>` | the person performing the step |
| `<DESK_ORIGIN>` | public HTTPS origin of the engineer-hosted app (the bridge's `RFQ_PUBLIC_ORIGIN`, no trailing slash, no path) |
| `<DATA_DIR>` | bridge data directory outside the application tree |
| `<SERVICE_SECRET>` | the Worker secret `VERIFY_SECRET` as it is set in the bridge environment (never written here) |
| `<BRIDGE_ENV_FILE>` | the service EnvironmentFile that holds the bridge's production variables |

## 0. Scope, inputs and ground rules

### 0.1 REQUIRED INPUT — the owner supplies these, nothing here invents them

Every value below is unknown to this repository and is a **stop condition** until supplied:

1. `<WORKER_URL>` — the deployed Worker origin (`workers.dev`, or the owner's custom host), and which
   of the two it is.
2. `<DATABASE_ID>` — the real D1 database id. `owner-gateway/wrangler.toml` still ships
   `REPLACE_WITH_D1_ID`; confirm the value before any `--remote` command so a deploy cannot create a
   second database.
3. `<ACCOUNT_ID>` and the Cloudflare access path: which human, which machine, which account, which
   MFA method. The owner's access, never the engineer's.
4. `<DESK_ORIGIN>` — the real public HTTPS origin of the app, and the exact `BRIDGE_ORIGIN` /
   `RFQ_PUBLIC_ORIGIN` values derived from it.
5. `<DATA_DIR>` and the backup location for it.
6. The maintenance window (UTC start/end) and who is on call on each side.
7. The Cloudflare plan of the owner's account — Workers Free keeps 7 days of Time Travel, Workers
   Paid 30. Retention bounds every restore option in section 8b.
8. The per-client rate limit the owner wants under `RATE_LIMIT_BACKEND=worker` (see section 9.4: the
   shared limiter's window is `RATE_WINDOW` = 60 s, and the cap the bridge asks for when it has none
   stored is 60 — the local default is `RATE_LIMIT` = 120).
9. Whether the owner intends `enable_chatgpt` / `enable_hermes` / `enable_platforms` to be treated as
   safety controls. The Worker stores and audits them but enforces only `kill_switch` (section 14).

The executable proof for the claims in section 15 lives in `ai_bridge/test_migration_compat.py`
(and, for the in-place upgrade itself, `ai_bridge/test_d1_migration.py`). Read section 15 before
deciding that a step is optional.

---

### 0.2 Ground rules

1. **One writer at a time.** Never run a `wrangler d1 ...` command while a Worker (local or
   deployed) is writing to the same database, and never run two migration attempts deliberately.
   Concurrent attempts are tolerated by SQLite (one wins, the other reports a lock) but nothing is
   gained by racing them.
2. **The migration order is fixed**: migrate the database first, deploy the Worker second, reissue
   every legacy API credential third, verify fourth. Each pair of these steps has a safe overlap
   and an unsafe one; section 5 states which is which.
3. **A failure is repaired, not re-run blind.** If a migration stops between its `ALTER TABLE` and
   its `d1_migrations` row, use the bookkeeping repair in section 8 — do **not** restore a snapshot
   to fix a schema/bookkeeping disagreement.
4. **Restoring a snapshot is a security event**, not just a data event: see section 8.

---

### 0.3 What RC.1 changes, in one table

| Layer | Change | Consequence |
| --- | --- | --- |
| D1 schema | `clients.token_jti TEXT` added (nullable) | additive only; the pre-RC.1 Worker does not read it |
| Worker | `/v1/verify` and `/v1/authorize` require the presented `jti` to equal `clients.token_jti` for the `api` credential family | **every API token issued before the upgrade stops working** (`401 superseded_token`) until the owner rotates that client |
| Worker | refuses with `503 schema_migration_required` when `token_jti` is missing | deploying the Worker **before** the migration bricks integrations instead of failing open |
| Worker | OAuth families (`fam != api`) are not judged by the `jti` rule | live OAuth access tokens keep working across the upgrade; refresh goes through the Worker |
| Worker | dead-credential conditions answer `401`, policy denials answer `403` | one condition never answers two statuses (contract table: `docs/rc1/PRODUCTION_VERIFICATION_MATRIX.md` §B.0) |
| Bridge | `RFQ_PUBLIC_ORIGIN` (or `RFQ_PUBLIC_ORIGIN_FILE`) is the one public origin; `Host` / `X-Forwarded-*` are never read | the issuer, both `/.well-known` documents, all advertised endpoints, the `resource` and the token audience match the public origin |
| Bridge | `RFQ_REQUIRE_WORKER` is a runtime switch, equivalent to `OWNER_GATEWAY_REQUIRED` / production | every protected call needs a Worker decision; missing configuration is a startup refusal, not a local fallback |
| Bridge | `RATE_LIMIT_BACKEND=worker` moves counting into the Worker's D1 (`/v1/ratelimit`) | N bridge processes no longer multiply an allowance |
| Bridge | `RFQ_COOKIE_SECURE=1` sets `Secure` on both cookies and is mandatory in production | a `local_development`-style startup behind a public domain fails loudly |

Two facts that drive the whole plan:

1. **Migrate first, deploy second.** Schema-then-Worker is a safe order because the added column is
   nullable and the old Worker ignores it. Worker-then-schema is not: the new Worker answers
   `503 schema_migration_required` to every credential check (proven in
   `ai_bridge/test_d1_migration.py`).
2. **The migration is not what invalidates credentials — the Worker deployment is.** Between
   `migrations apply` and `wrangler deploy`, old API tokens still verify. The moment the new Worker
   is live, every client whose `token_jti` is `NULL` is refused with `superseded_token`. Rotation is
   part of the deployment, not an afterthought.

---

## 1. Preflight

Complete all of these before touching the deployed database. Each one is a stop condition.

- [ ] Change record `<TICKET_ID>` opened, with a maintenance window agreed and announced.
- [ ] `<OPERATOR>` has confirmed access to: the Cloudflare account `<ACCOUNT_ID>`, the Worker
      `<WORKER_NAME>`, the D1 database `<DATABASE_NAME>` (`<DATABASE_ID>`), and the owner console
      `<CONSOLE_URL>`.
- [ ] The repository is at the RC.1 commit to be deployed, the working tree is clean, and the
      gateway test suites pass locally (`python -m unittest ai_bridge.test_d1_migration` and
      `python -m unittest ai_bridge.test_migration_compat`). A red suite is a stop condition.
- [ ] `owner-gateway/migrations/` contains exactly the migrations expected for this release
      (currently `0001_token_jti.sql` and `0002_token_jti_backfill.sql`) and nothing else. The
      bookkeeping repair file lives in `docs/migration/` for exactly this reason: a `.sql` file in
      `migrations/` would be applied as a new migration.
- [ ] Every active client is inventoried offline (see section 2), because after the migration every
      one of them needs a reissued credential.
- [ ] The owner has confirmed that an API credential outage is acceptable for the duration of the
      window: after the migration, **all pre-RC.1 API credentials stop working** and only
      reissued ones work. This is the intended behaviour, not a failure.
- [ ] A rollback decision-maker is named (not necessarily `<OPERATOR>`), and section 6 has been
      read by that person.

---

## 2. Identify the deployed version

Record all three versions in `<TICKET_ID>`. A mismatch is the most common cause of a confusing
incident.

**a. Schema generation (what the database knows).** Run against the deployed database, with no
Worker actively writing:

```sql
SELECT id, name, applied_at FROM d1_migrations ORDER BY id;
```

```sql
PRAGMA table_info(clients);
```

Interpretation:

| Observation | Meaning |
| --- | --- |
| no `d1_migrations` table, no `token_jti` column | pre-RC.1: unmigrated |
| `token_jti` present, both migrations recorded | RC.1 schema, consistent |
| `token_jti` present, `0001_token_jti.sql` not recorded | schema and bookkeeping disagree — repair before anything else (section 8) |
| `0001_token_jti.sql` recorded, `token_jti` absent | schema and bookkeeping disagree — repair before anything else (section 8) |

**b. Worker generation (what the code knows).** Record the deployment id/version currently
serving `<WORKER_URL>`, and note whether `/v1/verify` with a valid credential returns `200` (pre-RC.1
behaviour) or `superseded_token` (RC.1 behaviour).

**c. Migration files present in the release** — the list in section 1, plus the git commit.

---

## 3. Inspect the security-relevant state

Before the change, capture the state that a restore could later contradict. Copy the results into
`<TICKET_ID>` (they contain no secrets, only identifiers and counts):

```sql
SELECT id, revoked, enabled, platform_mode, token_jti IS NOT NULL AS has_generation FROM clients ORDER BY id;
```

```sql
SELECT id, client_id, used, minted, expires_at FROM oauth_grants ORDER BY id;
```

```sql
SELECT COUNT(*) FROM revoked_tokens;
```

```sql
SELECT COUNT(*) FROM revoked_families;
```

```sql
SELECT COUNT(*) FROM admin_sessions WHERE revoked = 0;
```

```sql
SELECT COUNT(*) FROM approvals WHERE decision IS NULL AND consumed = 0;
```

```sql
SELECT COUNT(*) FROM audit;
```

Also record the newest `audit.at` value, the current `kill_switch` / `enable_mcp` settings, and the
number of enabled clients. Section 6 checks these exact values again.

---

## 4. Backup and D1 Time Travel bookmark

Do all three. They answer different questions: the export is portable and survives account-level
mistakes; the bookmark is the fast restore point; the timestamp record is what lets a later
investigation say "restored from before `<TIMESTAMP_UTC>`".

1. **Export the database before any change.**
   `wrangler d1 export <DATABASE_NAME> --remote --output <PRE_MIGRATION_BACKUP>`
   Store it outside the repository, note its size and checksum in `<TICKET_ID>`, and confirm the
   file contains `CREATE TABLE` statements and `INSERT INTO clients` rows. An empty export is a
   stop condition.
2. **Record the Time Travel bookmark** that corresponds to `<TIMESTAMP_UTC>` (the moment just
   before the migration starts). Write both the bookmark id `<BOOKMARK_ID>` and the timestamp into
   `<TICKET_ID>`. A bookmark without its timestamp cannot be reasoned about after the fact.
3. **Record the rollback Worker version**: the deployment id currently serving `<WORKER_URL>`, so
   that traffic can be rolled back to it without rebuilding anything.

Re-take the bookmark immediately before step 5 begins; a bookmark taken during preflight may
already be older than the last legitimate writes.

---

## 5. Maintenance window and exact order

Announce the window, set the kill switch so that ordinary client traffic stops before the schema
changes (the owner console keeps working), and then perform the steps **in this order**.

| Step | Action | Safe overlap |
| --- | --- | --- |
| 1 | **Migrate the database**: `wrangler d1 migrations apply <DATABASE_NAME> --remote` | the old Worker tolerates the new column (verified) |
| 2 | **Deploy the new Worker** immediately after step 1 | the new Worker refuses an unmigrated database with `503 schema_migration_required` — it is never permissive |
| 3 | **Reissue every legacy API credential** from `<CONSOLE_URL>` (one rotation per client) | each rotation supersedes only that client's previous generation |
| 4 | **Set the bridge's production environment and restart it** (section 9) | the bridge fails closed against a Worker that is not yet rotated; nothing is cached |
| 5 | **Verify** with section 6, then re-enable traffic | — |

Two-person rule: the owner executes the D1 and Worker steps; the engineer sets the bridge
environment (step 4) and reports only what section 6 asks for. Neither party alone can complete a
production write.

User impact during the window: MCP/integration calls fail closed (`503 gateway_unavailable`, `401
superseded_token`, or `503 kill_switch_active` while the switch is on). The owner UI and the owner
console stay up — the kill switch keeps `OWNER_SURFACE` reachable and `/v1/owner/*` still
authenticates the owner.

Why this order and not another:

- *Deploy before migrate* is safe but useless: the new Worker answers `503
  schema_migration_required` on `/v1/verify` and `/v1/authorize` until the column exists, which
  takes the whole API down for the duration.
- *Migrate before deploy* is the overlap that exists on purpose: the pre-RC.1 Worker uses
  `SELECT *` and ignores the extra column, so it keeps authenticating while the deploy is in
  flight. **That tolerance is also a gap**: during the window, the old Worker does not enforce the
  stored generation, so a credential that step 3 would supersede is still accepted. Keep the
  window short, keep the kill switch on, and do not end the window before step 4 passes.
- Step 3 is mandatory: migration deliberately writes **no** generation into existing rows (see
  `0002_token_jti_backfill.sql`), so every pre-RC.1 API credential is refused as
  `superseded_token` until its client is rotated.

If step 1 fails: stop. Do not retry blindly and do not restore. Diagnose with section 8; a failure
before the `ALTER TABLE` changed nothing, a failure after it is the repair case.

---

## 6. Post-migration verification

Run every check. All of them are cheap, and any failure means the window stays closed.

**Schema and bookkeeping**

- [ ] `SELECT id, name FROM d1_migrations ORDER BY id;` returns `0001_token_jti.sql` and
      `0002_token_jti_backfill.sql`, in that order, once each.
- [ ] `PRAGMA table_info(clients);` lists `token_jti TEXT` as the last column.
- [ ] `wrangler d1 migrations apply <DATABASE_NAME> --remote` reports **no migrations to apply**.

**Preserved state** (compare against section 3, value by value — not only counts)

- [ ] The enabled/revoked flags, platform modes and platform grants of every client are unchanged.
- [ ] Every `approvals` id still exists with the same `decision`, `consumed` and `consumed_at`.
- [ ] Every `admin_sessions` row still exists with the same `token_hash`, `ip`, `expires_at` and
      `revoked` value.
- [ ] Every `oauth_grants` row still exists with the same `id`, `scopes`, `tx`, `used` and
      `expires_at`.
- [ ] `audit` still contains every row recorded before the window, including the newest
      `audit.at` value noted in section 3.
- [ ] `settings` still holds the same `kill_switch` / `enable_mcp` values (they were changed by
      hand for the window; set them back deliberately, not accidentally).

**Behaviour**

- [ ] `<WORKER_URL>/health` returns `200` with `ok: true`.
- [ ] `POST /v1/verify` with a **pre-RC.1** credential returns `401` and `error:
      superseded_token` — never `200`.
- [ ] `POST /v1/verify` with a **reissued** credential returns `200` and the client's real
      `scopes` and `platforms` (the rotation must not have widened them).
- [ ] `POST /v1/authorize` with the same reissued credential returns `200`, and the same call with
      the pre-RC.1 credential returns `401 superseded_token`.
- [ ] A revoked client and a disabled client both return `401 revoked_or_disabled` on `/v1/verify`
      and `/v1/authorize`.
- [ ] A replayed `request_id` returns `409 replayed_request` (the replay guard still works, and
      `409` is expected only here).
- [ ] The owner console `<CONSOLE_URL>` accepts the owner's login and lists the clients.
- [ ] The kill switch is turned back off and a normal read operation succeeds from each platform.

Take `<POST_CHANGE_EXPORT>` here as the new "known good" restore point, and record its bookmark.

---

## 7. Rollback criteria

Roll back if **any** of the following is true, and prefer rolling back early over debugging in a
closed window:

- after the new Worker is deployed, `/v1/verify` or `/v1/authorize` keeps returning `503
  schema_migration_required` (the migration did not land, or landed in another database);
- any of the section 6 preservation checks fails — a missing approval, session, grant or audit row
  is a data-loss signal, not a cosmetic one;
- a pre-RC.1 credential is still accepted after it was rotated (`superseded_token` not returned);
- a revoked or disabled client is accepted;
- the migration cannot be completed and the window cannot be extended.

What "roll back" means depends on the failure, and the two cases are not interchangeable:

1. **Schema/app failure after the migration landed** → roll the Worker back to the recorded
   deployment id, keep the migrated database, and fix forward. The old Worker tolerates the extra
   column, so this is a supported state.
2. **Database damage** (lost rows, corrupted bookkeeping that section 8 cannot repair) → restore a
   snapshot, which is section 8, and which is a security event.

Never roll back by re-running a migration that already partially applied. Never "fix" a
disagreement by deleting the `d1_migrations` table.

---

## 8. Restore procedure, and the reconciliation it forces

### 8a. The narrow case: bookkeeping disagrees with the schema

This is the crash window between `ALTER TABLE clients ADD COLUMN token_jti` and the insert into
`d1_migrations`. Symptoms are the two disagreeing rows in the section 2 table. It is repaired in
place, without a restore, and without touching any stored value:

0. Treat **any** interrupted `migrations apply` this way, including one that died with
   `internal error; reference = ...` or `SQLITE_BUSY`. The CLI is not transactional across the
   whole file, so an interrupted attempt can leave the schema one statement ahead of (or behind)
   the bookkeeping even though the command failed. Re-inspect (section 2) before retrying; never
   assume a failed command wrote nothing.

1. Stop the Worker (or keep the kill switch on) so that nothing writes.
2. Export first: `wrangler d1 export <DATABASE_NAME> --remote --output <POST_CHANGE_EXPORT>`.
3. Apply the repair: `wrangler d1 execute <DATABASE_NAME> --remote --file docs/migration/repair_bookkeeping.sql`.
   It is idempotent: it records a migration whose DDL landed, deletes a bookkeeping row whose DDL
   did not, and does nothing when the two already agree. It never drops or re-adds `token_jti`, so
   stored generations survive.
4. Confirm with section 2 that the state is now consistent, and that `migrations apply` reports no
   migrations to apply.
5. Resume at section 5 step 2.

Only if the repair leaves the database inconsistent does this become the restore case below.

### 8b. The restore

1. Declare the incident in `<TICKET_ID>`; state the target bookmark `<BOOKMARK_ID>` and its
   timestamp `<TIMESTAMP_UTC>`.
2. Stop writes: kill switch on, and stop/scale down anything that posts to `/v1/authorize`.
3. Export the **current** database first (`<POST_CHANGE_EXPORT>`). A restore destroys the evidence
   and everything written since the bookmark; keep a copy of it.
4. Restore: `wrangler d1 time-travel restore <DATABASE_NAME> --bookmark <BOOKMARK_ID>`
   (or the equivalent timestamp-based restore for `<TIMESTAMP_UTC>`). Record the restore output in
   `<TICKET_ID>`.
5. Re-run the section 2 inspection. The restored database is at the pre-migration schema, so it
   either has no `token_jti` column (then the migration must run again, section 5 step 1) or it has
   one and its bookkeeping may disagree (then section 8a).
6. Deploy the Worker that matches the restored schema. If the database is unmigrated, the RC.1
   Worker will answer `503 schema_migration_required` — that is correct, not a fault.
7. Perform the reconciliation in 8c **before** re-enabling traffic.

### 8c. Warning: a restored snapshot revives revoked credentials and grants

**Restoring any snapshot older than the last security-relevant write silently undoes that write.**
D1 Time Travel restores rows, not intent. Specifically, a restore to before `<TIMESTAMP_UTC>`
revives, without any warning in the database:

- **Revoked API credentials.** `clients.token_jti` goes back to its older value, so the older
  generation becomes valid again and the newer one, which the owner believes is current, stops
  working. If the older value is `NULL`, RC.1 refuses the credential — but a pre-RC.1 Worker
  accepts it.
- **Rotated-away tokens.** Any client rotated after the bookmark is back on its previous
  generation: the credential the owner replaced starts working again.
- **Revoked tokens and families.** Rows deleted from `revoked_tokens` / `revoked_families` after
  the bookmark come back missing, so an explicitly revoked OAuth token or family is accepted again.
- **Spent OAuth grants.** `oauth_grants.used` / `minted` revert, so a grant that was already
  exchanged can be exchanged again (`tx` uniqueness is restored to its old state as well).
- **Revoked administrative sessions.** `admin_sessions.revoked` reverts to `0` and deleted rows
  return: a session the owner ended is live again, with its cookie still valid until
  `expires_at`.
- **Client enablement and platform grants.** A client disabled, revoked or narrowed after the
  bookmark is enabled, un-revoked or re-widened.
- **Approvals.** A consumed approval returns to `consumed = 0`, i.e. it can be spent twice.
- **The audit trail.** Audit rows written after the bookmark are gone, so the record of what
  happened in the window disappears exactly when it is needed.

Treat every item above as a potential credential compromise and reconcile explicitly. Do not
assume "the data looks fine" means "the security state is fine".

### 8d. Reconciliation after any restore (mandatory, before traffic resumes)

1. **Take stock from an export, not from the restored database.** Diff `<POST_CHANGE_EXPORT>`
   (taken before the restore) against the restored state for `clients` (especially `revoked`,
   `enabled`, `platforms`, `platform_mode`, `token_jti`), `oauth_grants`, `admin_sessions`,
   `revoked_tokens`, `revoked_families`, `approvals` and `audit`. Every difference is a decision
   someone must make explicitly and record in `<TICKET_ID>`.
2. **Re-apply every revocation** found in the export: re-insert the missing `revoked_tokens` and
   `revoked_families` rows (respecting their original `expires_at`), re-set `clients.revoked = 1`
   / `enabled = 0` for every client that was revoked or disabled, and re-set any narrowed
   `platforms` / `platform_mode`.
3. **Rotate every API credential.** Rotation is the only operation that is safe by construction: it
   mints and stores a new generation, which supersedes whatever the restore revived, including a
   `NULL` generation. Do this for every client, not only the ones that look affected; record each
   rotation.
4. **Invalidate every administrative session**: set `revoked = 1` for all rows in `admin_sessions`
   (or delete them), so no pre-restore cookie survives. The owner signs in again.
5. **Spend or expire every OAuth grant** that the export shows as used or expired: set
   `used = 1` (and `expires_at` to a value in the past) so that a replayed `tx` cannot mint a token
   again.
6. **Restore the kill-switch and control settings** from the export, then set them to the intended
   post-incident values deliberately.
7. **Re-run the full section 6 verification**, including the negative cases: pre-RC.1 credential
   `superseded_token`, revoked/disabled `revoked_or_disabled`, replay `409`.
8. **Record an audit note** of the restore, the reconciliation and the credentials reissued, and
   tell the owners of every affected credential that theirs changed.
9. If any step cannot be completed, keep the kill switch on and the API closed. A closed gateway
   is recoverable; a gateway accepting a credential the owner believes is dead is not.

---

## 9. Bridge production environment (engineer executes, owner verifies)

The bridge is a separate process with its own configuration. Every variable below is read from the
process environment (`ai_bridge/server.py`, `ai_bridge/owngateway.py`, `ai_bridge/authn.py`,
`ai_bridge/oauth.py`); none is a command-line flag, and none belongs in git.

```
APP_ENV=production
RFQ_PUBLIC_ORIGIN=https://<DESK_ORIGIN>
OWNER_GATEWAY_URL=https://<WORKER_URL>
OWNER_GATEWAY_VERIFY_SECRET=<SERVICE_SECRET>
OWNER_GATEWAY_REQUIRED=1
RATE_LIMIT_BACKEND=worker
RFQ_COOKIE_SECURE=1
RFQ_ALLOW_HTTPS_ORIGIN=1
```

Set them in the service `EnvironmentFile` (mode 0600), never on the command line where `ps` shows
it. Start command: `python -m ai_bridge --port 8798 --ui-origin https://<DESK_ORIGIN> --data-dir <DATA_DIR>`.

### 9.1 `RFQ_PUBLIC_ORIGIN` — the one public origin

- `RFQ_PUBLIC_ORIGIN` (or a one-line file named by `RFQ_PUBLIC_ORIGIN_FILE`) is resolved once at
  startup by `resolve_public_origin()` and validated by `validate_public_origin()`
  (`ai_bridge/oauth.py`). It must be scheme + host + optional port; a path, query, fragment,
  credentials or empty port is refused. Outside local mode it must be `https` and must not be a
  loopback address.
- **One value drives**: the `issuer`, both `/.well-known` documents, the advertised
  `authorization_endpoint` / `token_endpoint` / `registration_endpoint` / `revocation_endpoint`,
  the protected-resource `resource` (`<issuer>/mcp`), and the token `audience`.
- `Host` and `X-Forwarded-Host` / `X-Forwarded-Proto` / `Forwarded` are **never** read for this.
  The `Host` allow-list is `{127.0.0.1:<port>, <public origin host>}`, read from configuration.
- Startup refusal (exact text, `ai_bridge/oauth.py`):
  `RFQ_PUBLIC_ORIGIN must be set outside local mode: the OAuth issuer, the well-known metadata, the advertised endpoints, the resource and the token audience all derive from it, and it is never taken from the Host header`
  An invalid value raises `RFQ_PUBLIC_ORIGIN=<value> is not a valid public origin: <reason>`; an
  unreadable file raises `RFQ_PUBLIC_ORIGIN_FILE=<path> could not be read: <reason>`.

### 9.2 `RFQ_REQUIRE_WORKER` — a runtime switch, not a test flag

`ai_bridge/authz.py` defines `worker_switch()`, `worker_required()` and `enforcement_environment()`:

- `RFQ_REQUIRE_WORKER` in `(1,true,yes,on)` makes the gateway authoritative — the same code path as
  `OWNER_GATEWAY_REQUIRED=1` and as `APP_ENV=production`. The three can never disagree.
- With it set, an authoritative gateway that cannot answer refuses the call; there is no local
  SQLite fallback. Owner administration and emergency recovery keep working, because they never ask
  the Worker.
- Missing configuration is a **startup refusal**: `OwnerGateway` raises
  `authoritative owner gateway required but OWNER_GATEWAY_URL / OWNER_GATEWAY_VERIFY_SECRET are missing: refusing to start`,
  and `create_app` prefixes it as `RFQ_REQUIRE_WORKER: <that text>` when the switch is what caused
  it (`ai_bridge/server.py`).
- The same variable is also read by `ai_bridge/test_owner_gateway.py` and `tools/run-acceptance.sh`
  as "a missing Wrangler is a failure, not a skip". Both readings are correct and independent.

Do not set it to "make the bridge stricter in staging" and then remove it in production: production
already implies it, and removing it does not disable enforcement there.

### 9.3 `RFQ_COOKIE_SECURE=1`

`Authn.__init__` (`ai_bridge/authn.py`) reads it into `cookie_secure`; both cookies — the bootstrap
`rfq_owner` cookie and the `rfq_session` login cookie — are set with `secure=authn.cookie_secure`,
`httponly=True`, `samesite='strict'`, `path='/api/ai'`. Under `APP_ENV=production` a missing
`RFQ_COOKIE_SECURE=1` is a startup refusal:
`APP_ENV=production requires RFQ_COOKIE_SECURE=1 for session cookies`.

The flag is explicit because TLS may terminate at the reverse proxy, which this process cannot
detect: nothing here reads `X-Forwarded-Proto`.

### 9.4 `RATE_LIMIT_BACKEND=worker`

- Requires an authoritative gateway, otherwise startup fails:
  `RATE_LIMIT_BACKEND=worker requires OWNER_GATEWAY_URL and OWNER_GATEWAY_VERIFY_SECRET: a shared limiter needs a shared store`.
- Counting goes to `POST <WORKER_URL>/v1/ratelimit` with key `client:<id>`, `window=RATE_WINDOW`
  and a `limit` argument. `RATE_WINDOW` (60 s) is imported from `ai_bridge/gateway.py` and used for
  both the window and the fallback cap: when no per-client limit is passed, the bridge asks for
  `RATE_WINDOW` (60) per 60 s, while the local limiter's default is `RATE_LIMIT` (120). Set the
  intended cap per client at the Worker and state it in the sign-off.
- Over the cap the Worker answers `200 {allowed:false,…}` and the bridge raises
  `429 shared_rate_limit: <used> > <limit> in <window>s` with `Retry-After`.
- The limiter fails closed: an unreachable or 5xx Worker refuses the protected call
  (`503 gateway_unavailable`), it does not silently stop counting.

### 9.5 Prove the configuration took effect

```bash
curl -s https://<DESK_ORIGIN>/api/ai/status
```

Expect `"authorization":{"mode":"authoritative","url_configured":true,"secret_configured":true,"cache":"none",…}`
and an `endpoint` of `https://<DESK_ORIGIN>/mcp`. `mode:"local_development"` means RC.1 is not
configured — stop. Also confirm discovery:

```bash
curl -s https://<DESK_ORIGIN>/.well-known/oauth-protected-resource
```

`resource` must be `https://<DESK_ORIGIN>/mcp`. If it says `127.0.0.1`, the proxy is not forwarding
`/.well-known/` or `RFQ_PUBLIC_ORIGIN` is unset.

---

## 10. OAuth compatibility checks (owner-side)

Run after the Worker deploy; record the results in section 13.

| Check | Action | Expected |
| --- | --- | --- |
| Registration is inactive | `POST /api/ai/oauth/register` through `<DESK_ORIGIN>` | `201` with `client_id` and `owner_activation_required: true`; no token yet |
| Bad registration | empty `redirect_uris`, a fragment URI, or a plain-http non-loopback URI | `422`, no client created |
| Activation gate | token request before the owner enables the client | refusal, no token |
| Consent happens at the Worker origin | open the authorization URL | `302` to `<WORKER_URL>/owner/consent?…` — never to the bridge |
| Consent needs owner auth | `POST /v1/owner/consent` without a session | `401 owner_authentication_required` |
| Consent needs CSRF | `POST /v1/owner/consent` with a session, no `csrf` | `403 csrf_required` |
| Single-use transaction | approve the same `tx` twice | `409 transaction_already_decided`, no second grant |
| Redirect URI exactness | request an unregistered redirect URI | refusal `redirect_uri mismatch`, no code |
| PKCE S256 | mismatched verifier | refusal `PKCE verification failed` |
| Refresh rotation | refresh once | new access token; the previous refresh token is dead |
| Reuse detection | replay the consumed refresh token | `400 refresh_token_reuse`, family revoked at the Worker too |
| Revocation | revoke one access token | that token dies; the family only with `token_type_hint=refresh_token` |
| `BRIDGE_ORIGIN` set | approve a consent with the var empty | `503 bridge_not_configured` |

`BRIDGE_ORIGIN` is a **Worker** variable (the owner's), not a bridge one: it is where the consent
page redirects back to (`<DESK_ORIGIN>/api/ai/oauth/consent-callback`). It must be the exact origin,
no trailing slash, no path.

---

## 11. Credential reissuance

### 11.1 API clients (`engineer`, `hermes`, `employee`, `reporting`, `chatgpt`)

1. `GET /v1/clients` at the Worker; compare with the section 3 snapshot.
2. For each client that should live: `POST /v1/clients/<ID>/rotate`; capture the token **once**.
3. For each client that should die: `POST /v1/clients/<ID>/revoke`, or `POST
   /v1/clients/<ID>/enable {"enabled":false}` to keep it for later.
4. Confirm each new token with `/v1/verify` and its intended scope; confirm an old one now answers
   `401 superseded_token`.
5. Deliver tokens by the process in `docs/rc1/CREDENTIAL_HANDOFF.md` — never in git, chat, a ticket
   or an email body.

Do not use the bridge's owner API-Key screen for this. In authoritative mode it still lists and
edits *local* SQLite clients that the Worker ignores (`REMAINING_TASKS.md`, P0-2 known gap).
Credentials are managed at the Worker or not at all.

### 11.2 Owner Master credential (`OWNER_TOKEN`)

Rotate it after the window if it was typed into a shell on a shared machine, or as part of incident
response. It is not a client token: no integration may hold it, and changing it does not affect
client tokens — it invalidates nothing else, so rotate `SIGNING_KEY` when a global invalidation is
what you need.

### 11.3 OAuth clients (ChatGPT / MCP connectors)

Registration happens through the bridge, activation through the owner:

```bash
curl -s -X POST -H "authorization: Bearer $OWNER_TOKEN" -H 'content-type: application/json' \
  -d '{"enabled":true}' <WORKER_URL>/v1/clients/<OAUTH_CLIENT_ID>/enable
curl -s -X POST -H "authorization: Bearer $OWNER_TOKEN" -H 'content-type: application/json' \
  -d '{"platform_mode":"selected","platforms":["<PLATFORM_ID>"]}' \
  <WORKER_URL>/v1/clients/<OAUTH_CLIENT_ID>/platforms
```

Never grant an OAuth client `rfq.approve`, `rfq.publish`, `clients.admin` or `controls.admin`
(`docs/CHATGPT_CONNECTION_GUIDE.md`).

### 11.4 Service credential (`VERIFY_SECRET`)

Owner-only. Rotated by the owner (`wrangler secret put VERIFY_SECRET`), handed to the engineer per
`docs/rc1/CREDENTIAL_HANDOFF.md`, set in the bridge environment as
`OWNER_GATEWAY_VERIFY_SECRET`. There is exactly one value — rotation has no overlap, so expect a
short fail-closed gap and schedule it.

---

## 12. Handoff to the engineer

Before the window the owner sends only what `docs/rc1/CREDENTIAL_HANDOFF.md` allows: the **service
secret**, out of band, with an expiry date for the handoff. Never `OWNER_TOKEN`, never
`SIGNING_KEY`, never Cloudflare account access, never a client token that belongs to someone else.

During the window the engineer reports only: the `/api/ai/status` authorization block, the `/mcp`
challenge code, and whether protected calls return `503 gateway_unavailable`. The engineer does not
receive D1 output, bookmarks, or console screenshots containing tokens.

---

## 13. Sign-off record (copy per deployment)

```
RC.1 owner deployment — <DATE> <UTC>
Operator:                     <NAME> (owner)
Observer (engineer):          <NAME> (read-only)
Repository base:              <BRANCH> @ <COMMIT>   (REQUIRED INPUT: the deployed commit)
Worker before:                <VERSION_ID> deployed <TIMESTAMP>
Worker after:                 <VERSION_ID> deployed <TIMESTAMP>
D1 export:                    <PRE_MIGRATION_BACKUP> sha256=<HASH>
Time Travel bookmark:         <BOOKMARK_ID> (captured <TIMESTAMP_UTC>)
Migration applied:            0001_token_jti.sql, 0002_token_jti_backfill.sql
with_jti count after migrate: 0
Clients rotated:              <ID>…   Clients revoked: <ID>…
OAuth clients re-enabled:     <ID>…   platform grant: <PLATFORM_ID>
RFQ_PUBLIC_ORIGIN:            https://<DESK_ORIGIN>   (/.well-known resource verified)
RFQ_REQUIRE_WORKER:           set | implied by APP_ENV=production
RFQ_COOKIE_SECURE:            1 (both cookies Secure)
RATE_LIMIT_BACKEND:           worker | local   per-client cap: <N>/60s
Verification matrix cases:    PASS: __  FAIL: __  BLOCKED: __  (docs/rc1/PRODUCTION_VERIFICATION_MATRIX.md §J)
Kill switch exercised:        yes/no
Rollback used:                no | yes <VERSION_ID> because <REASON>
Secrets rotated:              none | VERIFY_SECRET | SIGNING_KEY | OWNER_TOKEN (dates, never values)
Customer/integration impact:  <DURATION> fail-closed on MCP; owner UI unaffected
Open REQUIRED INPUT:          <list> or none
```

---

## 14. Known gaps and controls that are stored but not enforced

1. **`Host` allow-list.** Two values are accepted: the loopback socket and the host of the
   configured `RFQ_PUBLIC_ORIGIN`. There is no `--public-host` flag; a proxy that rewrites `Host` to
   a name that is neither of those is refused with `403 Invalid Host`.
2. **`enable_chatgpt` / `enable_hermes` / `enable_platforms`** are stored and audited at the Worker;
   only `kill_switch` changes Worker behaviour (`/v1/recover` also restores `enable_gateway` and
   `enable_mcp`). To stop a client: revoke it, disable it, or arm the kill switch. Treat the
   `enable_*` flags as bookkeeping until the gap is closed.
3. **The owner UI's API-Key screen** edits local SQLite clients that the Worker ignores in
   authoritative mode (P0-2, `REMAINING_TASKS.md`).
4. **`/.well-known/*` is not in the proxy example** in `docs/security/PRODUCTION_PROXY.md`. If OAuth
   discovery is exposed, the proxy must also forward `/.well-known/oauth-authorization-server` and
   `/.well-known/oauth-protected-resource` to `127.0.0.1:8798`; otherwise discovery returns the
   static UI's HTML, which every MCP client rejects.
5. **Live ChatGPT/OAuth was never verified** in this repository, in any environment. See
   `docs/rc1/CHATGPT_MCP_GUIDE.md`.
6. **Wrangler flags move between minor versions.** `owner-gateway/package.json` pins `^4.173.1`; run
   `npx wrangler <command> --help` for the destructive commands before the window and correct this
   page if reality differs. No command in this runbook was executed against Cloudflare.

---

## 15. What the automated tests prove, and what they do not

Proved by `ai_bridge/test_migration_compat.py` against a real local workerd and the repository's own
Wrangler (every database a private temporary directory):

- a historical (pre-RC.1) schema with data upgrades in place, with every row compared field by
  field before and after, and no generation invented for an existing client;
- a fresh install (`schema.sql` + all migrations) and an upgraded database produce the **same**
  schema, compared through `PRAGMA table_info` for every table plus the named indexes;
- the historical Worker binary, run against a migrated database, still authenticates API tokens
  (the extra column is tolerated, whatever its value), while the RC.1 binary refuses an unmigrated
  database with `503 schema_migration_required` on `/v1/verify` and `/v1/authorize` and records
  nothing;
- a schema/bookkeeping disagreement is detected, repaired idempotently by
  `docs/migration/repair_bookkeeping.sql`, and the repair preserves stored generations;
- two concurrent migration attempts leave exactly one coherent bookkeeping state and no lost rows;
- sessions, grants, approvals, audit rows, settings and redirects survive with their identifiers
  and values asserted.

Not proved by those tests, and therefore still the operator's job:

- the deployed account, its Time Travel bookmarks, and the real backup/restore (section 4 and 8b);
- that every active client was actually rotated (section 5 step 3, section 6);
- the reconciliation after a restore (section 8d). Nothing automated can decide which credential
  the owner intends to be live.
