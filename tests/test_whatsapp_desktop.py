"""Unit & safety tests for Component 4.1: native 1-call `whatsapp_desktop_send` tool."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import pytest

from sushi.body.desktop_tools import (
    ALLOWED_DESKTOP_TOOLS,
    DESKTOP_TOOL_DECLARATIONS,
    DESKTOP_TOOL_SCHEMAS,
    DesktopToolDispatcher,
)
from sushi.body.fast_path import OSHandlers
from sushi.core.config import SushiConfig
from sushi.core.memory import MemoryStore
from sushi.core.router import ChatMessage, _select_compact_openai_tools
from sushi.safety.gate import ExecutionRequest, SafetyGate, SafetyTier
from sushi.voice.live_session import _live_tool_schemas


@dataclass
class _FakeCtrl:
    id: int
    control_type: str
    name: str
    bbox_screen: tuple[int, int, int, int]
    automation_id: str = ""
    value: str = ""
    is_enabled: bool = True
    is_offscreen: bool = False


@dataclass
class _FakeSnap:
    controls: list[_FakeCtrl]
    window_title: str = "WhatsApp"
    process_name: str = "WhatsApp.exe"
    hwnd: int = 101


def test_whatsapp_desktop_send_registration_and_compact_tools() -> None:
    """Registered in ALLOWED_DESKTOP_TOOLS, schemas, declarations, live voice, compact router."""
    assert "whatsapp_desktop_send" in ALLOWED_DESKTOP_TOOLS
    schema_names = {s["function"]["name"] for s in DESKTOP_TOOL_SCHEMAS}
    assert "whatsapp_desktop_send" in schema_names

    decls_text = "\n".join(DESKTOP_TOOL_DECLARATIONS)
    assert "native_app_preference" in decls_text
    assert "whatsapp_desktop_send" in decls_text
    assert "web.whatsapp.com" in decls_text

    live_names = {s["name"] for s in _live_tool_schemas()}
    assert "whatsapp_desktop_send" in live_names

    for prompt in (
        "send a whatsapp message to Alice saying hi",
        "message upkatta hello",
        "send a note to Bob",
        "open chat with Carol",
    ):
        compact = _select_compact_openai_tools(
            [ChatMessage(role="user", content=prompt)],
            DESKTOP_TOOL_SCHEMAS,
        )
        names = {t["function"]["name"] for t in compact}
        assert "whatsapp_desktop_send" in names, f"Missing for prompt: {prompt!r}"


def test_whatsapp_desktop_send_safety_tier_red_vs_yellow(tmp_path: Any) -> None:
    """dry_run_draft=False is Red-tier; dry_run_draft=True is Yellow-tier."""
    mem = MemoryStore(data_dir=tmp_path / "gate_data")
    try:
        gate = SafetyGate(mem)
        red_req = ExecutionRequest(
            tool_name="whatsapp_desktop_send",
            tier_level=0,
            args={"recipients": ["upkatta"], "message": "Hello", "dry_run_draft": False},
        )
        yellow_req = ExecutionRequest(
            tool_name="whatsapp_desktop_send",
            tier_level=0,
            args={"recipients": ["upkatta"], "message": "Hello", "dry_run_draft": True},
        )
        assert gate.classify(red_req) == SafetyTier.RED
        assert gate.classify(yellow_req) == SafetyTier.YELLOW
    finally:
        mem.close()


def test_send_whatsapp_desktop_messages_dry_run_draft_preserves_clipboard() -> None:
    """Drafts message in verified WhatsApp Desktop chat without pressing Enter."""
    from sushi.body.whatsapp_desktop import send_whatsapp_desktop_messages

    clipboard = {"text": "user-secret-clipboard"}
    hotkeys: list[str] = []
    clicks: list[tuple[int, int]] = []
    launched: list[str] = []

    snap = _FakeSnap(
        controls=[
            _FakeCtrl(1, "Edit", "Search or start new chat", (10, 80, 300, 120), "SearchBox"),
            _FakeCtrl(2, "ListItem", "upkatta", (10, 140, 300, 200), "ChatItem"),
            _FakeCtrl(3, "Text", "upkatta", (350, 40, 700, 80), "ChatHeader"),
            _FakeCtrl(4, "Edit", "Type a message", (350, 620, 900, 680), "Composer"),
        ]
    )

    res = send_whatsapp_desktop_messages(
        ["upkatta"],
        "Line 1\nLine 2 summary",
        dry_run_draft=True,
        resolve_app_fn=lambda alias: "shell:AppsFolder\\WhatsAppDesktop!App",
        launch_fn=lambda alias: launched.append(alias) or "Launched whatsapp",
        focus_fn=lambda title: "WhatsApp",
        find_window_fn=lambda title: (101, "WhatsApp"),
        uia_snapshot_fn=lambda hwnd: snap,
        hotkey_fn=lambda keys: hotkeys.append(keys) or keys,
        click_fn=lambda x, y: clicks.append((x, y)) or "clicked",
        read_clip_fn=lambda: clipboard["text"],
        write_clip_fn=lambda t: clipboard.__setitem__("text", t),
        sleep_fn=lambda s: None,
    )

    assert res["ok"] is True
    assert res["dry_run_draft"] is True
    assert res["drafted_count"] == 1
    assert res["sent_count"] == 0
    assert res["results"][0]["status"] == "drafted"
    assert res["results"][0]["verified_chat"] == "upkatta"
    assert "enter" not in hotkeys
    assert clipboard["text"] == "user-secret-clipboard"


def test_send_whatsapp_desktop_messages_fails_honestly_on_contact_not_found() -> None:
    """Never pastes or presses Enter when opened chat does not match requested recipient."""
    from sushi.body.whatsapp_desktop import send_whatsapp_desktop_messages

    hotkeys: list[str] = []
    pasted: list[str] = []
    snap = _FakeSnap(
        controls=[
            _FakeCtrl(1, "Edit", "Search or start new chat", (10, 80, 300, 120), "SearchBox"),
            _FakeCtrl(2, "Text", "Completely Different Person", (350, 40, 700, 80), "ChatHeader"),
            _FakeCtrl(3, "Edit", "Type a message", (350, 620, 900, 680), "Composer"),
        ]
    )

    res = send_whatsapp_desktop_messages(
        ["NonExistentXYZ"],
        "Do not send this!",
        dry_run_draft=False,
        confirm_fn=lambda _r, _m: True,
        resolve_app_fn=lambda alias: "shell:AppsFolder\\WhatsAppDesktop!App",
        launch_fn=lambda alias: "Launched whatsapp",
        focus_fn=lambda title: "WhatsApp",
        find_window_fn=lambda title: (101, "WhatsApp"),
        uia_snapshot_fn=lambda hwnd: snap,
        hotkey_fn=lambda keys: hotkeys.append(keys) or keys,
        click_fn=lambda x, y: "clicked",
        read_clip_fn=lambda: "",
        write_clip_fn=lambda t: pasted.append(t),
        sleep_fn=lambda s: None,
    )

    assert res["ok"] is False
    assert res["failed_count"] == 1
    assert res["results"][0]["status"] == "failed"
    assert res["results"][0]["error_code"] == "CONTACT_NOT_FOUND"
    assert "Do not send this!" not in pasted
    assert pasted == ["NonExistentXYZ", ""]
    assert hotkeys == [
        "ctrl+a",
        "backspace",
        "ctrl+v",
        "enter",
        "down",
        "enter",
    ]


def test_send_whatsapp_desktop_messages_sends_after_confirm_and_verifies_clear() -> None:
    """Presses Enter after approval, waits, and checks composer cleared."""
    from sushi.body.whatsapp_desktop import send_whatsapp_desktop_messages

    hotkeys: list[str] = []
    confirmed: list[tuple[str, str]] = []
    state = {"sent": False}

    def _snap(_hwnd: int) -> _FakeSnap:
        composer_val = "" if state["sent"] else "Hi Alice!"
        return _FakeSnap(
            controls=[
                _FakeCtrl(1, "Edit", "Search or start new chat", (10, 80, 300, 120), "SearchBox"),
                _FakeCtrl(2, "ListItem", "Alice", (10, 140, 300, 200), "ChatItem"),
                _FakeCtrl(3, "Text", "Alice", (350, 40, 700, 80), "ChatHeader"),
                _FakeCtrl(
                    4, "Edit", "Type a message", (350, 620, 900, 680), "Composer", composer_val
                ),
            ]
        )

    def _hotkey(keys: str) -> str:
        hotkeys.append(keys)
        if keys == "enter":
            state["sent"] = True
        return keys

    res = send_whatsapp_desktop_messages(
        ["Alice"],
        "Hi Alice!",
        dry_run_draft=False,
        confirm_fn=lambda r, m: confirmed.append((r, m)) or True,
        resolve_app_fn=lambda alias: "shell:AppsFolder\\WhatsAppDesktop!App",
        launch_fn=lambda alias: "Launched whatsapp",
        focus_fn=lambda title: "WhatsApp",
        find_window_fn=lambda title: (101, "WhatsApp"),
        uia_snapshot_fn=_snap,
        hotkey_fn=_hotkey,
        click_fn=lambda x, y: "clicked",
        read_clip_fn=lambda: "orig",
        write_clip_fn=lambda t: None,
        sleep_fn=lambda s: None,
    )

    assert res["ok"] is True
    assert res["sent_count"] == 1
    assert confirmed == [("Alice", "Hi Alice!")]
    assert "enter" in hotkeys
    assert res["results"][0]["composer_cleared"] is True


def test_send_whatsapp_desktop_messages_unavailable_never_opens_web() -> None:
    """Fails honestly with WHATSAPP_DESKTOP_UNAVAILABLE when app is missing."""
    from sushi.body.whatsapp_desktop import send_whatsapp_desktop_messages

    res = send_whatsapp_desktop_messages(
        ["Alice"],
        "Hello",
        resolve_app_fn=lambda alias: None,
        find_window_fn=lambda title: None,
        launch_fn=lambda alias: (_ for _ in ()).throw(AssertionError("Should not launch")),
        sleep_fn=lambda s: None,
    )

    assert res["ok"] is False
    assert res["error_code"] == "WHATSAPP_DESKTOP_UNAVAILABLE"


def test_send_whatsapp_desktop_matches_real_webview2_header_and_group_composer() -> None:
    """Matches compact header 'UP KATTAA' and unnamed WebView2 Group message bar."""
    from sushi.body.whatsapp_desktop import send_whatsapp_desktop_messages

    clicks: list[tuple[int, int]] = []
    hotkeys: list[str] = []
    snap = _FakeSnap(
        controls=[
            _FakeCtrl(14, "Edit", "", (133, 114, 397, 135), "_r_r_", "upkatta"),
            _FakeCtrl(
                22, "Button", "Contact info UP KATTAA \U0001f52b", (468, 38, 1134, 103), "_r_7i_"
            ),
            _FakeCtrl(23, "Text", "UP KATTAA ", (539, 60, 629, 80), ""),
            _FakeCtrl(28, "Group", "", (480, 704, 1354, 756), ""),
        ]
    )

    res = send_whatsapp_desktop_messages(
        ["upkatta"],
        "Hello from native UIA",
        dry_run_draft=True,
        resolve_app_fn=lambda alias: "shell:AppsFolder\\WhatsAppDesktop!App",
        launch_fn=lambda alias: "Launched whatsapp",
        focus_fn=lambda title: "WhatsApp",
        find_window_fn=lambda title: (1246124, "WhatsApp"),
        uia_snapshot_fn=lambda hwnd: snap,
        hotkey_fn=lambda keys: hotkeys.append(keys) or keys,
        click_fn=lambda x, y: clicks.append((x, y)) or "clicked",
        read_clip_fn=lambda: "orig",
        write_clip_fn=lambda t: None,
        sleep_fn=lambda s: None,
    )

    assert res["ok"] is True
    assert res["drafted_count"] == 1
    assert "UP KATTAA" in res["results"][0]["verified_chat"]
    assert hotkeys == ["ctrl+a", "backspace", "ctrl+v", "enter", "ctrl+v"]
    # Last click targeted the right-pane bottom Group composer bar (not search box)
    assert clicks[-1][0] > 480 and clicks[-1][1] >= 704


@pytest.mark.asyncio
async def test_dispatcher_whatsapp_desktop_send_drafts_then_red_gates(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Dispatcher drafts in WhatsApp Desktop FIRST, then pauses on Red-tier gate before Enter."""
    import asyncio

    from sushi.body.cua_mcp import CuaMcpBridge

    mem = MemoryStore(data_dir=tmp_path / "wa_disp_data")
    try:
        gate = SafetyGate(mem)
        cfg = SushiConfig(data_dir=tmp_path)
        calls: list[dict[str, Any]] = []

        def _fake_send(
            recipients: list[str],
            message: str,
            *,
            dry_run_draft: bool = False,
            confirm_fn: Any = None,
            **_kw: Any,
        ) -> dict[str, Any]:
            calls.append(
                {"recipients": list(recipients), "message": message, "dry_run_draft": dry_run_draft}
            )
            if dry_run_draft:
                return {
                    "ok": True,
                    "app": "whatsapp_desktop",
                    "dry_run_draft": True,
                    "results": [
                        {
                            "status": "drafted",
                            "recipient": recipients[0],
                            "verified_chat": recipients[0],
                        }
                    ],
                    "sent_count": 0,
                    "drafted_count": 1,
                    "denied_count": 0,
                    "failed_count": 0,
                }
            return {
                "ok": True,
                "app": "whatsapp_desktop",
                "dry_run_draft": False,
                "results": [
                    {
                        "status": "sent",
                        "recipient": recipients[0],
                        "verified_chat": recipients[0],
                        "composer_cleared": True,
                    }
                ],
                "sent_count": 1,
                "drafted_count": 0,
                "denied_count": 0,
                "failed_count": 0,
            }

        monkeypatch.setattr(
            "sushi.body.whatsapp_desktop.send_whatsapp_desktop_messages", _fake_send
        )
        monkeypatch.setattr(
            "sushi.body.whatsapp_desktop.press_enter_in_whatsapp_composer",
            lambda recipient, **_kw: {
                "status": "sent",
                "recipient": recipient,
                "verified_chat": recipient,
                "composer_cleared": True,
            },
        )

        dispatcher = DesktopToolDispatcher(
            safety_gate=gate,
            handlers=OSHandlers(),
            cua_bridge=CuaMcpBridge(config=cfg, safety_gate=gate),
            config=cfg,
        )
        task = asyncio.create_task(
            dispatcher.execute(
                "whatsapp_desktop_send",
                {"recipients": ["upkatta"], "message": "Draft test msg", "dry_run_draft": False},
                session_id="test-wa",
            )
        )
        req_id = await gate.wait_for_pending_request_id(task)
        assert req_id is not None
        # Draft happened BEFORE Red-tier gate paused!
        assert len(calls) == 1
        assert calls[0]["dry_run_draft"] is True
        pending = mem.list_pending_approvals()
        assert pending
        assert "upkatta" in pending[0].summary
        assert "Draft test msg" in pending[0].summary

        # Safe deny -> never sends!
        gate.resolve_approval(req_id, decision="deny")
        from sushi.safety.gate import ApprovalDeniedError

        with pytest.raises(ApprovalDeniedError):
            await task
        assert len(calls) == 1
    finally:
        mem.close()
