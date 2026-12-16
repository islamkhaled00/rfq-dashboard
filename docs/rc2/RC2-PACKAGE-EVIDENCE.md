# RC.2 packages — build and clean-install evidence

Three independently deployable artifacts, built from **one frozen commit**, each scanned with the
RC.1 secret rules and each proven by extracting it into an empty temporary directory and running
it there. Everything below was produced on this host, offline, against synthetic data. Nothing
was published to any Cloudflare account, no production credential exists in any artifact, and no
owner archive was used.

| | value |
|---|---|
| Product commit | `2342fb23a1717761c249d4a7987d7396061dad58` — `test(rc2-jobs): wait for the host…` (v19-rc2, scope frozen) |
| Build commit | `ce65b7559ff0…` on `rc2/pack` — its parent is the product commit; it adds only this builder and packaging documents, so the runtime bytes are the frozen ones |
| Branch | `rc2/pack` (worktree `rc2-pack`, base `v19-rc2`) |
| Builder | `tools/build-rc2-packages.py` (conventions imported from `tools/build-engineer-package.py`) |
| Build command | `python tools/build-rc2-packages.py --deterministic` → exit 0 |
| Verify command | `python tools/build-rc2-packages.py --verify interop` → exit 0, 4/4 groups |
| Evidence files | `dist/rc2-packages.json` (build), `dist/rc2-verification.json` (all four groups; `dist/` is git-ignored) |

## 1. The three artifacts

| Package | Bytes | Entries | SHA-256 |
|---|---|---|---|
| `RFQ-Desk-Engineer-RC2.zip` | **4,614,545** | 532 (530 listed + manifest + sums) | `c78a071a99c5ecbf86734d372cee159e94883c7b1efa8015c961e34a8fb66a5c` |
| `RFQ-Owner-Cloudflare-RC2.zip` | **81,278** | 16 (14 listed + manifest + sums) | `c4d387f3cf90b4dba26b9218851bb20237a06957a1e3a9538b2eb3add6c69e4f` |
| `RFQ-Owner-Local-Backup-RC2.zip` | **50,993** | 9 (7 listed + manifest + sums) | `aec49af197d825d73ee2309722fdb25f2e0df8aa3548799c4e5b41927ff41ac3` |

Each archive is byte-identical on a rebuild of this tree: `--deterministic` pins the entry
timestamps to the build commit's date, and a second `--deterministic` build at `ce65b75`
reproduced all three hashes (`sha256sum -c`: OK/OK/OK). `manifest.json` records the commit it was
built from — `ce65b75`, whose parent is the product commit `2342fb2` and whose only additions are
the builder and the packaging documents, none of which changes a runtime byte. Each archive
carries:

* `manifest.json` — every file with its size and SHA-256, the source commit/branch/date, the
  totals, the packaged checks, and every low-severity scan note;
* `SHA256SUMS-engineer.txt` / `SHA256SUMS.txt` — the same digests in `sha256sum -c` form
  (the engineer name is the one its own `scripts/verify-package.py` expects);
* `VERSION.json` — package name, release `RC.2`, version `v19-rc2`, source commit.

### Engineer (532 entries, 10,351,137 bytes uncompressed)

`app/backend/ai_bridge/` (28 modules incl. `backup.py`, `backup_api.py`, `backup_jobs.py`,
`backup_intake.py`, `restore.py`) · `app/frontend/` source + **the built UI** (106 files,
5,751,752 bytes, 84 JS chunks, 9 stylesheets, entry `assets/index-BJi08Ynl.js`) · `connector_sdk/`
· `mock_connector/` · `tests/test_connector_contract.py` · `db/schema.sql` (31 tables, 6 indexes,
dumped from a live application instance), `db/init-db.py`, `db/MIGRATIONS.md`, `db/README.md` ·
`env/bridge.env.example` (placeholders) · `scripts/` (install, start-bridge, health-check,
smoke-test, build-frontend, serve-ui, backup, restore, verify-package) · `deploy/systemd/` ×2 +
`deploy/nginx/` · `docs/` (INSTALL is the root one: **INSTALL, OPERATIONS, TROUBLESHOOTING,
BACKUP-RESTORE, INTEGRATION-BOUNDARY, BACKUP-API**) · `contracts/` · `examples/` · `generated/`
(tools, scopes, OpenAPI, REGISTRY, dependencies, **backup-api.json**).

