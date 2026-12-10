# Independent whole-feature review — local RFQ MCP

## Security findings summary

| Confirmed security severity | Findings |
|---|---:|
| Critical | 0 |
| High | 0 |
| Medium | 0 |
| Low | 0 |

No confirmed exploitable vulnerabilities found in the reviewed scope. The two findings below are functional/specification and verification-pipeline defects, not authentication bypasses. Dependency advisory coverage, antivirus, Windows ACLs and remote-production security are **UNVERIFIED**, not clean certifications.

## Explicit verdicts

- **Spec: FAIL.** The write-lock requirement is not implemented for editable controls/selection, and the final acceptance pipeline cannot recognize its own successful backend receipt. Core local intake/review behavior otherwise has substantial passing source/evidence support.
- **Quality: CHANGES_REQUIRED.** Address F1 and F2 before whole-feature approval. Neither requires changing the frozen API or expanding external scope.
- **Delivery/readiness: UNVERIFIED.** The historical integration attempt failed cleanup; a separately retained fresh integration receipt is now green, including restart and cleanup on its second attempt. The latest final collector receipt nevertheless remains false because of F1. User-ready runtime initialization and release acceptance remain outstanding by the supplied context.

Review date: December 6, 2026. Root for every relative path below: `E:/ux/ui/rfq-shadcn-admin/`.

## Scope and provenance

Reviewed the binding task brief, implementation plan and referenced design; the v6-relative review diff; backend server/store/CLI/tests/receipt writer; dashboard integration, preview projection and existing preview/sanitizer/storage path; launcher and acceptance/package gates; and the retained backend/UI/integration receipts, including the later cleanup-green integration receipt and final collector rejection. All **18** files in `.superpowers/sdd/rfq-ai-mcp/review-source-sha256.json` matched their recorded SHA-256 at inspection. Backend receipt source bindings also matched current source. Hashing and read-only receipt interpretation were performed; **no tests, services, builds, package installs or external requests were run** by this reviewer.

Source integrity is not runtime proof. Browser/integration receipts do not themselves include the same per-source bindings as the backend receipt; they are retained observations associated with this review package, not independent attestation that every current byte was exercised. No shared source files were changed.

## Required changes

### F1 — Successful backend evidence always fails the aggregate receipt gate

**Priority: High (release/verification blocker). Confidence: High. Category: quality, not security.**

Locations:
- `ai_bridge/check_backend.py:53–59`: writes success as `record['passed']` and returns exit zero based on that field.
- `tools/verify-prototype.py:48–55`: includes `ai-backend-checks.json` but evaluates every receipt with `data.get('ok') is True` and requires the resulting value in the final conjunction.
- `tools/package-editor-release.py:9–17`: requires an accepted final receipt and accepted individual check receipts.
- `.superpowers/sdd/rfq-ai-mcp/review-evidence-ai-backend-checks.json:5–7,30`: actual successful backend receipt has return code zero and `passed:true`, but no top-level `ok`.

Consequently, even when integration and every other command succeed, the current final verifier records the backend receipt as false and cannot produce a passing release receipt. The later `qa/final-verification-collector-attempt-01.json` confirms this exact condition: all 16 command exit codes are zero and source_unchanged is true, but the backend entry and overall ok are false. Read-only evaluation against the retained receipt returned `backend_receipt_passed=True` and `verifier_current_backend_receipt_ok_expression=False`; no test rerun was needed to establish the schema mismatch. This is distinct from the historical cleanup failure and will remain after cleanup is fixed.

**Requested fix:** explicitly normalize the backend receipt's `passed` field in the aggregate reader, or add a consistent `ok` field in the producer while preserving truthful historical evidence. Keep missing/false fields fail-closed. Add a small receipt-contract regression covering success, failure and missing fields; then perform the authorized fresh aggregate verification. Do not edit the historical failed integration receipt to manufacture success.

### F2 — Editing and selection remain enabled during an outstanding write

**Priority: Medium. Confidence: High. Category: specification/data-loss risk, not security.**

