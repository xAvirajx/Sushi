"""Red-first TDD tests for Phase 6A FastAPI server endpoints and app.state wiring."""

from __future__ import annotations

import base64
import io
from pathlib import Path

import httpx
from fastapi.testclient import TestClient
from PIL import Image

from sushi.body.focus_guard import FocusGuard
from sushi.body.undo_journal import UndoJournal
from sushi.core.config import SushiConfig
from sushi.core.memory import MemoryStore
from sushi.core.router import LLMRouter
from sushi.presence.circle_search import CircleToSearchController, _HeadlessCircleOverlayBackend
from sushi.server.app import create_app


def _make_png_bytes(
    width: int = 800,
    height: int = 600,
    color: tuple[int, int, int] = (20, 40, 80),
) -> bytes:
    img = Image.new("RGB", (width, height), color)
    try:
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return buf.getvalue()
    finally:
        img.close()


def _make_phase6a_test_app(
    tmp_path: Path,
    *,
    llm_text: str = "Region explanation from Vision.",
) -> tuple[TestClient, MemoryStore, UndoJournal, FocusGuard]:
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

    async def _llm_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"candidates": [{"content": {"parts": [{"text": llm_text}]}}]},
        )

    llm_client = httpx.AsyncClient(transport=httpx.MockTransport(_llm_handler))
    stt_client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _r: httpx.Response(200, json={"text": "ok"}))
    )
    router = LLMRouter(cfg, client=llm_client)

    fake_screen = Image.new("RGB", (800, 600), (30, 60, 90))
    circle_ctrl = CircleToSearchController(
        headless=True,
        backend=_HeadlessCircleOverlayBackend(
            fake_screenshot=fake_screen,
            fake_bounds=(0, 0, 800, 600),
        ),
    )
    fg_state = [(101, "Untitled - Notepad")]
    undo_journal = UndoJournal(
        workspace_dir=data_dir / "workspace",
        trash_dir=data_dir / "trash",
        get_foreground_window_fn=lambda: fg_state[0],
        send_backspaces_fn=lambda _n: True,
    )
    focus_guard = FocusGuard(
        notification_state_fn=lambda: 5,
        window_list_fn=lambda: [],
        process_names_fn=lambda: set(),
    )

    app = create_app(
        cfg,
        memory=memory,
        router=router,
        stt_client=stt_client,
        circle_controller=circle_ctrl,
        undo_journal=undo_journal,
        focus_guard=focus_guard,
    )
    return TestClient(app), memory, undo_journal, focus_guard


def _login(client: TestClient) -> None:
    res = client.post("/api/auth/login", json={"secret": "super-secret-pin-123"})
    assert res.status_code == 200


def test_phase6a_endpoints_require_cookie_auth_and_enforce_csrf_host(tmp_path: Path) -> None:
    client, memory, _undo, _fg = _make_phase6a_test_app(tmp_path)
    try:
        # App state wiring
        app_state = client.app.state  # type: ignore[union-attr]
        assert app_state.undo_journal is not None
        assert app_state.focus_guard is not None
        assert app_state.app_trust is not None

        # Unauthenticated requests rejected with 401
        assert client.get("/api/undo").status_code == 401
        assert client.post("/api/undo", json={}).status_code == 401
        assert client.get("/api/region/chips").status_code == 401
        assert (
            client.post(
                "/api/region/capture",
                json={"x1": 0, "y1": 0, "x2": 100, "y2": 100},
            ).status_code
            == 401
        )
        assert (
            client.post(
                "/api/region/action",
                json={"action_id": "explain", "region_id": "x"},
            ).status_code
            == 401
        )
        assert client.get("/api/focus-guard").status_code == 401
        assert client.post("/api/focus-guard", json={"action": "toggle"}).status_code == 401
        assert client.get("/api/trust-rules").status_code == 401
        assert (
            client.post(
                "/api/trust-rules",
                json={"process_name": "notepad.exe", "trust_level": "always_ask"},
            ).status_code
            == 401
        )
        assert client.delete("/api/trust-rules/rule-1").status_code == 401

        _login(client)

        # Cross-origin & Host rebinding blocked with 403
        evil_origin = {"Origin": "https://evil.example"}
        assert client.get("/api/trust-rules", headers=evil_origin).status_code == 403
        assert client.post("/api/undo", json={}, headers=evil_origin).status_code == 403
        assert client.delete("/api/trust-rules/rule-1", headers=evil_origin).status_code == 403
        assert client.get("/api/focus-guard", headers={"Host": "evil.example"}).status_code == 403
    finally:
        memory.close()


