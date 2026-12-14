# RC.1 — Connecting ChatGPT directly to the engineer MCP endpoint

## Status: NOT CONNECTED, NOT VERIFIED LIVE

No ChatGPT account, workspace, or public hostname was supplied for RC.1, and this repository holds
no ChatGPT configuration. The statements below describe **how the owner would connect** and **what
must be true first**. Nothing here is a claim that a connection exists or has ever succeeded.

This replaces nothing: `docs/CHATGPT_CONNECTION_GUIDE.md` remains the v19 description of the server
side (OAuth implemented and tested **locally** against real `workerd` + D1) and its own
"NOT CONNECTED" status. This document adds the RC.1 owner-run path and the blockers that must be
closed before a live attempt is worth scheduling.

Verified ground truth in this repo:

- `POST /mcp` (Streamable HTTP) with Bearer credentials and per-tool scopes — `ai_bridge/server.py`.
- Credential kind `chatgpt` exists at the Worker; tokens are short-lived and carry
  `clientId.exp.jti.fam.sig` — `owner-gateway/worker.js`, `owner-gateway/README.md`.
- OAuth discovery, PKCE S256, single-use codes, refresh rotation with reuse detection, consent at
  the Worker origin — implemented and exercised locally (`ai_bridge/test_owner_gateway.py`).
- A live end-to-end ChatGPT connection has **never** been performed (`docs/CHATGPT_CONNECTION_GUIDE.md`,
  "What is not verified").

---

## 1. What "direct" means

```
ChatGPT (owner's account)
        │  HTTPS, MCP Streamable HTTP, Bearer or OAuth access token
        ▼
https://<DESK_ORIGIN>/mcp          ← engineer-hosted bridge, behind the reverse proxy
        │  POST /v1/authorize (x-service-key, every call)
        ▼
https://<WORKER_HOST>/v1/...       ← owner-operated Cloudflare Worker + D1
```

No Hermes, no local bridge, no laptop tunnel in the middle. If the connection works, it works because
`<DESK_ORIGIN>` is publicly reachable and the owner's gateway authorises each call.

---

## 2. Preconditions (all must be true)

| # | Precondition | Evidence it is true |
|---|---|---|
| 1 | Public HTTPS origin for the app, certificate valid for the exact host | `curl -sI https://<DESK_ORIGIN>/api/ai/status` returns `200` and `cache-control: no-store` |
| 2 | `/mcp` reachable and challenging unauthenticated callers | `POST https://<DESK_ORIGIN>/mcp` ⇒ `401 Client credential required` |
| 3 | Bridge in authoritative mode | `/api/ai/status` ⇒ `authorization.mode:"authoritative"`, `cache:"none"` |
| 4 | Worker healthy, schema migrated | `<WORKER_HOST>/health` 200; `/v1/verify` with a junk token ⇒ `401 invalid_token` (not `503 schema_migration_required`) |
| 5 | A `chatgpt` client exists at the Worker, enabled, with a platform grant | `GET /v1/clients` shows it; `last_used` advances when it is used |
| 6 | The owner has approved `/mcp` exposure for RC.1 | `docs/security/PRODUCTION_PROXY.md`, "Checklist before exposing", item 4 |
| 7 | The owner's ChatGPT workspace permits a custom connector | **owner must confirm on the account** — §3 |

If any of 1–6 is false, the connector attempt fails in a way that looks like a ChatGPT problem. Fix
the server side first.

---

## 3. What must be confirmed **on the owner's account** (not in this repository)

These are account-level facts that no document can establish for you. Confirm them in the ChatGPT
workspace **before** creating a connector, and write the answers into the sign-off.

- [ ] The owner's plan/workspace supports **custom connectors / MCP servers** at all. Eligibility is
      plan-dependent and is not granted by this repository
      (`docs/CHATGPT_CONNECTION_GUIDE.md`).
- [ ] A workspace admin has enabled the developer/custom-connector capability if the workspace
      requires it. Record **who** enabled it and when.
- [ ] The owner's account has permission to create a connector (a member account may not).
- [ ] The workspace does not block `<DESK_ORIGIN>` by domain policy, and outbound access to it is
      allowed from OpenAI's side (it is a public host; a private or loopback host can never work).
- [ ] The workspace's data-retention / connector policy is acceptable for RFQ content that this
      connector can read.
- [ ] Who administers the workspace if the connector must be removed in a hurry.

**REQUIRED INPUT — do not guess:** the exact menu labels and the OAuth-vs-bearer choice differ by
plan and by rollout. Record the labels you actually see. This guide deliberately does not invent UI
paths.

---

## 4. Authentication: choose one, and know the state of each

### 4.1 OAuth (designed path — currently blocked for a public connector)

The designed flow:

1. ChatGPT performs discovery on the MCP resource origin.
2. It registers dynamically; the Worker creates the client **inactive**.
3. The owner enables the client and sets its platform grant at the Worker console.
4. The owner approves consent at `<WORKER_HOST>/owner/consent` (never on the bridge).
5. The bridge issues a token through the Worker for that exact client/row; refresh rotates, reuse
   revokes the family.

**Blocker, verified in code:** the bridge's OAuth metadata is built from
`issuer = f'http://127.0.0.1:{port}'` (`ai_bridge/server.py`), published by
`ai_bridge/oauth.py::authorization_server_metadata` and `protected_resource_metadata`. A public client
discovering `https://<DESK_ORIGIN>/mcp` will receive a loopback issuer, authorization endpoint, token
endpoint and resource URL that do not match the origin it is talking to. There is no environment
variable to override it in this build.

Consequences:

