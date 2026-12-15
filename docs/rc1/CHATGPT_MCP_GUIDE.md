# RC.1 — Connecting ChatGPT directly to the engineer MCP endpoint

## Status: NOT CONNECTED. LIVE OAUTH WAS **NOT** VERIFIED HERE.

No ChatGPT account, workspace, or public hostname was supplied for RC.1, and this repository holds
no ChatGPT configuration. **No live OAuth exchange was performed against any ChatGPT account — not
against this build, not against any earlier one.** Everything below describes *how the owner would
connect* and *what must be true first*; it is not evidence that a connection exists.

What *is* proven, locally, without a network:

- `POST /mcp` (Streamable HTTP) with a bearer credential and per-tool scopes
  (`ai_bridge/server.py`), including the `401 Client credential required` challenge.
- The full OAuth 2.1 code flow against the bridge + a real local `workerd` + D1: discovery metadata,
  dynamic registration, consent at the Worker origin, PKCE S256, single-use codes, refresh rotation
  with reuse detection, family revocation (`ai_bridge/test_owner_gateway.py`,
  `ai_bridge/test_oauth.py`, `owner-gateway/worker.runtime.test.mjs`).
- That both `/.well-known` documents are built from the configured public origin and advertise
  `<issuer>/mcp` as the resource (`ai_bridge/oauth.py`, `docs/security/PRODUCTION_PROXY.md`).

What is **not** proven: that OpenAI's client can reach the host, accept the metadata, complete the
consent redirect, or call a tool. Those are the parts that need the owner's account and a public
host, and neither exists yet.

`docs/CHATGPT_CONNECTION_GUIDE.md` remains the v19 description of the server-side surface and its
own "NOT CONNECTED" status.

---

## 1. What "direct" means

```
ChatGPT (owner's account)
        │  HTTPS, MCP Streamable HTTP, OAuth access token (or bearer)
        ▼
https://<DESK_ORIGIN>/mcp          ← engineer-hosted bridge, behind the reverse proxy
        │  POST /v1/authorize (x-service-key, every call)
        ▼
https://<WORKER_HOST>/v1/...       ← owner-operated Cloudflare Worker + D1
```

No Hermes, no local bridge, no laptop tunnel in the middle. Every tool call is a decision made by the
owner's Worker for that exact credential, operation and platform.

---

## 2. Preconditions (all must be true)

| # | Precondition | Evidence it is true |
|---|---|---|
| 1 | Public HTTPS origin for the app, certificate valid for the exact host | `curl -sI https://<DESK_ORIGIN>/api/ai/status` returns `200` and `cache-control: no-store` |
| 2 | `/mcp` reachable and challenging unauthenticated callers | `POST https://<DESK_ORIGIN>/mcp` ⇒ `401 Client credential required` |
| 3 | Bridge in authoritative mode with a real public origin | `/api/ai/status` ⇒ `authorization.mode:"authoritative"`, `cache:"none"`, `endpoint:"https://<DESK_ORIGIN>/mcp"` |
| 4 | Discovery is served **through the proxy** and on the public origin | `GET https://<DESK_ORIGIN>/.well-known/oauth-protected-resource` ⇒ JSON with `resource: https://<DESK_ORIGIN>/mcp`; `…/oauth-authorization-server` ⇒ JSON with `issuer: https://<DESK_ORIGIN>` |
| 5 | Worker healthy, schema migrated | `<WORKER_HOST>/health` 200; `/v1/verify` with a junk token ⇒ `401 invalid_token` (not `503 schema_migration_required`) |
| 6 | A client exists at the Worker, enabled, with a platform grant | `GET /v1/clients` shows it; `last_used` advances when it is used |
| 7 | The owner has approved `/mcp` exposure for RC.1 | `docs/security/PRODUCTION_PROXY.md`, "Checklist before exposing", item 4 |
| 8 | The owner's ChatGPT workspace permits a custom connector / MCP server | **owner must confirm on the account** — §3 |

If any of 1–7 is false, the attempt fails in a way that looks like a ChatGPT problem. Fix the server
side first.

---

## 3. What the owner must confirm **on their own account** (not in this repository)

These are account-level facts that no document can establish for you. Confirm them in the ChatGPT
workspace **before** creating a connector, and write the answers into the sign-off (runbook §13).

- [ ] The owner's plan/workspace supports **custom connectors / MCP servers** at all. Eligibility is
      plan-dependent and is not granted by this repository (`docs/CHATGPT_CONNECTION_GUIDE.md`).
- [ ] A workspace **admin** has enabled the developer/custom-connector capability, if the workspace
      requires it. Record who enabled it and when.
- [ ] The owner's account itself may create a connector (a plain member account may not).
- [ ] The workspace does not block `<DESK_ORIGIN>` by domain policy, and OpenAI's egress can reach it
      (it must be a public host; a loopback or private host can never work).
