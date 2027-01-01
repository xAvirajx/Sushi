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
        mode_res = client.post(
            "/api/presence/action",
            json={"action": "set_execution_mode", "text": "drive"},
        )
        assert mode_res.status_code == 200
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
        mode_res = client.post(
            "/api/presence/action",
            json={"action": "set_execution_mode", "text": "drive"},
        )
        assert mode_res.status_code == 200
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


class _FakeUiaBackend:
    """In-memory UIA backend recording cursor-free Invoke / Value / Toggle calls."""

    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []

    def uia_invoke(
        self,
        *,
        runtime_id: list[int] | None = None,
        hwnd: int | None = None,
        automation_id: str | None = None,
        timeout_ms: int = 1500,
    ) -> dict[str, Any]:
        self.calls.append(("invoke", list(runtime_id or ()), hwnd))
        return {"ok": True}

    def uia_set_value(
        self,
        *,
        runtime_id: list[int] | None = None,
        value: str = "",
        hwnd: int | None = None,
        automation_id: str | None = None,
        timeout_ms: int = 1500,
    ) -> dict[str, Any]:
        self.calls.append(("set_value", list(runtime_id or ()), value, hwnd))
        return {"ok": True}

    def uia_toggle(
        self,
        *,
        runtime_id: list[int] | None = None,
        hwnd: int | None = None,
        automation_id: str | None = None,
        timeout_ms: int = 1500,
    ) -> dict[str, Any]:
        self.calls.append(("toggle", list(runtime_id or ()), hwnd))
        return {"ok": True}

    def uia_select(
        self,
        *,
        runtime_id: list[int] | None = None,
        hwnd: int | None = None,
        automation_id: str | None = None,
        timeout_ms: int = 1500,
    ) -> dict[str, Any]:
        self.calls.append(("select", list(runtime_id or ()), hwnd))
        return {"ok": True}

    def uia_expand_collapse(
        self,
        *,
        runtime_id: list[int] | None = None,
        action: str = "toggle",
        hwnd: int | None = None,
        automation_id: str | None = None,
        timeout_ms: int = 1500,
    ) -> dict[str, Any]:
        self.calls.append(("expand_collapse", list(runtime_id or ()), action, hwnd))
        return {"ok": True}


def _ws_chat_turn(
    client: TestClient,
    *,
    session_id: str,
    text: str,
    max_events: int = 60,
) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    with client.websocket_connect("/ws", headers={"Origin": "http://testserver"}) as ws:
        ws.send_json({"type": "user_message", "session_id": session_id, "text": text})
        for _ in range(max_events):
            ev = ws.receive_json()
            events.append(ev)
            if ev["type"] in {"assistant_done", "error"}:
                break
    return events


def test_def01_chat_dry_run_plans_desktop_tools_without_notepad_or_focus_mutations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """DEF-01: dry_run chat plans all desktop tools with 0 OS clicks/keystrokes/focus steals."""
    tool_plan = json.dumps(
        {
            "tools": [
                {"tool": "launch_app", "args": {"app": "notepad"}},
                {
                    "tool": "focus_window",
                    "args": {"window_title": "Untitled - Notepad"},
                },
                {
                    "tool": "click",
                    "args": {"x": 200, "y": 240, "window_title": "Untitled - Notepad"},
                },
                {
                    "tool": "double_click",
                    "args": {"x": 200, "y": 240, "window_title": "Untitled - Notepad"},
                },
                {
                    "tool": "right_click",
                    "args": {"x": 200, "y": 240, "window_title": "Untitled - Notepad"},
                },
                {
                    "tool": "type_text",
                    "args": {
                        "text": "DO NOT TYPE",
                        "x": 200,
                        "y": 240,
                        "window_title": "Untitled - Notepad",
                    },
                },
                {
                    "tool": "press_key",
                    "args": {"key": "enter", "window_title": "Untitled - Notepad"},
                },
                {
                    "tool": "hotkey",
                    "args": {"keys": "ctrl+s", "window_title": "Untitled - Notepad"},
                },
            ]
        }
    )
    client, mem, router, launched, focused_hwnds, sess = _setup_app(
        tmp_path,
        llm_responses=[tool_plan, "Dry-run preview ready with zero Notepad changes."],
    )
    try:
        uia = _FakeUiaBackend()
        dry_events: list[Any] = []
        executor = client.app.state.action_executor
        executor._uia_backend = uia
        executor._on_dry_run_event = dry_events.append
        monkeypatch.setattr(
            client.app.state.observer,
            "resolve_element_at_point",
            lambda _x, _y, **_kw: {
                "hwnd": 404,
                "window_title": "Untitled - Notepad",
                "process_name": "notepad.exe",
                "runtime_id": [42, 7],
                "control_name": "Text Editor",
                "control_type": "Edit",
                "automation_id": "RichEditD2DPT",
                "is_password": False,
                "supported_patterns": ["Value"],
            },
        )
        _auth_login(client)
        res = client.post(
            "/api/presence/action",
            json={"action": "set_execution_mode", "text": "dry_run"},
        )
        assert res.status_code == 200 and res.json()["execution_mode"] == "dry_run"

        events = _ws_chat_turn(client, session_id="def01-dry", text="edit notepad dry run")
        done = next((e for e in events if e["type"] == "assistant_done"), None)
        assert done is not None, f"Expected assistant_done, got {events}"
        assert launched == []
        assert focused_hwnds == []
        assert sess.calls == []
        assert uia.calls == []
        assert len(dry_events) >= 6
        assert any("dry_run" in m.content.lower() for m in router.calls[1])
    finally:
        mem.close()


