"""Pure ASGI Origin Auth verification middleware for SUSHI_MODE=hybrid."""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import re
import time
from collections.abc import Callable, Collection
from typing import Any
from urllib.parse import urlparse

from starlette.types import ASGIApp, Message, Receive, Scope, Send

ORIGIN_TIMESTAMP_HEADER = "X-Sushi-Origin-Timestamp"
ORIGIN_SIGNATURE_HEADER = "X-Sushi-Origin-Signature"
MAX_ORIGIN_SKEW_SECONDS = 60
MAX_ORIGIN_BODY_BYTES = 11 * 1024 * 1024  # 11 MB (covers 10 MB voice + multipart framing)
_TRUE_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1"})
_TS_IPV4_NET = ipaddress.IPv4Network("100.64.0.0/10")
_TS_IPV6_NET = ipaddress.IPv6Network("fd7a:115c:a1e0::/48")
_TS_NET_HOST_RE = re.compile(
    r"^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)*\.ts\.net$"
)
_PROXY_FORWARDING_HEADERS = frozenset(
    {
        "x-forwarded-for",
        "x-forwarded-host",
        "x-forwarded-proto",
        "x-real-ip",
        "cf-connecting-ip",
        "forwarded",
        "tailscale-user-login",
        "via",
    }
)


def sign_origin_headers(
    relay_secret: str,
    method: str,
    path_and_query: str,
    body: bytes = b"",
    *,
    timestamp: int | None = None,
) -> dict[str, str]:
    """Generate HMAC-SHA256 Origin Auth headers matching ADR-005."""
    if not relay_secret:
        raise ValueError("Cannot sign origin headers with an empty SUSHI_RELAY_SECRET.")
    ts = int(time.time() if timestamp is None else timestamp)
    body_hash = hashlib.sha256(body).hexdigest()
    canonical = f"{ts}.{method.upper()}.{path_and_query}.{body_hash}"
    signature = hmac.new(
        relay_secret.encode("utf-8"),
        canonical.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return {
        ORIGIN_TIMESTAMP_HEADER: str(ts),
        ORIGIN_SIGNATURE_HEADER: signature,
    }


def verify_origin_headers(
    *,
    relay_secret: str,
    method: str,
    path_and_query: str,
    body: bytes,
    timestamp_raw: str | None,
    signature_raw: str | None,
    now: float | None = None,
    max_skew_seconds: int = MAX_ORIGIN_SKEW_SECONDS,
) -> tuple[bool, str]:
    """Verify Origin Auth headers with ±60s anti-replay window and constant-time MAC."""
    if not relay_secret:
        return False, "Relay secret not configured."
    if not timestamp_raw or not signature_raw:
        return False, "Missing origin authentication headers."
    try:
        ts = int(timestamp_raw.strip())
    except ValueError:
        return False, "Invalid origin timestamp."

    current_ts = int(time.time() if now is None else now)
    if abs(current_ts - ts) > max_skew_seconds:
        return False, "Origin timestamp outside allowed replay window."

    expected = sign_origin_headers(
        relay_secret,
        method,
        path_and_query,
        body,
        timestamp=ts,
    )[ORIGIN_SIGNATURE_HEADER]
    if not hmac.compare_digest(signature_raw.strip().lower(), expected):
        return False, "Invalid origin signature."
    return True, "ok"


def _is_direct_true_loopback(scope: Scope) -> bool:
    """Return True only for direct 127.0.0.1/::1 clients with no proxy or origin headers."""
    client = scope.get("client")
    if not isinstance(client, (tuple, list)) or not client:
        return False
    client_host = str(client[0]).strip().lower()
    if client_host not in _TRUE_LOOPBACK_HOSTS:
        return False

    raw_headers: list[tuple[bytes, bytes]] = scope.get("headers", [])
    origin_ts_bytes = ORIGIN_TIMESTAMP_HEADER.lower().encode("ascii")
    origin_sig_bytes = ORIGIN_SIGNATURE_HEADER.lower().encode("ascii")
    for name, value in raw_headers:
        low_name = name.decode("latin-1").strip().lower()
        if low_name in _PROXY_FORWARDING_HEADERS:
            return False
        if name.lower() in (origin_ts_bytes, origin_sig_bytes) and value.strip():
            return False
    return True


def _is_tailscale_ip(raw_host: str) -> bool:
    try:
        addr = ipaddress.ip_address(raw_host.strip("[]"))
    except ValueError:
        return False
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    return bool(
        (isinstance(addr, ipaddress.IPv4Address) and addr in _TS_IPV4_NET)
        or (isinstance(addr, ipaddress.IPv6Address) and addr in _TS_IPV6_NET)
    )


def _is_tailscale_private_traffic(scope: Scope) -> bool:
    """Return True for private Tailscale tailnet / `tailscale serve` traffic (never CF Relay)."""
    if _extract_header(scope, "cf-connecting-ip"):
        return False
    client = scope.get("client")
    if not isinstance(client, (tuple, list)) or not client:
        return False
    client_host = str(client[0]).strip().lower()
    if _is_tailscale_ip(client_host):
        return True
    if client_host not in _TRUE_LOOPBACK_HOSTS:
        return False
    if (_extract_header(scope, "tailscale-user-login") or "").strip():
        return True
    raw_host = (_extract_header(scope, "host") or "").strip().lower()
    if not raw_host or "@" in raw_host:
        return False
    try:
        hostname = (urlparse(f"http://{raw_host}").hostname or "").lower()
    except ValueError:
        return False
    return bool(_TS_NET_HOST_RE.fullmatch(hostname))


def _extract_header(scope: Scope, target_name: str) -> str | None:
    target_bytes = target_name.lower().encode("ascii")
    raw_headers: list[tuple[bytes, bytes]] = scope.get("headers", [])
    for name, value in raw_headers:
        if name.lower() == target_bytes:
            return value.decode("latin-1")
    return None


async def _send_json_error(send: Send, status_code: int, detail: str) -> None:
    body = json.dumps({"detail": detail}).encode("utf-8")
    await send(
        {
            "type": "http.response.start",
            "status": status_code,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode("ascii")),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body, "more_body": False})


