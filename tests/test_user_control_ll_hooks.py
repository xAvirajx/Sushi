"""TDD tests for WH_KEYBOARD_LL / WH_MOUSE_LL UserControlMonitor injection filtering."""

from __future__ import annotations

import asyncio
import ctypes
from pathlib import Path
from typing import Any

import pytest

from sushi.body.safety import ExecutionRequest, SafetyGate
from sushi.body.user_control import (
    KBDLLHOOKSTRUCT,
    LLKHF_INJECTED,
    LLKHF_LOWER_IL_INJECTED,
    LLMHF_INJECTED,
    LLMHF_LOWER_IL_INJECTED,
    MSLLHOOKSTRUCT,
    UserControlEvent,
    UserControlInterruptError,
    UserControlMonitor,
)
from sushi.core.memory import MemoryStore


def _make_memory(tmp_path: Path) -> MemoryStore:
    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("# SOUL\nTest", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("# USER\nOwner", encoding="utf-8")
    return MemoryStore(data_dir=data_dir, config_dir=cfg_dir, root_dir=tmp_path)


async def test_ll_hooks_ignore_injected_keyboard_and_mouse_events(tmp_path: Path) -> None:
    """Synthetic LLKHF_INJECTED/LLMHF_INJECTED events must NEVER trip USER_CONTROL_TAKEN."""
    mem = _make_memory(tmp_path)
    try:
        takeovers: list[UserControlEvent] = []
        monitor = UserControlMonitor(
            memory=mem,
            on_takeover=lambda ev: takeovers.append(ev),
            get_cursor_pos_fn=lambda: (100, 100),
            get_last_input_ms_fn=lambda: 1000,
            get_async_key_state_fn=lambda _vk: 0,
            enable_ll_hooks=False,
        )
        ev = monitor.start(task_id="ll-injected-test")
        try:
            monitor.set_expected_cursor(100, 100)

            # Injected Enter, Space, and even injected Esc must be ignored
            monitor.process_ll_keyboard_event(vk_code=0x0D, flags=LLKHF_INJECTED, wparam=0x0100)
            monitor.process_ll_keyboard_event(
                vk_code=0x1B, flags=LLKHF_LOWER_IL_INJECTED, wparam=0x0100
            )
            # Injected mouse move far away must be ignored and update expected cursor
            monitor.process_ll_mouse_event(x=900, y=700, flags=LLMHF_INJECTED, wparam=0x0200)
            monitor.process_ll_mouse_event(
                x=950, y=720, flags=LLMHF_LOWER_IL_INJECTED, wparam=0x0201
            )
            # Reset expected cursor back for isolated poll_once check
            monitor.set_expected_cursor(100, 100)

            await asyncio.sleep(0.01)
            assert monitor.triggered_event is None
            assert ev.is_set() is False
            assert takeovers == []
        finally:
            await monitor.stop()
    finally:
        mem.close()


async def test_ll_hooks_trip_immediately_on_physical_keyboard_escape_and_mouse(
    tmp_path: Path,
) -> None:
    """Physical (flags=0) keyboard, Esc, and mouse divergence trip USER_CONTROL_TAKEN <50ms."""
    mem = _make_memory(tmp_path)
    try:
        takeovers: list[UserControlEvent] = []

        # 1. Physical non-Esc keydown -> keyboard_input
        m_kbd = UserControlMonitor(
            memory=mem,
            on_takeover=lambda ev: takeovers.append(ev),
            get_cursor_pos_fn=lambda: (100, 100),
            get_last_input_ms_fn=lambda: 1000,
            get_async_key_state_fn=lambda _vk: 0,
            enable_ll_hooks=False,
        )
        ev1 = m_kbd.start(task_id="ll-phys-kbd")
        try:
            m_kbd.process_ll_keyboard_event(vk_code=0x41, flags=0, wparam=0x0100)
            await asyncio.wait_for(ev1.wait(), timeout=0.05)
            assert m_kbd.triggered_event is not None
            assert m_kbd.triggered_event.reason == "keyboard_input"
        finally:
            await m_kbd.stop()

        # 2. Physical Esc keydown -> escape_key
        m_esc = UserControlMonitor(
            memory=mem,
            on_takeover=lambda ev: takeovers.append(ev),
            get_cursor_pos_fn=lambda: (100, 100),
            get_last_input_ms_fn=lambda: 1000,
            get_async_key_state_fn=lambda _vk: 0,
            enable_ll_hooks=False,
        )
        ev2 = m_esc.start(task_id="ll-phys-esc")
        try:
            m_esc.process_ll_keyboard_event(vk_code=0x1B, flags=0, wparam=0x0100)
            await asyncio.wait_for(ev2.wait(), timeout=0.05)
            assert m_esc.triggered_event is not None
            assert m_esc.triggered_event.reason == "escape_key"
        finally:
            await m_esc.stop()

        # 3. Physical mouse jitter <= deadzone ignored; > deadzone trips cursor_divergence
        m_mouse = UserControlMonitor(
            cursor_deadzone_px=15.0,
            memory=mem,
            on_takeover=lambda ev: takeovers.append(ev),
            get_cursor_pos_fn=lambda: (500, 500),
            get_last_input_ms_fn=lambda: 1000,
            get_async_key_state_fn=lambda _vk: 0,
            enable_ll_hooks=False,
        )
        ev3 = m_mouse.start(task_id="ll-phys-mouse")
        try:
            m_mouse.set_expected_cursor(500, 500)
            m_mouse.process_ll_mouse_event(x=505, y=505, flags=0, wparam=0x0200)
            await asyncio.sleep(0.01)
            assert m_mouse.triggered_event is None
            assert ev3.is_set() is False

            m_mouse.process_ll_mouse_event(x=560, y=500, flags=0, wparam=0x0200)
            await asyncio.wait_for(ev3.wait(), timeout=0.05)
            assert m_mouse.triggered_event is not None
            assert m_mouse.triggered_event.reason == "cursor_divergence"
            assert m_mouse.triggered_event.delta_px == pytest.approx(60.0)
        finally:
            await m_mouse.stop()
    finally:
        mem.close()


async def test_post_synthetic_grace_window_prevents_polling_self_abort(tmp_path: Path) -> None:
    """Delayed GetLastInputInfo bump right after suppress_synthetic_input() must not self-abort."""
    mem = _make_memory(tmp_path)
    try:
        now = [100.0]
        input_ms = [1000]
        monitor = UserControlMonitor(
            poll_interval_s=0.01,
            post_synthetic_grace_s=0.08,
            get_cursor_pos_fn=lambda: (200, 200),
            get_last_input_ms_fn=lambda: input_ms[0],
            get_async_key_state_fn=lambda _vk: 0,
            mono_clock_fn=lambda: now[0],
            memory=mem,
        )
        monitor.start(task_id="grace-test")
        try:
            with monitor.suppress_synthetic_input():
                pass
            # Simulate Windows delaying dwTime advance by 30 ms after SendInput exits
            now[0] = 100.03
            input_ms[0] = 1030
            ev = await monitor.poll_once()
            assert ev is None

            # After grace window expires, genuinely new input still trips
            now[0] = 100.12
            input_ms[0] = 1120
            ev2 = await monitor.poll_once()
            assert ev2 is not None
            assert ev2.reason == "keyboard_input"
        finally:
            await monitor.stop()
    finally:
        mem.close()


async def test_ll_hook_thread_installs_and_unhooks_cleanly_with_mock_win32(
    tmp_path: Path,
) -> None:
    """Verify hook thread installs WH_KEYBOARD_LL + WH_MOUSE_LL, filters flags, and unhooks."""
    mem = _make_memory(tmp_path)
    try:
        installed: dict[int, tuple[int, Any]] = {}
        unhooked: list[int] = []
        posted_quit: list[tuple[int, int]] = []
        pump_started = asyncio.Event()
        stop_flag = False

        class _FakeUser32:
            def SetWindowsHookExW(self, hook_id: int, cb: Any, _hmod: Any, _tid: int) -> int:
                handle = 9000 + hook_id
                installed[hook_id] = (handle, cb)
                return handle

            def UnhookWindowsHookEx(self, handle: int) -> int:
                unhooked.append(handle)
                return 1

            def CallNextHookEx(self, _hhk: Any, _ncode: int, _wparam: int, _lparam: int) -> int:
                return 0

            def PeekMessageW(self, *_args: Any) -> int:
                return 0

            def GetMessageW(self, *_args: Any) -> int:
                while not stop_flag:
                    import time

                    time.sleep(0.005)
                return 0

            def PostThreadMessageW(self, tid: int, msg: int, _w: int, _l: int) -> int:
                nonlocal stop_flag
                posted_quit.append((tid, msg))
                stop_flag = True
                return 1

            def GetCursorPos(self, _pt: Any) -> int:
                return 1

        class _FakeKernel32:
            def GetCurrentThreadId(self) -> int:
                return 4242

            def GetModuleHandleW(self, _name: Any) -> int:
                return 1234

        _ = pump_started
        monitor = UserControlMonitor(
            memory=mem,
            enable_ll_hooks=True,
            win32_user32=_FakeUser32(),
            win32_kernel32=_FakeKernel32(),
        )
        gate = SafetyGate(mem)
        ev = monitor.start(task_id="mock-win32-hooks")
        try:
            assert 13 in installed and 14 in installed
            kbd_cb = installed[13][1]
            mouse_cb = installed[14][1]

            # Deliver injected KBDLLHOOKSTRUCT -> must NOT trip
            inj_kbd = KBDLLHOOKSTRUCT(
                vkCode=0x0D, scanCode=0, flags=LLKHF_INJECTED, time=1, dwExtraInfo=0
            )
            kbd_cb(0, 0x0100, ctypes.addressof(inj_kbd))

            # Deliver injected MSLLHOOKSTRUCT -> must NOT trip
            inj_ms = MSLLHOOKSTRUCT(
                pt=ctypes.wintypes.POINT(999, 999),
                mouseData=0,
                flags=LLMHF_INJECTED,
                time=1,
                dwExtraInfo=0,
            )
            mouse_cb(0, 0x0200, ctypes.addressof(inj_ms))

            await asyncio.sleep(0.02)
            assert ev.is_set() is False

            # Deliver physical keydown -> trips immediately
            phys_kbd = KBDLLHOOKSTRUCT(vkCode=0x1B, scanCode=0, flags=0, time=2, dwExtraInfo=0)
            kbd_cb(0, 0x0100, ctypes.addressof(phys_kbd))
            await asyncio.wait_for(ev.wait(), timeout=0.1)
            assert monitor.triggered_event is not None
            assert monitor.triggered_event.reason == "escape_key"
            gate.record_user_control(monitor.triggered_event)
            with pytest.raises(UserControlInterruptError):
                await gate.gate_and_execute(
                    ExecutionRequest(tool_name="click", tier_level=2, args={"x": 1, "y": 2}),
                    lambda: "nope",
                )
        finally:
            await monitor.stop()
            gate.close()

        assert sorted(unhooked) == [9013, 9014]
        assert posted_quit and posted_quit[0][0] == 4242
    finally:
        mem.close()
