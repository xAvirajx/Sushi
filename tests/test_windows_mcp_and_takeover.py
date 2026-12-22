"""Red-first TDD tests for Slice 2: Windows-MCP, Cua probe, ConsentOverlay & USER_CONTROL."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from sushi.body.safety import SafetyError, SafetyGate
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
        now_fn=lambda: datetime(2026, 12, 3, 12, 0, tzinfo=UTC),
    )


class _FakeMcpSession:
    def __init__(
        self,
        driver: str,
        *,
        fail_tools: set[str] | None = None,
        pid: int | None = None,
    ) -> None:
        self.driver = driver
        self.fail_tools = fail_tools or set()
        self.pid = pid
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.closed = False

    async def call_tool(
        self, name: str, arguments: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        args = dict(arguments or {})
        self.calls.append((name, args))
        if name in self.fail_tools:
            raise RuntimeError(f"{self.driver} failed tool {name}")
        return {"driver": self.driver, "tool": name, "args": args, "ok": True}

    async def close(self) -> None:
        self.closed = True


async def test_windows_mcp_adapter_excluded_tools_lazy_spawn_reap_and_kill_tree(
    tmp_path: Path,
) -> None:
    """WindowsMcpAdapter excludes PowerShell/Registry, stays lazy, and reaps with kill_proc_tree."""
    from sushi.body.windows_mcp import (
        EXCLUDED_WINDOWS_MCP_TOOLS,
        WindowsMcpAdapter,
        build_windows_mcp_server_params,
    )

    params = build_windows_mcp_server_params("C:\\bin\\windows-mcp.exe")
    assert params.command == "C:\\bin\\windows-mcp.exe"
    assert params.args == [
        "serve",
        "--transport",
        "stdio",
        "--exclude-tools",
        "PowerShell,Registry",
    ]
    assert EXCLUDED_WINDOWS_MCP_TOOLS == ("PowerShell", "Registry")
    assert "GEMINI_API_KEY" not in (params.env or {})

    cfg = SushiConfig(
        data_dir=tmp_path / "data",
        config_dir=tmp_path / "config",
        bridge_idle_ttl_s=60,
    )
    now_box = [100.0]
    spawned: list[_FakeMcpSession] = []
    killed_pids: list[int] = []

    async def _factory(command: str, args: list[str]) -> _FakeMcpSession:
        assert args == ["serve", "--transport", "stdio", "--exclude-tools", "PowerShell,Registry"]
        sess = _FakeMcpSession(command, pid=43210)
        spawned.append(sess)
        return sess

    adapter = WindowsMcpAdapter(
        config=cfg,
        which_fn=lambda _n: "C:\\bin\\windows-mcp.exe",
        session_factory=_factory,
        kill_proc_tree_fn=lambda pid: killed_pids.append(pid) or True,
        clock=lambda: now_box[0],
    )

    # Zero idle overhead before first call
    assert adapter.is_active is False
    assert spawned == []

    # Excluded shell/registry tools are hard-blocked before spawning
    for blocked_tool in ("PowerShell", "Registry", "powershell", "registry", "run_shell"):
        with pytest.raises(SafetyError) as exc_info:
            await adapter.call_tool(blocked_tool, {"command": "whoami"})
        assert exc_info.value.error_code == "PROTECTED_TOOL_BLOCKED"
    assert adapter.is_active is False

    # Valid UIA tool spawns lazily inside owner task and succeeds
    res = await asyncio.create_task(adapter.call_tool("get_desktop_state", {}))
    assert res["ok"] is True
    assert adapter.is_active is True

    # Cross-task reap before TTL keeps session alive
    now_box[0] = 150.0
    assert await asyncio.create_task(adapter.reap_idle()) == 0
    assert adapter.is_active is True

    # Reap after TTL closes session cleanly and tears down child process tree
    now_box[0] = 165.0
    reaped = await asyncio.create_task(adapter.reap_idle())
    assert reaped == 1
    assert adapter.is_active is False
    assert spawned[0].closed is True
    assert killed_pids == [43210]


async def test_cua_cursor_probe_detects_silent_noop_and_falls_back_to_win32_sendinput(
    tmp_path: Path,
) -> None:
    """Cua cursor probe detects trycua/cua#8031 silent no-op, sets telemetry, and falls back."""
    from sushi.body.cua_mcp import CuaCursorProbeResult, CuaMcpBridge, UiaAction

    mem = _make_memory(tmp_path)
    try:
        gate = SafetyGate(mem)
        cfg = SushiConfig(data_dir=tmp_path / "data", config_dir=tmp_path / "config")
        win_sess = _FakeMcpSession("windows-mcp", fail_tools={"click", "hotkey"})
        cua_sess = _FakeMcpSession("cua-driver")

        async def _factory(driver: str, _cmd: str) -> _FakeMcpSession:
            return win_sess if driver == "windows-mcp" else cua_sess

        win32_clicks: list[tuple[int, int]] = []

        # Cursor position NEVER moves during Cua nudge -> silent no-op (cua#8031)
        bridge = CuaMcpBridge(
            config=cfg,
            safety_gate=gate,
            which_fn=lambda name: f"C:\\mock\\{name}.exe",
            enum_windows_fn=lambda: [(101, "Notepad")],
            force_foreground_fn=lambda _h: True,
            session_factory=_factory,
            cursor_pos_fn=lambda: (500, 500),
            win32_mouse_click_fn=lambda x, y: (
                win32_clicks.append((x, y)) or f"Clicked ({x}, {y})"
            ),
            win32_keyboard_fallback=True,
            auto_probe_cua=True,
            amber_countdown_s=0.0,
        )

        res = await bridge.execute(
            UiaAction(
                tool_name="click",
                args={"x": 320, "y": 240, "label": "Canvas", "process_name": "notepad.exe"},
            )
        )
        assert res.ok is True
        assert bridge.cua_degraded is True
        assert isinstance(bridge.cua_cursor_status, CuaCursorProbeResult)
        assert bridge.cua_cursor_status.active is False
        assert bridge.cua_cursor_status.degraded is True
        assert "8031" in bridge.cua_cursor_status.reason
        assert res.output["driver"] == "win32-sendinput"
        assert win32_clicks == [(320, 240)]

        # Also test healthy cursor probe when GetCursorPos actually moves
        pos_box = [(500, 500)]

        class _HealthyCuaSession(_FakeMcpSession):
            async def call_tool(
                self, name: str, arguments: dict[str, Any] | None = None
            ) -> dict[str, Any]:
                if name == "move_cursor" and arguments:
                    dx = int(arguments.get("dx", 0))
                    dy = int(arguments.get("dy", 0))
                    pos_box[0] = (pos_box[0][0] + dx, pos_box[0][1] + dy)
                return await super().call_tool(name, arguments)

        healthy_cua = _HealthyCuaSession("cua-driver")
        bridge_ok = CuaMcpBridge(
            config=cfg,
            safety_gate=gate,
            which_fn=lambda name: f"C:\\mock\\{name}.exe",
            enum_windows_fn=lambda: [(101, "Notepad")],
            force_foreground_fn=lambda _h: True,
            session_factory=lambda driver, _c: asyncio.sleep(
                0,
                result=(
                    _FakeMcpSession("windows-mcp", fail_tools={"click"})
                    if driver == "windows-mcp"
                    else healthy_cua
                ),
            ),
            cursor_pos_fn=lambda: pos_box[0],
            win32_keyboard_fallback=True,
            auto_probe_cua=True,
            amber_countdown_s=0.0,
        )
        res_ok = await bridge_ok.click(x=111, y=222, label="Canvas", window_title="Notepad")
        assert res_ok.ok is True
        assert bridge_ok.cua_degraded is False
        assert bridge_ok.cua_cursor_status is not None
        assert bridge_ok.cua_cursor_status.active is True
        assert res_ok.output["driver"] == "cua-driver"
    finally:
        gate.close()
        mem.close()


