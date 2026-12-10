# Platform Reports Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use executing-plans to implement this plan task-by-task. One inline execution stream is approved; no fan-out.

**Goal:** Deliver the approved local fourteen-platform reports page with genuine filtered XLSX and individual Arabic PDF downloads.

**Architecture:** Keep reporting catalog/query/exports/UI separate. Extend stored records with optional reporting metadata, leaving existing requests, approval, offers and editor intact. Use a clearly labelled in-memory demo dataset to exercise unconnected platforms; never attribute the old three demo portals to real countries.

**Tech Stack:** Existing React/TypeScript/Vite/Zod/Vitest/Playwright. User-approved ExcelJS 4.4.0, jsPDF 4.2.1, Amiri Regular OFL font downloaded locally. Existing cached pnpm 12.23.0, scripts disabled, store on E:.

**Spec:** docs/superpowers/specs/2026-12-07-rfq-platform-reports-design.md

## Global Constraints

- Approved isolated copy E:/ux/ui/rfq-reports-admin; branch feat/platform-reports. Preserve original v9 source, dist and archive.
- No live platform API, personal browser, owner session, private MCP store, email or paid service.
- Real XLSX; real downloaded PDF, not CSV or a print-dialog substitute. No external export services or runtime CDN.
- Missing references/dates/platform mappings remain unknown. Nonconnected is not a confirmed zero.
- Default monthly basis is publication; expiry also supported. Original storage limit and original request rules remain.
- One implementation stream. Checkpoint by 16:14 Egypt local time on 2026-12-07, with final ten minutes reserved for QA/cleanup/report. Stop and ask if a new dependency/infrastructure or broader scope is required.

## Files and interfaces

- `src/features/rfq/reports/query.ts`: catalog, ReportingMetadata, ReportRow, ReportFilters, `toReportRows(records, now)`, `queryReports(rows, filters)`, `summarizeReports(rows)`, date boundary and search logic.
- `src/features/rfq/reports/demo.ts`: `makeReportDemo(now): RfqRecord[]`; labelled artificial rows spanning catalog and sectors, never persisted.
- `src/features/rfq/reports/exports.ts`: `makeWorkbook(rows, context): Promise<Uint8Array>` and `makeRequestPdf(row, context): Promise<Uint8Array>`; context includes language, timestamp, period/filters, source and timezone. Lazy imports to avoid loading export libraries before needed.
- `src/features/rfq/reports/index.tsx` and `reports.css`: reusable filtered report view and selected-record preview, summaries and matrix drilldown, 10-row pagination, export busy/error states.
- Minimal integration in `model.ts`, `request-lifecycle.ts`, `index.tsx`; add navigation item/view and pass records, language and persistence disclosure. Do not refactor the shell.
- Tests: `reports/query.test.ts`, `reports/exports.test.ts`, `tools/check-platform-reports.mjs`; `qa/platform-reports-*.json` and real exported artifacts.
- `tools/verify-platform-reports.py`: focused source/build/report binding, existing UI/offer/editor regression reuse, dependency audit results qualified separately.

## Task 1 — prerequisite and compatibility snapshot

- [x] Inspect current model, preview, manifest, installed tools, disk and branch.
- [x] Obtain specific user consent for ExcelJS/jsPDF/Amiri and dependencies.
- [x] Create separate current-source copy and feature branch; preserve original node_modules.
- [x] Install using matching existing pnpm, frozen original lock then exact approved additions; disable install scripts.
- [x] Download Amiri Regular and OFL license under public/fonts/amiri.
- [x] Snapshot protected source inventory and original project inputs. Record dependency audit without claiming deprecation equals vulnerability.

## Task 2 — query/data compatibility (RED → GREEN)

- [x] Write tests importing query module before implementation. Examples:
```ts
expect(reportPlatforms).toHaveLength(14)
expect(queryReports(rows,{...defaults,platform:'made-sa',sector:'electrical',temporal:'current'}).map(r=>r.id)).toEqual(['EXPECTED'])
expect(toReportRows([legacy],now)[0].reference).toBe('')
```
- [x] Observe missing-module RED and retain it.
- [x] Implement explicit catalog, validated dates, distinct published/current/expired/closed/unknown states, date basis/month/range and reference/sector matching; counts derive from filtered rows.
- [x] Add optional metadata schema using shared `reportingMetadataSchema` and inferred type; test old/new storage round-trip and invalid metadata rejection without changing old rules.
- [x] Run Vitest and compiler; retain real output.

## Task 3 — real export buffers (RED → GREEN)

- [x] Add export tests for workbook rows/source/filters, literal formula-like strings, valid PDF header and Arabic font use.
```ts
const bytes=await makeWorkbook(rows,ctx)
const workbook=new ExcelJS.Workbook();await workbook.xlsx.load(bytes)
expect(workbook.worksheets[0].rowCount).toBeGreaterThan(rows.length)
expect(typeof workbook.worksheets[0].getCell('B8').value).toBe('string')
```
- [x] Implement using local modules only, formula-like data as plain cell strings. Include all filtered rows, not page slice.
- [x] PDF uses text only with embedded Amiri, wrapping/page breaks, metadata and selected request; no HTML/image/network fetch except local font.
- [x] Validate XLSX by reopening it and PDF by real browser download plus rendering inspection; do not label header-only validation visual acceptance.

## Task 4 — page and minimal integration

- [x] Integrate the new view into desktop/mobile navigation while preserving RFQ Desk identity.
- [x] Current-record and explicit demo modes, unconnected source states, month/range/basis and composite filters, reference search, counts, matrix drilldown and paginated results.
- [x] Individual preview and PDF; filtered XLSX with busy/error states. Preserve exact identifiers in output and escape text through React.
- [x] Compiler/ESLint/Prettier, then isolated candidate production build.

## Task 5 — browser acceptance and handoff

- [x] Exercise Arabic/English and mobile/desktop, light/dark, defaults and blank states, electrical/Saudi/current example, month basis changes, reference query, reset, drilldown and pagination.
- [x] Download and reopen actual workbook; ensure beyond-page rows and plain text safety. Download selected PDF, verify selected ID and inspect Arabic rendering using available browser/PDF tooling.
- [x] Compare original request data before/after reporting, old storage load, missing metadata and old request/editor/offer workflows. No private MCP writes.
- [x] Run protected asset/function guards; bind current source, tested dist and structured results. Preserve failures, report unsupported/unrun checks honestly.
- [x] Publish only tested candidate to local preview, retain v9 dist and ZIP, verify readback. New ZIP with source, dist, fonts/licenses and real QA evidence. Close only owned disposable QA/browser processes.

## Self-review

The tasks cover catalog, missing-data semantics, monthly basis, all filters, counts, per-request PDF and full-result XLSX, local persistence compatibility, language/theme/mobile, safety and packaging. Export implementation is contingent on real buffer and Arabic rendering gates, not mere library installation. User already approved inline implementation; no additional generic plan approval is required.
