"""Red-first TDD tests for Phase 6A Wave 2 PresencePill integrations (FocusGuard + Undo)."""

from __future__ import annotations

import ctypes
from types import SimpleNamespace
from typing import Any

import pytest

from sushi.body.focus_guard import QUNS_ACCEPTS_NOTIFICATIONS, FocusGuard
from sushi.body.undo_journal import UndoJournal
from sushi.presence.tray import PresenceState


class _SpyFn:
    """Strict callable mock enforcing Win32 argtypes/arity."""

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


def _make_win32_pill_mock() -> tuple[Any, dict[str, Any]]:
    state: dict[str, Any] = {
        "wndproc": None,
        "hotkeys": [],
        "unregistered": [],
        "dib_pixels": bytearray(),
        "dib_size": (0, 0),
        "create_count": 0,
    }
    dib_buf_holder: list[ctypes.Array[ctypes.c_uint8]] = []

    def _reg_class(args: tuple[Any, ...]) -> int:
        state["wndproc"] = args[0]._obj.lpfnWndProc
        return 1

    def _create_win(_args: tuple[Any, ...]) -> int:
        state["create_count"] += 1
        return 1001 if state["create_count"] == 1 else 1002

    def _reg_hotkey(args: tuple[Any, ...]) -> int:
        state["hotkeys"].append((int(args[0]), int(args[1]), int(args[2]), int(args[3])))
        return 1

    def _unreg_hotkey(args: tuple[Any, ...]) -> int:
        state["unregistered"].append((int(args[0]), int(args[1])))
        return 1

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

    def _update_or_blit(args: tuple[Any, ...]) -> int:
        del args
        if dib_buf_holder:
            state["dib_pixels"] = bytearray(dib_buf_holder[0])
        return 1

    u32 = SimpleNamespace(
        RegisterClassExW=_SpyFn("RegisterClassExW", _reg_class),
        UnregisterClassW=_SpyFn("UnregisterClassW", 1),
        CreateWindowExW=_SpyFn("CreateWindowExW", _create_win),
        DefWindowProcW=_SpyFn("DefWindowProcW", 0),
        ShowWindow=_SpyFn("ShowWindow", 1),
        GetWindowLongPtrW=_SpyFn("GetWindowLongPtrW", 0),
        SetWindowLongPtrW=_SpyFn("SetWindowLongPtrW", 0),
        SetWindowPos=_SpyFn("SetWindowPos", 1),
        GetForegroundWindow=_SpyFn("GetForegroundWindow", 0),
        GetWindowThreadProcessId=_SpyFn("GetWindowThreadProcessId", 0),
        AttachThreadInput=_SpyFn("AttachThreadInput", 1),
        SetForegroundWindow=_SpyFn("SetForegroundWindow", 1),
        SetFocus=_SpyFn("SetFocus", 1),
        GetWindowTextLengthW=_SpyFn("GetWindowTextLengthW", 0),
        GetWindowTextW=_SpyFn("GetWindowTextW", 0),
        SetWindowTextW=_SpyFn("SetWindowTextW", 1),
        RegisterHotKey=_SpyFn("RegisterHotKey", _reg_hotkey),
        UnregisterHotKey=_SpyFn("UnregisterHotKey", _unreg_hotkey),
        GetMessageW=_SpyFn("GetMessageW", 0),
        TranslateMessage=_SpyFn("TranslateMessage", 1),
        DispatchMessageW=_SpyFn("DispatchMessageW", 0),
        PostMessageW=_SpyFn("PostMessageW", 1),
        PostQuitMessage=_SpyFn("PostQuitMessage", None),
        DestroyWindow=_SpyFn("DestroyWindow", 1),
        GetSystemMetrics=_SpyFn("GetSystemMetrics", 1920),
        GetDC=_SpyFn("GetDC", 1),
        ReleaseDC=_SpyFn("ReleaseDC", 1),
        UpdateLayeredWindow=_SpyFn("UpdateLayeredWindow", _update_or_blit),
        SetLayeredWindowAttributes=_SpyFn("SetLayeredWindowAttributes", 1),
        SetWindowDisplayAffinity=_SpyFn("SetWindowDisplayAffinity", 1),
        LoadCursorW=_SpyFn("LoadCursorW", 1),
        SetCursor=_SpyFn("SetCursor", 1),
    )
    g32 = SimpleNamespace(
        CreateCompatibleDC=_SpyFn("CreateCompatibleDC", 1),
        DeleteDC=_SpyFn("DeleteDC", 1),
        CreateDIBSection=_SpyFn("CreateDIBSection", _create_dib),
        SelectObject=_SpyFn("SelectObject", 1),
        DeleteObject=_SpyFn("DeleteObject", 1),
        BitBlt=_SpyFn("BitBlt", _update_or_blit),
    )
    k32 = SimpleNamespace(
        GetModuleHandleW=_SpyFn("GetModuleHandleW", 1),
        GetCurrentThreadId=_SpyFn("GetCurrentThreadId", 1),
        GetLastError=_SpyFn("GetLastError", 0),
    )
    return SimpleNamespace(user32=u32, gdi32=g32, kernel32=k32), state


