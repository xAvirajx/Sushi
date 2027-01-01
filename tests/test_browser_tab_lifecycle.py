"""Unit tests for Component 4.2: browser tab lifecycle tools."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from sushi.body.browser_harness import BrowserHarness
from sushi.body.desktop_tools import (
    ALLOWED_DESKTOP_TOOLS,
    BROWSER_TOOLS,
    DESKTOP_TOOL_DECLARATIONS,
    DESKTOP_TOOL_SCHEMAS,
    OBSERVE_ONLY_TOOLS,
)
from sushi.core.config import SushiConfig
from sushi.core.memory import MemoryStore
from sushi.core.router import ChatMessage, _select_compact_openai_tools
from sushi.safety.gate import ExecutionRequest, SafetyGate, SafetyTier
from sushi.voice.live_session import _live_tool_schemas


class _FakeWs:
    def __init__(self, handler: Any) -> None:
        self._handler = handler
        self._queue: list[str] = []
        self.closed = False

    async def send(self, payload: str) -> None:
        msg = json.loads(payload)
        res = self._handler(msg["method"], msg.get("params") or {})
        self._queue.append(json.dumps({"id": msg["id"], "result": res}))

    async def recv(self) -> str:
        return self._queue.pop(0)

    async def close(self) -> None:
        self.closed = True


def test_browser_tab_tools_registered_everywhere() -> None:
    """browser_close_tab and browser_list_tabs are registered in tools, live voice, and router."""
    assert "browser_close_tab" in ALLOWED_DESKTOP_TOOLS
    assert "browser_list_tabs" in ALLOWED_DESKTOP_TOOLS
    assert "browser_close_tab" in BROWSER_TOOLS
    assert "browser_list_tabs" in BROWSER_TOOLS
    assert "browser_list_tabs" in OBSERVE_ONLY_TOOLS
    assert "browser_close_tab" not in OBSERVE_ONLY_TOOLS

    schema_names = {s["function"]["name"] for s in DESKTOP_TOOL_SCHEMAS}
    assert "browser_close_tab" in schema_names
    assert "browser_list_tabs" in schema_names

    decls = "\n".join(DESKTOP_TOOL_DECLARATIONS)
    assert "browser_cleanup_rule" in decls
    assert "browser_close_tab" in decls

    live_names = {s["name"] for s in _live_tool_schemas()}
    assert "browser_close_tab" in live_names
    assert "browser_list_tabs" in live_names

    for prompt in (
        "search youtube short and close the tab when done",
        "list open chrome tabs and close the last tab",
    ):
        compact = _select_compact_openai_tools(
            [ChatMessage(role="user", content=prompt)],
            DESKTOP_TOOL_SCHEMAS,
        )
        names = {t["function"]["name"] for t in compact}
        assert "browser_close_tab" in names
        assert "browser_list_tabs" in names


def test_safety_gate_tab_tiers(tmp_path: Any) -> None:
    """browser_list_tabs is Green; browser_close_tab is Green for Sushi tab, Yellow otherwise."""
    mem = MemoryStore(data_dir=tmp_path / "tab_gate")
    try:
        gate = SafetyGate(mem)
        assert (
            gate.classify(ExecutionRequest("browser_list_tabs", 1, {}))
            == SafetyTier.GREEN
        )
        assert (
            gate.classify(
                ExecutionRequest("browser_close_tab", 1, {"opened_by_sushi": True})
            )
            == SafetyTier.GREEN
        )
        assert (
            gate.classify(
                ExecutionRequest("browser_close_tab", 1, {"opened_by_sushi": False})
            )
            == SafetyTier.YELLOW
        )
    finally:
        mem.close()


@pytest.mark.asyncio
async def test_browser_harness_tracks_and_closes_only_sushi_opened_tabs(tmp_path: Any) -> None:
    """open_url(new_tab=True) tracks target_id; close_tab never closes user tabs by default."""
    mem = MemoryStore(data_dir=tmp_path / "tabs")
    try:
        gate = SafetyGate(mem)
        cfg = SushiConfig(data_dir=tmp_path)

        tabs_state: list[dict[str, Any]] = [
            {
                "id": "user-tab-1",
                "type": "page",
                "title": "User Docs",
                "url": "https://example.com/user-docs",
                "webSocketDebuggerUrl": "ws://127.0.0.1:9222/devtools/page/user-tab-1",
            }
        ]
        closed_via_cdp: list[str] = []
        closed_via_http: list[str] = []
        use_http_fallback = {"enabled": False}

        def _ws_handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
            if method == "Runtime.evaluate":
                return {
                    "result": {
                        "value": {
                            "state": "complete",
                            "url": "https://www.youtube.com/shorts/abc",
                            "title": "City Sushi Short",
                        }
                    }
                }
            if method == "Target.closeTarget":
                tid = str(params.get("targetId") or "")
                if use_http_fallback["enabled"]:
                    raise RuntimeError("CDP close disabled")
                closed_via_cdp.append(tid)
                tabs_state[:] = [t for t in tabs_state if t["id"] != tid]
                return {"success": True}
            return {}

        def _transport_handler(request: httpx.Request) -> httpx.Response:
            path = request.url.path
            if path == "/json/list":
                return httpx.Response(200, json=list(tabs_state))
            if path == "/json/new":
                new_id = f"sushi-tab-{len(tabs_state)}"
                new_tab = {
                    "id": new_id,
                    "type": "page",
                    "title": "YouTube",
                    "url": "https://www.youtube.com/shorts/abc",
                    "webSocketDebuggerUrl": f"ws://127.0.0.1:9222/devtools/page/{new_id}",
                }
                tabs_state.append(new_tab)
                return httpx.Response(200, json=new_tab)
            if path.startswith("/json/close/"):
                tid = path.rsplit("/", 1)[-1]
                closed_via_http.append(tid)
                tabs_state[:] = [t for t in tabs_state if t["id"] != tid]
                return httpx.Response(200, text="Target is closing")
            return httpx.Response(404)

        transport = httpx.MockTransport(_transport_handler)
        harness = BrowserHarness(
            config=cfg,
            safety_gate=gate,
            http_client_factory=lambda: httpx.AsyncClient(transport=transport),
            ws_factory=lambda _url: _async_ws(_ws_handler),
            amber_countdown_s=0.0,
        )

        # With zero Sushi-opened tabs, default close_tab refuses to close user tab.
        refuse = await harness.close_tab()
        assert refuse.ok is False
        assert refuse.error_code == "NO_SUSHI_TAB_TO_CLOSE"
        assert len(tabs_state) == 1

        opened = await harness.open_url("https://www.youtube.com/shorts/abc", new_tab=True)
        assert opened.ok is True
        sushi_tid = opened.output["target_id"]
        assert sushi_tid == "sushi-tab-1"

        listed = await harness.list_tabs()
        assert listed.ok is True
        by_id = {t["target_id"]: t for t in listed.output}
        assert by_id["user-tab-1"]["opened_by_sushi"] is False
        assert by_id["sushi-tab-1"]["opened_by_sushi"] is True
        # Legacy 'id' field preserved for backwards compatibility
        assert by_id["user-tab-1"]["id"] == "user-tab-1"

        # Close last Sushi-opened tab via CDP
        closed = await harness.close_tab()
        assert closed.ok is True
        assert closed.safety_tier == SafetyTier.GREEN
        assert closed.output["closed_target_id"] == "sushi-tab-1"
        assert closed_via_cdp == ["sushi-tab-1"]
        assert [t["id"] for t in tabs_state] == ["user-tab-1"]

        # Test HTTP /json/close fallback when url_contains targets a pre-existing tab (Yellow)
        use_http_fallback["enabled"] = True
        closed_user = await harness.close_tab(url_contains="user-docs")
        assert closed_user.ok is True
        assert closed_user.safety_tier == SafetyTier.YELLOW
        assert closed_user.output["closed_target_id"] == "user-tab-1"
        assert closed_via_http == ["user-tab-1"]
        assert tabs_state == []
    finally:
        mem.close()


async def _async_ws(handler: Any) -> _FakeWs:
    return _FakeWs(handler)
