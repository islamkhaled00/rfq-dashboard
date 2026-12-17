# RC.2 production upgrade — IN-PLACE, for an existing owner deployment

This is the upgrade procedure for the owner deployment that **already exists**. It updates the
Worker and the database it already has. It never creates a database, never renames one, and never
runs anything against a second copy "to compare".

| Thing | Value |
|---|---|
| Worker | `rfq-owner-gateway` |
| D1 database | `rfq-owner-control` |
| D1 id | `5028fcdd-f52e-47b2-9d37-7e79634ef206` |
| Deployed version | **REQUIRED INPUT** — see §1.3. The repository records no deployment/version id anywhere (`docs/`, `owner-gateway/`, `dist/rc2-packages.json` were all checked); the id in the task brief (`46298e70-…`) is shaped like one but is not recorded in this repo, so it is not copied here as a fact. Read the live one with `wrangler deployments status` before touching anything. |
| D1 migration ledger | **absent** — `d1_migrations` has never existed on this database |
| Release source | `rc2-pack/dist/RFQ-Owner-Cloudflare-RC2.zip` — sha256 `c4d387f3cf90b4dba26b9218851bb20237a06957a1e3a9538b2eb3add6c69e4f` |

> **The one thing that must not happen:** `wrangler d1 create`. It is not in this document on
> purpose. The existing database holds the clients, grants, approvals, kill-switch state and audit
> history; a new database has none of them and the engineer's bridge would be pointing at nothing.

Companion documents: `docs/migration/OWNER_MIGRATION_RUNBOOK.md` (the RC.1 credential-model
migration in full, with the bookkeeping repair and the restore analysis),
`docs/rc2/OWNER_LOCAL_BACKUP.md` (the owner-side backup that must be current *before* this runs).

---

## 0. Ground rules

1. **Migrate first, deploy second.** The database change is additive and the old Worker ignores
   it; the new Worker refuses every credential check (`503 schema_migration_required`) until the
   column exists. `ai_bridge/test_d1_migration.py` proves both directions.
2. **One writer at a time.** Kill switch on, or the bridge's `OWNER_GATEWAY_REQUIRED` traffic
   paused, for the whole window. Never run two `wrangler d1` commands at once.
3. **Export before every write.** §3 produces the pre-change snapshot; §9b produces one again
   before any restore. An export is the only thing that survives a mistaken restore.
4. **A failure is repaired, not re-run blind.** An interrupted `migrations apply` can leave the
   schema one statement ahead of the ledger. Inspect (§2.5), repair
   (`docs/migration/repair_bookkeeping.sql`), then re-apply. Restoring a snapshot to fix
   bookkeeping is the wrong tool and it is a security event (§9).
5. **No secret is ever printed.** `wrangler secret list` shows names only; that is the only
   command in this document that touches the secret set, and its output is names, not values.
6. **Nothing in this document was executed while writing it.** Every command was checked for
   syntax against wrangler `4.175.0` (`wrangler <cmd> --help`), which satisfies the package's
   `^4.173.1`. Anything account-specific is marked REQUIRED INPUT.

---

## 1. REQUIRED INPUT — stop until each is answered

| # | Input | How to obtain it |
|---|---|---|
| 1.1 | Cloudflare account access (which human, which account, which MFA) | `npx wrangler whoami` must show the account that owns `rfq-owner-control` |
| 1.2 | Confirmation that `rfq-owner-control` / `5028fcdd-…` is the live database the Worker is bound to | `npx wrangler d1 list`, then compare with §2.2's binding output |
| 1.3 | The live deployed **version id** and its creation time | `npx wrangler deployments status --name rfq-owner-gateway --json` |
| 1.4 | Which **vars** the deployed Worker currently carries (`TOKEN_TTL_SECONDS`, `AUDIENCE`, `BRIDGE_ORIGIN`, anything added later) | printed by `wrangler deployments status` / `wrangler versions view <id>`; needed for `--keep-vars` (§6) |
| 1.5 | The **names** of the four secrets, confirmed present | `npx wrangler secret list --name rfq-owner-gateway` |
| 1.6 | Whether `clients.token_jti` already exists (decides §5 path A or B) | §2.5 |
| 1.7 | The owner's Cloudflare plan (Free / Paid) — bounds Time Travel retention and the quotas in §10 | account dashboard |
| 1.8 | The maintenance window, the on-call person on each side, and a rollback decision-maker | the change record |
| 1.9 | Whether an API-credential outage is acceptable for the window | §5 path A invalidates nothing; the **deploy** is what invalidates: after it, any client whose `token_jti` is `NULL` is refused `superseded_token` |

