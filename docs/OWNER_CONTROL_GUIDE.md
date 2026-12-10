# OWNER_CONTROL_GUIDE — v19

All controls live in the gateway and are enforced **server-side** before any tool runs.

## Controls (`POST /api/ai/controls {key, value}`)
`kill_switch`, `enable_crm`, `enable_gateway`, `enable_mcp`, `enable_publish`, `enable_create`,
`enable_edit`, `enable_delete`, `enable_email`, `enable_sync`, `enable_platforms`,
`enable_chatgpt`, `enable_hermes`.

Kill switch = new integration operations rejected with 503; stored data and public platform pages
are untouched. Existing owner session keeps working, so you can always turn it back off.

## Credentials (`/api/ai/clients`)
Create with a kind, scopes, platforms, expiry, per-client rate limit. Enable/disable, rotate,
revoke. The token is shown once; only its SHA-256 is stored. `GET /api/ai/usage` shows
requests/ok/failed per client; `GET /api/ai/audit` shows every call (allowed and denied).

## Recovery
`POST /api/ai/recovery` → single-use code valid 15 minutes (stored hashed).
`POST /api/ai/recovery?redeem=1 {code}` → clears the kill switch and re-enables gateway + MCP.
Keep the code offline; it is never written to logs or the UI history.

## Platforms (`/api/ai/platforms`)
Add name, id, site URL, HTTPS API base, auth method, capabilities. Only 443/8443, no loopback,
no private ranges, no embedded credentials (SSRF guard). `test` returns `tested:false` until a
connector exists — the UI must not show that as “connected”.

## What stays manual in v19
No admin screens were built in this wave (section 11 was excluded at your request). Use the endpoints
above, or wait for the UI you will attach.
