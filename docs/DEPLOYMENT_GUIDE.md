# DEPLOYMENT_GUIDE — v19

## Local (engineer server)
The archive you were given contains no launcher script; these are the actual commands, run from
the extracted folder with the project's Python on `PATH`:

```bash
pnpm install --frozen-lockfile
node node_modules/vite/bin/vite.js --port 8788 --strictPort --host 127.0.0.1   # UI
python -m ai_bridge --port 8798 --ui-origin http://127.0.0.1:8788 \
       --data-dir /srv/rfq-data                                               # bridge
```

Open the single-use link written to `/srv/rfq-data/owner-access.html` once to mint the owner
session; the data directory must live outside the project tree.

For the production same-origin layout (TLS, `/api/ai` proxied, unbuffered 25 MiB streams) follow
`docs/security/PRODUCTION_PROXY.md`, including the nginx `Host`, `Origin`, body-size and buffering
directives and the verification commands in that document.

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
