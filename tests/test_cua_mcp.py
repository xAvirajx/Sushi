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
            UiaAction(
                tool_name="click",
                args={"x": 200, "y": 300, "label": "Canvas", "process_name": "notepad.exe"},
            )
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
        card_event = asyncio.Event()
        toasts: list[tuple[str, SafetyTier]] = []

        async def _on_card(payload: dict[str, Any]) -> None:
            cards.append(payload)
            card_event.set()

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
        await asyncio.wait_for(card_event.wait(), timeout=2.0)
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
            force_foreground_fn=lambda _h: True,
            session_factory=lambda driver, _cmd: asyncio.sleep(0, result=_FakeMcpSession(driver)),
            amber_countdown_s=0.0,
        )
        res_state = await bridge.get_desktop_state()
        assert res_state.ok is True
        res_click = await bridge.click(label="Save Draft", x=10, y=20, window_title="Notepad")
        assert res_click.ok is True
        res_pref = await bridge.execute(
            cua_mod.UiaAction(
                tool_name="click",
                args={"x": 5, "y": 5, "label": "Canvas", "process_name": "notepad.exe"},
                prefer_driver="cua-driver",
            )
        )
        assert res_pref.output["driver"] == "cua-driver"
        assert await cua_mod.reap_idle(bridge, force=True) == 2
    finally:
        mem.close()


