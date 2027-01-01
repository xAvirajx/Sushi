"""HMAC session cookies, constant-time secret verification, and per-IP brute-force guard."""

from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import re
import time
from collections import OrderedDict
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from urllib.parse import urlparse

from starlette.requests import HTTPConnection

SESSION_COOKIE_NAME = "sushi_session"
SESSION_TTL_SECONDS = 7 * 24 * 60 * 60  # 7 days
TAILSCALE_SESSION_TTL_SECONDS = 4 * 60 * 60  # 4 hours (short-lived Tailscale Serve cookie)
LOCAL_DEVICE_COOKIE_TTL_SECONDS = 4 * 60 * 60  # 4 hours (short-lived local loopback cookie)
MAX_AUTH_FAILURES = 5
LOCKOUT_SECONDS = 5 * 60  # 5 minutes
MAX_RATE_LIMIT_RECORDS = 1024
_STRICT_LOOPBACK_PEERS = frozenset({"127.0.0.1", "::1"})
_LOOPBACK_PROXIES = frozenset({"127.0.0.1", "::1", "localhost", "testclient"})
_LOOPBACK_HOST_NAMES = frozenset(
    {"127.0.0.1", "localhost", "[::1]", "::1", "testserver", "testclient"}
)
_LOCAL_DEVICE_HOST_NAMES = frozenset({"127.0.0.1", "localhost", "[::1]", "::1"})
_PROXY_HEADER_NAMES = frozenset(
    {
        "x-forwarded-for",
        "cf-connecting-ip",
        "forwarded",
        "x-forwarded-host",
        "x-forwarded-proto",
        "tailscale-user-login",
        "x-sushi-origin-timestamp",
        "x-sushi-origin-signature",
    }
)
_EXTENSION_SCHEMES = frozenset({"chrome-extension", "extension", "moz-extension"})
_TS_NET_HOST_RE = re.compile(
    r"^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)*\.ts\.net$"
)


def _is_tailscale_or_loopback_peer(raw_host: str) -> bool:
    if raw_host in _LOOPBACK_PROXIES:
        return True
    try:
        addr = ipaddress.ip_address(raw_host.strip("[]"))
    except ValueError:
        return False
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    return bool(
        (
            isinstance(addr, ipaddress.IPv4Address)
            and addr in ipaddress.IPv4Network("100.64.0.0/10")
        )
        or (
            isinstance(addr, ipaddress.IPv6Address)
            and addr in ipaddress.IPv6Network("fd7a:115c:a1e0::/48")
        )
    )


@dataclass(slots=True)
class _AttemptWindow:
    failures: int = 0
    locked_until: float = 0.0
    last_failure_at: float = 0.0


class IPRateLimiter:
    """Bounded in-memory per-IP rate limiter (5 failed attempts -> 5-minute lockout)."""

    def __init__(
        self,
        *,
        clock: Callable[[], float] | None = None,
        max_records: int = MAX_RATE_LIMIT_RECORDS,
    ) -> None:
        self._clock = clock or time.monotonic
        self._max_records = max_records
        self._records: OrderedDict[str, _AttemptWindow] = OrderedDict()

    def _is_expired(self, rec: _AttemptWindow, now: float) -> bool:
        if rec.locked_until > 0.0:
            return rec.locked_until <= now
        return (now - rec.last_failure_at) >= LOCKOUT_SECONDS

    def _evict_if_needed(self, now: float) -> None:
        expired_ips = [
            ip for ip, rec in self._records.items() if self._is_expired(rec, now)
        ]
        for ip in expired_ips:
            self._records.pop(ip, None)
        while len(self._records) >= self._max_records:
            self._records.popitem(last=False)

    def is_locked(self, ip: str) -> tuple[bool, int]:
        """Return (locked, retry_after_seconds) for `ip`."""
        rec = self._records.get(ip)
        if rec is None:
            return False, 0
        now = self._clock()
        if rec.locked_until > now:
            return True, max(1, int(rec.locked_until - now))
        if self._is_expired(rec, now):
            self._records.pop(ip, None)
        return False, 0

    def record_failure(self, ip: str) -> tuple[bool, int]:
        """Record a failed auth attempt; return (now_locked, retry_after_seconds)."""
        now = self._clock()
        rec = self._records.get(ip)
        if rec is not None and self._is_expired(rec, now):
            self._records.pop(ip, None)
            rec = None
        if rec is None:
            self._evict_if_needed(now)
            rec = _AttemptWindow()
            self._records[ip] = rec
        else:
            self._records.move_to_end(ip)
        rec.last_failure_at = now
        rec.failures += 1
        if rec.failures >= MAX_AUTH_FAILURES:
            rec.locked_until = now + LOCKOUT_SECONDS
            return True, LOCKOUT_SECONDS
        return False, 0

    def reset(self, ip: str) -> None:
        """Clear failure count after a successful login."""
        self._records.pop(ip, None)


