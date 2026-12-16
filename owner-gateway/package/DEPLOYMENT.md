# Deploying the Owner Gateway (RC.2)

Everything below happens on **the owner's own machine**, in the owner's own Cloudflare account.
The engineer is not involved and receives only two things at the end: the Worker URL and the
service credential (§6).

Prerequisites: Node 20+, a Cloudflare account, and a terminal. Wrangler is a dev dependency of
this package (`package.json` + `package-lock.json`); install it once, from this directory:

```bash
npm ci                    # installs wrangler from the lockfile; no Cloudflare account needed
npx wrangler --version    # 4.x
```

Every command below runs from the directory this file is in (the package root).

---

## 1. Log in

```bash
npx wrangler login
```

A browser window opens; authorise the account that will own the gateway. On a headless machine
use `CLOUDFLARE_API_TOKEN` instead — a token with **Workers Scripts: Edit** and
**D1: Edit** is enough. Check you are in the right account:

```bash
npx wrangler whoami
```

## 2. Create the D1 database

```bash
npx wrangler d1 create rfq-owner-gateway
```

The command prints a `[[d1_databases]]` block. Copy **only** the `database_id` value into
`wrangler.toml`, replacing the placeholder:

```toml
[[d1_databases]]
binding = "DB"
database_name = "rfq-owner-gateway"
database_id = "REPLACE_WITH_D1_ID"     # ← the uuid wrangler just printed
```

Nothing else in `wrangler.toml` needs editing to deploy. `TOKEN_TTL_SECONDS` (3600) and
`AUDIENCE` are plain vars and are correct for a first deployment; `TOKEN_TTL_SECONDS` is how
long a client credential lives, and `GRANT_TTL_SECONDS` (default 120, max 600) is how long an
approval lives — both may be tuned later.

The placeholder is deliberately not a valid id: `wrangler deploy --dry-run` will parse the file
and print the binding, and the deploy will fail rather than silently target an account.

## 3. Apply the schema and the migrations

Order matters: the schema creates the tables, `0001` adds the `token_jti` column that RC.1
credential rotation depends on, and `0002` is an explicit no-op.

```bash
npx wrangler d1 execute rfq-owner-gateway --remote --file=schema.sql
npx wrangler d1 execute rfq-owner-gateway --remote --file=migrations/0001_token_jti.sql
npx wrangler d1 execute rfq-owner-gateway --remote --file=migrations/0002_token_jti_backfill.sql
```

Verify:

```bash
npx wrangler d1 execute rfq-owner-gateway --remote \
  --command "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
```

You should see `admin_sessions, approvals, audit, authorizations, clients, oauth_grants,
oauth_redirects, owner_login, rate_limits, recovery, revoked_families, revoked_tokens,
settings`.

Three more tables — `bridge_servers`, `bridge_config_history`, `bridge_credentials` — are created
by `console-api.js` itself (`CREATE TABLE IF NOT EXISTS`) the first time a server-management panel
is used. They are control-plane rows too: which bridge origin is active, what was switched when,
and which service credential was revoked. They appear after the first console visit, not before.

For a local dry run of the same statements, use `--local` and the same files; `npm run
d1:local` does the schema in one step.

## 4. Put the four secrets

Secrets are typed at the prompt and stored encrypted by Cloudflare. They never enter this
package, `wrangler.toml`, or a backup.

```bash
npx wrangler secret put OWNER_TOKEN        # long random; you type it at the console login
npx wrangler secret put SIGNING_KEY        # long random; signs every client credential
npx wrangler secret put VERIFY_SECRET      # long random; the engineer's bridge holds the same value
npx wrangler secret put OWNER_SERVICE_KEY  # 24+ characters; the engineer's bridge holds the same value
```

What each one is, and who must never see it:

| Secret | Who uses it | Reaches the engineer? |
|---|---|---|
| `OWNER_TOKEN` | you, to open the console and to call the administrative routes | **never** |
| `SIGNING_KEY` | the Worker, to sign client credentials | **never** |
| `VERIFY_SECRET` | the Worker and the bridge: the `POST /v1/verify` / `/v1/authorize` handshake | yes — this is the one credential the engineer's bridge is configured with |
| `OWNER_SERVICE_KEY` | the bridge's backup/service routes; the console sends it as `x-owner-service-key` | yes — the service credential, 24+ chars |

