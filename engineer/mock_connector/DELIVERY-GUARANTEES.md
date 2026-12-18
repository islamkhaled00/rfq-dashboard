# Delivery guarantees — what this build does and does not claim

This note sits next to the mock connector because the mock is where the claim is easiest to
misread: a green binding test says *the approved payload is what reached the transport*, not
*the message arrived exactly once*.

## Claimed

1. **The approval names the exact payload.** An approval is a single-use record bound to
   `(client, tool, target, params_digest)`. `params_digest` is a SHA-256 over a canonical JSON
   form of the operation: for email, the recipients, cc, bcc, subject, body digest, attachment
   set and freshness stamp; for publication, the platform, the record revision digest and the
   attachment set.
2. **The payload that reaches transport is the approved one.** The email engine renders the
   message from the stored row and the stored attachment bytes (re-hashing every attachment on
   read), and the publication executor recomputes the intent from the **stored** record. A
   caller's copy of a record cannot change what is dispatched.
3. **At most one transport attempt per approval.** The approval is consumed before the socket
   is opened. Two concurrent executions holding the same approval produce exactly one dispatch;
   the loser is refused with `approval_required` (428) and touches no transport.
4. **No silent substitution.** Changing any material field after approval — a recipient, a cc,
   a bcc, the subject, the body, the referenced RFQ, an attachment added, removed or replaced,
   the stored publication platform, or the stored record revision — makes the digest differ, so
   the operation is refused *before* any outbound call. "The approval no longer matches" and
   "no transport call happened" are the same event, and the tests assert both.
5. **A failure is reported, never invented.** A provider or connector that fails or does not
   answer leaves the row in `failed` / the call in `unknown`; nothing is retried automatically
   and no state is reported as `sent`/`published` unless the transport said so.
6. **The result is written back into the record.** After an attempt that reached a connector, the
   stored record's `delivery[]` carries one entry per platform (`platformId`, the connector's own
   `status` verbatim, `published`, the stored `revision`, and `externalId`/`url`/`publishedAt`
   only when the connector returned them, or the failure text). A pending answer stays pending:
   `202 {"status": "pending"}` records no url and is never counted as published. A refusal before
   the attempt (no approval, no capability, no connector) writes nothing at all.

## Not claimed

* **Exactly-once external delivery is NOT claimed.** This process cannot tell a lost response
  from a lost record: a connector that accepted a publish and then failed to answer leaves the
  outcome unknown, and the approval is already spent. The same holds for email — `sent` means
  *the provider accepted the message*, never *the recipient received it*.
* **At-least-once retry is not claimed either.** There is no automatic retry after an unknown
  outcome. Retrying needs a new owner approval, because that is the only authority this build
  recognises for a second attempt.
* **`delivered` is not proof of delivery.** The `sent -> delivered` transition is an external
  receipt or DSN, recorded when (and only when) one arrives; the mock provider never produces
  one.
* **The mock connector is not a platform.** It publishes to `https://mock.invalid/...`, keeps
  state in memory and dies with its process. Its publication log proves what was *sent* to a
  connector, not that anything exists on the internet.

The machine-readable form of this note is `DELIVERY_SEMANTICS` in `ai_bridge/connectors.py`, and
`ai_bridge/test_rc1_binding.py` asserts that this file and that constant still agree.
