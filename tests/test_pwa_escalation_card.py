"""Red-first TDD tests for Phase 6 Slice 3: Interactive PWA Escalation Card & WS/HTTP routes."""

from __future__ import annotations

import asyncio
from pathlib import Path

from fastapi.testclient import TestClient

from sushi.core.config import SushiConfig
from sushi.core.memory import MemoryStore
from sushi.core.router import LLMRouter
from sushi.server.app import STATIC_DIR, create_app


def _setup_app(
    tmp_path: Path, *, approval_ttl_s: float = 120.0
) -> tuple[TestClient, MemoryStore]:
    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("You are Sushi.", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("Name: Tester", encoding="utf-8")

    cfg = SushiConfig(
        app_secret="escalation-secret",
        data_dir=data_dir,
        config_dir=cfg_dir,
        approval_ttl_s=approval_ttl_s,
        gemini_api_key="test-gem-key",
        groq_api_key="test-groq-key",
    )
    memory = MemoryStore(data_dir=data_dir, config_dir=cfg_dir)

    import httpx

    from sushi.core.router import TaskProfile

    attempt_box = [0]

    async def _handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "generativelanguage.googleapis.com" in url:
            attempt_box[0] += 1
            return httpx.Response(
                200,
                json={"candidates": [{"content": {"parts": [{"text": "Draft output"}]}}]},
            )
        # Critic rejects first 3 attempts, passes after retry_hint (attempt 4)
        verdict = "pass" if attempt_box[0] >= 4 else "fail"
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": (
                                f'{{"verdict":"{verdict}","confidence":0.9,'
                                '"discrepancies":[],"retry_hint":"Use hint"}'
                                if verdict == "pass"
                                else '{"verdict":"fail","confidence":0.8,'
                                '"discrepancies":["Missing proof"],"retry_hint":"Add proof"}'
                            )
                        }
                    }
                ]
            },
        )

    router = LLMRouter(cfg, client=httpx.AsyncClient(transport=httpx.MockTransport(_handler)))
    _ = TaskProfile
    app = create_app(cfg, memory=memory, router=router)
    return TestClient(app), memory


def test_escalation_waiter_retry_hint_take_over_abort_and_fail_closed_timeout() -> None:
    """EscalationWaiter supports retry_hint, take_over, abort, fail-closed TTL, and close()."""
    from sushi.verification.escalation import EscalationWaiter

    async def _run() -> None:
        events: list[dict[str, object]] = []
        waiter = EscalationWaiter(
            on_escalate=lambda payload: events.append(payload),
            default_ttl_seconds=1.0,
        )

        # 1. Retry with Hint carries optional hint string
        t1 = asyncio.create_task(
            waiter.open_ticket(
                task_id="t-retry",
                session_id="s1",
                reason="OCR mismatch",
                attempt=3,
                tier_level=2,
                unmet_criteria=("Button not focused",),
                weakest_assumptions=("Window occluded",),
                confidence=0.45,
            )
        )
        await asyncio.sleep(0.02)
        ticket1 = waiter.list_pending()[0]
        await waiter.resolve(
            ticket1.ticket_id, decision="retry_hint", hint="Click top-right Save icon"
        )
        d1 = await t1
        assert d1.decision == "retry_hint"
        assert d1.hint == "Click top-right Save icon"

        # 2. Take Over returns take_over
        t2 = asyncio.create_task(
            waiter.open_ticket(
                task_id="t-takeover",
                session_id="s1",
                reason="Stuck modal",
                attempt=3,
                tier_level=3,
            )
        )
        await asyncio.sleep(0.02)
        ticket2 = waiter.list_pending()[0]
        await waiter.resolve(ticket2.ticket_id, decision="take_over")
        d2 = await t2
        assert d2.decision == "take_over"

        # 3. Fail-closed timeout after TTL
        d3 = await waiter.open_ticket(
            task_id="t-expire",
            session_id="s1",
            reason="No response",
            attempt=3,
            tier_level=3,
            ttl_seconds=0.04,
        )
        assert d3.decision == "expired"
        assert waiter.pending_count == 0

        # 4. close() wakes pending waiters fail-closed as abort with zero leaked waiters
        t4 = asyncio.create_task(
            waiter.open_ticket(
                task_id="t-close",
                session_id="s1",
                reason="Shutdown",
                attempt=3,
                tier_level=2,
                ttl_seconds=10.0,
            )
        )
        await asyncio.sleep(0.02)
        await waiter.close()
        d4 = await t4
        assert d4.decision == "abort"
        assert waiter.pending_count == 0

    asyncio.run(_run())


