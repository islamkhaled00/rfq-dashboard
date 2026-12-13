# BETA.2 CHECKPOINT — platform authorization (P0-1)

**Done and verified in this working tree (not yet pushed):**

- `ai_bridge/authz.py` — one authorization module. The *stored* record's
  `reporting.platformId` is the tenant; a caller-supplied platform id is a claim that is
  validated, never an authority. Grant vocabulary is the publication-target namespace
  (`made-eg`, `tenders-sa`, ...); registry slugs such as `made-in-egypt` are resolved by
  `canonical_target`, anything unresolvable is `None` (denied), never a wildcard.
- `gateway.create_client` now validates grants (`assert_grants`) and stores canonical ids,
  so an unenforceable grant cannot be saved.
- `server.py` enforces the intersection on every platform-dependent path: record reads
  (`list_rfqs`, `get_rfq`, `search_rfqs`, `rfq_*` drafts), writes (`create_rfq`,
  `update_rfq`, `rfq_update_draft`, delete/restore, `approve_rfq` targets, publish
  attempts), attachments (list/upload/download/delete), mail (status/hold/approve/send/
  cancel/delivery report), quotations and recipients, exports (`export_json/csv/excel/pdf/
  archive`), reports and dashboard aggregates, sectors, published links, connector
  registry tools and `sync_all_platforms`, and the legacy proposal API.
  Cross-tenant edits report `platform_change_denied`; tenant-less rows are
  `platform_unresolved`; a new record must name a granted tenant (`platform_required`).
- Refusals are audited (`gateway.audit`, scope `platform`, detail `platform_denied: ...`).
- Empty-grant semantics are now explicit: internal kinds (`owner`, `engineer`, `employee`,
  `reporting`, and the legacy owner-issued agent key) are tenant-wide; external kinds
  (`chatgpt`, `hermes`, `platform`) are fail-closed. This is a behaviour change from
  beta.1.1 and needs the owner's written confirmation before release.
- Evidence: `python -m unittest discover -s ai_bridge -p "test_*.py" -t .` -> **51 tests OK**
  (40 pre-existing + 11 in `ai_bridge/test_authz.py`), all over a real HTTP+MCP bridge.

- `ai_bridge/netguard.py` (P0-3, SSRF/outbound policy): one approved destination model.
  Scheme/authority/port validation, reserved names, every IPv4+IPv6 answer checked against
  the non-public ranges (mixed answers refused), single resolution pinned into the socket
  with the real SNI, redirect re-validation with `Authorization`/`Cookie` dropped on host
  change, hop/byte/timeout caps, and `RFQ_ENV=production` force-disabling the loopback-only
  development switch. `Connectors.fetch` is the only sanctioned outbound entry point and
  logs every attempt (including refusals) to `connector_ops`.
  Residual risk and the egress controls the deployment still needs are written down in
  `docs/security/SSRF_RESIDUAL_RISK.md`. Evidence: `test_netguard.py` 16/16; full backend
  suite **67 tests OK** (40 pre-existing + 11 authz + 16 netguard).

## BETA.2 CHECKPOINT — owner gateway (P0-2)

**Done and verified (commit pending):**

- Worker `POST /v1/authorize`: service-authenticated (`x-service-key`, distinct from the Owner
  token and the signing key), binds one decision to (token → client, operation, scope, canonical
  platform, record, audience, request id, nonce, issued_at), refuses stale requests and a
  replayed request id (D1 `authorizations`), derives `none|selected|all` from the stored row,
  audits every allow and deny, returns a 15-second decision. `issue()` canonicalises grants and
  stores `platform_mode`.
- `ai_bridge/owngateway.py`: three explicit configurations (authoritative / local_development /
  refuses to start), one direct decision per protected operation, no cache, response-binding
  checks, fail-closed on transport/shape/freshness; its own outbound call goes through netguard.
- `server.py`: in authoritative mode local SQLite rows are not authority (a locally minted token
  is refused by the Worker), `PlatformScope` revalidates every targeted operation immediately
  before execution, `/api/ai/status` reports `authorization.mode`, and the local OAuth AS refuses
  to mint tokens the Worker cannot verify.
- Evidence: `ai_bridge/test_owner_gateway.py` 10/10 — 8 run against real `wrangler dev` (workerd
  + local D1): allow, scope denial, platform denial, local-row bypass, revocation, kill switch +
  single-use recovery, replay, stale request, service-key limits, outage fail-closed. Full
  backend suite **83 tests OK**.
- `tools/run-acceptance.sh` gained a mandatory step: `owner gateway integration` with
  `RFQ_REQUIRE_WORKER=1` (a missing wrangler fails the gate instead of skipping).

