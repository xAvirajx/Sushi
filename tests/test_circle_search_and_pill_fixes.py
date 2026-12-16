"""Red-first TDD tests for Issue 2 (64-bit ctypes) and Issue 3 (PresencePill responsiveness)."""

from __future__ import annotations

import ctypes
import sys
import threading
import time
from ctypes import wintypes
from types import SimpleNamespace
from typing import Any

import pytest

from sushi.presence import circle_search
from sushi.presence.pill import (
    PresencePill,
    PresenceState,
    _Win32PillBackend,
)


def test_circle_capture_handles_64bit_gdi_handles_without_overflow(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Handles > 0x7FFFFFFF (typical 64-bit Windows HDC/HBITMAP) must never raise OverflowError."""
    if sys.platform != "win32":
        pytest.skip("Win32 ctypes test only runs on Windows")

    big_hdc = 0xFFFFFFFF90011234
    big_mem_dc = 0xFFFFFFFF90025678
    big_hbmp = 0xFFFFFFFF90039ABC
    big_old = 0xFFFFFFFF9004DEF0

    def _mk_fn(ret: Any, *, validate_c_int_if_unbound: bool = True) -> Any:
        class _Fn:
            argtypes: list[Any] | None = None
            restype: Any = None

            def __call__(self, *args: Any) -> Any:
                # Simulate Python ctypes default c_int coercion when argtypes is omitted!
                if self.argtypes is None and validate_c_int_if_unbound:
                    for idx, a in enumerate(args):
                        if isinstance(a, int) and (a > 0x7FFFFFFF or a < -0x80000000):
                            raise ctypes.ArgumentError(
                                f"argument {idx + 1}: OverflowError: int too long to convert"
                            )
                return ret

        return _Fn()

    fake_u32 = SimpleNamespace(
        GetSystemMetrics=_mk_fn(64, validate_c_int_if_unbound=False),
        GetCursorPos=_mk_fn(0, validate_c_int_if_unbound=False),
        GetDC=_mk_fn(big_hdc, validate_c_int_if_unbound=False),
        ReleaseDC=_mk_fn(1),
    )
    fake_g32 = SimpleNamespace(
        CreateCompatibleDC=_mk_fn(big_mem_dc),
        CreateCompatibleBitmap=_mk_fn(big_hbmp),
        SelectObject=_mk_fn(big_old),
        BitBlt=_mk_fn(1),
        GetDIBits=_mk_fn(64),
        DeleteObject=_mk_fn(1),
        DeleteDC=_mk_fn(1),
    )
    fake_k32 = SimpleNamespace(
        GetModuleHandleW=_mk_fn(0x10000000, validate_c_int_if_unbound=False),
    )

    monkeypatch.setattr(
        circle_search.ctypes,
        "windll",
        SimpleNamespace(user32=fake_u32, gdi32=fake_g32, kernel32=fake_k32),
    )
    img, bounds = circle_search._capture_active_monitor_image()
    try:
        assert img.size == (64, 64)
        assert bounds == (0, 0, 64, 64)
        assert fake_u32.GetDC.restype == wintypes.HDC
        assert fake_g32.CreateCompatibleBitmap.argtypes == [
            wintypes.HDC,
            ctypes.c_int,
            ctypes.c_int,
        ]
        assert fake_g32.CreateCompatibleBitmap.restype == wintypes.HBITMAP
    finally:
        img.close()


def test_circle_capture_live_windows_smoke() -> None:
    """Real Windows _capture_active_monitor_image() succeeds without 64-bit ctypes errors."""
    if sys.platform != "win32":
        pytest.skip("Live desktop capture test runs on Windows")
    img, (left, top, w, h) = circle_search._capture_active_monitor_image()
    try:
        assert w > 0 and h > 0
        assert img.size == (w, h)
        assert img.mode == "RGB"
        assert isinstance(left, int) and isinstance(top, int)
    finally:
        img.close()


def test_circle_overlay_backend_binds_64bit_ctypes_types(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """_Win32CircleOverlayBackend binds explicit 64-bit argtypes/restypes at init."""
    if sys.platform != "win32":
        pytest.skip("Win32 ctypes test only runs on Windows")

    class _SpyFn:
        def __init__(self, ret: Any = 1) -> None:
            self.argtypes: Any = None
            self.restype: Any = None
            self.ret = ret

        def __call__(self, *_a: Any) -> Any:
            return self.ret

    u32 = SimpleNamespace(
        GetDC=_SpyFn(),
        ReleaseDC=_SpyFn(),
        UpdateLayeredWindow=_SpyFn(),
        RegisterClassExW=_SpyFn(),
        UnregisterClassW=_SpyFn(),
        CreateWindowExW=_SpyFn(),
        DefWindowProcW=_SpyFn(0),
        LoadCursorW=_SpyFn(0x12345),
        SetCursor=_SpyFn(0x12345),
    )
    g32 = SimpleNamespace(
        CreateCompatibleDC=_SpyFn(),
        CreateDIBSection=_SpyFn(),
        SelectObject=_SpyFn(),
        DeleteObject=_SpyFn(),
        DeleteDC=_SpyFn(),
    )
    k32 = SimpleNamespace(GetModuleHandleW=_SpyFn())

    monkeypatch.setattr(
        circle_search.ctypes,
        "windll",
        SimpleNamespace(user32=u32, gdi32=g32, kernel32=k32),
    )
    circle_search._Win32CircleOverlayBackend()
    assert g32.CreateDIBSection.restype == wintypes.HBITMAP
    assert u32.RegisterClassExW.restype == wintypes.ATOM
    assert u32.CreateWindowExW.restype == wintypes.HWND
    assert u32.LoadCursorW.restype == wintypes.HANDLE


def test_pill_sets_arrow_cursor_validates_paint_dispatches_async_and_hits_skydive(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """PresencePill sets IDC_ARROW, validates WM_PAINT, and never blocks UI pump."""
    if sys.platform != "win32":
        pytest.skip("Win32 pill test runs on Windows")

    from sushi.presence import pill as pill_mod

    state: dict[str, Any] = {
        "wndproc": None,
        "wc_hcursor": None,
        "set_cursors": [],
        "begin_paint": 0,
        "end_paint": 0,
        "skydive_clicks": 0,
        "circle_clicks": 0,
        "stop_clicks": 0,
        "capture_calls": 0,
    }

    class _SpyFn:
        def __init__(self, impl: Any) -> None:
            self.argtypes: Any = None
            self.restype: Any = None
            self._impl = impl

        def __call__(self, *args: Any) -> Any:
            return self._impl(*args)

    def _register_class(wc_ptr: Any) -> int:
        wc = wc_ptr._obj
        state["wndproc"] = wc.lpfnWndProc
        state["wc_hcursor"] = int(wc.hCursor or 0)
        return 1

    fake_u32 = SimpleNamespace(
        RegisterClassExW=_SpyFn(_register_class),
        UnregisterClassW=_SpyFn(lambda *_a: 1),
        CreateWindowExW=_SpyFn(lambda *a: 1001 if a[1] != "EDIT" else 1002),
        DefWindowProcW=_SpyFn(lambda *_a: 0),
        ShowWindow=_SpyFn(lambda *_a: 1),
        GetWindowLongPtrW=_SpyFn(lambda *_a: 0),
        SetWindowLongPtrW=_SpyFn(lambda *_a: 0),
        SetWindowPos=_SpyFn(lambda *_a: 1),
        GetForegroundWindow=_SpyFn(lambda: 0),
        GetWindowThreadProcessId=_SpyFn(lambda *_a: 1),
        AttachThreadInput=_SpyFn(lambda *_a: 1),
        SetForegroundWindow=_SpyFn(lambda *_a: 1),
        SetFocus=_SpyFn(lambda *_a: 1002),
        GetWindowTextLengthW=_SpyFn(lambda *_a: 0),
        GetWindowTextW=_SpyFn(lambda *_a: 0),
        SetWindowTextW=_SpyFn(lambda *_a: 1),
        RegisterHotKey=_SpyFn(lambda *_a: 1),
        UnregisterHotKey=_SpyFn(lambda *_a: 1),
        GetMessageW=_SpyFn(lambda *_a: 0),
        TranslateMessage=_SpyFn(lambda *_a: 1),
        DispatchMessageW=_SpyFn(lambda *_a: 0),
        PostMessageW=_SpyFn(lambda *_a: 1),
        PostQuitMessage=_SpyFn(lambda *_a: 0),
        DestroyWindow=_SpyFn(lambda *_a: 1),
        GetSystemMetrics=_SpyFn(lambda *_a: 1920),
        GetDC=_SpyFn(lambda *_a: 500),
        ReleaseDC=_SpyFn(lambda *_a: 1),
        UpdateLayeredWindow=_SpyFn(lambda *_a: 1),
        BeginPaint=_SpyFn(
            lambda *_a: state.__setitem__("begin_paint", state["begin_paint"] + 1) or 900
        ),
        EndPaint=_SpyFn(
            lambda *_a: state.__setitem__("end_paint", state["end_paint"] + 1) or 1
        ),
        FillRect=_SpyFn(lambda *_a: 1),
        GetCursorPos=_SpyFn(lambda *_a: 1),
        GetWindowRect=_SpyFn(lambda _h, rc: 1),
        SetCapture=_SpyFn(
            lambda *_a: state.__setitem__("capture_calls", state["capture_calls"] + 1) or 1001
        ),
        ReleaseCapture=_SpyFn(lambda *_a: 1),
        LoadCursorW=_SpyFn(
            lambda _hinst, cid: (
                0xABCD1234 if int(ctypes.cast(cid, ctypes.c_void_p).value or 0) == 32512 else 0
            )
        ),
        SetCursor=_SpyFn(lambda cur: state["set_cursors"].append(int(cur or 0)) or cur),
    )
    fake_g32 = SimpleNamespace(
        CreateCompatibleDC=_SpyFn(lambda *_a: 600),
        DeleteDC=_SpyFn(lambda *_a: 1),
        CreateDIBSection=_SpyFn(lambda *_a: 700),
        SelectObject=_SpyFn(lambda *_a: 800),
        DeleteObject=_SpyFn(lambda *_a: 1),
        CreateSolidBrush=_SpyFn(lambda *_a: 850),
    )
    fake_k32 = SimpleNamespace(
        GetModuleHandleW=_SpyFn(lambda *_a: 0x1000),
        GetCurrentThreadId=_SpyFn(lambda: 42),
    )
    monkeypatch.setattr(
        pill_mod.ctypes,
        "windll",
        SimpleNamespace(user32=fake_u32, gdi32=fake_g32, kernel32=fake_k32),
    )

    backend = _Win32PillBackend()
    done_ev = threading.Event()

    def _slow_skydive() -> None:
        time.sleep(0.25)
        state["skydive_clicks"] += 1
        done_ev.set()

    backend.set_on_stop(lambda: state.__setitem__("stop_clicks", state["stop_clicks"] + 1))
    backend.set_on_circle(lambda: state.__setitem__("circle_clicks", state["circle_clicks"] + 1))
    backend.set_on_skydive(_slow_skydive)

    hwnd = backend.create_pill_window(
        pill_mod.WS_EX_TOPMOST | pill_mod.WS_EX_NOACTIVATE,
        180,
        28,
        lambda _s: None,
        lambda: None,
        lambda: None,
        lambda: None,
        "ctrl+alt+s",
    )
    assert state["wc_hcursor"] == 0xABCD1234
    wndproc = state["wndproc"]
    assert wndproc is not None

    # Empty WM_PAINT runs BeginPaint + EndPaint (prevents 100% CPU wait-cursor starvation)
    backend._last_surface.pop(hwnd, None)
    assert wndproc(hwnd, pill_mod.WM_PAINT, 0, 0) == 0
    assert state["begin_paint"] == 1 and state["end_paint"] == 1

    # WM_SETCURSOR sets IDC_ARROW; WM_NCHITTEST returns HTCLIENT (1)
    assert wndproc(hwnd, pill_mod.WM_NCHITTEST, 0, 0) == 1
    assert wndproc(hwnd, pill_mod.WM_SETCURSOR, hwnd, 1) == 1
    assert 0xABCD1234 in state["set_cursors"]

    # Active pill renders Sky chip; clicks return fast and do not steal drag capture
    backend.render_pill(hwnd, PresenceState.LISTENING, "Listening", False, 1.0)
    sky_rect = backend.get_skydive_rect(hwnd)
    assert sky_rect is not None
    sx = (sky_rect[0] + sky_rect[2]) // 2
    sy = (sky_rect[1] + sky_rect[3]) // 2
    lparam_sky = ((sy & 0xFFFF) << 16) | (sx & 0xFFFF)

    # Pumped UI loop: LBUTTONDOWN on button skips drag capture, LBUTTONUP returns < 0.05s
    backend._pumping_loop = True
    t0 = time.monotonic()
    assert wndproc(hwnd, pill_mod.WM_LBUTTONDOWN, 0, lparam_sky) == 0
    assert state["capture_calls"] == 0
    assert wndproc(hwnd, pill_mod.WM_LBUTTONUP, 0, lparam_sky) == 0
    elapsed = time.monotonic() - t0
    assert elapsed < 0.08
    assert done_ev.wait(timeout=1.5)
    assert state["skydive_clicks"] == 1

    # WM_COMMAND routes pill action chips cleanly too
    assert wndproc(hwnd, pill_mod.WM_COMMAND, pill_mod.CMD_PILL_STOP, 0) == 0
    assert wndproc(hwnd, pill_mod.WM_COMMAND, pill_mod.CMD_PILL_CIRCLE, 0) == 0
    deadline = time.monotonic() + 1.5
    while time.monotonic() < deadline and (
        state["stop_clicks"] < 1 or state["circle_clicks"] < 1
    ):
        time.sleep(0.01)
    assert state["stop_clicks"] == 1
    assert state["circle_clicks"] == 1


def test_real_presence_pill_headless_and_button_wiring() -> None:
    """PresencePill exposes trigger_skydive and offline banner label cleanly."""
    hits: list[str] = []
    pill = PresencePill(
        headless=True,
        on_circle=lambda: hits.append("circle"),
        on_skydive=lambda: hits.append("skydive"),
        on_stop=lambda: hits.append("stop"),
    )
    pill.show_state(PresenceState.IDLE, "Offline Voice Fallback")
    pill.trigger_circle()
    pill.trigger_skydive()
    assert hits == ["circle", "skydive"]
    pill.close()
