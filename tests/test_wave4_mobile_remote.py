"""TDD tests for Phase 8 (#13): upgraded /m mobile remote live view, Take Over/Stop & Red cards."""

from __future__ import annotations

from pathlib import Path

import httpx
from fastapi.testclient import TestClient

from sushi.core.config import SushiConfig
from sushi.core.memory import MemoryStore
from sushi.core.router import LLMRouter
from sushi.server.app import create_app


def _make_mobile_client(tmp_path: Path) -> tuple[TestClient, MemoryStore]:
    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir(exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("You are Sushi.", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("Name: Tester", encoding="utf-8")
    cfg = SushiConfig(
        app_secret="mobile-wave4-secret",
        gemini_api_key="test-gemini",
        groq_api_key="test-groq",
        data_dir=data_dir,
        config_dir=cfg_dir,
    )
    mem = MemoryStore(data_dir=data_dir, config_dir=cfg_dir)

    async def fake_llm(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"candidates": []})

    router = LLMRouter(cfg, client=httpx.AsyncClient(transport=httpx.MockTransport(fake_llm)))
    app = create_app(cfg, memory=mem, router=router)
    client = TestClient(app, client=("127.0.0.1", 50000))
    return client, mem


def test_mobile_live_state_requires_auth_and_returns_deny_only_approvals(tmp_path: Path) -> None:
    """GET /api/mobile/live-state fails closed (401) and hydrates approvals as Deny-only + TTL."""
    client, mem = _make_mobile_client(tmp_path)
    assert client.get("/api/mobile/live-state").status_code == 401

    login = client.post("/api/auth/login", json={"secret": "mobile-wave4-secret"})
    assert login.status_code == 200

    rec = mem.create_pending_approval(
        session_id="m1",
        tier="red",
        action="delete_file",
        summary="Delete old report.pdf",
        details={"path": "report.pdf"},
        ttl_seconds=120.0,
    )

    state = client.get("/api/mobile/live-state")
    assert state.status_code == 200
    body = state.json()
    assert "presence" in body
    assert "steps" in body
    assert "approvals" in body
    assert "speaker_check" in body
    matched = [a for a in body["approvals"] if a["request_id"] == rec.request_id]
    assert len(matched) == 1
    assert matched[0]["browser_approve_allowed"] is False
    assert 1 <= matched[0]["expires_in_s"] <= 120


def test_mobile_remote_ui_contains_live_steps_takeover_and_stays_under_25kb(
    tmp_path: Path,
) -> None:
    """Upgraded /m ships live steps, Take Over, voice steer fix, TTL, CSP & <25 KB total."""
    client, _ = _make_mobile_client(tmp_path)
    r_html = client.get("/m")
    r_css = client.get("/static/mobile.css")
    r_js = client.get("/static/mobile.js")
    assert r_html.status_code == 200
    assert r_css.status_code == 200
    assert r_js.status_code == 200

    html = r_html.text
    for dom_id in (
        "m-takeover-btn",
        "m-stop-btn",
        "m-steps-card",
        "m-steps-list",
        "m-hazard-tray",
        "m-mic-btn",
        "m-live-btn",
    ):
        assert f'id="{dom_id}"' in html, f"Missing #{dom_id} in mobile.html"

    js = r_js.text
    # Voice endpoint returns {"text": ...}; mobile.js must read d.text for voice steer
    assert "d.text" in js
    assert "/api/mobile/live-state" in js
    assert "m-takeover-btn" in js
    assert "expires_in_s" in js
    # Strictly CSP safe
    for forbidden in (
        "innerHTML",
        "outerHTML",
        "insertAdjacentHTML",
        "document.write",
        "eval(",
        "new Function",
        ".style.",
    ):
        assert forbidden not in js

    total_bytes = len(r_html.content) + len(r_css.content) + len(r_js.content)
    assert total_bytes < 25 * 1024, f"Mobile payload {total_bytes} bytes exceeds 25 KB"


def test_speaker_profile_and_nl_schedule_routes_enforce_auth_and_local_gate(
    tmp_path: Path,
) -> None:
    """Wave 4 API routes require auth and reject non-local voiceprint enrollment."""
    client, _ = _make_mobile_client(tmp_path)
    assert client.get("/api/voice/speaker-profile").status_code == 401
    assert client.post("/api/schedule/nl", json={"text": "At 3 pm, check inbox"}).status_code == 401

    login = client.post("/api/auth/login", json={"secret": "mobile-wave4-secret"})
    assert login.status_code == 200

    # Reading speaker status works when authenticated
    sp = client.get("/api/voice/speaker-profile")
    assert sp.status_code == 200
    assert sp.json()["local_only"] is True

    # Remote / non-strict-loopback enrollment rejected (testclient host != 127.0.0.1)
    enr = client.post(
        "/api/voice/speaker-profile/enroll",
        headers={"X-Forwarded-For": "203.0.113.5"},
        json={"samples_pcm_b64": ["AAAA"]},
    )
    assert enr.status_code == 403

    # Read-only NL schedule works directly via API
    sched = client.post(
        "/api/schedule/nl",
        json={"text": "Remind me at 4 pm to check my calendar"},
    )
    assert sched.status_code == 200
    assert sched.json()["intent"] == "schedule_cron"
