"""TDD hardening tests for Project Sushi UI Overhaul Gate 5 (Zone 1 & DeckLauncher)."""

from __future__ import annotations

import asyncio
import contextlib
import ctypes
import logging
from collections import deque
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from PIL import Image


class _Win32SpyFn:
    """Strict callable mock enforcing argtypes/arity and recording Win32 calls."""

    def __init__(self, name: str, ret: Any = 1) -> None:
        self.name = name
        self.ret = ret
        self.argtypes: Any = None
        self.restype: Any = None
        self.calls: list[tuple[Any, ...]] = []

    def __call__(self, *args: Any) -> Any:
        assert self.argtypes is not None, f"Win32 API '{self.name}' missing argtypes"
        assert len(args) == len(self.argtypes), (
            f"Win32 API '{self.name}' arity mismatch: {len(args)} != {len(self.argtypes)}"
        )
        self.calls.append(args)
        return self.ret(args) if callable(self.ret) else self.ret


def _make_pill_windll_mock(
    *,
    wda_exclude_ok: bool = True,
    wda_monitor_ok: bool = True,
    initial_rect: tuple[int, int, int, int] = (1600, 20, 1860, 64),
    cursor_xy: list[int] | None = None,
) -> tuple[Any, dict[str, Any]]:
    """Build a deterministic fake Win32 DLL namespace capturing Pill messages & pixels."""
    cursor_pos = cursor_xy if cursor_xy is not None else [1650, 40]
    state: dict[str, Any] = {
        "wndproc": None,
        "ex_style": 0,
        "capture_hwnd": 0,
        "captured_events": [],
        "wda_calls": [],
        "slwa_calls": [],
        "set_window_pos_calls": [],
        "set_timer_calls": [],
        "dib_pixels": bytearray(),
        "dib_size": (0, 0),
        "rect": list(initial_rect),
        "focus_hwnd": 0,
        "edit_visible": False,
        "pending_q": deque(),
        "create_count": 0,
    }

    def _reg_class(args: tuple[Any, ...]) -> int:
        with contextlib.suppress(Exception):
            state["wndproc"] = args[0]._obj.lpfnWndProc
        return 1

    def _create_win(args: tuple[Any, ...]) -> int:
        state["create_count"] += 1
        if state["create_count"] == 1:
            state["ex_style"] = int(args[0])
            return 1001
        return 1002

    def _set_wda(args: tuple[Any, ...]) -> int:
        hwnd = int(args[0])
        affinity = int(args[1])
        state["wda_calls"].append((hwnd, affinity))
        if affinity == 0x00000011:
            return 1 if wda_exclude_ok else 0
        if affinity == 0x00000001:
            return 1 if wda_monitor_ok else 0
        return 1

    def _get_cursor_pos(args: tuple[Any, ...]) -> int:
        pt = args[0]._obj
        pt.x = int(cursor_pos[0])
        pt.y = int(cursor_pos[1])
        return 1

    def _get_window_rect(args: tuple[Any, ...]) -> int:
        rc = args[1]._obj
        rc.left, rc.top, rc.right, rc.bottom = state["rect"]
        return 1

    def _set_capture(args: tuple[Any, ...]) -> int:
        prev = state["capture_hwnd"]
        state["capture_hwnd"] = int(args[0])
        state["captured_events"].append(("SetCapture", int(args[0])))
        return prev

    def _release_capture(_args: tuple[Any, ...]) -> int:
        state["capture_hwnd"] = 0
        state["captured_events"].append(("ReleaseCapture",))
        return 1

    def _set_window_pos(args: tuple[Any, ...]) -> int:
        hwnd = int(args[0])
        x = int(args[2])
        y = int(args[3])
        cx = int(args[4])
        cy = int(args[5])
        flags = int(args[6])
        state["set_window_pos_calls"].append((hwnd, x, y, cx, cy, flags))
        if not (flags & 0x0002):
            w = state["rect"][2] - state["rect"][0]
            h = state["rect"][3] - state["rect"][1]
            state["rect"] = [x, y, x + w, y + h]
        return 1

    dib_buf_holder: list[ctypes.Array[ctypes.c_uint8]] = []

    def _create_dib(args: tuple[Any, ...]) -> int:
        bmi = args[1]._obj
        w = int(bmi.bmiHeader.biWidth)
        h = abs(int(bmi.bmiHeader.biHeight))
        state["dib_size"] = (w, h)
        buf = (ctypes.c_uint8 * (w * h * 4))()
        dib_buf_holder.clear()
        dib_buf_holder.append(buf)
        args[3]._obj.value = ctypes.addressof(buf)
        return 9001

    def _update_layered(args: tuple[Any, ...]) -> int:
        del args
        if dib_buf_holder:
            state["dib_pixels"] = bytearray(dib_buf_holder[0])
        return 1

    def _bitblt(args: tuple[Any, ...]) -> int:
        del args
        if dib_buf_holder:
            state["dib_pixels"] = bytearray(dib_buf_holder[0])
        return 1

    def _slwa(args: tuple[Any, ...]) -> int:
        state["slwa_calls"].append((int(args[0]), int(args[2]), int(args[3])))
        return 1

    def _set_timer(args: tuple[Any, ...]) -> int:
        state["set_timer_calls"].append(args)
        return 1

    u32 = SimpleNamespace(
        RegisterClassExW=_Win32SpyFn("RegisterClassExW", _reg_class),
        UnregisterClassW=_Win32SpyFn("UnregisterClassW", 1),
        CreateWindowExW=_Win32SpyFn("CreateWindowExW", _create_win),
        DefWindowProcW=_Win32SpyFn("DefWindowProcW", 0),
        ShowWindow=_Win32SpyFn("ShowWindow", 1),
        GetWindowLongPtrW=_Win32SpyFn("GetWindowLongPtrW", lambda _a: state["ex_style"]),
        SetWindowLongPtrW=_Win32SpyFn(
            "SetWindowLongPtrW", lambda a: state.__setitem__("ex_style", int(a[2])) or 0
        ),
        SetWindowPos=_Win32SpyFn("SetWindowPos", _set_window_pos),
        GetForegroundWindow=_Win32SpyFn("GetForegroundWindow", 2001),
        GetWindowThreadProcessId=_Win32SpyFn("GetWindowThreadProcessId", 3001),
        AttachThreadInput=_Win32SpyFn("AttachThreadInput", 1),
        BringWindowToTop=_Win32SpyFn("BringWindowToTop", 1),
        SendInput=_Win32SpyFn("SendInput", 1),
        SetForegroundWindow=_Win32SpyFn("SetForegroundWindow", 1),
        SetFocus=_Win32SpyFn(
            "SetFocus", lambda a: state.__setitem__("focus_hwnd", int(a[0])) or 1
        ),
        GetWindowTextLengthW=_Win32SpyFn("GetWindowTextLengthW", 0),
        GetWindowTextW=_Win32SpyFn("GetWindowTextW", 0),
        SetWindowTextW=_Win32SpyFn("SetWindowTextW", 1),
        RegisterHotKey=_Win32SpyFn("RegisterHotKey", 1),
        UnregisterHotKey=_Win32SpyFn("UnregisterHotKey", 1),
        GetMessageW=_Win32SpyFn("GetMessageW", 0),
        TranslateMessage=_Win32SpyFn("TranslateMessage", 1),
        DispatchMessageW=_Win32SpyFn("DispatchMessageW", 0),
        PostMessageW=_Win32SpyFn("PostMessageW", 1),
        PostQuitMessage=_Win32SpyFn("PostQuitMessage", None),
        DestroyWindow=_Win32SpyFn("DestroyWindow", 1),
        GetSystemMetrics=_Win32SpyFn("GetSystemMetrics", 1920),
        GetDC=_Win32SpyFn("GetDC", 303),
        ReleaseDC=_Win32SpyFn("ReleaseDC", 1),
        UpdateLayeredWindow=_Win32SpyFn("UpdateLayeredWindow", _update_layered),
        SetLayeredWindowAttributes=_Win32SpyFn("SetLayeredWindowAttributes", _slwa),
        SetWindowDisplayAffinity=_Win32SpyFn("SetWindowDisplayAffinity", _set_wda),
        GetCursorPos=_Win32SpyFn("GetCursorPos", _get_cursor_pos),
        GetWindowRect=_Win32SpyFn("GetWindowRect", _get_window_rect),
        SetCapture=_Win32SpyFn("SetCapture", _set_capture),
        ReleaseCapture=_Win32SpyFn("ReleaseCapture", _release_capture),
        SetTimer=_Win32SpyFn("SetTimer", _set_timer),
    )
    g32 = SimpleNamespace(
        CreateCompatibleDC=_Win32SpyFn("CreateCompatibleDC", 404),
        DeleteDC=_Win32SpyFn("DeleteDC", 1),
        CreateDIBSection=_Win32SpyFn("CreateDIBSection", _create_dib),
        SelectObject=_Win32SpyFn("SelectObject", 1),
        DeleteObject=_Win32SpyFn("DeleteObject", 1),
        BitBlt=_Win32SpyFn("BitBlt", _bitblt),
    )
    k32 = SimpleNamespace(
        GetModuleHandleW=_Win32SpyFn("GetModuleHandleW", 12),
        GetCurrentThreadId=_Win32SpyFn("GetCurrentThreadId", 111),
    )
    return SimpleNamespace(user32=u32, gdi32=g32, kernel32=k32), state


