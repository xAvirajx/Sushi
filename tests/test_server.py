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
        assert data["target_ram_mb"] == 1024
        assert data["max_ram_mb"] == 1536
        assert data["ram_budget_status"] in {"ok", "soft_warn", "hard_exceeded"}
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
        with client.websocket_connect("/ws", headers={"Origin": "http://testserver"}) as ws:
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

        # Query-string secrets must be rejected before accept
        import pytest
        from starlette.websockets import WebSocketDisconnect

        with (
            pytest.raises(WebSocketDisconnect) as qs_exc,
            client.websocket_connect("/ws?secret=super-secret-pin-123"),
        ):
            pass
        assert qs_exc.value.code == 4401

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

            def _recv_ev() -> dict[str, object]:
                while True:
                    ev = ws.receive_json()
                    if ev.get("type") not in {"turn_stage", "thinking_delta"}:
                        return dict(ev)

            # Stream chat message
            ws.send_json(
                {
                    "type": "user_message",
                    "session_id": "default",
                    "text": "Hello Sushi",
                    "profile": "fast",
                }
            )
            chunk1 = _recv_ev()
            chunk2 = _recv_ev()
            done = _recv_ev()
            assert chunk1["type"] == "assistant_chunk"
            assert chunk2["type"] == "assistant_chunk"
            assert done["type"] == "assistant_done"
            assert done["full_text"] == "Hi there!"
            while True:
                tail = ws.receive_json()
                if tail.get("type") == "turn_stage" and tail.get("stage") == "DONE":
                    break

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


def test_xff_spoof_cannot_bypass_lockout_and_limiter_is_bounded(tmp_path: Path) -> None:
    """Leftmost X-Forwarded-For spoofing does not evade IP lockout and _records stays bounded."""
    from types import SimpleNamespace

    from sushi.server.auth import MAX_RATE_LIMIT_RECORDS, IPRateLimiter, extract_client_ip

    # Spoofed leftmost XFF ignored; CF-Connecting-IP or rightmost XFF wins behind loopback
    conn_xff = SimpleNamespace(
        client=SimpleNamespace(host="127.0.0.1"),
        headers={"x-forwarded-for": "10.0.0.1, 203.0.113.42"},
    )
    assert extract_client_ip(conn_xff) == "203.0.113.42"  # type: ignore[arg-type]

    conn_cf = SimpleNamespace(
        client=SimpleNamespace(host="127.0.0.1"),
        headers={
            "x-forwarded-for": "10.0.0.1, 10.0.0.2",
            "cf-connecting-ip": "198.51.100.77",
        },
    )
    assert extract_client_ip(conn_cf) == "198.51.100.77"  # type: ignore[arg-type]

    conn_direct = SimpleNamespace(
        client=SimpleNamespace(host="192.0.2.5"),
        headers={"x-forwarded-for": "10.0.0.1", "cf-connecting-ip": "10.0.0.2"},
    )
    assert extract_client_ip(conn_direct) == "192.0.2.5"  # type: ignore[arg-type]

    # End-to-end login lockout resists rotating leftmost X-Forwarded-For values
    clock_box = [2000.0]
    client, memory = _make_test_app(tmp_path, clock_box=clock_box)
    try:
        for i in range(4):
            r = client.post(
                "/api/auth/login",
                json={"secret": "bad"},
                headers={"X-Forwarded-For": f"10.0.0.{i}, 203.0.113.9"},
            )
            assert r.status_code == 401
        r5 = client.post(
            "/api/auth/login",
            json={"secret": "bad"},
            headers={"X-Forwarded-For": "10.0.0.99, 203.0.113.9"},
        )
        assert r5.status_code == 429
    finally:
        memory.close()

    # Rate limiter caps tracked keys and expires stale sub-lockout failure records
    now_box = [100.0]
    limiter = IPRateLimiter(clock=lambda: now_box[0])
    limiter.record_failure("192.0.2.1")
    now_box[0] += 301.0
    locked, _ = limiter.is_locked("192.0.2.1")
    assert not locked
    assert "192.0.2.1" not in limiter._records

    for idx in range(MAX_RATE_LIMIT_RECORDS + 50):
        limiter.record_failure(f"198.51.100.{idx}")
    assert len(limiter._records) <= MAX_RATE_LIMIT_RECORDS