Locations:
- Binding requirement: `docs/superpowers/plans/2026-12-06-rfq-ai-mcp.md:50` says to lock controls during a write.
- `src/features/rfq/ai-review.tsx:222–233`: `run` marks `busy`, but only prevents another `run` invocation.
- `src/features/rfq/ai-review.tsx:235–248,561–565`: row selection does not check/disable on `busy`.
- `src/features/rfq/ai-review.tsx:649–668,678–721,768–772`: editable text/date/platform/contact/reason controls have no busy disabling or equivalent guarded change handlers.
- `src/features/rfq/ai-review.tsx:249–259,268–278`: successful write responses unconditionally replace the selected proposal/draft and, for review, clear the reason.

A user can save draft A, continue typing while the PATCH is in flight, and have those newer local edits silently replaced when the earlier response executes `setDraft(structuredClone(p.data))`. The user can also switch to proposal B during a write and be returned to A by its delayed response. The server revision checks still prevent stale server mutations, but they do not prevent this local draft loss/context jump. The retained UI checks exercise sequential interactions and do not cover delayed-response editing/selection.

**Requested fix:** disable the detail fieldset and proposal selection while the relevant write is active, and guard selection/change handlers consistently. Alternatively scope response application to an unchanged selected id and draft generation, but still meet the explicit lock requirement. Cover delayed save/review responses with attempted typing and selection. Preserve current polling behavior that does not overwrite dirty drafts.

## Specification and security assessment by boundary

| Area | Result | Load-bearing source/evidence |
|---|---|---|
| Loopback/local-only/default-disabled | PASS for reviewed implementation | `ai_bridge/__main__.py:15–22` fixes binding to 127.0.0.1 and disables proxy trust/access logs; `store.py:94–104` rejects project-contained data directories and initializes disabled. Launcher `START-AI-REVIEW.cmd:4–18` uses separate private data and performs no installation/browser launch. Backend receipt CLI observations are disabled/unauthenticated/not published. |
| Agent versus owner capabilities | PASS | `server.py:27–45` exposes only list/get/submit/update; `server.py:76–100,130–135` separately enforces owner session versus Bearer key. `store.py:203–207,217–226` prevents agent edits of decisions and restricts review transitions. `test_bridge.py:254–256,266–277` supports denied agent-only owner access, rejected edits and revoked keys. |
| Host/Origin/CORS/CSRF/body limits | PASS in stated loopback model | `server.py:76–80,119–155,173–184`: exact mutation Origin/header, Host including preflight, conditional rejection of hostile supplied Origin, duplicate security-header rejection, credentialed CORS for configured UI origin, and streamed body cap. Owner GET without an Origin remains cookie-protected; this is not a claim that all GETs require Origin. Backend retained HTTP tests support these paths. |
| Owner bootstrap/session and token handling | PASS implementation; expiry behavior/ACLs UNVERIFIED | `store.py:132–165`: random secrets, hashed persistence, constant-time comparison, 15-minute one-use bootstrap and 12-hour owner expiry. `server.py:71–75`: HttpOnly SameSite Strict cookie; intentionally not Secure on local HTTP. `__main__.py:17–22` suppresses query/access logging. `ai-review.tsx:170–171,187–193,427–477` keeps the agent key in React memory, confirms rotation and provides clear/reveal. Client example structurally interpolates that memory token; displayed tool-output masking was not mistaken for literal source corruption. |
| Input validation, optimistic revisions and idempotency | PASS | `store.py:26–71,86–90,167–179,197–234`: strict unknown-property rejection, language/date/bounds validation, original-payload idempotency, immutable external id, parameterized transactional mutations, pending-only agent edits, revision checks, and owner edits clearing review metadata. Concurrency/state tests are present at `test_bridge.py:30–55,91–116`; retained backend receipt reports success. |
| Dashboard integration/polling | PASS except F2 | `index.tsx:210–214,1329`: additive AI view/query initialization. `ai-review.tsx:176–220`: status first, protected lists only after authentication, 3-second polling and abort on unmount; selected dirty draft is not replaced by routine inbox polling. Failure messaging does not claim successful account connection. |
| Plain text and original preview | PASS for inspected flow/retained hostile sample | `store.py:86–90` escapes descriptions; `ai-review.tsx:90–150` projects actual fields, empty missing contacts and pending publication into the original template. `public/rfq-module/assets/request-page.js:10,50–51,68–73,93–95` uses text nodes, hides verification card for review, sanitizes rich content and substitutes “Not specified,” not fabricated contacts. `safe-markup.js:9–48` provides a second allowlist layer. Retained UI check explicitly observed hostile text literal/no script execution. |
| Browser/private data boundary | PASS for reviewed integration; archive scan UNVERIFIED | Server has only its SQLite integration records and no browser-data import. Preview temporarily stores a proposal projection in a distinct localStorage key and removes it on cleanup (`ai-review.tsx:92–132`); no credential is placed there. This is not a claim that request content never touches browser storage or survives no crashes. Private runtime is outside package roots; no new ZIP was inspected. |
| Honest acceptance/delivery | FAIL gate contract (F1); other unfinished delivery UNVERIFIED | No approval/publish tool or platform/mail connector is present in reviewed paths; approval UI says not published. Final receipt/package approval cannot be claimed until F1 and the remaining delivery acceptance are resolved; the newer integration receipt is green, not the final collector. |