def test_def01_chat_background_enforces_uia_no_focus_steal_and_background_unsupported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """DEF-01: background mode returns BackgroundUnsupported & uses cursor-free UIA."""
    unsupported_plan = json.dumps(
        {
            "tools": [
                {"tool": "focus_window", "args": {"window_title": "Spotify"}},
                {"tool": "hotkey", "args": {"keys": "ctrl+k", "window_title": "Spotify"}},
                {
                    "tool": "right_click",
                    "args": {"x": 320, "y": 240, "window_title": "CustomCanvas"},
                },
            ]
        }
    )
    uia_plan = json.dumps(
        {
            "tools": [
                {
                    "tool": "type_text",
                    "args": {
                        "text": "hello background",
                        "x": 150,
                        "y": 220,
                        "window_title": "Untitled - Notepad",
                    },
                },
                {
                    "tool": "click",
                    "args": {"x": 180, "y": 260, "window_title": "Untitled - Notepad"},
                },
            ]
        }
    )
    client, mem, router, _launched, focused_hwnds, sess = _setup_app(
        tmp_path,
        llm_responses=[
            unsupported_plan,
            "Those steps require Drive mode.",
            uia_plan,
            "Updated Notepad in background without stealing focus.",
        ],
    )
    try:
        uia = _FakeUiaBackend()
        client.app.state.action_executor._uia_backend = uia

        def _fake_resolve(x: int, y: int, **_kw: Any) -> dict[str, Any] | None:
            if (x, y) == (150, 220):
                return {
                    "hwnd": 404,
                    "window_title": "Untitled - Notepad",
                    "process_name": "notepad.exe",
                    "runtime_id": [42, 10],
                    "control_name": "Text Editor",
                    "control_type": "Edit",
                    "automation_id": "RichEditD2DPT",
                    "is_password": False,
                    "supported_patterns": ["Value"],
                }
            if (x, y) == (180, 260):
                return {
                    "hwnd": 404,
                    "window_title": "Untitled - Notepad",
                    "process_name": "notepad.exe",
                    "runtime_id": [42, 11],
                    "control_name": "Word Wrap",
                    "control_type": "Button",
                    "automation_id": "btn_word_wrap",
                    "is_password": False,
                    "supported_patterns": ["Invoke"],
                }
            return {
                "hwnd": 303,
                "window_title": "CustomCanvas",
                "process_name": "canvas.exe",
                "runtime_id": [],
                "control_name": "Canvas",
                "control_type": "Pane",
                "automation_id": "",
                "is_password": False,
                "supported_patterns": [],
            }

        monkeypatch.setattr(client.app.state.observer, "resolve_element_at_point", _fake_resolve)
        _auth_login(client)

        ev1 = _ws_chat_turn(client, session_id="def01-bg1", text="focus spotify and right click")
        assert any(e["type"] == "assistant_done" for e in ev1)
        assert focused_hwnds == []
        assert sess.calls == []
        tool_report_1 = router.calls[1][-1].content
        assert "BackgroundUnsupported" in tool_report_1 or "PatternUnsupported" in tool_report_1
        assert uia.calls == []

        ev2 = _ws_chat_turn(client, session_id="def01-bg2", text="type into notepad in background")
        assert any(e["type"] == "assistant_done" for e in ev2)
        assert focused_hwnds == []
        assert sess.calls == []
        assert ("set_value", [42, 10], "hello background", 404) in uia.calls
        assert ("invoke", [42, 11], 404) in uia.calls
    finally:
        mem.close()