def _derive_signing_key(secret: str) -> bytes:
    return hashlib.sha256(f"sushi-session-v1:{secret}".encode()).digest()


def verify_app_secret(candidate: str, configured_secret: str) -> bool:
    """Constant-time verification of `SUSHI_APP_SECRET` via fixed-length SHA-256 digests."""
    if not configured_secret or not candidate:
        return False
    cand_digest = hashlib.sha256(candidate.encode("utf-8")).digest()
    conf_digest = hashlib.sha256(configured_secret.encode("utf-8")).digest()
    return hmac.compare_digest(cand_digest, conf_digest)


def sign_session_token(
    secret: str,
    *,
    now: float | None = None,
    ttl_seconds: int = SESSION_TTL_SECONDS,
) -> str:
    """Create an HMAC-SHA256 signed `issued_at.exp.signature` session token."""
    if not secret:
        raise ValueError("Cannot sign session token with an empty SUSHI_APP_SECRET.")
    issued = int(time.time() if now is None else now)
    expires = issued + ttl_seconds
    payload = f"{issued}.{expires}".encode("ascii")
    sig = hmac.new(_derive_signing_key(secret), payload, hashlib.sha256).digest()
    sig_b64 = base64.urlsafe_b64encode(sig).decode("ascii").rstrip("=")
    return f"{issued}.{expires}.{sig_b64}"


def verify_session_token(
    token: str | None,
    secret: str,
    *,
    now: float | None = None,
) -> bool:
    """Validate HMAC signature and expiration of a signed session cookie."""
    if not token or not secret:
        return False
    parts = token.split(".")
    if len(parts) != 3:
        return False
    issued_s, expires_s, provided_sig = parts
    try:
        expires = int(expires_s)
        int(issued_s)
    except ValueError:
        return False

    current_ts = int(time.time() if now is None else now)
    if current_ts >= expires:
        return False

    payload = f"{issued_s}.{expires_s}".encode("ascii")
    expected_digest = hmac.new(
        _derive_signing_key(secret), payload, hashlib.sha256
    ).digest()
    expected_sig = base64.urlsafe_b64encode(expected_digest).decode("ascii").rstrip("=")
    return hmac.compare_digest(provided_sig, expected_sig)


def extract_client_ip(
    conn: HTTPConnection,
    *,
    trust_cf_ip: bool = True,
    trust_forwarded_for: bool | None = None,
) -> str:
    """Extract client IP using trusted loopback-proxy headers without leftmost XFF spoofing."""
    trust_xff = trust_cf_ip if trust_forwarded_for is None else trust_forwarded_for
    client_host = conn.client.host if conn.client else "127.0.0.1"
    if client_host in _LOOPBACK_PROXIES:
        if trust_cf_ip and not conn.headers.get("tailscale-user-login"):
            cf_ip = conn.headers.get("cf-connecting-ip", "").strip()
            if cf_ip:
                return cf_ip[:64]
        if trust_xff:
            forwarded_for = conn.headers.get("x-forwarded-for", "").strip()
            if forwarded_for:
                hops = [part.strip() for part in forwarded_for.split(",") if part.strip()]
                if hops:
                    return hops[-1][:64]
    return client_host[:64]


def is_https_connection(conn: HTTPConnection) -> bool:
    """Determine whether the external client connection uses HTTPS."""
    if conn.url.scheme in {"https", "wss"}:
        return True
    forwarded_proto = conn.headers.get("x-forwarded-proto", "").split(",")[0].strip()
    return forwarded_proto.lower() == "https"


