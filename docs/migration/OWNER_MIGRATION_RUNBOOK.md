# Owner migration and rollback runbook — RC.1 (D1 + owner gateway Worker)

This runbook is the operator procedure for moving an owner deployment from the pre-RC.1
credential model to the RC.1 model (a stored credential generation per client, `clients.token_jti`)
and for getting back out of it safely.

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

The executable proof for the claims in section 9 lives in `ai_bridge/test_migration_compat.py`
(and, for the in-place upgrade itself, `ai_bridge/test_d1_migration.py`). Read section 9 before
deciding that a step is optional.

---

## 0. Ground rules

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
4. **Restoring a snapshot is a security event**, not just a data event: see section 7.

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
| 4 | **Verify** with section 6, then re-enable traffic | — |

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

## 9. What the automated tests prove, and what they do not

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
