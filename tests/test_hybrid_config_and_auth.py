"""Tests for Phase 1B hybrid config, ASGI OriginAuthMiddleware, and POST /api/chat SSE."""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from sushi.core.config import ConfigError, SushiConfig, SushiMode, load_config
from sushi.core.memory import MemoryStore
from sushi.core.router import LLMRouter
from sushi.relay.middleware import (
    ORIGIN_SIGNATURE_HEADER,
    ORIGIN_TIMESTAMP_HEADER,
    sign_origin_headers,
)
from sushi.server.app import create_app


def _make_hybrid_test_app(
    tmp_path: Path,
    *,
    mode: SushiMode = SushiMode.HYBRID,
    relay_url: str = "https://sushi-relay.example.workers.dev",
    relay_secret: str = "relay-hmac-secret-123",
    tailscale_hostname: str = "laptop.tailnet.ts.net",
    clock_box: list[float] | None = None,
) -> tuple[TestClient, MemoryStore]:
    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("You are Sushi.", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("Name: Tester", encoding="utf-8")

    cfg = SushiConfig(
        mode=mode,
        app_secret="super-secret-pin-123",
        relay_url=relay_url if mode == SushiMode.HYBRID else "",
        relay_secret=relay_secret if mode == SushiMode.HYBRID else "",
        tailscale_hostname=tailscale_hostname if mode == SushiMode.HYBRID else "",
        gemini_api_key="test-gemini",
        groq_api_key="test-groq",
        data_dir=data_dir,
        config_dir=cfg_dir,
    )
    memory = MemoryStore(data_dir=data_dir, config_dir=cfg_dir)

    sse = (
        "data: "
        + json.dumps({"candidates": [{"content": {"parts": [{"text": "Hello "}]}}]})
        + "\n\n"
        + "data: "
        + json.dumps({"candidates": [{"content": {"parts": [{"text": "hybrid!"}]}}]})
        + "\n\n"
    ).encode()

    async def llm_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=sse,
        )

    async def stt_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"text": "voice from relay"})

    llm_client = httpx.AsyncClient(transport=httpx.MockTransport(llm_handler))
    stt_client = httpx.AsyncClient(transport=httpx.MockTransport(stt_handler))
    router = LLMRouter(cfg, client=llm_client)
    now_box = clock_box or [time.time()]

    app = create_app(
        cfg,
        memory=memory,
        router=router,
        stt_client=stt_client,
        clock=lambda: now_box[0],
    )
    return TestClient(app), memory


def test_local_mode_loads_with_empty_hybrid_fields(tmp_path: Path) -> None:
    """SUSHI_MODE=local requires zero Cloudflare or Tailscale settings."""
    cfg = load_config(env_file=tmp_path / "missing.env", environ={"SUSHI_MODE": "local"})
    assert cfg.mode == SushiMode.LOCAL
    assert cfg.relay_url == ""
    assert cfg.relay_secret == ""
    assert cfg.tailscale_hostname == ""
    assert cfg.relay_drain_interval_s == 30


def test_hybrid_mode_requires_relay_secret_and_https_or_loopback_url(
    tmp_path: Path,
) -> None:
    """SUSHI_MODE=hybrid fails closed without SUSHI_RELAY_SECRET and rejects non-HTTPS URLs."""
    with pytest.raises(ConfigError, match="SUSHI_RELAY_SECRET"):
        load_config(
            env_file=tmp_path / "missing.env",
            environ={"SUSHI_MODE": "hybrid", "SUSHI_RELAY_URL": "https://relay.workers.dev"},
        )

    with pytest.raises(ConfigError, match="SUSHI_RELAY_URL"):
        load_config(
            env_file=tmp_path / "missing.env",
            environ={
                "SUSHI_MODE": "hybrid",
                "SUSHI_RELAY_SECRET": "relay-secret",
                "SUSHI_RELAY_URL": "http://insecure.example.com",
            },
        )

    # Loopback HTTP is permitted for local integration tests
    cfg_loopback = load_config(
        env_file=tmp_path / "missing.env",
        environ={
            "SUSHI_MODE": "hybrid",
            "SUSHI_RELAY_SECRET": "relay-secret",
            "SUSHI_RELAY_URL": "http://127.0.0.1:8787",
        },
    )
    assert cfg_loopback.relay_url == "http://127.0.0.1:8787"

    cfg_https = load_config(
        env_file=tmp_path / "missing.env",
        environ={
            "SUSHI_MODE": "hybrid",
            "SUSHI_RELAY_SECRET": "relay-secret",
            "SUSHI_RELAY_URL": "https://sushi-relay.example.workers.dev/",
            "TAILSCALE_HOSTNAME": "laptop.tailnet.ts.net",
        },
    )
    assert cfg_https.relay_url == "https://sushi-relay.example.workers.dev"
    assert cfg_https.tailscale_hostname == "laptop.tailnet.ts.net"


