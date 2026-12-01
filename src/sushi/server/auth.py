"""HMAC session cookies, constant-time secret verification, and per-IP brute-force guard."""

from __future__ import annotations

import base64
import hashlib
import hmac
import time
from collections.abc import Callable
from dataclasses import dataclass

from starlette.requests import HTTPConnection

SESSION_COOKIE_NAME = "sushi_session"
SESSION_TTL_SECONDS = 7 * 24 * 60 * 60  # 7 days
MAX_AUTH_FAILURES = 5
LOCKOUT_SECONDS = 5 * 60  # 5 minutes


@dataclass(slots=True)
class _AttemptWindow:
    failures: int = 0
    locked_until: float = 0.0


class IPRateLimiter:
    """In-memory per-IP rate limiter enforcing 5 failed attempts -> 5-minute lockout."""

    def __init__(self, *, clock: Callable[[], float] | None = None) -> None:
        self._clock = clock or time.monotonic
        self._records: dict[str, _AttemptWindow] = {}

    def is_locked(self, ip: str) -> tuple[bool, int]:
        """Return (locked, retry_after_seconds) for `ip`."""
        rec = self._records.get(ip)
        if rec is None:
            return False, 0
        now = self._clock()
        if rec.locked_until > now:
            return True, max(1, int(rec.locked_until - now))
        if rec.locked_until > 0.0 and rec.locked_until <= now:
            self._records.pop(ip, None)
        return False, 0

    def record_failure(self, ip: str) -> tuple[bool, int]:
        """Record a failed auth attempt; return (now_locked, retry_after_seconds)."""
        now = self._clock()
        rec = self._records.get(ip)
        if rec is None:
            rec = _AttemptWindow()
            self._records[ip] = rec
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
    """Constant-time verification of `SUSHI_APP_SECRET` (fail-closed if empty)."""
    if not configured_secret or not candidate:
        return False
    return hmac.compare_digest(
        candidate.encode("utf-8"),
        configured_secret.encode("utf-8"),
    )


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


def extract_client_ip(conn: HTTPConnection) -> str:
    """Extract client IP, honoring X-Forwarded-For only when behind loopback proxy."""
    client_host = conn.client.host if conn.client else "127.0.0.1"
    if client_host in {"127.0.0.1", "::1", "localhost", "testclient"}:
        forwarded_for = conn.headers.get("x-forwarded-for", "").strip()
        if forwarded_for:
            return forwarded_for.split(",")[0].strip()
    return client_host


def is_https_connection(conn: HTTPConnection) -> bool:
    """Determine whether the external client connection uses HTTPS."""
    if conn.url.scheme == "https":
        return True
    forwarded_proto = conn.headers.get("x-forwarded-proto", "").split(",")[0].strip()
    return forwarded_proto.lower() == "https"
