# RC.1-F — engineer package: build evidence and clean-extraction installation proof

**Status: done. Decision 4 is closed — the archive ships a real, verified frontend `dist/`.**
Everything below was produced by running the commands on this host, offline, against
synthetic data. Nothing was published; no production secret and no owner credential exists in
the artifact.

## 1. Artifact

| | |
|---|---|
| Path | `dist/RFQ-Desk-Engineer-RC1-v19.zip` (`dist/` is git-ignored; rebuild with the command in §7) |
| Size | **4,493,265 bytes** (4,405,985 compressed payload) |
| SHA-256 | `a81eac653a066eacc8ecd3115c8f3e14c29b3d9dda1ecb517bbe00450c165120` |
| Entries | **523** (521 listed in `manifest.json` + `manifest.json` + `SHA256SUMS-engineer.txt`) |
| Uncompressed | 9,926,596 bytes in the archive; 9,688,699 bytes across the 521 listed files |
| Source commit | `c1be73503e0fd549773a1c19417381f157e7e249` (branch `rc1/session-f-package`) |
| Source base | v19 @ `7673e4c` |
| Bridge tools / scopes | 55 / 29 (generated from source, not copied) |
| Bridge schema | 27 tables, 1 index (dumped from a live application instance) |
| Frontend | **prebuilt** `app/frontend/dist`: 106 files, 5,746,556 bytes, entry `assets/index-CxGxAwWL.js` |
| Secret-scan findings | 0 high severity, 399 low (see §3) |

The previous artifact (`d1c92254…848c87`, 2,026,256 bytes, source-only frontend) is superseded
and must not be used: it contained no built UI. An interim build (`77d499ff…`, 4,493,252
bytes) carried the same 521 packaged files but was stamped by the builder revision before the
`--out dist` self-packaging fix below; `a81eac65…` is the artifact to ship.

## 2. What the package now contains

| Area | Entries | Notes |
|---|---|---|
| `app/frontend/dist/` | 106 | **the built UI**: `index.html`, 84 `.js` chunks, 9 `.css`, fonts, images, `rfq-module/` |
| `app/frontend/` (source) | 348 | `src/`, `public/`, lockfile, tsconfig/vite/eslint config — kept so the UI can be rebuilt |
| `app/backend/ai_bridge/` | 22 | bridge source + its README/requirements; no tests, no QA runner |
| `scripts/` | 10 | install, start, health-check, smoke-test, build-frontend, serve-ui, backup, restore, verify-package, `_common.sh` |
| `db/` | 3 | generated `schema.sql`, `init-db.py`, README |
| `deploy/` | 3 | systemd (bridge, UI), nginx same-origin proxy |
| `docs/` | 8 | OPERATIONS, TROUBLESHOOTING, BACKUP-RESTORE, INTEGRATION-BOUNDARY, PRODUCTION_PROXY, SSRF note, security/readiness reports |
| `generated/` | 5 | tools, scopes, OpenAPI, REGISTRY.md, dependencies |
| `contracts/`, `examples/`, `mock_connector/`, `tests/`, `connector_sdk/` | 11 | unchanged integration material |
| `env/` | 1 | `bridge.env.example` (placeholders only) |
| root | 3 | `INSTALL.md`, `ENGINEER_INTEGRATION_GUIDE.md`, `VERSION.json` (+ `app/requirements.txt`) |
| generated at build time | 2 | `manifest.json`, `SHA256SUMS-engineer.txt` |

`manifest.json` and `VERSION.json` carry a `frontend` block (root, entry point, file count,
bytes), so a recipient can see what UI is inside without unpacking it, and
`app/frontend/dist/index.html` is now a required entry: the builder aborts without it.

## 3. Sanitisation and the build-time scanner

Two gates, both run on the assembled payload — including every file of the built `dist/` —
before the zip is written.

**Path deny-list** (`_reject`): `.dev.vars`, `.env*` except `.env.example`, `wrangler.toml`,
`wrangler.jsonc`, `owner-access.html`, `python-path.txt`, keys/certs (`*.pem`, `*.key`,
`*.p12`, `*.pfx`), databases (`*.db`, `*.sqlite`, `*.sqlite3`), archives, `*.pyc`, logs, and
`__pycache__`/`node_modules`/`.wrangler`/`qa`/`private` trees. `owner-gateway/migrations/`
is never collected at all: it is owner-side, deliberately absent.