def test_local_mode_does_not_require_origin_headers(tmp_path: Path) -> None:
    """OriginAuthMiddleware stays inactive in SUSHI_MODE=local."""
    client, memory = _make_hybrid_test_app(tmp_path, mode=SushiMode.LOCAL)
    try:
        login = client.post("/api/auth/login", json={"secret": "super-secret-pin-123"})
        assert login.status_code == 200
        res = client.post("/api/chat", json={"session_id": "default", "text": "ping"})
        assert res.status_code == 200
        assert "event: done" in res.text
    finally:
        memory.close()


def test_hybrid_health_requires_origin_auth_and_reports_laptop_online(
    tmp_path: Path,
) -> None:
    """GET /api/health requires OriginAuthMiddleware in hybrid mode and disables OpenAPI docs."""
    now = 1_700_000_000.0
    relay_secret = "relay-hmac-secret-123"
    client, memory = _make_hybrid_test_app(
        tmp_path, relay_secret=relay_secret, clock_box=[now]
    )
    try:
        unauth_res = client.get("/api/health")
        assert unauth_res.status_code == 401

        hdrs = sign_origin_headers(
            relay_secret, "GET", "/api/health", b"", timestamp=int(now)
        )
        res = client.get("/api/health", headers=hdrs)
        assert res.status_code == 200
        body = res.json()
        assert body["status"] == "ok"
        assert body["mode"] == "hybrid"
        assert body["laptop_online"] is True
        assert body["hybrid_relay"] is True
        assert isinstance(body["rss_mb"], float)

        # OpenAPI / Swagger docs must stay disabled even when Origin Auth passes
        for doc_path in ("/openapi.json", "/docs", "/redoc"):
            doc_hdrs = sign_origin_headers(
                relay_secret, "GET", doc_path, b"", timestamp=int(now)
            )
            assert client.get(doc_path, headers=doc_hdrs).status_code == 404
    finally:
        memory.close()


def test_local_mode_disables_docs_and_checks_auth_before_json_parse(
    tmp_path: Path,
) -> None:
    """FastAPI disables /openapi.json & /docs and checks cookie auth before parsing JSON bodies."""
    client, memory = _make_hybrid_test_app(tmp_path, mode=SushiMode.LOCAL)
    try:
        assert client.get("/openapi.json").status_code == 404
        assert client.get("/docs").status_code == 404
        assert client.get("/redoc").status_code == 404

        # Malformed/oversized JSON on protected endpoints must return 401 unauthenticated first
        bad_chat = client.post(
            "/api/chat",
            content=b"{broken-json",
            headers={"Content-Type": "application/json"},
        )
        assert bad_chat.status_code == 401

        bad_approval = client.post(
            "/api/approvals/req-1",
            content=b"x" * 70_000,
            headers={"Content-Type": "application/json"},
        )
        assert bad_approval.status_code == 401

        assert (
            client.post(
                "/api/auth/login", json={"secret": "super-secret-pin-123"}
            ).status_code
            == 200
        )
        oversized_chat = client.post(
            "/api/chat",
            content=b'{"text":"' + b"a" * 70_000 + b'"}',
            headers={"Content-Type": "application/json"},
        )
        assert oversized_chat.status_code == 413
    finally:
        memory.close()