def test_def01_chat_guide_emits_guide_hud_callouts_with_zero_os_mutations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """DEF-01: guide mode emits GuideHud step callouts and performs 0 OS mutations/focus steals."""
    guide_plan = json.dumps(
        {
            "tools": [
                {
                    "tool": "click",
                    "args": {
                        "x": 400,
                        "y": 300,
                        "label": "File",
                        "window_title": "Untitled - Notepad",
                    },
                },
                {
                    "tool": "type_text",
                    "args": {"text": "draft line", "window_title": "Untitled - Notepad"},
                },
                {
                    "tool": "hotkey",
                    "args": {"keys": "ctrl+s", "window_title": "Untitled - Notepad"},
                },
            ]
        }
    )
    client, mem, _router, launched, focused_hwnds, sess = _setup_app(
        tmp_path,
        llm_responses=[guide_plan, "Follow the highlighted Guide HUD callouts."],
    )
    try:
        uia = _FakeUiaBackend()
        steps: list[Any] = []
        hud_calls: list[list[Any]] = []
        executor = client.app.state.action_executor
        executor._uia_backend = uia
        executor._on_guide_step = steps.append
        monkeypatch.setattr(
            client.app.state.guide_hud,
            "show_guide_steps",
            lambda s: hud_calls.append(list(s)) or True,
        )
        _auth_login(client)
        res = client.post(
            "/api/presence/action",
            json={"action": "set_execution_mode", "text": "guide"},
        )
        assert res.status_code == 200 and res.json()["execution_mode"] == "guide"

        events = _ws_chat_turn(client, session_id="def01-guide", text="show me how to save notepad")
        assert any(e["type"] == "assistant_done" for e in events)
        assert launched == []
        assert focused_hwnds == []
        assert sess.calls == []
        assert uia.calls == []
        assert len(steps) == 3
        assert len(hud_calls) >= 3
    finally:
        mem.close()