**Known gap introduced by P0-2 (must be closed before release):** in authoritative mode the
owner API-Key screen still lists/edits *local* SQLite clients, which the Worker ignores. The
owner needs the Worker credentials surface (the Worker already exposes `GET/POST /v1/clients`,
`/revoke`, `/enable` behind the Owner token). Until that screen exists, authoritative
deployments must manage credentials through the Worker API directly, and the UI must say so
instead of implying the local list is effective.

## BETA.2 CHECKPOINT — authentication and authoritative OAuth

**Done and verified (commit 94c8866 + this one):**

- P0-4: `ai_bridge/authn.py` — owner-provisioned accounts with one-time activation, scrypt
  passwords, opaque sessions (HttpOnly/SameSite=Strict, `/api/ai`, 12h/30min), session
  revocation, CSRF derived from the session, per-(email,address) lockout, disabled accounts
  refused immediately. `/api/ai/auth/*` + owner-only `/api/ai/accounts`. Frontend posts to the
  real endpoint; `mockUser`/`mock-access-token` are gone and a test fails if they return. The
  `_authenticated` layout asks the server before rendering; sign-out revokes the session.
- Authoritative OAuth: bridge registers the Worker client **inactive** (`/v1/oauth/register`),
  the owner enables it and sets its platform grant (`/v1/clients/{id}/enable|platforms`), and
  `/v1/oauth/issue` signs the access token for that row only, refusing scope escalation. So
  OAuth access tokens are exactly what the gateway authorizes on every call. Refresh tokens
  rotate locally and reuse revokes the family.
- Evidence: `test_owner_gateway.py` 13/13 (11 against real `wrangler dev` + D1, incl. four
  OAuth tests: activation gate, platform-bound access, refresh rotation + reuse, escalation /
  replay / redirect / expiry, immediate revocation), `test_authn.py` 13/13, full backend suite
  **99 tests OK**, vitest 78/78, tsc clean.
- Fixed while here: `/api/ai/oauth/*` no longer needs the UI Origin header (its callers are
  MCP clients, not this UI); a client registered without scopes can no longer inherit any
  scope it asks for; refresh-token family revocation commits before the refusal is raised.

## BETA.2 CHECKPOINT — token revocation + grant-bound issuance (8ba84a7)

- OAuth tokens carry `jti` + `fam`; the Worker refuses a revoked token or family on every
  authorization decision, and revocation rows are pruned by token expiry.
- Individual, family, and client-wide revocation work end to end; refresh reuse kills the
  family at the Worker so access tokens already minted stop authorizing immediately.
- Delegated issuance requires a one-shot grant created after owner consent + PKCE; no grant,
  a fabricated grant, a cross-client grant or a spent grant are all refused.
- Login throttling no longer keys on the client address (uvicorn trusts X-Forwarded-For from
  loopback); production refuses insecure session cookies.
- Evidence: 16/16 gateway tests (14 on real workerd + D1), 15/15 auth tests, 104 backend
  tests OK.

## BETA.2 CHECKPOINT — independent owner console + unified screen

- The Owner Master is now entered only on the Worker origin (`GET /owner`), in a page the
  Worker serves: CSP with a per-response nonce, `frame-ancestors 'none'`, `X-Frame-Options:
  DENY`, no third-party scripts, HttpOnly+SameSite=Strict admin cookie, 15-minute expiry,
  derived CSRF on every mutation, login lock after five failures, and single-use recovery.
- The console covers clients (list/create/rotate/enable/disable/revoke), scopes, platform
  mode + targets, controls (kill switch), recovery, and audit. Secrets are shown once at
  issuance and never in a listing.
- The RFQ Desk API-key screen has one implementation and two explicit modes: authoritative
  shows the console link and refuses to present local rows as usable credentials; local mode
  keeps the full screen behind a `LOCAL DEVELOPMENT — NOT PRODUCTION CREDENTIALS` banner.
- A bridge owner session cookie means nothing to the Worker (asserted), and the service
  credential cannot mint an admin session (asserted).
- Evidence: `test_owner_gateway.py` 20/20 (18 on real workerd + D1), full backend suite
  108 OK, vitest 78/78, tsc clean, all seven admin Playwright checks **62/62**.

## BETA.2 CHECKPOINT — independent OAuth consent (finding §2f closed)

- `GET /owner/consent` on the Worker origin shows the transaction it re-validated from its own
  registry; approval needs an owner session there plus CSRF; the Worker creates the grant
  itself, bound to client, redirect, PKCE challenge, transaction and scopes (`tx` UNIQUE).