def test_consent_overlay_layered_flags_headless_and_zero_leak_cleanup() -> None:
    """ConsentOverlay sets WS_EX_LAYERED|TRANSPARENT|TOPMOST|TOOLWINDOW and cleans up in finally."""
    from sushi.body.consent_overlay import (
        AMBER_EX_STYLE,
        WS_EX_LAYERED,
        WS_EX_TOOLWINDOW,
        WS_EX_TOPMOST,
        WS_EX_TRANSPARENT,
        ConsentOverlay,
    )

    assert AMBER_EX_STYLE == (
        WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST | WS_EX_TOOLWINDOW
    )

    events: list[tuple[str, Any]] = []
    live_handles: set[int] = set()

    class _FakeOverlayBackend:
        def create_overlay_window(
            self,
            *,
            label: str,
            countdown_s: float,
            ex_style: int,
            border_px: int,
            color_rgb: tuple[int, int, int],
        ) -> int:
            hwnd = 9001
            live_handles.add(hwnd)
            events.append(("create", (label, countdown_s, ex_style, border_px, color_rgb)))
            return hwnd

        def pump_until_closed(
            self, hwnd: int, stop_event: Any, countdown_s: float
        ) -> None:
            events.append(("pump_start", hwnd))
            stop_event.wait(timeout=max(0.05, countdown_s))
            events.append(("pump_end", hwnd))

        def destroy_overlay_window(self, hwnd: int) -> None:
            live_handles.discard(hwnd)
            events.append(("destroy", hwnd))

    overlay = ConsentOverlay(backend=_FakeOverlayBackend())
    assert overlay.is_active is False
    overlay.show("Click Save", 0.5)
    assert overlay.is_active is True
    overlay.close()
    assert overlay.is_active is False
    assert live_handles == set()
    # Idempotent double-close never crashes or leaks
    overlay.close()

    create_ev = next(e for e in events if e[0] == "create")
    assert create_ev[1][2] == AMBER_EX_STYLE
    assert any(e[0] == "destroy" and e[1] == 9001 for e in events)

    # Headless CI mode never opens blocking GUI windows
    headless = ConsentOverlay(headless=True)
    headless.show("Headless Amber", 0.1)
    assert headless.is_active is True
    headless.close()
    assert headless.is_active is False


