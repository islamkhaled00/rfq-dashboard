# Protected execution paths — Beta.2 coverage matrix

Generated from `ai_bridge/server.py` (function bodies + `TOOL_SCOPES`) by
`tools/protected-paths.py`, so it cannot drift silently from the code.

Every MCP tool runs through `require()`, which in authoritative mode obtains a fresh
Worker decision (no cache) and in development mode applies local scopes plus the kill
switch. Targeted operations additionally call `verify_target`, a second decision bound
to the record and platform.

Tools covered: **55**.

| MCP tool | Scope | Platform enforcement | Authoritative revalidation | Audit |
|---|---|---|---|---|
| `delete_attachment` | `attachments.delete` | record (via RFQ) | every call (`require`) + targeted ops (`verify_target`) | yes |
| `download_attachment` | `attachments.read` | record (via RFQ) | every call (`require`) + targeted ops (`verify_target`) | yes |
| `get_attachments` | `attachments.read` | record | every call (`require`) + targeted ops (`verify_target`) | yes |
| `upload_attachment` | `attachments.write` | record | every call (`require`) + targeted ops (`verify_target`) | yes |
| `get_audit_logs` | `audit.read` | global | every call (`require`) + targeted ops (`verify_target`) | yes |
| `download_backup` | `backup.download` | owner-only (full database) | every call (`require`) + targeted ops (`verify_target`) | yes |
| `get_dashboard` | `dashboard.read` | filtered set | every call (`require`) + targeted ops (`verify_target`) | yes |
| `get_dashboard_stats` | `dashboard.read` | filtered set | every call (`require`) + targeted ops (`verify_target`) | yes |
| `get_published_links` | `dashboard.read` | filtered set | every call (`require`) + targeted ops (`verify_target`) | yes |
| `export_archive` | `data.export` | filtered set | every call (`require`) + targeted ops (`verify_target`) | yes |
| `export_csv` | `data.export` | filtered set | every call (`require`) + targeted ops (`verify_target`) | yes |
| `export_excel` | `data.export` | filtered set | every call (`require`) + targeted ops (`verify_target`) | yes |
| `export_json` | `data.export` | filtered set | every call (`require`) + targeted ops (`verify_target`) | yes |
| `export_pdf` | `data.export` | record (via RFQ) | every call (`require`) + targeted ops (`verify_target`) | yes |
| `approve_email` | `mail.approve` | record (via email) | every call (`require`) + targeted ops (`verify_target`) | yes |
| `hold_email` | `mail.hold` | record (via email) | every call (`require`) + targeted ops (`verify_target`) | yes |
| `get_email_delivery_report` | `mail.read` | global | every call (`require`) + targeted ops (`verify_target`) | yes |
| `get_email_status` | `mail.read` | record (via email) | every call (`require`) + targeted ops (`verify_target`) | yes |
| `cancel_email` | `mail.send` | record (via email) | every call (`require`) + targeted ops (`verify_target`) | yes |
| `resume_email_sending` | `mail.send` | global | every call (`require`) + targeted ops (`verify_target`) | yes |
| `send_email` | `mail.send` | global | every call (`require`) + targeted ops (`verify_target`) | yes |
| `send_rfq_email` | `mail.send` | global | every call (`require`) + targeted ops (`verify_target`) | yes |
| `get_platform_status` | `platforms.read` | global | every call (`require`) + targeted ops (`verify_target`) | yes |
| `list_connector_operations` | `platforms.read` | target platform | every call (`require`) + targeted ops (`verify_target`) | yes |
| `list_platforms` | `platforms.read` | global | every call (`require`) + targeted ops (`verify_target`) | yes |
| `test_platform_connection` | `platforms.read` | target platform | every call (`require`) + targeted ops (`verify_target`) | yes |
| `sync_all_platforms` | `platforms.sync` | global | every call (`require`) + targeted ops (`verify_target`) | yes |
| `sync_platform` | `platforms.sync` | target platform | every call (`require`) + targeted ops (`verify_target`) | yes |
| `get_quotation` | `quotations.read` | record | every call (`require`) + targeted ops (`verify_target`) | yes |
| `get_rfq_recipients` | `quotations.read` | record (via RFQ) | every call (`require`) + targeted ops (`verify_target`) | yes |
| `list_quotations` | `quotations.read` | record (via RFQ) | every call (`require`) + targeted ops (`verify_target`) | yes |
| `generate_report` | `reports.read` | record (via RFQ) | every call (`require`) + targeted ops (`verify_target`) | yes |
| `approve_rfq` | `rfq.approve` | record | every call (`require`) + targeted ops (`verify_target`) | yes |
| `create_rfq` | `rfq.create` | record (create) | every call (`require`) + targeted ops (`verify_target`) | yes |
| `rfq_submit_request` | `rfq.create` | none (tenant-wide data) | every call (`require`) + targeted ops (`verify_target`) | yes |
| `delete_rfq` | `rfq.delete` | record | every call (`require`) + targeted ops (`verify_target`) | yes |
| `publish_rfq` | `rfq.publish` | record (create) | every call (`require`) + targeted ops (`verify_target`) | yes |
| `get_rfq` | `rfq.read` | record | every call (`require`) + targeted ops (`verify_target`) | yes |
| `list_rfqs` | `rfq.read` | target platform | every call (`require`) + targeted ops (`verify_target`) | yes |
| `rfq_get_draft` | `rfq.read` | record | every call (`require`) + targeted ops (`verify_target`) | yes |
| `rfq_get_request` | `rfq.read` | none (tenant-wide data) | every call (`require`) + targeted ops (`verify_target`) | yes |
| `rfq_list_drafts` | `rfq.read` | filtered set | every call (`require`) + targeted ops (`verify_target`) | yes |
| `rfq_list_requests` | `rfq.read` | none (tenant-wide data) | every call (`require`) + targeted ops (`verify_target`) | yes |
| `search_rfqs` | `rfq.read` | filtered set | every call (`require`) + targeted ops (`verify_target`) | yes |
| `restore_rfq` | `rfq.restore` | record | every call (`require`) + targeted ops (`verify_target`) | yes |
| `unpublish_rfq` | `rfq.unpublish` | record | every call (`require`) + targeted ops (`verify_target`) | yes |
| `add_quotation` | `rfq.update` | record (via RFQ) | every call (`require`) + targeted ops (`verify_target`) | yes |
| `add_supplier` | `rfq.update` | global | every call (`require`) + targeted ops (`verify_target`) | yes |
| `rfq_update_draft` | `rfq.update` | record | every call (`require`) + targeted ops (`verify_target`) | yes |
| `rfq_update_request` | `rfq.update` | none (tenant-wide data) | every call (`require`) + targeted ops (`verify_target`) | yes |
| `update_rfq` | `rfq.update` | record | every call (`require`) + targeted ops (`verify_target`) | yes |
| `list_sectors` | `sectors.read` | filtered set | every call (`require`) + targeted ops (`verify_target`) | yes |
| `get_supplier` | `suppliers.read` | global | every call (`require`) + targeted ops (`verify_target`) | yes |
| `list_suppliers` | `suppliers.read` | global | every call (`require`) + targeted ops (`verify_target`) | yes |
| `search_suppliers` | `suppliers.read` | global | every call (`require`) + targeted ops (`verify_target`) | yes |