- [ ] The workspace's data-retention / connector policy is acceptable for the RFQ content this
      connector can read.
- [ ] The **redirect URI** the workspace will register (if it uses OAuth) is a public HTTPS URI on a
      domain the owner controls — the bridge exact-matches redirect URIs against what was registered
      for that client, so this value must be known before registration.
- [ ] Who administers the workspace if the connector has to be removed in a hurry.

**REQUIRED INPUT — do not guess:** the exact menu labels, and whether the connector UI takes an OAuth
server URL, a pasted bearer, or both, differ by plan and by rollout. Record the labels you actually
see. This guide deliberately does not invent UI paths.

---

## 4. Authentication: choose one, and know the state of each

### 4.1 OAuth (the designed path — implemented, configurable, not live-verified)

The flow the code implements:

1. ChatGPT performs discovery on the MCP resource origin
   (`GET /.well-known/oauth-protected-resource` → `resource: <issuer>/mcp`,
   `authorization_servers: [<issuer>]`).
2. It registers dynamically at `<issuer>/api/ai/oauth/register`; the Worker mirrors the row
   **inactive** and the response says `owner_activation_required: true`.
3. The owner enables the client and sets its platform grant at the Worker console.
4. The owner approves consent at `<WORKER_HOST>/owner/consent` — never on the bridge. The Worker
   redirects back to `<BRIDGE_ORIGIN>/api/ai/oauth/consent-callback`.
5. The bridge exchanges the code at `<issuer>/api/ai/oauth/token` (PKCE S256, single-use code) and the
   Worker signs the access token for that exact client/row. Refresh rotates; replaying a rotated
   refresh token revokes the family.

Requirements that are configuration, not code:

- `RFQ_PUBLIC_ORIGIN=https://<DESK_ORIGIN>` on the bridge (runbook §9.1). Without it the issuer and
  the audience are `127.0.0.1` and the client will reject the metadata.
- The proxy must forward **both** `/.well-known/` paths to the bridge (§2 precondition 4).
- The Worker var `BRIDGE_ORIGIN` must be exactly `https://<DESK_ORIGIN>`; empty ⇒
  `503 bridge_not_configured` at consent.

**This is the path that was never exercised against a real ChatGPT account.** Nothing in this
repository proves that OpenAI's client accepts this metadata; only that the server side answers as
described.

### 4.2 Bearer credential (if the owner's connector supports it)

The bridge accepts `Authorization: Bearer <token>` on `/mcp`, and the Worker can issue a `chatgpt`-kind
client token directly (`POST /v1/clients`). Two caveats:

1. A static bearer in a third-party connector is a long-lived secret in someone else's workspace.
   Issue the narrowest possible client (scopes, platform grant, `expires_in_hours`) and rotate it.
2. Whether the connector UI accepts a pasted bearer instead of OAuth is an **account fact** — confirm
   it, do not assume it.

---

## 5. Owner-run connection procedure

### 5.1 Server side (owner, at the Worker)

```bash
# Create a dedicated client. Nothing broader than read is needed to prove a connection.
curl -s -X POST -H "authorization: Bearer $OWNER_TOKEN" -H 'content-type: application/json' \
  -d '{"name":"chatgpt-rc1","kind":"chatgpt","scopes":["mcp.access","rfq.read"],
       "platform_mode":"selected","platforms":["<PLATFORM_ID>"],"expires_in_hours":24}' \
  <WORKER_HOST>/v1/clients
# → returns {"id":"cli_…","token":"…"} — the token is shown ONCE
```

Do **not** grant `rfq.approve`, `rfq.publish`, `clients.admin` or `controls.admin`
(`docs/CHATGPT_CONNECTION_GUIDE.md`, "Recommended tool surface"). Set an expiry: a proof-of-connection
credential should die on its own.

For the OAuth path, register through the bridge instead and then enable the resulting client (§4.1
steps 2–3).

### 5.2 Connector side (owner, in ChatGPT)

1. Create a custom connector / MCP server pointing at `https://<DESK_ORIGIN>/mcp` — the **MCP**
   endpoint, not `/api/ai/*` and not the Worker origin.
2. Authenticate with the credential from §5.1, or let the connector run the OAuth flow from §4.1.
3. Enable only the read tools you intend: `get_dashboard_stats`, `list_rfqs`, `get_rfq`,
   `search_rfqs`, `get_published_links`. A write tool (`rfq_update_draft`) needs an explicit
   confirmation per call and should not be enabled for a first connection.
4. Save, then trigger one read (`list_rfqs` with a small limit).

### 5.3 Evidence that the connection is real

