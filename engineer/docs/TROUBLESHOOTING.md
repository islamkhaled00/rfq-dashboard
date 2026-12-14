# Troubleshooting

Every entry below was observed or is enforced by code in this package. Exact messages are
quoted so they can be searched.

## Start-up failures (the process exits immediately)

| Message | Cause | Fix |
|---|---|---|
| `Private data directory must be outside the project/public tree` | `--data-dir` points inside the extracted package (or inside `app/backend`) | use an absolute path outside the tree, e.g. `/srv/rfq-data` |
| `authoritative owner gateway required but OWNER_GATEWAY_URL / OWNER_GATEWAY_VERIFY_SECRET are missing: refusing to start` | `APP_ENV=production` (or `OWNER_GATEWAY_REQUIRED=1`) without the gateway pair | set both values in `env/bridge.env`; production is not allowed to opt out |
| `OWNER_GATEWAY_VERIFY_SECRET must not be the Owner Master token` | the owner's master token was pasted in as the service credential | ask the owner for the **service** credential; never put `OWNER_TOKEN` on this machine |
| `APP_ENV=production requires RFQ_COOKIE_SECURE=1 for session cookies` | production without a `Secure` cookie | set `RFQ_COOKIE_SECURE=1` and serve over TLS |
| `OWNER_GATEWAY_URL must be an absolute http(s) URL` | typo / missing scheme | e.g. `https://owner-gateway.example.workers.dev` |
| `RATE_LIMIT_BACKEND=worker requires OWNER_GATEWAY_URL and OWNER_GATEWAY_VERIFY_SECRET` | worker limiter selected without a gateway | remove the flag or configure the gateway |
| `port 8798 is already in use` (from `start-bridge.sh`) | a previous bridge is still running | stop it; the helper refuses to start a second instance |

## Dependency and environment problems

| Symptom | Cause | Fix |
|---|---|---|
| `missing modules: mcp, starlette, ...` from `health-check.py` | the interpreter has no dependencies | `bash scripts/install.sh`, or `RFQ_PYTHON=/path/to/python` |
| `error: missing modules: mcp` from `install.sh --skip-deps` | `--skip-deps` used with a bare interpreter | drop `--skip-deps` |
| `--offline needs --wheelhouse DIR` | offline install without wheels | download the pins once on a connected host, or use a prepared interpreter |
| `error: Python 3.11+ is required` | old system Python | point `RFQ_PYTHON` at 3.11+ |
| `python -m venv failed` | `python3-venv` not installed | `apt install python3-venv` or `--no-venv` |

## HTTP answers that look wrong but are correct

| Response | Meaning | What to do |
|---|---|---|
| `403 {"error": "Invalid Host"}` | the request reached the bridge with a Host other than `127.0.0.1:<port>` | point the proxy at `127.0.0.1:8798` and forward `Host: 127.0.0.1:8798` |
| `403` on an owner POST/PATCH | missing `Origin`, wrong origin, or no `X-RFQ-Review: 1` | the browser sends these; a hand-written `curl` must add them |
| `401` on `/api/ai/clients`, `/api/ai/config`, … | no owner session and no client bearer token | open the single-use owner link first |
| `503 gateway_unavailable: ...` | the owner gateway is unreachable, refusing, or its kill switch is on | check connectivity to `OWNER_GATEWAY_URL`; this is fail-closed by design |
| `503 kill_switch_active` | the owner turned the switch on | the owner must turn it off; nothing on this machine can |
| `413 Body exceeds 256 KiB` | payload sent to the MCP/JSON surface is too large | use the dedicated attachment transfer routes for anything bigger |
| `422 unsafe_attachment_name` | filename has a separator, `..`, a control character, a reserved device name, or is hidden | send a normal filename; the bridge validates instead of renaming |
| `409` on a POST | revision conflict or a changed payload under the same `external_id` | re-read the record, then update with the current revision |
| `404` on `/mcp` through nginx | the `/mcp` block is commented out (the safe default) | expose it only after the owner approves |

## Data and restore problems

| Symptom | Cause | Fix |
|---|---|---|
| `no store at /srv/rfq-data/rfq.sqlite3` from `backup.py` | wrong `--data-dir` | point it at the directory that holds `rfq.sqlite3` |
| `refusing to archive a corrupt store` | `PRAGMA integrity_check` failed | restore the last good backup, then compare audit rows |
| `archive is incomplete, missing ...` | backup copied while being truncated / damaged on transfer | re-copy; digests are checked on purpose |
| `restored store has only N tables` | archive came from a much older schema | restore a matching release's backup |
| `database is locked` | two bridge processes, or a long-running `sqlite3` shell, on the same file | one process per data directory; close ad-hoc shells |

## Frontend problems

| Symptom | Cause | Fix |
|---|---|---|
| `app/frontend/dist is not built` (warning) | `dist/` was deleted or a rebuild was interrupted | re-extract the archive, or `bash scripts/build-frontend.sh` |
| `page loads but chunks 404` | serving a stale `dist/` while `index.html` references newer hashed chunks | serve the whole directory, never a partially copied one; a rebuild replaces it atomically |
| `build-frontend.sh` exits 3 with an offline-store message | `node_modules` absent and the pnpm store lacks the lockfile's packages | run `pnpm fetch` once on a connected host, or copy `node_modules/` |
| `node N is too old` | Node < 20 | install Node 20+ (the bridge itself does not need Node) |
| UI loads but every call is `404` | served from a plain static server without `/api/ai` proxy | use nginx (`deploy/nginx/rfq-desk.conf`) or build with the dev bridge URL |

## Windows notes

* The bridge is developed and smoke-tested on Windows; `scripts/*.sh` run under git-bash.
  The Python scripts (`health-check.py`, `smoke-test.py`, `backup.py`, `restore.py`,
  `db/init-db.py`) are cross-platform and are the ones to trust when bash is unavailable.
* Data directory: use a short absolute path (`D:\rfq-data`), not a folder inside the
  extracted package. Windows ACLs — not POSIX mode bits — are what actually restrict access.
* Port 8798 is rarely taken; 8788 sometimes is by another dev server. Pass `--port`.

## When you are stuck

Collect, and share only these (no store contents, no `env/bridge.env`, no owner codes):

```bash
python3 scripts/health-check.py --json
python3 scripts/smoke-test.py --json
curl -s http://127.0.0.1:8798/api/ai/status
journalctl -u rfq-bridge -n 100 --no-pager
sha256sum -c SHA256SUMS-engineer.txt | tail -3
```
