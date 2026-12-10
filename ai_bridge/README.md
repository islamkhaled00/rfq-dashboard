# Local RFQ MCP bridge

From `E:/ux/ui/rfq-shadcn-admin`:

```bash
python -m ai_bridge --port 8791 --data-dir E:/ux/ui/rfq-ai-private --ui-origin http://127.0.0.1:8788
python -m unittest ai_bridge.test_bridge -v
```

No installation was performed. Uses the installed official MCP SDK 2.3.0 `MCPServer` (not FastMCP), Starlette, Uvicorn and SQLite. The service binds **127.0.0.1 only**. No tunnels, account connections, browser-data migrations, mail or publishing connectors exist.

## Owner access

Open `E:/ux/ui/rfq-ai-private/owner-access.html` locally. It contains a single-use owner bootstrap link valid for 15 minutes. Opening it consumes the code and redirects to `http://127.0.0.1:8788/rfq?view=ai`. Never copy the code into chat, reports, screenshots or ZIPs. Restart creates a fresh link and overwrites the previous bootstrap. Bootstrap creates a separate 12-hour HttpOnly SameSite=Strict cookie scoped to `/api/ai`; it is intentionally not Secure because this strictly loopback service uses HTTP. Only one owner session is active at a time. Keep the private data directory restricted to your Windows account; POSIX chmod is not a Windows ACL hardening guarantee.

New stores begin with intake disabled. Use owner configuration to enable it. Enabled state, proposals and hashed agent/owner secrets persist across restarts. `POST /api/ai/agent-key` with `{}` rotates the singleton agent key and returns `{token,endpoint}` once. Do not persist the raw token in UI storage. Agent keys never grant owner permissions. An owner can edit approved or rejected content; each edit clears review metadata and returns `pending_review`. Agent edits are restricted to pending content.

Owner fetches use `credentials:'include'`. Every owner POST/PATCH requires exact Origin `http://127.0.0.1:8788`, `X-RFQ-Review: 1`, JSON Content-Type, and owner cookie. Only that origin receives credentialed CORS access. Host must be `127.0.0.1:<service-port>`. Cookies cannot be replaced with Bearer agent authorization.

## MCP

Endpoint `http://127.0.0.1:8791/mcp`, opaque `Authorization: Bearer <agent-key>`. Official Streamable HTTP transport, stateless and JSON responses. Tools:

- `rfq_list_requests {}` returns `{items:Proposal[]}`
- `rfq_get_request {id}` returns Proposal
- `rfq_submit_request {data:Submission}` returns Proposal
- `rfq_update_request {id,revision,data:Submission}` returns Proposal

No approval, deletion or publishing tools exist. Business errors inside JSON-RPC tool calls are MCP `isError` results, not HTTP error responses; HTTP owner errors use the frozen `{error:...}` contract. SDK v2 currently serializes these dict tool results as JSON text content; consumers should parse MCP text content if structured content is absent.

Submission rejects unknown fields including status/html, defaults optional contacts to empty strings, preserves plain text and escapes descriptions into bounded bilingual HTML. Source labels are unverified caller metadata. Same normalized original payload/external_id returns the current proposal, even after later review/edit; changing the original submitted payload under that id conflicts. external_id cannot be changed on edits.

## Security and tests

Body limit 256 KiB, including streamed bodies. SQLite mutations use parameterized SQL and `BEGIN IMMEDIATE`; revision conflicts and idempotency decisions happen in the same transaction. Data directories within the resolved project tree are refused, including public/dist and symlink-resolved descendants. API responses are no-store; no bootstrap query/access logging. The private file is replaced by a consumed notice after use.

Tests create isolated scratch under `E:/ux/ui/rfq-ai-test-scratch`, never the user's data directory. Real TCP Uvicorn plus the official MCP HTTP client exercise initialize, discovery, submit, get, list, update and denied actions. Unit tests include concurrent duplicate submission, stale revisions, approval reset, decision protection, schema limits and persistence. No personal browser or external services are used.

Limitations: local same-user filesystem compromise is outside the authentication boundary; the private directory's inherited Windows ACL must be reviewed by the owner. Human UI/browser integration is owned and tested separately. Do not expose this HTTP service remotely or use it as an Internet authentication design.