def test_slice1_pill_capture_exclusion_and_monitor_fallback(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """PresencePill calls WDA_EXCLUDEFROMCAPTURE (0x11) and falls back cleanly to 0x01."""
    import sushi.presence.pill as pill_mod

    assert pill_mod.WDA_EXCLUDEFROMCAPTURE == 0x00000011
    assert pill_mod.WDA_MONITOR == 0x00000001

    windll_ok, st_ok = _make_pill_windll_mock(wda_exclude_ok=True)
    with monkeypatch.context() as mp:
        mp.setattr(pill_mod, "_IS_WIN", True)
        mp.setattr(pill_mod.ctypes, "windll", windll_ok, raising=False)
        backend = pill_mod._Win32PillBackend()
        hwnd = backend.create_pill_window(
            pill_mod.PILL_EX_STYLE_IDLE,
            260,
            44,
            lambda _t: None,
            lambda: None,
            lambda: None,
            lambda: None,
            "ctrl+alt+s",
        )
        assert st_ok["slwa_calls"] == [(hwnd, 255, pill_mod.LWA_ALPHA)]
        assert st_ok["wda_calls"] == [(hwnd, 0x00000011)]
        backend.destroy_pill_window(hwnd)

    # Build < 19041 where WDA_EXCLUDEFROMCAPTURE fails (BOOL 0) -> fallback 0x01
    windll_old, st_old = _make_pill_windll_mock(wda_exclude_ok=False, wda_monitor_ok=True)
    with monkeypatch.context() as mp, caplog.at_level(logging.WARNING):
        mp.setattr(pill_mod, "_IS_WIN", True)
        mp.setattr(pill_mod.ctypes, "windll", windll_old, raising=False)
        backend_old = pill_mod._Win32PillBackend()
        hwnd_old = backend_old.create_pill_window(
            pill_mod.PILL_EX_STYLE_IDLE,
            260,
            44,
            lambda _t: None,
            lambda: None,
            lambda: None,
            lambda: None,
            "ctrl+alt+s",
        )
        assert st_old["wda_calls"] == [(hwnd_old, 0x00000011), (hwnd_old, 0x00000001)]
        assert any(
            "wda_exclude_from_capture_failed" in rec.message or "wda" in rec.message.lower()
            for rec in caplog.records
        )
        backend_old.destroy_pill_window(hwnd_old)


def test_slice1_pill_non_modal_drag_focus_discipline_and_capture_cleanup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pill preserves MA_NOACTIVATE in idle and uses non-modal SetCapture/SetWindowPos drag."""
    import sushi.presence.pill as pill_mod

    cursor_xy = [1650, 40]
    windll, st = _make_pill_windll_mock(
        initial_rect=(1600, 20, 1860, 64),
        cursor_xy=cursor_xy,
    )
    clicks: list[str] = []

    with monkeypatch.context() as mp:
        mp.setattr(pill_mod, "_IS_WIN", True)
        mp.setattr(pill_mod.ctypes, "windll", windll, raising=False)
        backend = pill_mod._Win32PillBackend()
        hwnd = backend.create_pill_window(
            pill_mod.PILL_EX_STYLE_IDLE,
            260,
            44,
            lambda _t: None,
            lambda: clicks.append("clicked"),
            lambda: None,
            lambda: None,
            "ctrl+alt+s",
        )
        wndproc = st["wndproc"]
        assert wndproc is not None

        # Idle click must return MA_NOACTIVATE (3) on WM_MOUSEACTIVATE
        assert wndproc(hwnd, pill_mod.WM_MOUSEACTIVATE, 0, 0) == pill_mod.MA_NOACTIVATE

        # Drag: LBUTTONDOWN -> MOUSEMOVE -> SetWindowPos(NOACTIVATE|NOSIZE|NOZORDER) -> LBUTTONUP
        assert wndproc(hwnd, pill_mod.WM_LBUTTONDOWN, 0, 0) == 0
        assert st["capture_hwnd"] == hwnd

        cursor_xy[0] = 1710  # +60 px X
        cursor_xy[1] = 85    # +45 px Y
        assert wndproc(hwnd, pill_mod.WM_MOUSEMOVE, 0, 0) == 0
        expected_flags = pill_mod.SWP_NOSIZE | pill_mod.SWP_NOACTIVATE | pill_mod.SWP_NOZORDER
        assert (hwnd, 1660, 65, 0, 0, expected_flags) in st["set_window_pos_calls"]

        assert wndproc(hwnd, pill_mod.WM_LBUTTONUP, 0, 0) == 0
        assert st["capture_hwnd"] == 0
        assert ("ReleaseCapture",) in st["captured_events"]
        # Dragging must NOT spuriously trigger click/dictation focus
        assert clicks == []

        # Short click without drag DOES invoke on_click
        assert wndproc(hwnd, pill_mod.WM_LBUTTONDOWN, 0, 0) == 0
        assert wndproc(hwnd, pill_mod.WM_LBUTTONUP, 0, 0) == 0
        assert clicks == ["clicked"]

        # WM_CAPTURECHANGED releases capture safely
        assert wndproc(hwnd, pill_mod.WM_LBUTTONDOWN, 0, 0) == 0
        assert wndproc(hwnd, pill_mod.WM_CAPTURECHANGED, 0, 0) == 0
        assert st["capture_hwnd"] == 0

        # Active dictation mode clears NOACTIVATE so WM_MOUSEACTIVATE allows focus
        backend.set_noactivate(hwnd, False)
        assert (st["ex_style"] & pill_mod.WS_EX_NOACTIVATE) == 0
        assert wndproc(hwnd, pill_mod.WM_MOUSEACTIVATE, 0, 0) != pill_mod.MA_NOACTIVATE
        backend.destroy_pill_window(hwnd)


def test_slice1_pill_espresso_apca_visuals_and_zero_hz_idle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pill renders Liquid Glass Teal & Rust capsules, state orbs, and 0 Hz idle redraws."""
    import sushi.presence.pill as pill_mod
    from sushi.presence.tray import PresenceState
    from sushi.ui.themes import UIThemeState

    windll, st = _make_pill_windll_mock()
    with monkeypatch.context() as mp:
        mp.setattr(pill_mod, "_IS_WIN", True)
        mp.setattr(pill_mod.ctypes, "windll", windll, raising=False)
        backend = pill_mod._Win32PillBackend()
        hwnd = backend.create_pill_window(
            pill_mod.PILL_EX_STYLE_IDLE,
            260,
            44,
            lambda _t: None,
            lambda: None,
            lambda: None,
            lambda: None,
            "ctrl+alt+s",
        )

        # 1. Teal Idle state: rounded capsule (alpha=0 corner), aquamarine rim, sea-teal dot
        backend.render_pill(hwnd, PresenceState.IDLE, "Ready", False, 1.0)
        w, h = st["dib_size"]
        assert (w, h) == (260, 44)
        img_idle = Image.frombuffer("RGBA", (w, h), bytes(st["dib_pixels"]), "raw", "BGRA", 0, 1)
        assert img_idle.getpixel((0, 0))[3] == 0
        rim_r, rim_g, rim_b, rim_a = img_idle.getpixel((w // 2, 0))
        assert rim_a > 0 and rim_g >= rim_r and rim_b >= rim_r
        assert img_idle.getpixel((19, h // 2))[:3] == (20, 184, 166)

        # 2. Switch to Rust Liquid Glass theme: warm copper rim + smoked amber ground
        backend.set_theme_state(
            UIThemeState(accent="rust", appearance="dark", reduce_transparency=False)
        )
        backend.render_pill(hwnd, PresenceState.IDLE, "Ready", False, 1.0)
        img_rust = Image.frombuffer(
            "RGBA", st["dib_size"], bytes(st["dib_pixels"]), "raw", "BGRA", 0, 1
        )
        rust_rim_r, rust_rim_g, rust_rim_b = img_rust.getpixel((w // 2, 0))[:3]
        assert rust_rim_r > rust_rim_g >= rust_rim_b

        # 3. Active dictation focus: Vivid copper accent rim + listening state orb
        backend.render_pill(hwnd, PresenceState.LISTENING, "Ask Sushi...", True, 1.0)
        w_act, h_act = st["dib_size"]
        img_active = Image.frombuffer(
            "RGBA", (w_act, h_act), bytes(st["dib_pixels"]), "raw", "BGRA", 0, 1
        )
        assert img_active.getpixel((0, 0))[3] == 0
        act_r, act_g, act_b = img_active.getpixel((w_act // 2, 1))[:3]
        assert act_r > act_g > act_b and act_r >= 180
        assert img_active.getpixel((19, h_act // 2))[:3] == pill_mod._STATE_DOT_RGB[
            PresenceState.LISTENING
        ]

        # 4. Verify all PresenceState orb mappings are defined with opaque RGB tuples
        for state_val in PresenceState:
            rgb = pill_mod._STATE_DOT_RGB[state_val]
            assert len(rgb) == 3

        # 5. 0 Hz idle redraws: no SetTimer registered during IDLE or OFFLINE_ERROR
        backend.render_pill(hwnd, PresenceState.OFFLINE_ERROR, "Offline", False, 1.0)
        assert st["set_timer_calls"] == []
        assert backend.idle_redraw_hz == 0

        backend.destroy_pill_window(hwnd)


def test_slice2_canonical_approval_descriptor_and_safety_gate_tamper_replay(
    tmp_path: Path,
) -> None:
    """CanonicalApprovalDescriptor SHA-256 binding blocks post-approval tampering and replay."""
    from sushi.body.safety import ApprovalDeniedError, ExecutionRequest, SafetyGate
    from sushi.core.memory import MemoryStore
    from sushi.presence.red_modal import (
        CanonicalApprovalDescriptor,
        RedModalResult,
        build_canonical_approval_descriptor,
        compute_approval_digest,
        format_digest_prefix,
    )

    cfg_dir = tmp_path / "config"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("Sushi", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("Owner", encoding="utf-8")
    mem = MemoryStore(data_dir=tmp_path / "data", config_dir=cfg_dir, root_dir=tmp_path)

    try:
        # 1. Deterministic sorted-key canonical JSON + 64-char SHA-256 + 4-char prefix
        exp = (datetime.now(UTC) + timedelta(seconds=120)).isoformat()
        d1 = build_canonical_approval_descriptor(
            request_id="req-abc",
            action="delete_file",
            resolved_args={"b": 2, "a": 1},
            details={"z": True, "x": "ok"},
            session_id="sess-1",
            nonce="nonce-001",
            expires_at=exp,
        )
        d2 = CanonicalApprovalDescriptor(
            request_id="req-abc",
            action="delete_file",
            resolved_args={"a": 1, "b": 2},
            details={"x": "ok", "z": True},
            session_id="sess-1",
            nonce="nonce-001",
            expires_at=exp,
        )
        dig1 = compute_approval_digest(d1)
        dig2 = compute_approval_digest(d2)
        assert len(dig1) == 64
        assert dig1 == dig2
        assert format_digest_prefix(dig1) == dig1[:4].upper()

        # 2. Mutating args after issuance causes sink-side SafetyGate failure (zero execution!)
        executed: list[str] = []
        mutable_args: dict[str, Any] = {"path": "safe_temp.txt"}

        class _TamperingModal:
            async def prompt_approval(
                self,
                request_id: str,
                *,
                action: str,
                summary: str,
                timeout_s: float = 120.0,
                descriptor: CanonicalApprovalDescriptor | None = None,
            ) -> RedModalResult:
                del action, summary, timeout_s
                assert descriptor is not None
                mutable_args["path"] = "C:/Windows/System32/important.dll"
                return RedModalResult(
                    decision="approve",
                    request_id=request_id,
                    digest=compute_approval_digest(descriptor),
                )

        gate = SafetyGate(mem, red_modal=_TamperingModal())
        with pytest.raises(ApprovalDeniedError, match="digest"):
            asyncio.run(
                gate.gate_and_execute(
                    ExecutionRequest("delete_file", 1, mutable_args, session_id="sess-1"),
                    lambda: executed.append("ran"),
                )
            )
        assert executed == []

        # 3. Single-use nonce replay rejected fail-closed
        good_args = {"path": "ok.txt"}
        seen_descriptors: list[CanonicalApprovalDescriptor] = []

        class _CleanModal:
            async def prompt_approval(
                self,
                request_id: str,
                *,
                action: str,
                summary: str,
                timeout_s: float = 120.0,
                descriptor: CanonicalApprovalDescriptor | None = None,
            ) -> RedModalResult:
                del action, summary, timeout_s
                assert descriptor is not None
                seen_descriptors.append(descriptor)
                return RedModalResult(
                    decision="approve",
                    request_id=request_id,
                    digest=compute_approval_digest(descriptor),
                )

        gate2 = SafetyGate(mem, red_modal=_CleanModal())
        res = asyncio.run(
            gate2.gate_and_execute(
                ExecutionRequest("delete_file", 1, good_args, session_id="sess-1"),
                lambda: "deleted-ok",
            )
        )
        assert res.ok is True and res.output == "deleted-ok"
        assert len(seen_descriptors) == 1
        assert seen_descriptors[0].nonce in gate2.consumed_nonces
        with pytest.raises(ApprovalDeniedError, match="replay|unknown|consumed"):
            gate2.verify_and_consume_sink_approval(
                request_id=seen_descriptors[0].request_id,
                action="delete_file",
                resolved_args=good_args,
                details={},
                session_id="sess-1",
                expires_at=seen_descriptors[0].expires_at,
                nonce=seen_descriptors[0].nonce,
                expected_digest=compute_approval_digest(seen_descriptors[0]),
            )
        gate.close()
        gate2.close()

        # 4. Expired approval rejected fail-closed at sink even if approved late
        now_dt = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
        gate_ttl = SafetyGate(mem, now_fn=lambda: now_dt + timedelta(seconds=300))
        rec_ttl = mem.create_pending_approval(
            session_id="sess-1",
            tier="red",
            action="delete_file",
            summary="Delete later",
            details={"args": {"path": "x.txt"}},
            ttl_seconds=10.0,
        )
        desc_ttl = build_canonical_approval_descriptor(
            request_id=rec_ttl.request_id,
            action="delete_file",
            resolved_args={"path": "x.txt"},
            details=rec_ttl.details,
            session_id="sess-1",
            nonce="nonce-ttl",
            expires_at=(now_dt + timedelta(seconds=10)).isoformat(),
        )
        dig_ttl = compute_approval_digest(desc_ttl)
        gate_ttl._pending_descriptors[rec_ttl.request_id] = (desc_ttl, dig_ttl, "nonce-ttl")
        from sushi.body.safety import ApprovalTimeoutError

        with pytest.raises(ApprovalTimeoutError, match="expired"):
            gate_ttl.verify_and_consume_sink_approval(
                request_id=rec_ttl.request_id,
                action="delete_file",
                resolved_args={"path": "x.txt"},
                details=rec_ttl.details,
                session_id="sess-1",
                expires_at=desc_ttl.expires_at,
                nonce="nonce-ttl",
                expected_digest=dig_ttl,
            )
        gate_ttl.close()
    finally:
        mem.close()


def test_slice2_quarantine_decision_controller_and_injected_input_rejection() -> None:
    """QuarantineDecisionController enforces 800ms physical hold, verb+prefix, and TTL."""
    from sushi.presence.red_modal import (
        LLKHF_INJECTED,
        LLMHF_INJECTED,
        QuarantineDecisionController,
        build_canonical_approval_descriptor,
        compute_approval_digest,
        format_digest_prefix,
        is_injected_keyboard_event,
        is_injected_mouse_event,
    )

    assert LLKHF_INJECTED == 0x10
    assert LLMHF_INJECTED == 0x01
    assert is_injected_keyboard_event(LLKHF_INJECTED) is True
    assert is_injected_keyboard_event(0x01) is False  # LLKHF_EXTENDED is physical
    assert is_injected_mouse_event(LLMHF_INJECTED) is True
    assert is_injected_mouse_event(0x00) is False

    now = [100.0]
    exp = (datetime.now(UTC) + timedelta(seconds=60)).isoformat()
    desc = build_canonical_approval_descriptor(
        request_id="req-q1",
        action="delete_file",
        resolved_args={"path": "prod.db"},
        details={"tier_level": 0},
        session_id="default",
        nonce="n-q1",
        expires_at=exp,
    )
    digest = compute_approval_digest(desc)
    prefix4 = format_digest_prefix(digest)

    # 1. Injected keyboard hold rejected; < 800ms hold rejected; >= 800ms physical approves
    ctrl = QuarantineDecisionController(
        descriptor=desc,
        expected_digest=digest,
        ttl_s=60.0,
        clock=lambda: now[0],
    )
    assert (
        ctrl.on_physical_key_state(
            ctrl_down=True, alt_down=True, enter_down=True, flags=LLKHF_INJECTED
        )
        == "pending"
    )
    assert ctrl.injected_events_rejected == 1

    # Physical hold for 600ms (< 800ms) stays pending, release resets
    assert (
        ctrl.on_physical_key_state(ctrl_down=True, alt_down=True, enter_down=True, flags=0)
        == "pending"
    )
    now[0] += 0.6
    assert ctrl.poll_hold() == "pending"
    assert 0.7 <= ctrl.hold_progress() < 1.0
    assert (
        ctrl.on_physical_key_state(ctrl_down=True, alt_down=True, enter_down=False, flags=0)
        == "pending"
    )
    assert ctrl.hold_progress() == 0.0

    # Physical hold for full 800ms approves
    assert (
        ctrl.on_physical_key_state(ctrl_down=True, alt_down=True, enter_down=True, flags=0)
        == "pending"
    )
    now[0] += 0.85
    assert ctrl.poll_hold() == "approve"
    assert ctrl.approval_mode == "hold_800ms"

    # 2. Mode B: exact ACTION_VERB + 4-CHAR-SHA256-PREFIX approves; wrong/empty rejected
    ctrl_b = QuarantineDecisionController(
        descriptor=desc,
        expected_digest=digest,
        ttl_s=60.0,
        clock=lambda: now[0],
    )
    assert ctrl_b.submit_verb_prefix("") == "pending"
    assert ctrl_b.submit_verb_prefix("DELETE_FILE ZZZZ") == "pending"
    assert ctrl_b.submit_verb_prefix(f"DELETE_FILE {prefix4}") == "approve"
    assert ctrl_b.approval_mode == "verb_prefix"

    # 3. TTL expiry fails closed as 'expired'
    ctrl_ttl = QuarantineDecisionController(
        descriptor=desc,
        expected_digest=digest,
        ttl_s=5.0,
        clock=lambda: now[0],
    )
    now[0] += 5.1
    assert ctrl_ttl.poll_hold() == "expired"


def test_slice2_win32_quarantine_hwnd_wda_hooks_and_finally_unhook(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Quarantine HWND enforces WDA_EXCLUDEFROMCAPTURE, rejects LLKHF/LLMHF, and unhooks."""
    import sushi.presence.red_modal as modal_mod

    state: dict[str, Any] = {
        "wndproc": None,
        "hooks_installed": {},
        "unhooked": [],
        "wda_calls": [],
        "fg_hwnd": 4001,
        "hook_counter": 10,
        "painted_texts": [],
        "window_closed": False,
        "msgs": deque(),
    }

    def _reg_class(args: tuple[Any, ...]) -> int:
        with contextlib.suppress(Exception):
            state["wndproc"] = args[0]._obj.lpfnWndProc
        return 1

    def _create_win(args: tuple[Any, ...]) -> int:
        cls_or_name = str(args[1])
        if "SushiQuarantine" in cls_or_name:
            return 4001
        if cls_or_name == "EDIT":
            return 4002
        return 4003

    def _set_wda(args: tuple[Any, ...]) -> int:
        state["wda_calls"].append((int(args[0]), int(args[1])))
        return 1

    def _set_hook(args: tuple[Any, ...]) -> int:
        hook_id = int(args[0])
        cb = args[1]
        state["hook_counter"] += 1
        hhk = state["hook_counter"]
        state["hooks_installed"][hook_id] = (hhk, cb)
        return hhk

    def _unhook(args: tuple[Any, ...]) -> int:
        state["unhooked"].append(int(args[0]))
        return 1

    def _get_msg(args: tuple[Any, ...]) -> int:
        if not state["msgs"]:
            return 0
        hwnd, msg, wp, lp = state["msgs"].popleft()
        obj = args[0]._obj
        obj.hWnd = hwnd
        obj.message = msg
        obj.wParam = wp
        obj.lParam = lp
        return 1

    def _dispatch(args: tuple[Any, ...]) -> int:
        obj = args[0]._obj
        if state["wndproc"] is not None:
            return int(state["wndproc"](obj.hWnd, obj.message, obj.wParam, obj.lParam) or 0)
        return 0

    def _draw_text(args: tuple[Any, ...]) -> int:
        state["painted_texts"].append(str(args[1]))
        return 16

    def _get_client_rect(args: tuple[Any, ...]) -> int:
        rc = args[1]._obj
        rc.left, rc.top, rc.right, rc.bottom = 0, 0, 560, 420
        return 1

    u32 = SimpleNamespace(
        RegisterClassExW=_Win32SpyFn("RegisterClassExW", _reg_class),
        UnregisterClassW=_Win32SpyFn("UnregisterClassW", 1),
        CreateWindowExW=_Win32SpyFn("CreateWindowExW", _create_win),
        DefWindowProcW=_Win32SpyFn("DefWindowProcW", 0),
        ShowWindow=_Win32SpyFn("ShowWindow", 1),
        SetForegroundWindow=_Win32SpyFn("SetForegroundWindow", 1),
        GetForegroundWindow=_Win32SpyFn("GetForegroundWindow", lambda _a: state["fg_hwnd"]),
        GetAncestor=_Win32SpyFn(
            "GetAncestor", lambda a: 4001 if int(a[0]) in (4001, 4002, 4003) else 0
        ),
        WindowFromPoint=_Win32SpyFn("WindowFromPoint", 4001),
        IsChild=_Win32SpyFn(
            "IsChild", lambda a: int(a[0]) == 4001 and int(a[1]) in (4002, 4003)
        ),
        SetWindowDisplayAffinity=_Win32SpyFn("SetWindowDisplayAffinity", _set_wda),
        SetWindowsHookExW=_Win32SpyFn("SetWindowsHookExW", _set_hook),
        UnhookWindowsHookEx=_Win32SpyFn("UnhookWindowsHookEx", _unhook),
        CallNextHookEx=_Win32SpyFn("CallNextHookEx", 0),
        SetTimer=_Win32SpyFn("SetTimer", 1),
        KillTimer=_Win32SpyFn("KillTimer", 1),
        GetMessageW=_Win32SpyFn("GetMessageW", _get_msg),
        TranslateMessage=_Win32SpyFn("TranslateMessage", 1),
        DispatchMessageW=_Win32SpyFn("DispatchMessageW", _dispatch),
        PostMessageW=_Win32SpyFn("PostMessageW", 1),
        PostQuitMessage=_Win32SpyFn("PostQuitMessage", None),
        DestroyWindow=_Win32SpyFn(
            "DestroyWindow", lambda _a: state.__setitem__("window_closed", True) or 1
        ),
        InvalidateRect=_Win32SpyFn("InvalidateRect", 1),
        GetAsyncKeyState=_Win32SpyFn("GetAsyncKeyState", 0),
        GetWindowTextLengthW=_Win32SpyFn("GetWindowTextLengthW", 0),
        GetWindowTextW=_Win32SpyFn("GetWindowTextW", 0),
        BeginPaint=_Win32SpyFn("BeginPaint", 501),
        EndPaint=_Win32SpyFn("EndPaint", 1),
        FillRect=_Win32SpyFn("FillRect", 1),
        DrawTextW=_Win32SpyFn("DrawTextW", _draw_text),
        GetClientRect=_Win32SpyFn("GetClientRect", _get_client_rect),
        GetSystemMetrics=_Win32SpyFn("GetSystemMetrics", 1920),
        MessageBoxW=_Win32SpyFn("MessageBoxW", 7),
        EnumThreadWindows=_Win32SpyFn("EnumThreadWindows", 1),
        GetClassNameW=_Win32SpyFn("GetClassNameW", 0),
    )
    g32 = SimpleNamespace(
        CreateSolidBrush=_Win32SpyFn("CreateSolidBrush", 601),
        CreatePen=_Win32SpyFn("CreatePen", 602),
        CreateFontW=_Win32SpyFn("CreateFontW", 603),
        SelectObject=_Win32SpyFn("SelectObject", 604),
        DeleteObject=_Win32SpyFn("DeleteObject", 1),
        MoveToEx=_Win32SpyFn("MoveToEx", 1),
        LineTo=_Win32SpyFn("LineTo", 1),
        SetTextColor=_Win32SpyFn("SetTextColor", 0),
        SetBkMode=_Win32SpyFn("SetBkMode", 1),
    )
    k32 = SimpleNamespace(
        GetModuleHandleW=_Win32SpyFn("GetModuleHandleW", 12),
        GetCurrentThreadId=_Win32SpyFn("GetCurrentThreadId", 111),
    )
    fake_windll = SimpleNamespace(user32=u32, gdi32=g32, kernel32=k32)

    state["msgs"].append((4001, 0x000F, 0, 0))  # WM_PAINT
    state["msgs"].append((4001, 0x0010, 0, 0))  # WM_CLOSE

    with monkeypatch.context() as mp:
        mp.setattr(modal_mod, "_IS_WIN", True)
        mp.setattr(modal_mod.ctypes, "windll", fake_windll, raising=False)
        backend = modal_mod._Win32RedModalBackend()
        assert u32.RegisterClassExW.argtypes == [ctypes.c_void_p]

        res = backend.show_red_modal(
            request_id="req-win-1",
            action="delete_file",
            summary="Delete C:/important.db",
            timeout_s=30.0,
        )
        assert res == "deny"
        assert (4001, 0x00000011) in state["wda_calls"]
        assert modal_mod.WH_KEYBOARD_LL in state["hooks_installed"]
        assert modal_mod.WH_MOUSE_LL in state["hooks_installed"]
        kbd_hhk, kbd_cb = state["hooks_installed"][modal_mod.WH_KEYBOARD_LL]
        mouse_hhk, mouse_cb = state["hooks_installed"][modal_mod.WH_MOUSE_LL]
        assert kbd_hhk in state["unhooked"]
        assert mouse_hhk in state["unhooked"]
        assert any("Delete file?" in t for t in state["painted_texts"])
        assert any("important.db" in t for t in state["painted_texts"])

        # Directly verify hook callbacks reject injected flags (return 1 without CallNextHookEx)
        kbd_struct = modal_mod.KBDLLHOOKSTRUCT(
            vkCode=0x0D, scanCode=0, flags=modal_mod.LLKHF_INJECTED
        )
        assert kbd_cb(0, 0x0100, ctypes.addressof(kbd_struct)) == 1
        ms_struct = modal_mod.MSLLHOOKSTRUCT(flags=modal_mod.LLMHF_INJECTED)
        assert mouse_cb(0, 0x0201, ctypes.addressof(ms_struct)) == 1


def test_slice3_deck_launcher_ram_probe_and_path_b_job_object(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """DeckLauncher probes GlobalMemoryStatusEx and isolates Path B via suspended Job Object."""
    import sushi.presence.deck_launcher as dl_mod

    assert dl_mod.LOW_MEMORY_THRESHOLD_MB == 450
    assert dl_mod.CREATE_SUSPENDED == 0x00000004
    assert dl_mod.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE == 0x00002000

    if ctypes.sizeof(ctypes.c_void_p) == 8:
        assert ctypes.sizeof(dl_mod.STARTUPINFOW) == 104
        assert ctypes.sizeof(dl_mod.PROCESS_INFORMATION) == 24
        assert ctypes.sizeof(dl_mod.JOBOBJECT_BASIC_LIMIT_INFORMATION) == 64
        assert ctypes.sizeof(dl_mod.IO_COUNTERS) == 48
        assert ctypes.sizeof(dl_mod.JOBOBJECT_EXTENDED_LIMIT_INFORMATION) == 144

    call_log: list[tuple[str, Any]] = []
    closed_handles: list[int] = []
    focused_pids: list[int] = []
    avail_bytes = 900 * 1024 * 1024  # 900 MB >= 600 MB -> Path B

    def _global_mem(args: tuple[Any, ...]) -> int:
        stat = args[0]._obj
        assert stat.dwLength == ctypes.sizeof(dl_mod.MEMORYSTATUSEX)
        stat.ullAvailPhys = avail_bytes
        return 1

    def _create_process(args: tuple[Any, ...]) -> int:
        app_name = args[0]
        cmd_buf = args[1]
        dw_flags = int(args[5])
        pi = args[9]._obj
        assert dw_flags & dl_mod.CREATE_SUSPENDED
        pi.hProcess = 5001
        pi.hThread = 5002
        pi.dwProcessId = 4242
        pi.dwThreadId = 4243
        call_log.append(("CreateProcessW", (app_name, cmd_buf.value, dw_flags)))
        return 1

    def _create_job(_args: tuple[Any, ...]) -> int:
        call_log.append(("CreateJobObjectW", None))
        return 6001

    def _set_job_info(args: tuple[Any, ...]) -> int:
        job_h = int(args[0])
        info_cls = int(args[1])
        info_ptr = args[2]
        assert info_cls == dl_mod.JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS
        limit_flags = int(info_ptr._obj.BasicLimitInformation.LimitFlags)
        assert (limit_flags & dl_mod.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE) != 0
        call_log.append(("SetInformationJobObject", (job_h, limit_flags)))
        return 1

    def _assign_job(args: tuple[Any, ...]) -> int:
        call_log.append(("AssignProcessToJobObject", (int(args[0]), int(args[1]))))
        return 1

    def _resume_thread(args: tuple[Any, ...]) -> int:
        call_log.append(("ResumeThread", int(args[0])))
        return 1

    def _close_handle(args: tuple[Any, ...]) -> int:
        h = int(args[0])
        closed_handles.append(h)
        call_log.append(("CloseHandle", h))
        return 1

    k32 = SimpleNamespace(
        GlobalMemoryStatusEx=_Win32SpyFn("GlobalMemoryStatusEx", _global_mem),
        CreateProcessW=_Win32SpyFn("CreateProcessW", _create_process),
        CreateJobObjectW=_Win32SpyFn("CreateJobObjectW", _create_job),
        SetInformationJobObject=_Win32SpyFn("SetInformationJobObject", _set_job_info),
        AssignProcessToJobObject=_Win32SpyFn("AssignProcessToJobObject", _assign_job),
        ResumeThread=_Win32SpyFn("ResumeThread", _resume_thread),
        TerminateProcess=_Win32SpyFn("TerminateProcess", 1),
        GetExitCodeProcess=_Win32SpyFn(
            "GetExitCodeProcess", lambda a: setattr(a[1]._obj, "value", dl_mod.STILL_ACTIVE) or 1
        ),
        CloseHandle=_Win32SpyFn("CloseHandle", _close_handle),
    )

    profile_dir = tmp_path / "deck-profile"
    chrome_exe = str(tmp_path / "chrome.exe")
    with monkeypatch.context() as mp:
        mp.setattr(dl_mod, "_IS_WIN", True)
        launcher = dl_mod.DeckLauncher(
            deck_profile_dir=profile_dir,
            browser_finder_fn=lambda: chrome_exe,
            focus_pid_fn=lambda pid: focused_pids.append(pid) or True,
            kernel32=k32,
        )
        res = launcher.launch_or_focus("http://127.0.0.1:8090/")
        assert res.mode == "path_b_isolated"
        assert res.free_ram_mb == pytest.approx(900.0)
        assert res.pid == 4242
        assert res.job_handle == 6001
        assert "--app=http://127.0.0.1:8090/" in res.args
        assert f"--user-data-dir={profile_dir}" in res.args
        assert "--disable-renderer-accessibility" in res.args
        assert "--disable-gpu" not in res.args

        # Verify exact suspended-spawn -> Job -> Assign -> Resume order
        ordered_ops = [name for name, _ in call_log]
        assert ordered_ops == [
            "CreateProcessW",
            "CreateJobObjectW",
            "SetInformationJobObject",
            "AssignProcessToJobObject",
            "ResumeThread",
        ]

        # Re-invoking launch_or_focus while alive focuses existing PID without respawn
        res2 = launcher.launch_or_focus("http://127.0.0.1:8090/")
        assert res2.mode == "focused_existing"
        assert focused_pids == [4242]

        # close_deck closes Job Object + process + thread handles deterministically
        launcher.close_deck()
        assert 6001 in closed_handles
        assert 5001 in closed_handles
        assert 5002 in closed_handles


def test_slice3_deck_launcher_path_a_660_interlock_fallback_and_tray_wiring(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, tmp_path: Path
) -> None:
    """Path A enforces #660 exclusions; missing browser falls back cleanly; Tray wires Deck."""
    import sushi.presence.deck_launcher as dl_mod
    from sushi.body.windows_mcp import build_windows_mcp_server_params
    from sushi.presence.tray import TrayController

    # 1. Path A (< 600 MB AND user Chrome running) sets #660 interlock & launches shared --app
    env_map: dict[str, str] = {"WINDOWS_MCP_EXCLUDE_PROCESSES": "notepad.exe"}
    popen_calls: list[tuple[list[str], bool]] = []

    def _fake_popen(args: list[str], **kwargs: Any) -> Any:
        popen_calls.append((list(args), bool(kwargs.get("shell", False))))
        return SimpleNamespace(pid=7777)

    with monkeypatch.context() as mp, caplog.at_level(logging.WARNING):
        mp.setattr(dl_mod.subprocess, "Popen", _fake_popen)
        launcher_a = dl_mod.DeckLauncher(
            deck_profile_dir=tmp_path / "profile",
            free_ram_mb_fn=lambda: 420.0,
            browser_finder_fn=lambda: r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            is_browser_running_fn=lambda: True,
            env=env_map,
        )
        res_a = launcher_a.launch_or_focus("http://127.0.0.1:8090/")

    assert res_a.mode == "path_a_shared"
    assert res_a.cdp_only_policy is True
    assert "--app=http://127.0.0.1:8090/" in res_a.args
    assert "--disable-gpu" not in res_a.args
    assert not any(a.startswith("--user-data-dir=") for a in res_a.args)
    assert popen_calls and popen_calls[0][1] is False

    excl = env_map["WINDOWS_MCP_EXCLUDE_PROCESSES"]
    for proc_name in ("notepad.exe", "chrome.exe", "msedge.exe", "sushi_pill.exe"):
        assert proc_name in excl.lower()
    assert any("660" in r.message or "path_a" in r.message.lower() for r in caplog.records)

    # Also verify build_windows_mcp_server_params propagates WINDOWS_MCP_EXCLUDE_PROCESSES
    with monkeypatch.context() as mp:
        mp.setenv("WINDOWS_MCP_EXCLUDE_PROCESSES", excl)
        params = build_windows_mcp_server_params("windows-mcp")
        assert params.env is not None
        assert params.env.get("WINDOWS_MCP_EXCLUDE_PROCESSES") == excl

    # 2. Missing Chrome and Edge falls back cleanly via default browser without crashing
    opened_urls: list[str] = []
    launcher_none = dl_mod.DeckLauncher(
        deck_profile_dir=tmp_path / "profile",
        free_ram_mb_fn=lambda: 900.0,
        browser_finder_fn=lambda: None,
        fallback_open_fn=lambda u: opened_urls.append(u) or True,
    )
    res_none = launcher_none.launch_or_focus("http://127.0.0.1:8090/")
    assert res_none.mode == "fallback_browser"
    assert opened_urls == ["http://127.0.0.1:8090/"]

    # 3. TrayController wires open_pwa -> launch_or_focus and quit/stop -> close_deck
    deck_events: list[tuple[str, str]] = []

    class _FakeDeck:
        def launch_or_focus(self, url: str) -> Any:
            deck_events.append(("launch", url))
            return None

        def close_deck(self) -> None:
            deck_events.append(("close", ""))

    tray = TrayController(
        headless=True,
        deck_launcher=_FakeDeck(),
        pwa_url="http://127.0.0.1:8090/",
    )
    tray.start()
    tray._handle_command("open_pwa")
    tray._handle_command("quit")
    tray.stop()
    assert ("launch", "http://127.0.0.1:8090/") in deck_events
    assert ("close", "") in deck_events


def test_slice3_deck_launcher_partial_failure_cleans_handles_and_app_wiring(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Partial Job Object failure terminates process & frees handles; create_app wires Deck."""
    import sushi.presence.deck_launcher as dl_mod
    from sushi.core.config import SushiConfig
    from sushi.core.memory import MemoryStore
    from sushi.server.app import create_app

    closed: list[int] = []
    terminated: list[int] = []

    def _create_proc(args: tuple[Any, ...]) -> int:
        pi = args[9]._obj
        pi.hProcess = 8101
        pi.hThread = 8102
        pi.dwProcessId = 9999
        return 1

    k32_fail = SimpleNamespace(
        GlobalMemoryStatusEx=_Win32SpyFn(
            "GlobalMemoryStatusEx",
            lambda a: setattr(a[0]._obj, "ullAvailPhys", 900 * 1024 * 1024) or 1,
        ),
        CreateProcessW=_Win32SpyFn("CreateProcessW", _create_proc),
        CreateJobObjectW=_Win32SpyFn("CreateJobObjectW", 8103),
        SetInformationJobObject=_Win32SpyFn("SetInformationJobObject", 1),
        AssignProcessToJobObject=_Win32SpyFn("AssignProcessToJobObject", 0),  # Fail!
        ResumeThread=_Win32SpyFn("ResumeThread", 1),
        TerminateProcess=_Win32SpyFn(
            "TerminateProcess", lambda a: terminated.append(int(a[0])) or 1
        ),
        GetExitCodeProcess=_Win32SpyFn("GetExitCodeProcess", 0),
        CloseHandle=_Win32SpyFn("CloseHandle", lambda a: closed.append(int(a[0])) or 1),
    )

    opened_fallback: list[str] = []
    with monkeypatch.context() as mp:
        mp.setattr(dl_mod, "_IS_WIN", True)
        launcher = dl_mod.DeckLauncher(
            deck_profile_dir=tmp_path / "p",
            browser_finder_fn=lambda: str(tmp_path / "chrome.exe"),
            fallback_open_fn=lambda u: opened_fallback.append(u) or True,
            kernel32=k32_fail,
        )
        res = launcher.launch_or_focus("http://127.0.0.1:8090/")
    assert res.mode == "fallback_browser"
    assert opened_fallback == ["http://127.0.0.1:8090/"]
    assert 8101 in terminated
    assert {8101, 8102, 8103}.issubset(set(closed))

    # create_app closes injected deck_launcher during lifespan teardown
    cfg_dir = tmp_path / "cfg"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("Sushi", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("Owner", encoding="utf-8")
    mem = MemoryStore(data_dir=tmp_path / "data", config_dir=cfg_dir, root_dir=tmp_path)
    deck_calls: list[str] = []

    class _AppDeck:
        def launch_or_focus(self, url: str) -> Any:
            deck_calls.append(f"launch:{url}")
            return None

        def close_deck(self) -> None:
            deck_calls.append("close")

    try:
        from fastapi.testclient import TestClient

        cfg = SushiConfig(
            data_dir=tmp_path / "data",
            config_dir=cfg_dir,
            app_secret="gate5-deck-secret",
            tray_enabled=False,
            wake_enabled=False,
            cron_enabled=False,
        )
        app = create_app(cfg, memory=mem, deck_launcher=_AppDeck())
        with TestClient(app):
            app.state.tray_controller._handle_command("open_pwa")
        assert "launch:http://127.0.0.1:8090/" in deck_calls
        assert "close" in deck_calls
    finally:
        mem.close()


def test_slice4_presence_static_architecture_and_constants_audit() -> None:
    """Static audit bans D3D11/DirectComposition/WebView2/Qt/Tk/pystray/SC_MOVE/--disable-gpu."""
    import ast

    import sushi.presence.deck_launcher as dl_mod
    import sushi.presence.pill as pill_mod
    import sushi.presence.red_modal as modal_mod

    repo_root = Path(__file__).resolve().parent.parent
    presence_dir = repo_root / "src" / "sushi" / "presence"
    banned_tokens = (
        "d3d11",
        "dxgi",
        "dcomp",
        "directcomposition",
        "webview2",
        "pyside6",
        "pyqt",
        "tkinter",
        "pystray",
        "sc_move",
    )

    def _is_docstring(parent: ast.AST | None, node: ast.Expr) -> bool:
        return (
            isinstance(parent, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
            and bool(parent.body)
            and parent.body[0] is node
        )

    for py_file in sorted(presence_dir.glob("*.py")):
        src = py_file.read_text(encoding="utf-8")
        tree = ast.parse(src, filename=str(py_file))

        # Attach parent pointers so docstrings are skipped without masking code constants/imports
        parents: dict[int, ast.AST] = {}
        for parent in ast.walk(tree):
            for child in ast.iter_child_nodes(parent):
                parents[id(child)] = parent

        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    low = alias.name.lower()
                    assert not any(b in low for b in banned_tokens), (
                        f"Banned import '{alias.name}' in {py_file.name}"
                    )
            elif isinstance(node, ast.ImportFrom):
                mod = (node.module or "").lower()
                assert not any(b in mod for b in banned_tokens), (
                    f"Banned from-import '{node.module}' in {py_file.name}"
                )
            elif isinstance(node, ast.Name):
                assert not any(b in node.id.lower() for b in banned_tokens), (
                    f"Banned symbol '{node.id}' in {py_file.name}"
                )
            elif isinstance(node, ast.Attribute):
                assert not any(b in node.attr.lower() for b in banned_tokens), (
                    f"Banned attribute '{node.attr}' in {py_file.name}"
                )
            elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                parent = parents.get(id(node))
                if isinstance(parent, ast.Expr) and _is_docstring(parents.get(id(parent)), parent):
                    continue
                low_s = node.value.lower()
                assert not any(b in low_s for b in banned_tokens), (
                    f"Banned string '{node.value}' in {py_file.name}"
                )

    deck_src = (presence_dir / "deck_launcher.py").read_text(encoding="utf-8").lower()
    assert "--disable-gpu" not in deck_src

    # Verify required Win32 hardening constants are properly defined
    assert pill_mod.WDA_EXCLUDEFROMCAPTURE == 0x00000011
    assert modal_mod.WDA_EXCLUDEFROMCAPTURE == 0x00000011
    assert modal_mod.LLKHF_INJECTED == 0x10
    assert modal_mod.LLMHF_INJECTED == 0x01
    assert dl_mod.CREATE_SUSPENDED == 0x00000004
    assert dl_mod.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE == 0x00002000

    # Verify RegisterClassExW uses c_void_p consistently across all Win32 presence/overlay files
    for mod_path in (
        presence_dir / "tray.py",
        presence_dir / "pill.py",
        presence_dir / "red_modal.py",
        repo_root / "src" / "sushi" / "body" / "consent_overlay.py",
    ):
        txt = mod_path.read_text(encoding="utf-8")
        assert "RegisterClassExW.argtypes = [ctypes.c_void_p]" in txt


def test_def16_pill_wda_suppresses_expected_nonfatal_noise_and_logs_genuine_failures(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """DEF-16: Expected non-fatal WDA rejections log DEBUG; genuine failures log WARNING."""
    import sushi.presence.pill as pill_mod
    from sushi.presence.tray import PresenceState

    # Case 1: Expected non-fatal Win32 error (8 = ERROR_NOT_ENOUGH_MEMORY) -> zero WARNING spam,
    # and succeeds cleanly on render_pill retry once DWM surface is presented.
    windll_nonfatal, st_nf = _make_pill_windll_mock(wda_exclude_ok=False, wda_monitor_ok=False)
    err_code = [8]
    windll_nonfatal.kernel32.GetLastError = _Win32SpyFn("GetLastError", lambda _a: err_code[0])
    with monkeypatch.context() as mp, caplog.at_level(logging.DEBUG, logger="sushi.presence.pill"):
        mp.setattr(pill_mod, "_IS_WIN", True)
        mp.setattr(pill_mod.ctypes, "windll", windll_nonfatal, raising=False)
        backend = pill_mod._Win32PillBackend()
        hwnd = backend.create_pill_window(
            pill_mod.PILL_EX_STYLE_IDLE,
            260,
            44,
            lambda _t: None,
            lambda: None,
            lambda: None,
            lambda: None,
            "ctrl+alt+s",
        )
        assert not any(rec.levelno >= logging.WARNING for rec in caplog.records)
        # Simulate DWM becoming ready on first render: retry succeeds
        st_nf["wda_calls"].clear()
        orig_wda = windll_nonfatal.user32.SetWindowDisplayAffinity
        new_wda = _Win32SpyFn(
            "SetWindowDisplayAffinity",
            lambda a: (st_nf["wda_calls"].append((int(a[0]), int(a[1]))), 1)[1],
        )
        new_wda.argtypes = orig_wda.argtypes
        new_wda.restype = orig_wda.restype
        windll_nonfatal.user32.SetWindowDisplayAffinity = new_wda
        backend.render_pill(hwnd, PresenceState.IDLE, "Ready", False, 1.0)
        assert st_nf["wda_calls"] == [(hwnd, pill_mod.WDA_EXCLUDEFROMCAPTURE)]
        backend.destroy_pill_window(hwnd)

    # Case 2: Genuine unexpected Win32 error (e.g. 9999) when both fail -> logs WARNING with code
    caplog.clear()
    windll_gen, _ = _make_pill_windll_mock(wda_exclude_ok=False, wda_monitor_ok=False)
    windll_gen.kernel32.GetLastError = _Win32SpyFn("GetLastError", lambda _a: 9999)
    with (
        monkeypatch.context() as mp,
        caplog.at_level(logging.WARNING, logger="sushi.presence.pill"),
    ):
        mp.setattr(pill_mod, "_IS_WIN", True)
        mp.setattr(pill_mod.ctypes, "windll", windll_gen, raising=False)
        backend_gen = pill_mod._Win32PillBackend()
        hwnd_gen = backend_gen.create_pill_window(
            pill_mod.PILL_EX_STYLE_IDLE,
            260,
            44,
            lambda _t: None,
            lambda: None,
            lambda: None,
            lambda: None,
            "ctrl+alt+s",
        )
        assert any(
            rec.levelno >= logging.WARNING and "9999" in rec.getMessage()
            for rec in caplog.records
        )
        backend_gen.destroy_pill_window(hwnd_gen)
