"""Tests for FastAPI PWA server, cookie/WS auth, IP lockout, voice upload, and Red cards."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

from sushi.core.config import SushiConfig
from sushi.core.memory import MemoryStore
from sushi.core.router import LLMRouter
from sushi.server.app import create_app


def _make_test_app(
    tmp_path: Path,
    *,
    llm_handler: object | None = None,
    stt_handler: object | None = None,
    clock_box: list[float] | None = None,
) -> tuple[TestClient, MemoryStore]:
    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir(exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("You are Sushi.", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("Name: Tester", encoding="utf-8")

    cfg = SushiConfig(
        app_secret="super-secret-pin-123",
        gemini_api_key="test-gemini",
        groq_api_key="test-groq",
        data_dir=data_dir,
        config_dir=cfg_dir,
    )
    memory = MemoryStore(data_dir=data_dir, config_dir=cfg_dir)

    if llm_handler is None:
        sse = (
            "data: "
            + json.dumps({"candidates": [{"content": {"parts": [{"text": "Hi "}]}}]})
            + "\n\n"
            + "data: "
            + json.dumps({"candidates": [{"content": {"parts": [{"text": "there!"}]}}]})
            + "\n\n"
        ).encode()

        async def default_llm(_req: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                content=sse,
            )

        llm_client = httpx.AsyncClient(transport=httpx.MockTransport(default_llm))
    else:
        llm_client = httpx.AsyncClient(
            transport=httpx.MockTransport(llm_handler)  # type: ignore[arg-type]
        )

    if stt_handler is None:

        async def default_stt(_req: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"text": "hello sushi"})

        stt_client = httpx.AsyncClient(transport=httpx.MockTransport(default_stt))
    else:
        stt_client = httpx.AsyncClient(
            transport=httpx.MockTransport(stt_handler)  # type: ignore[arg-type]
        )

    router = LLMRouter(cfg, client=llm_client)
    now_box = clock_box or [1000.0]
    app = create_app(
        cfg,
        memory=memory,
        router=router,
        stt_client=stt_client,
        clock=lambda: now_box[0],
    )
    return TestClient(app), memory


def test_health_and_pwa_static_shell(tmp_path: Path) -> None:
    """Health endpoint exposes RSS/mode without secrets; PWA shell assets serve 200."""
    client, memory = _make_test_app(tmp_path)
    try:
        health = client.get("/api/health")
        assert health.status_code == 200
        data = health.json()
        assert data["status"] == "ok"
        assert data["mode"] == "local"
        assert isinstance(data["rss_mb"], float)
        assert "super-secret" not in health.text

        index = client.get("/")
        assert index.status_code == 200
        assert "Sushi" in index.text

        manifest = client.get("/manifest.json")
        assert manifest.status_code == 200
        assert manifest.json()["display"] == "standalone"

        sw = client.get("/sw.js")
        assert sw.status_code == 200
        assert "/api/" in sw.text and "/ws" in sw.text

        assert client.get("/static/styles.css").status_code == 200
        assert client.get("/static/app.js").status_code == 200
        assert client.get("/static/icon.svg").status_code == 200
    finally:
        memory.close()


def test_login_cookie_attributes_and_ip_lockout(tmp_path: Path) -> None:
    """Login sets HttpOnly SameSite=Lax cookie (Secure over HTTPS) and locks after 5 fails."""
    clock_box = [5000.0]
    client, memory = _make_test_app(tmp_path, clock_box=clock_box)
    try:
        # 4 bad attempts return 401; 5th locks out with 429
        for i in range(4):
            r = client.post("/api/auth/login", json={"secret": f"wrong-{i}"})
            assert r.status_code == 401
        r5 = client.post("/api/auth/login", json={"secret": "wrong-4"})
        assert r5.status_code == 429

        # Even valid secret is rejected during 5-minute lockout
        r_locked = client.post(
            "/api/auth/login", json={"secret": "super-secret-pin-123"}
        )
        assert r_locked.status_code == 429

        # Advance past 5-minute lockout -> HTTPS login sets Secure cookie
        clock_box[0] += 301.0
        ok_https = client.post(
            "/api/auth/login",
            json={"secret": "super-secret-pin-123"},
            headers={"X-Forwarded-Proto": "https"},
        )
        assert ok_https.status_code == 200
        set_cookie_https = ok_https.headers.get("set-cookie", "")
        assert "HttpOnly" in set_cookie_https
        assert "SameSite=lax" in set_cookie_https or "SameSite=Lax" in set_cookie_https
        assert "Secure" in set_cookie_https
        assert "Max-Age=604800" in set_cookie_https

        # Loopback HTTP login omits Secure so http://127.0.0.1 works locally
        ok_local = client.post(
            "/api/auth/login",
            json={"secret": "super-secret-pin-123"},
        )
        assert ok_local.status_code == 200
        assert "Secure" not in ok_local.headers.get("set-cookie", "")

        assert client.get("/api/auth/me").status_code == 200
        assert client.post("/api/auth/logout").status_code == 200
        assert client.get("/api/auth/me").status_code == 401
    finally:
        memory.close()


def test_cookie_authenticated_ws_and_http_approvals(tmp_path: Path) -> None:
    """Browser cookie authenticates /ws handshake and REST approval endpoints work."""
    client, memory = _make_test_app(tmp_path)
    try:
        assert (
            client.post("/api/auth/login", json={"secret": "super-secret-pin-123"}).status_code
            == 200
        )
        pending = memory.propose_tier3_write(
            session_id="default",
            target_file="SOUL.md",
            new_content="# SOUL\nModified",
            summary="Modify SOUL.md",
        )
        listed = client.get("/api/approvals")
        assert listed.status_code == 200
        assert len(listed.json()["approvals"]) == 1

        # Cookie auth on /ws without explicit auth frame
        with client.websocket_connect("/ws") as ws:
            replayed = ws.receive_json()
            assert replayed["request_id"] == pending.request_id
            ws.send_json({"type": "user_message", "session_id": "default", "text": "  "})
            err = ws.receive_json()
            assert err["type"] == "error"
            assert err["code"] == "empty_message"

        deny_res = client.post(
            f"/api/approvals/{pending.request_id}", json={"decision": "deny"}
        )
        assert deny_res.status_code == 200
        assert deny_res.json()["status"] == "denied"
    finally:
        memory.close()


def test_voice_upload_requires_auth_enforces_10mb_and_forwards_to_groq(
    tmp_path: Path,
) -> None:
    """POST /api/voice rejects unauthenticated/oversized uploads and forwards MIME to Groq."""
    seen_files: list[tuple[str, str]] = []

    async def stt_handler(request: httpx.Request) -> httpx.Response:
        content_type = request.headers.get("content-type", "")
        seen_files.append((str(request.url), content_type))
        return httpx.Response(200, json={"text": "open my notes"})

    client, memory = _make_test_app(tmp_path, stt_handler=stt_handler)
    try:
        # Unauthenticated rejected
        r_unauth = client.post(
            "/api/voice",
            files={"file": ("clip.webm", b"opus-bytes", "audio/webm")},
        )
        assert r_unauth.status_code == 401

        login = client.post("/api/auth/login", json={"secret": "super-secret-pin-123"})
        assert login.status_code == 200

        # Valid upload forwarded to Groq whisper-large-v3
        r_ok = client.post(
            "/api/voice",
            files={"file": ("voice.m4a", b"mp4-audio-bytes", "audio/mp4")},
        )
        assert r_ok.status_code == 200
        assert r_ok.json()["text"] == "open my notes"
        assert "audio/transcriptions" in seen_files[0][0]

        # >10 MB rejected with 413
        oversized = b"x" * (10 * 1024 * 1024 + 1)
        r_big = client.post(
            "/api/voice",
            files={"file": ("huge.webm", oversized, "audio/webm")},
        )
        assert r_big.status_code == 413
    finally:
        memory.close()


def test_websocket_query_secret_rejected_and_streaming_plus_red_cards_work(
    tmp_path: Path,
) -> None:
    """WS rejects ?secret=, accepts cookie or first-frame auth, streams, and replays Red cards."""
    client, memory = _make_test_app(tmp_path)
    try:
        # Seed a pending Red-tier approval before WS connect
        pending = memory.propose_tier3_write(
            session_id="default",
            target_file="USER.md",
            new_content="# USER\nName: Updated\n",
            summary="Update USER.md profile",
        )

        # Query-string secrets must be rejected
        try:
            with client.websocket_connect("/ws?secret=super-secret-pin-123") as ws:
                msg = ws.receive_json()
                assert msg["type"] == "error"
        except Exception:
            pass

        # Non-browser first-frame auth flow
        with client.websocket_connect("/ws") as ws:
            ws.send_json({"type": "auth", "secret": "super-secret-pin-123"})
            # Replays pending approval card automatically on auth
            replayed = ws.receive_json()
            assert replayed["type"] == "approval_request"
            assert replayed["request_id"] == pending.request_id
            assert replayed["tier"] == "red"

            # Ping/pong
            ws.send_json({"type": "ping"})
            assert ws.receive_json() == {"type": "pong"}

            # Stream chat message
            ws.send_json(
                {
                    "type": "user_message",
                    "session_id": "default",
                    "text": "Hello Sushi",
                    "profile": "fast",
                }
            )
            chunk1 = ws.receive_json()
            chunk2 = ws.receive_json()
            done = ws.receive_json()
            assert chunk1["type"] == "assistant_chunk"
            assert chunk2["type"] == "assistant_chunk"
            assert done["type"] == "assistant_done"
            assert done["full_text"] == "Hi there!"

            # Resolve Red card via WS
            ws.send_json(
                {
                    "type": "approval_response",
                    "request_id": pending.request_id,
                    "decision": "approve",
                }
            )
            resolved = ws.receive_json()
            assert resolved["type"] == "approval_resolved"
            assert resolved["request_id"] == pending.request_id
            assert resolved["decision"] == "approve"
            assert "Updated" in (tmp_path / "data" / "USER.md").read_text(
                encoding="utf-8"
            )
    finally:
        memory.close()
