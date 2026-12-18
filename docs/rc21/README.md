# RC.2.1 — frontend provenance, stale-build guard, packaged UI and the three workbooks

Session 1 of the RC.2.1 work, on `rc21/s1`. Everything below was produced from this worktree and
verified against the **extracted** Engineer archive, not against a dev server.

Reproduce, in order:

```bash
./node_modules/.bin/tsc -b && ./node_modules/.bin/vite build     # emits dist/ + dist/build-fingerprint.json
python tools/build-rc2-packages.py --only engineer               # refuses a stale dist
python tools/build-rc2-packages.py --frontend-provenance dist/RFQ-Desk-Engineer-RC2.zip
#   unzip dist/RFQ-Desk-Engineer-RC2.zip -d /tmp/pkg && (cd /tmp/pkg && python scripts/serve-ui.py --port 8791)
#   then drive Chromium over CDP; the three downloads go to docs/rc21/excel/
python docs/rc21/excel-verify.py docs/rc21/excel                  # reopens and asserts the three books
```

## 1. The defect and the fix

`app/frontend/dist` in the RC.2 archive predated RC.2.1: `Supplier Requests` existed in
`src/features/rfq/index.tsx` and `request-type.ts` but in **no** bundle under `dist/assets`, so the
served dashboard had no Supplier Requests section and `VERSION.json` still claimed the frontend was
validated. A source grep cannot catch that class of bug — the only check that can is a comparison of
the **built output** with the **source tree it was built from**.

* `vite.config.ts` ends the build with `rc21-build-fingerprint`, which writes
  `dist/build-fingerprint.json`: the digest of `src/**` + `index.html`, the digest of every emitted
  dist file, and whether the RC.2.1 markers are really in the bundles. The digest format lives in
  `src/lib/build-fingerprint.ts` so both implementations share one definition (unit-tested,
  including a vector produced by the Python side).
* `tools/build-rc2-packages.py::frontend_provenance` refuses the Engineer build when the fingerprint
  is absent, declares another UI, or disagrees with either digest recomputed **from the packaged
  payload** — and re-checks each marker against the packaged javascript.
* `--frontend-provenance ARCHIVE` re-runs the whole guard against a finished zip or an extracted
  directory, so a recipient can check what they actually received.

Local tool output under `src/` is neither packaged nor hashed: vitest writes failure screenshots
to `src/context/__screenshots__/`, and once one existed the guard refused a package that was in fact
current (321 packaged source files against 319 at build time). The plugin and the builder share one
rule for that, and the digest is unchanged by it — which is how a change to hashing mechanics should
look.

Line endings are canonicalised idempotently in both implementations. That is not cosmetic: vite's
`index.html` contains `\r\r\n`, the archiver's `normalise()` collapses it to `\r\n`, and a single
CRLF→LF pass applied to both sides then disagrees with itself — the first version of this guard
refused a perfectly good package for exactly that reason.

## 2. Build and bundle evidence

`docs/rc21/bundle-grep-evidence.txt` holds the generated proof; the essential lines:

```
dist build: 108 bundle files, 5765887 bytes, digest f186e3345ec1d144cc4989cdf80a5fb19bbc0eeefd31350b7594e9933fdac977
  needle: Supplier Requests   -> request-lifecycle-Bf0-RlbP.js  request-pages-cMW5soka.js
  needle: طلبات الموردين      -> request-lifecycle-…  request-pages-…  search-provider-B0c3xOiy.js
  needle: /supplier-requests  -> index-DhtUDewL.js  request-lifecycle-…  request-pages-…  search-provider-…
  needle: supplier_request_list -> request-lifecycle-Bf0-RlbP.js
```

The dedicated route chunk `assets/supplier-requests-CkQVtV0A.js` is emitted too. Both the Arabic and
the English label are present, which is what the served page then renders.

## 3. The guard refusing a genuinely stale build

The stale artifact is a real pre-RC.2.1 build: a worktree at `be4fb86` (the commit before
`5156161 feat(rc2.1): supplier requests section reuses the RFQ dashboard`), built with the same
`node_modules`. It contains **no** `Supplier Requests` string and no fingerprint.

* `docs/rc21/guard-refusal-no-fingerprint.txt` — exit 1: *"the packaged frontend carries no build
  fingerprint (app/frontend/dist/build-fingerprint.json is absent) … This archive is not built."*
* `docs/rc21/guard-refusal-stale-bundle.txt` — the stale dist with the *fresh* fingerprint copied
  over it, the case where a fingerprint exists but lies. Exit 1, bundle digest mismatch plus all four
  markers reported absent.
* `docs/rc21/guard-provenance-extracted-zip.json` — the guard passing on the shipped zip: 319 source
  files, 108 bundle files, 4/4 markers.

## 4. Browser verification from the extracted package

Chrome, headless, `--remote-debugging-port`, driven by a hand-written RFC 6455 CDP client
(`docs/rc21/browser-transcript.json` records every step and measurement). No Playwright, no network,
`serve-ui.py` from inside the extracted archive.

