# Independent review corrections — Beta.2.1

Scope: the P0 findings raised against the published Beta.2 archives. No redesign, no new
features. Each item states what was wrong, what changed, and the test that fails if it regresses.

## 1. MCP attachment deletion bypassed the approval policy — fixed

`delete_attachment` over MCP called `require` + `require_rfq` and then deleted the bytes. The HTTP
route required an owner approval; the MCP tool did not, so an agent credential could delete
stored files without one.

Both paths now run the same check: a non-owner caller needs a single-use approval bound to this
exact attachment, and `approvals.consume` is called before `attachments_store.delete`.
`test_review_corrections.test_01` proves the refusal (and that the bytes survive);
`test_02` proves the approved path succeeds.

## 2. Approval binding was too coarse — fixed

HTTP deletion approved `params['rfq']` only, so an approval granted for one file authorised
deleting any attachment on that RFQ, including a replacement uploaded afterwards.

The approval now binds `{rfq_id, language, slot, sha256}` of the file **currently stored**.
`test_03` shows an approval for slot 0 cannot delete slot 1; `test_04` shows that replacing the
file invalidates the approval because the digest changed.

Binding table for every sensitive operation is in
`engineer/contracts/beta2-security-contracts.md`, and `download_backup` now needs a gateway
approval even for an owner-kind credential in authoritative mode (`exempt_owner=False`).

## 3. Sensitive export policy was inconsistent — fixed

`export_csv` and `export_archive` used non-consuming `assert_granted` (one approval could authorise
unlimited repeats), and `export_json`, `export_excel` and `export_pdf` had no approval path at all.

All five formats now consume exactly one approval, bound to `{format, rfq_id, platforms}`, before
the export runs, and `export_pdf` binds the `rfq_id` when the report is for a single RFQ.
`test_05` asserts every format refuses without an approval; `test_06` proves a second export is
refused (no replay); `test_07` proves an approval for `json` does not authorise `csv`.
`test_08` proves a platform-scoped commercial export still works without extra confirmation, so
ordinary use is untouched.

## 4. PDF statistics leaked cross-platform totals — fixed

`export_pdf` ran `SELECT state, COUNT(*) FROM emails GROUP BY state` and
`SELECT COUNT(*) FROM quotations` over the entire database, so a single-platform caller's report
carried other platforms' totals.

Both queries are now restricted to the caller's authorized RFQ ids (from
`PlatformScope.visible_drafts`), and the report's request count uses the scoped entry list rather
than recomputing the master list. `test_09` builds two platforms with distinct known counts and
asserts 2 for the unrestricted caller, 1 for the platform-scoped caller, and 1 for a single-RFQ
report.

## 5. Documentation corrected

| File | Was | Now |
|---|---|---|
| `engineer/ENGINEER_INTEGRATION_GUIDE.md` | "1 byte … 10 MiB per file" | distinguishes the inline MCP limit from the dedicated 26 MiB transfer routes and their quotas |
| `engineer/examples/env.example` | `ATTACHMENT_MAX_BYTES=10485760` | `RFQ_ATTACHMENT_MAX_BYTES=27262976` and `RFQ_ATTACHMENT_DAILY_QUOTA=209715200` |
| `owner-gateway/README.md` | "Cache the verify result for no longer than 60 seconds" | direct, uncached verification per protected request, with the token/revocation model described |
| `docs/CHATGPT_CONNECTION_GUIDE.md` | OAuth "not implemented" | the implemented discovery, PKCE, rotation, consent and revocation flows, with real-account compatibility explicitly left to RC.1 |
| `docs/DEPLOYMENT_GUIDE.md` | `python launch_local.py` (not in the archive) | the actual `node vite` + `python -m ai_bridge` commands and a pointer to the proxy configuration |
| `PRODUCTION_READINESS_CHECKLIST.md` | stale OPEN items | every item re-stated from this release, with the correction table above |
| `SECURITY_TEST_REPORT.md` | 178 / 22 test counts | regenerated from the final run |

## 6. Engineer package

The package is now self-contained: `connector_sdk/` (SDK + mock server), `docs/PRODUCTION_PROXY.md`
(the real reverse-proxy configuration), the security test report and the readiness checklist travel
with the contracts, the generated registry/OpenAPI/scopes, the examples and the contract tests.
20 entries, 55 tools, no credentials.

## Not claimed

No independent security certification. No live platform publication, no real email delivery, no
ChatGPT connectivity, no Cloudflare deployment. Those remain RC.1 activities.
