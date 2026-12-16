"""Red-first TDD tests for Stage 18: `sushi mcp` Desktop Control Server."""

from __future__ import annotations

import base64
import logging
from pathlib import Path
from typing import Any

import httpx
import pytest
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route

from sushi import _build_parser, main
from sushi.core.config import ConfigError, load_config
from sushi.core.redaction import collect_configured_secrets


def _decode_urlsafe_b64_len(token: str) -> int:
    padded = token + "=" * (-len(token) % 4)
    return len(base64.urlsafe_b64decode(padded.encode("ascii")))


def test_config_loads_mcp_server_defaults_and_overrides(tmp_path: Path) -> None:
    """SushiConfig exposes Stage 18 MCP host/port/token/allow_drive and redacts mcp_token."""
    missing = tmp_path / "missing.env"
    default_cfg = load_config(env_file=missing, environ={})
    assert default_cfg.mcp_host == "127.0.0.1"
    assert default_cfg.mcp_port == 8766
    assert default_cfg.mcp_allow_drive is False
    assert default_cfg.mcp_token == ""

    custom_cfg = load_config(
        env_file=missing,
        environ={
            "SUSHI_MCP_HOST": "localhost",
            "SUSHI_MCP_PORT": "8899",
            "SUSHI_MCP_ALLOW_DRIVE": "true",
            "SUSHI_MCP_TOKEN": "stage18-secret-bearer-token-value",
        },
    )
    assert custom_cfg.mcp_host == "localhost"
    assert custom_cfg.mcp_port == 8899
    assert custom_cfg.mcp_allow_drive is True
    assert custom_cfg.mcp_token == "stage18-secret-bearer-token-value"
    assert "stage18-secret-bearer-token-value" in collect_configured_secrets(custom_cfg)

    with pytest.raises(ConfigError, match="SUSHI_MCP_PORT"):
        load_config(env_file=missing, environ={"SUSHI_MCP_PORT": "70000"})