def test_hybrid_origin_middleware_blocks_missing_invalid_and_stale_signatures(
    tmp_path: Path,
) -> None:
    """Hybrid mode rejects missing, tampered, or >60s skewed Origin Auth on HTTP & WS."""
    now = 1_700_000_000.0
    clock_box = [now]
    relay_secret = "relay-hmac-secret-123"
    client, memory = _make_hybrid_test_app(
        tmp_path, relay_secret=relay_secret, clock_box=clock_box
    )
    try:
        login_body = json.dumps({"secret": "super-secret-pin-123"}).encode("utf-8")

        # Missing headers -> 401
        r_missing = client.post(
            "/api/auth/login",
            content=login_body,
            headers={"Content-Type": "application/json"},
        )
        assert r_missing.status_code == 401

        # Expired timestamp (> 60s skew) -> 401
        stale_headers = sign_origin_headers(
            relay_secret,
            "POST",
            "/api/auth/login",
            login_body,
            timestamp=int(now) - 61,
        )
        r_stale = client.post(
            "/api/auth/login",
            content=login_body,
            headers={"Content-Type": "application/json", **stale_headers},
        )
        assert r_stale.status_code == 401

        # Future skew (> 60s) -> 401
        future_headers = sign_origin_headers(
            relay_secret,
            "POST",
            "/api/auth/login",
            login_body,
            timestamp=int(now) + 61,
        )
        r_future = client.post(
            "/api/auth/login",
            content=login_body,
            headers={"Content-Type": "application/json", **future_headers},
        )
        assert r_future.status_code == 401

        # Tampered body -> 401
        valid_headers = sign_origin_headers(
            relay_secret,
            "POST",
            "/api/auth/login",
            login_body,
            timestamp=int(now),
        )
        r_tampered = client.post(
            "/api/auth/login",
            content=b'{"secret":"tampered"}',
            headers={"Content-Type": "application/json", **valid_headers},
        )
        assert r_tampered.status_code == 401

        # Unauthenticated WS upgrade without Origin Auth -> rejected before accept
        with (
            pytest.raises(Exception),  # noqa: B017
            client.websocket_connect("/ws"),
        ):
            pass

        # Stale WS upgrade -> rejected
        ws_stale = sign_origin_headers(
            relay_secret, "GET", "/ws", b"", timestamp=int(now) - 120
        )
        with (
            pytest.raises(Exception),  # noqa: B017
            client.websocket_connect("/ws", headers=ws_stale),
        ):
            pass
    finally:
        memory.close()


