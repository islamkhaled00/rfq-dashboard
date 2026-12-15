# RC.1 — Credential handoff (owner → engineer)

Purpose: move the **one** secret the engineer needs, and nothing else, without creating a second copy
of the owner's authority. This procedure exists because the architecture splits control: the owner
runs the Worker + D1 (auth, clients, grants, approvals, kill switch), the engineer runs the
application (bridge + frontend).

Status: preparation only. No secret appears in this repository; every value below is a placeholder.
Sources: `owner-gateway/README.md`, `ai_bridge/owngateway.py`, `docs/security/PRODUCTION_PROXY.md`
(bridge checklist), `docs/DEPLOYMENT_GUIDE.md` (independence limits), `REMAINING_TASKS.md`.

---

## 1. Roles, in one line each

- **Owner** holds the Owner Master credential, the token-signing key, Cloudflare account access, the
  owner-console session, and recovery codes. Never delegates any of them.
- **Engineer** holds the service credential only: enough to ask "may this call proceed?" and to count
  a rate-limit bucket, and nothing more.

---

## 2. Classification

### 2.1 May travel to the engineer — exactly one item

| Item | Name | Where it lands | What it can do | What it cannot do |
|---|---|---|---|---|
| Service credential | Worker secret `VERIFY_SECRET` → bridge env `OWNER_GATEWAY_VERIFY_SECRET` | bridge process environment only | `POST /v1/authorize`, `/v1/ratelimit`, `/v1/approvals/*`, `/v1/oauth/*` requests | read RFQ data; list/create/revoke clients; read or change controls; read the audit; log in as owner |

It is a constant-time string comparison (`serviceKeyOk`), deliberately distinct from
`OWNER_TOKEN` and `SIGNING_KEY`. The Worker refuses it outright if it equals the owner token. The
bridge refuses to start if it is missing in production or equal to the owner token.

Consequence of a leak: an attacker holding it still needs a valid client token to obtain a decision;
it cannot mint one, cannot administer, and cannot see the audit. The realistic damage is decision
noise, rate-limit interference, and approval availability — serious, not catastrophic. Rotate anyway
(§7).

### 2.2 Never travels

| Item | Why |
|---|---|
| `OWNER_TOKEN` (Owner Master) | full control: clients, controls, kill switch, audit, recovery. `README.md`: "The Owner Master credential must never be issued to an external client" |
| `SIGNING_KEY` | forges any client token and any console CSRF; rotating it invalidates every token |
| Cloudflare account credentials, API tokens, `wrangler login` state, dashboard session | can read and rewrite D1, deploy code, read secrets |
| Owner-console session cookie / CSRF token | 15-minute owner authority; equivalent to the master credential while live |
| Owner recovery code (`rec_…`) | clears the kill switch and re-enables gateway/MCP |
| Any client token belonging to another integration | that integration's authority, not the engineer's |
| D1 exports, bookmarks, console screenshots containing tokens | full credential state, including `token_jti` and hashes |

If the engineer asks for any of these "just to debug", the answer is no. Debug with `/api/ai/status`,
`/mcp` response codes, and the owner-run checks in `docs/rc1/PRODUCTION_VERIFICATION_MATRIX.md`. If a
problem genuinely cannot be diagnosed without owner-side data, the owner runs the command and reports
the *shape* of the answer (counts, modes, booleans), never the values.

### 2.3 Conditional — decide explicitly, default no

| Item | Condition |
|---|---|
| A dedicated `engineer`-kind client token for the bridge's own platform connector | only if the connector genuinely needs to call MCP; issue it at the Worker, scope it narrowly, store it like a secret, revoke when the integration ends |
| Read access to the audit tail | owner pastes filtered rows (ids, actions, `ok`) when needed; no standing access |
| Staging credentials | separate Worker/D1/client; never a copy of production |

---

## 3. Generation (owner only)

Generate on the owner's machine, never on a shared host, never in a shell that records history.

```bash
# 32 bytes of entropy, URL-safe; do not reuse any other value
python3 -c 'import secrets; print(secrets.token_urlsafe(32))'
# or
openssl rand -base64 48
```