63 MCP tools / 34 scopes, generated from `ai_bridge/server.py` — a packaged tool list cannot
claim a tool the bridge does not register.

**"Migrations" on the engineer side** are in-process, not a numbered SQL chain: 43 idempotent DDL
statements (`CREATE TABLE IF NOT EXISTS`, `ALTER TABLE … ADD COLUMN` behind a `PRAGMA
table_info` guard) are listed with file and line in `db/MIGRATIONS.md`; `db/schema.sql` is the
resulting snapshot for a *fresh* store. The owner's versioned D1 migrations are in the second
package, not this one.

### Owner Cloudflare (16 entries)

`worker.js`, `owner-console.js`, `console-api.js`, `operation-policy.js`, `schema.sql`,
`migrations/0001_token_jti.sql`, `migrations/0002_token_jti_backfill.sql`, `wrangler.toml`
(`database_id = "REPLACE_WITH_D1_ID"`), `package.json` + `package-lock.json` (the wrangler dev
dependency, no `node_modules`), `README.md`, `README-GATEWAY.md`, `DEPLOYMENT.md` (login → `d1
create` → migrations → four `secret put`s → deploy), manifest/sums/VERSION.

14 D1 tables are reachable from the packaged code and **all of them are control-plane**:
`settings, clients, authorizations, revoked_tokens, revoked_families, oauth_grants,
oauth_redirects, audit, admin_sessions, owner_login, recovery, rate_limits, approvals`, plus
`bridge_servers / bridge_config_history / bridge_credentials` which `console-api.js` creates on
first use. No RFQ, supplier, quotation, customer, email or attachment table, no archive column,
no data file — the console's backup panels are proxies and the bytes stay on the engineer's
server.

### Owner local backup (9 entries)

`owner_backup.py` (standard library only; AES-256-GCM via `cryptography`), `test_owner_backup.py`
(41 tests), `README.md` (keygen, verify, restore-plan, the three `schtasks` install lines and the
three removal lines), `config.sample.json` (placeholders only, shape checked against
`docs/rc2/OWNER_LOCAL_BACKUP.md` at build time), `docs/OWNER_LOCAL_BACKUP.md`, `LICENSE`.

## 2. Sanitisation

**Path deny-list** (shared with RC.1, extended): `.dev.vars` (and every `.dev.vars*`), `.env*`
except `.env.example`, `wrangler.toml`/`wrangler.jsonc` **in the engineer package**, real
`config.json`, `backup.key`, `*.enc .rfqb .zip .7z .rar .tar .gz .pem .key .p12 .pfx .jks
.keystore .pyc .log .docx .xlsx .pdf`, databases (`*.db .sqlite .sqlite3`), and whole trees
`__pycache__ .git node_modules .wrangler .venv venv .pytest_cache qa private .hermes`.

**Secret scanner** — 14 rules, the RC.1 engine, unmodified: `OWNER_TOKEN=own_…`,
`SIGNING_KEY=` assignments, `*_TOKEN|*_KEY|*_SECRET|*_PASSWORD=` with a non-placeholder value,
`sk-…`, `sk-ant-…`, `ghp_/gho_/ghu_/ghs_/ghr_/github_pat_`, `AKIA…`, `xox…`, `sk_live_`, JWTs,
`-----BEGIN … PRIVATE KEY-----`, literal `Authorization: Bearer <long>`, 48+ hex, long base64
(low). Placeholder shapes (`<…>`, `${VAR}`, `replace-with-…`, `xxxx`) are excluded, and
source/lock/digest categories are skipped where a generic rule is only noise. `--self-test-scan`
re-ran on this build: 9 positives caught, 3 negatives not flagged, 0 failures.

Findings: engineer 0 high / 399 low (all `long_hex_secret` inside the vendored minified bundles —
`exceljs`, `jspdf`, chart code: bit masks, recorded per file in `manifest.json`); owner-cloudflare
0 / 0; owner-local-backup 0 / 0.

**Per-package boundary checks (build fails on a hit):**