@pytest.mark.parametrize(
    ("coords", "point_meta", "tool_name", "extra_args"),
    [
        (
            (450, 620),
            {
                "hwnd": 501,
                "window_title": "Mail - Inbox",
                "process_name": "outlook.exe",
                "runtime_id": [42, 91],
                "control_name": "Send",
                "control_type": "Button",
                "automation_id": "send_btn",
                "is_password": False,
                "supported_patterns": ["Invoke"],
            },
            "click",
            {},
        ),
        (
            (460, 620),
            {
                "hwnd": 502,
                "window_title": "Files",
                "process_name": "explorer.exe",
                "runtime_id": [42, 92],
                "control_name": "Delete",
                "control_type": "Button",
                "automation_id": "delete_btn",
                "is_password": False,
                "supported_patterns": ["Invoke"],
            },
            "click",
            {},
        ),
        (
            (470, 620),
            {
                "hwnd": 503,
                "window_title": "Checkout",
                "process_name": "chrome.exe",
                "runtime_id": [42, 93],
                "control_name": "Pay ₹4,999",
                "control_type": "Button",
                "automation_id": "pay_now",
                "is_password": False,
                "supported_patterns": ["Invoke"],
            },
            "click",
            {},
        ),
        (
            (480, 620),
            {
                "hwnd": 504,
                "window_title": "Sign in",
                "process_name": "chrome.exe",
                "runtime_id": [42, 94],
                "control_name": "Password",
                "control_type": "Edit",
                "automation_id": "passwd",
                "is_password": True,
                "supported_patterns": ["Value"],
            },
            "type_text",
            {"text": "my-secret-pw"},
        ),
    ],
)
async def test_def01_raw_xy_chat_and_cua_clicks_resolve_uia_and_block_irreversible_controls(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    coords: tuple[int, int],
    point_meta: dict[str, Any],
    tool_name: str,
    extra_args: dict[str, Any],
) -> None:
    """DEF-01: raw {x, y} chat & CUA calls resolve UIA/password and hit PENDING_CONFIRMATION."""
    from sushi.body.cua_mcp import UiaAction
    from sushi.safety.gate import ConfirmationState, SafetyError

    tool_plan = json.dumps(
        {"tool": tool_name, "args": {"x": coords[0], "y": coords[1], **extra_args}}
    )
    client, mem, _router, _launched, focused_hwnds, sess = _setup_app(
        tmp_path,
        llm_responses=[tool_plan],
    )
    try:
        uia = _FakeUiaBackend()
        client.app.state.action_executor._uia_backend = uia
        monkeypatch.setattr(
            client.app.state.observer,
            "resolve_element_at_point",
            lambda _x, _y, **_kw: dict(point_meta),
        )
        _auth_login(client)
        assert (
            client.post(
                "/api/presence/action",
                json={"action": "set_execution_mode", "text": "drive"},
            ).status_code
            == 200
        )
        with client.websocket_connect("/ws", headers={"Origin": "http://testserver"}) as ws:
            ws.send_json(
                {
                    "type": "user_message",
                    "session_id": f"def01-red-{coords[0]}",
                    "text": f"perform {tool_name} at {coords[0]}, {coords[1]}",
                }
            )
            card: dict[str, Any] | None = None
            pre_events: list[dict[str, Any]] = []
            for _ in range(30):
                ev = ws.receive_json()
                pre_events.append(ev)
                if ev["type"] == "approval_request":
                    card = ev
                    break
                if ev["type"] in {"assistant_done", "error"}:
                    break
            assert card is not None, (
                f"Expected PENDING_CONFIRMATION approval_request, got {pre_events}"
            )
            assert card["tier"] == SafetyTier.RED.value
            assert card.get("state") == ConfirmationState.PENDING_CONFIRMATION.value
            ws.send_json(
                {
                    "type": "approval_response",
                    "request_id": card["request_id"],
                    "decision": "deny",
                }
            )
            tail: list[dict[str, Any]] = []
            for _ in range(20):
                ev = ws.receive_json()
                tail.append(ev)
                if ev["type"] in {"error", "assistant_done"}:
                    break

        assert any(e["type"] == "error" and e["code"] == "approval_denied" for e in tail)
        assert sess.calls == []
        assert uia.calls == []
        assert focused_hwnds == []

        # Direct CuaMcpBridge.execute must also hit PENDING_CONFIRMATION on raw {x, y}
        cua = client.app.state.cua_bridge
        gate = client.app.state.safety_gate
        gate._gui_confirmation_timeout_s = 0.05
        with pytest.raises(SafetyError):
            await cua.execute(
                UiaAction(
                    tool_name=tool_name,
                    args={"x": coords[0], "y": coords[1], **extra_args},
                ),
                ttl_seconds=0.05,
            )
        assert sess.calls == []
    finally:
        mem.close()


