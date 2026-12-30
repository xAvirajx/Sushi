"""Stage 15 Slice 1 tests: Rust UIA background action primitives (`sushi_native.uia_actions`)."""

from __future__ import annotations

import ctypes
import sys
import threading
import time
from ctypes import wintypes
from typing import Any

import pytest

REQUIRED_ERROR_CODES = frozenset(
    {
        "ElementNotFound",
        "PatternUnsupported",
        "ElementDisabled",
        "Timeout",
    }
)


def _spawn_hidden_uia_window() -> tuple[int, int, threading.Thread, dict[str, int]]:
    """Create a click-through alpha=1 Win32 window with GetMessageW loop (no focus steal)."""
    u32 = ctypes.windll.user32
    k32 = ctypes.windll.kernel32
    ready = threading.Event()
    state: dict[str, int] = {"hwnd": 0, "tid": 0, "invoked": 0}

    def _run() -> None:
        ws_popup = 0x80000000
        ws_visible = 0x10000000
        ws_child = 0x40000000
        ws_disabled = 0x08000000
        ws_ex_layered = 0x00080000
        ws_ex_toolwindow = 0x00000080
        ws_ex_noactivate = 0x08000000
        ws_ex_transparent = 0x00000020
        bs_autocheckbox = 0x00000003
        wm_destroy = 0x0002
        wm_command = 0x0111
        lwa_alpha = 0x00000002

        wndproc_t = ctypes.WINFUNCTYPE(
            ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
        )

        class WndClassExW(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.UINT),
                ("style", wintypes.UINT),
                ("lpfnWndProc", wndproc_t),
                ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int),
                ("hInstance", wintypes.HINSTANCE),
                ("hIcon", wintypes.HICON),
                ("hCursor", wintypes.HANDLE),
                ("hbrBackground", wintypes.HBRUSH),
                ("lpszMenuName", wintypes.LPCWSTR),
                ("lpszClassName", wintypes.LPCWSTR),
                ("hIconSm", wintypes.HICON),
            ]

        u32.DefWindowProcW.argtypes = [
            wintypes.HWND,
            wintypes.UINT,
            wintypes.WPARAM,
            wintypes.LPARAM,
        ]
        u32.DefWindowProcW.restype = ctypes.c_ssize_t
        u32.RegisterClassExW.argtypes = [ctypes.c_void_p]
        u32.RegisterClassExW.restype = wintypes.ATOM
        u32.UnregisterClassW.argtypes = [wintypes.LPCWSTR, wintypes.HINSTANCE]
        u32.UnregisterClassW.restype = wintypes.BOOL
        u32.CreateWindowExW.argtypes = [
            wintypes.DWORD,
            wintypes.LPCWSTR,
            wintypes.LPCWSTR,
            wintypes.DWORD,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.HWND,
            wintypes.HMENU,
            wintypes.HINSTANCE,
            wintypes.LPVOID,
        ]
        u32.CreateWindowExW.restype = wintypes.HWND
        u32.SetLayeredWindowAttributes.argtypes = [
            wintypes.HWND,
            wintypes.COLORREF,
            wintypes.BYTE,
            wintypes.DWORD,
        ]
        u32.SetLayeredWindowAttributes.restype = wintypes.BOOL
        u32.GetMessageW.argtypes = [
            ctypes.POINTER(wintypes.MSG),
            wintypes.HWND,
            wintypes.UINT,
            wintypes.UINT,
        ]
        u32.GetMessageW.restype = ctypes.c_int
        u32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
        u32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
        u32.DispatchMessageW.restype = ctypes.c_ssize_t
        u32.PostQuitMessage.argtypes = [ctypes.c_int]
        u32.DestroyWindow.argtypes = [wintypes.HWND]
        u32.DestroyWindow.restype = wintypes.BOOL
        k32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        k32.GetModuleHandleW.restype = wintypes.HMODULE
        k32.GetCurrentThreadId.argtypes = []
        k32.GetCurrentThreadId.restype = wintypes.DWORD

        def _wndproc(hwnd: int, msg: int, wparam: int, lparam: int) -> int:
            if msg == wm_command and (int(wparam) & 0xFFFF) == 2001:
                state["invoked"] += 1
                return 0
            if msg == wm_destroy:
                u32.PostQuitMessage(0)
                return 0
            return int(u32.DefWindowProcW(hwnd, msg, wparam, lparam))

        tid = int(k32.GetCurrentThreadId())
        state["tid"] = tid
        hinst = k32.GetModuleHandleW(None)
        cls_name = f"SushiStage15UiaActions_{tid}"
        cb = wndproc_t(_wndproc)
        wc = WndClassExW(
            cbSize=ctypes.sizeof(WndClassExW),
            lpfnWndProc=cb,
            hInstance=hinst,
            lpszClassName=cls_name,
        )
        u32.RegisterClassExW(ctypes.byref(wc))

        hwnd = int(
            u32.CreateWindowExW(
                ws_ex_layered | ws_ex_toolwindow | ws_ex_noactivate | ws_ex_transparent,
                cls_name,
                "Stage15UiaTest",
                ws_popup | ws_visible,
                10,
                10,
                280,
                180,
                None,
                None,
                hinst,
                None,
            )
            or 0
        )
        if hwnd:
            u32.SetLayeredWindowAttributes(hwnd, 0, 1, lwa_alpha)
            u32.CreateWindowExW(
                0,
                "BUTTON",
                "ActionBtn",
                ws_child | ws_visible,
                10,
                10,
                100,
                30,
                hwnd,
                2001,
                hinst,
                None,
            )
            u32.CreateWindowExW(
                0,
                "BUTTON",
                "DisabledBtn",
                ws_child | ws_visible | ws_disabled,
                120,
                10,
                100,
                30,
                hwnd,
                2002,
                hinst,
                None,
            )
            u32.CreateWindowExW(
                0,
                "BUTTON",
                "ToggleBox",
                ws_child | ws_visible | bs_autocheckbox,
                10,
                50,
                120,
                30,
                hwnd,
                2003,
                hinst,
                None,
            )
            u32.CreateWindowExW(
                0,
                "EDIT",
                "",
                ws_child | ws_visible,
                10,
                90,
                200,
                30,
                hwnd,
                2004,
                hinst,
                None,
            )
        state["hwnd"] = hwnd
        ready.set()

        msg = wintypes.MSG()
        while u32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message == 0x8001:  # custom shutdown
                u32.DestroyWindow(hwnd)
                continue
            u32.TranslateMessage(ctypes.byref(msg))
            u32.DispatchMessageW(ctypes.byref(msg))
        u32.UnregisterClassW(cls_name, hinst)

    thread = threading.Thread(target=_run, name="stage15-uia-actions-wnd", daemon=True)
    thread.start()
    assert ready.wait(timeout=3.0)
    assert state["hwnd"] > 0
    return state["hwnd"], state["tid"], thread, state