---

## 2. Preflight (read-only; every line is a stop condition)

Run from a private directory **outside the repository** (call it `<PRIVATE_DIR>`), because the
configuration file you are about to write contains the real database id.

```bash
cd <PRIVATE_DIR>
npx wrangler --version          # expect 4.x (package pins ^4.173.1; verified syntax on 4.175.0)
npx wrangler whoami             # the right account, with D1 + Workers edit rights
npx wrangler d1 list            # 'rfq-owner-control' present, id 5028fcdd-f52e-47b2-9d37-7e79634ef206
```

### 2.1 Private configuration

Extract the owner package **beside** the private config, outside the repository, and edit the
copy of `wrangler.toml` that came with it — that keeps `main`, `migrations/` and the real database
id in one place, which is where wrangler looks for them:

```bash
mkdir -p <PRIVATE_DIR>
unzip -q RFQ-Owner-Cloudflare-RC2.zip -d <PRIVATE_DIR>/owner-cf
$EDITOR <PRIVATE_DIR>/owner-cf/wrangler.toml      # change exactly two lines
```

```toml
name = "rfq-owner-gateway"
main = "worker.js"
compatibility_date = "2026-01-01"
workers_dev = true

[[d1_databases]]
binding = "DB"
database_name = "rfq-owner-control"                  # ← the live name, not the repo default
database_id = "5028fcdd-f52e-47b2-9d37-7e79634ef206" # ← confirmed by `d1 list`

[vars]
TOKEN_TTL_SECONDS = "3600"
AUDIENCE = "rfq-owner-gateway"
```

Every command below passes `--config <PRIVATE_DIR>/owner-cf/wrangler.toml`. Wrangler resolves
`main` and `migrations_dir` relative to the configuration file's directory, so this layout gives it
`owner-cf/worker.js` and `owner-cf/migrations/` without extra configuration.

If you must keep the config somewhere else, then `main` and `migrations_dir` have to be made
explicit (`main = "<PRIVATE_DIR>/owner-cf/worker.js"`,
`migrations_dir = "<PRIVATE_DIR>/owner-cf/migrations"`); otherwise wrangler looks for a
`migrations/` folder next to the config and, if it is missing, offers to **create an empty one** —
which then makes `migrations apply` report "no migrations to apply" for a database that has never
been migrated. If you see that prompt, you are in the wrong directory: answer no and fix the config.

**The repository's `owner-gateway/wrangler.toml` ships `database_name = "rfq-owner-gateway"` and
`database_id = "REPLACE_WITH_D1_ID"`; using it unmodified would either fail or aim at the wrong
object.** Never commit the private copy.

### 2.2 Current deployment

```bash
npx wrangler deployments status --name rfq-owner-gateway --json
npx wrangler versions list --name rfq-owner-gateway        # the last 10, for the rollback target
```

Record the current **version id**, its timestamp, and the bindings/vars it reports. This is the
rollback target in §9a. If the command reports no deployment, stop: this is not the environment
this document was written for.

### 2.3 Time Travel baseline

```bash
npx wrangler d1 time-travel info rfq-owner-control --config <PRIVATE_DIR>/owner-cf/wrangler.toml --json
```

Record the returned bookmark and its timestamp. Free plan keeps **7 days**, Paid **30**
(§10). If the bookmark is older than the window you think you have, the plan is not what you
think it is.

### 2.4 Current secret names (names only — never values)