def test_def11_memory_save_executes_without_approval_and_prompts_clarified(
    tmp_path: Path,
) -> None:
    """DEF-11: memory_save saves facts to FTS5/vec without [Approve] and recalls across turns."""
    from sushi.body.desktop_tools import ALLOWED_DESKTOP_TOOLS, DESKTOP_TOOL_DECLARATIONS
    from sushi.core.memory import CORE_INVARIANTS

    decl_joined = "\n".join(DESKTOP_TOOL_DECLARATIONS)
    assert "memory_save" in ALLOWED_DESKTOP_TOOLS
    assert "memory_save" in decl_joined
    assert "[Approve]" in decl_joined
    assert "Tier-3 Markdown" in CORE_INVARIANTS or "without approval" in CORE_INVARIANTS

    tool_call = json.dumps(
        {
            "tool": "memory_save",
            "args": {
                "topic": "audit_marker",
                "content": "Favorite test tea is Ginger Masala Chai; code color is Cobalt-77.",
            },
        }
    )
    client, mem, router, _launched, _focused, _sess = _setup_app(
        tmp_path,
        llm_responses=[
            tool_call,
            "Saved: favorite test tea is Ginger Masala Chai and code color is Cobalt-77.",
            "Your favorite test tea is Ginger Masala Chai and your code color is Cobalt-77.",
        ],
    )
    try:
        _auth_login(client)
        with client.websocket_connect("/ws", headers={"Origin": "http://testserver"}) as ws:
            ws.send_json(
                {
                    "type": "user_message",
                    "session_id": "def11-mem",
                    "text": (
                        "Remember this audit marker: my favorite test tea is "
                        "Ginger Masala Chai and my code color is Cobalt-77."
                    ),
                }
            )
            turn1_events: list[dict[str, Any]] = []
            for _ in range(30):
                ev = ws.receive_json()
                turn1_events.append(ev)
                if ev["type"] in {"assistant_done", "error"}:
                    break
            done1 = next(
                (e for e in turn1_events if e["type"] == "assistant_done"),
                None,
            )
            assert done1 is not None, f"Expected assistant_done, got {turn1_events}"
            assert "[Approve]" not in done1["full_text"]
            assert not any(e["type"] == "approval_request" for e in turn1_events)

        approvals = client.get("/api/approvals").json()["approvals"]
        assert approvals == []

        hits = mem.recall_knowledge("Ginger Masala Chai Cobalt-77", limit=5)
        assert any("Ginger Masala Chai" in h.content for h in hits)

        # Second turn recalls the stored memory in dynamic context without error
        with client.websocket_connect("/ws", headers={"Origin": "http://testserver"}) as ws:
            ws.send_json(
                {
                    "type": "user_message",
                    "session_id": "def11-recall",
                    "text": "What is my favorite test tea and code color?",
                }
            )
            turn2_events: list[dict[str, Any]] = []
            for _ in range(20):
                ev = ws.receive_json()
                turn2_events.append(ev)
                if ev["type"] in {"assistant_done", "error"}:
                    break
            assert any(e["type"] == "assistant_done" for e in turn2_events), turn2_events

        last_prompt = "\n".join(m.content for m in router.calls[-1])
        assert "Ginger Masala Chai" in last_prompt
        assert "Cobalt-77" in last_prompt
    finally:
        mem.close()


def test_parse_tool_calls_extracts_fenced_and_balanced_json_with_prose() -> None:
    """FIX 1.1: parse_tool_calls handles leading/trailing prose & strip_tool_json cleans UI."""
    from sushi.body.desktop_tools import parse_tool_calls, strip_tool_json_from_prose

    mixed_fenced = (
        "**Executing in Drive mode…**\n\n"
        "```json\n"
        '{"tools": [{"tool": "launch_app", "args": {"app": "chrome"}}]}\n'
        "```\n"
        "Let me know if you need anything else."
    )
    assert parse_tool_calls(mixed_fenced) == [("launch_app", {"app": "chrome"})]
    cleaned = strip_tool_json_from_prose(mixed_fenced)
    assert "```json" not in cleaned
    assert '"tools"' not in cleaned
    assert "Executing in Drive mode" in cleaned

    mixed_bare = 'Sure! {"tool":"set_ui_theme","args":{"accent":"cyber"}} Done.'
    assert parse_tool_calls(mixed_bare) == [("set_ui_theme", {"accent": "cyber"})]
    assert '"tool"' not in strip_tool_json_from_prose(mixed_bare)

    # Non-tool JSON remains untouched
    normal_json = 'Example config:\n```json\n{"name": "Alice", "role": "dev"}\n```'
    assert parse_tool_calls(normal_json) is None
    assert "Alice" in strip_tool_json_from_prose(normal_json)