def _normalize_host_port(netloc: str, scheme: str) -> str:
    low = netloc.strip().lower()
    if scheme == "http" and low.endswith(":80"):
        return low[:-3]
    if scheme == "https" and low.endswith(":443"):
        return low[:-4]
    return low


def _expected_connection_scheme(conn: HTTPConnection) -> str:
    if is_https_connection(conn):
        return "https"
    raw = conn.url.scheme.lower()
    if raw == "wss":
        return "https"
    if raw == "ws":
        return "http"
    return raw if raw in {"http", "https"} else "http"


def _allowed_origins(
    conn: HTTPConnection,
    *,
    expected_scheme: str,
    extra_allowed_hosts: Iterable[str] | None = None,
) -> set[tuple[str, str]]:
    allowed: set[tuple[str, str]] = set()
    host_hdr = conn.headers.get("host", "").strip().lower()
    if host_hdr:
        allowed.add((expected_scheme, _normalize_host_port(host_hdr, expected_scheme)))

    client_host = conn.client.host if conn.client else "127.0.0.1"
    if client_host in _LOOPBACK_PROXIES:
        fwd_host = conn.headers.get("x-forwarded-host", "").split(",")[0].strip().lower()
        if fwd_host:
            allowed.add((expected_scheme, _normalize_host_port(fwd_host, expected_scheme)))

    if extra_allowed_hosts:
        for extra in extra_allowed_hosts:
            cleaned = extra.strip().lower()
            if not cleaned:
                continue
            if "://" in cleaned:
                parsed_extra = urlparse(cleaned)
                if parsed_extra.scheme in {"http", "https"} and parsed_extra.netloc:
                    allowed.add(
                        (
                            parsed_extra.scheme,
                            _normalize_host_port(parsed_extra.netloc, parsed_extra.scheme),
                        )
                    )
            else:
                allowed.add((expected_scheme, _normalize_host_port(cleaned, expected_scheme)))

    return allowed


def has_tailscale_identity_header(conn: HTTPConnection) -> bool:
    """Return True if the request/socket carries a non-empty Tailscale-User-Login header."""
    return bool(conn.headers.get("tailscale-user-login", "").strip())


def is_tailscale_request(conn: HTTPConnection) -> bool:
    """Return True for private Tailscale tailnet or `tailscale serve` traffic (never CF Relay)."""
    if conn.headers.get("cf-connecting-ip", "").strip():
        return False
    client_host = (conn.client.host if conn.client else "").strip().lower()
    if not client_host:
        return False
    try:
        addr = ipaddress.ip_address(client_host.strip("[]"))
        if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
            addr = addr.ipv4_mapped
        if (
            isinstance(addr, ipaddress.IPv4Address)
            and addr in ipaddress.IPv4Network("100.64.0.0/10")
        ) or (
            isinstance(addr, ipaddress.IPv6Address)
            and addr in ipaddress.IPv6Network("fd7a:115c:a1e0::/48")
        ):
            return True
    except ValueError:
        pass
    if client_host not in _STRICT_LOOPBACK_PEERS:
        return False
    if has_tailscale_identity_header(conn):
        return True
    host_hdr = conn.headers.get("host", "").strip().lower()
    if not host_hdr or "@" in host_hdr:
        return False
    try:
        hostname = (urlparse(f"http://{host_hdr}").hostname or "").lower()
    except ValueError:
        return False
    return bool(_TS_NET_HOST_RE.fullmatch(hostname))


_MOBILE_UA_RE = re.compile(
    r"\b(?:android|iphone|ipad|ipod|mobile|iemobile|opera mini)\b",
    re.IGNORECASE,
)


def is_mobile_user_agent(conn: HTTPConnection) -> bool:
    """Return True when the User-Agent indicates a phone or tablet browser."""
    ua = conn.headers.get("user-agent", "")
    return bool(ua and _MOBILE_UA_RE.search(ua))


