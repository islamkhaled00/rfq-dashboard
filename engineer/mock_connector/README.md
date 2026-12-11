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
