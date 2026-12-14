# RC.1-F — engineer package: build evidence and clean-extraction installation proof

**Status: done, with one stated limitation (no prebuilt frontend `dist/`, see §6).**
Everything below was produced by running the commands on this host, offline, against
synthetic data. Nothing was published; no production secret and no owner credential exists in
the artifact.

## 1. Artifact

| | |
|---|---|
| Path | `dist/RFQ-Desk-Engineer-RC1-v19.zip` (`dist/` is git-ignored; rebuild with the command in §7) |
| Size | **2,026,256 bytes** (1,956,734 compressed payload) |
| SHA-256 | `d1c92254a0ee3ed7b8804e34f21a65df850e9a11310577e00271f6f790848c87` |
| Entries | **417** (415 listed in `manifest.json` + `manifest.json` + `SHA256SUMS-engineer.txt`) |
| Uncompressed | 4,064,257 bytes |
| Source commit | `cfa6acbd8726a9aeb850a12b775584fbb4e54ac7` (branch `rc1/session-f-package`) |
| Source base | v19 @ `7673e4c` |
| Bridge tools / scopes | 55 / 29 (generated from source, not copied) |
| Bridge schema | 27 tables, 1 index (dumped from a live application instance) |
| Secret-scan findings | 0 high severity, 1 low (a 64-hex test fixture in `transfer.test.ts`, correctly not fatal) |

Byte-for-byte reproducible: two consecutive builds of this commit produced the same SHA-256,
and the same archive was reproduced again after the worktree was committed clean.

## 2. What the package now contains

| Area | Entries | Notes |
|---|---|---|
| `app/backend/ai_bridge/` | 22 | bridge source + its README/requirements; no tests, no QA runner |
| `app/frontend/` | 348 | `src/`, `public/` build assets, lockfile, tsconfig/vite/eslint config |
| `scripts/` | 10 | install, start, health-check, smoke-test, build-frontend, serve-ui, backup, restore, verify-package, `_common.sh` |
| `db/` | 3 | generated `schema.sql`, `init-db.py`, README |
| `deploy/` | 3 | systemd (bridge, UI), nginx same-origin proxy |
| `docs/` | 8 | INSTALL link target, OPERATIONS, TROUBLESHOOTING, BACKUP-RESTORE, INTEGRATION-BOUNDARY, PRODUCTION_PROXY, SSRF note, security/readiness reports |
| `generated/` | 5 | tools, scopes, OpenAPI, REGISTRY.md, dependencies |
| `contracts/`, `examples/`, `mock_connector/`, `tests/`, `connector_sdk/` | 11 | unchanged integration material |
| root | 5 | `INSTALL.md`, `ENGINEER_INTEGRATION_GUIDE.md`, `manifest.json`, `VERSION.json`, `SHA256SUMS-engineer.txt` |

`app/frontend` is source + assets; `public/rfq-module` (the embedded editor the app links to)
is included verbatim. That is the honest shape of a build that never had `node_modules`.

## 3. Sanitisation and the build-time scanner

Two gates, both run on the assembled payload before the zip is written.

**Path deny-list** (`_reject`): `.dev.vars`, `.env*` except `.env.example`, `wrangler.toml`,
`wrangler.jsonc`, `owner-access.html`, `python-path.txt`, keys/certs (`*.pem`, `*.key`,
`*.p12`, `*.pfx`), databases (`*.db`, `*.sqlite`, `*.sqlite3`), archives, `*.pyc`, logs, and
`__pycache__`/`node_modules`/`.wrangler`/`qa`/`private` trees. `owner-gateway/migrations/`
is never collected at all: it is owner-side, deliberately absent.

**Rule engine** (14 rules): owner-token literal `own_…`, `SIGNING_KEY=` assignments,
`OWNER_TOKEN=`/`*_SECRET`/`*_TOKEN`/`*_KEY` assignments with a non-placeholder value,
`sk-…`, `sk-ant-…`, `ghp_/gho_/ghu_/ghs_/ghr_` and `github_pat_`, `AKIA…`, `xox…`, Stripe
`sk_live_`, JWTs, `-----BEGIN … PRIVATE KEY-----`, literal `Authorization: Bearer …`, long
random hex (48+), long base64 blobs (low severity). Placeholder shapes (`<…>`, `${VAR}`,
`replace-with-…`, `xxxx`) are excluded, and source/lock/digest categories are skipped where a
generic rule would only produce noise — for example a `storageKey=THEME` in a React file, or
the SHA-256 of a build file.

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
Evidence: `evidence/RC1-F-clean-extract.json` (22 steps, 21 hard passes, 1 soft warning).

The archive is extracted into a fresh OS temporary directory outside the repository, then:

| # | Step | Result |
|---|---|---|
| 1 | extract | 417 entries |
| 2 | layout | every documented entry present (39 checked) |
| 3 | manifest hashes | 415 files match size + SHA-256 |
| 4 | `SHA256SUMS-engineer.txt` | 416 lines, agrees with the manifest, covers `manifest.json` |
| 5 | no unlisted files | nothing added after signing |
| 6 | forbidden material | none |
| 7 | secret scan (builder scanner re-run on the extracted tree) | 0 high, 1 low |
| 8 | `scripts/verify-package.py` | `verified: 415 files, 3,941,609 bytes` |
| 9 | `scripts/install.sh --offline --skip-deps --no-venv` | exit 0 in 1.1 s; env file written, data dir created, health check green |
| 10 | `scripts/start-bridge.sh --check` | exit 0 (config + port + health validated, nothing started) |
| 11 | `scripts/health-check.py --json` | `status ok`, 2 warnings (no `env/bridge.env` in the throwaway run, no `dist/`) |
| 12 | `db/init-db.py --schema-only` | 27 tables, integrity ok — **standard library only** (runs before `pip install`) |
| 13 | schema snapshot vs applied | 27 `CREATE TABLE` statements, 27 tables |
| 14 | `db/init-db.py --check` | exit 0 |
| 15 | `scripts/smoke-test.py` | 11/11: bridge starts, `/api/ai/status` 200 with the frozen v19 shape, forged `Host` → 403, unknown route → 404, `owner-access.html` written, 27 tables, intake `enabled=false`, process stopped, bootstrap code absent from the log |
| 16 | `scripts/backup.py` | 2 files, 5,057 bytes, 27 tables, integrity ok |
| 17 | `scripts/restore.py` | 1 verified member, 27 tables, integrity ok |
| 18 | restore content | `settings` row counts match |
| 19 | connector contract vs shipped mock | `OK` (full create→publish→unpublish→delete→restore→sync→export suite) |
| 20 | `scripts/serve-ui.py` without `dist/` | exit 2 with an actionable message (refuses to serve nothing) |
| 21 | `scripts/build-frontend.sh --offline` without `node_modules` | exit 3 with the pnpm-store guidance; no half-built tree left behind |
| 22 | prebuilt `dist/` | **warning only** — see §6 |

Offline throughout: `install.sh` ran with `--offline --skip-deps`, no pip resolver, no npm,
no network call. Data directories lived in `%TEMP%` and were deleted; `owner-access.html`
was generated in the throwaway directory and discarded, and the smoke test asserts the
bootstrap code is never echoed into the process output.

## 5. Reproducibility

```bash
python tools/build-engineer-package.py --out dist --deterministic
# → dist/RFQ-Desk-Engineer-RC1-v19.zip
#   d1c92254a0ee3ed7b8804e34f21a65df850e9a11310577e00271f6f790848c87  (2,026,256 bytes)
```

`--deterministic` (or `SOURCE_DATE_EPOCH`) pins `built_at` to the source commit date and the
zip member timestamps to the same instant, and text members are normalised to LF so a
Windows `core.autocrlf=true` checkout cannot ship CRLF shell scripts. Provenance in the
manifest is derived only from committed content (commit, branch, commit date); a dirty
worktree prints a warning instead of changing the archive bytes.

The archive is stamped with `cfa6acb`, the commit that contains every packaged file and the
builder that produced it. The commit that adds this evidence report changes nothing inside
the archive, so rebuilding from `cfa6acb` reproduces the SHA-256 above exactly.

## 6. Limitation: no prebuilt frontend `dist/` (blocker for a "just unzip and open" UI)

* The packaging host has no `node_modules`, no pnpm, and the run is offline by policy, so
  `vite build` cannot run here. Shipping a `dist/` I could not build would be a fabricated
  artifact, so the archive ships the frontend source, the public assets, the lockfile and the
  build script instead.
* Consequence: `http://127.0.0.1:8788/rfq` is unavailable until `scripts/build-frontend.sh`
  runs once on a host with Node 20+, pnpm and either network access or a primed pnpm store.
  The bridge, its API, the schema, backups and the connector contract all work without it.
* Already handled so the failure is honest: `health-check.py` reports the missing `dist/` as a
  warning, `serve-ui.py` exits 2 with the exact command to run, `build-frontend.sh` exits 3
  with the pnpm-store guidance instead of leaving a partial tree.
* To close it: run `bash scripts/build-frontend.sh` on a connected host (or `pnpm fetch` then
  `--offline`), commit nothing, and rebuild with the same command. The builder already
  packages `app/frontend/dist` when `dist/index.html` exists at build time (`collect()`),
  and `health-check.py` flips `frontend_build` from warning to ok — nothing was faked to
  make this candidate look complete.

Second, smaller gap: the owner gateway is unreachable from this host, so the authoritative
`/v1/verify` and `/v1/authorize` round trips were not exercised live. The bridge's fail-closed
behaviour, the `local_development` mode it reports when the gateway is unset, and the
production refusal when `APP_ENV=production` without the gateway pair are covered in the code
path but only unit-tested upstream, not end-to-end against a deployed Worker.

## 7. How to regenerate this evidence

```bash
python tools/build-engineer-package.py --out dist --deterministic   # build + scan + manifest
python tools/verify-engineer-package.py                            # extract + install + smoke
python tools/build-engineer-package.py --self-test-scan            # scanner rules only
```

`tools/verify-engineer-package.py --keep` leaves the extracted tree and data directories in
place for inspection; the default deletes everything it created.