def test_uia_actions_submodule_and_primitives_exist() -> None:
    import sushi_native

    assert hasattr(sushi_native, "uia_actions"), "Missing sushi_native.uia_actions submodule"
    ua = sushi_native.uia_actions
    for fn_name in (
        "uia_invoke",
        "uia_set_value",
        "uia_toggle",
        "uia_select",
        "uia_scroll",
        "uia_expand_collapse",
        "uia_focus",
    ):
        assert callable(getattr(ua, fn_name, None)), f"Missing uia_actions.{fn_name}"
    assert hasattr(ua, "UiaActionResult")
    assert REQUIRED_ERROR_CODES.issubset(set(ua.ERROR_CODES))


def test_uia_actions_return_element_not_found_for_unknown_target() -> None:
    import sushi_native

    ua = sushi_native.uia_actions
    for call in (
        lambda: ua.uia_invoke(runtime_id=[99999999, 88888888], hwnd=0x7FFF_FFFF, timeout_ms=80),
        lambda: ua.uia_set_value(
            runtime_id=[99999999, 88888888], value="hello", hwnd=0x7FFF_FFFF, timeout_ms=80
        ),
        lambda: ua.uia_toggle(runtime_id=[99999999, 88888888], hwnd=0x7FFF_FFFF, timeout_ms=80),
        lambda: ua.uia_select(runtime_id=[99999999, 88888888], hwnd=0x7FFF_FFFF, timeout_ms=80),
        lambda: ua.uia_scroll(
            runtime_id=[99999999, 88888888],
            direction="down",
            amount=1,
            hwnd=0x7FFF_FFFF,
            timeout_ms=80,
        ),
        lambda: ua.uia_expand_collapse(
            runtime_id=[99999999, 88888888],
            action="expand",
            hwnd=0x7FFF_FFFF,
            timeout_ms=80,
        ),
        lambda: ua.uia_focus(runtime_id=[99999999, 88888888], hwnd=0x7FFF_FFFF, timeout_ms=80),
    ):
        res = call()
        assert res.ok is False
        assert res.error_code == "ElementNotFound"
        as_dict = res.to_dict()
        assert as_dict["ok"] is False
        assert as_dict["error_code"] == "ElementNotFound"