- `/v1/oauth/grant` is gone; the service credential cannot create or approve a grant.
- The bridge records the pending transaction, redirects the browser to the Worker, and its
  callback refuses a grant whose `client` does not match the transaction it recorded.
- Evidence: `test_owner_gateway.py` 21/21 (19 on real workerd + D1): consent independence,
  rejection, tampering (scope/client/challenge/CSRF), replay of transaction and code, expiry,
  exactly-once concurrent redemption, grant binding, revoked client; backend suite 109 OK.

## BETA.2 CHECKPOINT — protected-path matrix + production build safety

- `docs/security/PROTECTED_PATHS.md` generated from the server source (55 tools + REST surface +
  the three stated gaps); `tools/protected-paths.py` regenerates it.
- `ai_bridge/test_production_safety.py`: bundle has no devtools/source maps/mock markers, no
  credential-shaped material in tracked files, production refuses to start without the gateway or
  secure cookies, mock connector refused in production, the fake JS access-token cookie removed.
- Evidence: 8/8 new tests; backend suite 117 OK; vitest 78/78; tsc clean; production bundle
  rebuilt and scanned.

**Next unfinished task (exact):** P1 data protection and backup restoration (application-level
protection for credentials/attachments at rest, owner-only full backup, ordinary exports excluding
security records, and an isolated restore test on synthetic data), then sensitive-operation
approvals with adversarial untrusted-content tests, then distributed rate limiting, engineer
package, documentation and the full acceptance gate.

## BETA.2 CHECKPOINT — approval coverage (publication, exports, deletion)

- Publication/unpublication gated before the transport (428 without approval, 503 only when
  granted) using `assert_granted`, which validates without spending the owner's approval.
- Exports classified server-side: sensitive when the caller is unrestricted or the visible set
  spans platforms; a single-platform export stays usable. `export_csv`/`export_archive` gate the
  sensitive case.
- Attachment deletion gated for client credentials; the owner console is exempt.
- Backend suite **188 OK**, approvals 13/13.

**Next unfinished task (exact):** the local reverse-proxy verification (nginx on a local HTTPS
origin in front of vite + bridge, exercising cookies, Origin/CSRF, OAuth callback, 25 MiB
streaming), then the P2 refinements, then regenerate the engineer package and publish
`v19.0.0-beta.2` with its archives and checksums. Nothing else in the security plan is open.

## BETA.2 CHECKPOINT — supplier isolation + shared rate limiting + docs

- Supplier directory isolation (`visibility` shared/private + owning `platform`, NULL never
  public, contacts private, owner-only reclassification) with 12 tests.
- Rate limiting: sliding window locally, `POST /v1/ratelimit` in the Worker with D1 for a
  shared count, structured 429 + Retry-After; 5 local tests and 1 wrangler/D1 test.
- The manifest ceiling now reads `RFQ_ATTACHMENT_MAX_BYTES` instead of its own constant.
- `SECURITY_TEST_REPORT.md` and `PRODUCTION_READINESS_CHECKLIST.md` written from the actual
  runs; `engineer/contracts/beta2-security-contracts.md` added and packaged (15 entries,
  55 tools).
- Backend suite **179 OK**, vitest 88/88, tsc clean, owner-gateway 22/22, IDB 11/11.

**Next unfinished task (exact, release blocker B1):** make sensitive-operation approvals
independent — the Worker must own the approval record and sign/verify it (`POST /v1/approvals`,
an owner-session approval page on the Worker origin, and `POST /v1/approvals/verify` consumed by
`approvals.consume` in authoritative mode), so the backend cannot approve its own destructive
operations. Then: approval coverage for publication/mass-update/export paths, P2 refinements,
proxy verification, release archives and publication.

## BETA.2 CHECKPOINT — backup/restore + single-use approvals

- `download_backup` now carries attachment blobs (blobs/<sha[:2]>/<sha>) and a completeness
  block; `test_backup_restore.py` (5) proves owner-only access, the archive contents, a restore
  into a fresh store (records, supplier, quotation, email, 1 MiB attachment byte for byte),
  credential-free exports and tamper detection.
- `ai_bridge/approvals.py` gates delete_rfq, restore_rfq and every email dispatch tool with a
  single-use approval bound to client/tool/target/params, decided only by the owner session.
  `test_approvals.py` (10) covers refusal, embedded-instruction attacks, owner exemption,
  single use, target binding, rejection, session requirement, scope of requestable tools,
  email gating and expiry.
- Fixed while building it: `delete_rfq` could never succeed (undeclared `deleted` field that
  validate_record rejects, and an agent actor barred from archiving); the record validator still
  capped attachment manifests at 10 MiB, blocking approved larger attachments.
- Backend suite **160 OK**.

