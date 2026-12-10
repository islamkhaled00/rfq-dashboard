# CHATGPT_CONNECTION_GUIDE — v19

## Status: NOT CONNECTED
No ChatGPT account, workspace, or public hostname was supplied, so this build ships the server side
only. Nothing in the dashboard claims a live ChatGPT connection.

## Requirements you must satisfy
- A **public HTTPS** endpoint (ChatGPT cannot reach `127.0.0.1`). See DEPLOYMENT_GUIDE.
- OAuth 2.1 with PKCE for custom connectors on supported plans; workspace admins may need to
  enable developer mode / custom connectors. Eligibility is plan-dependent and not something this
  repository can grant.
- The MCP endpoint must be reachable at `https://<host>/mcp` (Streamable HTTP).

## Server side that already exists
- `POST /mcp` Streamable HTTP with Bearer credentials and per-tool scopes.
- Kill switch, per-tool denial audit, rate limiting, `enable_chatgpt` switch.
- `GET /api/ai/openapi` describes scopes and tools.
- Credential kind `chatgpt` with its own scopes and rate limit (never the owner token).

## What is still missing for OpenAI OAuth
`/.well-known/oauth-protected-resource`, `/.well-known/oauth-authorization-server`,
`/authorize` (with PKCE S256), `/token` (code + refresh rotation), dynamic client registration.
These are **not implemented** in v19; until they are, connect through a bearer token issued by the
owner (private/testing path) or wait for the OAuth phase.

## Recommended tool surface for ChatGPT
Read: `get_dashboard`, `list_rfqs`, `get_rfq`, `search_rfqs`, `get_published_links`.
Write with confirmation: `rfq_update_draft` (never publish without explicit owner approval).
Do not grant ChatGPT `rfq.approve`, `rfq.publish`, `clients.admin`, or `controls.admin`.