```bash
npx wrangler secret list --name rfq-owner-gateway
```

Expect the four the package documents: `OWNER_TOKEN`, `SIGNING_KEY`, `VERIFY_SECRET`,
`OWNER_SERVICE_KEY`. Record which are present. **Do not re-put any of them** unless you are
deliberately rotating: re-putting `SIGNING_KEY` invalidates every client token, and re-putting
`VERIFY_SECRET`/`OWNER_SERVICE_KEY` requires the engineer's `env/bridge.env` to change in the same
window.

### 2.5 Database generation (this decides §5)

```bash
npx wrangler d1 execute rfq-owner-control --remote --config <PRIVATE_DIR>/owner-cf/wrangler.toml \
  --command "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
```

```bash
npx wrangler d1 execute rfq-owner-control --remote --config <PRIVATE_DIR>/owner-cf/wrangler.toml \
  --command "SELECT COUNT(*) AS has_token_jti FROM pragma_table_info('clients') WHERE name='token_jti'"
```

```bash
npx wrangler d1 migrations list rfq-owner-control --remote --config <PRIVATE_DIR>/owner-cf/wrangler.toml
```

Interpretation (the ledger is expected to be absent on this deployment):

| `d1_migrations` | `clients.token_jti` | Meaning | Go to |
|---|---|---|---|
| absent | absent | pre-RC.1 schema, unmigrated — the expected state here | §5 path A |
| absent | **present** | column landed, ledger never created (e.g. the DB was built with `d1 execute --file=schema.sql`) | §5 path B |
| present, `0001` recorded | present | consistent | §5 path C (nothing to apply) |
| present, `0001` recorded | absent | bookkeeping lies | repair first (§5 path B, step 2) |

Also record the table inventory. The RC.2 Worker needs these 13 tables to pre-exist:
`settings, clients, authorizations, revoked_tokens, revoked_families, oauth_grants,
oauth_redirects, audit, admin_sessions, owner_login, recovery, rate_limits, approvals`.
Three more (`bridge_servers`, `bridge_config_history`, `bridge_credentials`) are created by
`console-api.js` itself on first console use — their absence is not a defect. A missing table from
the first list **is** a stop condition: RC.2 does not create operational tables.

### 2.6 Security-relevant state, captured before the change

Copy the results into the change record (identifiers and counts only, no secrets):

```sql
SELECT id, revoked, enabled, platform_mode, token_jti IS NOT NULL AS has_generation FROM clients ORDER BY id;
SELECT COUNT(*) FROM oauth_grants WHERE used = 0;
SELECT COUNT(*) FROM revoked_tokens;
SELECT COUNT(*) FROM revoked_families;
SELECT COUNT(*) FROM admin_sessions WHERE revoked = 0;
SELECT COUNT(*) FROM approvals WHERE decision IS NULL AND consumed = 0;
```

### 2.7 Health, before

```bash
curl -sS https://<WORKER_HOST>/health
```

Expect `200 {"ok":true,"service":"rfq-owner-gateway",...}`. `/health` needs no auth and is safe to
poll, so it is the check that works even while everything else is refusing.

---

## 3. The final export (before any write)

A unique filename, **outside the repository**, on storage that is not the laptop that runs the
migration:

```bash
STAMP=$(date -u +%Y%m%dT%H%M%SZ)
npx wrangler d1 export rfq-owner-control --remote \
  --config <PRIVATE_DIR>/owner-cf/wrangler.toml \
  --output <EXPORT_DIR>/rfq-owner-control-pre-rc2-${STAMP}.sql
sha256sum <EXPORT_DIR>/rfq-owner-control-pre-rc2-${STAMP}.sql | tee <EXPORT_DIR>/rfq-owner-control-pre-rc2-${STAMP}.sql.sha256
```

- `--output` is required by wrangler 4; `--skip-confirmation` (`-y`) suppresses the prompt and
  nothing else.
- Keep the schema *and* the data (do not pass `--no-schema` / `--no-data`).
- Record the timestamp, byte size and sha256 in the change record. This file contains credential
  hashes and audit rows — treat it as confidential, and never attach it to a ticket.
