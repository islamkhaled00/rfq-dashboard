# SSRF residual risk — Beta.2 (P0-3)

Scope: what `ai_bridge/netguard.py` enforces, what it deliberately does not, and what a
deployment still has to do. Written by the author of the code; this is not an independent
audit.

## What the code enforces (tested in `ai_bridge/test_netguard.py`, 16 tests)

| Control | Implementation |
|---|---|
| Scheme | `https` only; `http` only under `allow_development`, which is force-disabled when `RFQ_ENV=production` |
| Authority parsing | no userinfo, no fragment, no percent-encoded or backslash-obfuscated host, no trailing dot, no empty host |
| Reserved names | `localhost`, `metadata`, `metadata.google.internal`, `.local`, `.internal`, `.localdomain`, `.home.arpa` |
| Ports | 443 / 8443 (`PRODUCTION_PORTS`) in production; development must name its own port explicitly |
| Address policy | every answer (IPv4 + IPv6) checked against all non-public ranges, including `0.0.0.0/8`, `100.64.0.0/10`, `169.254.0.0/16`, `::ffff:0:0/96`, `fd00:ec2::254`; a mixed public/private answer set is refused |
| DNS rebinding | resolution happens **once**, the request is dialled to the checked IP, and TLS is negotiated with the real hostname (SNI + certificate verification), closing the check/use gap |
| Redirects | never automatic: each hop is re-validated against the same policy, hop limit 3, `Authorization`/`Cookie` dropped when the host changes |
| Resource limits | wall-clock timeout (default 10 s), response byte cap (default 2 MiB, hard max 64 MiB), redirect cap |
| Audit | `Connectors.fetch` records every attempt, including refusals, in `connector_ops` |

## What the code cannot do

1. **Egress is still the operator's job.** The bridge can be told to dial any *public*
   address. A host firewall / cloud egress policy must still restrict outbound traffic to
   the platforms the owner actually uses. Application code cannot replace this.
2. **A malicious hosting administrator is out of scope.** Whoever runs the bridge can read
   its database, blobs and environment, and can change this file. That limitation is
   documented in `SECURITY_REPORT.md` and is not fixable from inside the process.
3. **TLS trust is the host trust store.** `ssl.create_default_context()` is used; a
   machine with a tampered CA bundle is not defended against.
4. **Response bodies are not scanned.** A permitted platform may return hostile content;
   it is passed to the caller as untrusted data (see the prompt-injection rules in
   `SECURITY_HARDENING_REPORT.md`). Nothing here executes or interprets it.
5. **DNS answers themselves are attacker-influenced.** A name controlled by an attacker can
   answer with a public address now and a different public address later. Both are checked;
   neither is "the right platform". Destinations must come from the owner's platform
   registry, not from record content.
6. **Registration-time DNS is not checked.** `platforms.validate_base_url` validates the
   URL authority only, so registering `https://api.example.com` succeeds even if its DNS is
   later pointed at an internal host. The connection-time check (step 4 above) is what
   refuses that request.

## Deployment requirements still outstanding

- Default-deny egress for the bridge process, allowing only the registered platform hosts.
- Run with `RFQ_ENV=production` so the development switch cannot be enabled.
- Keep `owner-gateway` and the bridge on separate hosts (see `SECURITY_HARDENING_REPORT.md`).
- Alert on `connector_ops` refusals: a burst of `outbound_refused (rebinding)` is a probe.
