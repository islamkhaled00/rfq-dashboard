# RC.2-D completion — remote administration capability matrix

Audited at `rc2/admin` (base 25ee076). Every status code below was **measured**, not read off the
code: `owner-gateway/test_remote_admin_bridge.mjs` starts the real `ai_bridge` on loopback with a
throw-away data directory and a synthetic RFQ, then calls each route twice — once with a real owner
session (the bridge's own single-use bootstrap link) and once with the Owner Gateway's service
credential (`x-owner-service-key`). The console column is what the page in
`owner-gateway/owner-console.js` does today.

Two facts decide almost every row:

1. The bridge's **service-credential surface is nine routes and nothing else**
   (`ai_bridge/backup_api.py:66-76`): `GET /api/ai/platforms`, and `GET|POST /api/ai/backups`
   plus the six job actions. A service call on any other path is answered
   `404 not_found: no owner service route for <path>` by `ai_bridge/server.py:1765-1769` — it does
   **not** fall through to the owner session.
2. Every RFQ, supplier, quotation, email, approval, client, control and audit row on the bridge is
   **owner-session only** (`ai_bridge/server.py:1892-1894`: `if not owner(request): 401`).

So "the endpoint exists" is not the same as "the console can call it". A Worker that faked these
calls would be a button with nothing behind it, which is exactly what this unit refuses to ship.

Legend — console status:

| Status | Meaning |
|---|---|
| **IMPLEMENTED** | The page calls a route that exists and answers; proven in `test_console_modules.mjs` / the browser check. |
| **ENDPOINT EXISTS, NOT WIRED** | The route exists and answers, the page does not call it. |
| **BLOCKED AT THE BRIDGE** | The route exists but only under the bridge's owner session; the Owner Gateway has no service route for it, so a console control cannot honestly exist yet. |
| **MISSING** | No HTTP route and no bridge tool. Listed verbatim with what has to be added. |

---

## 1. The matrix

Status codes are `owner session / service credential` as measured on the real bridge.

| # | Operation | Endpoint | Method | Scope | Console status | Evidence |
|---|---|---|---|---|---|---|
| 1 | RFQ listing | `/api/ai/central/requests` — `ai_bridge/server.py:1910`, route `:2232`; store `ai_bridge/central.py:90` | GET | owner session (`rfq.read` as an MCP tool) | **WIRED, BLOCKED AT THE BRIDGE** — `GET /v1/owner/rfq` `owner-gateway/console-api.js:483-494` | owner `200` (1 row) / service `404 not_found: no owner service route for /api/ai/central/requests` |
| 2 | RFQ creation | `/api/ai/central/draft` — `ai_bridge/server.py:1913-1914`, route `:2235`; `central.save` `ai_bridge/central.py:110` | POST | owner session | **WIRED, BLOCKED AT THE BRIDGE** — `POST /v1/owner/rfq` `console-api.js:496-525` | owner `200` (revision 1) / service `404 … /api/ai/central/draft` |
| 3 | RFQ editing | same route, `revision>0` (revision-checked update; `central.save` `:116` `409 Revision conflict`) | POST | owner session | **WIRED, BLOCKED AT THE BRIDGE** (same route) | owner `200` (revision 2) / service `404` |
| 4 | RFQ deletion | tool `delete_rfq` `ai_bridge/server.py:577` (scope `rfq.delete`, `:81`) — **no HTTP route at all** | — | `rfq.delete` | **MISSING** — `DELETE /v1/owner/rfq/{id}` answers `501 bridge_endpoint_missing` (`console-api.js:527-540`) and the page disables the button | owner `404` / service `404` for `POST /api/ai/central/{id}/delete` and `DELETE /api/ai/central/{id}` |
| 5 | Advanced search and filtering | `GET /api/ai/central/requests` accepts **no** query parameters (`central.list()` `ai_bridge/central.py:90-91`) | GET | owner session | **WIRED (Worker-side)** — `filterRfqs()` `console-api.js:896-921`, answer says `filtered_by: "worker"` | owner `200` with `?q=Cement` returned **all** rows: the bridge ignored the filter |
| 6 | Rich-text editing | field of the draft record; validated by `central.validate_record` `ai_bridge/central.py:29-60` (`ContentCheck` refuses script/iframe/`on*`/`javascript:`) | POST (draft) | owner session | **WIRED** — `contenteditable` fields `#rfq-desc-en/.ar`, page sanitiser `cleanHtml()` `owner-console.js:777-791`, Worker refuses active HTML (`active_html_refused`) | `422 active_html_refused` from the Worker before the bridge is contacted (unit test) |
| 7 | Arabic and English content | `validate_record` requires exactly `{ar,en}` for title/company/sector/description/location (`ai_bridge/central.py:40-42`) | POST (draft) | owner session | **WIRED** — both languages in the form and in `safeRfq()` | bridge accepted the bilingual synthetic record (`200`); Arabic title round-tripped in the unit test |
| 8 | Attachment management | `POST /api/ai/attachments/tickets` `server.py:2066`; `POST /api/ai/attachments/upload` `:2079`; `GET|DELETE /api/ai/attachments/blob/{rfq}/{language}/{slot}` `:2123`/`:2103`; routes `:2248-2251` | POST/GET/DELETE | transfer ticket or bearer client; owner session | **BLOCKED AT THE BRIDGE** (no console bytes path; the Worker is not a data path) | owner: ticket `200`, upload `201`, download `200` (sha256 matched), delete `200` / service `404` on all four |
| 9 | Sector management | `list_sectors` tool `ai_bridge/server.py:824` (scope `sectors.read`) is an aggregate over stored requests; no sector resource, no create/edit/delete | — | `sectors.read` | **MISSING** (no console control) | no route: `GET /api/ai/sectors` → `404` for both authorities |
| 10 | Supplier management | `GET|POST /api/ai/suppliers` `server.py:1952-1961`; `GET /api/ai/suppliers/{id}` `:1979`; contacts `:1962`; visibility `:1973`; routes `:2267-2270` | GET/POST | owner session | **BLOCKED AT THE BRIDGE** | owner `200` / service `404 … /api/ai/suppliers` |
| 11 | Quotation management | `GET|POST /api/ai/quotations` `server.py:1985-1989`, route `:2272` | GET/POST | owner session | **BLOCKED AT THE BRIDGE** | owner `200` / service `404 … /api/ai/quotations` |
| 12 | Approval and rejection (sensitive operations) | **Worker** `GET /v1/owner/approvals` `owner-gateway/worker.js:832`, `POST /v1/owner/approvals/decide` `:838` (D1 `approvals`); bridge-side equivalents `server.py:1840-1889` | GET/POST | owner session on the Worker | **IMPLEMENTED this unit** — panel "Pending sensitive operations", `owner-console.js:668-710`; test proves approve once, replay → `409` | seeded via `POST /v1/approvals/request` `200`; queue `200` (2); approve `200 approved`; replay `409 approval_already_decided`; reject `200 rejected`; audit `approval.decide` rows present |
| 13 | Platform selection | `GET /api/ai/platforms` `server.py:1992-1996` (service-scoped, `backup_api.py:67`); enable `POST /api/ai/platforms/{id}/enable` `:1999` | GET/POST | `platforms.read` (list) / owner session (enable) | **IMPLEMENTED** — one registry fills the backup picker, the credential grant picker and the RFQ target picker (`renderPlatformPicker` `owner-console.js:296-316`) | service `200` (1 platform registered on the harness bridge) / enable: owner `404`, service `404` |
| 14 | Publishing and unpublishing | tool `publish_rfq` `server.py:542` (scope `rfq.publish`), `unpublish_rfq` `:812`; dispatch `central.dispatch` `ai_bridge/central.py:141` — **no HTTP route** | — | `rfq.publish` / `rfq.unpublish` | **MISSING** | `POST /api/ai/central/publish` → `404` for both authorities |
| 15 | Separate email sending controls with manual holds | `GET|POST /api/ai/emails` `server.py:1920-1925`; `POST /api/ai/emails/{id}/{action}` `:1926-1938` (`submit`/`approve`/`hold`/`queue`/`cancel`/`deliver`), `/send` `:1928`; routes `:2262-2264` | GET/POST | owner session | **BLOCKED AT THE BRIDGE** | owner list `200`; `/api/ai/emails/{id}/send` owner `404` for an unknown id / service `404 …` |
| 16 | Excel export | tool `export_excel` `server.py:1036` (scope `data.export`), builder `ai_bridge/spreadsheet.py:47` — **no HTTP route** | — | `data.export` (+ `export_sensitive` approval when cross-tenant) | **MISSING** | `POST /api/ai/export/excel` → `404` for both authorities |
| 17 | Activity and audit reporting | **Worker** `GET /v1/audit` `worker.js:1021` (D1 `audit`); bridge `GET /api/ai/audit` `server.py:2044`, `gateway.audit_logs` `ai_bridge/gateway.py:449` | GET | owner session | **IMPLEMENTED** (Worker audit table on the page) / bridge audit **BLOCKED AT THE BRIDGE** | `/v1/audit` `200` with `rfq.create`, `rfq.edit`, `rfq.delete(denied)`, `approval.decide`, `control` rows / bridge audit owner `200` (4 rows), service `404` |
| 18 | API credential management | **Worker** `GET|POST /v1/clients` `worker.js:969-974`, `/{id}/revoke|enable` `:975`, `/{id}/platforms` `:988`, `/{id}/rotate` `:1008`; bridge mirrors `server.py:2014-2038` | GET/POST | owner session on the Worker | **IMPLEMENTED** — create (secret shown once), grant, enable/disable, rotate, revoke; grant picker now registry-sourced | `POST /v1/clients` `201` (token once, never listed again), grant `200`, revoke `200`; non-owner `401` |
| 19 | ChatGPT / Hermes access control | **Worker** `POST /v1/controls` `worker.js:961` keys `enable_chatgpt`, `enable_hermes`, `enable_mcp`, `enable_gateway`, `enable_platforms`; per-client `kind` | GET/POST | owner session | **IMPLEMENTED this unit** — panel "ChatGPT and Hermes access" (`AI_CONTROLS` `owner-console.js:740-767`) | toggled from the page in the browser pass; `200`, audit `control` row |
| 20 | Kill switch | **Worker** `POST /v1/controls` key `kill_switch` `worker.js:960-968`; enforcement `killSwitchVerdict` `:404-412` | GET/POST | owner session | **IMPLEMENTED this unit** — typed phrase `ARM KILL SWITCH`, arm/disarm, state badge | armed: `/v1/verify` → `503 kill_switch_active`; console routes still `200`, unauthenticated `401`; disarm `200` |
| 21 | Backup and recovery centre | `GET|POST /api/ai/backups`, `…/{id}/{cancel,verify,download}`, `…/restore{,/preview}` — `ai_bridge/backup_api.py:66-76` | GET/POST | `backup.*`, `restore.*` | **IMPLEMENTED** (RC.2-D) | `GET /api/ai/backups` service `200`; owner `403 owner_service_credential_required` |
| 22 | Server management centre | Worker only (`/v1/owner/servers*`, `console-api.js:547-738`) | GET/POST | owner session | **IMPLEMENTED** (RC.2-D) | 22/22 pre-existing unit tests |

> RC.2-E re-measured the rows above against the same real bridge after publishing the service
> routes they were blocked on. The audit text above is the pre-fix record and is deliberately
> unchanged; the new measured statuses are in §5.

### The measured table (real bridge, loopback, synthetic data)

```
operation                                owner  service  note
RFQ creation (owner session)              200    404
RFQ listing (owner session)               200    404
RFQ editing (owner session)               200    404
advanced search q= (owner session)        200    404      the bridge ignores query parameters: 1 row(s) returned
attachment upload (owner session)         201    404
attachment download (owner session)       200    404
attachment delete (owner session)         200    404
approval queue read (owner session)       200    404
approval decision, unknown id             404    404      unknown_approval
activity / audit read (owner session)     200    404      4 row(s)
supplier listing (owner session)          200    404
quotation listing (owner session)         200    404
platform registry (both)                  200    200      1 registered platform(s)
backup list (service credential)          403    200
publish (owner session)                   404    404      no HTTP route exists
Excel export (owner session)              404    404      export_excel is an MCP tool only
RFQ deletion (owner session)              404    404      no delete route exists
console GET /v1/owner/rfq → real bridge   —      404      not_found: no owner service route for /api/ai/central/requests
console POST /v1/owner/rfq → real bridge  —      404      not_found: no owner service route for /api/ai/central/draft
console DELETE /v1/owner/rfq/{id}         —      501      bridge_endpoint_missing
console GET /v1/owner/platforms           —      200      real registry
```

Reproduce: `cd owner-gateway && node test_remote_admin_bridge.mjs`.

---

## 2. What this unit wired

All console routes live under `/v1/owner/`, which the Worker already dispatches to
`handleConsoleModules` after `adminAuth` (`owner-gateway/worker.js:955-960`), so **`worker.js`
routing was not edited**. Every mutation carries the `x-csrf` header from the page's own `api()`
helper and no secret is ever written into the page or into browser storage.

| Console route | Relays to | Status when the bridge has the route | Status today (bridge as measured) |
|---|---|---|---|
| `GET /v1/owner/rfq?q&status&target&sector&from&to&limit` | `GET /api/ai/central/requests` | `200` + shaped rows, `filtered_by: "worker"` | `404` + the bridge's own text |
| `POST /v1/owner/rfq` `{id?,revision,target,kind,expiry,title,company,sector,location,description}` | `POST /api/ai/central/draft` | `201` create / `200` edit | `404` + the bridge's own text |
| `DELETE /v1/owner/rfq/{id}` | — | — | `501 bridge_endpoint_missing` |
| `GET /v1/owner/approvals`, `POST /v1/owner/approvals/decide` | Worker D1 | `200` | **works** |
| `GET /v1/owner/platforms` | `GET /api/ai/platforms` | `200` | **works** |

Server-side refusal rules in the new RFQ path (all before any bridge call): unknown platform
(`422 unknown_platform`), missing/short field (`422 field_required`), over-long field
(`422 field_too_long`), active HTML (`422 active_html_refused`), bad expiry (`422 invalid_expiry`),
bad id (`422 invalid_rfq_id`), bad revision (`422 invalid_revision`). The Worker never invents a
record shape: it builds exactly the fields `central.validate_record` accepts.

## 3. MISSING — what the bridge has to add (out of scope for this unit)

Each line names the operation verbatim from the owner brief, the tool that already exists, and the
route + scope the bridge should publish. None of these is invented on the console side.

1. **RFQ deletion** — tool `delete_rfq` (`ai_bridge/server.py:577`, scope `rfq.delete`) has **no
   HTTP route**. Needs `POST /api/ai/central/{id}/delete` under service scope `rfq.delete`, bound to
   a single-use owner approval (`delete_rfq`).
2. **Publishing and unpublishing** — tools `publish_rfq` (`server.py:542`, `rfq.publish`) and
   `unpublish_rfq` (`:812`, `rfq.unpublish`). Needs `POST /api/ai/rfqs/{id}/publish` and
   `POST /api/ai/rfqs/{id}/unpublish` under `rfq.publish` / `rfq.unpublish`, each with an owner
   approval (`publish_rfq`, `unpublish_rfq`). Today `central.dispatch` reports
   `not_connected` per target — there is no connector, so the honest answer stays a refusal until
   the owner configures one.
3. **Excel export** — tool `export_excel` (`server.py:1036`, `data.export`, builder
   `ai_bridge/spreadsheet.py:47`). Needs `POST /api/ai/export/excel` (`{language}`) under
   `data.export`, returning the workbook as bytes or a single-use signed link; a cross-tenant export
   also needs the `export_sensitive` approval (`server.py:751-767`).
4. **Sector management** — only `list_sectors` (`server.py:824`, `sectors.read`) exists, as an
   aggregate over stored requests. Needs a sector resource: `GET|POST /api/ai/sectors`,
   `PATCH|DELETE /api/ai/sectors/{id}` under `sectors.read` / `sectors.write`.
5. **Supplier management** — exists as owner-session REST (`server.py:1952-1981`); the console
   cannot reach it. Needs the same routes under the service credential with scopes
   `suppliers.read` / `suppliers.write` (plus `POST /api/ai/suppliers/{id}/contacts` and
   `POST /api/ai/suppliers/{id}/visibility`).
6. **Quotation management** — exists as owner-session REST (`server.py:1985-1989`). Needs
   `GET|POST /api/ai/quotations` under `quotations.read` / `quotations.write`.
7. **Separate email sending controls with manual holds** — exist as owner-session REST
   (`server.py:1920-1938`, actions `submit|approve|hold|queue|cancel|deliver|send`). Needs
   `GET|POST /api/ai/emails`, `GET /api/ai/emails/{id}` and
   `POST /api/ai/emails/{id}/{action}` under `mail.read` / `mail.control` / `mail.send`, with
   `send_email` / `resume_email_sending` owner approvals kept as they are.
8. **Attachment management** — the four routes exist but are bound to a transfer ticket or a bearer
   client (`server.py:2066-2139`); the Owner Gateway is not a data path, so no console control can
   call them. Needs `GET /api/ai/attachments/{rfq}` (manifest, `attachments.read`) and either a
   signed single-use download link like `/backup/download` (`backup_api.py:419-430`) or an explicit
   decision that the owner downloads attachments from the bridge UI.
9. **RFQ listing / creation / editing reachability** — the routes exist and the console is wired to
   them, but the bridge answers the service credential `404`. Needs the three routes added to
   `_ROUTES` in `ai_bridge/backup_api.py:66-76` with scopes `rfq.read` / `rfq.create` / `rfq.update`
   and delegated to `central.list` / `central.save` exactly as the owner session does.
10. **Bridge-side activity/audit reporting** — `GET /api/ai/audit` (`server.py:2044`,
    `audit.read`) is owner-session only. The console's own audit (`/v1/audit`) is real and
    implemented; bridge activity needs the service route if the owner wants both in one page.

Until those are published, the console shows the bridge's refusal verbatim and disables the
controls that would have no endpoint. There is no path in this unit where a 4xx/5xx becomes a
success toast.

---

## 4. Verification in this repository

```bash
cd owner-gateway
node --test test_console_modules.mjs            # 32/32 — Worker + D1 + local bridge
node --test worker.test.mjs                     # 4/4
node --test test-normalisation.mjs              # 1/1
node test_remote_admin_bridge.mjs               # 21 measured operations, real ai_bridge
node console-modules-browser-check.mjs          # real Chrome over CDP, stand-in bridge
REAL_BRIDGE=1 node console-modules-browser-check.mjs   # same page, real ai_bridge
```

`python -m unittest ai_bridge.test_owner_gateway` needs `wrangler` in `owner-gateway/node_modules`;
it is not installed here, so the 44 Worker-integration tests skip (unchanged by this unit — no file
under `ai_bridge/` was touched).

---

## 5. Post-fix measurement — RC.2-E

Measured at `rc2/bridge-admin` (base `7f184a5`) by `ai_bridge/test_service_admin_routes.py`:
the real `create_app` application served by uvicorn on loopback, a real owner session, the real
service credential, synthetic data. Every pair below is two HTTP calls and is asserted, so the
table cannot drift from the code.

```bash
python -m unittest ai_bridge.test_service_admin_routes            # 56 tests
node --test owner-gateway/test_console_modules.mjs               # 32/32, unchanged
```

> RC.2-F re-measured these rows after closing the three exceptions in §6: the same file now
> runs **62 tests**, and the sector row (9) and the RFQ listing row (5) below are superseded
> by §6.3 and §6.4. The RC.2-E numbers are kept here as the record of that unit.

### 5.1 The rows that changed

| # | Operation | Was | Now | Route | Scope | Measured owner / service |
|---|---|---|---|---|---|---|
| 1 | RFQ listing | BLOCKED (404) | **IMPLEMENTED** | `GET /api/ai/central/requests` | `rfq.read` | `200` / `200` |
| 2 | RFQ creation | BLOCKED (404) | **IMPLEMENTED** | `POST /api/ai/central/draft` `revision: 0` | `rfq.create` | `200` / `201` |
| 3 | RFQ editing | BLOCKED (404) | **IMPLEMENTED** | `POST /api/ai/central/draft` `revision > 0` | `rfq.update` | `200` / `200` |
| 4 | RFQ deletion | MISSING (404) | **IMPLEMENTED** | `DELETE /api/ai/central/{id}`, `POST …/{id}/delete` | `rfq.delete` + `delete_rfq` approval | `404` / `428`, then `200` |
| 5 | Advanced search and filtering | ignored `?q=` | **IMPLEMENTED** | `GET /api/ai/central/requests?q=&platform=&limit=` | `rfq.read` | `200` (1 row) / `200` (1 row) |
| 8 | Attachment management | BLOCKED (404) | **IMPLEMENTED (manifest + signed link)** | `GET /api/ai/attachments/{rfq}`, `POST …/{rfq}/links`, `GET /api/ai/downloads/attachment?t=` | `attachments.read` | owner blob `201/200/200` / manifest+link `200` |
| 9 | Sector management | MISSING (404) | **READ IMPLEMENTED, WRITE REFUSED (501)** | `GET /api/ai/sectors`; `POST/PATCH/DELETE` answer `501 sector_store_unavailable` | `sectors.read` / `sectors.write` | `403` / `200` (+ `501` on write) |
| 10 | Supplier management | BLOCKED (404) | **IMPLEMENTED** | `GET, POST /api/ai/suppliers`, `GET /{id}`, `POST /{id}/contacts`, `POST /{id}/visibility` | `suppliers.read` / `suppliers.write` | `200` / `200` (`201` on create, `200` on contact/visibility) |
| 11 | Quotation management | BLOCKED (404) | **IMPLEMENTED** | `GET, POST /api/ai/quotations` | `quotations.read` / `rfq.update` (the tool's own scope) | `200` / `200` (`201` on create) |
| 14 | Publishing and unpublishing | MISSING (404) | **IMPLEMENTED (honest 503)** | `POST /api/ai/rfqs/{id}/publish`, `…/unpublish` | `rfq.publish` / `rfq.unpublish` + approval | `405` (no owner route) / `428`, then `503 integration_unavailable` |
| 15 | Email controls with manual holds | BLOCKED (404) | **IMPLEMENTED** | `GET, POST /api/ai/emails`, `GET /{id}`, `POST /{id}/{submit,hold,release,approve,send,resume,cancel}` | `mail.read` / `mail.hold` / `mail.approve` / `mail.send` | `200` / `200`; hold is a stored state |
| 16 | Excel export | MISSING (404) | **IMPLEMENTED** | `POST /api/ai/export/excel` → signed link | `data.export` + `export_sensitive` approval when cross-tenant | `403` (service-only path) / `428`, then `200` |
| 17 | Bridge audit | BLOCKED (404) | **IMPLEMENTED** | `GET /api/ai/audit` | `audit.read` | `200` / `200` |

### 5.2 The measured table (this bridge, loopback, synthetic data)

```
operation                                                owner        service   note
RFQ listing (GET /api/ai/central/requests)               200          200
RFQ creation (revision 0)                                200          201
RFQ editing (revision 1)                                 200          200
advanced search ?q=Cement                                200 (1 row)  200 (1 row)   the filter now applies on both authorities
RFQ deletion (DELETE /api/ai/central/{id})               404          428           service: 200 once delete_rfq is approved
publish (POST /api/ai/rfqs/{id}/publish)                 405          503           service: 503 integration_unavailable once approved
Excel export (POST /api/ai/export/excel)                 403          428           service: 200 once export_sensitive is approved
activity / audit read (GET /api/ai/audit)                200          200
supplier listing (GET /api/ai/suppliers)                 200          200
quotation listing (GET /api/ai/quotations?rfq=…)         200          200
sector listing (GET /api/ai/sectors)                     403          200           owner session: this path is service-only
email list (GET /api/ai/emails)                          200          200
email manual hold (POST /api/ai/emails/{id}/hold)        200          200           a stored state, visible to a later read
attachment upload / download / delete (owner blob path)  201/200/200  200           service: manifest 200 with signed links, no bytes through the Worker
approval queue read (GET /api/ai/approvals)              200          404           approvals stay an owner-session surface
approval decision, unknown id                            404          404
platform registry (GET /api/ai/platforms)                200          200
backup list (GET /api/ai/backups)                        403          200           backups keep their service-only authority
```

Two owner-session codes changed because the paths are now routed: `POST /api/ai/export/excel`
answers `403 owner_service_credential_required` (it was `404` because no route existed) and
`POST /api/ai/central/publish` answers `405` (the path `/api/ai/central/{id}` now exists for
`DELETE`; publishing itself is `POST /api/ai/rfqs/{id}/publish`).

### 5.3 The console's own routes, against the real bridge

`handleConsoleModules` against the bridge above (Node, real HTTP, stand-in D1):

```
route                       status  detail
GET /v1/owner/rfq            200     items=0 filtered_by=worker bridge=GET /api/ai/central/requests
POST /v1/owner/rfq (create)  201     id=RFQ-… revision=1 target=made-eg
POST /v1/owner/rfq (edit)    200     revision=2 title_en=Cement supply (revised)
GET /v1/owner/rfq?q=revised  200     items=1 filtered_by=worker
DELETE /v1/owner/rfq/{id}    501     bridge_endpoint_missing
```

`GET`, `POST` and the edit now return the bridge's real answer instead of
`404 not_found: no owner service route for …`. The console still answers `DELETE` with its own
`501 bridge_endpoint_missing`: that shim lives in `owner-gateway/console-api.js:534-545`, which
this unit does not own — the bridge route it asks for now exists and is measured `428` → `200`.

The same page, driven in a real Chromium over CDP against `ai_bridge` itself
(`REAL_BRIDGE=1 node console-modules-browser-check.mjs`), now completes 15 steps and the RFQ
panel renders the bridge's own row: `1 of 1 draft(s); filter applied by the worker over
GET /api/ai/central/requests.`, with `#rfq-rows` holding `BROWSER-RFQ-1`. That run used a
scratch copy of the check that seeds one synthetic request and flips only the two expectations
which encode the pre-fix truth — `test_remote_admin_bridge.mjs` expects `404` from the real
bridge, and `console-modules-browser-check.mjs` waits for the `refused by the bridge` note. Both
files are under `owner-gateway/`, which this unit does not own; the console unit needs to update
them. Nothing in the page changed.

### 5.4 What a service call must satisfy

In order, for every route (§5.1), before the operation runs:

1. **The credential.** `x-owner-service-key`, compared with `hmac.compare_digest`. Absent on a
   console path: `401 owner session required` or `403 owner_service_credential_required`;
   wrong: `403 owner_service_denied`; no key configured on the bridge:
   `503 owner_service_unconfigured`. A present-but-wrong key never falls back to a session.
2. **The scope.** `require()` against `OWNER_SERVICE_SCOPES` (default: the list in
   `backup_api.DEFAULT_SCOPES`). A missing scope is `403 Missing scope <name>`.
3. **The platform.** The grant is `OWNER_SERVICE_PLATFORMS` (unset = the owner's whole
   installation). A record outside it is `403 platform_denied`; a `?platform=` outside it is
   `403 platform_denied`; an id that is not a publication target is `422 unknown_platform`. The
   target of a publish, a delete, an email or a hold is always re-read from the stored record,
   and a service edit that would move a record between tenants is `403 platform_change_denied`.
4. **The approval.** The console's service credential is owner-kind but still a backend
   credential, so it never takes `approvals`' owner exemption
   (`server.py:209-226 approval_client()`). `delete_rfq`, `publish_rfq`, `unpublish_rfq`,
   `send_email`, `resume_email_sending` and `export_sensitive` therefore answer `428` until the
   owner grants that exact operation — the same single-use, digest-bound approval an MCP client
   needs.
5. **The audit row.** `require()` writes the refusal or `ok (owner service)` under
   `owner-service`, and every mutation writes a second row naming the operation
   (`rfq.create`, `rfq.update`, `rfq.delete`, `rfq.publish`, `mail.hold`, `mail.send`,
   `supplier.create`, `quotation.create`, `data.export`).

### 5.5 Deliberately not implemented

* **Sector create/rename/delete.** This store has no sector resource; `list_sectors` is an
  aggregate over stored requests. The route authorises `sectors.write` first and then answers
  `501 sector_store_unavailable` — a real refusal, never a silent no-op.
* **Attachment bytes through the console.** `POST /api/ai/attachments/tickets|upload` and
  `GET|DELETE /api/ai/attachments/blob/…` stay bound to a transfer ticket or a bearer client.
  The console gets a manifest plus single-use signed links (`/api/ai/downloads/attachment`), so
  the Worker is never a data path.
* **Approvals through the service credential.** `GET, POST /api/ai/approvals` stay owner-session
  (measured `404` for the service credential). Filing and deciding an approval is the one
  operation the console must not be able to do for itself; in authoritative mode the Worker owns
  it.
* **Email `queue`/`deliver` as console actions.** The service route accepts
  `submit|hold|release|approve|send|resume|cancel`; a `queue`/`deliver` state transition is the
  engine's own bookkeeping and is not offered to a backend credential.
* **A supplier update path.** `PATCH /api/ai/suppliers/{id}` does not exist: the directory
  stores a supplier's fields at creation, and reclassification is the owner's
  `POST /{id}/visibility`.

---

## 6. Post-fix measurement — RC.2-F, the three acceptance exceptions

Three exceptions were measured on the shipped build. Each one is closed below with a
failing-before / passing-after pair, and every status in the tables is a real HTTP call made by
`ai_bridge/test_service_admin_routes.py` (real `create_app` under uvicorn on 127.0.0.1, a real
owner session, the real service credential, synthetic data) or by
`owner-gateway/test_console_modules.mjs` (the real `worker.fetch` with a real SQLite D1 shim,
plus one end-to-end case that spawns the real `ai_bridge`).

```bash
python -m unittest ai_bridge.test_service_admin_routes   # 62 tests
node --test owner-gateway/test_console_modules.mjs       # 35/35
node owner-gateway/console-modules-browser-check.mjs     # 18 steps, real Chromium over CDP
```

### 6.1 F3 — a full backup could not be approved from the dashboard

Measured before (loopback, real bridge, a platform registered, no owner session involved beyond
the console's own):

```
console POST /v1/owner/backups {kind:full}        428  approval_required: backup_create on database
                                                       needs an owner approval (request one for params 2aaef98dd5a3)
console GET  /v1/owner/approvals                  200  {"csrf":"","items":[]}
console POST /v1/owner/approvals                  404  {"error":"not_found"}
```

The console could ask for a full copy but had no route to grant it, and the queue it read was the
Worker's own D1 table — which the bridge's 428 never wrote to. That is F3: a refusal with no
control behind it.

The chain that closes it has three deliberate properties:

1. **The approver is an owner session, and the bridge says so.** `POST /api/ai/owner/approvals`
   is *not* in `backup_api._ROUTES`, so it is not part of the service-credential surface. It
   refuses `x-owner-service-key` outright (`403 owner_approval_service_refused`) and requires an
   assertion signed with `OWNER_APPROVAL_KEY` — a secret that is neither the service key nor the
   Owner Master token, and must be distinct from both.
2. **The assertion is a decision, not a claim.** It carries `tool`, `target`, `params`,
   `decision`, `via`, `actor`, `issued_at` and a nonce, and the bridge verifies the signature,
   the authority (`via` must name an owner session or the owner master credential), freshness
   (±120 s), single use (the nonce is spent once) and the digest the console claims against the
   digest *the bridge computes from its own normaliser*.
3. **The approval is spent by the operation, once.** `backup_create` still calls
   `approvals.consume(..., exempt_owner=False)`, so the row is single-use and bound to
   `(owner-service, backup_create, database, params_hash)` — the console cannot reuse it, and a
   second full copy needs a second approval.

The 428 the console receives is now structured, so the page renders a control instead of
parsing a sentence:

```json
{"error": "approval_required: backup_create on database needs an owner approval (request one for params 2aaef98dd5a3)",
 "approval_required": true, "tool": "backup_create", "target": "database", "scope": "backup.create",
 "params_digest": "2aaef98dd5a3fb1a…", "params": {"kind": "full", "platforms": [], "attachments": true, …},
 "single_use": true, "approvable_from_console": true, "approve_via": "POST /v1/owner/approvals"}
```

Measured after, end to end (`test_console_modules.mjs`, "end to end: the owner approves a full
backup in the console and the archive verifies" — real `ai_bridge`, real Worker code):

```
console POST /v1/owner/backups {kind:full}                 428  approval block + digest 2aaef98dd5a3
console GET  /v1/owner/approvals                           200  items=[] (nothing filed until the owner decides)
console POST /v1/owner/approvals {tool:backup_create,…}    201  approved=true approved_by=owner-master:owner-master
                                                                params_digest=2aaef98dd5a3…  single_use=true
console POST /v1/owner/backups {kind:full}                 202  id=bj-… kind=full state=queued
console POST /v1/owner/backups {kind:full} (again)         428  one approval, one job
console GET  /v1/owner/backups/{id}                        200  state=completed size=… sha256=…
console POST /v1/owner/backups/{id}/download               200  url=http://127.0.0.1:PORT/backup/download?t=…
GET          /backup/download?t=…                          200  bytes=… sha256 matches the job, x-rfq-sha256 echoes it
GET          /backup/download?t=… (replay)                 409/410  the signed link works once
```

The bridge-side refusals are asserted one by one in `test_34b` / `test_34c`:

| Attempt | Answer |
|---|---|
| `POST /api/ai/owner/approvals` with `x-owner-service-key` | `403 owner_approval_service_refused` |
| no assertion | `403 invalid_owner_approval` |
| assertion signed with another secret | `403 … signature does not match` |
| assertion minted 1000 s ago | `410 owner_approval_stale` |
| `via: "owner-service"` (the service naming itself) | `403 owner_approval_not_an_owner_session` |
| `actor` empty | `403 owner_approval_unattributed` |
| tool the console may not pre-approve (`send_email`) | `422 not_approvable_from_console` |
| claimed digest ≠ the bridge's digest | `409 approval_digest_mismatch` |
| the same assertion a second time | `410 owner_approval_already_used` |
| a valid approval, spent twice | `200`, then `428` |

**Deliberate limitation.** In authoritative mode (`OWNER_GATEWAY_URL` set, production) the
approval queue already belongs to the Worker, and the bridge answers
`409 approval_authority_is_gateway` with the route the owner should use rather than filing a
second, competing row. This unit's route therefore covers the bridge that owns its own approvals
— the packaged loopback deployment — and says so instead of double-filing. The console relays
that refusal verbatim.

### 6.2 Sectors are a stored resource now

Measured before: `POST|PATCH|DELETE /api/ai/sectors` answered
`501 sector_store_unavailable`, because `list_sectors` was an aggregate over the stored requests
and there was no row to write. Measured after:

```
service GET    /api/ai/sectors                      200  {"items":[{"id":"sec-383ecb7e…","ar":"إنشاءات","en":"Construction",
                                                          "requests":13,"source":"seed"}],"total":2,"resource":"sectors"}
service POST   /api/ai/sectors {ar,en}              201  {"id":"sec-5252f3f4…","source":"owner","requests":0}
service POST   /api/ai/sectors (same label)         409  sector_exists
service POST   /api/ai/sectors {"en":"  "}          422  invalid_sector_en: the label is empty
service PATCH  /api/ai/sectors/{id} {en}            200  renamed; an omitted label is kept, not blanked
service DELETE /api/ai/sectors/{id} (unused)        200  {"deleted":true,"reassigned":0}
service DELETE /api/ai/sectors/{id} (in use)        409  sector_in_use: 1 active request(s) still use 'Dedicated'
                                                          (SEC-RE-1); archive them first, or pass reassign_to=<sector id>
service DELETE /api/ai/sectors/{id} {reassign_to}   200  {"deleted":true,"reassigned":1,"reassigned_to":"sec-…"}
```

The rules, in order:

1. **Nothing disappeared.** `sectors` is created idempotently
   (`CREATE TABLE IF NOT EXISTS` in `ai_bridge/central.py`) and every listing seeds a row for
   each label a stored request already carries (`INSERT OR IGNORE`, id = a digest of the label
   pair, `source: "seed"`). The aggregate the previous build reported is preserved as the
   `requests` count on a real row.
2. **The count stays honest.** `requests` is recomputed from the stored requests on every
   listing, so a row cannot claim usage the store does not show.
3. **A deletion cannot orphan live data — the chosen rule.** Deleting a sector that a
   non-archived request references is **refused** with `409 sector_in_use`, naming the request
   ids. The explicit alternative is `reassign_to=<sector id>`: every referencing request is
   rewritten to the target label through `Central.save` — a real, revision-bumping edit — and
   only then is the row removed. Archived requests keep their historical label, because history
   is not a live reference. So the invariant is enforced rather than documented away: a live
   request can never point at a sector that no longer exists.
4. **Writes are scoped and audited.** `sectors.read` for the list, `sectors.write` for
   POST/PATCH/DELETE (a credential narrowed to `sectors.read` gets `403 Missing scope
   sectors.write`), and one audit row per write (`sector.create`, `sector.update`,
   `sector.delete`) under `owner-service`.
5. **The console owns it.** Owner sessions have no route on this path (measured `403` for the
   list, `404` for a write), exactly like the backup surface: the resource belongs to the
   console's credential.

### 6.3 The dashboard lists real requests, page by page

Measured before: `GET /v1/owner/rfq` relayed the bridge's rows but narrowed them **in the
Worker** (`filtered_by: worker`), ignored `platform` (the page sent `target`), had no `offset`,
no `status` filter on the stored item, and no honest total — and
`GET /v1/owner/rfq/{id}` (the detail view) was `404`. Measured after:

```
service GET /api/ai/central/requests?q=Paged&limit=20&offset=0   200  total=25 count=20 page=1 has_more=true
service GET /api/ai/central/requests?q=Paged&limit=20&offset=20  200  total=25 count=5  page=2 has_more=false
service GET /api/ai/central/requests?q=Paged&platform=tenders-sa 200  total=0  items=[]
service GET /api/ai/central/requests?status=approved             200  total=0
service GET /api/ai/central/requests?offset=-1                   422  invalid_offset
service GET /api/ai/central/requests/SRV-EG-1                    200  one stored draft
console GET /v1/owner/rfq?limit=20&offset=0                      200  items=… total=… page=… filtered_by="bridge"
console GET /v1/owner/rfq/{id}                                   200  the row, by id
```

The order is always **narrow, then slice**: `total` is the number of matches before the window,
`page`/`has_more` describe the window, and an offset past the end is an empty page with the same
total. Both authorities (owner session and console credential) call the same
`backup_api.filter_drafts`, so the two cannot disagree.

The console's list route forwards `q`, `platform` (with `target` kept as an alias), `status`,
`sector`, `from`, `to`, `limit`, `offset` and reports the bridge's own `filtered_by`. The page
renders `1–20 of 25 · page 1`, opens a row by id, edits it (revision-checked → `200`, revision
bumps), deletes it (`428` → approve → `200`, `collection: archived`), confirms it left the list
(the next page does not contain it) and restores it (`428` → approve → `200`,
`collection: active`). Both the delete and the restore use the same owner-approval control as
the full backup, because `delete_rfq` and `restore_rfq` are sensitive operations in
`ai_bridge/approvals.py`.

### 6.4 Verification this unit ran

```bash
python -m unittest ai_bridge.test_service_admin_routes    # 62 tests, OK  (was 56)
node --test owner-gateway/test_console_modules.mjs        # 35/35          (was 32/32)
node --test owner-gateway/worker.test.mjs                 # 4/4
node --test owner-gateway/test-normalisation.mjs          # 1/1
node owner-gateway/console-modules-browser-check.mjs      # 18 steps, real Chromium
```

The browser pass signs in through the page's own form, arms and disarms the kill switch, issues
and revokes a credential, then — for this unit — loads the sector table from the bridge, submits
a **full** backup, sees the 428, clicks *approve and retry* in the panel, and waits for the
queue: `"a full backup is refused 428 and the page offers the exact approval"`,
`"approving in the page files the approval and the identical request is queued"`.

**Known stale harness (not this unit's file).** `owner-gateway/test_remote_admin_bridge.mjs`
was last written at `7f184a5` (RC.2-D) and still encodes that unit's expectations — e.g. it
asserts `/api/ai/central/publish` answers `404`, which has been `405` since RC.2-E added the
`DELETE /api/ai/central/{id}` route. It is superseded by the measured tables above
(`python -m unittest ai_bridge.test_service_admin_routes`) and is left untouched here, because
the file was not in this unit's scope. `docs/rc2/REMOTE_ADMIN_MATRIX.md` §5.3 already recorded
that it needs updating.

---

## 7. Post-fix measurement — RC.2.1, supplier requests

RC.2.1 asked for a **Supplier Requests** panel with the same controls the console already has for
RFQs, and the brief described the bridge side as: *supplier requests are RFQ records with
`request_type: 'supplier_request'` and `SR-…` references, served by routes that mirror the RFQ
ones under `/api/ai/supplier-requests…`*. Two thirds of that are measurable, and both were
measured before anything was written. The third — the mirrored route family — does not exist in
this tree.

### 7.1 What the brief assumed, and what this bridge answers

Measured with `owner-gateway/test_remote_admin_bridge.mjs` and the RC.2.1 end-to-end case in
`owner-gateway/test_console_modules.mjs`, both against `python -m ai_bridge` on loopback:

| Assumption in the brief | Measured | Evidence |
|---|---|---|
| `GET /api/ai/supplier-requests` mirrors `GET /api/ai/central/requests` | **`404`**, `text/plain: Not Found` — the path is not in `ai_bridge/server.py`'s explicit route list (`:2905-2934`) | `# measured GET /api/ai/supplier-requests → 404 text/plain "Not Found"` |
| `POST /api/ai/supplier-requests…` mirrors the RFQ draft route | **`404`** for both authorities | measured row `supplier-request creation (mirrored family) 404 / 404` |
| a record carries `request_type: 'supplier_request'` | **`422 {"error":"Invalid or active draft snapshot"}`** — `ai_bridge/central.py:validate_record` whitelists record fields and `request_type` is not among them | `# measured POST /api/ai/central/draft with request_type → 422` |
| the type can be filtered at the bridge (`?request_type=`) | **`200`, the parameter is ignored** — every stored row comes back and nothing echoes the type | measured row `listing ?request_type= (service) 200 … 2 row(s), no request_type echoed` |
| a supplier request exists as a stored record | **`201`** — an ordinary record whose `reporting.reference` starts with `SR-` is stored by the current bridge | `# measured POST /v1/owner/supplier-requests → 201 SR-YUZWJ9Z0` |

So there is **no bridge route to invent around**, and no field to send. The console therefore
does not guess: it probes the mirrored family, uses it when it answers, and otherwise types a row
from the `SR-…` reference the bridge *does* store — reporting which of the two happened on every
answer (`bridge_family`, `probe`, `type_source`, `type_filtered_by`).

### 7.2 The adaptation, in one paragraph each

**Routes.** `GET /api/ai/supplier-requests?limit=1` is probed once per origin (30 s cache, so a
panel does not turn into a load generator). `200` → every supplier-request operation uses the
mirrored family and the record is written with `request_type: 'supplier_request'`. `404` → the
operations use `/api/ai/central/…`, the family the bridge publishes, and the record is written
without the field the bridge would reject. The probe result travels to the page verbatim, so
`404 Not Found` is visible as such instead of being smoothed into a generic error.

**Type.** `requestTypeOf(row)` prefers `record.request_type` when the bridge reports it, falls
back to a `^SR-` reference, and returns `other` for a declared type this console does not
administer — so a future third kind of request appears in *neither* list rather than leaking into
the RFQ one by default. Each list applies the predicate to every row the bridge returned
(`type_filtered_by: console`) and reports both counts (`totals.rfq`,
`totals.supplier_request`), so "12 RFQs, 3 supplier requests" is two measurements, not one.

**Paging.** A typed list cannot be built from one untargeted bridge page, so when the type must
be applied by the console the store is read in bridge pages of 200 (`SCAN_PAGE`), capped at 4000
rows and 20 calls, and the window is sliced from the typed set. `total`, `page` and `has_more`
describe the typed set; `census_complete` says whether the scan finished. `limit` in the answer
is the page size the owner asked for, and `type_filtered_by` says who applied the type — the
bridge could not.

### 7.3 The measured table (this bridge, loopback, throw-away data directory)

```
operation                                                     status   note
GET  /api/ai/supplier-requests?limit=1            (service)     404    text/plain "Not Found"
POST /api/ai/supplier-requests                    (owner/svc)   404    no such route in this revision
POST /api/ai/central/draft with request_type      (owner/svc)   422    "Invalid or active draft snapshot"
GET  /api/ai/central/requests?request_type=…      (service)     200    parameter ignored, no type echoed
console GET  /v1/owner/supplier-requests                        200    family "shared", probe 404, totals per type
console POST /v1/owner/supplier-requests                        201    SR-… typed by reference_prefix
console POST /v1/owner/supplier-requests (edit, revision>0)     200    revision bumped
console DELETE /v1/owner/supplier-requests/{id} (no phrase)     422    confirmation_required
console DELETE /v1/owner/supplier-requests/{id} (phrase)        428    approval_required: delete_rfq
console DELETE /v1/owner/supplier-requests/{id} (approved)      200    collection: archived
console DELETE …/{id} (approval already spent)                  428    one approval, one deletion
console POST /v1/owner/supplier-requests/{id}/restore           428 → 200    approval_required: restore_rfq → active
console POST /v1/owner/supplier-requests/{id}/publish           428    approval_required: publish_rfq
console POST /v1/owner/approvals {tool: publish_rfq}            422    not_approvable_from_console
console POST /v1/owner/supplier-requests/{id}/review            404    no owner service route for /api/ai/central/review
console POST /v1/owner/supplier-requests/{id}/emails            201    compose → submit → hold ("held")
console POST …/emails/{mail}/release                            200    "queued"
console POST …/emails/{mail}/send                               428    approval_required: send_email
console POST …/emails/{mail-from-another-request}/hold          409    mail_not_in_request
console GET  /v1/owner/supplier-requests  (no session)          401    owner_authentication_required
console POST /v1/owner/supplier-requests  (session, no x-csrf)  403    csrf_required
```

### 7.4 New rows for the matrix (§1)

| # | Operation | Endpoint | Method | Scope | Console status | Evidence |
|---|---|---|---|---|---|---|
| 23 | Supplier-request listing | mirrored `GET /api/ai/supplier-requests` **absent**; falls back to `GET /api/ai/central/requests` | GET | `rfq.read` | **IMPLEMENTED** — `GET /v1/owner/supplier-requests` (`console-api.js:listRequestPage`) | probe `404`; console `200`, `bridge_family: shared`, typed totals |
| 24 | Supplier-request creation | `POST /api/ai/central/draft` `revision: 0`; mirrored `POST /api/ai/supplier-requests` when it exists | POST | `rfq.create` | **IMPLEMENTED** | `201`, `SR-…`, `type_source: reference_prefix` (no `request_type` sent: it would be `422`) |
| 25 | Supplier-request editing | same route, `revision > 0` | POST | `rfq.update` | **IMPLEMENTED** | `200`, revision bumped |
| 26 | Supplier-request deletion | `DELETE /api/ai/central/{id}` + typed phrase + `delete_rfq` approval | DELETE | `rfq.delete` | **IMPLEMENTED** | `422` without the phrase, `428` without the approval, `200` archived, `428` on replay |
| 27 | Supplier-request restore | `POST /api/ai/central/{id}/restore` + `restore_rfq` approval | POST | `rfq.restore` | **IMPLEMENTED** | `428 → 200`, `collection: active` |
| 28 | Supplier-request publish / unpublish | `POST /api/ai/rfqs/{id}/publish`, `…/unpublish` (one route for both types) | POST | `rfq.publish` / `rfq.unpublish` | **WIRED, REFUSED BY THE BRIDGE** | `428 approval_required: publish_rfq`; the console may not file that approval (`422 not_approvable_from_console`) |
| 29 | Supplier-request approve / reject | `POST /api/ai/central/review` is owner-session only | POST | — | **BLOCKED AT THE BRIDGE** — control present and disabled, `capabilities.review: false` | `404 not_found: no owner service route for /api/ai/central/review` |
| 30 | Supplier-request email: hold + independent send | `GET|POST /api/ai/emails`, `POST …/{id}/{submit,hold,release,send}` | GET/POST | `mail.read` / `mail.hold` / `mail.send` | **IMPLEMENTED (hold), SEND REFUSED BY THE BRIDGE** | compose `201` (draft→pending_approval→held), release `200 queued`, send `428 approval_required: send_email` |
| 31 | Request-type separation and totals | console-side predicate over the record (`request_type`, else `SR-…`), reported per answer | — | — | **IMPLEMENTED** | `totals.rfq` / `totals.supplier_request` in both lists; `type_filtered_by: console`; a declared foreign type is `other` and appears in neither |
| 32 | Type switch | one page-level switch, one implementation built twice | — | owner session | **IMPLEMENTED** | browser pass: `"the type switch moves between the two lists and reports both totals"` |

### 7.5 What is still not available, stated plainly

* **A record-level approve/reject.** `POST /api/ai/central/review` exists for the owner session
  and has no owner-service route; a service call is `404`. The panels' `approve` / `reject`
  buttons exist, are `disabled`, and carry that measured reason. The approve/reject the console
  *does* offer is the owner-approval gate on destructive calls (§1 row 12), and it works for
  supplier requests exactly as it does for RFQs — the same `delete_rfq` / `restore_rfq` tools.
* **A completed publish.** The bridge demands a `publish_rfq` approval, and its
  `APPROVABLE_TOOLS` (`backup_create`, `delete_rfq`, `restore_rfq`) does not let the console file
  one: measured `422 not_approvable_from_console`. The panel therefore shows the bridge's `428`
  and cannot finish. Widening that list is a bridge decision, not a console one.
* **A completed send.** `send_email` is refused `428` for the same reason. Composing and holding
  are real (`201` / `held`); sending past the hold is a bridge approval the console may not file.

### 7.6 Verification this unit ran

```bash
node --test owner-gateway/test_console_modules.mjs        # 43/43  (was 35/35)
node owner-gateway/supplier-requests-browser-check.mjs    # 12 steps, real Chromium, real bridge
node owner-gateway/console-modules-browser-check.mjs      # 18 steps, still green
node owner-gateway/test_remote_admin_bridge.mjs           # 31 measured operations
```

The end-to-end case in `test_console_modules.mjs` starts `python -m ai_bridge`, measures the
mirrored family (`404`) and the discarded field (`422`), then creates, edits, deletes (with the
typed phrase and the single-use approval), restores, publishes (`428`), reviews (`404`) and holds
a message through the **real** bridge — 15 `# measured` lines, every assertion on a real status
code. The Chromium pass signs in through the page's own form, proves both panels render, moves the
type switch, creates → edits → deletes a supplier request, and checks that an unauthenticated
caller gets `401`, a session without its CSRF token gets `403`, the DOM carries no secret and no
storage, and there is not one page exception or script error.

### 7.7 A stale harness, repaired

§6.4 recorded `test_remote_admin_bridge.mjs` as stale and out of that unit's scope. It is in this
unit's scope, so the six assertions that had drifted past RC.2-E were corrected and the RC.2.1
measurements added: `/api/ai/central/publish` was asserted `404` and is `405`; Excel export `404`,
now `403` for an owner session; the console's RFQ list and create were asserted `404` and are
`200` / `201`; the console delete was asserted `501 bridge_endpoint_missing` and is
`428 approval_required`. The script now runs to the end and prints 31 measured operations.