**Rule engine** (14 rules): owner-token literal `own_…`, `SIGNING_KEY=` assignments,
`OWNER_TOKEN=`/`*_SECRET`/`*_TOKEN`/`*_KEY` assignments with a non-placeholder value,
`sk-…`, `sk-ant-…`, `ghp_/gho_/ghu_/ghs_/ghr_` and `github_pat_`, `AKIA…`, `xox…`, Stripe
`sk_live_`, JWTs, `-----BEGIN … PRIVATE KEY-----`, literal `Authorization: Bearer *** long
random hex (48+), long base64 blobs (low severity). Placeholder shapes (`<…>`, `${VAR}`,
`replace-with-…`, `xxxx`) are excluded, and source/lock/digest categories are skipped where a
generic rule would only produce noise — for example a `storageKey=THEME` in a React file, or
the SHA-256 of a build file.

The 399 low-severity notes are all `long_hex_secret` matches inside minified vendor bundles
(`exceljs`, `jspdf`, chart code: `0xffff…` bit masks), correctly not fatal — each is recorded
in `manifest.json → secret_scan.findings` with its path and line.

Negative and positive probes (transcript: `evidence/scan-probe-transcript.txt`):

| Probe | Result |
|---|---|
| Plant `OWNER_TOKEN=own_…` in a packaged doc | build aborts, exit 1, 3 findings |
| Add `engineer/.dev.vars` | build aborts, exit 1, `forbidden filename .dev.vars` |
| Add `engineer/wrangler.toml` | build aborts, exit 1, `forbidden filename wrangler.toml` |
| Scanner self-test (9 real shapes, 3 placeholders) | 9/9 fired, 0 false positives |
| Clean tree rebuild | exit 0, same SHA-256 as the shipped artifact |

## 4. Clean-extraction installation proof

Command: `python tools/verify-engineer-package.py`
Evidence: `evidence/RC1-F-clean-extract.json` (**23 steps, 23 hard passes, 0 warnings**).

The archive is extracted into a fresh OS temporary directory outside the repository, then:

| # | Step | Result |
|---|---|---|
| 1 | extract | 523 entries |
| 2 | layout | every documented entry present (41 checked, now including `app/frontend/dist/index.html` and `dist/rfq-module/editor.html`) |
| 3 | manifest hashes | 521 files match size + SHA-256 |
| 4 | `SHA256SUMS-engineer.txt` | 522 lines, agrees with the manifest, covers `manifest.json` |
| 5 | no unlisted files | nothing added after signing |
| 6 | forbidden material | none |
| 7 | secret scan (builder scanner re-run on the extracted tree) | 0 high, 399 low |
| 8 | `scripts/verify-package.py` | `verified: 521 files, 9,689,216 bytes` |
| 9 | `scripts/install.sh --offline --skip-deps --no-venv` | exit 0 in 1.02 s; env file written, data dir created, health check green |
| 10 | `scripts/start-bridge.sh --check` | exit 0 (config + port + health validated, nothing started) |
| 11 | `scripts/health-check.py --json` | `status ok`, 1 warning (no `env/bridge.env` in the throwaway run); the old "no dist" warning is gone |
| 12 | `db/init-db.py --schema-only` | 27 tables, integrity ok — **standard library only** (runs before `pip install`) |
| 13 | schema snapshot vs applied | 27 `CREATE TABLE` statements, 27 tables |
| 14 | `db/init-db.py --check` | exit 0 |
| 15 | `scripts/smoke-test.py` | 11/11: bridge starts, `/api/ai/status` 200 with the frozen v19 shape, forged `Host` → 403, unknown route → 404, `owner-access.html` written, 27 tables, intake `enabled=false`, process stopped, bootstrap code absent from the log |
| 16 | `scripts/backup.py` | 2 files, ~5.1 kB, 27 tables, integrity ok |
| 17 | `scripts/restore.py` | 1 verified member, 27 tables, integrity ok |
| 18 | restore content | `settings` row counts match |
| 19 | connector contract vs shipped mock | `OK` (full create→publish→unpublish→delete→restore→sync→export suite) |
| 20 | **`frontend_dist` from the artifact** | 106 files, 5,746,556 bytes, 84 chunks, entry `assets/index-CxGxAwWL.js`, all 14 `index.html` references present |
| 21 | `scripts/serve-ui.py --dist <empty dir>` | exit 2 with an actionable message (refuses to serve nothing) |
| 22 | `scripts/serve-ui.py` on the shipped dist | `index.html` 200, entry script 200, stylesheet 200 from the extracted package |
| 23 | `scripts/build-frontend.sh --offline` without `node_modules` | exit 3 with the pnpm-store guidance; no half-built tree left behind |

Offline throughout: `install.sh` ran with `--offline --skip-deps`, no pip resolver, no npm,
no network call. Data directories lived in `%TEMP%` and were deleted; `owner-access.html`
was generated in the throwaway directory and discarded, and the smoke test asserts the
bootstrap code is never echoed into the process output.

## 5. Reproducibility

```bash
python tools/build-engineer-package.py --out dist --deterministic
# → dist/RFQ-Desk-Engineer-RC1-v19.zip
#    a81eac653a066eacc8ecd3115c8f3e14c29b3d9dda1ecb517bbe00450c165120  (4,493,265 bytes)
```

`--deterministic` (or `SOURCE_DATE_EPOCH`) pins `built_at` to the source commit date and the
zip member timestamps to the same instant, and text members are normalised to LF so a
Windows `core.autocrlf=true` checkout cannot ship CRLF shell scripts. That normalisation
applies to the packaged `dist/` too: 23 copied text assets (the `rfq-module/` files,
`index.html`, the favicon SVG, the font licence) differ from the working tree in line
endings only. None of vite's own bundles contain CRLF, so no generated chunk is altered.

Two consecutive builds from `c1be735` produced this SHA-256 byte-for-byte. The archive is
stamped with `c1be735`, the commit that contains every packaged file and the builder that
produced it. Commits that only touch `docs/` (including the one that lands this report) change
nothing inside the archive apart from the stamped commit; rebuilding from `c1be735` reproduces
the hash above exactly.

## 6. Decision 4: the built frontend, and how it was proven

### 6.1 Built offline from the committed lockfile

* Registry access was unavailable, so no dependency was installed or upgraded. The existing
  `node_modules` of a neighbouring checkout — the one running the frozen acceptance matrix —
  was reused read-only through a directory junction
  (`node_modules -> E:/dvp made in egypt/rfq-dashboard-repo/node_modules`). `pnpm-lock.yaml`,
  `package.json` and every source file are unchanged by the build; `git status` after the
  build is clean. (A stat-only flag on `src/routeTree.gen.ts` was refreshed away: its content
  hash already equalled the index.)
* Toolchain: `node v24.14.0`, `vite 8.1.6` (rolldown), `typescript 6.0.3` — the versions the
  lockfile resolves to.
* `./node_modules/.bin/tsc -b` → **exit 0, no diagnostics**.
* `./node_modules/.bin/vite build` → **exit 0**, `✓ 3612 modules transformed`,
  `✓ built in 27.00s` (cold). Two independent builds into separate output directories produced
  byte-identical trees (the same 106 hashes), so the `dist/` in the archive is reproducible
  from the same source and lockfile.
* Build warnings, recorded rather than silenced: (a) one `@import`-ordering warning from
  `src/styles/neumorphic.css` (a Google Fonts import in the embedded editor's stylesheet —
  the application bundle `dist/assets/index-CMUSDJg1.css` makes no external font request);
  (b) the "chunks larger than 500 kB" advisory from `exceljs`/`jspdf`/locale data. Neither is
  a failure and neither was worked around. Transcript: `evidence/RC1-F-frontend-build.txt`.

### 6.2 The built assets actually work

`node tools/verify-built-dist.mjs --browser` serves the tree on a loopback port, fetches
`index.html`, every `<script>`/`<link>`/`modulepreload` it references, then crawls the whole
static graph — 171 static and dynamic chunk imports plus CSS `url()` references — so a
missing or half-written chunk cannot pass. Run against the **extracted artifact**
(`evidence/RC1-F-built-assets.json`):

| Check | Result |
|---|---|
| `GET /` | **200**, `text/html; charset=utf-8`, 3,267 bytes, `<div id="root">`, `lang="ar" dir="rtl"` |
| Entry script `GET /assets/index-CxGxAwWL.js` | **200**, `text/javascript`, 71,246 bytes |
| Stylesheet `GET /assets/index-CMUSDJg1.css` | **200**, `text/css`, 129,862 bytes |
| Asset graph | 78 files, 3,788,274 bytes fetched, **0 non-200**, 0 missing |
| Headless chromium (playwright, local browser) | **HTTP 200**, title `RFQ Desk — منصة إدارة طلبات عروض الأسعار`, `#root` has **4 children**, 862 characters of rendered text, **0 console errors, 0 failed requests** |