**Next unfinished task (exact):** supplier-directory isolation — add a nullable `platform` to
`suppliers` (null = shared public directory), filter `suppliers()/supplier()` and contacts by the
caller's platform grants, keep RFQ associations/quotations bound to the RFQ's platform, and add
regression tests for cross-platform search/details/contacts/reporting. Then distributed rate
limiting, P2 refinements, engineer package, docs and the release gate.

## BETA.2 CHECKPOINT — attachments accepted (Playwright + quota + revocation)

- Real-browser IndexedDB migration through the shipped `migrate.ts`/`uploadAttachment`
  (Playwright, origin http://127.0.0.1:8788): **11/11** — ar/en associations, digests, duplicate
  skip, preservation of originals, failed-item recovery, unauthorized refusal, no page errors.
  `tools/run-attachment-idb-check.sh` reproduces it; screenshot in `qa/beta2-evidence/`.
- Two production defects found only by that path and fixed: `X-RFQ-SHA256` was not exposed to
  browser JS (no client could verify a download), and HEAD was not allowed on the blob route.
- Quota is reserved atomically and refunded on a failed commit; `test_27` proves a credential
  revoked mid-stream discards the upload and leaves no staging file; `test_28` proves two
  concurrent uploads under a one-file quota yield exactly [201, 429].
- test_transfers 28/28, backend suite 145 OK.

**Next unfinished task (exact):** data protection and isolated backup restoration — owner-only
full backup, ordinary exports free of credentials, and a restore into a fresh store verified
record by record with attachment digests. After that: sensitive-operation approvals, supplier
directory isolation, distributed rate limiting, P2 refinements, engineer package, docs, release.

## BETA.2 CHECKPOINT — transfer authorization revalidation (section 1.D)

- The upload route re-resolves the bearer credential and re-checks record/platform authority
  **after** the body streams and **before** the staged bytes are committed; a revocation, disabled
  client, narrowed platform or armed kill switch during a transfer discards the temp file.
- `ai_bridge/test_transfers.py` now 18/18: concurrent redemption (exactly one 201, one 403),
  traversal/unsafe/reserved filenames, overlong name, invalid content type, ticket bound to the
  requesting client, kill switch after issuance (503, nothing stored, unspent ticket still valid
  after release), empty slot 404 - on top of the size/roundtrip/quota/expiry cases.
- Full backend suite **135 OK**. Frontend wiring and IndexedDB migration remain unstarted.

## BETA.2 CHECKPOINT — large attachment transfers (>= 25 MiB)

- Dedicated streamed transfer routes, no global body-limit change: `POST /api/ai/attachments/tickets`
  (120 s single-use ticket bound to client, RFQ, slot, name, content type and exact size),
  `POST /api/ai/attachments/upload` (raw octet-stream, streamed to a staging file, hashed while
  streaming, renamed under its digest only after the SHA-256 matches), and
  `GET /api/ai/attachments/blob/{rfq}/{lang}/{slot}` (record-authorized download).
- Quotas: `RFQ_ATTACHMENT_MAX_BYTES` (default 26 MiB) and `RFQ_ATTACHMENT_DAILY_QUOTA`
  (default 200 MiB per client per UTC day), both checked at ticket time and again while streaming.
- `ai_bridge/transfers.py` + `Attachments.commit_stream/blob_path`; the 256 KiB JSON cap is
  untouched, and the MCP `upload_attachment` path still serves small files.
- Evidence: `ai_bridge/test_transfers.py` 12/12 against a live bridge - 4 KiB, 1/5/10/25 MiB
  byte-for-byte roundtrip with matching SHA-256, above-maximum 413, single-use ticket, expired
  ticket, digest mismatch leaves no record, body-over-ticket 413 with no `.part` left, cross-platform
  ticket and download refusals, missing scope, missing bearer, daily quota 429, MCP path intact.
  Full backend suite **129 OK**.
- Not claimed: direct ChatGPT binary transfer (needs a real eligible account), browser IndexedDB
  migration (still only the existing JSON path), MIME sniffing beyond extension/content-type
  validation and the PDF/office magic-byte check already in `validate_type`.
**Next unfinished task (exact):** P1 secure large attachments (>= 25 MiB, dedicated streaming
transfer, quotas, SHA256, byte-for-byte ZIP integrity), then data protection/backups, approvals,
rate limits, engineer package and the full acceptance gate. The protected-path review itself is
complete for this build: see

- **Beta.2.1 (published 2026-12-13T13:52Z):** independent-review P0s closed — MCP deletion approval, exact attachment binding, export policy for all five formats, PDF statistics scope; docs corrected; engineer package self-contained. Commit `979f7c6`.
