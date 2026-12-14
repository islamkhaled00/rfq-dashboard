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

- **`Host`**: the bridge accepts exactly two Host values: the socket it listens on
  (`127.0.0.1:8798`) and the host of the configured `RFQ_PUBLIC_ORIGIN`. That allow-list is read
  from configuration at startup - it is never derived from the request - so rewriting `Host` to
  `desk.example.com` works only when `RFQ_PUBLIC_ORIGIN` names that host. Otherwise the request
  is refused with `Invalid Host`; never disable the check.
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

## The public OAuth origin (`RFQ_PUBLIC_ORIGIN`)

The bridge is an OAuth 2.1 authorization server, so it has to know its own public address. That
value is **configuration, never a header**:

- `RFQ_PUBLIC_ORIGIN=https://desk.example.com` (or the one-line file named by
  `RFQ_PUBLIC_ORIGIN_FILE`) is validated once at startup. It must be scheme + host + optional
  port: a path, a query, a fragment or embedded credentials are refused.
- Outside local mode the value is required and must be `https`. A loopback issuer is refused in
  production. An invalid or missing production value is a startup failure, not a repair.
- Local development keeps working: with nothing configured the issuer is
  `http://127.0.0.1:<port>`; an explicit loopback origin is also accepted.
- One value drives the issuer, both `/.well-known` documents, the advertised authorization,
  token, registration and revocation endpoints, the `resource` value, and the token audience.
- Redirect URIs stay exact-match against the registered list - the origin change does not relax
  authorization-request validation and introduces no open redirect.

`Host` and `X-Forwarded-Host` / `X-Forwarded-Proto` / `Forwarded` are **never** read to build any
of that, because a caller controls them: deriving the issuer from a header would let anyone mint
metadata - and therefore token audiences - for an origin they choose. A request that arrives with
a `Host` outside the configured allow-list is refused with `403 Invalid Host`; a spoofed
`X-Forwarded-Host` changes nothing and is ignored.

## Checklist before exposing

1. `APP_ENV=production`, `RFQ_PUBLIC_ORIGIN=https://<public-host>`, `OWNER_GATEWAY_URL`,
   `OWNER_GATEWAY_VERIFY_SECRET`, `OWNER_GATEWAY_REQUIRED=1`, `RFQ_COOKIE_SECURE=1` set; the
   process refuses to start otherwise.
2. TLS only; HSTS at the proxy.
3. `client_max_body_size` and `RFQ_ATTACHMENT_MAX_BYTES` agreed with the owner.
4. `/mcp` exposed only after RC.1 authorization; it is not needed for the browser UI.
5. `RFQ_REQUIRE_WORKER=1` if the bridge must never authorize locally. It is a runtime switch, not
   a test flag: with it set, every protected operation needs an Owner Gateway decision and every
   failure mode (missing configuration, connection refused, timeout, 5xx, malformed response,
   denied credential, dead shared limiter) refuses the call. There is no fallback to the local
   permissive path. Owner administration and emergency recovery keep working while the gateway is
   unreachable, because they never ask it.