Rules:

- One value per purpose. Do not derive it from `OWNER_TOKEN`, a password, or a project name.
- Do not use a value that has ever appeared in git, chat, a ticket, a screenshot, or a log.
- Write it directly into the delivery channel from §4; do not echo it to the terminal scrollback.

Set it on the Worker:

```bash
cd owner-gateway
npx wrangler secret put VERIFY_SECRET      # paste at the prompt; stdin, not an argument
```

`wrangler secret put` reads from the prompt/stdin. Do **not** pass the value as a command-line
argument — it lands in shell history and in the process list.

Confirm the name exists (never the value):

```bash
npx wrangler secret list          # run in owner-gateway/ so the config name is used; names only
```

---

## 4. Delivery channels

Ranked. Use the highest available; never below the line.

1. **In person, entered directly** into the bridge's environment file by the owner (or typed by the
   engineer while the owner watches and then destroyed). Best: the secret never leaves the room.
2. **A password-manager share** with a one-time link, an expiry (≤24 h), and view-limit 1.
3. **A sealed, numbered envelope** handed over, opened on camera, destroyed after entry.

Never: email (any folder), chat/DM (any product), issue tracker, pull request, commit, wiki, shared
document, screenshot, screen recording, voice note, or a "temporary" plaintext file on a shared
drive.

If the only available channel is one of the forbidden ones, **do not hand over the secret**. Instead
have the owner run the deployment steps that need it (`docs/migration/OWNER_MIGRATION_RUNBOOK.md` §9
is the only place it is needed) and accept that the owner, not the engineer, edits the environment.

---

## 5. Receipt and storage (engineer side)

```bash
# EnvironmentFile for the bridge service; owner of the file: root or the service user; mode 0600
sudo install -m 0600 -o root -g root /dev/null /etc/rfq/bridge.env
sudoedit /etc/rfq/bridge.env
```

```
# /etc/rfq/bridge.env — never committed, never copied into the repo
APP_ENV=production
RFQ_PUBLIC_ORIGIN=https://<DESK_ORIGIN>
OWNER_GATEWAY_URL=https://<WORKER_HOST>
OWNER_GATEWAY_VERIFY_SECRET=<service secret>
OWNER_GATEWAY_REQUIRED=1
RATE_LIMIT_BACKEND=worker
RFQ_COOKIE_SECURE=1
RFQ_ALLOW_HTTPS_ORIGIN=1
```

Every variable here is real and read from the process environment (`ai_bridge/oauth.py`,
`ai_bridge/owngateway.py`, `ai_bridge/authz.py`, `ai_bridge/server.py`, `ai_bridge/authn.py`). The
public origin is **configuration, not a header**: without `RFQ_PUBLIC_ORIGIN` a production process
refuses to start, and with it the issuer, both `/.well-known` documents, the advertised endpoints and
the token audience all match `<DESK_ORIGIN>` (runbook §9.1).

systemd reference:

```ini
[Service]
User=rfq
EnvironmentFile=/etc/rfq/bridge.env
ExecStart=/usr/bin/python3 -m ai_bridge --port 8798 --ui-origin https://<DESK_ORIGIN> --data-dir <DATA_DIR>
```

Storage rules:

- Not in the repository, not in a `.env` inside it, not in a Dockerfile, not in a build artefact.
- Not in the process command line (visible in `ps`); the EnvironmentFile exists for that reason.
- Not in shell profiles, not in `~/.bash_history`, not in a CI variable that runs on forks.
- The engineer's password manager may hold it under a `production/service` entry with a rotation date;
  the value in the environment is the operational copy.
- Only the engineer and the owner know it exists.

Restart and prove it works:

```bash
sudo systemctl restart rfq-bridge
curl -s https://<DESK_ORIGIN>/api/ai/status | grep -o '"authorization":{[^}]*}'
# expect mode "authoritative", url_configured true, secret_configured true, cache "none"
```

Then run one authorised call (a matrix case C1) and one denied call (a rotated token, case B8). A 200
alone does not prove the secret is right — a wrong secret also yields `401
service_authentication_required`/`503 gateway_unavailable`, so check both directions.

