# RFQ Desk — RC.2 engineer package: install and run

This archive is the **engineer-hosted half** of RFQ Desk: the Python bridge, the frontend
source and its build assets, the deployment material, and the integration contracts. The
owner-controlled Cloudflare Worker + D1 gateway is a separate half and is **not** in this
archive. There are no owner credentials here — no `OWNER_TOKEN`, no `SIGNING_KEY`, no
`.dev.vars`, no `wrangler.toml`, no database and no private RFQ data.

Read this file top to bottom once. Everything below is offline: nothing calls out to a
network, a platform or a mail server, and the synthetic smoke test uses a temporary
database that is deleted afterwards.

## 1. What is inside

```
INSTALL.md                        this file
manifest.json                     every file, its size and its SHA-256, plus the source commit
SHA256SUMS-engineer.txt           `sha256sum -c` compatible list
VERSION.json                      release, version and source commit

app/backend/ai_bridge/            the bridge (MCP + owner REST + SQLite store). Source, not a wheel
app/requirements.txt             Python dependency inventory (pinned)
app/frontend/                     frontend source, public build assets, lockfile and build config
app/frontend/public/              assets Vite copies verbatim (fonts, icons, rfq-module)
db/schema.sql                     generated snapshot of the bridge schema (31 tables + indexes)
db/init-db.py                     offline schema initialisation / verification
db/README.md                      what the schema is, and what is deliberately owner-side
db/MIGRATIONS.md                  every in-process DDL statement this release applies (generated)

scripts/install.sh                create the venv, the data directory and the env file
scripts/start-bridge.sh           start the bridge with the env file applied
scripts/health-check.py           environment / layout / data / dependency check
scripts/smoke-test.py             boots the bridge on a temporary port and asserts the contract
scripts/build-frontend.sh         pnpm install + build into app/frontend/dist
scripts/serve-ui.py               loopback static server for the built UI
scripts/backup.py                 consistent SQLite backup + attachments + hashes
scripts/restore.py                verify and restore a backup into a fresh data directory
scripts/verify-package.py         re-verify this archive's checksums on the target host

env/bridge.env.example            environment template, placeholders only
deploy/systemd/rfq-bridge.service systemd unit (bridge)
deploy/systemd/rfq-ui.service     systemd unit (static UI)
deploy/nginx/rfq-desk.conf        reverse-proxy example (TLS, /api/ai, streaming uploads)

docs/                             operations, troubleshooting, backup/restore, integration,
                                  and the RC.2 backup/restore API reference (BACKUP-API.md)
contracts/                        connector + auth contracts (the integration you will implement)
generated/                        tool registry, scopes, OpenAPI, dependency inventory
examples/                         env and platform-registration examples (placeholders)
mock_connector/                   non-production mock implementing the connector contract
tests/test_connector_contract.py  the acceptance suite your connector must pass unmodified
```

## 2. Prerequisites

| Requirement | Version | Why |
|---|---|---|
| Linux or Windows 10+ | — | the package is developed on Windows, deployed on Linux |
| Python | 3.11+ (tested on 3.14) | bridge runtime |
| Node.js | 20+ (tested on 24) | only to build the frontend |
| pnpm | 9+ via corepack | only to build the frontend |
| sqlite3 | any | optional; `db/init-db.py` uses Python's bundled module |

Two rules that are enforced by the code, not by convention:

1. **The data directory must live outside the application tree.** The bridge refuses to
   start with a data directory inside its own project tree. Use `/srv/rfq-data` (Linux) or
   `D:\rfq-data` (Windows), never a folder inside the extracted package.
2. **The bridge is loopback-only.** It binds `127.0.0.1` and validates the `Host` header.
   Reaching it from another machine requires the reverse proxy described in
   `docs/PRODUCTION_PROXY.md`, not a firewall change.

## 3. Install

```bash
# 1. verify the archive before you trust it
sha256sum -c SHA256SUMS-engineer.txt        # every line must say OK

# 2. unpack somewhere normal
unzip RFQ-Desk-Engineer-RC1-v19.zip -d /srv/rfq-desk
cd /srv/rfq-desk

# 3. install (creates .venv, data directory and env/bridge.env from the template)
bash scripts/install.sh --data-dir /srv/rfq-data

#    Air-gapped or offline host, with a prepared wheelhouse:
#    bash scripts/install.sh --offline --wheelhouse /media/wheels --data-dir /srv/rfq-data
#
#    Build that wheelhouse on a connected host, from the same manifest the install reads:
#    python3 -m pip download -r app/requirements.txt -d /media/wheels
#
#    Host that already has the pinned dependencies in a Python of your choice:
#    RFQ_PYTHON=/opt/rfq/bin/python bash scripts/install.sh --skip-deps --data-dir /srv/rfq-data

# 4. prove the install
python3 scripts/health-check.py            # exit 0 = ready, warnings are listed
python3 scripts/smoke-test.py              # starts the bridge, asserts the contract, stops it
```

`install.sh` never installs into the system interpreter: it creates `.venv` unless you pass
`--no-venv`. It writes `env/bridge.env` with mode `600` and refuses to overwrite an
existing one.

### Dependencies are declared, installed, then proven

`app/requirements.txt` is the whole runtime inventory and `scripts/install.sh` installs that file
and nothing else. When pip finishes — or when `--skip-deps` reused an interpreter — the install runs
one verification pass and refuses to continue unless every declared distribution is present,
`Africa/Cairo` resolves and the bridge package imports.

`tzdata` is in that inventory deliberately. Windows and most CI images ship no IANA time-zone
database, so `zoneinfo.ZoneInfo("Africa/Cairo")` raises there; the backup date filters and the
manifest display strings bind to that zone, so the backup foundation refuses to load without it and
the whole bridge exits 1. Declaring the wheel makes the zone a dependency of this package instead of
an accident of the host.

