# Core connector contracts

Base path on your connector: `/v1`. Every request carries `Authorization: Bearer <token>`
(the bridge forwards the client credential it verified) and `Content-Type: application/json`.
Ids are opaque strings (`[A-Za-z0-9-]{1,64}` locally). Timestamps are ISO-8601 UTC.

A request record (bilingual, both languages always present, empty string allowed):

```json
{
  "id": "RFQ-2026-0042",
  "revision": 3,
  "status": "draft | pending_review | approved | rejected | published | closed",
  "title":      {"ar": "...", "en": "..."},
  "company":    {"ar": "...", "en": "..."},
  "sector":     {"ar": "...", "en": "..."},
  "description":{"ar": "...", "en": "..."},
  "location":   {"ar": "...", "en": "..."},
  "reference":  "PLATFORM-REF",
  "platform":   "supply | build | industry",
  "expiry":     "2027-01-31",
  "reporting":  {"platformId": "made-eg", "publishedAt": "...", "expiresAt": "...", "reference": "..."},
  "offers":     [],
  "activity":   [],
  "collection": "active | archived | deleted"
}
```

## list

`GET /v1/rfqs?status=&sector=&updated_since=`
→ `200 {"items": [<record>], "total": n, "next_cursor": "opaque-or-null"}`
Platforms that cannot list return the platform's own pagination verbatim in `next_cursor`.

## read

`GET /v1/rfqs/{id}` → `200 {record}` · `404 not_found`

## create

`POST /v1/rfqs` body `{record}` → `201 {id, revision, status:"draft", url?}`
The platform assigns its own id; the bridge never invents one. Creating never publishes.

## update

`PATCH /v1/rfqs/{id}` body `{revision, record}` → `200 {id, revision}`
`409 revision_conflict` when your stored revision differs — never silently overwrite.
Any update revokes a previous owner approval; that is intended.

## approve

`POST /v1/rfqs/{id}/approve` body `{revision, approved_by, approved_at}` → `200 {id, revision, status:"approved"}`
Approval records a decision. It must not publish.

## publish

`POST /v1/rfqs/{id}/publish` body `{revision}` → `202 {id, url, published_at}` (or `200`)
Requirements: the revision must be the approved one; `url` must be public `https`, credential-free,
stable, and render the request anonymously. Asynchronous platforms answer `202 {status:"pending"}`
and are discovered later by `sync` — a fabricated URL is a hard failure of this contract.

## unpublish

`POST /v1/rfqs/{id}/unpublish` body `{reason?}` → `200 {id, published:false, withdrawn_at}`
The public URL must stop serving the request. Answering `200` without withdrawing is a failure.

## soft_delete / restore

`DELETE /v1/rfqs/{id}` → `200 {id, collection:"deleted", restorable_until}`
`POST /v1/rfqs/{id}/restore` → `200 {id, collection:"active"}`
Hard deletes are out of contract.

## sectors

`GET /v1/sectors` → `200 {"items":[{"id","name":{"ar","en"}}], "total":n}`

## attachments

`POST /v1/rfqs/{id}/attachments` body `{language:"ar|en", slot:0..2, name, content_type, content_base64, sha256}`
→ `201 {id, name, size, sha256}` · `413 payload_too_large` · `422 unsafe_attachment_name` ·
`422 sha256_mismatch`

`GET  /v1/rfqs/{id}/attachments/{language}/{slot}` → `200 {name, content_type, content_base64, sha256}`
`DELETE /v1/rfqs/{id}/attachments/{language}/{slot}` → `200 {deleted:true}`

Rules: 1 byte … 10 MiB, digest recomputed on read, slots `0..2`, refuse separators, `..`,
control characters, Windows device names and hidden files rather than renaming them.

## suppliers / customers

`GET /v1/suppliers?q=` → `200 {"items":[{"id","name","country","contacts":[{"email","phone"}]}]}`
`POST /v1/suppliers` body `{name, country, sectors[], categories[]}` → `201 {id}`
Same shape under `/v1/customers` for buyer records. Contacts are only returned when the platform
exposes them; an empty list is a real answer, not an error.

## quotations

`GET /v1/quotations?rfq_id=` → `200 {"items":[{"id","rfq_id","supplier_id","status","amount","currency","received_at","attachments":[]}]}`
`POST /v1/quotations` body `{rfq_id, supplier_id, amount, currency, received_at}` → `201 {id}`

## email

`POST /v1/emails` body `{rfq_id, subject, body, recipients[]}` → `201 {id, state:"draft"}`
The bridge only dispatches emails the owner approved (`approved` → `queued` → `sent`).
Your connector answers with the real provider result; `sent` may only be claimed when the
provider accepted the message. `cancelled` is terminal.

## export

`GET /v1/export?format=json|csv&rfq_id=` → `200 {format, content}` (CSV per RFC 4180)

## sync

`POST /v1/sync` body `{since?}` → `200 {"platform_id","checked","updated","published":[],"errors":[]}`
Sync reconciles local and platform state and never rewrites local records silently: differences
are reported and applied only through `update`.

## Capability negotiation

The bridge resolves a capability per platform before calling you. If your platform cannot support
one, answer `501` (or `503 integration_unavailable`). Silence and empty `200`s are worse than an
honest refusal: the bridge treats them as "done", and someone will believe it.
