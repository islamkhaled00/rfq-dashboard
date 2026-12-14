# Integration boundary — what crosses between the two halves

RFQ Desk is two independent systems. This package is one of them. Getting the boundary wrong
is the most expensive mistake available here, so it is written down explicitly.

```
   ENGINEER MACHINE (this package)                 OWNER (Cloudflare account)
   ┌──────────────────────────────┐                ┌──────────────────────────────┐
   │ UI  app/frontend/dist        │                │ Worker + D1 gateway          │
   │ bridge  app/backend/ai_bridge│  HTTPS, one    │ /v1/verify  /v1/authorize    │
   │ store  <data-dir>/rfq.sqlite3│  call per      │ credentials, scopes,         │
   │ attachments  blobs/          │  protected op  │ kill switch, audit, recovery │
   └──────────────┬───────────────┘ ──────────────▶└──────────────────────────────┘
                  │ connector calls (HTTPS 443/8443)
                  ▼
          platform connector (the integration you implement)
```

## 1. What the engineer receives

| Item | In this package | Notes |
|---|---|---|
| Bridge source (`app/backend/ai_bridge/`) | yes | runs it; owns the data directory |
| Frontend source + public assets | yes | builds `dist/` with pnpm |
| Contracts, tool registry, OpenAPI, scopes | yes, generated | cannot drift from the code |
| Contract acceptance test, mock connector | yes | clearly labelled non-production |
| Install/start/health/backup/restore scripts | yes | tested offline (§5 of `INSTALL.md`) |
| Bridge schema snapshot | yes (`db/schema.sql`) | 27 tables, generated |
| Deployment: systemd, nginx, env template | yes | placeholders only |

## 2. What the engineer never receives, and must never ask for

| Secret | Why not |
|---|---|
| `OWNER_TOKEN` (Owner Master credential) | administers the gateway: clients, controls, audit, recovery. A leaked master token defeats the whole control plane |
| `SIGNING_KEY` | signs every client credential. With it, anyone can mint a valid token for any client id |
| Owner gateway D1 database / its dumps | holds the authoritative control state, including the recovery material |
| `owner-gateway/migrations/*.sql`, `schema.sql`, `wrangler.toml` | owner-side deployment; the `token_jti` migration is exactly what retires a leaked credential |
| `.dev.vars` | local Worker secrets file |

The only credential that legitimately crosses the boundary is the **bridge service
credential** (`OWNER_GATEWAY_VERIFY_SECRET`), handed over out of band by the owner. It is
accepted only on `/v1/authorize` and the approval/rate-limit routes; it cannot read clients,
change controls or recover an owner account. The bridge itself refuses to start if it is set
to the same value as an `OWNER_TOKEN` in its environment.

The build enforces the rest: `tools/build-engineer-package.py` fails on any payload matching
an owner-token, signing-key, provider-key, JWT, private-key or long-random-secret rule, and a
forbidden path list keeps `.dev.vars`, `wrangler.toml`, databases, archives and private data
out of the archive.

## 3. The two gateway calls the bridge makes

The bridge holds **no authorisation cache**. Every protected operation costs one call, which
is what makes a revocation or a kill switch apply to the very next request.

`POST /v1/verify` — authenticate a client token for one scope:

```json
// request
{ "token": "<client bearer token>", "scope": "rfq.read" }
// 200
{ "ok": true, "client": { "id": "…", "kind": "engineer", "scopes": ["…"], "platforms": [] },
  "exp": 1790000000 }
// 401 revoked_or_disabled | invalid_token | superseded_token | unknown_credential_family
// 403 missing_scope     503 kill_switch_active
```

`POST /v1/authorize` — bind one decision to one operation:
`(client token, operation, scope, target platform, target record, audience, request id,
nonce, issue time)`. The response must echo every bound field, arrive within the freshness
window, and carry a request id the Worker has not used before (the Worker refuses replays).
The bridge sends the service credential in `x-service-key`; the Worker answers `401
service_authentication_required` without it.

Consequences for you as the engineer:

* the gateway being down is **not** an outage you can fix by caching — protected calls fail
  closed with `503 gateway_unavailable`, and that is correct;
* the kill switch yields `503 kill_switch_active` for ordinary operations while the gateway's
  own `/health` and owner recovery stay reachable on the owner origin;
* a rotated client token stops working on the next call, with no restart here.

## 4. What you implement: the connector

The connector is your code, on your host, speaking the platform API behind the contract in
`contracts/`. Requirements that are checked, not implied:

1. public HTTPS on 443 or 8443 (loopback, private ranges and metadata IPs are refused by the
   bridge before a request is made);
2. every call carries a bearer token you verify — unknown or expired means `401`;
3. unsupported capabilities answer `501`/`503 integration_unavailable`, never a fake success;
4. a `publish` response contains a real, public, stable `url` — or `202 pending`, never an
   invented one;
5. structured errors only (`{"error": "<code>", "detail": "..."}`), no stack traces;
6. attachments validated exactly as the bridge validates them (slots `0..2`, `ar|en`,
   SHA-256 recomputed, separators/`..`/control characters/reserved names refused);
7. `tests/test_connector_contract.py` passes **unmodified** against your service.

Run the mock first, to see the shapes:

```bash
python3 mock_connector/server.py --port 8899                 # dev only, prints a banner
MOCK_BASE=http://127.0.0.1:8899 python3 tests/test_connector_contract.py
```

## 5. Data ownership

| Data | Lives on | Backed up by |
|---|---|---|
| RFQs, suppliers, quotations, emails, attachments, audit | engineer machine | `scripts/backup.py` (see `docs/BACKUP-RESTORE.md`) |
| Client credentials, scopes, controls, gateway audit | owner's D1 | the owner |
| Platform credentials/tokens | engineer's `env/` on the connector host | the engineer, in a secret manager |

The gateway stores **no** commercial data. If the owner's gateway is lost, the records here
survive but no client can be authorised until credentials are reissued. If this machine is
lost, the owner reissues a service credential — and nothing about the commercial data
crosses back.

## 6. Honest limits (inherited, not introduced here)

* The engineer holds root on this host. Anyone with root can read the store or edit the code
  and bypass any remote check: the gateway governs integration permissions, not server
  administration.
* The store is not encrypted at rest; filesystem permissions and backups are the control.
* The connector's `source_label` in a submission is caller metadata, not proof of origin.
* Publishing is disconnected in RC.1 engineering builds (`publish_connected: false`): no
  platform is registered, no mail is sent, no public URL exists until a connector is
  implemented and authorised.

## 7. If something does not add up

If an instruction asks this machine to hold an owner token, a signing key, the D1 schema, or
to apply a gateway migration, it has crossed the boundary. Stop and take it back to the
owner: the correct answer is a rotated service credential, not a copy of the control plane.