---

## 6. Handoff record (copy per transfer)

```
RC.1 service credential handoff — <DATE> <UTC>
Secret name:         VERIFY_SECRET (Worker) → OWNER_GATEWAY_VERIFY_SECRET (bridge)
Generated by:        <OWNER NAME> on <HOST> at <UTC>
Entropy source:      python secrets.token_urlsafe(32) | openssl rand -base64 48
Set on Worker:       <UTC>, confirmed via `wrangler secret list` (name only)
Delivered via:       in person | password-manager share (<PRODUCT>, expiry <UTC>, view-limit 1)
Received by:         <ENGINEER NAME>, <UTC>
Stored in:           <PATH>/bridge.env mode 0600, owner <USER>:<GROUP>
Verified:            /api/ai/status mode=authoritative; C1 allow; B8 deny
Previous secret rotated at: <UTC or "first issue">
Next rotation due:   <UTC>
Destroyed intermediate copies: yes/no (<what>)
```

---

## 7. Rotation

Triggers: scheduled (recommend every 90 days), engineer departure, suspected exposure, any restore of
an older D1 snapshot that may have reverted the secret's audit trail, or a Worker redeploy under a
different name (which loses all secrets — see the runbook §14).

Procedure, in order:

1. Announce a short fail-closed window (the value is single; there is no overlap).
2. Owner: `npx wrangler secret put VERIFY_SECRET` with the new value.
3. Immediately: every bridge call fails closed (`503 gateway_unavailable` / `401
   service_authentication_required`) — expected, not an incident.
4. Engineer: update `/etc/rfq/bridge.env`, restart, run the two-direction check from §5.
5. Record the rotation date (never the value).

Do not "test" the new secret by leaving the old one active somewhere; there is no dual-accept mode.

---

## 8. Exposure playbook

If the service credential may have leaked (pasted in the wrong window, logged, committed, sent to the
wrong person):

1. **Rotate first, investigate second** (§7). The old value stops working the moment the Worker
   secret changes.
2. Arm the kill switch if there is any sign of active misuse:
   `POST /v1/controls {"key":"kill_switch","value":true}`.
3. Read the audit for `service`-actor rows around the exposure window (`GET /v1/audit`): service-key
   failures, unusual `/v1/ratelimit` keys, `/v1/approvals/*` activity.
4. Check whether the leak also included anything from §2.2. If `SIGNING_KEY` or `OWNER_TOKEN` was in
   the same place, treat it as a full compromise: rotate `SIGNING_KEY` (invalidates all client and
   OAuth tokens; admin session cookies survive, so clear `admin_sessions` explicitly), then
   `OWNER_TOKEN`, then reissue clients per the runbook §11.
5. If a D1 restore is involved, follow the reconciliation in the runbook §8d — a restore can bring
   back a credential generation that the rotation was meant to kill.

What the service credential cannot do, and therefore what you do **not** need to assume: it cannot
list clients, read controls, read the audit, read RFQ data, or log in as the owner.

---

## 9. Offboarding

- Rotate `VERIFY_SECRET` and confirm the old value is refused.
- Revoke every client the engineer's host was using (`POST /v1/clients/<ID>/revoke`).
- Remove the engineer's access to the hosting server and to the deployment tooling.
- Confirm the bridge environment no longer contains a value only the departed engineer knew.
- Record it in the handoff log with a date; no ceremony, no secrets in the note.

Remember the honest limit in `docs/DEPLOYMENT_GUIDE.md`: an engineer with root on the host can read
the database and the process environment. Offboarding means removing **server** access, not just
rotating a string.

---

## 10. REQUIRED INPUT

1. `<WORKER_HOST>`, `<DESK_ORIGIN>`, `<DATA_DIR>` — real values, none in this repository.
2. Named owner and named engineer for the record in §6.
3. Delivery method from §4 (and its expiry), agreed before generation.
4. Rotation interval the owner wants (default recommendation: 90 days).
5. Whether any `engineer`-kind client token is needed at all (default: no).
