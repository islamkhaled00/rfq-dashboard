# RFQ Desk v19 RC.1 — plan

Status: building · owner: the planner session (orchestrator)

Base branch `v19`. Baseline `6b5c22e` plus the preserved RC.1-B.1 harness corrections, checkpointed
at `refs/checkpoints/rc1-b1-harness` (`2363e6a`). Approved release `v19.0.0-beta.2.1` and every
earlier tag/asset stay untouched.

## Goal

Close RC.1 end to end (B.1, B.2, C, D, E, F, G, H) on the existing stack — Python bridge, existing
JS dashboard, SQLite business DB, Cloudflare Worker + D1 owner gateway, 55 MCP tools — without
weakening a security assertion, and hand the owner a tested release candidate plus owner-run
deployment procedures.

## Out of scope

Rust rewrites; dashboard redesign; database replacement; new tools or features; publishing a
release; any production/Cloudflare/remote-D1 action; sending real email or publishing real RFQs;
touching the owner's `wrangler.toml` or `.dev.vars`.

## Decisions already made

1. Parallel sessions work in isolated worktrees with disjoint `owns` globs; only the orchestrator
   merges into `v19`. Reason: two writers on `worker.js` or `server.py` would silently clobber.
2. Test harness lifecycle: fixtures are written before a Worker starts, and CLI access while a
   Worker runs is a hard error (`_worker_active` guard). Reason: the intermittent failures were
   CLI/Workerd contention on one SQLite file, not security defects.
3. Runtime credential rotation is exercised through the Worker API, not by editing `token_jti`.
   Reason: it tests the real path and removes the second writer.
4. Negative security assertions stay single-shot; retries are bounded and only for confirmed
   transient lock conditions of fixture writes.
5. Verification has three levels (targeted → unit acceptance → integrated acceptance); expensive
   suites run only on a frozen revision. Reason: the project spent weeks re-running green suites.

## Risks

- Intermittent CLI/workerd contention reappearing in a new form → the guard now fails loudly;
  earliest check is one full migration suite run.
- Two sessions editing `worker.js` → merge conflict; earliest check is `git diff` review at claim.
- Package drift from source → rebuild package from the frozen commit and install it in a temp dir.
- Long suites (≈10 min each) exhausting the window → schedule one heavy suite at a time.

## Units (one session each)

| unit | role | what | owns | depends | proof |
|---|---|---|---|---|---|
| u1 | implementer | RC.1-B.1 harness + B.2 migration compatibility + owner runbook | `ai_bridge/test_d1_migration.py`, `ai_bridge/test_rotation_stress.py`, `owner-gateway/migrations/**`, `docs/migration/**` | — | 5×15 + reverse 15 + stress 2 |
| u2 | implementer | RC.1-C approval binding with mock SMTP/connector | `ai_bridge/test_rc1_binding.py`, `ai_bridge/mailer.py`, `ai_bridge/connectors.py`, `mock_connector/**` | u1 | binding suites + mock captures |
| u3 | implementer | RC.1-D authorization matrix + credential/OAuth lifecycle | `owner-gateway/worker.js`, `owner-gateway/operation-policy.js`, `ai_bridge/authz.py`, `ai_bridge/test_owner_gateway.py` | u1 | policy coverage + adversarial |
| u4 | implementer | RC.1-E PDF isolation, Excel contract, CI | `ai_bridge/test_pdf_isolation.py`, `tools/pdf/**`, `.github/workflows/**` | u1,u2,u3 | PDF artifacts + CI run |
| u5 | implementer | RC.1-F engineer package | `tools/build-engineer-package.py`, `engineer/**`, `docs/deployment/**` | u1..u4 | package install evidence |
| u6 | implementer | RC.1-G/H owner deployment prep + ChatGPT MCP guide | `docs/rc1/**`, `qa/RC1_MASTER_STATUS.md` | u1..u5 | docs + checklist |
| aud | auditor | break the merged result | `qa/audit/**` | u1..u6 | audit.md verdict |

## Definition of done

- every unit merged, each with an approved review (no open blocker);
- the auditor's `04_audit/audit.md` says `verdict: clean` with a real command behind it;
- the project gate green in `05_verify/verify.md` and again at `finalize`;
- `06_ship/FINAL.md` signed by the final reviewer with a decision.