Two exit codes mean two different fixes:

| Exit | Meaning | Fix |
|---|---|---|
| `3` | pip itself failed: no matching wheel, no network, broken venv | repair the index, the wheelhouse or the venv, then re-run |
| `4` | a declared dependency is not installed, or `Africa/Cairo` does not resolve, or the bridge package does not import | put the wheel the message names into the wheelhouse, or re-run without `--offline` |

Nothing is retried silently: the install stops at the first missing dependency and names it, its
manifest and the command that produces a complete wheelhouse.

### The frontend is already built

`app/frontend/dist/` ships in the archive: `index.html`, the hashed JS/CSS chunks, the
fonts, the images and the `rfq-module/` assets. Nothing has to be installed or compiled to
open the UI.

```bash
python3 scripts/serve-ui.py --port 8788     # http://127.0.0.1:8788/rfq
```

Rebuild only if you change the frontend source. The build needs node 20+ and a `node_modules`
that matches the committed lockfile; on a host without network use
`bash scripts/build-frontend.sh --offline` after priming the pnpm store, or
`--no-install` when `node_modules` is already populated:

```bash
bash scripts/build-frontend.sh              # → app/frontend/dist/  (index.html + assets)
```

The lockfile is authoritative: the package was built from it and no dependency version was
changed to make the build succeed. `health-check.py` reports the dist state (file count and
size) and treats a missing `dist/` as a warning, because the running bridge does not need it.

## 4. Run

```bash
# terminal 1 — bridge (port 8798 by default)
bash scripts/start-bridge.sh

# terminal 2 — UI (port 8788), serving the shipped app/frontend/dist
python3 scripts/serve-ui.py --port 8788
```

Open the single-use owner link the bridge wrote on startup:

```
/srv/rfq-data/owner-access.html
```

Open that **file** locally and click the link; it is valid for 15 minutes and is consumed on
first use. Never paste the code into chat, tickets, screenshots or another archive. The
bootstrap code is never written to the process log.

Then open <http://127.0.0.1:8788/rfq?view=ai>. A new store starts with intake **disabled**
and with no clients; enable intake and create a client in the owner console only if you are
authorised to do so.

### Health endpoints

```bash
curl -s http://127.0.0.1:8798/api/ai/status | python3 -m json.tool
```
```json
{"service": "rfq-ai-bridge", "enabled": false, "authenticated": false,
 "endpoint": "http://127.0.0.1:8798/mcp", "publish_connected": false,
 "central_api_version": 19, "ui_origin": "http://127.0.0.1:8788", "kill_switch": false}
```

`/api/ai/status` is the only unauthenticated route. Everything else answers `401` without an
owner session or a client bearer token, and that is the correct answer.

## 5. Verify the installation

| Step | Command | Expected |
|---|---|---|
| checksums | `sha256sum -c SHA256SUMS-engineer.txt` | all `OK` |
| package re-check | `python3 scripts/verify-package.py` | `verified: N files` |
| environment | `python3 scripts/health-check.py` | exit 0, `"status": "ok"` |
| zone data | `python3 scripts/health-check.py --json` | `"check": "timezone", "status": "ok"` |
| runtime contract | `python3 scripts/smoke-test.py` | exit 0, `"passed": true` |
| schema | `python3 db/init-db.py --check --data-dir /srv/rfq-data` | 31 tables, `integrity ok` |
| UI assets | `test -f app/frontend/dist/index.html` | present in the archive (no build needed) |
| backup | `python3 scripts/backup.py --data-dir /srv/rfq-data` | archive + sha256 printed |

## 6. Production

`scripts/install.sh` produces a **development** configuration (`APP_ENV=development`,
gateway unset, which is reported honestly as `local_development` in `/api/ai/status`). For a
production layout:

1. Set `APP_ENV=production`, `RFQ_PUBLIC_ORIGIN=https://<your public origin>`,
   `RFQ_COOKIE_SECURE=1`, `OWNER_GATEWAY_URL` and `OWNER_GATEWAY_VERIFY_SECRET` in
   `env/bridge.env` (add `OWNER_GATEWAY_REQUIRED=1`, `RATE_LIMIT_BACKEND=worker` and
   `RFQ_ALLOW_HTTPS_ORIGIN=1` for the RC.1 layout). The bridge **refuses to start** in
   production without them, and refuses a non-`Secure` cookie. `RFQ_PUBLIC_ORIGIN` is the one
   public origin: it is the OAuth issuer, both `/.well-known` documents, the advertised
   endpoints, the `resource` and the token audience, and it is never taken from a `Host`
   header. Every one of those refusals names the variable it is missing and why.
2. Install `deploy/systemd/rfq-bridge.service` and `deploy/systemd/rfq-ui.service`.
3. Put `deploy/nginx/rfq-desk.conf` behind a real certificate. If an MCP client is expected to
   discover the server, also forward `/.well-known/oauth-authorization-server` and
   `/.well-known/oauth-protected-resource` to the bridge.
4. Read `docs/OPERATIONS.md`, then `docs/INTEGRATION-BOUNDARY.md`.

`OWNER_GATEWAY_VERIFY_SECRET` is the **service credential for the bridge** and is handed
over by the owner out of band. It is not the owner token and cannot administer the gateway.
If anyone asks you for an owner token, a signing key, or the owner gateway's D1 database,
the answer is no: those never belong on this machine.

## 7. Uninstall

Stop the services, then remove the extracted tree and the data directory. The data directory
is the only place with commercial records, attachment blobs and the SQLite store — archive
it first (`docs/BACKUP-RESTORE.md`) if the records must survive.