def test_uia_actions_empty_lookup_keys_returns_element_not_found() -> None:
    import sushi_native

    res = sushi_native.uia_actions.uia_invoke(
        runtime_id=[], hwnd=None, automation_id="", timeout_ms=50
    )
    assert res.ok is False
    assert res.error_code == "ElementNotFound"


def test_uia_actions_validate_scroll_and_expand_arguments() -> None:
    import sushi_native

    ua = sushi_native.uia_actions
    with pytest.raises(ValueError):
        ua.uia_scroll(runtime_id=[1, 2], direction="diagonal", amount=1)
    with pytest.raises(ValueError):
        ua.uia_expand_collapse(runtime_id=[1, 2], action="explode")


@pytest.mark.skipif(sys.platform != "win32", reason="Windows UIA COM requires Windows")
def test_uia_actions_live_win32_background_patterns_without_cursor_move() -> None:
    import sushi_native

    u32 = ctypes.windll.user32
    u32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
    u32.GetCursorPos.restype = wintypes.BOOL
    u32.PostThreadMessageW.argtypes = [
        wintypes.DWORD,
        wintypes.UINT,
        wintypes.WPARAM,
        wintypes.LPARAM,
    ]
    u32.PostThreadMessageW.restype = wintypes.BOOL

    ua = sushi_native.uia_actions
    ut = sushi_native.uia_tree
    hwnd, tid, thread, state = _spawn_hidden_uia_window()
    try:
        pt_before = wintypes.POINT()
        u32.GetCursorPos(ctypes.byref(pt_before))

        snap = ut.extract_uia_tree(hwnd=hwnd, timeout_ms=1000)
        btn: Any = next((c for c in snap.controls if c.name == "ActionBtn"), None)
        assert btn is not None

        inv_res = ua.uia_invoke(runtime_id=btn.runtime_id, hwnd=hwnd, timeout_ms=1000)
        assert inv_res.ok is True
        deadline = time.monotonic() + 2.0
        while state["invoked"] < 1 and time.monotonic() < deadline:
            time.sleep(0.01)
        assert state["invoked"] == 1

        unsup = ua.uia_toggle(runtime_id=btn.runtime_id, hwnd=hwnd, timeout_ms=1000)
        assert unsup.ok is False
        assert unsup.error_code == "PatternUnsupported"

        dis = ua.uia_invoke(hwnd=hwnd, automation_id="2002", timeout_ms=1000)
        assert dis.ok is False
        assert dis.error_code == "ElementDisabled"

        tog = ua.uia_toggle(hwnd=hwnd, automation_id="2003", timeout_ms=1000)
        assert tog.ok is True
        assert tog.state == "On"

        val = ua.uia_set_value(
            hwnd=hwnd, automation_id="2004", value="Background Typed", timeout_ms=1000
        )
        assert val.ok is True

        pt_after = wintypes.POINT()
        u32.GetCursorPos(ctypes.byref(pt_after))
        assert (pt_before.x, pt_before.y) == (pt_after.x, pt_after.y)
    finally:
        u32.PostThreadMessageW(tid, 0x8001, 0, 0)
        thread.join(timeout=2.0)
