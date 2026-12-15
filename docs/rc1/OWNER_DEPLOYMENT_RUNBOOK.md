# RC.1 — Owner deployment runbook

**Moved. This file is a pointer, not a procedure.**

The one authoritative runbook is:

> **`docs/migration/OWNER_MIGRATION_RUNBOOK.md`**
> *Owner deployment, migration and rollback runbook — RC.1 (D1 + owner gateway Worker + bridge)*

## Why the migration file is the canonical one

1. **It is the deeper procedure.** Schema/bookkeeping repair (`repair_bookkeeping.sql`), the
   restore-revival analysis, and the mandatory post-restore reconciliation exist only there, and they
   are the parts an operator needs under pressure.
2. **The tests cite it by section.** `ai_bridge/test_migration_compat.py` and
   `ai_bridge/test_d1_migration.py` are referenced from it, and its "what the tests prove / do not
   prove" section is written against those suites.
3. **Two files is what caused the drift.** This file used to be a parallel copy written against an
   earlier plan. By the time RC.1 was implemented it still claimed a hardcoded loopback OAuth issuer
   (`http://127.0.0.1:<port>`) and that `RFQ_REQUIRE_WORKER` was a test-only flag — both wrong at
   `695176f`. A single file cannot disagree with itself.

## Where things are now

| You want | Go to |
| --- | --- |
| What RC.1 changes, in one table | runbook §0.3 |
| REQUIRED INPUT (every value the owner must supply) | runbook §0.1 |
| Preflight, deployed-version identification, schema inspection | runbook §1–§3 |
| Backup export + D1 Time Travel bookmark | runbook §4 |
| Exact order: migrate → deploy → rotate → bridge → verify | runbook §5 |
| Post-migration verification incl. the 401/403 cases | runbook §6 |
| Rollback criteria and commands | runbook §7 |
| Restore, the revival warning, and mandatory reconciliation | runbook §8 |
| Bridge production environment (`RFQ_PUBLIC_ORIGIN`, `RFQ_REQUIRE_WORKER`, `RFQ_COOKIE_SECURE`, `RATE_LIMIT_BACKEND`) | runbook §9 |
| OAuth / consent checks | runbook §10 |
| Credential reissuance (API, owner, OAuth, service) | runbook §11 |
| Owner → engineer handoff and the never-list | runbook §12 and `docs/rc1/CREDENTIAL_HANDOFF.md` |
| Sign-off record | runbook §13 |
| Known gaps, controls stored but not enforced | runbook §14 |
| Post-deploy case-by-case contract (statuses and exact error strings) | `docs/rc1/PRODUCTION_VERIFICATION_MATRIX.md` |
| Engineer-side host, proxy, cookies, health checks | `docs/rc1/ENGINEER_INTEGRATION_GUIDE.md` |

## Status of this document

Preparation only. Nothing in the runbook was executed against Cloudflare while writing it; no
account id, database id, worker name, token or secret value appears in any RC.1 document. Every
production value is written as **REQUIRED INPUT** and is collected in runbook §0.1.

Do not re-create a second deployment procedure here. If a step is missing, add it to the runbook and
leave this pointer alone.