| Check | Applies to | Rule | Result |
|---|---|---|---|
| owner-credential confinement | engineer | `OWNER_TOKEN` / `SIGNING_KEY` may appear only in the documents that name them as never-shipped, plus `owngateway.py` (refuses to start if its service credential equals the master token), `backup_api.py` (reads the service credential) and the installer's secret-pattern warning | pass, 0 breaches |
| no operational data path | owner-cloudflare | every SQL string literal in the packaged JS is parsed; any RFQ/supplier/quotation/central table fails the build | pass, 0 |
| D1 surface is control-plane only | owner-cloudflare | table identifiers in those statements must be in the control-plane allow-list | pass, 14 tables |
| placeholders only | owner-cloudflare | `database_id` must be exactly `REPLACE_WITH_D1_ID`; no `.dev.vars*`; secrets only named, never valued | pass |
| sample-config shape | owner-local-backup | `poll` must be `{interval, timeout}` and `base_url` https | pass (see finding F2) |
| import graph completeness | engineer, owner-cloudflare | every relative ESM import / required entry exists in the payload | pass |
| backup/restore docs match the code | engineer | every `backup_api._ROUTES` backup route and every `backup_*`/`restore_*` tool must be described in `docs/BACKUP-API.md` | pass |
| built frontend present and complete | engineer | `app/frontend/dist` exists, `index.html` has the mount point, every referenced asset is inside the archive, ≥8 JS chunks, ≥250 kB | pass (106 files / 5.75 MB) |

The frontend was built **from this commit** (`tsc -b && vite build`, 26.7 s, 106 files) and
`tools/verify-built-dist.mjs` served the tree and crawled its asset graph (exit 0). The
regenerated `src/routeTree.gen.ts` was reverted afterwards so the packaged source is the
committed one.

## 3. Clean-install acceptance (real runs, offline, empty temp dirs)

Work directories: `E:\HermesWorkspace\Temp\rc2-engineer-*`, `rc2-owner-cloudflare-*`,
`rc2-owner-local-backup-*`, `rc2-interop-*` (`--keep`). Python 3.14.9, Node 24.14.0,
wrangler 4.173.1 (from an existing `node_modules` junction — nothing downloaded).

### Engineer — 13/13 steps, exit 0

| Step | Exit | Detail |
|---|---|---|
| extract | 0 | 532 entries |
| manifest hashes | 0 | 530 files match `manifest.json` |
| checksums file | 0 | 531 lines from `SHA256SUMS-engineer.txt` |
| no unlisted files | 0 | nothing added after signing |
| forbidden material | 0 | no env files, databases, archives or keys |
| secret scan (re-scan of the extracted tree) | 0 | 532 files, 0 high, 399 low |
| shipped `verify-package.py` | 0 | `verified: 530 files, 10110659 bytes, RC.2 v19-rc2, commit 2342fb23…` |
| **`install.sh --offline`** | **0** | `--skip-deps --no-venv --python <prepared 3.14>`: venv skipped, deps verified present offline, `env/bridge.env` written from the template, data dir outside the tree |
| **`health-check.py --json`** | **0** | `status ok`, 1 warning: `env/bridge.env` not at the default path, because the harness redirects `RFQ_ENV_FILE` outside the package tree; the other 7 checks pass (deps: 9 pinned packages match) |
| **`db/init-db.py --schema-only`** | **0** | **31 tables, integrity ok** — see finding F1 |
| schema snapshot matches | 0 | 31 `CREATE TABLE` in `schema.sql`, 31 applied |
| **`smoke-test.py`** | **0** | 11 steps, `passed: true` (loopback-only bridge, forged Host refused, full schema, intake off…) |
| **`serve-ui.py`** | 200/200/200 | `index.html`, entry script and stylesheet served from the extracted tree |

### Owner Cloudflare — 13/13 steps, exit 0

| Step | Exit | Detail |
|---|---|---|
| extract / manifest / sums / unlisted / forbidden / scan | 0 | 16 entries, 14 files, 0 findings |
| **`node --check` every JS file** | **0** | 4 files: `worker.js`, `console-api.js`, `owner-console.js`, `operation-policy.js` |
| `database_id` placeholder | — | `REPLACE_WITH_D1_ID` intact |
| no `.dev.vars` | — | none of any kind |
| wrangler | 0 | `4.173.1` (junction to an existing `node_modules`) |
| **`wrangler deploy --dry-run`** | **0** | offline bundle of the extracted package |
| bindings and vars shown | — | see below |
| bundle written (`--outdir`) | 0 | 3 files |

