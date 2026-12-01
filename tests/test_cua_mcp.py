"""TDD tests for Slice 4: Unified Cua Driver + Windows-MCP Adapter (`cua_mcp.py`)."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from sushi.body.safety import (
    ApprovalDeniedError,
    ApprovalTimeoutError,
    SafetyGate,
    SafetyTier,
)
from sushi.core.config import SushiConfig
from sushi.core.memory import MemoryStore


def _make_memory(tmp_path: Path) -> MemoryStore:
    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("# SOUL\nTest", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("# USER\nOwner", encoding="utf-8")
    return MemoryStore(
        data_dir=data_dir,
        config_dir=cfg_dir,
        root_dir=tmp_path,
        now_fn=lambda: datetime(2026, 12, 1, 12, 0, tzinfo=UTC),
    )


class _FakeMcpSession:
    """In-memory mock MCP session recording tool calls and closed state."""

    def __init__(self, driver_name: str, *, fail_tools: set[str] | None = None) -> None:
        self.driver_name = driver_name
        self.fail_tools = fail_tools or set()
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.closed = False

    async def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        args = dict(arguments or {})
        self.calls.append((name, args))
        if name in self.fail_tools:
            raise RuntimeError(f"{self.driver_name} could not resolve tool {name}")
        return {"driver": self.driver_name, "tool": name, "args": args, "ok": True}

    async def close(self) -> None:
        self.closed = True


async def test_cua_mcp_lazy_spawn_fallback_and_idle_reap(tmp_path: Path) -> None:
    """Bridge stays 0 MiB idle before first call, falls back to cua-driver, and reaps on TTL."""
    from sushi.body.cua_mcp import CuaMcpBridge, UiaAction

    mem = _make_memory(tmp_path)
    try:
        gate = SafetyGate(mem)
        cfg = SushiConfig(
            data_dir=tmp_path / "data",
            config_dir=tmp_path / "config",
            bridge_idle_ttl_s=60,
        )
        now_box = [1000.0]
        spawned: list[tuple[str, _FakeMcpSession]] = []

        async def _session_factory(driver: str, _cmd: str) -> _FakeMcpSession:
            # windows-mcp fails on unlabeled click so cua-driver fallback activates
            fail = {"click"} if driver == "windows-mcp" else set()
            sess = _FakeMcpSession(driver, fail_tools=fail)
            spawned.append((driver, sess))
            return sess

        bridge = CuaMcpBridge(
            config=cfg,
            safety_gate=gate,
            which_fn=lambda name: f"C:\\mock\\{name}.exe",
            enum_windows_fn=lambda: [(101, "Notepad")],
            session_factory=_session_factory,
            clock=lambda: now_box[0],
            amber_countdown_s=0.0,
        )

        # Idle before any Tier 2 action: zero spawned sessions
        assert bridge.active_drivers == ()
        assert spawned == []

        # Green action spawns primary windows-mcp lazily
        res_state = await bridge.execute(UiaAction(tool_name="get_desktop_state"))
        assert res_state.ok is True
        assert res_state.safety_tier == SafetyTier.GREEN
        assert res_state.output["driver"] == "windows-mcp"
        assert bridge.active_drivers == ("windows-mcp",)

        # windows-mcp failure on unlabeled click falls back cleanly to cua-driver
        res_click = await bridge.execute(
            UiaAction(tool_name="click", args={"x": 200, "y": 300, "label": "Canvas"})
        )
        assert res_click.ok is True
        assert res_click.safety_tier == SafetyTier.YELLOW
        assert res_click.output["driver"] == "cua-driver"
        assert set(bridge.active_drivers) == {"windows-mcp", "cua-driver"}

        # Before 60s TTL expires, idle reap keeps sessions alive
        now_box[0] = 1059.0
        assert await bridge.reap_idle() == 0
        assert len(bridge.active_drivers) == 2

        # At >= 60s idle TTL, reap_idle terminates both sessions cleanly
        now_box[0] = 1061.0
        reaped = await bridge.reap_idle()
        assert reaped == 2
        assert bridge.active_drivers == ()
        assert all(sess.closed for _, sess in spawned)

        # Watchdog force-reap also reaps immediately even before TTL
        await bridge.execute(UiaAction(tool_name="get_desktop_state"))
        assert len(bridge.active_drivers) == 1
        assert await bridge.reap_idle(force=True) == 1
        assert bridge.active_drivers == ()
    finally:
        mem.close()


async def test_cua_mcp_safety_gate_amber_abort_and_red_fail_closed(tmp_path: Path) -> None:
    """Every Tier 2 action routes through SafetyGate: Amber countdown & Red fail-closed."""
    from sushi.body.cua_mcp import CuaMcpBridge, UiaAction

    mem = _make_memory(tmp_path)
    try:
        cards: list[dict[str, Any]] = []
        toasts: list[tuple[str, SafetyTier]] = []

        async def _on_card(payload: dict[str, Any]) -> None:
            cards.append(payload)

        gate = SafetyGate(
            mem,
            on_approval_request=_on_card,
            on_toast=lambda msg, tier: toasts.append((msg, tier)),
        )
        cfg = SushiConfig(data_dir=tmp_path / "data", config_dir=tmp_path / "config")
        sessions: list[_FakeMcpSession] = []

        async def _session_factory(driver: str, _cmd: str) -> _FakeMcpSession:
            sess = _FakeMcpSession(driver)
            sessions.append(sess)
            return sess

        bridge = CuaMcpBridge(
            config=cfg,
            safety_gate=gate,
            which_fn=lambda name: f"C:\\mock\\{name}.exe",
            enum_windows_fn=lambda: [(101, "Notepad")],
            session_factory=_session_factory,
            amber_countdown_s=0.05,
        )

        # Amber/Yellow action can be aborted during countdown before spawning bridge
        abort_ev = asyncio.Event()
        abort_ev.set()
        with pytest.raises(ApprovalDeniedError):
            await bridge.execute(
                UiaAction(tool_name="type", args={"text": "hello", "target": "Note"}),
                abort_event=abort_ev,
            )
        assert sessions == []

        # Non-aborted Yellow action logs to audit_log and executes
        res_type = await bridge.type_text("hello", target="Note")
        assert res_type.ok is True
        assert res_type.safety_tier == SafetyTier.YELLOW
        audit_rows = mem._conn.execute(
            "SELECT event_type, payload_json FROM audit_log WHERE event_type = 'yellow_action'"
        ).fetchall()
        assert len(audit_rows) == 2
        assert "type" in audit_rows[-1]["payload_json"]

        res_scroll = await bridge.scroll(direction="down", amount=2)
        assert res_scroll.ok is True
        res_hotkey = await bridge.hotkey("ctrl+c")
        assert res_hotkey.ok is True

        # Destructive button label escalates to Red and approves cleanly
        task_red = asyncio.create_task(
            bridge.execute(
                UiaAction(tool_name="click", args={"label": "Submit Payment"}),
                ttl_seconds=1.0,
            )
        )
        await asyncio.sleep(0.03)
        assert len(cards) == 1
        mem.resolve_approval(cards[0]["request_id"], decision="approve")
        res_red = await task_red
        assert res_red.ok is True
        assert res_red.safety_tier == SafetyTier.RED

        # Red timeout fails closed without executing MCP call
        calls_before = sum(len(s.calls) for s in sessions)
        with pytest.raises(ApprovalTimeoutError):
            await bridge.execute(
                UiaAction(tool_name="click", args={"label": "Delete Account"}),
                ttl_seconds=0.03,
            )
        assert sum(len(s.calls) for s in sessions) == calls_before
        assert gate.pending_event_count == 0
    finally:
        gate.close()
        mem.close()


async def test_cua_mcp_missing_binary_and_session0_raise_bridge_unavailable(
    tmp_path: Path,
) -> None:
    """Missing bridge executables or Session 0 empty window list raise BridgeUnavailableError."""
    from sushi.body.cua_mcp import BridgeUnavailableError, CuaMcpBridge, UiaAction

    mem = _make_memory(tmp_path)
    try:
        gate = SafetyGate(mem)
        cfg = SushiConfig(data_dir=tmp_path / "data", config_dir=tmp_path / "config")

        # Session 0 / non-interactive desktop (empty visible window list)
        bridge_s0 = CuaMcpBridge(
            config=cfg,
            safety_gate=gate,
            which_fn=lambda name: f"C:\\mock\\{name}.exe",
            enum_windows_fn=lambda: [],
            amber_countdown_s=0.0,
        )
        with pytest.raises(BridgeUnavailableError) as exc_s0:
            await bridge_s0.execute(UiaAction(tool_name="get_desktop_state"))
        assert exc_s0.value.error_code == "BRIDGE_UNAVAILABLE"
        assert "session" in exc_s0.value.message.lower()

        # Missing both windows-mcp and cua-driver binaries
        bridge_missing = CuaMcpBridge(
            config=cfg,
            safety_gate=gate,
            which_fn=lambda _name: None,
            enum_windows_fn=lambda: [(101, "Explorer")],
            amber_countdown_s=0.0,
        )
        with pytest.raises(BridgeUnavailableError) as exc_bin:
            await bridge_missing.execute(UiaAction(tool_name="get_desktop_state"))
        assert exc_bin.value.error_code == "BRIDGE_UNAVAILABLE"
        assert "windows-mcp" in exc_bin.value.message
    finally:
        mem.close()


async def test_cua_mcp_stdio_session_and_convenience_methods(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """_StdioMcpSession, prefer_driver, click(), get_desktop_state(), and reap_idle() work."""
    from contextlib import asynccontextmanager
    from types import SimpleNamespace

    import sushi.body.cua_mcp as cua_mod

    @asynccontextmanager
    async def _fake_stdio_client(_params: Any) -> Any:
        yield ("read", "write")

    class _FakeClientSession:
        def __init__(self, _r: Any, _w: Any) -> None:
            self.initialized = False

        async def __aenter__(self) -> _FakeClientSession:
            return self

        async def __aexit__(self, *_a: Any) -> None:
            return None

        async def initialize(self) -> None:
            self.initialized = True

        async def call_tool(self, name: str, _args: dict[str, Any]) -> Any:
            if name == "err_tool":
                return SimpleNamespace(isError=True, content=[SimpleNamespace(text="bad")])
            return SimpleNamespace(isError=False, content=[SimpleNamespace(text="ok")])

    monkeypatch.setattr(cua_mod, "stdio_client", _fake_stdio_client)
    monkeypatch.setattr(cua_mod, "ClientSession", _FakeClientSession)

    sess = cua_mod._StdioMcpSession("windows-mcp")
    with pytest.raises(cua_mod.BridgeUnavailableError):
        await sess.call_tool("click")
    await sess.connect()
    out = await sess.call_tool("get_desktop_state", {})
    assert out["content"] == ["ok"]
    with pytest.raises(RuntimeError, match="returned error"):
        await sess.call_tool("err_tool", {})
    await sess.close()

    mem = _make_memory(tmp_path)
    try:
        gate = SafetyGate(mem)
        cfg = SushiConfig(data_dir=tmp_path / "data", config_dir=tmp_path / "config")
        bridge = cua_mod.CuaMcpBridge(
            config=cfg,
            safety_gate=gate,
            which_fn=lambda name: f"C:\\mock\\{name}.exe",
            enum_windows_fn=lambda: [(1, "Notepad")],
            session_factory=lambda driver, _cmd: asyncio.sleep(0, result=_FakeMcpSession(driver)),
            amber_countdown_s=0.0,
        )
        res_state = await bridge.get_desktop_state()
        assert res_state.ok is True
        res_click = await bridge.click(label="Save Draft", x=10, y=20)
        assert res_click.ok is True
        res_pref = await bridge.execute(
            cua_mod.UiaAction(tool_name="click", args={"x": 5, "y": 5}, prefer_driver="cua-driver")
        )
        assert res_pref.output["driver"] == "cua-driver"
        assert await cua_mod.reap_idle(bridge, force=True) == 2
    finally:
        mem.close()