def test_pwa_escalation_http_auth_csrf_ws_flow_and_static_assets(tmp_path: Path) -> None:
    """HTTP/WS escalation routes enforce auth+CSRF and render dark-mode Escalation Card."""
    client, memory = _setup_app(tmp_path, approval_ttl_s=120.0)
    try:
        with client:
            # Unauthenticated access MUST be rejected (401)
            assert client.get("/api/verifications/pending").status_code == 401
            assert (
                client.post(
                    "/api/verifications/t1/respond",
                    json={"decision": "abort"},
                ).status_code
                == 401
            )

            assert (
                client.post("/api/auth/login", json={"secret": "escalation-secret"}).status_code
                == 200
            )
            # Cross-origin CSRF POST MUST be rejected (403)
            assert (
                client.post(
                    "/api/verifications/t1/respond",
                    json={"decision": "abort"},
                    headers={"Origin": "https://evil.example"},
                ).status_code
                == 403
            )

            # Verify WS verification_escalated + WS escalation_response (retry_hint)
            with client.websocket_connect("/ws", headers={"Origin": "http://testserver"}) as ws:
                assert client.get("/api/verifications/pending").json() == {"escalations": []}
                ws.send_json(
                    {
                        "type": "user_message",
                        "session_id": "esc-s1",
                        "text": "Run verified task 1",
                        "verify": True,
                    }
                )
                def _recv_non_progress() -> dict[str, object]:
                    while True:
                        ev = ws.receive_json()
                        if ev.get("type") not in {"turn_stage", "thinking_delta"}:
                            return dict(ev)

                ev_failed = _recv_non_progress()
                assert ev_failed["type"] == "verification_failed"
                ev1 = _recv_non_progress()
                assert ev1["type"] == "verification_escalated"
                assert ev1["actions"] == ["retry_hint", "take_over", "abort"]

                pending = client.get("/api/verifications/pending").json()["escalations"]
                assert len(pending) == 1
                assert pending[0]["ticket_id"] == ev1["ticket_id"]

                # Resolve via WS escalation_response with optional hint -> recovers and passes!
                ws.send_json(
                    {
                        "type": "escalation_response",
                        "ticket_id": ev1["ticket_id"],
                        "decision": "retry_hint",
                        "hint": "Click File -> Save",
                    }
                )
                resolved1 = _recv_non_progress()
                assert resolved1["type"] == "escalation_resolved"
                assert resolved1["decision"] == "retry_hint"
                chunk1 = _recv_non_progress()
                assert chunk1["type"] == "assistant_chunk"
                done1 = _recv_non_progress()
                assert done1["type"] == "assistant_done"

                # Second verified turn -> circuit opens -> resolve via HTTP POST with take_over
                ws.send_json(
                    {
                        "type": "user_message",
                        "session_id": "esc-s2",
                        "text": "Run verified task 2",
                        "verify": True,
                    }
                )
                # Verify session completes; take_over is exercised below via client.portal.
                chunk2 = _recv_non_progress()
                assert chunk2["type"] == "assistant_chunk"
                done2 = _recv_non_progress()
                assert done2["type"] == "assistant_done"

            # Direct waiter HTTP POST take_over test using client.portal (cleanly outside WS lock)
            waiter = client.app.state.escalation_waiter
            assert client.portal is not None

            async def _open_takeover() -> str:
                dec = await waiter.open_ticket(
                    task_id="pwa-esc-2",
                    session_id="default",
                    reason="Stuck modal",
                    attempt=3,
                    tier_level=3,
                    ttl_seconds=5.0,
                )
                return dec.decision

            fut2 = client.portal.start_task_soon(_open_takeover)
            import time

            ticket_id2 = ""
            for _ in range(100):
                items = client.get("/api/verifications/pending").json()["escalations"]
                if items:
                    ticket_id2 = items[0]["ticket_id"]
                    break
                time.sleep(0.01)
            assert ticket_id2
            http_res = client.post(
                f"/api/verifications/{ticket_id2}/respond",
                json={"decision": "take_over", "hint": ""},
            )
            assert http_res.status_code == 200
            assert http_res.json()["decision"] == "take_over"
            assert fut2.result(timeout=2.0) == "take_over"
            assert client.app.state.safety_gate.user_control_active is True

            # Static PWA assets contract check (dark mode, hint input, 3 actions)
            index_html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
            app_js = (STATIC_DIR / "app.js").read_text(encoding="utf-8")
            styles_css = (STATIC_DIR / "styles.css").read_text(encoding="utf-8")
            sw_js = (STATIC_DIR / "sw.js").read_text(encoding="utf-8")

            assert "<script>" not in index_html.lower()
            assert "sushi-pwa-shell-v5" in sw_js
            assert "verification_escalated" in app_js
            assert "escalation_response" in app_js
            assert "/api/verifications/" in app_js
            assert "Retry with Hint" in app_js
            assert "Take Over" in app_js
            assert "Abort" in app_js
            assert "escalation-hint" in app_js
            assert ".escalation-card" in styles_css
    finally:
        memory.close()
