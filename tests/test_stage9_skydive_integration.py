"""TDD integration tests for Stage 9 Skydive server lifecycle, Pill, hotkeys, and UI."""

from __future__ import annotations

import contextlib
import time
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from sushi.core.config import SushiConfig
from sushi.core.memory import MemoryStore
from sushi.presence.pill import PresencePill
from sushi.presence.tray import PresenceState


def _make_memory(tmp_path: Path) -> MemoryStore:
    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("# SOUL\nTest", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("# USER\nOwner", encoding="utf-8")
    return MemoryStore(data_dir=data_dir, config_dir=cfg_dir, root_dir=tmp_path)


def test_presence_pill_skydive_hotkey_and_badge_contract() -> None:
    triggered: list[str] = []
    pill = PresencePill(
        headless=True,
        hotkey="ctrl+alt+s",
        circle_hotkey="ctrl+alt+c",
        skydive_hotkey="ctrl+alt+v",
        on_skydive=lambda: triggered.append("skydive"),
    )
    try:
        pill.trigger_skydive()
        assert triggered == ["skydive"]

        pill.set_skydive_badge("[SKY:VOICE]", active=True)
        pill.show_state(PresenceState.THINKING, "SKYDIVE_ACTING")
        assert pill.skydive_active is True
        assert "SKYDIVE_ACTING" in pill._backend.label  # type: ignore[attr-defined]
        assert pill._backend.noactivate is True  # type: ignore[attr-defined]

        pill.set_skydive_badge("", active=False)
        pill.show_state(PresenceState.IDLE, "Ready")
        assert pill.skydive_active is False
    finally:
        pill.close()


def test_server_skydive_lifecycle_ws_control_and_direct_text_steering(
    tmp_path: Path, monkeypatch: Any
) -> None:
    from sushi.server.app import create_app
    from sushi.voice import skydive_session as skydive_mod

    sent_realtime: list[dict[str, Any]] = []

    class _FakeTransport:
        def __init__(self) -> None:
            self.closed = False

        async def send_realtime_input(self, **kwargs: Any) -> None:
            sent_realtime.append(kwargs)

        async def send_tool_response(self, *, function_responses: Any) -> None:
            return None

        async def send_client_content(self, **_kwargs: Any) -> None:
            return None

        async def receive(self) -> Any:
            import asyncio

            while not self.closed:
                await asyncio.sleep(0.05)
                if False:
                    yield None

    @contextlib.asynccontextmanager
    async def _fake_connect(_model: str, _cfg: dict[str, Any]):
        tr = _FakeTransport()
        try:
            yield tr
        finally:
            tr.closed = True

    monkeypatch.setattr(skydive_mod, "_default_genai_connect", _fake_connect)
    monkeypatch.setattr(
        skydive_mod,
        "_default_skydive_capture",
        lambda: (b"\xff\xd8\xff\xd9", "Desktop"),
    )

    mem = _make_memory(tmp_path)
    cfg = SushiConfig(
        data_dir=tmp_path / "data",
        config_dir=tmp_path / "config",
        app_secret="skydive-secret-123",
        gemini_api_key="test-key",
        tray_enabled=False,
        wake_enabled=False,
        cron_enabled=False,
    )
    app = create_app(cfg, memory=mem)
    hdrs = {"Authorization": "Bearer skydive-secret-123"}

    try:
        with TestClient(app) as client:
            st0 = client.get("/api/presence/status", headers=hdrs)
            assert st0.status_code == 200
            assert st0.json()["skydive_active"] is False

            # Start Skydive via presence action
            r_start = client.post(
                "/api/presence/action",
                headers=hdrs,
                json={"action": "toggle_skydive"},
            )
            assert r_start.status_code == 200
            body = r_start.json()
            assert body["skydive_active"] is True
            assert body["skydive_state"] == "SKYDIVE_WATCHING"
            assert body["skydive_input_mode"] == "voice"

            # Toggle Voice <-> Text in the exact same session
            r_mode = client.post(
                "/api/presence/action",
                headers=hdrs,
                json={"action": "toggle_skydive_input_mode"},
            )
            assert r_mode.status_code == 200
            assert r_mode.json()["skydive_input_mode"] == "text"

            # Toggle Silent Text-Overlay Reply
            r_silent = client.post(
                "/api/presence/action",
                headers=hdrs,
                json={"action": "toggle_skydive_silent_overlay"},
            )
            assert r_silent.status_code == 200
            assert r_silent.json()["skydive_silent_overlay"] is True

            # Send typed steering directly over /ws into the open Skydive Live WebSocket
            with client.websocket_connect("/ws") as ws:
                ws.send_json({"type": "auth", "secret": "skydive-secret-123"})
                ws.send_json({"type": "skydive_text", "text": "No, click the second one"})
                ws.send_json({"type": "skydive_control", "action": "stop"})
                # Keep /ws open until the server broadcasts skydive_active=False
                for _ in range(10):
                    frame = ws.receive_json()
                    if (
                        frame.get("type") == "skydive_state"
                        and frame.get("skydive_active") is False
                    ):
                        break

            assert any(m.get("text") == "No, click the second one" for m in sent_realtime)
            deadline = time.monotonic() + 2.0
            st_end = client.get("/api/presence/status", headers=hdrs).json()
            while st_end["skydive_active"] and time.monotonic() < deadline:
                time.sleep(0.02)
                st_end = client.get("/api/presence/status", headers=hdrs).json()
            assert st_end["skydive_active"] is False
    finally:
        mem.close()


def test_desktop_workbench_ui_skydive_controls_and_csp_guardrail() -> None:
    from scripts.hooks.ui_guard import check_file_violations

    repo = Path(__file__).resolve().parents[1]
    index_html = (repo / "src/sushi/server/static/index.html").read_text(encoding="utf-8")
    app_js = (repo / "src/sushi/server/static/app.js").read_text(encoding="utf-8")
    styles_css = (repo / "src/sushi/server/static/styles.css").read_text(encoding="utf-8")
    pill_py = (repo / "src/sushi/presence/pill.py").read_text(encoding="utf-8")

    for rel, content in [
        ("src/sushi/server/static/index.html", index_html),
        ("src/sushi/server/static/app.js", app_js),
        ("src/sushi/server/static/styles.css", styles_css),
        ("src/sushi/presence/pill.py", pill_py),
    ]:
        assert check_file_violations(rel, content) == [], f"ui_guard failed for {rel}"

    assert 'id="skydive-toggle-btn"' in index_html
    assert 'id="skydive-input-mode-btn"' in index_html
    assert 'id="skydive-silent-overlay-btn"' in index_html
    assert 'id="skydive-overlay-card"' in index_html

    assert "skydive_control" in app_js
    assert "skydive_text" in app_js
    assert "skydive_state" in app_js
    assert "skydive_overlay" in app_js
    assert 'e.key.toLowerCase() === "d"' in app_js
    assert 'e.key.toLowerCase() === "v"' in app_js
