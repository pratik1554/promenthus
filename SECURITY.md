# Security Policy

## Supported versions

| Version | Supported |
| --- | --- |
| 0.9.0 (latest) | Yes |
| < 0.9.0 | No — please upgrade |

## Reporting a vulnerability

If you discover a security issue in Promenthus (e.g., authentication bypass, request smuggling,
injection, memory safety, SSRF or path traversal):

- Open a private security advisory on GitHub under the repository's **Security → Advisories**
  tab, or contact the maintainer [@pratik1554](https://github.com/pratik1554) privately.
- Please include reproduction steps, affected platform (Windows / Ubuntu), and impact.
- Avoid opening public issues for unpatched vulnerabilities. You can expect an initial response
  within a reasonable timeframe.

## Deployment notes

- By default the API binds to `127.0.0.1` (loopback only).
- If you bind to a non-loopback interface (`--host 0.0.0.0`), **always pass `--token` (or set
  `PROMENTHUS_TOKEN`)** and restrict access with a firewall. Promenthus serves plain HTTP, so
  use a TLS-terminating reverse proxy for untrusted networks.
- **Health probes**: `GET /healthz` is intentionally unauthenticated and returns only
  `{"status": "ok" | "degraded"}` (used by the Dockerfile `HEALTHCHECK` and container orchestrators).
  Detailed `/api/health` (collector liveness, `last_error`, `persistence_failed`) requires the token
  when `--token` is set.
- **Browser `Origin` policy**: `POST`/`PUT`/`DELETE` require no `Origin` header (non-browser clients),
  an exact match in `--allowed-origins` (`PROMENTHUS_ALLOWED_ORIGINS`), or an `Origin` host:port equal
  to the request `Host` header (same-origin), plus loopback alias on the exact bound port. If your
  reverse proxy rewrites `Host` to an internal name, set `PROMENTHUS_ALLOWED_ORIGINS=https://monitor.example.com`.
  `Origin` checking is enforced on `DELETE` as well as body-reading POST/PUT requests. This complements
  — but does not replace — `--token` authentication.
- **Load simulator**: disabled by default on non-loopback binds; requires `--enable-simulate` or
  `PROMENTHUS_ENABLE_SIMULATE=1` to serve `POST /api/simulate` (otherwise HTTP 403).
- Static files are served from `ui/dist` only, with path-containment checks and `ETag` support.

## Webhook SSRF defenses and residual DNS TOCTOU risk

Webhook delivery applies defense-in-depth checks in `routing/promenthus/webhooks.py`:

- Only `http`/`https` URLs are accepted (blocks `file://`, `ftp://`, `gopher://`, etc.), and URLs with
  embedded credentials are rejected.
- Cloud metadata / link-local ranges (`169.254.0.0/16`, `fe80::/10`, `fd00:ec2::254/128`, including
  IPv4-mapped forms like `::ffff:169.254.169.254`), unspecified (`0.0.0.0`, `::`) and multicast IPs are
  **always blocked**, resolved across DNS records at delivery time.
- Setting `PROMENTHUS_BLOCK_PRIVATE_WEBHOOKS=1` additionally blocks loopback and RFC1918/ULA private
  ranges. Leave it unset only if you intentionally deliver alerts to local bridges (default local webhooks).
- Redirects are **never followed** (`HTTPRedirectHandler` raises), preventing a 302 bounce to a blocked IP.

**Residual DNS-rebinding TOCTOU risk (documented explicitly):** `validate_webhook_url(..., resolve_dns=True)`
resolves and checks the hostname's IPs, but `urllib` resolves the hostname a **second time** when opening
the socket. A hostile or attacker-controlled authoritative DNS server with a very short TTL could return
an allowed IP during validation and a private/metadata IP moments later on connect. Redirect targets are
never followed, which blocks redirect-based rebinding, but not DNS-rebinding on the primary URL.

**Mitigations**:
- Use only trusted internal webhook URLs/receivers (recommended for single-operator deployments).
- Set `PROMENTHUS_BLOCK_PRIVATE_WEBHOOKS=1` in multi-tenant or untrusted-configuration deployments, which
  blocks RFC1918 and loopback destinations at the network egress policy layer too.
- Enforce egress firewall rules preventing the Promenthus host from initiating connections to internal
  metadata ranges (e.g. `169.254.169.254/32`) and unauthorized private subnets.