def test_hybrid_signed_http_sse_chat_voice_and_ws_proxy_succeed(
    tmp_path: Path,
) -> None:
    """Valid Worker Origin Auth headers pass HTTP, SSE /api/chat, /api/voice, and /ws."""
    now = 1_700_000_000.0
    clock_box = [now]
    relay_secret = "relay-hmac-secret-123"
    client, memory = _make_hybrid_test_app(
        tmp_path,
        relay_url="https://sushi-relay.example.workers.dev",
        relay_secret=relay_secret,
        clock_box=clock_box,
    )
    try:
        # Verify canonical signing formula explicitly
        login_body = json.dumps({"secret": "super-secret-pin-123"}).encode("utf-8")
        body_hash = hashlib.sha256(login_body).hexdigest()
        canonical = f"{int(now)}.POST./api/auth/login.{body_hash}"
        expected_sig = hmac.new(
            relay_secret.encode("utf-8"),
            canonical.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()

        signed_login = sign_origin_headers(
            relay_secret, "POST", "/api/auth/login", login_body, timestamp=int(now)
        )
        assert signed_login[ORIGIN_TIMESTAMP_HEADER] == str(int(now))
        assert signed_login[ORIGIN_SIGNATURE_HEADER] == expected_sig

        r_login = client.post(
            "/api/auth/login",
            content=login_body,
            headers={"Content-Type": "application/json", **signed_login},
        )
        assert r_login.status_code == 200

        # Signed POST /api/chat streams SSE chunk + done and persists to MemoryStore
        chat_body = json.dumps(
            {"session_id": "s-hybrid", "text": "Hi via SSE", "profile": "fast"}
        ).encode("utf-8")
        signed_chat = sign_origin_headers(
            relay_secret, "POST", "/api/chat", chat_body, timestamp=int(now)
        )
        r_chat = client.post(
            "/api/chat",
            content=chat_body,
            headers={"Content-Type": "application/json", **signed_chat},
        )
        assert r_chat.status_code == 200
        assert "text/event-stream" in r_chat.headers["content-type"]
        assert "event: chunk" in r_chat.text
        assert "event: done" in r_chat.text
        assert "Hello hybrid!" in r_chat.text

        turns = memory.get_tier1_window("s-hybrid")
        assert [(t.role, t.content) for t in turns] == [
            ("user", "Hi via SSE"),
            ("assistant", "Hello hybrid!"),
        ]

        # Signed /ws with Worker Origin matching SUSHI_RELAY_URL passes CSWSH + OriginAuth
        ws_headers = sign_origin_headers(
            relay_secret, "GET", "/ws", b"", timestamp=int(now)
        )
        with client.websocket_connect(
            "/ws",
            headers={
                "Origin": "https://sushi-relay.example.workers.dev",
                **ws_headers,
            },
        ) as ws:
            ws.send_json({"type": "ping"})
            assert ws.receive_json() == {"type": "pong"}
    finally:
        memory.close()


def test_hybrid_allows_direct_true_loopback_with_app_secret_but_blocks_proxied_or_external(
    tmp_path: Path,
) -> None:
    """Bug 3: Direct 127.0.0.1/::1 without proxy headers loads PWA; proxied/external get 401."""
    client_v4, memory = _make_hybrid_test_app(tmp_path)
    try:
        app = client_v4.app

        # 1. Direct IPv4 loopback (127.0.0.1) without proxy headers loads /, static, and logs in
        direct_v4 = TestClient(app, base_url="http://localhost:8090", client=("127.0.0.1", 51234))
        assert direct_v4.get("/").status_code == 200
        assert direct_v4.get("/api/health").status_code == 200
        login_res = direct_v4.post(
            "/api/auth/login",
            json={"secret": "super-secret-pin-123"},
            headers={"Origin": "http://localhost:8090"},
        )
        assert login_res.status_code == 200
        assert direct_v4.get("/api/auth/me").status_code == 200
        session_cookie = direct_v4.cookies.get("sushi_session")
        assert session_cookie
        with direct_v4.websocket_connect(
            "/ws",
            headers={
                "Host": "localhost:8090",
                "Origin": "http://localhost:8090",
                "Cookie": f"sushi_session={session_cookie}",
            },
        ) as ws:
            ws.send_json({"type": "ping"})
            assert ws.receive_json() == {"type": "pong"}

        # 2. Direct IPv6 loopback (::1) without proxy headers also works
        direct_v6 = TestClient(app, base_url="http://localhost:8090", client=("::1", 51235))
        assert direct_v6.get("/").status_code == 200
        assert (
            direct_v6.post(
                "/api/auth/login",
                json={"secret": "super-secret-pin-123"},
                headers={"Origin": "http://localhost:8090"},
            ).status_code
            == 200
        )

        # 3. Loopback WITH spoofed/proxy forwarding headers MUST return 401 without origin auth
        for proxy_hdrs in (
            {"X-Forwarded-For": "203.0.113.5"},
            {"CF-Connecting-IP": "203.0.113.5"},
            {"Forwarded": "for=203.0.113.5;proto=https"},
            {"X-Forwarded-Host": "sushi.example.com"},
            {"Tailscale-User-Login": "user@example.com"},
        ):
            r_home = direct_v4.get("/", headers=proxy_hdrs)
            assert r_home.status_code == 401, f"Expected 401 for {proxy_hdrs}"
            r_login = direct_v4.post(
                "/api/auth/login",
                json={"secret": "super-secret-pin-123"},
                headers={"Origin": "http://localhost:8090", **proxy_hdrs},
            )
            assert r_login.status_code == 401, f"Expected 401 login for {proxy_hdrs}"

        # 4. External non-loopback client IP without origin headers MUST return 401
        ext_client = TestClient(
            app, base_url="http://localhost:8090", client=("198.51.100.7", 40000)
        )
        assert ext_client.get("/").status_code == 401
        assert (
            ext_client.post(
                "/api/auth/login",
                json={"secret": "super-secret-pin-123"},
                headers={"Origin": "http://localhost:8090"},
            ).status_code
            == 401
        )
    finally:
        memory.close()


def test_hybrid_health_probe_from_cloudflare_proxy_ip_with_tunnel_host_succeeds(
    tmp_path: Path,
) -> None:
    """Valid signed GET /api/health from Cloudflare proxy IP (172.69.176.x) returns 200."""
    now = 1_700_000_000.0
    relay_secret = "relay-hmac-secret-123"
    cf_headers = {
        "CF-Connecting-IP": "172.69.176.42",
        "X-Forwarded-For": "172.69.176.42",
        "X-Forwarded-Proto": "https",
    }

    # Case 1: Configured TAILSCALE_HOSTNAME + SUSHI_RELAY_URL (Tailscale Funnel topology)
    client, memory = _make_hybrid_test_app(
        tmp_path / "with_ts_host", relay_secret=relay_secret, clock_box=[now]
    )
    try:
        cf_client = TestClient(
            client.app,
            base_url="https://laptop.tailnet.ts.net",
            client=("172.69.176.42", 443),
        )
        signed_hdrs = sign_origin_headers(
            relay_secret, "GET", "/api/health", b"", timestamp=int(now)
        )
        res = cf_client.get("/api/health", headers={**cf_headers, **signed_hdrs})
        assert res.status_code == 200
        body = res.json()
        assert body["status"] == "ok"
        assert body["mode"] == "hybrid"
        assert body["laptop_online"] is True
        assert body["hybrid_relay"] is True

        # Direct Funnel probe without Origin Auth signature still fails closed (401)
        unauth = cf_client.get("/api/health", headers=cf_headers)
        assert unauth.status_code == 401

        # Evil Origin header even with valid signature still fails closed (403)
        evil_origin = cf_client.get(
            "/api/health",
            headers={**cf_headers, **signed_hdrs, "Origin": "https://evil.example"},
        )
        assert evil_origin.status_code == 403
    finally:
        memory.close()

    # Case 2: Only SUSHI_MODE=hybrid + SUSHI_RELAY_SECRET configured (e.g., dynamic tunnel host)
    client_min, memory_min = _make_hybrid_test_app(
        tmp_path / "minimal_hybrid",
        relay_url="",
        relay_secret=relay_secret,
        tailscale_hostname="",
        clock_box=[now],
    )
    try:
        tunnel_client = TestClient(
            client_min.app,
            base_url="https://sushi-origin.trycloudflare.com",
            client=("172.69.176.99", 443),
        )
        signed_hdrs = sign_origin_headers(
            relay_secret, "GET", "/api/health", b"", timestamp=int(now)
        )
        res_tunnel = tunnel_client.get("/api/health", headers={**cf_headers, **signed_hdrs})
        assert res_tunnel.status_code == 200
        assert res_tunnel.json()["status"] == "ok"

        # Unsigned, stale, or wrong-secret probes to unknown tunnel Host fail closed (403)
        assert tunnel_client.get("/api/health", headers=cf_headers).status_code == 403
        stale_hdrs = sign_origin_headers(
            relay_secret, "GET", "/api/health", b"", timestamp=int(now) - 61
        )
        assert (
            tunnel_client.get("/api/health", headers={**cf_headers, **stale_hdrs}).status_code
            == 403
        )
        wrong_hdrs = sign_origin_headers(
            "wrong-secret", "GET", "/api/health", b"", timestamp=int(now)
        )
        assert (
            tunnel_client.get("/api/health", headers={**cf_headers, **wrong_hdrs}).status_code
            == 403
        )
    finally:
        memory_min.close()


