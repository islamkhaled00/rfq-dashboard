# DEPLOYMENT_GUIDE — v19

## Local (engineer server)
```bash
python launch_local.py            # UI 8797, bridge 8798, loopback only
```
Open `private-v19/owner-access.html` once to mint the owner session. Data lives in `private-v19/`.

## Public gateway (needed for ChatGPT)
The app is loopback-only. Expose it over HTTPS with an owner-controlled edge:
- Cloudflare Workers/Tunnel + Access, or
- any reverse proxy you control with a valid certificate.

Never expose 8798 directly to the internet without TLS and the OAuth layer; without OAuth, only
bearer-token clients can connect, and the token can be leaked.

## Cloudflare Workers sketch (owner-owned free tier)
```
wrangler.toml
name = "rfq-gateway"
main = "worker.js"
compatibility_date = "2026-01-01"
[vars]
UPSTREAM = "https://your-tunnel-host"
```
`worker.js` forwards `/mcp` and `/api/ai/*` with the original headers and rejects everything else.
This is a **configuration sketch**, not a deployed service: no account, DNS, or token exists in this
repository, and none was created.

## Independence and limits
The owner gateway controls credentials, kill switch, and audit. It cannot revoke the engineer's
administrative access to the hosting server: if the engineer can read the database or the process
environment, they can bypass any gateway policy. Real independence requires hosting the database
(or at least the credential/authorization store) on infrastructure only the owner controls.
Offline behaviour: if the gateway is unreachable, integrations fail closed (no publish), while the
owner UI keeps working locally.