| Observation | Where | Meaning |
|---|---|---|
| A new row in the Worker audit: `verify`/`authorize` with `client = cli_…`, `ok = 1` | `GET <WORKER_HOST>/v1/audit` | a real request reached the gateway |
| `last_used` on the client advanced | `GET <WORKER_HOST>/v1/clients` | same, from the row's side |
| A tool result with RFQ data in ChatGPT | ChatGPT | end-to-end success |
| `403 gateway_denied: missing_scope` / `platform_access_denied` in the connector | connector UI | reached us, wrong grant — fix the client, not ChatGPT |
| `403 gateway_denied: superseded_token` / `revoked_or_disabled` | connector UI | reached us, dead credential — reissue at the Worker |
| No audit row at all | — | the request never arrived (DNS/TLS/proxy/path), not an auth problem |

Then:

5. Kill the credential after the proof: `POST /v1/clients/<ID>/revoke` (or, for an OAuth client,
   revoke at the Worker and leave the row as audit evidence).
6. Record: timestamp, client id, which tool returned data, screenshot of the connector settings with
   the token redacted.

**A connection is only "verified" when the audit row exists.** A saved connector with no audit row is
not a connection.

---

## 6. Troubleshooting map

| Symptom | Likely cause | Check |
|---|---|---|
| Connector says it cannot reach the server | DNS/TLS/hostname, or `/mcp` not proxied | `curl -X POST https://<DESK_ORIGIN>/mcp` ⇒ must be `401`, not 404/502/HTML |
| HTML returned instead of JSON | proxy routed `/mcp` or `/.well-known/` to the static UI | proxy location blocks |
| Discovery fails / issuer looks like `127.0.0.1` | `RFQ_PUBLIC_ORIGIN` unset, or `/.well-known/` not forwarded | `GET <DESK_ORIGIN>/.well-known/oauth-protected-resource`; bridge startup error names the variable |
| `403 Invalid Host` from the bridge | proxy rewrote `Host` to a name that is neither `127.0.0.1:<port>` nor the `RFQ_PUBLIC_ORIGIN` host | `proxy_set_header Host` |
| `401 invalid_token` | token mistyped, expired, or from another deployment's `SIGNING_KEY` | reissue; never paste tokens into chat |
| `401 superseded_token` (surfaced as `403 gateway_denied: superseded_token`) | client was rotated after the token was copied | use the newest token |
| `401 revoked_or_disabled` (`403 gateway_denied: …`) | client revoked/disabled/expired, or kill switch on | `/v1/clients`, `/v1/controls` |
| `403 missing_scope` | client lacks `rfq.read` or `mcp.access` | reissue with the intended scopes |
| `403 platform_access_denied` | grant is `none`, or the platform is not in the selected list | `…/platforms` |
| `503 kill_switch_active` | owner armed the switch | owner decision; no bypass |
| `503 gateway_unavailable` | bridge cannot reach the Worker | Worker `/health`, `OWNER_GATEWAY_URL` |
| `503 schema_migration_required` | Worker deployed before the migration | runbook §5 step 1 / §7 |
| `503 bridge_not_configured` at consent | Worker var `BRIDGE_ORIGIN` empty or not exactly `https://<DESK_ORIGIN>` | Worker vars |
| Tools appear but every call is empty | grant is too narrow (platform), or no RFQ data exists | compare with the owner UI |

Note the indirection: the Worker's `401` never reaches the model verbatim. In authoritative mode the
bridge maps `401`/`403`/`422` from `/v1/authorize` to `403 gateway_denied: <error>` (see
`docs/rc1/PRODUCTION_VERIFICATION_MATRIX.md` §B.0). Diagnose with the Worker audit, not with the
status the tool result shows.

---

## 7. What is explicitly not claimed

- ChatGPT has **not** been connected to this build, in any environment.
- **Live OAuth was not verified here.** The server side is implemented and locally tested; the
  external client side is untested.
- The bearer path's availability on the owner's plan is unconfirmed (§4.2).
- No tool-result fidelity, streaming, or attachment behaviour has been observed from ChatGPT.
- The `enable_chatgpt` control is stored and audited at the Worker but is not enforced there; the way
  to stop a ChatGPT client is to revoke or disable it, or arm `kill_switch` (runbook §14).

When a live connection is eventually made, replace this section with the date, the evidence from
§5.3, and the exact account/plan — or leave the "not verified" statement in place.

---

## 8. REQUIRED INPUT summary

1. `<DESK_ORIGIN>` and `<WORKER_HOST>` (real values; none exist in this repo).
2. Owner's ChatGPT plan/workspace capabilities, and who can enable them (§3).
3. The redirect URI the workspace will use for OAuth, if it uses OAuth at all.
4. Whether the connector UI accepts a bearer credential (§4.2).
5. `<PLATFORM_ID>` the ChatGPT client is allowed to read.
6. Named owner-side person who will revoke the client after the proof.