- Do **not** schedule a live OAuth attempt and describe it as "should work". It cannot complete
  discovery until the issuer is configurable.
- `REQUIRED INPUT`: owner + engineer decide whether RC.1 adds a public-issuer option. If yes, the
  proxy must also forward `/.well-known/oauth-authorization-server` and
  `/.well-known/oauth-protected-resource` to the bridge (they are absent from the proxy example in
  `docs/security/PRODUCTION_PROXY.md`).
- If the decision is "not in RC.1", ChatGPT uses §4.2 or waits.

### 4.2 Bearer credential (if the owner's connector supports it)

The bridge accepts `Authorization: Bearer <token>` on `/mcp`; the Worker can issue a `chatgpt`-kind
client token directly (`POST /v1/clients`). Two caveats:

1. A static bearer in a third-party connector is a long-lived secret in someone else's workspace.
   Issue the narrowest possible client (scopes, platform grant, expiry) and rotate it.
2. Whether your plan's connector UI accepts a pasted bearer instead of OAuth is an account fact —
   **confirm it, do not assume it**. If the UI only offers OAuth, this path is unavailable.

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

### 5.2 Connector side (owner, in ChatGPT)

1. Create a custom connector/MCP server pointing at `https://<DESK_ORIGIN>/mcp`.
2. Authenticate with the credential from 5.1 (or run the OAuth flow if/when §4.1 is unblocked).
3. Enable only the read tools you intend: `get_dashboard`, `list_rfqs`, `get_rfq`, `search_rfqs`,
   `get_published_links`. A write tool (`rfq_update_draft`) requires explicit confirmation per call
   and should not be enabled for a first connection.
4. Save, then trigger one read (`list_rfqs` with a small limit).

### 5.3 Evidence that the connection is real

| Observation | Where | Meaning |
|---|---|---|
| A new row in the Worker audit: `verify`/`authorize` with `client = cli_…`, `ok = 1` | `GET <WORKER_HOST>/v1/audit` | a real request reached the gateway |
| `last_used` on the client advanced | `GET /v1/clients` | same, from the row's side |
| A tool result with RFQ data in ChatGPT | ChatGPT | end-to-end success |
| `401`/`403` in the connector with `revoked_or_disabled` or `missing_scope` | connector UI | reached us, wrong grant — fix the client, not ChatGPT |
| No audit row at all | — | the request never arrived (DNS/TLS/proxy/path), not an auth problem |

Then:

5. Kill the credential after the proof: `POST /v1/clients/<ID>/revoke`.
6. Record: timestamp, client id, which tool returned data, screenshot of the connector settings with
   the token redacted.

**A connection is only "verified" when step 3's evidence exists.** A saved connector with no audit row
is not a connection.

---

## 6. Troubleshooting map

| Symptom | Likely cause | Check |
|---|---|---|
| Connector says it cannot reach the server | DNS/TLS/hostname, or `/mcp` not proxied | `curl -X POST https://<DESK_ORIGIN>/mcp` ⇒ must be `401`, not 404/502/HTML |
| HTML returned instead of JSON | proxy routed `/mcp` to the static UI | proxy location block |
| `403 Invalid Host` from the bridge | proxy rewrote `Host` | set `proxy_set_header Host 127.0.0.1:8798` |
| Discovery fails with a loopback issuer | §4.1 blocker | not fixable by configuration in this build |
| `401 invalid_token` | token mistyped, expired, or from another deployment's `SIGNING_KEY` | reissue; never paste tokens into chat |
| `401 superseded_token` | client was rotated after the token was copied | use the newest token |
| `401 revoked_or_disabled` | client revoked/disabled, or kill switch on | `/v1/clients`, `/v1/controls` |
| `403 missing_scope` | client lacks `rfq.read` or `mcp.access` | reissue with the intended scopes |
| `403 platform_access_denied` | grant is `none`, or the platform is not in the selected list | `…/platforms` |
| `503 kill_switch_active` | owner armed the switch | owner decision; no bypass |
| `503 gateway_unavailable` | bridge cannot reach the Worker | Worker `/health`, `OWNER_GATEWAY_URL` |
| `503 schema_migration_required` | Worker deployed before the migration | `OWNER_DEPLOYMENT_RUNBOOK.md` §6.1/§9 |
| Tools appear but every call is empty | grant is too narrow (platform), or no RFQ data exists | compare with the owner UI |

---

## 7. What is explicitly not claimed

- ChatGPT has **not** been connected to this build, in any environment.
- The OAuth path cannot complete public discovery until the issuer stops being `127.0.0.1`
  (§4.1), regardless of what any local test proves.
- The bearer path's availability on the owner's plan is unconfirmed (§4.2).
- No tool-result fidelity, streaming, or attachment behaviour has been observed from ChatGPT.
- The `enable_chatgpt` control is stored and audited at the Worker but is not enforced there; the way
  to stop a ChatGPT client is to revoke or disable it, or arm `kill_switch`
  (`docs/rc1/OWNER_DEPLOYMENT_RUNBOOK.md` §8.2).

When a live connection is eventually made, update this section with the date, the evidence from §5.3,
and the exact account/plan — or leave the "not verified" statement in place.

---

## 8. REQUIRED INPUT summary

1. `<DESK_ORIGIN>` and `<WORKER_HOST>` (real values; none exist in this repo).
2. Owner's ChatGPT plan/workspace capabilities, and who can enable them (§3).
3. Decision on §4.1 (public issuer code change in RC.1, or OAuth out of scope).
4. Whether the connector UI accepts a bearer credential (§4.2).
5. `<PLATFORM_ID>` the ChatGPT client is allowed to read.
6. Named owner-side person who will revoke the client after the proof.
