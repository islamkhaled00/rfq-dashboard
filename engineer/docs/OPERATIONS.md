# Operations — running the engineer-hosted half

Everything here concerns **one machine**: the one that hosts the bridge and the built UI.
The owner's Cloudflare Worker + D1 gateway is a different origin, a different owner and a
different failure domain. Nothing in this document asks you to touch it.

## 1. Processes and ports

| Process | Port | Bind | Purpose | Unit |
|---|---|---|---|---|
| bridge (`python -m ai_bridge`) | 8798 | `127.0.0.1` | MCP `/mcp`, owner REST `/api/ai/*`, SQLite store | `rfq-bridge.service` |
| UI (`scripts/serve-ui.py`) | 8788 | `127.0.0.1` | static `app/frontend/dist` | `rfq-ui.service` |
| nginx (production) | 443 | public | TLS, serves `dist/`, proxies `/api/ai/` | distro unit |

Two invariants the code enforces, so do not fight them:

* **Host.** The bridge answers only `Host: 127.0.0.1:<its port>`. A proxy must forward that
  value, not the public hostname.
* **Origin.** Cookie-authenticated mutations require the exact `--ui-origin` origin plus the
  `X-RFQ-Review: 1` header. A proxy that rewrites `Origin` turns owner actions into `403`.

Start order does not matter (the UI is static); stop order does: stop the UI, then the
bridge, if you want no half-open requests in the log.

## 2. First start

```bash
RFQ_PYTHON=/srv/rfq-desk/.venv/bin/python bash scripts/start-bridge.sh --check
bash scripts/start-bridge.sh
```

The bridge prints the loopback endpoint and the path of the single-use owner file. It does
**not** print the bootstrap code, and it must not be made to. Open
`<data-dir>/owner-access.html` locally and click the link within 15 minutes. Consuming it
creates a 12-hour `HttpOnly`, `SameSite=Strict` cookie scoped to `/api/ai`.

A new store starts with intake **disabled** and zero clients. Enabling intake and minting a
client credential are owner decisions, not installation steps.

## 3. Day-to-day commands

```bash
systemctl status rfq-bridge rfq-ui
journalctl -u rfq-bridge -n 200 --no-pager      # access logging is disabled by design
journalctl -u rfq-bridge -f

curl -s http://127.0.0.1:8798/api/ai/status | python3 -m json.tool
python3 scripts/health-check.py --data-dir /srv/rfq-data
python3 db/init-db.py --check --data-dir /srv/rfq-data
```

Interpretation of `/api/ai/status`:

| Field | Meaning |
|---|---|
| `enabled` | intake switch. `false` is the correct state for a fresh store |
| `authenticated` | whether the caller holds a live owner session |
| `kill_switch` | the gateway's switch, mirrored. `true` means every protected operation is refused |
| `publish_connected` | whether publishing is wired. `false` in RC.1 engineering builds |
| `central_api_version` | schema/API generation. `19` for this package |

Anything other than HTTP `200` on `/api/ai/status` means the process is not healthy; check
the journal for the startup exception (configuration is refused loudly, before binding).

## 4. Logs, retention and what not to log

* Access logging is deliberately disabled: request paths and bootstrap query strings must
  not reach a log file.
* `journald` is the only log sink. Keep the default retention; there is no application log
  file to rotate.
* Never add middleware that logs headers, bodies, cookies or `/api/ai/bootstrap` queries.
* The audit table inside `rfq.sqlite3` is the authoritative audit trail, not stdout.

## 5. Upgrades

```bash
systemctl stop rfq-ui rfq-bridge
python3 scripts/backup.py --data-dir /srv/rfq-data          # always first
sha256sum -c SHA256SUMS-engineer.txt                        # verify the new archive
# unpack the new release next to the old one, then:
python3 scripts/health-check.py --data-dir /srv/rfq-data
python3 scripts/smoke-test.py                               # against the new tree
systemctl start rfq-bridge rfq-ui
```

The store is upgraded in place by the application on first start; `db/schema.sql` describes
a **fresh** database and is not replayed over an existing one (see `db/README.md`). Keep the
previous release tree until the new one has served a full business day.

## 6. Credentials you hold, and the ones you never hold

| Secret | Where it lives | Who may see it |
|---|---|---|
| Bridge service credential `OWNER_GATEWAY_VERIFY_SECRET` | `env/bridge.env`, mode 600 | the bridge process; the owner issued it out of band |
| Owner master token `OWNER_TOKEN` | owner's Cloudflare account | **never on this machine** |
| Token signing key `SIGNING_KEY` | owner's Cloudflare account | **never on this machine** |
| Client bearer tokens | issued by the owner console, shown once | the client that uses them |
| Owner bootstrap code | `<data-dir>/owner-access.html` | you, once, for 15 minutes |

Rotation: ask the owner to rotate the service credential, then replace the value in
`env/bridge.env` and restart the bridge. Rotating a client token revokes the old value
immediately, because the gateway is consulted on every protected call (no decision cache).

## 7. Failure behaviour (this is intended)

* Gateway unreachable → protected calls fail closed with `503 gateway_unavailable`. The
  local UI keeps working; nothing is published.
* Kill switch on → `503 kill_switch_active` for ordinary operations; `/health` and owner
  recovery stay reachable **on the gateway origin**, not here.
* Corrupt or unreadable store → the process refuses to start rather than serving partial
  data. Restore from a verified backup (`docs/BACKUP-RESTORE.md`).
* Disk full → SQLite returns an error, the bridge answers `5xx`, and the request is
  rejected; it does not silently drop a record.

## 8. Resource expectations

Small: a handful of staff, tens of thousands of RFQ rows. The bridge is one Uvicorn worker
with SQLite behind `BEGIN IMMEDIATE`; a 1 vCPU / 1 GB host with 20 GB disk is plenty for a
pilot, plus room for attachment blobs (default ceiling 26 MiB per file, 200 MiB per client
per day). Do not run multiple bridge processes against the same data directory — there is
no shared limiter, and SQLite write contention is not a scaling strategy.

## 9. What this half does not include

No tunnel, no Cloudflare account, no DNS, no certificate automation, no gateway code, no D1
schema, no owner console. Those belong to the owner. If an installation instruction you
receive asks you to create an `OWNER_TOKEN`, a `SIGNING_KEY`, a `wrangler.toml`, or to
apply `owner-gateway/migrations/`, it is the wrong instruction for this machine.
