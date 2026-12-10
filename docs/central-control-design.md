# Central RFQ control-plane design — approved scope

Accepted baseline: verified v14 (8795), never the rolled-back v15. User approved explanatory image v2 and explicitly requests transfer first, portable editor/preview next, then changes in a new reversible version. Reports and actual PDF/Excel exports must remain.

## Files and boundaries
Root: `E:/dvp made in egypt/RFQ-Desk`. Existing unrelated contents of the parent remain untouched. `versions/v14-baseline` is a byte-verified immutable extraction; `versions/v16-central` is the only dashboard implementation target. `editor-preview` is a separate engineer deliverable. Releases go in `releases`. Do not copy private owner state, environment secrets, browser data, node_modules or Git metadata. Existing installed dependencies may be linked in the development version only, without installation.

## Product behavior

**User amendment — preserve synchronization unchanged:** Retain the existing synchronization/reload control, status display and behavior from accepted v14. Do not remove, rename, replace it with publishing, or claim a new live connection. Include an explicit unchanged-sync regression check in v16 acceptance.

- Group navigation into operations (home, requests, approvals, recoverable bin) and connections/monitoring (AI/MCP, platforms/API, reports). Hide retired supplier-quote/archive/mail UI without deleting their stored fields or history. One full-page primary editor and viewer; advanced filters progressively disclosed.
- Keep report metadata/query/exports and the actual download workflows. No fake publish statuses or invented platform dates.
- AI/MCP remains separately authorized from owner review. Agent may submit/edit pending drafts and read status, never approve or delete/publish directly. Each explicit editor save must create an exact new revision awaiting review, notify the owner, and invalidate prior approval. Review binds exact content snapshot and selected target IDs. Manual and AI drafts share the review/workspace path. Owner can review selected/all pending snapshots with a confirmation listing their targets. Changes in a reviewed snapshot invalidate pending authorization.
- No real platform connector, LLM account, mailbox or deployment is authorized here. Provide a central authenticated API/adapter contract; unconfigured target operations remain visibly blocked, never successful. Existing secure MCP transport is retained and exercised. Live permissions/API integration must be installed and tested by the engineer before real distribution.
- Platform deletion/withdrawal is a distinct owner-approved operation; local recoverable bin preserves documents/files. No permanent deletion or automatic archival/expiration cleanup. Existing single-tab and local-vs-server storage limitations must remain disclosed.

## Portable editor/preview acceptance
One host workspace with editor/preview switching, using actual v14 embedded assets rather than a visual imitation. Arabic/English, local assets, shared sanitizer, correlated save ACK, all original fields/tools and genuine attachment persistence. Host adapter is draft-save only and cannot publish. Engineer receives code, license, integration contract and runnable local example. Test actual browser edit/save/view/reload and byte integrity; do not claim target WordPress/backend compatibility before integration.

## Bounded execution
One parent implementation stream plus one isolated editor-package child, using inherited model (no provider/model change). Child max 20 actual tool actions / 15 minutes, one scoped repair if essential. Parent implements frontend and the smallest owner-only revision API using existing stack, with focused unit/runtime tests and PDF/Excel regression. Reserve verification and packaging, no review fan-out by default. Stop and consult for installs, paid services, private account access, live platform writes or an infrastructure/security boundary expansion. Preserve incomplete evidence rather than fabricate successful transport.

## Independent gates
G1 migration: current receipt binds all 767 v14 files and original remains. G2 portable package: runnable artifact, real browser tests, verified ZIP. G3 central candidate: saved edits -> revision/review/notification, owner-only approval, disabled unconfigured distribution, seven retained navigation destinations and working report exports. G4 release: verified source/build/receipt/ZIP, easy launcher choice back to baseline; no automatic browser-data migration or destructive rollback.