def test_ws_rejects_cross_origin_and_early_disconnect_is_clean(tmp_path: Path) -> None:
    """/ws blocks mismatched Origin (CSWSH) and tolerates disconnects before auth frame."""
    import pytest

    client, memory = _make_test_app(tmp_path)
    try:
        with (
            pytest.raises(Exception),  # noqa: B017
            client.websocket_connect(
                "/ws", headers={"Origin": "https://evil.example"}
            ),
        ):
            pass

        with (
            pytest.raises(Exception),  # noqa: B017
            client.websocket_connect(
                "/ws", headers={"Origin": "http://127.0.0.1:3000"}
            ),
        ):
            pass

        # Matching Origin succeeds with valid auth
        with client.websocket_connect(
            "/ws", headers={"Origin": "http://testserver"}
        ) as ws:
            ws.send_json({"type": "auth", "secret": "super-secret-pin-123"})
            ws.send_json({"type": "ping"})
            assert ws.receive_json() == {"type": "pong"}

        # Connect without cookie and close immediately before sending auth frame
        with client.websocket_connect("/ws"):
            pass
    finally:
        memory.close()


def test_voice_rejects_unauthenticated_before_reading_multipart(tmp_path: Path) -> None:
    """POST /api/voice returns 401 before multipart body parsing on unauthenticated requests."""
    client, memory = _make_test_app(tmp_path)
    try:
        # Invalid/corrupt multipart body MUST still yield 401 (auth checked before form parse)
        res = client.post(
            "/api/voice",
            content=b"not-valid-multipart-at-all",
            headers={
                "Content-Type": "multipart/form-data; boundary=missing",
                "Content-Length": str(50 * 1024 * 1024),
            },
        )
        assert res.status_code == 401

        assert (
            client.post("/api/auth/login", json={"secret": "super-secret-pin-123"}).status_code
            == 200
        )
        oversized_hdr = client.post(
            "/api/voice",
            content=b"",
            headers={
                "Content-Type": "multipart/form-data; boundary=abc",
                "Content-Length": str(11 * 1024 * 1024),
            },
        )
        assert oversized_hdr.status_code == 413
    finally:
        memory.close()


def test_pwa_png_icons_safe_area_and_mobile_js_guards(tmp_path: Path) -> None:
    """Manifest, HTML, CSS, and JS satisfy iOS/Android PWA install and runtime safety."""
    client, memory = _make_test_app(tmp_path)
    try:
        manifest = client.get("/manifest.json").json()
        icons = manifest["icons"]
        assert any(i["sizes"] == "192x192" and i["type"] == "image/png" for i in icons)
        assert any(i["sizes"] == "512x512" and i["type"] == "image/png" for i in icons)
        assert all("any maskable" not in i.get("purpose", "") for i in icons)

        assert client.get("/static/icon-192.png").headers["content-type"] == "image/png"
        assert client.get("/static/icon-512.png").headers["content-type"] == "image/png"

        index_html = client.get("/").text
        assert 'rel="apple-touch-icon"' in index_html

        styles_css = client.get("/static/styles.css").text
        assert "safe-area-inset-top" in styles_css

        app_js = client.get("/static/app.js").text
        assert "4429" in app_js
        assert "new MediaRecorder(stream)" in app_js
    finally:
        memory.close()


def test_create_app_rejects_banned_stt_model(tmp_path: Path) -> None:
    """Direct SushiConfig with a banned model fails validation at create_app startup."""
    import pytest

    from sushi.core.config import BannedModelError

    cfg = SushiConfig(
        app_secret="pin",
        groq_stt_model="mistral-large-latest",
        data_dir=tmp_path / "data",
        config_dir=tmp_path / "config",
    )
    with pytest.raises(BannedModelError):
        create_app(cfg)


