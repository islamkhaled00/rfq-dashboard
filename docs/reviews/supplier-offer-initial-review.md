# Supplier offers — initial scoped review and observed correction

The independent read-only source review returned **changes required** for one medium data-integrity blocker, with no confirmed exploitable security vulnerabilities in its bounded scope. Dependency advisories, production authentication and external platform integration were outside that review.

## F1 — failed refresh did not block writes

After a valid initial load, corrupting local storage and requesting local refresh surfaced an error but did not set the persistence-blocked flag. A subsequent offer write could replace the unreadable value with in-memory data. The added real-browser observer reproduced the enabled archive button before the product fix: `qa/offer-actions-review-refresh-red.json`. The original candidate and its manifest were preserved separately; this was a behavioral assertion failure, not a browser bootstrap failure.

The correction sets `persistenceBlocked=true` on failed local reread. The same browser helper then passed: controls disabled, corrupt bytes untouched, and a successful reread of repaired synthetic data re-enabled writing. Current observations are in `qa/offer-actions-checks.json`; the final release collector binds their hashes to current source and dist.

## F2 — aggregate reload limit

The review additionally identified a source-level size-limit gap: a successful write could exceed the parser's 6,000,000-character aggregate limit if browser quota allowed it. This was not claimed as a browser-confirmed failure. Offer persistence now serializes through `serializeSupplierOfferRecords`, invoking the same `parseStoredRecords` before storage or React state changes. A unit test accepts 5,999,000 characters and rejects an edit growing past 6,000,000 while retaining the original input.

## Review boundaries

The original review also checked composite identities, unchanged parent/other offers, demo role transitions and original request rules. It did not rerun the browser/compiler suites. The parent executed those checks separately. Any subsequent scoped approval is recorded separately and does not replace this initial rejection. MCP/owner-review/editor sources remain protected by a source inventory; no new end-to-end MCP integration claim is made.