def test_cli_mcp_subcommand_rejects_non_loopback_without_flag(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """`sushi mcp` refuses non-loopback hosts unless `--allow-non-loopback` is explicitly set."""
    parser = _build_parser()
    parsed = parser.parse_args(
        ["mcp", "--transport", "http", "--host", "127.0.0.1", "--port", "8766"]
    )
    assert parsed.command == "mcp"
    assert parsed.transport == "http"
    assert parsed.host == "127.0.0.1"
    assert parsed.port == 8766
    assert parsed.allow_non_loopback is False

    env_path = tmp_path / ".env"
    env_path.write_text("", encoding="utf-8")

    for bad_host in ("0.0.0.0", "192.168.1.50"):
        with pytest.raises(SystemExit) as exc_info:
            main(["mcp", "--transport", "http", "--host", bad_host, "--env-file", str(env_path)])
        assert exc_info.value.code != 0

    from sushi.mcp_server.security import validate_bind_host

    validate_bind_host("127.0.0.1", allow_non_loopback=False)
    with pytest.raises(ValueError, match="allow-non-loopback"):
        validate_bind_host("0.0.0.0", allow_non_loopback=False)

    with caplog.at_level(logging.WARNING):
        validate_bind_host("0.0.0.0", allow_non_loopback=True)
    assert any("non-loopback" in rec.message.lower() for rec in caplog.records)


def test_mcp_token_generation_persistence_and_constant_time_verify(tmp_path: Path) -> None:
    """Auto-generates >=256-bit Bearer token, persists securely, and verifies constant-time."""
    from sushi.mcp_server.security import (
        resolve_or_create_mcp_token,
        verify_bearer_token,
    )

    class _MemKeyring:
        def __init__(self) -> None:
            self.store: dict[tuple[str, str], str] = {}

        def get_password(self, service: str, account: str) -> str | None:
            return self.store.get((service, account))

        def set_password(self, service: str, account: str, secret: str) -> None:
            self.store[(service, account)] = secret

        def delete_password(self, service: str, account: str) -> None:
            self.store.pop((service, account), None)

    kr = _MemKeyring()
    tok1, src1 = resolve_or_create_mcp_token(
        data_dir=tmp_path / "data",
        configured_token="",
        environ={},
        keyring_backend=kr,
    )
    assert _decode_urlsafe_b64_len(tok1) >= 32
    assert "keyring" in src1

    # Second call returns the exact persisted token
    tok2, _src2 = resolve_or_create_mcp_token(
        data_dir=tmp_path / "data",
        configured_token="",
        environ={},
        keyring_backend=kr,
    )
    assert tok2 == tok1

    # Fallback to owner-only runtime file when keyring raises
    class _BrokenKeyring:
        def get_password(self, service: str, account: str) -> str | None:
            raise RuntimeError("no keyring")

        def set_password(self, service: str, account: str, secret: str) -> None:
            raise RuntimeError("no keyring")

        def delete_password(self, service: str, account: str) -> None:
            raise RuntimeError("no keyring")

    file_tok1, file_src = resolve_or_create_mcp_token(
        data_dir=tmp_path / "data2",
        configured_token="",
        environ={},
        keyring_backend=_BrokenKeyring(),
    )
    assert _decode_urlsafe_b64_len(file_tok1) >= 32
    assert "file" in file_src
    token_file = tmp_path / "data2" / "runtime" / "mcp_token"
    assert token_file.is_file()
    assert token_file.read_text(encoding="utf-8").strip() == file_tok1
    file_tok2, _ = resolve_or_create_mcp_token(
        data_dir=tmp_path / "data2",
        configured_token="",
        environ={},
        keyring_backend=_BrokenKeyring(),
    )
    assert file_tok2 == file_tok1

    # SUSHI_MCP_TOKEN env overrides stored token
    env_tok, env_src = resolve_or_create_mcp_token(
        data_dir=tmp_path / "data",
        configured_token="",
        environ={"SUSHI_MCP_TOKEN": "explicit-env-token-12345"},
        keyring_backend=kr,
    )
    assert env_tok == "explicit-env-token-12345"
    assert env_src == "env"

    # Constant-time verification checks
    assert verify_bearer_token(f"Bearer {tok1}", tok1) is True
    assert verify_bearer_token(f"bearer {tok1}", tok1) is True
    assert verify_bearer_token(None, tok1) is False
    assert verify_bearer_token("", tok1) is False
    assert verify_bearer_token(f"Basic {tok1}", tok1) is False
    assert verify_bearer_token("Bearer ", tok1) is False
    assert verify_bearer_token(f"Bearer {tok1[:-1]}x", tok1) is False
    assert verify_bearer_token(f"Bearer {tok1}", "") is False


async def test_mcp_http_security_middleware_blocks_bad_token_origin_and_host() -> None:
    """HTTP security layer enforces 401 Bearer auth and 403/421 Origin & Host validation."""
    from sushi.mcp_server.security import McpSecurityMiddleware

    async def _ok(_request: Any) -> JSONResponse:
        return JSONResponse({"ok": True})

    inner = Starlette(routes=[Route("/mcp", _ok, methods=["GET", "POST"])])
    token = "test-256bit-bearer-token-abcdef1234567890"
    secured = McpSecurityMiddleware(
        inner,
        bearer_token=token,
        bind_host="127.0.0.1",
        allow_non_loopback=False,
    )

    transport = httpx.ASGITransport(app=secured)
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8766") as client:
        # 1. Missing Bearer token -> 401
        r_no_auth = await client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"})
        assert r_no_auth.status_code == 401
        assert "bearer" in r_no_auth.headers.get("www-authenticate", "").lower()

        # 2. Invalid Bearer token -> 401
        r_bad_auth = await client.post(
            "/mcp",
            headers={"Authorization": "Bearer wrong-token"},
            json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
        )
        assert r_bad_auth.status_code == 401

        # 3. Invalid Origin (DNS rebinding / browser CSRF) even with valid token -> 403
        for bad_origin in ("https://evil.example", "http://127.0.0.1.nip.io:8766", "null"):
            r_bad_origin = await client.post(
                "/mcp",
                headers={
                    "Authorization": f"Bearer {token}",
                    "Origin": bad_origin,
                },
                json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
            )
            assert r_bad_origin.status_code == 403

        # 4. Invalid Host header (DNS rebinding) even with valid token -> 421/403
        r_bad_host = await client.post(
            "/mcp",
            headers={
                "Authorization": f"Bearer {token}",
                "Host": "evil.example:8766",
            },
            json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
        )
        assert r_bad_host.status_code in {403, 421}

        # 5. Valid Bearer + absent Origin + valid Host -> 200
        r_ok = await client.post(
            "/mcp",
            headers={"Authorization": f"Bearer {token}"},
            json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
        )
        assert r_ok.status_code == 200
        assert r_ok.json() == {"ok": True}

        # 6. Valid Bearer + valid loopback Origin -> 200
        r_ok_origin = await client.post(
            "/mcp",
            headers={
                "Authorization": f"Bearer {token}",
                "Origin": "http://127.0.0.1:8766",
            },
            json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
        )
        assert r_ok_origin.status_code == 200