class OriginAuthMiddleware:
    """Pure ASGI middleware verifying Worker Origin HMAC on HTTP & WebSocket scopes."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        relay_secret: str,
        clock: Callable[[], float] | None = None,
        max_body_bytes: int = MAX_ORIGIN_BODY_BYTES,
        max_skew_seconds: int = MAX_ORIGIN_SKEW_SECONDS,
        allow_signed_webhook_paths: Collection[str] = (),
    ) -> None:
        if not relay_secret:
            raise ValueError("OriginAuthMiddleware requires a non-empty relay_secret.")
        self.app = app
        self._relay_secret = relay_secret
        self._clock = clock or time.time
        self._max_body_bytes = max_body_bytes
        self._max_skew_seconds = max_skew_seconds
        self._allow_signed_webhook_paths = frozenset(allow_signed_webhook_paths)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        scope_type = scope.get("type")
        if scope_type not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return

        if _is_direct_true_loopback(scope) or _is_tailscale_private_traffic(scope):
            await self.app(scope, receive, send)
            return

        path = str(scope.get("path", ""))
        raw_qs = bytes(scope.get("query_string", b"")).decode("latin-1")
        path_and_query = f"{path}?{raw_qs}" if raw_qs else path
        method = str(scope.get("method", "GET")).upper()

        if scope_type == "http" and path in self._allow_signed_webhook_paths:
            if path == "/api/webhooks/mailgun" and method == "POST":
                await self.app(scope, receive, send)
                return
            if path == "/api/webhooks/whatsapp" and (
                method == "GET" or _extract_header(scope, "x-hub-signature-256") is not None
            ):
                await self.app(scope, receive, send)
                return
            if method == "POST" and _extract_header(scope, "x-twilio-signature") is not None:
                await self.app(scope, receive, send)
                return

        ts_hdr = _extract_header(scope, ORIGIN_TIMESTAMP_HEADER)
        sig_hdr = _extract_header(scope, ORIGIN_SIGNATURE_HEADER)
        now = self._clock()

        if scope_type == "websocket":
            ok, _reason = verify_origin_headers(
                relay_secret=self._relay_secret,
                method="GET",
                path_and_query=path_and_query,
                body=b"",
                timestamp_raw=ts_hdr,
                signature_raw=sig_hdr,
                now=now,
                max_skew_seconds=self._max_skew_seconds,
            )
            if not ok:
                await send(
                    {
                        "type": "websocket.close",
                        "code": 4401,
                        "reason": "Invalid or missing origin signature",
                    }
                )
                return
            await self.app(scope, receive, send)
            return

        # HTTP scope: check Content-Length pre-read, then buffer once to verify SHA-256 body hash
        raw_cl = _extract_header(scope, "content-length")
        if raw_cl is not None:
            try:
                if int(raw_cl) > self._max_body_bytes:
                    await _send_json_error(send, 413, "Request body exceeds limit.")
                    return
            except ValueError:
                await _send_json_error(send, 400, "Invalid Content-Length header.")
                return

        chunks: list[bytes] = []
        total_len = 0
        while True:
            message = await receive()
            msg_type = message.get("type")
            if msg_type == "http.disconnect":
                return
            if msg_type == "http.request":
                chunk = bytes(message.get("body", b""))
                total_len += len(chunk)
                if total_len > self._max_body_bytes:
                    await _send_json_error(send, 413, "Request body exceeds limit.")
                    return
                if chunk:
                    chunks.append(chunk)
                if not message.get("more_body", False):
                    break

        body_bytes = b"".join(chunks)
        ok, reason = verify_origin_headers(
            relay_secret=self._relay_secret,
            method=method,
            path_and_query=path_and_query,
            body=body_bytes,
            timestamp_raw=ts_hdr,
            signature_raw=sig_hdr,
            now=now,
            max_skew_seconds=self._max_skew_seconds,
        )
        if not ok:
            await _send_json_error(send, 401, reason)
            return

        body_replayed = False

        async def replay_receive() -> Message:
            nonlocal body_replayed
            if not body_replayed:
                body_replayed = True
                return {
                    "type": "http.request",
                    "body": body_bytes,
                    "more_body": False,
                }
            return await receive()

        _: Any = replay_receive
        await self.app(scope, replay_receive, send)
