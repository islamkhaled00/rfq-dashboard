# Central control implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: executing-plans / isolated subagent-driven-development. Source is an artifact candidate, not a Git branch; no commits or merge are requested.

**Goal:** Move the accepted project safely, ship a portable actual editor/viewer, and implement the approved simplified AI/review control surface without losing exports or faking live connections.
**Architecture:** Immutable v14 snapshot plus v16 candidate. Keep canonical language documents and original iframe renderer. Reuse owner/MCP authentication and SQLite review store for immutable revision snapshots; distinguish UI-local request data from actual backend decisions. Disconnected outbound targets fail closed.
**Tech Stack:** Existing React/TypeScript/Zod, Python MCP/Starlette/SQLite, installed Node/Playwright/Vitest only.
**Spec:** `docs/central-control-design.md` (approved conversation/image v2).

## Global Constraints

**User amendment — preserve synchronization unchanged:** Retain the existing synchronization/reload control, status display and behavior from accepted v14. Do not remove, rename, replace it with publishing, or claim a new live connection. Include an explicit unchanged-sync regression check in v16 acceptance.

No originals, parent-existing ZIPs, private owner profiles or live sites modified. No installs/new paid services. Preserve report query/PDF/XLSX and embedded editor/preview assets and licenses. Retired UI does not erase historical records. v15 features stay out unless explicitly part of accepted v2 design. No production-ready or live publishing claim.

### Task 1: physical migration
- [x] Verify v14 ZIP SHA `be9014cdee2ded9e04666e33705d8d8b3cd23c75fdfec4cad4715c3f4a7256db`.
- [x] Extract and compare every member to `versions/v14-baseline`; copy archive to releases and retain exact file manifest in `docs/migration-receipt.json`.
- [x] Create physical copy `versions/v16-central`; link installed dependencies in candidate only.

### Task 2: portable editor + preview
Files: create only `editor-preview/**`, `releases/RFQ-Editor-Preview-v1.zip`.
- [ ] Implement actual original editor and preview in one host workspace; inspect `embedded-workspace.tsx`, `tools/embed-workspace-context.js` and `tools/embed-storage.js` contracts first.
- [ ] Use exact source/source-window/origin/token ACK; host adapter save returns pending draft and cannot publish. Keep files local to the package and save original field contents and both languages.
- [ ] Browser check `editor field fill -> explicit save -> host ACK -> preview -> reload` in AR/EN 1440/390; genuine slot-2 ZIP persists/downloads. Record remaining platform integration gaps.
- [ ] Package source/assets/docs/QA/license, verify ZIP bytes and report file hashes.

### Task 3: central revision/review seam
Files: candidate `ai_bridge/central.py`, `ai_bridge/server.py`, `ai_bridge/test_central.py`; frontend `central-api.ts`, `central-review.tsx`, `index.tsx`.
- [ ] RED: owner session/Origin/review-header mandatory; agent cannot approve/distribute; revisions invalidate approvals; target set bound; selected batch stale conflict rejects; unconfigured publication never success.
- [ ] Reuse backend guards on `/api/ai/central/...` and private SQLite directory; preserve existing MCP tools. Keep central draft API separate from actual platform connectors. Read/write immutable draft snapshots, notifications, owner approvals and blocked distribution results. No URL or credentials from agent payload.
- [ ] Frontend explicit request save synchronizes current document snapshot to configured backend before canonical success if a managed server review is required; show offline/unsynchronized limitations honestly. One shared editor for locally received and AI-submitted drafts, not a duplicate JSON editor.
- [ ] Owner-only review UI lists exact revisions and selected platform targets with confirm/cancel; read back decisions; body/target edits force pending. Rendering sanitizes source HTML; unconnected publishing remains disabled/blocked and does not modify remote state.

### Task 4: simplify and preserve workflows
Files: candidate `index.tsx`, small central shell CSS; original reports untouched except additional connected metadata where needed.
- [ ] Seven grouped destinations: home, requests, approvals, bin, AI/MCP, platforms/API, reports; settings secondary. Remove supplier/archive/mail shortcuts without deleting their old fields, documents or archives.
- [ ] Compact summary and reference/platform/status core filters; advanced original temporal controls collapsed. Keep primary workspace full-page and direct row actions; no nested publishing paths.
- [ ] Notifications on saves/decisions and full review event history. Local/remote bin distinction explicit; no pretend remote deletion.

### Task 5: verify and ship
- [ ] TypeScript, lint, formatting, full units; actual isolated UI editor/preview/review, notifications, no-auto-publish, bin/restore, original PDF and XLSX reopened and checked.
- [ ] Test real MCP protocol with ephemeral owner state, never read existing owner file. Verify old guards/transport and no credentials in public artifacts.
- [ ] Freeze source/build; check baseline hashes and protected editor/report modules; save current receipt. Package v16 under releases; read back ZIP members/assets and keep previous ZIP. Add root launchers for baseline vs candidate and Arabic rollback instructions (separate origin, no automatic data rewrite).