async def test_user_control_monitor_mouse_divergence_escape_sticky_bit_and_safety_integration(
    tmp_path: Path,
) -> None:
    """UserControlMonitor trips on cursor > deadzone or active Esc, cancelling Amber countdown."""
    from sushi.body.consent_overlay import ConsentOverlay
    from sushi.body.cua_mcp import CuaMcpBridge, UiaAction
    from sushi.body.user_control import (
        UserControlEvent,
        UserControlInterruptError,
        UserControlMonitor,
    )

    mem = _make_memory(tmp_path)
    try:
        takeovers: list[UserControlEvent] = []
        cursor_box = [(500, 500)]
        input_ms_box = [1000]
        esc_state_box = [0x0001]  # sticky historical bit ONLY (must NOT trip!)

        monitor = UserControlMonitor(
            poll_interval_s=0.01,
            cursor_deadzone_px=15.0,
            get_cursor_pos_fn=lambda: cursor_box[0],
            get_last_input_ms_fn=lambda: input_ms_box[0],
            get_async_key_state_fn=lambda _vk: esc_state_box[0],
            memory=mem,
            on_takeover=lambda ev: takeovers.append(ev),
        )
        gate = SafetyGate(mem)
        overlay = ConsentOverlay(headless=True)
        cfg = SushiConfig(data_dir=tmp_path / "data", config_dir=tmp_path / "config")
        sess = _FakeMcpSession("windows-mcp")

        bridge = CuaMcpBridge(
            config=cfg,
            safety_gate=gate,
            which_fn=lambda name: f"C:\\mock\\{name}.exe",
            enum_windows_fn=lambda: [(101, "Notepad")],
            force_foreground_fn=lambda _h: True,
            session_factory=lambda _d, _c: asyncio.sleep(0, result=sess),
            amber_countdown_s=0.4,
            consent_overlay=overlay,
            user_control_monitor=monitor,
        )

        # 1. Small cursor jitter (<= 15 px) + sticky 0x0001 Esc bit MUST NOT trip takeover
        cursor_box[0] = (508, 506)  # ~10 px <= 15 px
        res_ok = await bridge.click(label="OK", x=10, y=20, window_title="Notepad")
        assert res_ok.ok is True
        assert takeovers == []
        assert overlay.is_active is False
        assert monitor.is_monitoring is False

        # 2. Physical cursor movement beyond deadzone (> 15 px) trips USER_CONTROL during countdown
        async def _nudge_mouse() -> None:
            await asyncio.sleep(0.03)
            cursor_box[0] = (560, 500)  # 60 px > 15 px

        calls_before = len(sess.calls)
        mover = asyncio.create_task(_nudge_mouse())
        with pytest.raises(UserControlInterruptError) as exc_mouse:
            await bridge.execute(
                UiaAction(
                    tool_name="click",
                    args={"label": "Save", "x": 10, "y": 20, "process_name": "notepad.exe"},
                )
            )
        await mover
        assert exc_mouse.value.error_code == "USER_CONTROL_TAKEN"
        assert len(sess.calls) == calls_before  # GUI click never executed
        assert overlay.is_active is False
        assert monitor.is_monitoring is False
        assert gate.user_control_active is True
        assert takeovers[-1].reason == "cursor_divergence"
        assert takeovers[-1].delta_px > 15.0

        # 3. Active VK_ESCAPE (0x8000 bit) immediately cancels Amber countdown & logs audit
        cursor_box[0] = (560, 500)
        gate.clear_user_control()

        async def _press_esc() -> None:
            await asyncio.sleep(0.03)
            esc_state_box[0] = 0x8000

        presser = asyncio.create_task(_press_esc())
        with pytest.raises(UserControlInterruptError) as exc_esc:
            await bridge.execute(
                UiaAction(tool_name="type", args={"text": "abc", "target": "Editor"})
            )
        await presser
        assert exc_esc.value.error_code == "USER_CONTROL_TAKEN"
        assert takeovers[-1].reason == "escape_key"
        assert overlay.is_active is False
        assert monitor.is_monitoring is False

        rows = mem._conn.execute(
            "SELECT event_type, payload_json FROM audit_log "
            "WHERE event_type = 'USER_CONTROL_TAKEOVER'"
        ).fetchall()
        assert len(rows) == 2
    finally:
        gate.close()
        mem.close()