def test_pill_focus_guard_suppresses_non_urgent_overlays_and_toggles_override() -> None:
    """PresencePill suppresses non-urgent overlay updates during FocusGuard and toggles cleanly."""
    from sushi.presence.pill import PresencePill, _HeadlessPillBackend

    guard = FocusGuard(
        notification_state_fn=lambda: QUNS_ACCEPTS_NOTIFICATIONS,
        window_list_fn=lambda: [],
        process_names_fn=lambda: [],
        media_active_fn=lambda: (False, None),
    )
    toggled_events: list[bool] = []
    backend = _HeadlessPillBackend()
    pill = PresencePill(
        backend=backend,
        focus_guard=guard,
        on_focus_toggle=lambda quiet: toggled_events.append(quiet),
    )
    try:
        assert pill.focus_guard is guard
        assert pill.focus_status()["is_quiet"] is False

        # Normal overlay render works when not quiet
        pill.show_state(PresenceState.THINKING, "Working...")
        assert backend.state == PresenceState.THINKING
        assert backend.label == "Working..."

        # Enable quiet mode via pill toggle -> backend & status reflect quiet
        assert pill.toggle_focus_guard() is True
        assert guard.is_quiet is True
        assert backend.focus_quiet is True
        assert toggled_events == [True]
        assert pill.focus_status()["is_quiet"] is True

        # Non-urgent overlay updates & toasts are suppressed (not rendered to backend)
        pill.show_state(PresenceState.SPEAKING, "Non urgent reply")
        assert backend.label == "Working..."
        assert pill.show_toast("Reminder", "Stretch") is False
        assert guard.queued_count == 1

        # Urgent overlay & toast bypass suppression
        pill.show_state(PresenceState.APPROVAL_NEEDED, "Red Approval", urgent=True)
        assert backend.state == PresenceState.APPROVAL_NEEDED
        assert backend.label == "Red Approval"
        assert pill.show_toast("Security", "Gate check", urgent=True) is True

        # Clear manual override -> flush delivers queued toast
        assert pill.set_focus_guard_override(None) is False
        assert backend.focus_quiet is False
        flushed = pill.flush_queued_toasts()
        assert flushed == 1
        assert "Reminder" in backend.label
    finally:
        pill.close()


async def test_pill_undo_button_callback_and_undo_journal_integration() -> None:
    """PresencePill triggers on_undo or UndoJournal.undo_last() via trigger_undo/async."""
    from sushi.presence.pill import PresencePill, _HeadlessPillBackend

    undo_calls: list[str] = []
    backend = _HeadlessPillBackend()
    pill_cb = PresencePill(backend=backend, on_undo=lambda: undo_calls.append("cb_undo"))
    try:
        pill_cb.trigger_undo()
        assert undo_calls == ["cb_undo"]
    finally:
        pill_cb.close()

    # Real UndoJournal integration
    backspaces: list[int] = []
    journal = UndoJournal(
        get_foreground_window_fn=lambda: (42, "Notepad"),
        send_backspaces_fn=lambda n: backspaces.append(n),
    )
    journal.record(
        action_type="send_win32_text",
        hwnd=42,
        window_title="Notepad",
        inverse_payload={"char_count": 5, "text": "hello"},
    )
    pill_j = PresencePill(backend=_HeadlessPillBackend(), undo_journal=journal)
    try:
        assert pill_j.undo_journal is journal
        res = await pill_j.trigger_undo_async()
        assert res is not None and res.ok is True
        assert backspaces == [5]

        # Sync trigger_undo also works even when called inside an active loop
        journal.record(
            action_type="send_win32_text",
            hwnd=42,
            window_title="Notepad",
            inverse_payload={"char_count": 3, "text": "bye"},
        )
        res2 = pill_j.trigger_undo()
        assert res2 is not None and res2.ok is True
        assert backspaces == [5, 3]
    finally:
        pill_j.close()