def test_server_broadcasts_expired_red_card_and_cancels_timers_on_shutdown(
    tmp_path: Path,
) -> None:
    """Expired desktop Red cards broadcast approval_resolved; lifespan cancels active timers."""
    import contextlib
    import functools

    from sushi.body.safety import ApprovalTimeoutError, ExecutionRequest

    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir(exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("You are Sushi.", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("Name: Tester", encoding="utf-8")

    cfg = SushiConfig(
        app_secret="super-secret-pin-123",
        data_dir=data_dir,
        config_dir=cfg_dir,
    )
    memory = MemoryStore(data_dir=data_dir, config_dir=cfg_dir)
    app = create_app(cfg, memory=memory)

    try:
        with TestClient(app) as client, client.websocket_connect("/ws") as ws:
            ws.send_json({"type": "auth", "secret": "super-secret-pin-123"})
            ws.send_json(
                {"type": "user_message", "session_id": "t1", "text": "set timer for 30 seconds"}
            )
            while True:
                ev = ws.receive_json()
                if ev.get("type") == "turn_stage" and ev.get("stage") == "DONE":
                    break
            assert app.state.fast_path.timers.active_count == 1

            portal = client.portal
            assert portal is not None
            with contextlib.suppress(ApprovalTimeoutError):
                portal.call(
                    functools.partial(
                        app.state.safety_gate.gate_and_execute,
                        ExecutionRequest("delete_file", 0, {"path": "z.txt"}),
                        lambda: "never",
                        ttl_seconds=0.02,
                    )
                )

            req_ev = ws.receive_json()
            res_ev = ws.receive_json()
            assert req_ev["type"] == "approval_request"
            assert res_ev["type"] == "approval_resolved"
            assert res_ev["status"] == "expired"
        assert app.state.fast_path.timers.active_count == 0
    finally:
        memory.close()


def test_ws_delete_file_red_approval_card_deny_then_approve_and_pwa_contract(
    tmp_path: Path,
) -> None:
    """Chat 'delete <path>' emits WS Red card; Deny keeps file, Approve deletes workspace file."""
    from unittest.mock import MagicMock

    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    workspace = data_dir / "workspace"
    cfg_dir.mkdir(exist_ok=True)
    (workspace / "notes").mkdir(parents=True, exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("You are Sushi.", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("Name: Tester", encoding="utf-8")

    target_file = workspace / "notes" / "todo.txt"
    target_file.write_text("important", encoding="utf-8")
    outside_file = tmp_path / "outside.txt"
    outside_file.write_text("do-not-delete", encoding="utf-8")

    cfg = SushiConfig(
        app_secret="super-secret-pin-123",
        data_dir=data_dir,
        config_dir=cfg_dir,
    )
    memory = MemoryStore(data_dir=data_dir, config_dir=cfg_dir)
    mock_router = MagicMock(spec=LLMRouter)

    async def _fail_llm(*_a: object, **_kw: object) -> object:
        raise AssertionError("LLMRouter.stream() must NOT run for 'delete <path>'!")
        yield  # pragma: no cover

    mock_router.stream = _fail_llm
    app = create_app(cfg, memory=memory, router=mock_router)

    try:
        with TestClient(app) as client:
            assert (
                client.post("/api/auth/login", json={"secret": "super-secret-pin-123"}).status_code
                == 200
            )
            app_js = client.get("/static/app.js").text
            assert "renderApprovalCard" in app_js
            assert "btn-approve" in app_js and "btn-deny" in app_js
            assert "approval_response" in app_js
            assert "/api/approvals/" in app_js

            with client.websocket_connect("/ws", headers={"Origin": "http://testserver"}) as ws:
                def _recv_non_progress() -> dict[str, object]:
                    while True:
                        ev = ws.receive_json()
                        if ev.get("type") not in {"turn_stage", "thinking_delta"}:
                            return dict(ev)

                # 1. Request delete -> Red card arrives IMMEDIATELY; Deny keeps file
                ws.send_json(
                    {"type": "user_message", "session_id": "del1", "text": "delete notes/todo.txt"}
                )
                req1 = _recv_non_progress()
                assert req1["type"] == "approval_request"
                assert req1["tier"] == "red"
                assert req1["action"] == "delete_file"
                assert target_file.is_file()

                ws.send_json(
                    {
                        "type": "approval_response",
                        "request_id": req1["request_id"],
                        "decision": "deny",
                    }
                )
                ev_a = _recv_non_progress()
                ev_b = _recv_non_progress()
                types = {ev_a["type"]: ev_a, ev_b["type"]: ev_b}
                assert "approval_resolved" in types
                assert types["approval_resolved"]["status"] == "denied"
                assert "error" in types
                assert types["error"]["code"] == "approval_denied"
                assert target_file.is_file()

                # 2. Request delete -> Approve deletes only the workspace-jailed file
                ws.send_json(
                    {"type": "user_message", "session_id": "del1", "text": "delete notes/todo.txt"}
                )
                req2 = _recv_non_progress()
                assert req2["type"] == "approval_request"
                ws.send_json(
                    {
                        "type": "approval_response",
                        "request_id": req2["request_id"],
                        "decision": "approve",
                    }
                )
                seen: list[dict[str, object]] = [
                    _recv_non_progress(),
                    _recv_non_progress(),
                    _recv_non_progress(),
                ]
                by_type = {str(m["type"]): m for m in seen}
                assert by_type["approval_resolved"]["status"] == "approved"
                assert by_type["assistant_done"]["provider"] == "fast_path"
                assert "todo.txt" in str(by_type["assistant_done"]["full_text"])
                assert not target_file.exists()

                # 3. Path traversal even if approved MUST fail safely without touching outside_file
                ws.send_json(
                    {"type": "user_message", "session_id": "del1", "text": "delete ../outside.txt"}
                )
                req3 = _recv_non_progress()
                assert req3["type"] == "approval_request"
                ws.send_json(
                    {
                        "type": "approval_response",
                        "request_id": req3["request_id"],
                        "decision": "approve",
                    }
                )
                ev3_a = _recv_non_progress()
                ev3_b = _recv_non_progress()
                types3 = {ev3_a["type"]: ev3_a, ev3_b["type"]: ev3_b}
                assert types3["approval_resolved"]["status"] == "approved"
                assert types3["error"]["code"] == "fastpath_execution_error"
                assert outside_file.read_text(encoding="utf-8") == "do-not-delete"

                # 4. Natural phrasing ('delete workspace file ...') also routes to RED gate
                draft = workspace / "draft.txt"
                draft.write_text("temp", encoding="utf-8")
                ws.send_json(
                    {
                        "type": "user_message",
                        "session_id": "del1",
                        "text": "please delete workspace file draft.txt",
                    }
                )
                req4 = _recv_non_progress()
                assert req4["type"] == "approval_request"
                assert req4["tier"] == "red"
                assert req4["action"] == "delete_file"
                ws.send_json(
                    {
                        "type": "approval_response",
                        "request_id": req4["request_id"],
                        "decision": "approve",
                    }
                )
                seen4: list[dict[str, object]] = [
                    _recv_non_progress(),
                    _recv_non_progress(),
                    _recv_non_progress(),
                ]
                by_type4 = {str(m["type"]): m for m in seen4}
                assert by_type4["approval_resolved"]["status"] == "approved"
                assert by_type4["assistant_done"]["provider"] == "fast_path"
                assert not draft.exists()
    finally:
        memory.close()


def test_ws_turn_execution_error_redacts_internal_exception_details(
    tmp_path: Path, monkeypatch: object
) -> None:
    """Unexpected internal exceptions (including RuntimeError) emit redacted WS error frames."""
    client, memory = _make_test_app(tmp_path)
    try:
        assert (
            client.post("/api/auth/login", json={"secret": "super-secret-pin-123"}).status_code
            == 200
        )

        exc_box: list[Exception] = [RuntimeError("sqlite3 error at C:\\secret\\sushi.db")]

        def _boom(*_a: object, **_kw: object) -> object:
            raise exc_box[0]

        monkeypatch.setattr(memory, "build_prompt_context", _boom)  # type: ignore[attr-defined]

        with client.websocket_connect("/ws", headers={"Origin": "http://testserver"}) as ws:
            for exc in (
                RuntimeError("sqlite3 error at C:\\secret\\sushi.db"),
                ValueError("internal path D:\\private\\tokens.json"),
            ):
                exc_box[0] = exc
                ws.send_json({"type": "user_message", "session_id": "err1", "text": "hello there"})
                while True:
                    msg = ws.receive_json()
                    if msg.get("type") not in {"turn_stage", "thinking_delta"}:
                        break
                assert msg["type"] == "error"
                assert msg["code"] == "turn_execution_error"
                assert "C:\\secret\\sushi.db" not in msg["message"]
                assert "D:\\private\\tokens.json" not in msg["message"]
                assert "sqlite3" not in msg["message"].lower()
                ws.send_json({"type": "ping"})
                while True:
                    pong = ws.receive_json()
                    if pong.get("type") not in {"turn_stage", "thinking_delta"}:
                        break
                assert pong == {"type": "pong"}
    finally:
        memory.close()


def test_server_gemini_cache_prefix_identical_and_sse_delete_routes_to_red_gate(
    tmp_path: Path,
) -> None:
    """Consecutive LLM turns send byte-identical systemInstruction; SSE delete uses Red gate."""
    import json as _json
    import threading

    import httpx

    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    workspace = data_dir / "workspace"
    cfg_dir.mkdir(exist_ok=True)
    (workspace / "notes").mkdir(parents=True, exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("# SOUL\nYou are Sushi.", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("# USER\nName: Owner\n", encoding="utf-8")
    target = workspace / "notes" / "sse_target.txt"
    target.write_text("keep-or-delete", encoding="utf-8")

    captured_system_instructions: list[bytes] = []

    async def gemini_handler(request: httpx.Request) -> httpx.Response:
        body = _json.loads(request.content.decode("utf-8"))
        sys_inst = _json.dumps(body.get("systemInstruction"), sort_keys=True).encode("utf-8")
        captured_system_instructions.append(sys_inst)
        sse = (
            "data: "
            + _json.dumps({"candidates": [{"content": {"parts": [{"text": "OK"}]}}]})
            + "\n\n"
        ).encode("utf-8")
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse)

    cfg = SushiConfig(
        app_secret="super-secret-pin-123",
        gemini_api_key="test-gemini-key",
        data_dir=data_dir,
        config_dir=cfg_dir,
    )
    memory = MemoryStore(data_dir=data_dir, config_dir=cfg_dir)
    http_client = httpx.AsyncClient(transport=httpx.MockTransport(gemini_handler))
    router = LLMRouter(cfg, client=http_client)
    app = create_app(cfg, memory=memory, router=router)

    try:
        with TestClient(app) as client:
            assert (
                client.post("/api/auth/login", json={"secret": "super-secret-pin-123"}).status_code
                == 200
            )
            with client.websocket_connect("/ws", headers={"Origin": "http://testserver"}) as ws:
                for turn_idx, text in enumerate(
                    ("Explain static cache prefixes", "Summarize our previous turn"),
                    start=1,
                ):
                    if turn_idx == 2:
                        (data_dir / "USER.md").write_text(
                            "# USER\nName: Aviraj Updated\n", encoding="utf-8"
                        )
                    ws.send_json({"type": "user_message", "session_id": "cache1", "text": text})
                    for _ in range(5):
                        ev = ws.receive_json()
                        if ev["type"] == "assistant_done":
                            break

            assert len(captured_system_instructions) == 2
            assert captured_system_instructions[0] == captured_system_instructions[1]

            # POST /api/chat SSE delete -> Deny keeps file, Approve deletes jailed file
            orig_create = memory.create_pending_approval

            def _post_and_resolve(decision: str) -> object:
                created_ev = threading.Event()

                def _hook_create(*args: object, **kwargs: object) -> object:
                    rec = orig_create(*args, **kwargs)
                    created_ev.set()
                    return rec

                memory.create_pending_approval = _hook_create  # type: ignore[method-assign]

                def _resolver() -> None:
                    assert created_ev.wait(timeout=2.0)
                    pending = memory.list_pending_approvals()
                    assert pending
                    memory.resolve_approval(pending[0].request_id, decision=decision)

                worker = threading.Thread(target=_resolver, daemon=True)
                worker.start()
                try:
                    return client.post(
                        "/api/chat",
                        json={"session_id": "sse1", "text": "delete notes/sse_target.txt"},
                    )
                finally:
                    worker.join(timeout=2.0)
                    memory.create_pending_approval = orig_create  # type: ignore[method-assign]

            res_deny = _post_and_resolve("deny")
            assert res_deny.status_code == 200  # type: ignore[union-attr]
            assert "approval_denied" in res_deny.text  # type: ignore[union-attr]
            assert target.is_file()

            res_app = _post_and_resolve("approve")
            assert res_app.status_code == 200  # type: ignore[union-attr]
            assert "fast_path" in res_app.text  # type: ignore[union-attr]
            assert not target.exists()
    finally:
        import asyncio

        asyncio.run(http_client.aclose())
        memory.close()