async def test_cua_mcp_cross_task_reap_uses_same_owner_task_and_evicts_broken(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """_StdioMcpSession closes in the same owner task when reaped cross-task; errors evict."""
    from contextlib import asynccontextmanager
    from types import SimpleNamespace

    import sushi.body.cua_mcp as cua_mod

    task_affinity_checks: list[tuple[Any, Any]] = []
    closed_count = 0

    @asynccontextmanager
    async def _task_affine_stdio(_params: Any) -> Any:
        enter_task = asyncio.current_task()
        try:
            yield ("read", "write")
        finally:
            nonlocal closed_count
            exit_task = asyncio.current_task()
            task_affinity_checks.append((enter_task, exit_task))
            if enter_task is not exit_task:
                raise RuntimeError(
                    "Attempted to exit cancel scope in a different task than it was entered in"
                )
            closed_count += 1

    class _TaskAffineClientSession:
        def __init__(self, _r: Any, _w: Any) -> None:
            self._enter_task: Any = None

        async def __aenter__(self) -> _TaskAffineClientSession:
            self._enter_task = asyncio.current_task()
            return self

        async def __aexit__(self, *_a: Any) -> None:
            if asyncio.current_task() is not self._enter_task:
                raise RuntimeError("Cross-task ClientSession exit")

        async def initialize(self) -> None:
            return None

        async def call_tool(self, name: str, _args: dict[str, Any]) -> Any:
            return SimpleNamespace(isError=False, content=[SimpleNamespace(text=name)])

    monkeypatch.setattr(cua_mod, "stdio_client", _task_affine_stdio)
    monkeypatch.setattr(cua_mod, "ClientSession", _TaskAffineClientSession)

    mem = _make_memory(tmp_path)
    try:
        gate = SafetyGate(mem)
        cfg = SushiConfig(data_dir=tmp_path / "data", config_dir=tmp_path / "config")
        bridge = cua_mod.CuaMcpBridge(
            config=cfg,
            safety_gate=gate,
            which_fn=lambda name: f"C:\\mock\\{name}.exe",
            enum_windows_fn=lambda: [(1, "Notepad")],
            amber_countdown_s=0.0,
        )
        # Connect inside Task A
        res = await asyncio.create_task(bridge.get_desktop_state())
        assert res.ok is True
        assert bridge.active_drivers == ("windows-mcp",)

        # Reap inside Task B -> MUST NOT raise cross-task CancelScope RuntimeError
        reaped = await asyncio.create_task(bridge.reap_idle(force=True))
        assert reaped == 1
        assert closed_count == 1
        assert task_affinity_checks[0][0] is task_affinity_checks[0][1]

        # Broken transport session on primary driver is evicted + closed before falling back
        class _BrokenTransportSession(_FakeMcpSession):
            async def call_tool(
                self, name: str, arguments: dict[str, Any] | None = None
            ) -> dict[str, Any]:
                raise BrokenPipeError("stdio pipe closed")

        broken_sess = _BrokenTransportSession("windows-mcp")
        fallback_sess = _FakeMcpSession("cua-driver")

        async def _factory(driver: str, _cmd: str) -> _FakeMcpSession:
            return broken_sess if driver == "windows-mcp" else fallback_sess

        bridge2 = cua_mod.CuaMcpBridge(
            config=cfg,
            safety_gate=gate,
            which_fn=lambda name: f"C:\\mock\\{name}.exe",
            enum_windows_fn=lambda: [(1, "Notepad")],
            force_foreground_fn=lambda _h: True,
            session_factory=_factory,
            amber_countdown_s=0.0,
        )
        out = await bridge2.click(x=10, y=20, label="Canvas", window_title="Notepad")
        assert out.output["driver"] == "cua-driver"
        assert broken_sess.closed is True
        assert bridge2.active_drivers == ("cua-driver",)
    finally:
        mem.close()


def test_deferred_tool_discovery_lean_baseline_and_readonly_priority() -> None:
    """Baseline tool set is lean; discover_tools favors read-only tools & high-signal keywords."""
    from sushi.body.cua_mcp import discover_tools, get_baseline_tools

    baseline = get_baseline_tools()
    baseline_names = {t.name for t in baseline}
    assert len(baseline) <= 8
    assert {"dom_snapshot", "get_desktop_state", "discover_tools"}.issubset(baseline_names)
    # Mutating Red/Yellow tools must NOT bloat the baseline prompt schema
    assert "delete_file" not in baseline_names
    assert "run_shell" not in baseline_names
    assert all(t.read_only for t in baseline)

    # Keyword query matching both read-only and mutating file/workspace tools favors read-only first
    file_matches = discover_tools("workspace file")
    assert file_matches
    assert file_matches[0].read_only is True
    assert file_matches[0].safety_tier == SafetyTier.GREEN
    assert any(t.name == "delete_file" for t in file_matches)

    # Explicit read-only filter excludes mutating tools completely
    ro_only = discover_tools("browser", include_mutating=False)
    assert ro_only
    assert all(t.read_only for t in ro_only)
    assert all(t.safety_tier == SafetyTier.GREEN for t in ro_only)

    # High-signal keywords are front-loaded in summary/keywords
    snap_hits = discover_tools("dom snapshot accessibility")
    assert snap_hits[0].name == "dom_snapshot"
    assert snap_hits[0].keywords[0] in {"dom", "snapshot", "accessibility"}


async def test_cua_mcp_forces_foreground_before_gui_actions_and_fails_on_missing_window(
    tmp_path: Path,
) -> None:
    """CuaMcpBridge focuses target window before click/type/hotkey so it never hits wrong app."""
    from sushi.body.cua_mcp import CuaMcpBridge
    from sushi.body.os_primitives import OSPrimitiveError

    mem = _make_memory(tmp_path)
    try:
        gate = SafetyGate(mem)
        cfg = SushiConfig(data_dir=tmp_path / "data", config_dir=tmp_path / "config")
        events: list[str] = []

        class _OrderedSession(_FakeMcpSession):
            async def call_tool(
                self, name: str, arguments: dict[str, Any] | None = None
            ) -> dict[str, Any]:
                events.append(f"mcp:{name}")
                return await super().call_tool(name, arguments)

        sess = _OrderedSession("windows-mcp")

        async def _factory(_driver: str, _cmd: str) -> _FakeMcpSession:
            return sess

        def _fake_activate(hwnd: int) -> bool:
            events.append(f"focus:{hwnd}")
            return True

        bridge = CuaMcpBridge(
            config=cfg,
            safety_gate=gate,
            which_fn=lambda name: f"C:\\mock\\{name}.exe",
            enum_windows_fn=lambda: [(101, "Chrome"), (202, "Spotify Premium")],
            force_foreground_fn=_fake_activate,
            session_factory=_factory,
            amber_countdown_s=0.0,
        )

        res = await bridge.type_text("baby wow", window_title="Spotify")
        assert res.ok is True
        assert events == ["focus:202", "mcp:type"]

        events.clear()
        res_hk = await bridge.hotkey("ctrl+k", window_title="Spotify")
        assert res_hk.ok is True
        assert events == ["focus:202", "mcp:hotkey"]

        # If requested target window is missing, fail BEFORE invoking MCP keystrokes
        with pytest.raises(OSPrimitiveError, match="No visible window"):
            await bridge.hotkey("ctrl+k", window_title="MissingApp")
        assert events == ["focus:202", "mcp:hotkey"]
    finally:
        mem.close()