- An export is not a substitute for §2.3's Time Travel bookmark: it is the copy you can read when
  the database will not open.

---

## 4. (Nothing to create)

There is no `d1 create` step, no second database, no "shadow" deployment used as a staging copy.
The upgrade runs against `rfq-owner-control` itself.

---

## 5. Migrate the existing database

The release ships exactly two migrations, `migrations/0001_token_jti.sql` (a bare
`ALTER TABLE clients ADD COLUMN token_jti TEXT`) and `migrations/0002_token_jti_backfill.sql` (a
deliberate `SELECT 1`). `wrangler d1 migrations apply` is the only command that **creates and
maintains the `d1_migrations` ledger** — which this deployment has never had.

> **Correction to the packaged runbook.** `owner-gateway/package/DEPLOYMENT.md` §3 tells you to run
> `d1 execute --remote --file=schema.sql` and then the two migration files by hand. On a *fresh*
> database that works and never writes the ledger; on this database it is the wrong tool twice
> over: `schema.sql` is for fresh installs, and running `0001` by hand would apply the ALTER
> without recording it, permanently desynchronising schema and bookkeeping. Use `migrations apply`.

```bash
# 1. See what wrangler thinks is pending (this also creates nothing).
npx wrangler d1 migrations list rfq-owner-control --remote --config <PRIVATE_DIR>/owner-cf/wrangler.toml
```

### Path A — expected: no `d1_migrations`, no `token_jti` (verified in §2.5)

```bash
# 2. Apply. Wrangler creates d1_migrations, runs 0001 (ALTER), runs 0002 (SELECT 1), records both.
npx wrangler d1 migrations apply rfq-owner-control --remote --config <PRIVATE_DIR>/owner-cf/wrangler.toml
```

- Interactive by design; `-y/--force` skips the confirmation prompt when you are not at a TTY.
- Wrangler captures a backup of the database around the apply; the §3 export is still the one you
  keep.
- If `0001` fails, it is rolled back and the previous state remains. Stop and read §2.5's
  interpretation table before trying anything.

### Path B — `token_jti` already present but the ledger is absent (or lies)

`migrations apply` would re-run `ALTER TABLE … ADD COLUMN token_jti`, which fails with
`duplicate column name: token_jti`. Baseline the ledger instead of fighting it:

```bash
# 1. Export again — this is a write path.
npx wrangler d1 export rfq-owner-control --remote --config <PRIVATE_DIR>/owner-cf/wrangler.toml \
  --output <EXPORT_DIR>/rfq-owner-control-pre-baseline-$(date -u +%Y%m%dT%H%M%SZ).sql

# 2. Record what already landed. The file is idempotent and never drops/re-adds the column:
#    it deletes a ledger row whose DDL is absent, and inserts a ledger row whose DDL is present.
npx wrangler d1 execute rfq-owner-control --remote --config <PRIVATE_DIR>/owner-cf/wrangler.toml \
  --file docs/migration/repair_bookkeeping.sql

# 3. Now apply must report nothing to apply (and must not touch the column):
npx wrangler d1 migrations list rfq-owner-control --remote --config <PRIVATE_DIR>/owner-cf/wrangler.toml
npx wrangler d1 migrations apply rfq-owner-control --remote --config <PRIVATE_DIR>/owner-cf/wrangler.toml
```

`docs/migration/repair_bookkeeping.sql` is the repository's own repair, written for exactly this
disagreement. Its `d1_migrations` DDL is byte-for-byte the table wrangler 4.175.0 creates
(`wrangler-dist/cli.js`: `id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT UNIQUE,
applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP NOT NULL`), so the ledger it writes is the one
`migrations apply` and `migrations list` read.

### Path C — ledger consistent

Nothing to apply. Record it and go to §6.

### Verify the migration (all four, before deploying anything)

