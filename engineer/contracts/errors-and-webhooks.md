# Errors, webhooks and synchronization

## 1. Structured error codes

Every failure answers `{"error": "<code>", "detail": "<optional human text>"}`.
A code is a promise: it is stable, machine-readable and never replaced by a stack trace.

| Code | Status | Meaning |
|---|---|---|
| `integration_unavailable` | 503 | no connector is configured for that capability on that platform |
| `kill_switch_active` | 503 | the owner gateway kill switch is on; nothing on the data plane runs |
| `owner_authentication_required` | 401 | owner credential missing on an owner-only endpoint |
| `invalid_token` | 401 | token malformed, expired or forged |
| `revoked_or_disabled` | 401 | credential revoked or client disabled |
| `missing_scope` | 403 | the client lacks the scope the tool declares |
| `owner_consent_required` | 401 | OAuth authorize needs the owner to sign in first |
| `email_not_submitted` | 409 | a draft was never submitted for approval |
| `email_not_approved` | 409 | sending before owner approval |
| `email_in_flight` | 409 | previous attempt never recorded a result; refusing to double-send |
| `email_already_sent` | 409 | duplicate delivery refused |
| `email_cancelled` | 409 | cancelled is terminal |
| `invalid_transition` | 409 | state machine refusal (`draft → sent`, etc.) |
| `backup_owner_only` | 403 | a full database copy needs an owner credential |
| `attachment_not_found` | 404 | no attachment in that slot |
| `attachment_bytes_missing` | 410 | a row exists but its bytes are gone |
| `attachment_corrupt` | 500 | stored bytes do not match their digest |
| `unsafe_attachment_name` | 422 | separators, traversal, reserved or control characters |
| `sha256_mismatch` | 422 | payload digest differs from the declared one |
| `payload_too_large` | 413 | above the storage bound (10 MiB) |
| `invalid_base64_payload` | 422 | upload body is not valid base64 |
| `revision_conflict` | 409 | the record moved on; reload and re-review |
| `not_found` | 404 | unknown id / route |
| `gateway_error` | 500 | the Worker itself failed; retry later, do not retry blindly |
| `invalid_recovery_code` | 401 | recovery code unknown, expired or already used |

### Status discipline

- `4xx` — a decision you made; the caller must change the request.
- `5xx` — you broke; the caller may retry with backoff.
- Never `200` for work that did not happen. Never `503` as a stand-in for "not implemented on my
  side" when the contract says the capability is supported.

## 2. Webhook contract

The bridge pushes state changes to connectors that declare a webhook endpoint. Delivery is
at-least-once, so handlers must be idempotent on `event_id`.

```http
POST <your-webhook-url>
X-RFQ-Event: rfq.approved
X-RFQ-Delivery: <uuid>
X-RFQ-Signature: sha256=<hex HMAC of the raw body, key = the webhook secret the owner gives you>
```

```json
{
  "event_id": "01J...",
  "event": "rfq.approved | rfq.published | rfq.unpublished | rfq.deleted | rfq.restored | quotation.received | email.sent | sync.completed",
  "at": "2026-12-11T10:00:00Z",
  "rfq_id": "...",
  "revision": 4,
  "data": { }
}
```

Rules:

- Verify the signature over the **raw** body before parsing; reject on mismatch with `401`.
- Answer `2xx` within 10 seconds; do the work asynchronously.
- Duplicate `event_id` must be a no-op.
- A webhook must never publish, approve or delete anything on its own — it is a notification,
  not an authorization. The bridge ignores webhook-triggered state changes.
- Retries use exponential backoff for 24 hours, then the attempt is audited and dropped.

## 3. Synchronization contract

```
POST /v1/sync {"since": "2026-12-01T00:00:00Z"}
→ 200 {
  "platform_id": "made-eg",
  "checked": 128,          # records examined on the platform
  "updated": 3,            # local revisions created from real differences
  "published": [{"id": "...", "url": "https://..."}],
  "errors": [{"id": "...", "error": "revision_conflict"}]
}
```

- `since` is advisory; a platform that cannot filter by time returns `400 unsupported_filter`
  and the bridge falls back to a full pass.
- `updated` may only reflect differences you actually found. Reporting `updated: 0` while the
  platform changed is a contract violation.
- Conflicts are reported, never resolved by overwriting the local record.
- A sync that discovers a publication must return its real URL; invented URLs are rejected.
- Sync never deletes: deletions arrive as `collection:"deleted"` records from the platform.

## 4. What this build does *not* do

The local bridge ships **no** connector implementation. Every publish, unpublish and sync call
answers `503 integration_unavailable` until an authorized connector is registered — an honest
state, not a defect to be papered over. Once your connector is registered and enabled in
Owner Console → Platforms, those paths execute for real and are audited per operation.