def test_phase6a_undo_endpoints(tmp_path: Path) -> None:
    client, memory, undo_journal, _fg = _make_phase6a_test_app(tmp_path)
    try:
        _login(client)

        empty = client.get("/api/undo")
        assert empty.status_code == 200
        assert empty.json()["entries"] == []
        assert empty.json()["can_undo"] is False

        entry = undo_journal.record(
            action_type="send_win32_text",
            hwnd=101,
            window_title="Untitled - Notepad",
            reversible=True,
            inverse_payload={"char_count": 5},
            summary="Typed hello",
        )
        listed = client.get("/api/undo")
        assert listed.status_code == 200
        body = listed.json()
        assert body["can_undo"] is True
        assert len(body["entries"]) == 1
        assert body["entries"][0]["action_id"] == entry.action_id

        undone = client.post("/api/undo", json={})
        assert undone.status_code == 200
        ubody = undone.json()
        assert ubody["ok"] is True
        assert ubody["action_id"] == entry.action_id

        # Irreversible action refuses cleanly
        irrev = undo_journal.record(
            action_type="gmail_send",
            hwnd=101,
            window_title="Untitled - Notepad",
            reversible=False,
            summary="Sent email",
        )
        res_irrev = client.post("/api/undo", json={"action_id": irrev.action_id})
        assert res_irrev.status_code == 200
        assert res_irrev.json()["ok"] is False
        assert res_irrev.json()["error_code"] == "IRREVERSIBLE_ACTION"
    finally:
        memory.close()


def test_phase6a_focus_guard_endpoints(tmp_path: Path) -> None:
    client, memory, _undo, focus_guard = _make_phase6a_test_app(tmp_path)
    try:
        _login(client)

        r0 = client.get("/api/focus-guard")
        assert r0.status_code == 200
        assert r0.json()["is_quiet"] is False
        assert r0.json()["manual_override"] is None

        # Enable manual override
        r1 = client.post("/api/focus-guard", json={"action": "enable"})
        assert r1.status_code == 200
        assert r1.json()["is_quiet"] is True
        assert r1.json()["reason"] == "manual"
        assert r1.json()["manual_override"] is True

        # Enqueue deferred notification while quiet, then disable + drain
        focus_guard.enqueue_notification("Disk", "Low space", category="proactive")
        r_toggle = client.post("/api/focus-guard", json={"action": "toggle"})
        assert r_toggle.status_code == 200
        assert r_toggle.json()["is_quiet"] is False
        assert r_toggle.json()["queued_count"] == 1

        r_drain = client.post("/api/focus-guard", json={"action": "drain"})
        assert r_drain.status_code == 200
        dbody = r_drain.json()
        assert len(dbody["drained"]) == 1
        assert dbody["drained"][0]["title"] == "Disk"
        assert dbody["queued_count"] == 0
    finally:
        memory.close()