```bash
npx wrangler d1 execute rfq-owner-control --remote --config <PRIVATE_DIR>/owner-cf/wrangler.toml \
  --command "SELECT id, name, applied_at FROM d1_migrations ORDER BY id"
npx wrangler d1 execute rfq-owner-control --remote --config <PRIVATE_DIR>/owner-cf/wrangler.toml \
  --command "SELECT COUNT(*) AS has_token_jti FROM pragma_table_info('clients') WHERE name='token_jti'"
npx wrangler d1 execute rfq-owner-control --remote --config <PRIVATE_DIR>/owner-cf/wrangler.toml \
  --command "SELECT COUNT(*) FROM clients"
npx wrangler d1 migrations list rfq-owner-control --remote --config <PRIVATE_DIR>/owner-cf/wrangler.toml
```

Expected: two ledger rows (`0001_token_jti.sql`, `0002_token_jti_backfill.sql`), `has_token_jti = 1`,
the client count unchanged from §2.6, and `migrations list` reporting nothing pending. The old
Worker keeps working through all of this — it does not read the new column.

---

## 6. Deploy the Worker from the owner package

From the **extracted** owner package (not the repository), so that what you deploy is what was
packaged and scanned. This is the same `<PRIVATE_DIR>/owner-cf` tree §2.1 configured:

```bash
# 1. Verify the archive before trusting it (the sha256 recorded at packaging time).
sha256sum RFQ-Owner-Cloudflare-RC2.zip
#    c4d387f3cf90b4dba26b9218851bb20237a06957a1e3a9538b2eb3add6c69e4f
cd <PRIVATE_DIR>/owner-cf
sha256sum -c SHA256SUMS.txt

# 2. Syntax and an offline bundle: no network, no account, no side effects.
for f in worker.js console-api.js owner-console.js operation-policy.js; do node --check "$f"; done
npm ci                                   # installs wrangler ^4.173.1 from the lockfile
npx wrangler deploy --dry-run --config <PRIVATE_DIR>/owner-cf/wrangler.toml
#    expect: env.DB (rfq-owner-control)  D1 Database, TOKEN_TTL_SECONDS, AUDIENCE
#    if the dry run prints a different database name, your --config is not the private one. Stop.

# 3. Deploy.
npx wrangler deploy --config <PRIVATE_DIR>/owner-cf/wrangler.toml --keep-vars
```

