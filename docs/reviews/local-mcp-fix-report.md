# F1/F2 bounded fix wave

## Outcome
Implemented the backend aggregate READER adapter (producer/API unchanged), synchronous + native write locks, deterministic delayed REAL response UI probes, and AI-only truthful footer. Scoped verification is green. Final full aggregate is intentionally deferred to parent after independent re-review, as the brief explicitly requires; no new release approval is claimed.

## Changed source and SHA-256
- `tools/verify-prototype.py`: `16019768aa9a379b35d64154f800628cf830bba16f4961305d2eac3f116652b4`
- `tools/test-receipt-contract.py`: `1786db33cc8af73697c19fb0010e472f377aece61df5ed97ecbc5a8c904d74f5`
- `src/features/rfq/ai-review.tsx`: `60c88969d6e99ce0d79e538e07e9ce1725c53289e7e79e2484bc60c9a021a83e`
- `tools/check-ai-review.mjs`: `199443b72c3da5e1896aaf6a23cce340167e50d4898905b1cc3e549a42d98941`
- `src/features/rfq/index.tsx`: `eb8c10714fcc26e1ea2bb482d24e41d98fea08da91414ed8dc4f581b7f83c28d`

The new tools test is automatically included by the collector's recursive tools input inventory, and its command is now first in the aggregate command list (17 commands total).

## F1 contract
Only `ai-backend-checks.json` accepts `passed is True`. It additionally requires integer returncode zero, CLI passed/stopped exactly true, bootstrap logging exactly false, and complete equality to an independently enumerated recursive ai_bridge Python hash map. A supplied contradictory `ok` cannot pass. Every other receipt still requires `ok is True`; advanced-editor also requires fixture false. Missing, false, numeric-boolean substitutes, contradictory flags, source-map omissions/extras/mismatch and ordinary reports are exercised by two unittest methods with subcases.

## F2 and real delayed-response evidence
`inFlight.current` is set synchronously before dispatch and cleared in finally. Row selection and every draft/reason change handler guard it. Native disabled fieldset covers editable details and decision note; proposal buttons disable during operations. Internal applySelection stays separate so explicit Reload Saved works inside run. Polling's existing non-overwrite behavior was not changed.

The browser intercepts one actual review POST and one actual PATCH using route.fetch(), asserts the real HTTP status 200, holds the actual response while attempted fill/typing/other-row clicks occur, checks all field values and selected heading unchanged, waits 3100ms across polling, and releases/awaits the handler in finally. No replacement backend JSON. After release: actual server readback verifies approval, updated title, pending_review decision invalidation, reviewed_at null and review_note empty string; explicit Reload Saved discards a local edit and applies saved API data. Rejection and subsequent selection work. Error unlock is covered structurally by finally, not a dedicated induced-error UI probe.

## Commands and observed exits
Initial chained scoped verification ran unit tests, Prettier write, TypeScript, scoped ESLint, scoped Prettier check and Vite build successfully before integration returned 1 on a harness issue. Build shipped dist successfully (3912 modules); existing >500kB chunk advisory only. Prettier repository ignore rules omit tools MJS from formatting; node syntax/ESLint still run on it.

Four actual `python tools/check-ai-integration.py` invocations returned 1, 1, 1, 0 respectively. The initial failures were test-harness synchronization/contract assertions, not a reproduced product RED: first removed the route before fulfillment completed; second sampled enabled before refresh/finally; third expected null rather than the existing API's empty review_note string. Raw failed UI/integration receipts are copied byte-for-byte under fix-wave-first-*, fix-wave-second-*, fix-wave-third-* in this folder. Historical attempt-01 files were never edited. Final integration: real official SDK initialization/four-tool discovery/two submissions/idempotency, browser UI, origin/CSRF refusal, actual restart, generated-secret exclusion and owned temporary cleanup all pass. Cleanup needed 2 attempts.

Final checks (fresh):
- `python tools/test-receipt-contract.py` => exit 0
```text
test_backend (__main__.ReceiptContract.test_backend) ... ok
test_normal (__main__.ReceiptContract.test_normal) ... ok

----------------------------------------------------------------------
Ran 2 tests in 0.001s

OK
```
- `node node_modules/typescript/bin/tsc -b` => exit 0
```text

```
- `node node_modules/eslint/bin/eslint.js src/features/rfq/ai-review.tsx src/features/rfq/index.tsx tools/check-ai-review.mjs` => exit 0
```text

```
- `node node_modules/prettier/bin/prettier.cjs --check src/features/rfq/ai-review.tsx src/features/rfq/index.tsx tools/check-ai-review.mjs` => exit 0
```text
Checking formatting...
All matched files use Prettier code style!
```
- `node --check tools/check-ai-review.mjs` => exit 0
```text

```

## Read-back and boundaries
- UI receipt: ok=True, 12 checks; page errors=[], external requests=[].
- Integration receipt: ok=True, 6 checks.
- Port 8791 free after owned cleanup: True. Existing preview on 8788 was reused, not started or stopped by this worker.
- All 14 non-owned baseline-mapped source files unchanged: True. No backend modifications, installs, accounts, commits, or persistent processes created.
- Historical receipt SHA-256 at completion (not pre-run attestation): {"qa/final-verification-collector-attempt-01.json": "a4e0d57a243bd4b9b262a11f3da3893bd6b2e5e9d9878441a4c9099336e6e0ed", "qa/ai-integration-attempt-01.json": "40e6654ba00bc159ad3b2cd88792225e94907f70d986529078b2af8238c54960"}.
- Fresh UI SHA-256: 02d948272b17711475a8cb2ccae078745ec91406f7dddafc10583571548fcea9.
- Fresh integration SHA-256: 27893a4d050277eeb41869590b55eb001fd53549d4385eb3bd7602f6f7694924.

## Remaining acceptance
Independent scoped re-review and parent's full aggregate remain required. No full-aggregate, release, personal-account or platform-publishing claim. No strict RED/GREEN claim. This worker used batched helper calls; the 20-call budget was exceeded if nested patch/terminal helper invocations are counted individually (not hidden as top-level calls). Report this execution-discipline deviation rather than treating batching as budget compliance.
