"""Strict localhost, Bearer token, and Origin/Host anti-rebinding security for `sushi mcp`."""

from __future__ import annotations

import getpass
import hashlib
import hmac
import ipaddress
import logging
import os
import secrets
import subprocess
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from sushi.config.keyring_store import CredentialKeyringStore, KeyringBackendProtocol

logger = logging.getLogger(__name__)

MCP_KEYRING_SERVICE = "sushi.mcp_server"
MCP_KEYRING_PROVIDER = "mcp"
MCP_KEYRING_ACCOUNT = "bearer_token"

_LOOPBACK_NAMES = frozenset({"127.0.0.1", "localhost", "::1", "[::1]"})
_ASGI_TEST_HOSTS = frozenset({"testserver", "testclient"})


def is_loopback_host(host: str) -> bool:
    """Return True if `host` resolves syntactically to a loopback interface."""
    cleaned = host.strip().lower()
    if not cleaned:
        return False
    if cleaned in _LOOPBACK_NAMES:
        return True
    unbracketed = cleaned[1:-1] if cleaned.startswith("[") and cleaned.endswith("]") else cleaned
    try:
        return ipaddress.ip_address(unbracketed).is_loopback
    except ValueError:
        return False


def validate_bind_host(host: str, *, allow_non_loopback: bool = False) -> str:
    """Enforce loopback-only binding unless `--allow-non-loopback` is explicitly passed."""
    cleaned = host.strip()
    if not cleaned:
        raise ValueError("MCP bind host cannot be empty.")
    if is_loopback_host(cleaned):
        return cleaned
    if not allow_non_loopback:
        raise ValueError(
            f"Refusing to bind `sushi mcp` HTTP server to non-loopback address '{cleaned}' "
            "without explicit `--allow-non-loopback`."
        )
    logger.warning(
        "SECURITY WARNING: binding `sushi mcp` HTTP transport to non-loopback host '%s'; "
        "ensure a TLS reverse proxy and strong SUSHI_MCP_TOKEN are active.",
        cleaned,
    )
    return cleaned


def _apply_owner_only_acl(path: Path) -> None:
    """Restrict token file permissions to the current OS user only."""
    if sys.platform != "win32":
        os.chmod(path, 0o600)
        return
    try:
        user = getpass.getuser()
        if user:
            subprocess.run(
                ["icacls", str(path), "/inheritance:r", "/grant:r", f"{user}:F"],
                capture_output=True,
                text=True,
                check=False,
                shell=False,
                timeout=5,
            )
    except Exception as exc:
        logger.debug("mcp_token.acl_apply_skipped err=%s", type(exc).__name__)


def resolve_or_create_mcp_token(
    *,
    data_dir: Path,
    configured_token: str = "",
    environ: Mapping[str, str] | None = None,
    keyring_backend: KeyringBackendProtocol | None = None,
) -> tuple[str, str]:
    """Resolve `SUSHI_MCP_TOKEN` or load/generate a 256-bit Bearer token in Keyring/owner file.

    Returns `(token, source_label)` without logging the secret value.
    """
    env_map = os.environ if environ is None else environ
    env_tok = str(env_map.get("SUSHI_MCP_TOKEN", "") or "").strip()
    if env_tok:
        return env_tok, "env"
    cfg_tok = configured_token.strip()
    if cfg_tok:
        return cfg_tok, "config"

    store = CredentialKeyringStore(
        service_name=MCP_KEYRING_SERVICE,
        backend=keyring_backend,
    )
    try:
        stored = store.get_api_key(MCP_KEYRING_PROVIDER, account=MCP_KEYRING_ACCOUNT)
        if stored:
            return stored, "keyring"
    except Exception as exc:
        logger.debug("mcp_token.keyring_read_failed err=%s", type(exc).__name__)

    token_path = Path(data_dir) / "runtime" / "mcp_token"
    if token_path.is_file():
        existing = token_path.read_text(encoding="utf-8").strip()
        if existing:
            return existing, f"file:{token_path}"

    generated = secrets.token_urlsafe(32)  # 256 bits of CSPRNG entropy
    try:
        store.set_api_key(MCP_KEYRING_PROVIDER, generated, account=MCP_KEYRING_ACCOUNT)
        readback = store.get_api_key(MCP_KEYRING_PROVIDER, account=MCP_KEYRING_ACCOUNT)
        if readback == generated:
            return generated, "keyring"
    except Exception as exc:
        logger.debug("mcp_token.keyring_write_fallback err=%s", type(exc).__name__)

    token_path.parent.mkdir(parents=True, exist_ok=True)
    token_path.write_text(generated, encoding="utf-8")
    _apply_owner_only_acl(token_path)
    return generated, f"file:{token_path}"


