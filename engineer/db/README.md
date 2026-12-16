# Database: what the bridge owns, and what it does not

The engineer-hosted half has exactly one database: a local SQLite file created and owned by
the bridge at `<data-dir>/rfq.sqlite3`. It holds proposals, RFQ records, suppliers,
quotations, attachments metadata, email states, clients/credentials (hashed), audit and
OAuth artefacts.

## Two schemas, two owners

| Schema | Owner | Where | In this package |
|---|---|---|---|
| Bridge store | engineer (this machine) | `<data-dir>/rfq.sqlite3` | `schema.sql` (generated snapshot), `init-db.py` |
| Owner gateway | owner (Cloudflare Worker + D1) | `owner-gateway/schema.sql`, `owner-gateway/migrations/000*.sql` | **not included** |

The gateway's D1 schema and its versioned migrations (`0001_token_jti`,
`0002_token_jti_backfill`) are owner-side. The engineer never applies them, never sees the
owner's database, and never receives `OWNER_TOKEN` or `SIGNING_KEY`. What the engineer needs
from that half is the HTTP contract only: `POST /v1/verify` and `POST /v1/authorize`, both
described in `docs/INTEGRATION-BOUNDARY.md` and `contracts/auth-and-scopes.md`.

## `schema.sql` is a snapshot, not a migration chain

The bridge materialises its own tables at startup with `CREATE TABLE IF NOT EXISTS`. The
snapshot was dumped from a live application instance during the build, so it cannot drift
from the code that is in `app/backend/ai_bridge/`. It exists for three reasons:

1. offline initialisation on a host where the Python dependencies are not installed yet
   (`--schema-only` needs nothing but the standard library);
2. inspection and review — 31 tables and their indexes in one file (27 in RC.1; RC.2 adds
   `backups`, `backup_jobs`, `backup_job_events` and `backup_download_tokens`);
3. an integrity check: `--check` on a fresh store must report the same table count.

It is **not** a replacement for the application. A column added by a later release is not in
this file, and `schema.sql` is not replayed on an existing data directory: the running code
is the authority for a store that already exists.

## Where the migrations are

There is no numbered SQL migration set on the engineer side, because the bridge does not need
one: it migrates **in process**, at startup, in the order the store is opened.

| Stage | What runs | Where |
|---|---|---|
| Tables | `CREATE TABLE IF NOT EXISTS` for every table in `schema.sql` | `ai_bridge/directory.py`, `gateway.py`, `oauth.py`, `backup_jobs.py` |
| Columns | `ALTER TABLE … ADD COLUMN` guarded by a `PRAGMA table_info` check, so a second start is a no-op | `gateway.py` (`_migrate…`), `oauth.py`, `directory.py` |
| Data | normalisation/backfill of values a new column needs | `gateway.py` (`_migrate_platform_modes`) |

Two consequences an operator has to know:

1. **Starting the new version on an existing data directory is the migration.** There is no
   separate `migrate` command to forget, and no partial state to recover from: the DDL is
   idempotent, so a crash between two statements just re-runs on the next start.
2. **`schema.sql` is a snapshot of the result, not the chain.** It is what a *fresh* store looks
   like on this release; a store that already exists is migrated in place by the code, never by
   replaying this file.

`db/MIGRATIONS.md` (generated at build time) lists every in-process DDL statement in this
release, with the file and line it comes from, so a review can see exactly what will happen to
an existing database without reading the whole package.

The owner gateway's versioned D1 migrations (`owner-gateway/migrations/0001_token_jti.sql`,
`0002_token_jti_backfill.sql`) are the owner's, are applied with `wrangler d1 execute`, and are
**not** part of this package.

## Usage

```bash
# fresh data directory, stdlib only, idempotent
python3 db/init-db.py --schema-only --data-dir /srv/rfq-data

# fresh data directory through the application itself (needs the runtime dependencies)
python3 db/init-db.py --data-dir /srv/rfq-data

# inspect an existing store without changing it
python3 db/init-db.py --check --data-dir /srv/rfq-data
```

`init-db.py` refuses a data directory inside `app/backend`, because the bridge refuses it
too. The data directory is not encrypted: protect it with filesystem permissions (mode
`700` on POSIX, an ACL for your own account on Windows) and take backups as described in
`docs/BACKUP-RESTORE.md`.