## Retained evidence — do not upgrade historical results

- `.superpowers/sdd/rfq-ai-mcp/review-evidence-ai-backend-checks.json:4–7,16–32`: exit zero, **six unittest invocations** including an inherited state-machine test repeated in `ValidationTests`; actual official SDK HTTP and CLI observations. Not six independent security assertions. Source hashes matched this review.
- `.superpowers/sdd/rfq-ai-mcp/review-evidence-ai-ui-checks.json:2–47`: **10/10** actual browser workflow checks recorded true; no recorded page errors or external requests. These are retained prior results, not reruns by this reviewer.
- `.superpowers/sdd/rfq-ai-mcp/review-evidence-ai-integration-attempt-01.json:2–30`: **overall false**. Protocol/browser/CSRF/restart/credential-exclusion checks passed; final owned-process/private-store cleanup check failed. Context attributes this to a transient Windows log handle and reports subsequent owned-scratch removal. Current `tools/check-ai-integration.py:134–144` contains bounded cleanup retries. The separately retained `.superpowers/sdd/rfq-ai-mcp/review-evidence-ai-integration-cleanup-green.json:2–32` now records overall true: six checks passed, including actual restart and cleanup on attempt 2. This is a new passing run, not a rewrite or upgrade of attempt 01.
- `qa/final-verification-collector-attempt-01.json`: read-only parsing of the actual retained file confirmed 16 commands with exit code zero, source_unchanged true, UI and integration entries true, backend entry false and final ok false. The initial extraction-based JSON parse failed; direct file parsing succeeded. No tests were rerun by this reviewer. The remaining collector failure is F1, not a renewed cleanup failure.

## Qualifications and acceptance conditions

- Before approval: fix F1/F2, retain a fresh fully passing final aggregate tied to updated source, and finish the planned source/dist/release-byte and secret-exclusion checks. This reviewer did not rerun or authorize reruns.
- User-ready store/service is not initialized in the reviewed context. Verify disabled intake and private owner-file existence without exposing its code; do not seed user-ready data with synthetic proposals.
- Windows inherited private-directory ACLs, clock-advanced bootstrap/session expiry, crash-leftover preview projections, load/rate limiting, installed dependency advisories, complete-repository secrets scanning and antivirus remain unverified. No inference of a vulnerability is made merely from these missing layers.
- Same-local-user filesystem compromise is outside the agreed authentication boundary. Port-shared browser cookies and plain loopback HTTP are not a remote-production authorization design.
- No ChatGPT account, tunnel, external hosting, publishing, mail or production-security acceptance was tested or claimed. No external sources were fetched and no dependencies were installed during this review.

Only this requested report was written. Review each proposed fix before applying; no implementation patch has been applied by this reviewer.