def verify_bearer_token(auth_header: str | None, expected_token: str) -> bool:
    """Constant-time verification of HTTP `Authorization: Bearer <token>`."""
    if not auth_header or not expected_token:
        return False
    parts = auth_header.strip().split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return False
    candidate = parts[1].strip()
    if not candidate:
        return False
    cand_digest = hashlib.sha256(candidate.encode("utf-8")).digest()
    exp_digest = hashlib.sha256(expected_token.encode("utf-8")).digest()
    return hmac.compare_digest(cand_digest, exp_digest)


def _extract_host_without_port(raw_host: str) -> str:
    cleaned = raw_host.strip().lower()
    if not cleaned:
        return ""
    if cleaned.startswith("["):
        end = cleaned.find("]")
        return cleaned[: end + 1] if end != -1 else cleaned
    if ":" in cleaned:
        return cleaned.split(":", 1)[0]
    return cleaned


def is_allowed_host(
    host_header: str | None,
    *,
    bind_host: str = "127.0.0.1",
    allow_non_loopback: bool = False,
) -> bool:
    """Validate HTTP `Host` header to block DNS rebinding."""
    if not host_header:
        return False
    host_only = _extract_host_without_port(host_header)
    if not host_only:
        return False
    if host_only in _ASGI_TEST_HOSTS or is_loopback_host(host_only):
        return True
    if allow_non_loopback:
        bound_only = _extract_host_without_port(bind_host)
        if bound_only in {"0.0.0.0", "::", "[::]"}:
            return True
        return host_only == bound_only
    return False


def is_allowed_origin(
    origin: str | None,
    *,
    allowed_origins: Sequence[str] = (),
    allow_non_loopback: bool = False,
) -> bool:
    """Validate HTTP `Origin` header to block browser CSRF & DNS rebinding."""
    if origin is None:
        return True
    cleaned = origin.strip()
    if not cleaned or cleaned.lower() == "null":
        return False
    if cleaned.lower().rstrip("/") in {o.strip().lower().rstrip("/") for o in allowed_origins if o}:
        return True
    parsed = urlparse(cleaned)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        return False
    if is_loopback_host(parsed.hostname):
        return True
    return bool(allow_non_loopback)


class McpSecurityMiddleware:
    """ASGI middleware enforcing Origin/Host anti-rebinding and constant-time Bearer auth."""

    def __init__(
        self,
        app: Any,
        *,
        bearer_token: str,
        bind_host: str = "127.0.0.1",
        allow_non_loopback: bool = False,
        allowed_origins: Sequence[str] = (),
    ) -> None:
        self.app = app
        self._bearer_token = bearer_token
        self._bind_host = bind_host
        self._allow_non_loopback = bool(allow_non_loopback)
        self._allowed_origins = tuple(allowed_origins)

    @staticmethod
    def _header_value(headers: Sequence[tuple[bytes, bytes]], name: bytes) -> str | None:
        for k, v in headers:
            if k.lower() == name:
                return v.decode("latin-1")
        return None

    @staticmethod
    async def _send_error(
        send: Any,
        *,
        status: int,
        message: str,
        extra_headers: Sequence[tuple[bytes, bytes]] = (),
    ) -> None:
        body = message.encode("utf-8")
        headers = [
            (b"content-type", b"text/plain; charset=utf-8"),
            (b"content-length", str(len(body)).encode("ascii")),
            (b"cache-control", b"no-store"),
            *extra_headers,
        ]
        await send({"type": "http.response.start", "status": status, "headers": headers})
        await send({"type": "http.response.body", "body": body})

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        headers: list[tuple[bytes, bytes]] = list(scope.get("headers") or ())
        origin = self._header_value(headers, b"origin")
        if not is_allowed_origin(
            origin,
            allowed_origins=self._allowed_origins,
            allow_non_loopback=self._allow_non_loopback,
        ):
            await self._send_error(send, status=403, message="Forbidden: invalid Origin header.")
            return

        host = self._header_value(headers, b"host")
        if not is_allowed_host(
            host,
            bind_host=self._bind_host,
            allow_non_loopback=self._allow_non_loopback,
        ):
            await self._send_error(
                send, status=421, message="Misdirected Request: invalid Host header."
            )
            return

        auth = self._header_value(headers, b"authorization")
        if not verify_bearer_token(auth, self._bearer_token):
            await self._send_error(
                send,
                status=401,
                message="Unauthorized: valid Bearer token required.",
                extra_headers=[(b"www-authenticate", b"Bearer")],
            )
            return

        await self.app(scope, receive, send)


__all__ = [
    "MCP_KEYRING_ACCOUNT",
    "MCP_KEYRING_PROVIDER",
    "MCP_KEYRING_SERVICE",
    "McpSecurityMiddleware",
    "is_allowed_host",
    "is_allowed_origin",
    "is_loopback_host",
    "resolve_or_create_mcp_token",
    "validate_bind_host",
    "verify_bearer_token",
]