```
 ⛅️ wrangler 4.173.1
Total Upload: 170.46 KiB / gzip: 39.79 KiB
Your Worker has access to the following bindings:
Binding                                          Resource
env.DB (rfq-owner-gateway)                       D1 Database
env.TOKEN_TTL_SECONDS ("3600")                   Environment Variable
env.AUDIENCE ("rfq-owner-gateway")               Environment Variable
--dry-run: exiting now.
```

### Owner local backup — 12/12 steps, exit 0

| Step | Exit | Detail |
|---|---|---|
| extract / manifest / sums / unlisted / forbidden / scan | 0 | 9 entries, 7 files, 0 findings |
| **`python -m unittest discover`** (from the extracted tree) | **0** | **41 tests, OK** |
| `keygen` | 0 | key written, owner-only ACL |
| synthetic archive | 0 | 1,168 bytes, AES-256-GCM container built with the packaged writer, encrypted with the packaged key |
| **`verify <archive>`** | **0** | container frames, per-frame tags, member CRCs and the manifest digest all check out |
| **`restore-plan <archive>`** | **0** | `Restore plan for owner-backup-full-20261216T030000Z.zip.enc`, 7 steps, writes nothing |
| `schedule install --dry-run` | 0 | the 3 `schtasks` commands printed, none executed |

## 4. Interop — the three packages, one backup job, loopback, synthetic data

`--verify interop` extracts all three archives, starts the **packaged** bridge
(`python -m ai_bridge` with `PYTHONPATH=app/backend`), and drives a real job from the
**packaged** owner tool, with the **packaged** console module in the same loop.

```
[engineer]  bridge_started                 packaged bridge answering on http://127.0.0.1:49384
            owner_bootstrap                GET /api/ai/bootstrap -> 303, owner session cookie received
            owner_credential               client 4ff6272a0003403b kind=owner mode=all scopes=7
            intake_enabled                 POST /api/ai/config -> 200, intake enabled by the owner
            platform_registered            POST /api/ai/platforms -> 200, target 'made-eg'
                                           registered (disabled, synthetic, no connector)
[owner-cf]  console_module_started         packaged console-api.js serving /v1/owner/backups
            console_reads_bridge           GET /v1/owner/backups -> 200 (x-owner-service-key accepted)
[owner-lb]  tool_prepared                  keygen + owner-only credential file + config (loopback)
            run_refused_without_approval   exit 2: approval_required: backup_create on database
                                           needs an owner approval (request one for params 2aaef98dd5a3) (428)
            approval_requested             POST /api/ai/approvals -> 200 id=db1SKqM10-5XUeFL8-fp0lJp
            approval_granted               owner decision -> 200 approved=true
            backup_job_end_to_end          exit 0, archive owner-backup-full-20261216T215458Z-bjfcf74d.zip.enc
                                           11,152 bytes (job bj-fcf74dca382c7649, kind full, completed)
            packaged_verify                container + members + digest verified from the extracted tool
            packaged_restore_plan          Restore plan for owner-backup-full-20261216T215458Z-…zip.enc
[owner-cf]  console_sees_local_job         GET /v1/owner/backups -> 200, 1 job: bj-fcf74dca382c7649
                                           state=completed kind=full
            console_refused_without_approval  POST {kind: full} -> 428 (the Worker has no second way in)
            console_creates_selective_job  POST {kind: selective, platforms: [made-eg]} -> 202
                                           job bj-7d3fc142130a6d36 state=queued
```

Exit codes: 18/18 steps, group exit 0. What this proves, in one run:

* the packaged engineer bridge serves MCP to a real credential and produces a real archive;
* the packaged owner tool performs the **documented RC.2 two-step** (refusal → owner approval →
  job → single-use download → encrypt → verify) with no hand-holding beyond the approval the
  design requires;