`serve-ui.py` was then exercised inside the extraction (§4 steps 21–22), so the documented way
to open the UI is covered, not just a bespoke server.

### 6.3 The builder can no longer ship a broken dist

`frontend_dist_stats()` validates the **packaged payload**, not the worktree, and aborts the
build with the reason. Verbatim failures from the negative probes:

```
refusing to build: no built frontend found (looked for index.html in
E:\dvp made in egypt\rc1-u5\dist, E:\dvp made in egypt\rc1-u5\app\frontend\dist).
The RC.1 package must ship a real dist/, not source only. Build it offline from the
committed lockfile first:
  cd app/frontend && ./node_modules/.bin/tsc -b && ./node_modules/.bin/vite build
  node tools/verify-built-dist.mjs --browser        # proves the shell renders
```

```
frontend dist is missing or looks truncated, refusing to build:
  - index.html references /assets/index-CxGxAwWL.js, which is not in the archive
  - the entry script assets/index-CxGxAwWL.js is implausibly small
Rebuild it with `cd app/frontend && ./node_modules/.bin/vite build`, then rerun this builder.
```

Checks: `index.html` present and ≥500 bytes, contains `id="root"`, every referenced asset
inside the archive at ≥64 bytes, ≥8 JS chunks, ≥250,000 total bytes, entry script ≥1,000
bytes. An empty payload fails all five floors at once.

