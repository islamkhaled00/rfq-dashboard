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
2. inspection and review — 27 tables and their indexes in one file;
3. an integrity check: `--check` on a fresh store must report the same table count.

It is **not** a replacement for the application. A column added by a later release is not in
this file, and `schema.sql` is not replayed on an existing data directory: the running code
is the authority for a store that already exists.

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