* the packaged owner console module talks to the same bridge over the service credential, sees
  the job the local tool created, is refused for a full copy (the bridge's rule, not the
  console's) and queues a scoped job itself;
* the archive the tool produced verifies **with the tool from the other package**.

## 5. Findings reported, not fixed

No runtime file was changed by this task. Four things the packaging run surfaced:

**F1 — documentation said 27 tables, the release creates 31.** `engineer/db/README.md`,
`engineer/INSTALL.md` (×2), `engineer/docs/BACKUP-RESTORE.md` and
`engineer/docs/INTEGRATION-BOUNDARY.md` all claimed "27 tables"; a live instance on this commit
creates **31** (RC.1's 27 plus `backups`, `backup_jobs`, `backup_job_events`,
`backup_download_tokens`). The numbers were corrected in those five places **as documentation**,
with the RC.2 additions named; nothing else changed. Acceptance numbers below use 31.

**F2 — `owner_backup.py` crashes on a malformed `poll` key.** With `"poll": 5` instead of
`{"interval": …, "timeout": …}` the tool raises `AttributeError: 'int' object has no attribute
'get'` at `owner_backup.py:1441` and exits **1**, which is none of its documented codes
(0/2/3); the config validator checks `retention` but not `poll`. Not fixed (runtime file). The
**package's** `config.sample.json` was corrected to the documented shape and the builder now
refuses to package a sample whose `poll` is not an object — the packaging error surfaced this
one, and it must not be possible to ship that sample again.

**F3 — a full backup created through the service routes cannot be approved locally.** Approvals
are bound to the requesting client id (`approvals.consume`), and a request that arrives with
`x-owner-service-key` carries the service identity, which has no way to file an approval for
itself. So `POST /api/ai/backups {kind: "full"}` is refused with 428 and cannot be unblocked on
a bridge with no owner gateway; it needs the Worker's approve endpoint (authoritative mode). The
interop test therefore reports the refusal as a *documented behaviour*, and proves job creation
with the scoped path the console can legitimately use. Worth a decision before RC.2 ships: either
the console's full-copy button needs the gateway, or the service identity needs an approval path.

**F4 — the console's platform list is empty on a fresh store.** `console-api.js` validates
`platforms[]` against the bridge registry (`GET /api/ai/platforms`), so a selective backup through
the console is impossible until at least one target is registered (`POST /api/ai/platforms`).
Correct behaviour, but the console shows "unknown_platform" with no hint that the registry is
empty. Documented in the evidence, not changed.

## 6. Excluded, and why

| Excluded | Reason |
|---|---|
| `node_modules/`, `.pnpm/` | dependencies come from the committed lockfile; a vendored tree is not auditable and would add ~500 MB |
| `__pycache__/`, `*.pyc` | build residue, never a deliverable |
| `ai_bridge/test_*.py`, `check_backend.py` | the bridge's own suites and QA runner are repository material; the packaged test is the connector contract the engineer must pass |
| `owner-gateway/*.test.mjs`, `*-browser-check.mjs`, `run-runtime-checks.sh` | they need a repo checkout and a browser; the package ships the Worker, not its development harness |
| `owner-gateway/migrations/` in the engineer package | owner-side; collecting it at all is a boundary breach |
| `docs/migration/repair_bookkeeping.sql`, `docs/migration/OWNER_MIGRATION_RUNBOOK.md` | owner runbook for a D1 repair; neither deployable needs it |
| `dist/rc2-*.json`, `dist/*.zip` | this builder's own reports and archives; excluded from the frontend-dist collection by name, any other archive trips the deny-list |
| `.dev.vars` | never shipped, in any form; the deployment guide shows one for local `wrangler dev` |
| `qa/`, `private/`, `.hermes/`, `*.log`, dumps, exported reports | deny-list: QA artifacts and personal data |
| `sources/`, `release/`, `assets/` | repository-only inputs, not runtime material |
| `LICENSE` / `NOTICE.md` in the engineer and owner-Cloudflare packages | RC.1 behaviour for the engineer archive, unchanged here; the owner local backup package does ship `LICENSE` |

## 7. Reproduce

```bash
python tools/build-rc2-packages.py --self-test-scan        # scanner still bites: 9/9 positives
python tools/build-rc2-packages.py --deterministic         # three zips into dist/
python tools/build-rc2-packages.py --verify interop        # 3 clean installs + the end-to-end run
```

`--verify engineer|owner-cloudflare|owner-local-backup` runs one clean install on its own;
`--keep` leaves the extraction directories so a reviewer can look. The zips are git-ignored —
the builder and this evidence are what the branch carries.
