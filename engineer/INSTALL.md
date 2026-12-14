# RFQ Desk — RC.1 engineer package: install and run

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
db/schema.sql                     generated snapshot of the bridge schema (27 tables + indexes)
db/init-db.py                     offline schema initialisation / verification
db/README.md                      what the schema is, and what is deliberately owner-side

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

docs/                             operations, troubleshooting, backup/restore, integration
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
#    Host that already has the pinned dependencies in a Python of your choice:
#    RFQ_PYTHON=/opt/rfq/bin/python bash scripts/install.sh --skip-deps --data-dir /srv/rfq-data

# 4. prove the install
python3 scripts/health-check.py            # exit 0 = ready, warnings are listed
python3 scripts/smoke-test.py              # starts the bridge, asserts the contract, stops it
```

`install.sh` never installs into the system interpreter: it creates `.venv` unless you pass
`--no-venv`. It writes `env/bridge.env` with mode `600` and refuses to overwrite an
existing one.

### Build the frontend

```bash
bash scripts/build-frontend.sh
# → app/frontend/dist/  (index.html + assets)
```

The archive ships the frontend **source and public assets**, not a prebuilt `dist/`: the
build machine for this candidate had no `node_modules` and the packaging run is offline by
policy. `scripts/build-frontend.sh` fails with a clear message (exit 3) if `node_modules` is
missing and the pnpm store is not available offline, instead of leaving a half-built tree.
`health-check.py` reports the missing `dist/` as a warning, not a failure.

## 4. Run

```bash
# terminal 1 — bridge (port 8798 by default)
bash scripts/start-bridge.sh

# terminal 2 — UI (port 8788), once dist/ exists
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
| runtime contract | `python3 scripts/smoke-test.py` | exit 0, `"passed": true` |
| schema | `python3 db/init-db.py --check --data-dir /srv/rfq-data` | 27 tables, `integrity ok` |
| UI build | `test -f app/frontend/dist/index.html` | exists after `build-frontend.sh` |
| backup | `python3 scripts/backup.py --data-dir /srv/rfq-data` | archive + sha256 printed |

## 6. Production

`scripts/install.sh` produces a **development** configuration (`APP_ENV=development`,
gateway unset, which is reported honestly as `local_development` in `/api/ai/status`). For a
production layout:

1. Set `APP_ENV=production`, `RFQ_COOKIE_SECURE=1`, `OWNER_GATEWAY_URL` and
   `OWNER_GATEWAY_VERIFY_SECRET` in `env/bridge.env`. The bridge **refuses to start** in
   production without them, and refuses a non-`Secure` cookie.
2. Install `deploy/systemd/rfq-bridge.service` and `deploy/systemd/rfq-ui.service`.
3. Put `deploy/nginx/rfq-desk.conf` behind a real certificate.
4. Read `docs/OPERATIONS.md`, then `docs/INTEGRATION-BOUNDARY.md`.

`OWNER_GATEWAY_VERIFY_SECRET` is the **service credential for the bridge** and is handed
over by the owner out of band. It is not the owner token and cannot administer the gateway.
If anyone asks you for an owner token, a signing key, or the owner gateway's D1 database,
the answer is no: those never belong on this machine.

## 7. Uninstall

Stop the services, then remove the extracted tree and the data directory. The data directory
is the only place with commercial records, attachment blobs and the SQLite store — archive
it first (`docs/BACKUP-RESTORE.md`) if the records must survive.
