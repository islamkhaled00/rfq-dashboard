# MOCK connector — development only

`server.py` is a stdlib HTTP service that implements the RFQ Desk connector contract in memory.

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
approval opened no connection at all.

## Delivery guarantees

The bridge claims at most one transport attempt per approval and does **not** claim exactly-once
external delivery. Read `DELIVERY-GUARANTEES.md` before quoting any delivery property, and note
that publishing here targets `https://mock.invalid/...` — a log entry is not a live page.

