"""TDD tests for Bug 2: bounded OS/CUA tool-calling loop & anti-hallucination in chat turns."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from sushi.body.cua_mcp import BridgeUnavailableError, CuaMcpBridge
from sushi.body.fast_path import FastPathRouter, OSHandlers
from sushi.body.safety import SafetyGate, SafetyTier
from sushi.core.config import SushiConfig
from sushi.core.memory import MemoryStore
from sushi.core.router import ChatMessage, StreamChunk, TaskProfile
from sushi.server.app import create_app


class _ScriptedLLMRouter:
    """Minimal scripted LLMRouter replacement recording prompt histories per turn."""

    def __init__(self, responses: list[str]) -> None:
        self._responses = list(responses)
        self.calls: list[list[ChatMessage]] = []

    async def stream(
        self,
        messages: Sequence[ChatMessage],
        *,
        profile: TaskProfile = TaskProfile.FAST,
        **_kwargs: Any,
    ) -> AsyncIterator[StreamChunk]:
        self.calls.append(list(messages))
        text = self._responses.pop(0) if self._responses else "Done."
        yield StreamChunk(delta=text, provider="gemini", model="gemini-3.8-flash")

    async def aclose(self) -> None:
        return None


class _FakeMcpSession:
    def __init__(self, *, fail_tools: set[str] | None = None) -> None:
        self.fail_tools = fail_tools or set()
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        args = dict(arguments or {})
        self.calls.append((name, args))
        if name in self.fail_tools:
            raise RuntimeError(f"MCP error on {name}")
        return {"driver": "windows-mcp", "tool": name, "args": args, "ok": True}

    async def close(self) -> None:
        return None


def _setup_app(
    tmp_path: Path,
    *,
    llm_responses: list[str],
    fail_cua_tools: set[str] | None = None,
    cua_which_missing: bool = False,
) -> tuple[TestClient, MemoryStore, _ScriptedLLMRouter, list[str], list[int], _FakeMcpSession]:
    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("# SOUL\nYou are Sushi.", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("# USER\nOwner", encoding="utf-8")

    cfg = SushiConfig(
        app_secret="super-secret-pin-123",
        gemini_api_key="test-gemini",
        data_dir=data_dir,
        config_dir=cfg_dir,
    )
    mem = MemoryStore(data_dir=data_dir, config_dir=cfg_dir, root_dir=tmp_path)
    gate = SafetyGate(mem)

    launched_apps: list[str] = []
    focused_hwnds: list[int] = []
    handlers = OSHandlers(
        workspace_dir=data_dir / "workspace",
        launch_app_fn=lambda app: (
            launched_apps.append(app) or f"Launched {app} and focused window 'Spotify Premium'."
        ),
        focus_window_fn=lambda title: f"Focused {title}",
    )
    fp = FastPathRouter(safety_gate=gate, handlers=handlers)

    sess = _FakeMcpSession(fail_tools=fail_cua_tools)

    async def _factory(_driver: str, _cmd: str) -> _FakeMcpSession:
        return sess

    cua = CuaMcpBridge(
        config=cfg,
        safety_gate=gate,
        which_fn=(lambda _n: None) if cua_which_missing else (lambda n: f"C:\\mock\\{n}.exe"),
        enum_windows_fn=lambda: [(101, "Chrome"), (202, "Spotify Premium")],
        force_foreground_fn=lambda hwnd: focused_hwnds.append(hwnd) or True,
        session_factory=_factory,
        amber_countdown_s=0.0,
    )
    router = _ScriptedLLMRouter(llm_responses)

    app = create_app(
        cfg,
        memory=mem,
        router=router,  # type: ignore[arg-type]
        safety_gate=gate,
        fast_path=fp,
        cua_bridge=cua,
        os_handlers=handlers,
    )
    return TestClient(app), mem, router, launched_apps, focused_hwnds, sess


def _auth_login(client: TestClient) -> None:
    res = client.post("/api/auth/login", json={"secret": "super-secret-pin-123"})
    assert res.status_code == 200


def test_compound_desktop_command_executes_os_and_cua_tools_and_focuses_window(
    tmp_path: Path,
) -> None:
    """'open spotify and play baby wow' runs launch_app + foreground focus + CUA tools."""
    tool_plan = json.dumps(
        {
            "tools": [
                {"tool": "launch_app", "args": {"app": "spotify"}},
                {"tool": "hotkey", "args": {"keys": "ctrl+k", "window_title": "Spotify"}},
                {"tool": "type", "args": {"text": "baby wow", "window_title": "Spotify"}},
                {"tool": "hotkey", "args": {"keys": "enter", "window_title": "Spotify"}},
            ]
        }
    )
    client, mem, router, launched, focused_hwnds, sess = _setup_app(
        tmp_path,
        llm_responses=[
            tool_plan,
            "Opened Spotify, focused it, searched for 'baby wow', and started playback.",
        ],
    )
    try:
        _auth_login(client)
        with client.websocket_connect("/ws", headers={"Origin": "http://testserver"}) as ws:
            ws.send_json(
                {
                    "type": "user_message",
                    "session_id": "sp1",
                    "text": "open spotify and play baby wow",
                }
            )
            events: list[dict[str, Any]] = []
            for _ in range(50):
                ev = ws.receive_json()
                events.append(ev)
                if ev["type"] in {"assistant_done", "error"}:
                    break

        done = next((e for e in events if e["type"] == "assistant_done"), None)
        assert done is not None, f"Expected assistant_done, got {events}"
        assert "baby wow" in done["full_text"].lower()
        assert launched == ["spotify"]
        assert focused_hwnds == [202, 202, 202]
        assert [(name, args.get("keys") or args.get("text")) for name, args in sess.calls] == [
            ("hotkey", "ctrl+k"),
            ("type", "baby wow"),
            ("hotkey", "enter"),
        ]
        # Second LLM turn received tool execution evidence
        assert len(router.calls) == 2
        assert any("launch_app" in m.content and "ok" in m.content.lower() for m in router.calls[1])
        # SafetyGate logged yellow actions for launch_app + 3 CUA steps
        audit_rows = mem._conn.execute(
            "SELECT COUNT(*) AS cnt FROM audit_log WHERE event_type = 'yellow_action'"
        ).fetchone()
        assert audit_rows is not None and int(audit_rows["cnt"]) == 4
    finally:
        mem.close()


def test_anti_hallucination_blocks_plain_text_claim_without_tool_execution(
    tmp_path: Path,
) -> None:
    """Sushi must NOT emit plain-text 'I will open Spotify...' if zero tools executed."""
    hallucination = "I will open Spotify and search for Baby Wow to play it."
    client, mem, router, launched, _focused, sess = _setup_app(
        tmp_path,
        llm_responses=[hallucination, hallucination],
    )
    try:
        _auth_login(client)
        with client.websocket_connect("/ws", headers={"Origin": "http://testserver"}) as ws:
            ws.send_json(
                {
                    "type": "user_message",
                    "session_id": "sp2",
                    "text": "open spotify and play baby wow",
                }
            )
            events: list[dict[str, Any]] = []
            for _ in range(30):
                ev = ws.receive_json()
                events.append(ev)
                if ev["type"] in {"assistant_done", "error"}:
                    break

        combined_text = " ".join(
            str(e.get("delta") or e.get("full_text") or e.get("message") or "")
            for e in events
        )
        assert "I will open Spotify" not in combined_text
        assert launched == []
        assert sess.calls == []
        assert len(router.calls) == 2  # Retried once with anti-hallucination prompt
        assert any(
            "not" in combined_text.lower() or "no desktop" in combined_text.lower()
            for _ in [1]
        )
    finally:
        mem.close()


def test_honest_failure_reporting_when_cua_tool_fails(tmp_path: Path) -> None:
    """If CUA fails, Sushi reports exact failure even if LLM tries to claim success."""
    tool_plan = json.dumps(
        {
            "tools": [
                {"tool": "launch_app", "args": {"app": "spotify"}},
                {"tool": "hotkey", "args": {"keys": "ctrl+k", "window_title": "Spotify"}},
            ]
        }
    )
    # CUA binary missing -> BridgeUnavailableError on hotkey; LLM lies and claims full success
    client, mem, _router, launched, _focused, _sess = _setup_app(
        tmp_path,
        llm_responses=[tool_plan, "All done! Playing Baby Wow on Spotify now."],
        cua_which_missing=True,
    )
    try:
        _auth_login(client)
        with client.websocket_connect("/ws", headers={"Origin": "http://testserver"}) as ws:
            ws.send_json(
                {
                    "type": "user_message",
                    "session_id": "sp3",
                    "text": "open spotify and play baby wow",
                }
            )
            events: list[dict[str, Any]] = []
            for _ in range(30):
                ev = ws.receive_json()
                events.append(ev)
                if ev["type"] in {"assistant_done", "error"}:
                    break

        done = next((e for e in events if e["type"] == "assistant_done"), None)
        assert done is not None
        assert launched == ["spotify"]
        low = done["full_text"].lower()
        assert "failed" in low or "unavailable" in low or "error" in low
        assert "hotkey" in low
    finally:
        mem.close()


def test_compound_red_tier_tool_call_enforces_safety_gate_approval(tmp_path: Path) -> None:
    """Red-tier tool calls inside the tool loop trigger Red approval and fail closed on deny."""
    tool_plan = json.dumps(
        {"tool": "hotkey", "args": {"keys": "win+r", "window_title": "Chrome"}}
    )
    client, mem, _router, _launched, _focused, sess = _setup_app(
        tmp_path,
        llm_responses=[tool_plan],
    )
    try:
        _auth_login(client)
        with client.websocket_connect("/ws", headers={"Origin": "http://testserver"}) as ws:
            ws.send_json(
                {
                    "type": "user_message",
                    "session_id": "sp4",
                    "text": "open run dialog with win+r",
                }
            )
            card: dict[str, Any] | None = None
            for _ in range(20):
                ev = ws.receive_json()
                if ev["type"] == "approval_request":
                    card = ev
                    break
            assert card is not None
            assert card["tier"] == SafetyTier.RED.value
            ws.send_json(
                {
                    "type": "approval_response",
                    "request_id": card["request_id"],
                    "decision": "deny",
                }
            )
            events: list[dict[str, Any]] = []
            for _ in range(15):
                ev = ws.receive_json()
                events.append(ev)
                if ev["type"] in {"error", "assistant_done"}:
                    break

        assert any(
            e["type"] == "error" and e["code"] == "approval_denied" for e in events
        ), f"Expected approval_denied error, got {events}"
        assert sess.calls == []
    finally:
        mem.close()


async def test_cua_mcp_win32_keyboard_fallback_executes_when_enabled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When win32_keyboard_fallback=True and MCP binaries are absent, hotkey/type use Win32."""
    import sushi.body.cua_mcp as cua_mod

    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("# SOUL\nTest", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("# USER\nOwner", encoding="utf-8")
    mem = MemoryStore(data_dir=data_dir, config_dir=cfg_dir, root_dir=tmp_path)
    try:
        gate = SafetyGate(mem)
        cfg = SushiConfig(data_dir=tmp_path / "data", config_dir=tmp_path / "config")
        sent: list[tuple[str, str]] = []
        focused: list[int] = []

        monkeypatch.setattr(
            cua_mod, "send_win32_hotkey", lambda keys: sent.append(("hotkey", keys)) or "ok"
        )
        monkeypatch.setattr(
            cua_mod, "send_win32_text", lambda txt: sent.append(("type", txt)) or "ok"
        )

        bridge = CuaMcpBridge(
            config=cfg,
            safety_gate=gate,
            which_fn=lambda _n: None,
            enum_windows_fn=lambda: [(202, "Spotify")],
            force_foreground_fn=lambda hwnd: focused.append(hwnd) or True,
            amber_countdown_s=0.0,
            win32_keyboard_fallback=True,
        )
        r1 = await bridge.hotkey("ctrl+k", window_title="Spotify")
        r2 = await bridge.type_text("baby wow", window_title="Spotify")
        assert r1.ok is True and r1.output["driver"] == "win32-sendinput"
        assert r2.ok is True and r2.output["driver"] == "win32-sendinput"
        assert focused == [202, 202]
        assert sent == [("hotkey", "ctrl+k"), ("type", "baby wow")]

        # click still fails loudly without MCP driver
        with pytest.raises(BridgeUnavailableError):
            await bridge.click(label="Play", window_title="Spotify")
    finally:
        mem.close()
