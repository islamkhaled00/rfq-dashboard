# Owner-controlled gateway (Cloudflare Worker)

Control plane only: credentials, scopes, activation, kill switch, audit.
No RFQ, customer, supplier or attachment data is stored here.

## Files
- `worker.js` — ESM Worker: `create/verify` client tokens (HMAC-SHA256), D1-backed clients,
  controls, audit, recovery. Exports `signToken`/`verifyToken` for tests.
- `schema.sql` — D1 tables (`settings`, `clients`, `audit`, `recovery`).
- `wrangler.toml` — binding + vars; secrets are **not** in the file.
- `worker.test.mjs` — `node --test` suite against an in-memory SQLite shim (4/4 passing).

## Local run
```bash
cd owner-gateway
node --test worker.test.mjs          # no Cloudflare account needed
npx wrangler d1 execute rfq-owner-gateway --local --file=./schema.sql
npx wrangler dev                      # local Worker with D1 binding
```
`wrangler dev` requires installing Wrangler (a dev dependency) — not installed in this repo.

## Deploy (needs the owner's Cloudflare account)
```bash
npx wrangler d1 create rfq-owner-gateway     # put the id in wrangler.toml
npx wrangler d1 execute rfq-owner-gateway --remote --file=./schema.sql
npx wrangler secret put OWNER_TOKEN
npx wrangler secret put SIGNING_KEY
npx wrangler deploy
```

## API notes

`GET /v1/clients` returns each row as `clientSummary()`: `scopes` and `platforms` are always
arrays, canonicalised, with no credential material. D1 stores both columns as TEXT, so the route
normalises at the boundary (`readList` / `readPlatforms`); a NULL, truncated or non-JSON value is
returned as `[]`, which is what stops a damaged row from being read as a grant. The same helpers
back `/v1/verify` and the OAuth transaction, and the owner console renders an empty grant rather
than failing.

- `GET /health`
- `POST /v1/clients` (owner) → returns the token **once**
- `GET /v1/clients`, `POST /v1/clients/{id}/revoke`, `POST /v1/clients/{id}/enable`
- `GET|POST /v1/controls` (`kill_switch`, `enable_gateway`, `enable_mcp`, `enable_chatgpt`, `enable_hermes`, `enable_platforms`)
- `POST /v1/verify` (engineer backend) → `{ok, client, exp}`; 503 when the kill switch is on
- `GET /v1/audit`, `POST /v1/recovery` (owner) → single-use code, `POST /v1/recover` (code only)

## Engineer backend contract
The engineer server calls `POST /v1/verify` with `{token, scope}` before **every** privileged
operation and **fails closed** if the gateway is unreachable. There is no decision cache: the
approved architecture requires a direct authoritative check per protected request, so a revocation
or kill switch applies to the very next call. Tokens are short-lived (`TOKEN_TTL_SECONDS`) and
carry `clientId.exp.jti.fam.sig`, which is what makes individual, family and client-wide
revocation immediate.

## Honest limits
- An engineer with root on the hosting server can bypass any remote check by editing code or the DB.
  This gateway controls integration permissions, not server administration.
- Deployment to the owner's account requires account authorization and was **not** performed.