## REST surface

| Route class | Authority | Notes |
|---|---|---|
| `/api/ai/auth/*` | none (credential entry) | login/activate are Origin+header guarded and throttled; session/logout/password require a session cookie |
| `/api/ai/oauth/{authorize,token,revoke,consent-callback}` | client + PKCE | authorize hands the browser to the Worker consent page; the callback spends a one-shot transaction |
| `/api/ai/oauth/register` | public registration policy | exact redirect URIs are validated and mirrored to the Worker; no token before owner activation |
| every other `/api/ai/*` | owner session (bootstrap cookie or owner-role account) | POST/PATCH also require exact Origin + `X-RFQ-Review`; account mutations require CSRF |
| `/api/ai/accounts*`, `/controls`, `/clients*`, `/audit` | owner only | a member or admin account is rejected (tested) |

## Background and delayed execution

This build has **no durable job queue**: email sending is synchronous inside the request
that asks for it (and requires an approved state), publication/unpublication return
`integration_unavailable` because no connector exists, and synchronization has no
transport. There is therefore no queued action that could later execute with stale
authority. When P1 synchronization and publication jobs are added they must call
`authorize` at execution time; that is a release prerequisite recorded in
`REMAINING_TASKS.md`, not claimed here.

## Gaps stated explicitly

1. The supplier directory is global (no tenant key), so it is not platform-filtered; it
   holds names and contacts, not RFQ or quotation content.
2. Attachment content is authorized through its RFQ record; there is no separate
   per-attachment ACL.
3. Rate limiting is per credential and local to the process; distributed production
   enforcement is not implemented (see `SECURITY_HARDENING_REPORT.md`).