| step | result | screenshot |
| --- | --- | --- |
| RFQ page (ar) | 8 rows, 10 columns, `dir=rtl`, `1–8 / 8`, create label `طلب RFQ جديد` | `browser/01-rfq-ar.png` |
| Supplier Requests (ar) | `/supplier-requests`, register `سجل طلبات الموردين 0`, cross-link `طلبات عروض الأسعار`, create label `طلب مورد جديد` | `browser/02-supplier-requests-ar.png` |
| create | 9 supplier fields; empty submit yields the six required-field errors; filled and saved → `حُفظت بيانات المورد.` | `browser/03…`, `04…`, `05…` |
| register after create | row `LOCAL-001`, `1–1 / 1`, same 10 columns | `browser/06-supplier-register-after-create-ar.png` |
| view | `row-preview` opens the workspace with the document-preview iframe (`audience=guest`) | `browser/07-supplier-request-view-ar.png` |
| edit | `workspace-editor` → `editor.html?record=LOCAL-001`, title and expiry saved | `browser/09-workspace-editor-attachment-ar.png` |
| attachments | `#attachment-1` in the editor iframe, `pump-spec-sheet.pdf`, saved into the manifest; the register count goes to 1 | (same shot) |
| search | `مضخات` → 1 row; `ZZZ` → 0 rows + `لا توجد طلبات تطابق التصفية`; cleared → 1 row | `browser/10-supplier-search-ar.png` |
| filter | platform `made-eg`→0 / `supply`→1; status `draft`→1 / `published`→0 | `browser/11-supplier-platform-filter-ar.png` |
| platform picker from the registry | 19 options = 14 registry platforms + “not mapped to one of the 14” + 3 legacy demo portals; sidebar lists exactly the 14 | (same shot) |
| publication controls | pending record: `محاكاة اعتماد المدير` enabled for the manager; read-only platform: `تنفيذ النشر المعتمد` disabled with *“هذه المنصة للقراءة فقط؛ محاكاة النشر معطلة.”* | `browser/12a…`, `12b…`, `13-rfq-publish-blocked-ar.png` |
| English | `dir=ltr`, `lang=en`, headers translated, same controls | `browser/16-supplier-requests-en.png`, `browser/17-rfq-en.png` |
| identical layout/interaction | RFQ vs Supplier Requests: header list **and** the full `data-testid` control set identical in en *and* in ar | — |
| backup panel | `مركز التصدير والنسخ الاحتياطي` under `الإحصائيات والتقارير`: 8 RFQ / 1 supplier / combined 8 with type filter all=8, rfq=8, supplier_request=0 | `browser/19…`, `20…`, `21…`, `22…` |

**Boundary, stated plainly:** approval and publication are server-authoritative. With only
`serve-ui.py` running, the owner API paths are answered with the SPA fallback, so pressing
`محاكاة اعتماد المدير` produces the notice `SyntaxError: Unexpected token '<', "<!doctype "... is not
valid JSON` and nothing is published. The control is present, manager-gated and platform-gated; the
write itself needs the bridge, which this run (deliberately) does not start.

## 5. The three workbooks

Exported from the served UI (Export and backup centre → Master Excel) and reopened with `openpyxl`.
The files are in `docs/rc21/excel/`, the machine-readable verdict in `docs/rc21/excel-assertions.json`,
the one-line list in `docs/rc21/excel-assertions.txt`. **20 of 21 checks pass.**

* `RFQ_Master_Report.xlsx` — exactly the twelve approved columns in order, 8 rows, RTL sheet,
  Arabic titles intact, attachment reference present (`h104-pump-datasheet.pdf`), `Received Date` and
  `Email Status` never invented, deadline written as an Excel date value (`2026-12-20`, `yyyy-mm-dd`).
* `Supplier_Requests_Report.xlsx` — its own twelve columns (company block first), the created record
  with Arabic company and products intact, website and status present, deadline a date value.
* `All_Requests_Report.xlsx` — `Request Type` + the twelve; the type filter really narrows the rows
  (all=8, rfq=8, supplier_request=0 in this register).
* Hyperlinks: the Link column carries a hyperlink whenever a URL exists. No record in this
  environment carries a publication URL (links come from the owner service), so the column reads
  `Not provided` and stays plain text — nothing invented. The hyperlink branch itself is proven by
  `src/features/rfq/master-export-workbook.test.ts`.

**Failure kept visible:** `supplier/phone-not-mangled` fails. `safeCell()` prefixes a leading
apostrophe onto anything starting with `+`, so the Phone and WhatsApp cells read `'+20 100 555 0101`.
That is the formula-injection guard doing its job on a value that is not a formula; the fix is a
text-formatted cell for those two columns rather than changing the guard, and it belongs to whoever
owns the export security decision — this session did not touch it.

**Fixed on the way:** deadlines used to be written as ISO *text*, so `RFQ last date` sorted
alphabetically. `writeRequestSheet` now writes a real date value for an ISO-day cell in the RFQ,
supplier and combined sheets (rows keep their strings, so CSV/JSON stay byte-stable). Pinned by
`src/features/rfq/master-export-workbook.test.ts`.

## 6. Gates

* `tsc -b` — clean.
* New tests: `src/lib/build-fingerprint.test.ts` (8) and `src/features/rfq/master-export-workbook.test.ts` (5).
* Full `vitest run --browser.headless` — 267 tests, 265 passed, 2 failed (both in
  `src/context/search-provider.test.tsx`, the shadcn shell template's command palette, which expects a
  `Tasks` nav item this app does not have). Four suites fail for reasons unrelated to this work —
  `exports.test.ts` imports `node:fs` under the browser provider, and the two `owner-gateway/*.mjs`
  worker suites fail to import — proven pre-existing by running `exports.test.ts` at `be4fb86`.
  Details and counts: `docs/rc21/vitest-summary.txt`.
