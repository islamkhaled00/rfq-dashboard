# Deployment: same-origin reverse proxy

The production build contains **no localhost address**. `src/features/rfq/central-api.ts` reads
`VITE_BRIDGE_URL` at build time; production builds set nothing, so every UI call is same-origin
(`/api/ai/...`) and the reverse proxy decides where it goes. Development uses
`.env.development` (`VITE_BRIDGE_URL=http://127.0.0.1:8798`) because vite and the bridge run on
different ports there.

## Required production layout

```
https://desk.example.com/            -> static UI (dist/)
https://desk.example.com/api/ai/     -> ai_bridge (127.0.0.1:8798)
https://desk.example.com/mcp         -> ai_bridge (only when MCP is approved for exposure)
https://owner.example.com/           -> owner-gateway Worker (independent origin)
```

Nginx example:

```nginx
server {
  server_name desk.example.com;
  root /srv/rfq-desk/dist;
  location / { try_files $uri /index.html; }

  # No caching, no transformation: the bridge sets its own security headers.
  location /api/ai/ {
    proxy_pass http://127.0.0.1:8798;
    proxy_http_version 1.1;
    proxy_set_header Host 127.0.0.1:8798;   # the bridge validates Host
    proxy_set_header Origin $http_origin;   # the bridge validates Origin
    proxy_buffering off;                    # 25 MiB attachment streams
    client_max_body_size 32m;               # must be >= RFQ_ATTACHMENT_MAX_BYTES
    proxy_request_buffering off;            # stream, never spool the whole file
  }
}
```

Why each line matters:

- **`Host`**: the bridge refuses any Host other than the one it was started with. If the proxy
  rewrites it to `desk.example.com`, start the bridge with `--public-host desk.example.com` (or
  set the equivalent option) instead of disabling the check.
- **`Origin` pass-through**: cookie-authenticated mutations require the exact UI origin plus
  `X-RFQ-Review`. A proxy that strips or rewrites `Origin` will turn every owner action into 403.
- **`proxy_request_buffering off`**: without it nginx buffers the whole upload before forwarding,
  which defeats streaming and doubles disk use.
- **`client_max_body_size`**: must be at least the attachment ceiling, otherwise the transfer
  fails at the proxy with a 413 that the UI reports as "too large".

## Verification (run against the proxy, not the backend directly)

```bash
curl -s -o /dev/null -w '%{http_code}\n' https://desk.example.com/api/ai/status
curl -s -H 'Origin: https://desk.example.com' -H 'X-RFQ-Review: 1' \
     -H 'Content-Type: application/json' -d '{"enabled":true}' \
     https://desk.example.com/api/ai/config
# cookie must be Secure in production (RFQ_COOKIE_SECURE=1 is enforced at startup)
curl -sI https://desk.example.com/api/ai/attachments/blob/<rfq>/ar/0
```

## What the proxy must not do

- Terminate and re-originate the session cookie (it is `HttpOnly`, `SameSite=Strict`, `Path=/api/ai`).
- Inject CORS headers; the bridge already allows exactly one origin.
- Cache `/api/ai/*` responses (all carry `Cache-Control: no-store`).
- Serve the owner console — that lives on the Worker origin and must never be proxied here.

## Checklist before exposing

1. `APP_ENV=production`, `OWNER_GATEWAY_URL`, `OWNER_GATEWAY_VERIFY_SECRET`, `OWNER_GATEWAY_REQUIRED=1`,
   `RFQ_COOKIE_SECURE=1` set; the process refuses to start otherwise.
2. TLS only; HSTS at the proxy.
3. `client_max_body_size` and `RFQ_ATTACHMENT_MAX_BYTES` agreed with the owner.
4. `/mcp` exposed only after RC.1 authorization; it is not needed for the browser UI.