def test_win32_pill_backend_undo_focus_chips_and_ctrl_shift_z_hotkey(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """_Win32PillBackend registers Ctrl+Shift+Z hotkey and inline Undo/Focus chips."""
    import sushi.presence.pill as pill_mod

    assert pill_mod.VK_Z == 0x5A
    assert pill_mod.CMD_PILL_UNDO == 1006
    assert pill_mod.CMD_PILL_FOCUS == 1007

    windll, st = _make_win32_pill_mock()
    undo_hits: list[str] = []
    focus_hits: list[str] = []
    hotkey_hits: list[str] = []

    with monkeypatch.context() as mp:
        mp.setattr(pill_mod, "_IS_WIN", True)
        mp.setattr(pill_mod.ctypes, "windll", windll, raising=False)
        backend = pill_mod._Win32PillBackend()
        backend.set_on_undo(lambda: undo_hits.append("undo"), hotkey="ctrl+shift+z")
        backend.set_on_focus_toggle(lambda: focus_hits.append("focus"))
        hwnd = backend.create_pill_window(
            pill_mod.PILL_EX_STYLE_IDLE,
            260,
            44,
            lambda _t: None,
            lambda: None,
            lambda: None,
            lambda: hotkey_hits.append("main_hotkey"),
            "ctrl+alt+s",
        )
        wndproc = st["wndproc"]
        assert wndproc is not None

        # Ctrl+Shift+Z hotkey registered alongside main hotkey
        expected_undo_mod = pill_mod.MOD_CONTROL | pill_mod.MOD_SHIFT
        assert (hwnd, backend._UNDO_HOTKEY_ID, expected_undo_mod, pill_mod.VK_Z) in st["hotkeys"]
        assert (
            hwnd,
            backend._HOTKEY_ID,
            pill_mod.MOD_CONTROL | pill_mod.MOD_ALT,
            ord("S"),
        ) in st["hotkeys"]

        # WM_HOTKEY for Undo & Main hotkey both dispatch without conflict
        assert wndproc(hwnd, pill_mod.WM_HOTKEY, backend._UNDO_HOTKEY_ID, 0) == 0
        assert undo_hits == ["undo"]
        assert wndproc(hwnd, pill_mod.WM_HOTKEY, backend._HOTKEY_ID, 0) == 0
        assert hotkey_hits == ["main_hotkey"]

        # WM_COMMAND dispatches CMD_PILL_UNDO and CMD_PILL_FOCUS
        assert wndproc(hwnd, pill_mod.WM_COMMAND, pill_mod.CMD_PILL_UNDO, 0) == 0
        assert wndproc(hwnd, pill_mod.WM_COMMAND, pill_mod.CMD_PILL_FOCUS, 0) == 0
        assert undo_hits == ["undo", "undo"]
        assert focus_hits == ["focus"]

        # Render draws Undo & Focus chips and click hit-testing works
        backend.set_focus_guard_display(True)
        backend.render_pill(hwnd, PresenceState.IDLE, "Ready", False, 1.0)
        undo_rect = backend.get_undo_rect(hwnd)
        focus_rect = backend.get_focus_rect(hwnd)
        assert undo_rect is not None
        assert focus_rect is not None

        ux = (undo_rect[0] + undo_rect[2]) // 2
        uy = (undo_rect[1] + undo_rect[3]) // 2
        assert backend.hit_test_undo(hwnd, ux, uy) is True
        lparam_undo = (uy << 16) | (ux & 0xFFFF)
        assert wndproc(hwnd, pill_mod.WM_LBUTTONDOWN, 0, lparam_undo) == 0
        assert wndproc(hwnd, pill_mod.WM_LBUTTONUP, 0, lparam_undo) == 0
        assert len(undo_hits) == 3

        fx = (focus_rect[0] + focus_rect[2]) // 2
        fy = (focus_rect[1] + focus_rect[3]) // 2
        assert backend.hit_test_focus(hwnd, fx, fy) is True
        lparam_focus = (fy << 16) | (fx & 0xFFFF)
        assert wndproc(hwnd, pill_mod.WM_LBUTTONDOWN, 0, lparam_focus) == 0
        assert wndproc(hwnd, pill_mod.WM_LBUTTONUP, 0, lparam_focus) == 0
        assert len(focus_hits) == 2

        backend.destroy_pill_window(hwnd)
        assert (hwnd, backend._UNDO_HOTKEY_ID) in st["unregistered"]