One real footgun was found and fixed while doing this: `--out dist` is the documented
invocation and `dist/` is also where vite writes, so on the second run the builder found its
own previous archive inside the frontend tree and the deny-list refused it
(`forbidden extension in app/frontend/dist/RFQ-Desk-Engineer-RC1-v19.zip`). Any file named
`RFQ-Desk-Engineer-*.zip` inside `app/frontend/dist` is now skipped as the builder's own
output, whichever `--out` directory is used. Everything else still fails: planting an
`unexpected-archive.zip` in the tree aborts the build with
`refusing to package app/frontend/dist/unexpected-archive.zip: forbidden extension`.

### 6.4 Remaining gap

The owner gateway is unreachable from this host, so the authoritative `/v1/verify` and
`/v1/authorize` round trips were not exercised live. The bridge's fail-closed behaviour, the
`local_development` mode it reports when the gateway is unset, and the production refusal
when `APP_ENV=production` without the gateway pair are covered in the code path but only
unit-tested upstream, not end-to-end against a deployed Worker.

## 7. How to regenerate this evidence

```bash
# 1. build the UI (offline: reuse an existing node_modules, or prime the pnpm store)
cd app/frontend && ./node_modules/.bin/tsc -b && ./node_modules/.bin/vite build && cd ..
node tools/verify-built-dist.mjs --browser --json docs/deployment/evidence/RC1-F-built-assets.json

# 2. package, scan, sign
python tools/build-engineer-package.py --out dist --deterministic

# 3. prove installation from the artifact
python tools/verify-engineer-package.py
python tools/build-engineer-package.py --self-test-scan        # scanner rules only
```

`tools/verify-engineer-package.py --keep` leaves the extracted tree and data directories in
place for inspection; the default deletes everything it created.