def is_trusted_tailscale_serve_user(
    conn: HTTPConnection,
    allowed_users: Iterable[str] | None,
) -> str | None:
    """Validate Tailscale Serve `Tailscale-User-Login` strictly from 127.0.0.1/::1 + allowlist."""
    raw_login = conn.headers.get("tailscale-user-login", "").strip().lower()
    if not raw_login:
        return None
    client_host = conn.client.host if conn.client else ""
    if client_host not in _STRICT_LOOPBACK_PEERS:
        return None
    if not allowed_users:
        return None
    normalized_allowlist = [u.strip().lower() for u in allowed_users if u and u.strip()]
    if not normalized_allowlist:
        return None
    for allowed in normalized_allowlist:
        if hmac.compare_digest(raw_login, allowed):
            return allowed
    return None


def is_mobile_client_request(conn: HTTPConnection) -> bool:
    """Return True if the request or WebSocket originates from the `/m` mobile PWA."""
    client_hdr = conn.headers.get("x-sushi-client", "").strip().lower()
    if client_hdr == "mobile":
        return True
    if conn.query_params.get("client", "").strip().lower() == "mobile":
        return True
    referer = conn.headers.get("referer", "").strip()
    if referer:
        parsed = urlparse(referer)
        path = parsed.path or ""
        if path == "/m" or path.startswith("/m/"):
            return True
    return False


def is_browser_extension_origin(conn: HTTPConnection) -> bool:
    """Return True if the request/socket carries a browser extension Origin or Referer."""
    for hdr_name in ("origin", "referer"):
        val = conn.headers.get(hdr_name, "").strip().lower()
        if any(val.startswith(f"{scheme}://") for scheme in _EXTENSION_SCHEMES):
            return True
    return False


def is_allowed_host_header(
    conn: HTTPConnection,
    *,
    extra_allowed_hosts: Iterable[str] | None = None,
    allowed_ports: Iterable[int] | None = None,
    allow_tailscale_hosts: bool = False,
) -> bool:
    """Anti-DNS-rebinding check: reject missing/mismatched-port/non-loopback Host headers."""
    host_hdr = conn.headers.get("host", "").strip().lower()
    if not host_hdr or "@" in host_hdr:
        return False
    try:
        parsed = urlparse(f"http://{host_hdr}")
        req_port = parsed.port
    except ValueError:
        return False
    hostname = (parsed.hostname or "").lower()
    if not hostname:
        return False

    valid_ports: set[int] | None = None
    if allowed_ports is not None:
        valid_ports = {int(p) for p in allowed_ports if int(p) > 0}
        scope_server = conn.scope.get("server")
        if (
            isinstance(scope_server, (tuple, list))
            and len(scope_server) >= 2
            and isinstance(scope_server[1], int)
            and scope_server[1] > 0
        ):
            valid_ports.add(int(scope_server[1]))

    if hostname in _LOOPBACK_HOST_NAMES:
        port_mismatch = (
            req_port is not None
            and valid_ports is not None
            and hostname not in {"testserver", "testclient"}
            and req_port not in valid_ports
        )
        return not port_mismatch
    if extra_allowed_hosts:
        allowed_hosts: set[tuple[str, int | None]] = set()
        for extra in extra_allowed_hosts:
            cleaned = extra.strip().lower()
            if not cleaned:
                continue
            try:
                p_extra = urlparse(cleaned if "://" in cleaned else f"http://{cleaned}")
                if p_extra.hostname:
                    allowed_hosts.add((p_extra.hostname.lower(), p_extra.port))
            except ValueError:
                continue
        if (hostname, req_port) in allowed_hosts or (hostname, None) in allowed_hosts:
            return True
    if allow_tailscale_hosts:
        client_host = conn.client.host if conn.client else ""
        if _TS_NET_HOST_RE.fullmatch(hostname) and _is_tailscale_or_loopback_peer(client_host):
            return True
        try:
            addr = ipaddress.ip_address(hostname.strip("[]"))
        except ValueError:
            addr = None
        if addr is not None:
            if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
                addr = addr.ipv4_mapped
            is_ts = (
                isinstance(addr, ipaddress.IPv4Address)
                and addr in ipaddress.IPv4Network("100.64.0.0/10")
            ) or (
                isinstance(addr, ipaddress.IPv6Address)
                and addr in ipaddress.IPv6Network("fd7a:115c:a1e0::/48")
            )
            if is_ts:
                port_mismatch = (
                    req_port is not None
                    and valid_ports is not None
                    and req_port not in valid_ports
                )
                return not port_mismatch
    return False


