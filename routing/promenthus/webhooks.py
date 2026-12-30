"""SSRF-safe webhook validation, redirect blocking and HMAC-SHA256 signing."""

import hashlib
import hmac
import ipaddress
import os
import socket
import urllib.error
import urllib.request
from urllib.parse import urlsplit

# Always blocked: link-local (incl. cloud metadata 169.254.169.254), unspecified, multicast
_ALWAYS_BLOCKED_V4 = [
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("0.0.0.0/32"),
    ipaddress.ip_network("224.0.0.0/4"),
]
_ALWAYS_BLOCKED_V6 = [
    ipaddress.ip_network("fe80::/10"),
    ipaddress.ip_network("::/128"),
    ipaddress.ip_network("ff00::/8"),
    ipaddress.ip_network("fd00:ec2::254/128"),
]
_PRIVATE_V4 = [
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
]
_PRIVATE_V6 = [
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("fc00::/7"),
]


def _private_mode_enabled():
    return os.environ.get("PROMENTHUS_BLOCK_PRIVATE_WEBHOOKS", "").strip().lower() in ("1", "true", "yes")


def _ip_blocked(ip):
    # Normalize IPv4-mapped IPv6 addresses (::ffff:169.254.169.254) so they cannot bypass v4 rules
    if ip.version == 6 and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    for net in (_ALWAYS_BLOCKED_V4 if ip.version == 4 else _ALWAYS_BLOCKED_V6):
        if ip in net:
            return True
    if _private_mode_enabled():
        for net in (_PRIVATE_V4 if ip.version == 4 else _PRIVATE_V6):
            if ip in net:
                return True
    return False


def validate_webhook_url(url, resolve_dns=False):
    """Validate webhook URL scheme/credentials and block SSRF target IPs.

    Always checks literal IPs (even with resolve_dns=False). At delivery time pass
    resolve_dns=True to also validate all DNS-resolved addresses for the hostname.
    """
    if not isinstance(url, str) or not url:
        raise ValueError("webhook URL must be a non-empty string")
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https"):
        raise ValueError(f"webhook scheme '{parts.scheme}' not allowed (http/https only)")
    if not parts.hostname:
        raise ValueError("webhook URL must include a hostname")
    if parts.username or parts.password:
        raise ValueError("webhook URLs must not contain embedded credentials")
    host = parts.hostname.strip("[]")
    try:
        ips = [ipaddress.ip_address(host)]
    except ValueError:
        ips = None
    if ips is None and resolve_dns:
        try:
            port = parts.port or (443 if parts.scheme == "https" else 80)
            infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except (socket.gaierror, ValueError) as exc:
            raise ValueError(f"webhook hostname '{host}' could not be resolved") from exc
        ips = [ipaddress.ip_address(info[4][0]) for info in infos]
    if ips:
        for ip in ips:
            if _ip_blocked(ip):
                raise ValueError(f"webhook target IP {ip} is blocked (SSRF guard)")
    return url


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, f"redirect blocked ({code})", headers, fp)


_OPENER = urllib.request.build_opener(_NoRedirectHandler())


def open_webhook(req, timeout=3):
    """Open a webhook request through an opener that refuses to follow redirects."""
    return _OPENER.open(req, timeout=timeout)


def sign_body(body, secret):
    return "sha256=" + hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