**`--keep-vars` is not optional on an existing deployment.** Wrangler 4 deletes the Worker's
existing plaintext vars before setting the ones in the configuration file, unless the flag is
passed (`wrangler deploy --help`: "When not used (or set to false), Wrangler will delete all vars
before setting those found in the Wrangler configuration."). The package's `DEPLOYMENT.md` writes
the file for a first deploy and does not mention this — on an upgrade it would silently drop any
var that had been added since (`BRIDGE_ORIGIN`, tuned `TOKEN_TTL_SECONDS`, and anything the console
wrote as a var). Secrets are **not** touched by a deploy; vars are.

`worker.js` imports `./console-api.js`, `./owner-console.js` and `./operation-policy.js`
(relative, lines 6–8), so all four files must sit in the directory you deploy from; a partial
extraction fails at bundle time rather than at run time.

---

## 7. Preserve and re-confirm the secrets

After the deploy, and before announcing the window closed:

```bash
npx wrangler secret list --name rfq-owner-gateway
```

The same four names must still be there: `OWNER_TOKEN`, `SIGNING_KEY`, `VERIFY_SECRET`,
`OWNER_SERVICE_KEY`. **Names only — never print or paste a value.** A deploy does not delete
secrets; if one is missing here, it was missing before the deploy and the engineer's bridge has
been failing closed, which is a separate incident.

| Secret | Held by | Survives this upgrade | Rotation impact |
|---|---|---|---|
| `OWNER_TOKEN` | the owner | yes | console sign-in only |
| `SIGNING_KEY` | Worker | yes | **every issued client token becomes invalid** |
| `VERIFY_SECRET` | Worker + engineer bridge | yes | must be changed on both sides in the same window |
| `OWNER_SERVICE_KEY` | Worker + engineer bridge | yes | same; console backup/service panels stop until both sides match |

---

## 8. Verification matrix

Run in this order; each row is a pass/fail, not a formality.

| # | Check | Command | Expected |
|---|---|---|---|
| V1 | Worker alive | `curl -sS https://<WORKER_HOST>/health` | `200 {"ok":true,"service":"rfq-owner-gateway",…}` |
| V2 | New version serving | `npx wrangler deployments status --name rfq-owner-gateway --json` | the version id/timestamp from the deploy, 100% of traffic |
| V3 | Schema probe satisfied | `curl -sS -X POST https://<WORKER_HOST>/v1/verify -H 'content-type: application/json' -d '{"token":"probe"}'` | **not** `503 schema_migration_required`; `401 invalid_token` is the expected answer once the column exists. The probe runs before the token is validated (`worker.js` `tokenJtiReady`), so no real credential is needed |
| V4 | Ledger consistent | `wrangler d1 migrations list … --remote` | nothing pending |
| V5 | Column present | `SELECT COUNT(*) … pragma_table_info('clients')` | `1` |
| V6 | Data preserved | `SELECT COUNT(*) FROM clients` (and §2.6 queries again) | identical to the §2.6 snapshot |
| V7 | Secrets intact | `wrangler secret list --name rfq-owner-gateway` | four names present |
| V8 | Vars intact | `wrangler deployments status … --json` / `versions view <id>` | the §1.4 list, nothing dropped by the deploy |
| V9 | Console reachable | open `https://<WORKER_HOST>/owner`, sign in with `OWNER_TOKEN` | login succeeds; clients, grants, approvals, audit, kill switch all render |
| V10 | Bridge handshake | one real client call through the bridge | succeeds, or `401 superseded_token` **only** for a client the owner has not reissued (§9) |
| V11 | Kill switch still what it was | `curl -sS https://<WORKER_HOST>/health` → `controls`, and the console toggle | the state captured in §2.7, unchanged |
| V12 | Console server panels | console → bridge server panel | `bridge_servers`/`bridge_config_history` appear on first use (created lazily); no `no such table` |

---

## 9. Rollback

Two different failures, two different tools. Using the wrong one is how a bad hour becomes a bad
day.

### 9a. Worker failure, database fine (the normal case)

```bash
npx wrangler deployments status --name rfq-owner-gateway --json     # confirm the current id
npx wrangler rollback <VERSION_ID> --config <PRIVATE_DIR>/owner-cf/wrangler.toml \
  --name rfq-owner-gateway -m "RC.2 upgrade rollback"
```

- `version-id` is a **positional** argument (`wrangler rollback [version-id]`, verified on 4.175.0);
  `--name` selects the Worker, `-m` records the reason, `-y` skips the prompt.
- A rollback creates a new deployment pinned at 100% to that version. It does **not** touch D1:
  the migrated column stays, and the old Worker ignores it. Schema-then-code is a supported state;
  that is exactly why the order in §0 is migrate-first.
- Rollback targets are the **100 most recent versions**, and versions older than **30 days** can be
  deleted, so the id must come from §2.2 and be written down before the change, not found
  afterwards.
- Rollback is refused if a bound resource (the D1 binding, a KV namespace, a queue) no longer
  exists. Nothing in this procedure removes a binding.

### 9b. Database damage

```bash
# 1. Export the damaged database first — a restore destroys the evidence.
npx wrangler d1 export rfq-owner-control --remote --config <PRIVATE_DIR>/owner-cf/wrangler.toml \
  --output <EXPORT_DIR>/rfq-owner-control-post-incident-$(date -u +%Y%m%dT%H%M%SZ).sql

# 2. Restore to the bookmark captured in §2.3 (or a timestamp inside the retention window).
npx wrangler d1 time-travel restore rfq-owner-control --bookmark <BOOKMARK_ID> \
  --config <PRIVATE_DIR>/owner-cf/wrangler.toml
#    or: --timestamp <unix seconds | RFC3339>
```

- Retention: **7 days on Workers Free, 30 days on Workers Paid** (§10). A bookmark older than the
  window does not restore.
- Then re-run §2.5. A restored snapshot is at the **pre-migration** schema: either it has no
  `token_jti` (re-apply §5) or it has one and its ledger may disagree (repair, §5 path B).
- Then re-run §7 and §8, and perform the reconciliation below **before** re-enabling traffic.

### 9c. Warning: a restore revives authority that was revoked

D1 Time Travel restores rows, not intent. Restoring to a point before the last security-relevant
write silently undoes that write. On this deployment, specifically:

- **`clients.token_jti`** goes back to its older value, so the older credential generation becomes
  valid again and the one the owner believes is current stops working. `NULL` is refused by RC.2,
  but a pre-RC.1 Worker accepts it.
- **Rotations after the bookmark are undone** — a credential the owner replaced starts working.
- **`revoked_tokens` / `revoked_families`** rows deleted after the bookmark come back missing, so an
  explicitly revoked OAuth token or family is accepted again.
- **`oauth_grants.used` / `minted`** revert, so a grant that was already spent can be replayed.
- **`approvals`** rows decided or consumed after the bookmark revert to pending: an approval the
  owner already spent becomes spendable a second time.
- **`admin_sessions`** revoked after the bookmark come back live — a console session the owner
  killed is alive again.
- **RC.2-specific:** `bridge_credentials.revoked_at` reverts, so a revoked bridge service credential
  is accepted again; `bridge_servers.state` / `settings.bridge_origin` revert, so the Worker may
  start trusting the **old** bridge origin — an origin that might now belong to someone else.

Reconciliation, in this order, before any traffic:

1. List every client, mark which generation is current (`token_jti`), and **reissue every credential
   whose generation predates the incident**. Do not "restore" a generation by re-writing the old
   value.
2. `POST /v1/revoke` (or console → revoke) for every token/family that was revoked after the
   bookmark.
3. Re-decide or discard every pending approval that the owner did not request after the restore.
4. Revoke and reissue every `bridge_credentials` row whose `revoked_at` is now `NULL` but should not
   be, and re-confirm `settings.bridge_origin` / `bridge_servers.state` against the bridge the
   engineer is actually running.
5. Kill-switch on → fix the generation state → kill-switch off. Record each step in the change
   record; this is a security event, not a data event.

---

## 10. Cloudflare limits that bound this procedure (verified)

Checked against Cloudflare's own documentation on 2026-12-17. Figures below are the **Free** plan;
anything about *your* plan is REQUIRED INPUT (§1.7).

| Limit | Free | Paid | Source |
|---|---|---|---|
| D1 rows read | **5 million / day** | first 25 billion / month, then $0.001/M | <https://developers.cloudflare.com/d1/platform/pricing/> |
| D1 rows written | **100,000 / day** | first 50 million / month, then $1.00/M | same |
| D1 storage | **5 GB total per account**; 500 MB per database | 1 TB per account; 10 GB per database, first 5 GB included | <https://developers.cloudflare.com/d1/platform/limits/> and the pricing page |
| D1 databases | 10 | 1,000,000 (100,000 included) | limits page |
| Time Travel (point-in-time recovery) | **7 days** | 30 days | limits page; also stated by `wrangler d1 time-travel restore --help` |
| Time Travel restores | 10 restores per 10 minutes, per database | same | limits page |
| Queries per Worker invocation | 50 | 1,000 | limits page |
| Worker requests | **100,000 / day** | no limit | <https://developers.cloudflare.com/workers/platform/limits/> |
| Worker CPU time | 10 ms / request | 5 min | same |
| Worker subrequests | 50 / request | 10,000 / request | same |
| Rollback targets | 100 most recent versions; versions older than 30 days may be deleted | same | <https://developers.cloudflare.com/workers/configuration/versions-and-deployments/rollbacks/> |

What this means for the upgrade, concretely:

- **The migration is tiny against the quota but not free**: `ALTER TABLE … ADD COLUMN` and the
  `d1_migrations` inserts count as rows written (DDL "may contribute to a mix of read and write
  rows"). Two ledger rows plus the schema change is a rounding error against 100,000/day.
- **The exports are reads**, and a full export of a control-plane database (hundreds of rows, not
  millions) is cheap. Do not run exports in a loop.
- **A restore is capped at 10 per 10 minutes per database** — a "try a few bookmarks until one
  looks right" loop will hit that ceiling.
- **7 days of Time Travel on Free** means a Free-plan deployment discovered broken eleven days
  later has no point-in-time recovery. §3's export is then the only option.
- **100,000 Worker requests/day on Free** is the ceiling the owner console, the bridge's
  `/v1/verify` calls and every client share. A busy bridge can exhaust it; when it does, calls fail
  at the edge with Workers' own error, not a bridge error.

**REQUIRED INPUT / not verified here:** the account's actual plan, current usage against these
quotas (dashboard → D1 → Metrics → Row Metrics; Workers → Metrics), whether a spending limit is
configured, and the zone's request-body limit if a reverse proxy fronts the Worker. This document
will not invent numbers for any of them.

---

## 11. What the packaged runbook gets wrong (corrections applied here)

`owner-gateway/package/DEPLOYMENT.md` is a **fresh-install** guide. Read as an upgrade procedure it
would damage this deployment:

| Packaged text | Problem on an existing deployment | Correction here |
|---|---|---|
| §2 `npx wrangler d1 create rfq-owner-gateway` | creates a **second** database; the Worker would then point at an empty one, and the real control-plane rows would be orphaned | §4: no create step at all |
| §3 `d1 execute --remote --file=schema.sql` then each migration file by hand | never creates `d1_migrations`; applying `0001` by hand desynchronises schema and ledger permanently (and the file is not idempotent — a second run is `duplicate column name`) | §5: `d1 migrations apply` is the only path; `repair_bookkeeping.sql` baselines when the column already exists |
| §2 `database_name = "rfq-owner-gateway"` | the live database is `rfq-owner-control` | §2.1 private config, `--config` on every command |
| (implicit) run `migrations apply` from any directory | wrangler resolves `migrations_dir` relative to the config, and offers to create an **empty** `migrations/` if it is missing — after which `apply` reports "nothing to apply" on an unmigrated database | §2.1 keeps the config beside the package's own `migrations/`, and §2.1 says to refuse that prompt |
| §5 `npx wrangler deploy` | silently drops existing **vars** (wrangler 4 deletes vars before setting the config's own) | §6 `--keep-vars`, plus §1.4/§8 V8 |
| §9 `npx wrangler rollback` with no version id | rolls back to "the previous version" — not necessarily the one you recorded, and not reproducible | §9a `wrangler rollback <VERSION_ID>` positional |
| §9 "D1 keeps a point-in-time backup for 30 days" | true only on Workers Paid; Free keeps 7 | §10, with the plan marked REQUIRED INPUT |
| No export step before schema work | a failed in-place migration with no export is unrecoverable beyond Time Travel | §3 unique-file export outside the repo, plus §9b's post-incident export |
| No secret inventory | a deploy that changes the Worker's *name* or a hasty `secret put` invalidates credentials with no record of what existed | §2.4 / §7 names-only secret inventory |

---

## 12. Sign-off

| Field | Value |
|---|---|
| Change record | `<TICKET_ID>` |
| Operator / rollback decision-maker | `<OPERATOR>` / `<ROLLBACK_OWNER>` |
| Window (UTC) | `<START>` → `<END>` |
| Pre-change version id / timestamp | from §2.2 |
| Pre-change bookmark / timestamp | from §2.3 |
| Pre-change export path / sha256 / bytes | from §3 |
| Secrets present before / after (names) | from §2.4 / §7 |
| Ledger state before / after | from §2.5 / §5 |
| V1–V12 results | pass / fail, one line each |
| Data counts before / after | from §2.6 / §8 V6 |
| Incidents, rollbacks, restores | none, or the full §9c reconciliation record |