def test_streaming_live_never_dumps_raw_tool_json_with_leading_prose(tmp_path: Path) -> None:
    """FIX 1.1: Leading prose before fenced JSON still executes tools and never dumps raw JSON."""
    mixed_reply = (
        "**Executing in Drive mode…**\n\n"
        "```json\n"
        '{"tools": [{"tool": "launch_app", "args": {"app": "chrome"}}]}\n'
        "```"
    )
    client, mem, _router, launched, _focused, _sess = _setup_app(
        tmp_path,
        llm_responses=[mixed_reply, "Opened Chrome."],
    )
    try:
        _auth_login(client)
        with client.websocket_connect("/ws", headers={"Origin": "http://testserver"}) as ws:
            ws.send_json(
                {
                    "type": "user_message",
                    "session_id": "slice1-prose",
                    "text": "hey buddy please take care of chrome for me",
                }
            )
            events: list[dict[str, Any]] = []
            for _ in range(40):
                ev = ws.receive_json()
                events.append(ev)
                if ev["type"] in {"assistant_done", "error"}:
                    break
        assert launched == ["chrome"]
        all_text = " ".join(
            str(e.get("delta") or e.get("full_text") or "") for e in events
        )
        assert "```json" not in all_text
        assert '"tools"' not in all_text
    finally:
        mem.close()


def test_native_tool_calls_execute_without_text_parsing_and_internal_ui_tools(
    tmp_path: Path,
) -> None:
    """FIX 1.1/1.2/1.6: Native StreamChunk.tool_calls invoke set_execution_mode & set_ui_theme."""
    from sushi.core.router import ToolCall

    class _NativeToolRouter:
        def __init__(self) -> None:
            self.step = 0

        async def stream(
            self,
            messages: Sequence[ChatMessage],
            *,
            profile: TaskProfile = TaskProfile.FAST,
            tools: Any = None,
            **_kwargs: Any,
        ) -> AsyncIterator[StreamChunk]:
            assert tools is not None and len(tools) >= 20
            self.step += 1
            if self.step == 1:
                yield StreamChunk(
                    delta="",
                    provider="gemini",
                    model="gemini-3.8-flash",
                    tool_calls=(
                        ToolCall(name="set_execution_mode", args={"mode": "drive"}, id="tc1"),
                        ToolCall(name="set_ui_theme", args={"accent": "cyber"}, id="tc2"),
                    ),
                )
            else:
                yield StreamChunk(
                    delta="Switched to drive mode and cyber theme.",
                    provider="gemini",
                    model="gemini-3.8-flash",
                )

        async def aclose(self) -> None:
            return None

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
    app = create_app(cfg, memory=mem, router=_NativeToolRouter())  # type: ignore[arg-type]
    client = TestClient(app)
    try:
        _auth_login(client)
        with client.websocket_connect("/ws", headers={"Origin": "http://testserver"}) as ws:
            ws.send_json(
                {
                    "type": "user_message",
                    "session_id": "native-tc",
                    "text": "prepare drive mode and neon style",
                }
            )
            events: list[dict[str, Any]] = []
            for _ in range(40):
                ev = ws.receive_json()
                events.append(ev)
                if ev["type"] in {"assistant_done", "error"}:
                    break
        assert any(e["type"] == "assistant_done" for e in events), events
        assert app.state.ui_theme.accent == "cyber"
        assert (data_dir / "ui_theme.json").is_file()
        assert json.loads((data_dir / "ui_theme.json").read_text(encoding="utf-8"))["accent"] == (
            "cyber"
        )
        assert mem.get_setting("execution_mode") == "drive"
    finally:
        mem.close()