Generate each with a local tool, e.g. `python -c "import secrets;print(secrets.token_urlsafe(32))"`.
Keep them in your password manager. Rotating `SIGNING_KEY` invalidates every client token;
rotating `VERIFY_SECRET` or `OWNER_SERVICE_KEY` requires updating `env/bridge.env` on the
engineer's server in the same window.

Optional vars (set in `wrangler.toml` `[vars]`, not secrets):

```toml
# where the engineer's bridge lives, for the console's server-backed panels.
# The console can also store this in D1 (settings.bridge_origin) and prefers that value.
BRIDGE_ORIGIN = "https://rfq-desk-engineer.example.com"
```

## 5. Deploy

```bash
npx wrangler deploy --dry-run          # offline: bundles worker.js and prints the binding
npx wrangler deploy                    # uploads to your account
```

The dry run is the check to run before every deploy: it resolves `main`, bundles every import,
and prints the bindings and vars it would publish. It needs no network and no login.

After a real deploy, Wrangler prints the Worker URL (`https://<name>.<subdomain>.workers.dev`).
Record it:

* open it in a browser and sign in with `OWNER_TOKEN`;
* the console is the only supported entry point — there is no anonymous route, and the kill
  switch, clients, grants, approvals and audit are all inside it.

## 6. Hand over exactly two things

1. the Worker URL, and
2. the values of `VERIFY_SECRET` and `OWNER_SERVICE_KEY` — via your password manager, not email.

The engineer's `env/bridge.env` then carries:

```text
OWNER_GATEWAY_URL=https://<name>.<subdomain>.workers.dev
OWNER_GATEWAY_VERIFY_SECRET=<VERIFY_SECRET>
OWNER_SERVICE_KEY=<OWNER_SERVICE_KEY>
OWNER_GATEWAY_REQUIRED=1
```

Nothing else crosses the boundary — no `OWNER_TOKEN`, no `SIGNING_KEY`, no D1 id.

## 7. What this database must never hold

D1 is a **control-plane** database. It stores clients, scopes, grants, approvals, audit rows,
the kill switch and console settings. It must never contain:

* RFQ, supplier, quotation, customer or email data (those are on the engineer's server);
* attachment bytes;
* backup archives, or a copy of the engineer's `rfq.sqlite3`;
* the engineer's service credential in reverse — the bridge holds the secret, D1 only stores a
  settings rows and client records.

The backup panels in the console are **proxies**: they ask the engineer's bridge to build,
verify or link an archive and they store the job's metadata and the audit entry. The bytes stay
where they were created, and the download link is single-use and short-lived.

## 8. Rotating and revoking

| Action | How | Effect |
|---|---|---|
| New client credential | console → Clients → create | a new `jti`; the previous token for that client stops working |
| Revoke one token | console → revoke, or `POST /v1/revoke` with `OWNER_TOKEN` | immediate; the bridge verifies per request |
| Revoke a token family | console → revoke family | the whole refresh lineage is refused |
| Arm the kill switch | console → kill switch | every client operation answers `503 kill_switch_active`; the console and owner sign-in stay reachable |
| Rotate `SIGNING_KEY` | `wrangler secret put SIGNING_KEY`, then re-issue client tokens | every existing token is invalid |

## 9. Rolling back

D1 keeps a point-in-time backup for 30 days (Time Travel). To inspect or restore:

```bash
npx wrangler d1 time-travel info rfq-owner-gateway
npx wrangler d1 time-travel restore rfq-owner-gateway --timestamp=<unix seconds>
```

To roll back the Worker only: `npx wrangler rollback` (redeploys the previous version of the
script). The database is not touched by a Worker rollback.

## 10. Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `could not find database matching 'REPLACE_WITH_D1_ID'` | `wrangler.toml` still has the placeholder | §2 — put the real uuid in |
| `no such table: clients` | `schema.sql` was never applied to this database | §3 |
| `invalid client token` for every client after an upgrade | `0001_token_jti.sql` was skipped, so every row has a NULL `jti` | apply `0001`, then rotate the clients that must keep working |
| `503 owner_service_unconfigured` from a console panel | `OWNER_SERVICE_KEY` is missing on the **bridge**, not on the Worker | add it to `env/bridge.env` and restart the bridge |
| console panel answers `bridge_unreachable` | `BRIDGE_ORIGIN` (or `settings.bridge_origin`) is wrong, or the bridge refuses non-loopback origins | check the bridge's `UI_ORIGIN` and the stored origin |
| `dry-run` prints a binding you did not expect | you are in the wrong directory or the wrong account | `npx wrangler whoami`, and run from the package root |