def test_phase6a_app_trust_endpoints_and_immutable_floor(tmp_path: Path) -> None:
    client, memory, _undo, _fg = _make_phase6a_test_app(tmp_path)
    try:
        _login(client)

        listed = client.get("/api/trust-rules")
        assert listed.status_code == 200
        data = listed.json()
        assert "KeePass.exe" in data["immutable_apps"]
        assert any(
            r["process_name"] == "keepass.exe" and r["locked"] is True for r in data["rules"]
        )

        # Reject downgrading/deleting immutable password managers with 403
        bad_downgrade = client.post(
            "/api/trust-rules",
            json={"process_name": "KeePass.exe", "trust_level": "normal"},
        )
        assert bad_downgrade.status_code == 403

        bad_delete = client.delete("/api/trust-rules/builtin:keepass.exe")
        assert bad_delete.status_code == 403

        # Reject invalid trust level with 400
        bad_val = client.post(
            "/api/trust-rules",
            json={"process_name": "notepad.exe", "trust_level": "invalid_level"},
        )
        assert bad_val.status_code == 400

        # Create user rule and delete it
        created = client.post(
            "/api/trust-rules",
            json={
                "process_name": "outlook.exe",
                "title_pattern": "Inbox",
                "trust_level": "always_ask",
            },
        )
        assert created.status_code == 200
        rule = created.json()["rule"]
        assert rule["process_name"] == "outlook.exe"
        assert rule["trust_level"] == "always_ask"
        assert rule["locked"] is False

        # never_capture syncs to observer.exclude_apps
        never_cap = client.post(
            "/api/trust-rules",
            json={"process_name": "Signal.exe", "trust_level": "never_capture"},
        )
        assert never_cap.status_code == 200
        obs = client.app.state.observer  # type: ignore[union-attr]
        assert "signal.exe" in {a.casefold() for a in obs.exclude_apps}

        deleted = client.delete(f"/api/trust-rules/{rule['rule_id']}")
        assert deleted.status_code == 200
        assert deleted.json()["deleted"] is True

        missing_del = client.delete("/api/trust-rules/does-not-exist")
        assert missing_del.status_code == 404
    finally:
        memory.close()


def test_phase6a_region_endpoints_capture_privacy_and_action(tmp_path: Path) -> None:
    client, memory, _undo, _fg = _make_phase6a_test_app(tmp_path)
    try:
        _login(client)

        chips_res = client.get("/api/region/chips")
        assert chips_res.status_code == 200
        chips = chips_res.json()["chips"]
        assert [c["action_id"] for c in chips] == [
            "explain",
            "summarize",
            "translate",
            "click_act",
            "ask",
        ]

        # Privacy block on capture (sensitive title, password manager, user never_capture)
        blocked_title = client.post(
            "/api/region/capture",
            json={
                "x1": 10,
                "y1": 10,
                "x2": 200,
                "y2": 150,
                "window_title": "1Password — Vault",
                "process_name": "1Password.exe",
            },
        )
        assert blocked_title.status_code == 403

        client.post(
            "/api/trust-rules",
            json={"process_name": "Signal.exe", "trust_level": "never_capture"},
        )
        blocked_user = client.post(
            "/api/region/capture",
            json={
                "x1": 10,
                "y1": 10,
                "x2": 200,
                "y2": 150,
                "window_title": "Signal Chat",
                "process_name": "Signal.exe",
            },
        )
        assert blocked_user.status_code == 403

        # Allowed capture
        cap = client.post(
            "/api/region/capture",
            json={
                "x1": 20,
                "y1": 20,
                "x2": 320,
                "y2": 220,
                "dpi_scale": 1.0,
                "window_title": "README.md - Notepad",
                "process_name": "notepad.exe",
            },
        )
        assert cap.status_code == 200
        cap_json = cap.json()
        region_id = cap_json["region_id"]
        assert cap_json["descriptor"]["bbox"] == [20, 20, 320, 220]

        # Dispatch action using cached region_id
        act = client.post(
            "/api/region/action",
            json={
                "region_id": region_id,
                "action_id": "explain",
            },
        )
        assert act.status_code == 200
        act_json = act.json()
        assert act_json["ok"] is True
        assert act_json["action"] == "explain"
        assert "Region explanation from Vision." in act_json["text"]

        # Action blocked on never_capture app even with inline image_b64
        small_b64 = base64.b64encode(_make_png_bytes(64, 64)).decode("ascii")
        blocked_act = client.post(
            "/api/region/action",
            json={
                "image_b64": small_b64,
                "action_id": "summarize",
                "window_title": "Signal Chat",
                "process_name": "Signal.exe",
            },
        )
        assert blocked_act.status_code == 403

        # Oversized image_b64 (> 512 KB) rejected with 413
        oversized_b64 = base64.b64encode(b"x" * (512 * 1024 + 128)).decode("ascii")
        too_big = client.post(
            "/api/region/action",
            json={
                "image_b64": oversized_b64,
                "action_id": "explain",
                "window_title": "Notes",
                "process_name": "notepad.exe",
            },
        )
        assert too_big.status_code == 413
    finally:
        memory.close()