def test_configurable_budgets_separate_observe_and_circuit_breaker(tmp_path: Path) -> None:
    """FIX 1.5: Observe calls don't consume mutation budget; consecutive failures trip breaker."""
    from sushi.body.desktop_tools import OBSERVE_ONLY_TOOLS

    assert "wait" in OBSERVE_ONLY_TOOLS
    assert "get_desktop_state" in OBSERVE_ONLY_TOOLS
    assert "browser_dom_snapshot" in OBSERVE_ONLY_TOOLS
    assert "desktop_observe" in OBSERVE_ONLY_TOOLS

    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("# SOUL\nYou are Sushi.", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("# USER\nOwner", encoding="utf-8")

    # 3 wait calls + 2 mutating calls with max_tool_calls_per_turn=2 must ALL succeed!
    cfg = SushiConfig(
        app_secret="super-secret-pin-123",
        gemini_api_key="test-gemini",
        data_dir=data_dir,
        config_dir=cfg_dir,
        max_tool_iterations=10,
        max_tool_calls_per_turn=2,
        max_consecutive_tool_failures=3,
    )
    mem = MemoryStore(data_dir=data_dir, config_dir=cfg_dir, root_dir=tmp_path)
    launched: list[str] = []
    handlers = OSHandlers(
        workspace_dir=data_dir / "workspace",
        launch_app_fn=lambda a: launched.append(a) or f"Launched {a}",
    )
    plan_ok = json.dumps(
        {
            "tools": [
                {"tool": "wait", "args": {"seconds": 0.05}},
                {"tool": "launch_app", "args": {"app": "notepad"}},
                {"tool": "wait", "args": {"seconds": 0.05}},
                {"tool": "wait", "args": {"seconds": 0.05}},
                {"tool": "launch_app", "args": {"app": "calc"}},
            ]
        }
    )
    router = _ScriptedLLMRouter([plan_ok, "Launched notepad and calc."])
    app = create_app(cfg, memory=mem, router=router, os_handlers=handlers)  # type: ignore[arg-type]
    client = TestClient(app)
    try:
        _auth_login(client)
        with client.websocket_connect("/ws", headers={"Origin": "http://testserver"}) as ws:
            ws.send_json(
                {
                    "type": "user_message",
                    "session_id": "budget-ok",
                    "text": "open notepad and calc",
                }
            )
            events: list[dict[str, Any]] = []
            for _ in range(50):
                ev = ws.receive_json()
                events.append(ev)
                if ev["type"] in {"assistant_done", "error"}:
                    break
        assert launched == ["notepad", "calc"]
        assert any(e["type"] == "assistant_done" for e in events)

        # Consecutive failure circuit breaker stops after 3 failures (with ample mutation budget)
        cfg_cb = SushiConfig(
            app_secret="super-secret-pin-123",
            gemini_api_key="test-gemini",
            data_dir=tmp_path / "data_cb",
            config_dir=cfg_dir,
            max_tool_iterations=10,
            max_tool_calls_per_turn=10,
            max_consecutive_tool_failures=3,
        )
        mem_cb = MemoryStore(data_dir=tmp_path / "data_cb", config_dir=cfg_dir, root_dir=tmp_path)
        plan_fail = json.dumps(
            {
                "tools": [
                    {"tool": "bogus_1", "args": {}},
                    {"tool": "bogus_2", "args": {}},
                    {"tool": "bogus_3", "args": {}},
                    {"tool": "bogus_4", "args": {}},
                    {"tool": "bogus_5", "args": {}},
                ]
            }
        )
        router_cb = _ScriptedLLMRouter([plan_fail])
        app_cb = create_app(cfg_cb, memory=mem_cb, router=router_cb, os_handlers=handlers)  # type: ignore[arg-type]
        client_cb = TestClient(app_cb)
        try:
            _auth_login(client_cb)
            with client_cb.websocket_connect("/ws", headers={"Origin": "http://testserver"}) as ws:
                ws.send_json(
                    {
                        "type": "user_message",
                        "session_id": "budget-cb",
                        "text": "execute the bogus workflow steps now",
                    }
                )
                fail_events: list[dict[str, Any]] = []
                for _ in range(40):
                    ev = ws.receive_json()
                    fail_events.append(ev)
                    if ev["type"] in {"assistant_done", "error"}:
                        break
            done_fail = next(e for e in fail_events if e["type"] == "assistant_done")
            low_fail = done_fail["full_text"].lower()
            assert "stopped after 3 consecutive tool failures" in low_fail
            assert "bogus_1" in low_fail and "bogus_3" in low_fail
            assert "bogus_4" not in low_fail
        finally:
            mem_cb.close()
    finally:
        mem.close()


def test_deterministic_cdp_tools_skip_auto_screenshot_and_clear_stale_vision(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Slice 3.5: Deterministic/CDP tools must not auto-attach screenshots or lock vision."""
    from sushi.body.browser_harness import BrowserHarness
    from sushi.body.safety import ExecutionResult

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
    screenshot_calls: list[str] = []
    require_vision_flags: list[bool] = []
    has_image_flags: list[bool] = []

    class _RecordingRouter:
        def __init__(self, responses: list[str]) -> None:
            self._responses = list(responses)

        async def stream(
            self,
            messages: Sequence[ChatMessage],
            *,
            profile: TaskProfile = TaskProfile.FAST,
            require_vision: bool = False,
            **_kwargs: Any,
        ) -> AsyncIterator[StreamChunk]:
            require_vision_flags.append(bool(require_vision))
            has_image_flags.append(any(m.has_image or bool(m.images) for m in messages))
            text = self._responses.pop(0) if self._responses else "Summary complete."
            yield StreamChunk(delta=text, provider="groq", model="openai/gpt-oss-120b")

        async def aclose(self) -> None:
            return None

    harness = BrowserHarness(config=cfg, safety_gate=gate, amber_countdown_s=0.0)
    harness._ws = object()  # type: ignore[assignment]

    open_url_calls: list[str] = []

    async def _fake_open_url(url: str, **_kw: Any) -> ExecutionResult:
        open_url_calls.append(url)
        return ExecutionResult(
            ok=True,
            tier_level=1,
            safety_tier=SafetyTier.GREEN,
            output={"url": url, "title": "City Sushi - YouTube"},
        )

    async def _fake_dom_snapshot(**_kw: Any) -> ExecutionResult:
        return ExecutionResult(
            ok=True,
            tier_level=1,
            safety_tier=SafetyTier.GREEN,
            output={"url": "https://www.youtube.com/watch?v=UrCcJEqX5r8", "elements": []},
        )

    async def _fake_screenshot(**_kw: Any) -> ExecutionResult:
        screenshot_calls.append("browser_screenshot")
        return ExecutionResult(
            ok=True,
            tier_level=1,
            safety_tier=SafetyTier.GREEN,
            output={"data": "iVBORw0KGgo="},
        )

    monkeypatch.setattr(harness, "open_url", _fake_open_url)
    monkeypatch.setattr(harness, "dom_snapshot", _fake_dom_snapshot)
    monkeypatch.setattr(harness, "browser_screenshot", _fake_screenshot)

    import sushi.learning.youtube_transcript as yt_mod

    async def _fake_yt_search(
        _q: str, *, shorts_only: bool = False, max_results: int = 5
    ) -> list[dict[str, Any]]:
        return [{"id": "UrCcJEqX5r8", "title": "City Sushi", "channel": "Clips"}]

    async def _fake_yt_tx(_url_or_id: str, **_kw: Any) -> dict[str, Any]:
        return {"id": "UrCcJEqX5r8", "transcript": "real transcript text", "source": "stub"}

    monkeypatch.setattr(yt_mod, "youtube_search", _fake_yt_search)
    monkeypatch.setattr(yt_mod, "youtube_get_transcript", _fake_yt_tx)

    router = _RecordingRouter(
        [
            json.dumps({"tool": "youtube_search", "args": {"query": "city sushi"}}),
            json.dumps(
                {
                    "tool": "browser_open_url",
                    "args": {"url": "https://www.youtube.com/watch?v=UrCcJEqX5r8"},
                }
            ),
            json.dumps({"tool": "browser_dom_snapshot", "args": {}}),
            json.dumps({"tool": "youtube_get_transcript", "args": {"url_or_id": "UrCcJEqX5r8"}}),
            "The Short is about City Sushi.",
        ]
    )
    app = create_app(
        cfg,
        memory=mem,
        router=router,  # type: ignore[arg-type]
        safety_gate=gate,
        browser_harness=harness,
    )
    client = TestClient(app)
    try:
        _auth_login(client)
        with client.websocket_connect("/ws", headers={"Origin": "http://testserver"}) as ws:
            ws.send_json(
                {
                    "type": "user_message",
                    "session_id": "det-no-shot",
                    "text": "Go to YouTube, search city sushi, open a Short, and summarize it",
                }
            )
            events: list[dict[str, Any]] = []
            for _ in range(80):
                ev = ws.receive_json()
                events.append(ev)
                if ev["type"] in {"assistant_done", "error"}:
                    break
        assert open_url_calls == ["https://www.youtube.com/watch?v=UrCcJEqX5r8"]
        assert any(
            e.get("type") == "thinking_delta" and "browser_open_url: ok" in str(e.get("text") or "")
            for e in events
        )
        assert screenshot_calls == []
        assert any(e["type"] == "assistant_done" for e in events)
        assert not any(require_vision_flags)
        assert not any(has_image_flags)
    finally:
        mem.close()
