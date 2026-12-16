# RFQ Owner Gateway — RC.2 package

This archive is the owner's control plane: one Cloudflare Worker, one D1 database, one console
page. It is deployed to **the owner's own Cloudflare account**, never to the engineer's server.

## What is in the box

```text
worker.js            ESM Worker: /v1/verify, /v1/authorize, /v1/grants, console routes,
                     kill switch, audit, recovery, OAuth grants
console-api.js       RC.2 owner console server side: origin/SSRF rules, the owner-service bridge
                     client, the backup proxy, server registry, configuration history
owner-console.js     the self-contained console page (STYLE + inline SCRIPT + CSP)
operation-policy.js  the policy table the Worker and the console share
schema.sql           D1 tables: settings, clients, authorizations, revoked_tokens,
                     revoked_families, oauth_grants, oauth_redirects, audit, admin_sessions,
                     owner_login, recovery, rate_limits, approvals
migrations/          the versioned D1 changes (0001_token_jti, 0002_token_jti_backfill)
wrangler.toml        binding, vars, and REPLACE_WITH_D1_ID — no secret value anywhere
package.json         the dev dependency (wrangler) used for `dev` and `deploy`
README.md            the gateway as it is tested in the repository
DEPLOYMENT.md        the deployment runbook: login, d1 create, migrations, secrets, deploy
manifest.json        every file, its size and its SHA-256, plus the source commit
SHA256SUMS-owner.txt the same digests in `sha256sum -c` form
VERSION.json         package name, release, version, source commit
```

## What is *not* in the box, on purpose

* **No operational data.** D1 holds clients, scopes, grants, audit rows, approvals and the kill
  switch. It holds **no RFQ, supplier, quotation, customer, email or attachment data, and no
  backup archives**. Every byte of commercial data stays on the engineer's server and leaves it
  only through a single-use link the owner's local tool redeems. Nothing here can reconstruct a
  record.
* **No credentials.** No `.dev.vars`, no real D1 id, no `OWNER_TOKEN`, no `SIGNING_KEY`, no
  `VERIFY_SECRET`, no `OWNER_SERVICE_KEY`. All four are `wrangler secret put` values the owner
  types at their own terminal; `wrangler.toml` carries `database_id = "REPLACE_WITH_D1_ID"`.
* **No `node_modules`.** `wrangler` is the only dev dependency and is installed from the lockfile
  on the owner's machine.
* **No engineer material.** The bridge, its schema and its installer belong to the other package.

## Install order

1. `DEPLOYMENT.md` §1–§3 — create the D1 database, apply `schema.sql` and the migrations.
2. `DEPLOYMENT.md` §4 — put the four secrets.
3. `DEPLOYMENT.md` §5 — `wrangler deploy`, then record the Worker URL.
4. `DEPLOYMENT.md` §6 — hand the *service* credential and the Worker URL to the engineer side;
   the engineer receives nothing else.

The console opens on the Worker's own origin and authenticates with `OWNER_TOKEN`. There is no
build step: every `.js` file is ESM and is served or bundled by Wrangler as-is.

## Reference: local development only

`wrangler dev` reads a `.dev.vars` file from this directory. This package deliberately does not
ship one — create it locally, keep it out of version control, and never copy it into an archive:

```text
# .dev.vars  — local development only, never packaged
OWNER_TOKEN=<long random value>
SIGNING_KEY=<long random value>
VERIFY_SECRET=<the value the engineer's bridge also holds>
OWNER_SERVICE_KEY=<24+ random characters>
BRIDGE_ORIGIN=http://127.0.0.1:8798
ALLOW_DEVELOPMENT_ORIGINS=1
```