async def test_user_control_keyboard_activity_and_fast_path_latency_preserved(
    tmp_path: Path,
) -> None:
    """GetLastInputInfo keyboard activity trips USER_CONTROL while Tier-0 fast-path stays <50ms."""
    from sushi.body.fast_path import FastPathRouter
    from sushi.body.user_control import UserControlInterruptError, UserControlMonitor

    mem = _make_memory(tmp_path)
    try:
        gate = SafetyGate(mem)
        fp = FastPathRouter(safety_gate=gate)
        res_fp = await fp.handle("what is 12 + 30")
        assert res_fp.matched is True
        assert res_fp.latency_ms < 50.0

        input_ms = [5000]
        monitor = UserControlMonitor(
            poll_interval_s=0.01,
            get_cursor_pos_fn=lambda: (100, 100),
            get_last_input_ms_fn=lambda: input_ms[0],
            get_async_key_state_fn=lambda _vk: 0,
            memory=mem,
        )

        async def _type_key() -> None:
            await asyncio.sleep(0.025)
            input_ms[0] = 5050

        typer = asyncio.create_task(_type_key())
        with pytest.raises(UserControlInterruptError):
            from sushi.body.safety import ExecutionRequest

            await gate.gate_and_execute(
                ExecutionRequest(
                    tool_name="click",
                    tier_level=2,
                    args={"x": 1, "y": 2, "label": "Canvas", "process_name": "notepad.exe"},
                ),
                lambda: "clicked",
                countdown_s=0.4,
                user_control_monitor=monitor,
            )
        await typer
        assert gate.last_user_control_event is not None
        assert gate.last_user_control_event.reason == "keyboard_input"
        assert monitor.is_monitoring is False
    finally:
        gate.close()
        mem.close()
