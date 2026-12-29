# Security Policy

## Supported versions

| Version | Supported |
| --- | --- |
| 0.5.1 (latest) | Yes |
| < 0.5.1 | No — please upgrade |

## Reporting a vulnerability

If you discover a security issue in Promenthus (e.g., authentication bypass, request smuggling,
injection, memory safety, or path traversal):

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
- Static files are served from `ui/dist` only, with path-containment checks and `ETag` support.
