# MOCK connector — development only

`server.py` is a stdlib HTTP service that implements the RFQ Desk connector contract in memory,
for **both** record families the bridge publishes: `/v1/rfqs` (the RFQ category) and
`/v1/supplier-requests` (a platform that declares the `supplier_requests` capability). They are
one contract — list, create, read, update, approve, publish, unpublish, soft delete, restore,
attachments — so a supplier request is never published as an RFQ and never needs a second client.

**It is not a platform integration.** It publishes nothing (`https://mock.invalid/...`), stores
nothing on disk, accepts any bearer value and has no authorization of its own. Registering it as a
production platform would be a false claim; the Owner Console is the only place a platform is
registered, and the owner decides.

Use it to:

- see the exact request/response shapes of every capability,
- run `../tests/test_connector_contract.py` before writing your own client,

```bash
python mock_connector/server.py --port 8899
MOCK_BASE=http://127.0.0.1:8899 python tests/test_connector_contract.py
```

Then replace it with your connector and point the same test at it.

## Recording what the connector received

Every publish and unpublish attempt is logged in memory exactly as it arrived, including a
refusal, and served back by `GET /v1/publications`:

```bash
curl -H 'authorization: Bearer dev-token-not-a-secret' http://127.0.0.1:8899/v1/publications
```

`ai_bridge/test_rc1_binding.py` uses that log as the receiving-side proof that the payload an
owner approved is the payload a connector receives, and an empty log as the proof that a refused
approval opened no connection at all. Each entry also carries `collection` (`rfqs` /
`supplier_requests`), the url `path` the bridge addressed, and the whole request body verbatim
under `request`; `ai_bridge/test_publication_rc21.py` compares that body with the approved payload
field for field.

## What a publish answer carries

A synchronous publish answers `202 {"id", "url", "status": "published", "published_at"}`; an
unpublish answers `200 {"id", "status": "unpublished", "published": false, "withdrawn_at"}`. The
bridge copies `status` verbatim into the record's `delivery[]`, so the connector's own word is what
an owner later reads. When a connector reports no status at all, the bridge records what it
observed — `accepted` for a 2xx, `refused` for a refusal, `failed` when the exchange broke — and
never writes `published` on its own.

An RFQ is published once its platform-side revision is approved (`POST /v1/rfqs/{id}/approve`). A
request the bridge publishes carries the owner approval id it already spent (`approval_id` in the
publish body), so this mock accepts that in place of a platform-side approval — the bridge never
calls `/approve` on the platform for a supplier request.

## Simulating an asynchronous platform

`POST /v1/mock/behaviour {"publish": "pending"}` makes the connector answer the contract's
asynchronous case — `202 {"status": "pending"}` with no url and nothing public — and
`{"publish": "published"}` restores the synchronous answer. `GET /v1/mock/behaviour` reads it
back. Only what this mock reports changes; the bridge is not told.

## Delivery guarantees

The bridge claims at most one transport attempt per approval and does **not** claim exactly-once
external delivery. Read `DELIVERY-GUARANTEES.md` before quoting any delivery property, and note
that publishing here targets `https://mock.invalid/...` — a log entry is not a live page.

