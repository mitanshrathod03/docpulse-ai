from __future__ import annotations

import ipaddress
import os
import re
import socket
import threading
import time
from collections import defaultdict, deque
from typing import Deque, Dict, Tuple
from urllib.parse import urlparse

from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware

MAX_UPLOAD_BYTES = 4 * 1024 * 1024  # 4 MB (safely under Vercel 4.5 MB limit)
ALLOWED_EXTENSIONS = {".pdf", ".txt", ".md"}

BLOCKED_HOSTNAMES = {
    "localhost",
    "localhost.localdomain",
    "metadata.google.internal",
    "metadata",
    "169.254.169.254",
}


class SSRFError(ValueError):
    """Raised when a URL fails SSRF validation."""


def is_demo_mode() -> bool:
    return os.getenv("DEMO_MODE", "false").strip().lower() in ("1", "true", "yes")


def sanitize_filename(filename: str | None) -> str:
    if not filename:
        return "document.txt"
    base = os.path.basename(filename.replace("\\", "/")).strip()
    base = re.sub(r"[^A-Za-z0-9._-]", "_", base)
    base = base.lstrip(".")
    if not base:
        base = "document.txt"
    if len(base) > 120:
        stem, ext = os.path.splitext(base)
        base = f"{stem[:100]}{ext[:20]}"
    return base


def validate_extension(filename: str) -> str:
    _, ext = os.path.splitext(filename.lower())
    if ext not in ALLOWED_EXTENSIONS:
        raise ValueError(
            f"Unsupported file type '{ext or 'unknown'}'. Allowed: .pdf, .txt, .md"
        )
    return ext


def _is_ip_blocked(ip_str: str) -> bool:
    try:
        ip = ipaddress.ip_address(ip_str)
    except ValueError:
        return True

    if (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    ):
        return True

    # Block CGNAT 100.64.0.0/10
    if isinstance(ip, ipaddress.IPv4Address) and ip in ipaddress.ip_network("100.64.0.0/10"):
        return True

    # Block IPv4-mapped IPv6 addresses pointing to private ranges
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return _is_ip_blocked(str(ip.ipv4_mapped))

    return not ip.is_global


def validate_url_ssrf(raw_url: str) -> Tuple[str, str]:
    """Validate URL scheme, hostname, port, and resolved IPs against SSRF."""
    url = raw_url.strip()
    parsed = urlparse(url)

    if parsed.scheme.lower() != "https":
        raise SSRFError("Only https:// URLs are permitted.")
    if parsed.username or parsed.password:
        raise SSRFError("Embedded credentials in URLs are not permitted.")
    if not parsed.hostname:
        raise SSRFError("URL must include a valid hostname.")
    if parsed.port not in (None, 443):
        raise SSRFError("Only standard HTTPS port 443 is permitted.")

    hostname = parsed.hostname.lower().rstrip(".")
    if (
        hostname in BLOCKED_HOSTNAMES
        or hostname.endswith(".local")
        or hostname.endswith(".internal")
        or hostname.endswith(".localhost")
    ):
        raise SSRFError("Access to internal or local hostnames is blocked.")

    # Direct IP literal check
    try:
        ipaddress.ip_address(hostname)
        if _is_ip_blocked(hostname):
            raise SSRFError("Access to private, loopback, or reserved IP addresses is blocked.")
        return url, hostname
    except ValueError:
        pass

    # DNS resolution check (prevents DNS rebinding to internal IPs)
    try:
        addr_info = socket.getaddrinfo(hostname, 443, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise SSRFError(f"Could not resolve hostname '{hostname}'.") from exc

    resolved_ips = {item[4][0] for item in addr_info if item and item[4]}
    if not resolved_ips:
        raise SSRFError(f"No DNS records found for '{hostname}'.")

    for ip_str in resolved_ips:
        if _is_ip_blocked(ip_str):
            raise SSRFError(
                f"Hostname '{hostname}' resolves to a blocked non-public IP address."
            )

    pinned_ip = sorted(resolved_ips)[0]
    return url, pinned_ip


class RateLimiter:
    """Thread-safe sliding-window per-IP rate limiter."""

    def __init__(self, max_requests: int = 60, window_seconds: int = 60) -> None:
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self._buckets: Dict[str, Deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def check(self, key: str) -> Tuple[bool, int]:
        now = time.monotonic()
        cutoff = now - self.window_seconds
        with self._lock:
            bucket = self._buckets[key]
            while bucket and bucket[0] < cutoff:
                bucket.popleft()
            if len(bucket) >= self.max_requests:
                retry_after = max(1, int(self.window_seconds - (now - bucket[0])) + 1)
                return False, retry_after
            bucket.append(now)
            return True, 0

    def reset(self) -> None:
        with self._lock:
            self._buckets.clear()


general_limiter = RateLimiter(max_requests=120, window_seconds=60)
write_limiter = RateLimiter(max_requests=30, window_seconds=60)


def get_client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """Attach strict security headers and enforce API rate limiting."""

    async def dispatch(self, request: Request, call_next):
        path = request.url.path
        if path.startswith("/api/"):
            client_ip = get_client_ip(request)
            limiter = (
                write_limiter
                if request.method in ("POST", "DELETE", "PUT", "PATCH")
                else general_limiter
            )
            allowed, retry_after = limiter.check(client_ip)
            if not allowed:
                return JSONResponse(
                    status_code=429,
                    content={"detail": "Rate limit exceeded. Please wait before retrying."},
                    headers={"Retry-After": str(retry_after)},
                )

        response = await call_next(request)
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; "
            "script-src 'self'; "
            "style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data:; "
            "font-src 'self' data:; "
            "connect-src 'self'; "
            "frame-ancestors 'none'; "
            "base-uri 'self'; "
            "form-action 'self'"
        )
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        response.headers["X-XSS-Protection"] = "0"
        if path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response