def _is_pinned_extension_origin(
    raw_url: str,
    *,
    allowed_extension_origins: Iterable[str] | None = None,
) -> bool:
    if not allowed_extension_origins:
        return False
    parsed = urlparse(raw_url.strip())
    scheme = parsed.scheme.lower()
    netloc = parsed.netloc.lower()
    if scheme not in {"chrome-extension", "extension"} or not netloc:
        return False
    origin_norm = f"{scheme}://{netloc}"
    allowed_set = {
        item.strip().lower().rstrip("/")
        for item in allowed_extension_origins
        if item.strip()
    }
    return origin_norm in allowed_set


def _is_matching_origin_url(
    raw_url: str,
    *,
    conn: HTTPConnection,
    extra_allowed_hosts: Iterable[str] | None = None,
    allowed_extension_origins: Iterable[str] | None = None,
) -> bool:
    if _is_pinned_extension_origin(
        raw_url, allowed_extension_origins=allowed_extension_origins
    ):
        return True
    parsed = urlparse(raw_url)
    origin_scheme = parsed.scheme.lower()
    if origin_scheme not in {"http", "https"} or not parsed.netloc:
        return False
    origin_host = _normalize_host_port(parsed.netloc, origin_scheme)
    expected_scheme = _expected_connection_scheme(conn)
    allowed = _allowed_origins(
        conn,
        expected_scheme=expected_scheme,
        extra_allowed_hosts=extra_allowed_hosts,
    )
    return (origin_scheme, origin_host) in allowed


def is_allowed_ws_origin(
    conn: HTTPConnection,
    *,
    extra_allowed_hosts: Iterable[str] | None = None,
    allowed_extension_origins: Iterable[str] | None = None,
    allow_empty: bool = True,
) -> bool:
    """Validate WebSocket `Origin` header against `Host`/pinned extensions (CSWSH guard)."""
    origin = conn.headers.get("origin", "").strip()
    if not origin:
        return allow_empty
    return _is_matching_origin_url(
        origin,
        conn=conn,
        extra_allowed_hosts=extra_allowed_hosts,
        allowed_extension_origins=allowed_extension_origins,
    )


def is_allowed_http_origin(
    conn: HTTPConnection,
    *,
    extra_allowed_hosts: Iterable[str] | None = None,
    allowed_extension_origins: Iterable[str] | None = None,
) -> bool:
    """Validate `Origin` and `Referer` headers when present on HTTP requests."""
    if "origin" in conn.headers:
        origin = conn.headers["origin"].strip()
        if not origin or not _is_matching_origin_url(
            origin,
            conn=conn,
            extra_allowed_hosts=extra_allowed_hosts,
            allowed_extension_origins=allowed_extension_origins,
        ):
            return False
    if "referer" in conn.headers:
        referer = conn.headers["referer"].strip()
        if not referer or not _is_matching_origin_url(
            referer,
            conn=conn,
            extra_allowed_hosts=extra_allowed_hosts,
            allowed_extension_origins=allowed_extension_origins,
        ):
            return False
    return True


def is_strict_local_device_request(
    conn: HTTPConnection,
    *,
    allowed_ports: Iterable[int] | None = None,
    require_origin: bool = False,
) -> bool:
    """Return True only for direct local loopback traffic with zero proxy/extension headers."""
    client_host = (conn.client.host if conn.client else "").strip().lower()
    if client_host not in _STRICT_LOOPBACK_PEERS:
        return False
    for hdr_name in _PROXY_HEADER_NAMES:
        if conn.headers.get(hdr_name, "").strip():
            return False
    if is_browser_extension_origin(conn):
        return False
    if not is_allowed_host_header(conn, allowed_ports=allowed_ports):
        return False
    host_hdr = conn.headers.get("host", "").strip().lower()
    try:
        parsed_host = urlparse(f"http://{host_hdr}")
    except ValueError:
        return False
    hostname = (parsed_host.hostname or "").lower()
    if hostname not in _LOCAL_DEVICE_HOST_NAMES:
        return False
    if require_origin:
        return is_allowed_ws_origin(conn, allow_empty=False)
    return is_allowed_http_origin(conn)
