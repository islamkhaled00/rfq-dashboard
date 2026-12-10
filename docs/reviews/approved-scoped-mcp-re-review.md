# Scoped re-review — completed F1/F2 fix wave

## Explicit verdicts

- **F1: ADDRESSED.** The backend receipt adapter resolves the `passed`/`ok` mismatch without weakening ordinary receipts or changing the backend producer/API.
- **F2: ADDRESSED.** Synchronous handler guards and native disabled controls prevent the reviewed in-flight editing/selection loss scenario. Retained delayed actual-response checks cover PATCH and review POST across polling.
- **Spec: PASS — scoped F1/F2 fix requirements.** This supersedes the original review's two implementation findings, not its unfinished release/runtime qualifications. **Whole-release acceptance: UNVERIFIED.**
- **Quality: APPROVED — this fix delta only.** No new load-bearing breakage or confirmed exploitable security vulnerability identified in the delta. This is not a whole-application or production-security certificate.

## Scope and integrity

Root: `E:/ux/ui/rfq-shadcn-admin/`. Review date: December 6, 2026.

Read `.superpowers/sdd/rfq-ai-mcp/fix-wave.diff`, `fix-wave-source-sha256.json`, `fix-wave-report.md`, and both requested rereview receipts. Independently hashed current files: all **five** fix-map files matched; all **14** original-map files outside this delta remained unchanged, including the backend. The parent supplied the reconstruction provenance for the before-bytes; this reviewer did not independently reconstruct that baseline again. Scope is the completed five-file delta, with prior review conclusions inherited for unchanged code.

No tests, services, builds, installs or external calls were run by this reviewer. Only this requested report was written. Original failed records and the prior review were not modified.

## F1 — receipt schema adapter

**Status: ADDRESSED. Confidence: High.**

Load-bearing locations:
- `tools/verify-prototype.py:14–30`: `report_ok` special-cases only `ai-backend-checks.json`. It requires `passed is True`, integer returncode zero (not a boolean), smoke passed/stopped exactly true, bootstrap logging exactly false, and exact equality to a nonempty expected source map. A supplied contradictory `ok` fails. Other reports still require `ok is True`; the advanced-editor fixture exclusion remains intact.
- `tools/verify-prototype.py:33–35,45,73–75`: independently enumerates backend Python hashes, adds the receipt-contract test command, and invokes the adapter during final collection.
- `tools/test-receipt-contract.py:12–44`: source covers the successful legacy backend shape, missing/false fields, numeric boolean substitutes, contradictory flags, source-map omissions/extras/mismatch, normal receipt rules and advanced-editor fixture handling.

The new reader accepts the successful backend producer's actual schema rather than requiring a nonexistent top-level `ok`. It does not rewrite historical evidence or relax the frozen HTTP/MCP contract. The current producer remains unchanged. Recursive expected-source enumeration is compatible with the currently flat backend source layout; any later addition of nested backend Python modules must keep producer and consumer hash inventories aligned or fail closed.

`fix-wave-report.md:28–55` reports two receipt-contract unittest methods passing and fresh TypeScript, scoped ESLint/formatting and Node syntax checks succeeding; its build result is described at lines 23–24. Those are worker-reported execution results, not reruns by this reviewer. The parent full aggregate has **not** yet been run for this fix wave; adapter correctness is not represented as a completed final release gate.

## F2 — in-flight edit and selection lock

**Status: ADDRESSED. Confidence: High for the reported success paths; induced-error UI unlock remains unexecuted.**

Load-bearing locations:
- `src/features/rfq/ai-review.tsx:167,223–240`: `inFlight` is set synchronously before dispatch, rejects concurrent `run`/selection calls and clears in `finally` alongside `busy`. The ref closes the pre-render window that a state-only busy check leaves.
- `src/features/rfq/ai-review.tsx:242–255,300–311`: internal `applySelection` is separate from user selection; bilingual and other draft handlers guard the same synchronous ref.
- `src/features/rfq/ai-review.tsx:578,626–640,640–814`: proposal buttons disable while busy, explicit reload uses internal selection within its own guarded operation, and the disabled fieldset contains editable details, preview/save and decision controls. The reason change handler also guards `inFlight` at line 781.
- `tools/check-ai-review.mjs:18–59,75–78`: obtains the real response through `route.fetch()`, requires HTTP 200, delays fulfillment, attempts edits and another proposal selection, compares values/heading, waits 3100ms across polling, then releases and awaits the handler in `finally`. No fabricated backend response replaces the actual write. Subsequent checks verify unlock, server readback, decision invalidation and explicit reload.

This closes the original lost-keystroke/context-switch route while preserving polling's non-overwrite behavior. Separating internal reload selection avoids the new synchronous user-selection guard blocking the intended reload result. Error unlock is structurally covered by `finally`; no dedicated induced-error browser probe was executed, so that behavior is **UNVERIFIED dynamically**, not claimed tested.

## Other delta and evidence

- `src/features/rfq/index.tsx:1600–1609`: AI-only footer now says local MCP/server review without platform publication. Other views retain their prior prototype wording. No new connection or publishing claim is introduced.
- `.superpowers/sdd/rfq-ai-mcp/rereview-evidence-ai-ui-checks.json:2–55`: overall true, **12/12** checks true, including delayed real POST/PATCH locks; errors and external-request arrays are empty. File SHA-256 independently matched the worker report: `02d948272b17711475a8cb2ccae078745ec91406f7dddafc10583571548fcea9`.
- `.superpowers/sdd/rfq-ai-mcp/rereview-evidence-ai-integration-checks.json:2–32`: overall true, **6/6** checks true, including actual restart and private QA cleanup on attempt 2. File SHA-256 independently matched the worker report: `27893a4d050277eeb41869590b55eb001fd53549d4385eb3bd7602f6f7694924`.
- These receipts record retained successful runs, not fresh reviewer execution. They do not contain a complete per-source attestation themselves; current source hashes and the worker provenance provide the separate binding context.
- `fix-wave-report.md:26,66–67` explicitly preserves three intermediate harness failures and reports their causes. They are **not behavioral RED evidence**, and this review does not relabel or erase them. It also discloses a worker nested-call budget overrun; that execution-discipline deviation is not concealed as compliance and is not, by itself, a new source-code defect.

## Remaining release/runtime qualifications

1. **Final aggregate: UNVERIFIED for the fixed source.** Parent must run the complete collector after this review and retain a genuinely passing, source-bound receipt. Neither historical command success nor these scoped receipts substitutes for that result. Preserve the earlier false collector and failed cleanup records.
2. **Release artifact: UNVERIFIED.** Finish current source/dist/ZIP byte binding, secret/private-runtime exclusion, previous-release preservation and preview/setup delivery gates before claiming release completion.
3. **User-ready service/store: UNVERIFIED/not initialized in the supplied context.** Verify default-disabled intake and private owner-file existence without exposing the code or seeding synthetic requests in the user store.
4. Inherited qualifications remain: local same-user threat model only; Windows private-directory ACLs unverified; clock-advanced bootstrap/session expiry, crash-leftover projections, dependency advisories, full-repository secrets scanning, load/rate limiting and antivirus are not certified here.
5. No ChatGPT account, tunnel, remote hosting, platform publication, mail or production authorization was configured or accepted by this review. Backend security conclusions remain bounded to the unchanged source and original retained evidence.

**Disposition:** approve this completed fix wave; no further source change is requested by this scoped re-review. Continue with the parent's outstanding final aggregate and delivery/runtime gates, without claiming they already passed.
