# Beta.2 contracts: transfers, approvals, isolation, throttling

Everything here is implemented in `ai_bridge/server.py`, `ai_bridge/transfers.py`,
`ai_bridge/approvals.py`, `ai_bridge/directory.py` and `owner-gateway/worker.js`. Numbers and
behaviours are the ones the code enforces.

## 1. Binary attachment transfer

The JSON API keeps a 256 KiB body limit. Large files use three dedicated routes.

| Route | Auth | Behaviour |
|---|---|---|
| `POST /api/ai/attachments/tickets` | bearer client **or** owner session | body `{rfq_id, language: ar\|en, slot: 0-2, name, size, content_type}` → `{ticket, expires_in: 120, max_bytes, upload_url}`. Refuses `413` above the ceiling, `429` above the daily quota, `422` for unsafe names/types, `403` when the record's platform is not granted. |
| `POST /api/ai/attachments/upload` | same credential, plus `X-RFQ-Ticket` | raw `application/octet-stream`. Streamed to a staging file, hashed while streaming, renamed under its digest only after the SHA-256 matches (optionally `X-RFQ-SHA256` to assert it). `201` with `{attachment, sha256, size}`. |
| `GET /api/ai/attachments/blob/{rfq}/{lang}/{slot}` | bearer, or owner session proven by Origin/Referer/Sec-Fetch-Site | the stored bytes with `Content-Disposition`, `X-RFQ-SHA256` (exposed to browser JS) and `Cache-Control: no-store`. |
| `DELETE` on the same path | bearer with `attachments.delete`, or owner session + `X-RFQ-Review` | removes the row; the blob file is deleted only when no other slot references that digest. |

Rules that matter to an integrator:

- A ticket is single-use and bound to the client that requested it; a second redemption is
  `403 unknown_transfer_ticket`.
- Authorization is re-checked **after** the body is streamed and before the bytes are committed.
  A credential revoked, client disabled, platform narrowed or kill switch armed during the
  transfer returns `503/403` and leaves no staging file.
- Quota is reserved inside the write transaction that records usage; a failed commit refunds it.
- `RFQ_ATTACHMENT_MAX_BYTES` (default 26 MiB) and `RFQ_ATTACHMENT_DAILY_QUOTA` (default 200 MiB
  per client per UTC day) are the only limits — the record validator reads the same value.
- MCP `upload_attachment` still accepts small files inline; it is not the large-file path.

## 2. Sensitive-operation approvals

| Route | Auth | Behaviour |
|---|---|---|
| `POST /api/ai/approvals` | bearer client | `{tool, target, params, reason}` → pending approval id. Only `delete_rfq`, `restore_rfq`, `send_email`, `send_rfq_email`, `resume_email_sending`, `download_backup` are requestable. |
| `GET /api/ai/approvals` | owner session | pending list |
| `POST /api/ai/approvals/{id}/decision` | owner session | `{decision: approve\|reject}` |

An approval is bound to `(client, tool, target, sha256(params))`, expires (15 min), is consumed
atomically by the operation it authorises, and cannot be reused for another target or another
payload. Owner credentials (`kind=owner` + explicit all-platform grant) are exempt.

A refusal is `428 approval_required: <tool> on <target> ...` with the params digest prefix, so a
caller can request exactly the approval it needs.

**Known limitation (release blocker B1):** the decision is currently taken by the backend's own
owner session. The Owner Gateway does not yet sign approvals, so a compromised backend could
approve itself. Do not treat this as independent owner authorization.

## 3. Supplier directory isolation

- `suppliers.visibility` is `shared` or `private`; `suppliers.platform` is the owning platform.
- The owner sees everything. Everyone else sees a supplier only when it is `shared`, or when
  `platform` is one of the platforms their credential holds.
- A row with no platform and no classification is **owner-only**; a NULL platform is never read
  as public. Existing rows migrate to `private`.
- `contacts` are private even for a shared entry (`403 contacts_are_private`), and a restricted
  caller cannot append contacts to a shared entry.
- `GET /api/ai/suppliers*` is owner-only; clients read suppliers through the MCP tools
  `list_suppliers`, `search_suppliers`, `get_supplier`, which apply the same rule.
- Reclassification is `POST /api/ai/suppliers/{id}/visibility` with the owner session.

## 4. Throttling

- Sliding window (previous bucket at half weight), one decision per protected call.
- On refusal: HTTP `429` with `Retry-After`, and a body of
  `{error, retry_after, limit, window, retryable: true}`.
- Local mode counts in SQLite. `RATE_LIMIT_BACKEND=worker` moves counting to the Owner Gateway
  (`POST /v1/ratelimit`, service-authenticated, D1 table `rate_limits`), which is shared across
  backend instances; if the Worker cannot answer the call fails closed with `503`.
- `RATE_LIMIT_BACKEND=worker` requires `OWNER_GATEWAY_URL` and `OWNER_GATEWAY_VERIFY_SECRET`, and
  production refuses to start without them.
