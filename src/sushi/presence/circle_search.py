"""On-demand Win32 ctypes Freehand Circle-to-Search overlay (0 MB idle, zero GPU shaders)."""

from __future__ import annotations

import contextlib
import ctypes
import io
import logging
import sys
import threading
import time
from collections.abc import Callable, Sequence
from ctypes import wintypes
from dataclasses import dataclass
from typing import Any, Protocol

import numpy as np

from sushi.body.vision_grounding import (
    _SENSITIVE_WINDOW_RE,
    DEFAULT_MAX_IMAGE_BYTES,
    VisionPrivacyBlockedError,
)
from sushi.core.privacy_guard import PrivacyRouterGuard
from sushi.presence.pill import (
    _BITMAPINFO,
    _BITMAPINFOHEADER,
    _BLENDFUNCTION,
    _PAINTSTRUCT,
    _WNDCLASSEXW,
    AC_SRC_ALPHA,
    AC_SRC_OVER,
    ES_AUTOHSCROLL,
    LWA_ALPHA,
    SRCCOPY,
    SW_SHOW,
    ULW_ALPHA,
    VK_ESCAPE,
    VK_RETURN,
    WM_CLOSE,
    WM_DESTROY,
    WM_KEYDOWN,
    WM_LBUTTONDOWN,
    WM_LBUTTONUP,
    WM_MOUSEMOVE,
    WM_PAINT,
    WS_CHILD,
    WS_EX_LAYERED,
    WS_EX_TOOLWINDOW,
    WS_EX_TOPMOST,
    WS_POPUP,
    WS_VISIBLE,
    _premultiply_bgra,
    apply_window_capture_exclusion,
)

logger = logging.getLogger(__name__)

_IS_WIN = sys.platform == "win32"

WM_NCHITTEST = 0x0084
WM_SETCURSOR = 0x0020
WM_RBUTTONUP = 0x0205
WM_COMMAND = 0x0111
WM_APP_CIRCLE_DISMISS = 0x8021
EN_CHANGE = 0x0300
_HTCLIENT = 1
_IDC_ARROW = 32512
_IDC_CROSS = 32515


def _bind_circle_win32_types(u32: Any, g32: Any, k32: Any) -> None:
    """Bind explicit 64-bit ctypes argtypes/restype on user32, gdi32, and kernel32."""
    if hasattr(k32, "GetModuleHandleW"):
        k32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        k32.GetModuleHandleW.restype = wintypes.HMODULE
    if hasattr(u32, "GetSystemMetrics"):
        u32.GetSystemMetrics.argtypes = [ctypes.c_int]
        u32.GetSystemMetrics.restype = ctypes.c_int
    if hasattr(u32, "GetCursorPos"):
        u32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
        u32.GetCursorPos.restype = wintypes.BOOL
    if hasattr(u32, "GetDC"):
        u32.GetDC.argtypes = [wintypes.HWND]
        u32.GetDC.restype = wintypes.HDC
    if hasattr(u32, "ReleaseDC"):
        u32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
        u32.ReleaseDC.restype = ctypes.c_int
    if hasattr(u32, "LoadCursorW"):
        u32.LoadCursorW.argtypes = [wintypes.HMODULE, ctypes.c_void_p]
        u32.LoadCursorW.restype = wintypes.HANDLE
    if hasattr(u32, "SetCursor"):
        u32.SetCursor.argtypes = [wintypes.HANDLE]
        u32.SetCursor.restype = wintypes.HANDLE
    if hasattr(u32, "RegisterClassExW"):
        u32.RegisterClassExW.argtypes = [ctypes.c_void_p]
        u32.RegisterClassExW.restype = wintypes.ATOM
    if hasattr(u32, "UnregisterClassW"):
        u32.UnregisterClassW.argtypes = [wintypes.LPCWSTR, wintypes.HMODULE]
        u32.UnregisterClassW.restype = wintypes.BOOL
    if hasattr(u32, "CreateWindowExW"):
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
            wintypes.HMODULE,
            wintypes.LPVOID,
        ]
        u32.CreateWindowExW.restype = wintypes.HWND
    if hasattr(u32, "DefWindowProcW"):
        u32.DefWindowProcW.argtypes = [
            wintypes.HWND,
            wintypes.UINT,
            wintypes.WPARAM,
            wintypes.LPARAM,
        ]
        u32.DefWindowProcW.restype = ctypes.c_ssize_t
    if hasattr(u32, "UpdateLayeredWindow"):
        u32.UpdateLayeredWindow.argtypes = [
            wintypes.HWND,
            wintypes.HDC,
            ctypes.POINTER(wintypes.POINT),
            ctypes.POINTER(wintypes.SIZE),
            wintypes.HDC,
            ctypes.POINTER(wintypes.POINT),
            wintypes.DWORD,
            ctypes.POINTER(_BLENDFUNCTION),
            wintypes.DWORD,
        ]
        u32.UpdateLayeredWindow.restype = wintypes.BOOL
    if hasattr(u32, "SetLayeredWindowAttributes"):
        u32.SetLayeredWindowAttributes.argtypes = [
            wintypes.HWND,
            wintypes.DWORD,
            wintypes.BYTE,
            wintypes.DWORD,
        ]
        u32.SetLayeredWindowAttributes.restype = wintypes.BOOL
    if hasattr(u32, "ShowWindow"):
        u32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        u32.ShowWindow.restype = wintypes.BOOL
    if hasattr(u32, "SetForegroundWindow"):
        u32.SetForegroundWindow.argtypes = [wintypes.HWND]
        u32.SetForegroundWindow.restype = wintypes.BOOL
    if hasattr(u32, "SetFocus"):
        u32.SetFocus.argtypes = [wintypes.HWND]
        u32.SetFocus.restype = wintypes.HWND
    if hasattr(u32, "SetCapture"):
        u32.SetCapture.argtypes = [wintypes.HWND]
        u32.SetCapture.restype = wintypes.HWND
    if hasattr(u32, "ReleaseCapture"):
        u32.ReleaseCapture.argtypes = []
        u32.ReleaseCapture.restype = wintypes.BOOL
    if hasattr(u32, "BeginPaint"):
        u32.BeginPaint.argtypes = [wintypes.HWND, ctypes.POINTER(_PAINTSTRUCT)]
        u32.BeginPaint.restype = wintypes.HDC
    if hasattr(u32, "EndPaint"):
        u32.EndPaint.argtypes = [wintypes.HWND, ctypes.POINTER(_PAINTSTRUCT)]
        u32.EndPaint.restype = wintypes.BOOL
    if hasattr(u32, "DestroyWindow"):
        u32.DestroyWindow.argtypes = [wintypes.HWND]
        u32.DestroyWindow.restype = wintypes.BOOL
    if hasattr(u32, "PostMessageW"):
        u32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        u32.PostMessageW.restype = wintypes.BOOL
    if hasattr(u32, "PostQuitMessage"):
        u32.PostQuitMessage.argtypes = [ctypes.c_int]
        u32.PostQuitMessage.restype = None
    if hasattr(u32, "GetWindowTextLengthW"):
        u32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        u32.GetWindowTextLengthW.restype = ctypes.c_int
    if hasattr(u32, "GetWindowTextW"):
        u32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        u32.GetWindowTextW.restype = ctypes.c_int
    if hasattr(u32, "GetMessageW"):
        u32.GetMessageW.argtypes = [
            ctypes.POINTER(wintypes.MSG),
            wintypes.HWND,
            wintypes.UINT,
            wintypes.UINT,
        ]
        u32.GetMessageW.restype = ctypes.c_int
    if hasattr(u32, "TranslateMessage"):
        u32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
        u32.TranslateMessage.restype = wintypes.BOOL
    if hasattr(u32, "DispatchMessageW"):
        u32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
        u32.DispatchMessageW.restype = ctypes.c_ssize_t
    if hasattr(u32, "SetWindowDisplayAffinity"):
        u32.SetWindowDisplayAffinity.argtypes = [wintypes.HWND, wintypes.DWORD]
        u32.SetWindowDisplayAffinity.restype = wintypes.BOOL
    if hasattr(g32, "CreateCompatibleDC"):
        g32.CreateCompatibleDC.argtypes = [wintypes.HDC]
        g32.CreateCompatibleDC.restype = wintypes.HDC
    if hasattr(g32, "DeleteDC"):
        g32.DeleteDC.argtypes = [wintypes.HDC]
        g32.DeleteDC.restype = wintypes.BOOL
    if hasattr(g32, "CreateCompatibleBitmap"):
        g32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
        g32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
    if hasattr(g32, "CreateDIBSection"):
        g32.CreateDIBSection.argtypes = [
            wintypes.HDC,
            ctypes.POINTER(_BITMAPINFO),
            wintypes.UINT,
            ctypes.POINTER(ctypes.c_void_p),
            wintypes.HANDLE,
            wintypes.DWORD,
        ]
        g32.CreateDIBSection.restype = wintypes.HBITMAP
    if hasattr(g32, "SelectObject"):
        g32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
        g32.SelectObject.restype = wintypes.HGDIOBJ
    if hasattr(g32, "BitBlt"):
        g32.BitBlt.argtypes = [
            wintypes.HDC,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.HDC,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.DWORD,
        ]
        g32.BitBlt.restype = wintypes.BOOL
    if hasattr(g32, "GetDIBits"):
        g32.GetDIBits.argtypes = [
            wintypes.HDC,
            wintypes.HBITMAP,
            wintypes.UINT,
            wintypes.UINT,
            ctypes.c_void_p,
            ctypes.POINTER(_BITMAPINFO),
            wintypes.UINT,
        ]
        g32.GetDIBits.restype = ctypes.c_int
    if hasattr(g32, "DeleteObject"):
        g32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
        g32.DeleteObject.restype = wintypes.BOOL

_DIM_OVERLAY_RGBA: tuple[int, int, int, int] = (21, 18, 15, 71)       # rgba(21,18,15,0.28)
_STROKE_OUTER_RGBA: tuple[int, int, int, int] = (234, 177, 67, 255)   # #EAB143 Amber Ochre
_STROKE_INNER_RGBA: tuple[int, int, int, int] = (240, 233, 221, 255)  # #F0E9DD Warm Bone
_PILL_BG_RGBA: tuple[int, int, int, int] = (21, 18, 15, 255)          # #15120F Deep Espresso
_PILL_BORDER_RGBA: tuple[int, int, int, int] = (234, 177, 67, 255)    # #EAB143 Amber Ochre
_BTN_BG_RGBA: tuple[int, int, int, int] = (42, 37, 31, 255)           # #2A251F Warm Charcoal
_BTN_BORDER_RGBA: tuple[int, int, int, int] = (136, 126, 114, 255)    # #887E72 Warm Taupe
_TEXT_RGBA: tuple[int, int, int, int] = (240, 233, 221, 255)          # #F0E9DD Warm Bone

DEFAULT_CIRCLE_PROMPT = (
    "Identify and explain what is inside this circled region clearly and concisely."
)


@dataclass(frozen=True, slots=True)
class CircleQuickAction:
    """Declarative quick-action button shown in the inline Circle-to-Search prompt pill."""

    action_id: str
    label: str
    prompt: str


CIRCLE_QUICK_ACTIONS: tuple[CircleQuickAction, ...] = (
    CircleQuickAction(
        "explain",
        "Explain",
        "Explain what is inside this circled region clearly and concisely.",
    ),
    CircleQuickAction(
        "fix_error",
        "Fix Error",
        "Diagnose and fix the error or issue shown in this circled region.",
    ),
    CircleQuickAction(
        "search_web",
        "Search Web",
        "Identify and search for information about what is inside this circled region.",
    ),
    CircleQuickAction(
        "copy_text",
        "Copy Text",
        (
            "Extract and transcribe all visible text from this circled region verbatim, "
            "with no extra commentary."
        ),
    ),
)


@dataclass(frozen=True, slots=True)
class CircleCaptureResult:
    """In-memory cropped region and resolved prompt from a Circle-to-Search gesture."""

    image_bytes: bytes
    mime_type: str
    bbox: tuple[int, int, int, int]
    prompt: str
    action_id: str
    elapsed_ms: int


def compute_stroke_bbox(
    points: Sequence[tuple[int, int]],
    screen_width: int,
    screen_height: int,
    *,
    padding: int = 16,
) -> tuple[int, int, int, int]:
    """Compute tight bounding box of freehand stroke + `padding`, clamped to screen bounds."""
    if not points:
        raise ValueError("Cannot compute bounding box for empty stroke.")
    if screen_width <= 0 or screen_height <= 0:
        raise ValueError("Screen dimensions must be positive.")
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    left = max(0, min(xs) - padding)
    top = max(0, min(ys) - padding)
    right = min(screen_width, max(xs) + padding)
    bottom = min(screen_height, max(ys) + padding)
    if right <= left:
        right = min(screen_width, left + 1)
        if right <= left:
            left = max(0, right - 1)
    if bottom <= top:
        bottom = min(screen_height, top + 1)
        if bottom <= top:
            top = max(0, bottom - 1)
    return (left, top, right, bottom)


def crop_screenshot_bytes(
    image: Any,
    bbox: tuple[int, int, int, int],
    *,
    max_bytes: int = DEFAULT_MAX_IMAGE_BYTES,
) -> tuple[bytes, str]:
    """Crop `image` to `bbox` in memory as PNG bytes (downscaling if over `max_bytes`)."""
    cropped = image.crop(bbox)
    try:
        buf = io.BytesIO()
        cropped.save(buf, format="PNG", optimize=True)
        raw = buf.getvalue()
        if len(raw) <= max_bytes:
            return raw, "image/png"
        # Downscale progressively if crop is very large
        cur = cropped
        for scale in (0.75, 0.5, 0.35):
            nw = max(32, int(round(cur.width * scale)))
            nh = max(32, int(round(cur.height * scale)))
            resized = cur.resize((nw, nh))
            try:
                buf = io.BytesIO()
                resized.save(buf, format="PNG", optimize=True)
                raw = buf.getvalue()
                if len(raw) <= max_bytes:
                    return raw, "image/png"
            finally:
                if resized is not cur:
                    resized.close()
        return raw, "image/png"
    finally:
        cropped.close()


def check_circle_privacy(
    *,
    window_titles: Sequence[str] | None = None,
    privacy_guard: PrivacyRouterGuard | None = None,
) -> None:
    """Fail closed with `VisionPrivacyBlockedError` if any visible non-Sushi window is sensitive."""
    guard = privacy_guard or PrivacyRouterGuard()
    if window_titles is None:
        titles: list[str] = []
        if _IS_WIN:
            with contextlib.suppress(Exception):
                from sushi.body.os_primitives import list_windows

                for _hwnd, raw_title in list_windows():
                    t = str(raw_title or "").strip()
                    if t and t not in titles:
                        titles.append(t)
    else:
        titles = [str(t or "").strip() for t in window_titles if str(t or "").strip()]

    for title in titles:
        if title in {"Sushi Pill", "Sushi Tray", "Sushi Circle Overlay", "Sushi Circle Prompt"}:
            continue
        if _SENSITIVE_WINDOW_RE.search(title) or guard.scan_text(title).sensitive:
            raise VisionPrivacyBlockedError(
                f"Circle-to-Search blocked for sensitive window '{title}'."
            )


def _capture_active_monitor_image() -> tuple[Any, tuple[int, int, int, int]]:
    """Grab a single GDI BitBlt screenshot of the active monitor into memory."""
    if not _IS_WIN:
        raise RuntimeError("Win32 GDI screen capture is only available on Windows.")
    from PIL import Image

    u32 = ctypes.windll.user32
    g32 = ctypes.windll.gdi32
    k32 = ctypes.windll.kernel32
    _bind_circle_win32_types(u32, g32, k32)

    mon_left = int(u32.GetSystemMetrics(76) or 0)  # SM_XVIRTUALSCREEN
    mon_top = int(u32.GetSystemMetrics(77) or 0)   # SM_YVIRTUALSCREEN
    mon_w = int(u32.GetSystemMetrics(0) or 1920)   # SM_CXSCREEN (primary active monitor)
    mon_h = int(u32.GetSystemMetrics(1) or 1080)   # SM_CYSCREEN
    # Capture primary monitor at (0, 0) unless cursor is on a secondary monitor
    pt = wintypes.POINT()
    if hasattr(u32, "GetCursorPos") and u32.GetCursorPos(ctypes.byref(pt)):
        if pt.x < 0 or pt.x >= mon_w or pt.y < 0 or pt.y >= mon_h:
            # Fallback to virtual screen bounds if cursor is on extended monitor
            vw = int(u32.GetSystemMetrics(78) or mon_w)
            vh = int(u32.GetSystemMetrics(79) or mon_h)
            if vw > 0 and vh > 0:
                mon_w, mon_h = vw, vh
                # keep mon_left, mon_top
            else:
                mon_left, mon_top = 0, 0
        else:
            mon_left, mon_top = 0, 0
    else:
        mon_left, mon_top = 0, 0

    hdc_screen = u32.GetDC(None)
    if not hdc_screen:
        raise RuntimeError("GetDC(None) failed during Circle-to-Search capture.")
    hdc_mem = 0
    hbmp = 0
    old_obj = 0
    try:
        hdc_mem = g32.CreateCompatibleDC(hdc_screen)
        if not hdc_mem:
            raise RuntimeError("CreateCompatibleDC failed during Circle-to-Search capture.")
        hbmp = g32.CreateCompatibleBitmap(hdc_screen, mon_w, mon_h)
        if not hbmp:
            raise RuntimeError("CreateCompatibleBitmap failed during Circle-to-Search capture.")
        old_obj = g32.SelectObject(hdc_mem, hbmp)
        if not g32.BitBlt(hdc_mem, 0, 0, mon_w, mon_h, hdc_screen, mon_left, mon_top, SRCCOPY):
            raise RuntimeError("BitBlt failed during Circle-to-Search capture.")

        bmi = _BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = mon_w
        bmi.bmiHeader.biHeight = -mon_h
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 24
        bmi.bmiHeader.biCompression = 0
        stride = (mon_w * 3 + 3) & ~3
        buf = ctypes.create_string_buffer(stride * mon_h)
        rows = int(g32.GetDIBits(hdc_mem, hbmp, 0, mon_h, buf, ctypes.byref(bmi), 0))
        if rows <= 0:
            raise RuntimeError("GetDIBits failed during Circle-to-Search capture.")

        arr = np.frombuffer(buf, dtype=np.uint8).reshape((mon_h, stride))
        rgb = arr[:, : mon_w * 3].reshape((mon_h, mon_w, 3))[..., ::-1].copy()
        img = Image.fromarray(rgb, mode="RGB")
        del buf, arr, rgb
        return img, (mon_left, mon_top, mon_w, mon_h)
    finally:
        if old_obj and hdc_mem:
            g32.SelectObject(hdc_mem, old_obj)
        if hbmp:
            g32.DeleteObject(hbmp)
        if hdc_mem:
            g32.DeleteDC(hdc_mem)
        u32.ReleaseDC(None, hdc_screen)


class CircleOverlayBackendProtocol(Protocol):
    """Testable Win32/headless backend interface for Circle-to-Search overlay + prompt pill."""

    def capture_screen(self) -> tuple[Any, tuple[int, int, int, int]]: ...

    def run_lasso_session(
        self,
        screenshot: Any,
        bounds: tuple[int, int, int, int],
    ) -> list[tuple[int, int]] | None: ...

    def prompt_near_bbox(
        self,
        bbox: tuple[int, int, int, int],
        bounds: tuple[int, int, int, int],
        *,
        auto_submit_s: float | None = 1.5,
    ) -> tuple[str, str] | None: ...


class _HeadlessCircleOverlayBackend:
    """CI/non-Windows deterministic Circle-to-Search backend with zero GDI/HWND overhead."""

    def __init__(
        self,
        *,
        fake_screenshot: Any | None = None,
        fake_bounds: tuple[int, int, int, int] = (0, 0, 800, 600),
        fake_points: Sequence[tuple[int, int]] | None = None,
        fake_prompt: tuple[str, str] | None = ("explain", CIRCLE_QUICK_ACTIONS[0].prompt),
    ) -> None:
        self._fake_screenshot = fake_screenshot
        self._fake_bounds = fake_bounds
        self._fake_points = (
            list(fake_points)
            if fake_points is not None
            else [(100, 100), (220, 100), (220, 180), (100, 180), (100, 100)]
        )
        self._fake_prompt = fake_prompt
        self.lasso_calls = 0
        self.prompt_calls = 0
        self.active_overlay_open = False

    def capture_screen(self) -> tuple[Any, tuple[int, int, int, int]]:
        if self._fake_screenshot is not None:
            return self._fake_screenshot, self._fake_bounds
        from PIL import Image

        _, _, w, h = self._fake_bounds
        return Image.new("RGB", (w, h), (30, 30, 30)), self._fake_bounds

    def run_lasso_session(
        self,
        screenshot: Any,
        bounds: tuple[int, int, int, int],
    ) -> list[tuple[int, int]] | None:
        del screenshot, bounds
        self.lasso_calls += 1
        self.active_overlay_open = True
        try:
            return list(self._fake_points) if self._fake_points else None
        finally:
            self.active_overlay_open = False

    def prompt_near_bbox(
        self,
        bbox: tuple[int, int, int, int],
        bounds: tuple[int, int, int, int],
        *,
        auto_submit_s: float | None = 1.5,
    ) -> tuple[str, str] | None:
        del bbox, bounds, auto_submit_s
        self.prompt_calls += 1
        return self._fake_prompt


class _Win32CircleOverlayBackend:
    """Pure Win32 ctypes layered overlay + inline prompt pill (0 MB when closed)."""

    def __init__(self) -> None:
        if not _IS_WIN:
            raise RuntimeError("Win32 Circle-to-Search backend is only available on Windows.")
        self._u32 = ctypes.windll.user32
        self._g32 = ctypes.windll.gdi32
        self._k32 = ctypes.windll.kernel32
        _bind_circle_win32_types(self._u32, self._g32, self._k32)
        self._wndproc_ref: Any = None
        self._prompt_wndproc_ref: Any = None
        self._last_premul: bytes | None = None
        self._last_size: tuple[int, int] = (0, 0)

    def capture_screen(self) -> tuple[Any, tuple[int, int, int, int]]:
        return _capture_active_monitor_image()

    def _blit_rgba_image(self, hwnd: int, img: Any) -> None:
        w, h = img.size
        premul = _premultiply_bgra(img)
        self._last_premul = premul
        self._last_size = (w, h)

        bmi = _BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = w
        bmi.bmiHeader.biHeight = -h
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32

        hdc_screen = self._u32.GetDC(None)
        hdc_mem = self._g32.CreateCompatibleDC(hdc_screen)
        bits = ctypes.c_void_p()
        hbmp = self._g32.CreateDIBSection(
            hdc_mem, ctypes.byref(bmi), 0, ctypes.byref(bits), None, 0
        )
        old_obj = 0
        try:
            if hbmp and bits.value:
                ctypes.memmove(bits.value, premul, len(premul))
                old_obj = self._g32.SelectObject(hdc_mem, hbmp)
                pt_src = wintypes.POINT(0, 0)
                sz = wintypes.SIZE(w, h)
                blend = _BLENDFUNCTION(AC_SRC_OVER, 0, 255, AC_SRC_ALPHA)
                self._u32.UpdateLayeredWindow(
                    hwnd, hdc_screen, None, ctypes.byref(sz),
                    hdc_mem, ctypes.byref(pt_src), 0, ctypes.byref(blend), ULW_ALPHA,
                )
        finally:
            if old_obj:
                self._g32.SelectObject(hdc_mem, old_obj)
            if hbmp:
                self._g32.DeleteObject(hbmp)
            if hdc_mem:
                self._g32.DeleteDC(hdc_mem)
            if hdc_screen:
                self._u32.ReleaseDC(None, hdc_screen)

    def run_lasso_session(
        self,
        screenshot: Any,
        bounds: tuple[int, int, int, int],
    ) -> list[tuple[int, int]] | None:
        from PIL import Image, ImageDraw

        mon_left, mon_top, mon_w, mon_h = bounds
        base_rgba = screenshot.convert("RGBA")
        dim_layer = Image.new("RGBA", (mon_w, mon_h), _DIM_OVERLAY_RGBA)
        frozen_dim = Image.alpha_composite(base_rgba, dim_layer)
        dim_layer.close()
        base_rgba.close()

        points: list[tuple[int, int]] = []
        drawing = False
        cancelled = False
        completed = False

        hinst = self._k32.GetModuleHandleW(None)
        cls_name = f"SushiCircleOverlay_{threading.get_ident()}"
        _WNDPROC_TYPE = ctypes.WINFUNCTYPE(
            ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
        )

        def _redraw(hwnd: int) -> None:
            frame = frozen_dim.copy()
            try:
                if len(points) >= 2:
                    draw = ImageDraw.Draw(frame)
                    draw.line(points, fill=_STROKE_OUTER_RGBA, width=5, joint="curve")
                    draw.line(points, fill=_STROKE_INNER_RGBA, width=2, joint="curve")
                self._blit_rgba_image(hwnd, frame)
            finally:
                frame.close()

        load_cur = getattr(self._u32, "LoadCursorW", None)
        set_cur = getattr(self._u32, "SetCursor", None)
        cross_cursor = (
            int(load_cur(None, ctypes.c_void_p(_IDC_CROSS)) or 0)
            if callable(load_cur)
            else 0
        )

        def _wndproc(hwnd: int, msg: int, wparam: int, lparam: int) -> int:
            nonlocal drawing, cancelled, completed
            if msg == WM_NCHITTEST:
                return _HTCLIENT
            if (
                msg == WM_SETCURSOR
                and (lparam & 0xFFFF) == _HTCLIENT
                and cross_cursor
                and callable(set_cur)
            ):
                set_cur(cross_cursor)
                return 1
            if msg == WM_LBUTTONDOWN:
                lx = ctypes.c_short(lparam & 0xFFFF).value
                ly = ctypes.c_short((lparam >> 16) & 0xFFFF).value
                drawing = True
                points.clear()
                points.append((lx, ly))
                self._u32.SetCapture(hwnd)
                return 0
            if msg == WM_MOUSEMOVE and drawing:
                lx = ctypes.c_short(lparam & 0xFFFF).value
                ly = ctypes.c_short((lparam >> 16) & 0xFFFF).value
                if not points or abs(lx - points[-1][0]) >= 2 or abs(ly - points[-1][1]) >= 2:
                    points.append((lx, ly))
                    _redraw(hwnd)
                return 0
            if msg == WM_LBUTTONUP and drawing:
                drawing = False
                self._u32.ReleaseCapture()
                lx = ctypes.c_short(lparam & 0xFFFF).value
                ly = ctypes.c_short((lparam >> 16) & 0xFFFF).value
                points.append((lx, ly))
                completed = len(points) >= 2
                cancelled = not completed
                self._u32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
                return 0
            if msg == WM_RBUTTONUP or (msg == WM_KEYDOWN and wparam == VK_ESCAPE):
                drawing = False
                with contextlib.suppress(Exception):
                    self._u32.ReleaseCapture()
                cancelled = True
                self._u32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
                return 0
            if msg == WM_PAINT:
                ps = _PAINTSTRUCT()
                hdc = self._u32.BeginPaint(hwnd, ctypes.byref(ps))
                if hdc:
                    self._u32.EndPaint(hwnd, ctypes.byref(ps))
                return 0
            if msg == WM_CLOSE:
                self._u32.DestroyWindow(hwnd)
                return 0
            if msg == WM_DESTROY:
                self._u32.PostQuitMessage(0)
                return 0
            return int(self._u32.DefWindowProcW(hwnd, msg, wparam, lparam))

        self._wndproc_ref = _WNDPROC_TYPE(_wndproc)
        wc = _WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(_WNDCLASSEXW)
        wc.lpfnWndProc = self._wndproc_ref
        wc.hInstance = hinst
        wc.hCursor = cross_cursor
        wc.lpszClassName = cls_name
        self._u32.RegisterClassExW(ctypes.byref(wc))

        hwnd = 0
        try:
            hwnd = int(
                self._u32.CreateWindowExW(
                    WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_LAYERED,
                    cls_name,
                    "Sushi Circle Overlay",
                    WS_POPUP | WS_VISIBLE,
                    mon_left,
                    mon_top,
                    mon_w,
                    mon_h,
                    None,
                    None,
                    hinst,
                    None,
                )
                or 0
            )
            if not hwnd:
                return None
            apply_window_capture_exclusion(self._u32, hwnd)
            _redraw(hwnd)
            self._u32.ShowWindow(hwnd, SW_SHOW)
            self._u32.SetForegroundWindow(hwnd)

            msg = wintypes.MSG()
            while self._u32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                self._u32.TranslateMessage(ctypes.byref(msg))
                self._u32.DispatchMessageW(ctypes.byref(msg))

            if cancelled or not completed or len(points) < 2:
                return None
            return list(points)
        finally:
            self._last_premul = None
            frozen_dim.close()
            self._u32.UnregisterClassW(cls_name, hinst)

    def prompt_near_bbox(
        self,
        bbox: tuple[int, int, int, int],
        bounds: tuple[int, int, int, int],
        *,
        auto_submit_s: float | None = 1.5,
    ) -> tuple[str, str] | None:
        from PIL import Image, ImageDraw

        mon_left, mon_top, mon_w, mon_h = bounds
        pill_w, pill_h = 380, 78
        px = max(mon_left + 8, min(mon_left + mon_w - pill_w - 8, mon_left + bbox[0]))
        py = mon_top + bbox[3] + 8
        if py + pill_h > mon_top + mon_h - 8:
            py = max(mon_top + 8, mon_top + bbox[1] - pill_h - 8)

        btn_rects: list[tuple[tuple[int, int, int, int], CircleQuickAction]] = []
        bx = 10
        for act in CIRCLE_QUICK_ACTIONS:
            bw = 84
            btn_rects.append(((bx, 8, bx + bw, 32), act))
            bx += bw + 8

        result: list[tuple[str, str] | None] = [None]
        user_interacted = False
        timer_lock = threading.Lock()
        auto_timer: threading.Timer | None = None

        hinst = self._k32.GetModuleHandleW(None)
        cls_name = f"SushiCirclePrompt_{threading.get_ident()}"
        _WNDPROC_TYPE = ctypes.WINFUNCTYPE(
            ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
        )

        edit_hwnd = 0
        hwnd = 0

        def _cancel_timer() -> None:
            nonlocal auto_timer
            with timer_lock:
                if auto_timer is not None:
                    auto_timer.cancel()
                    auto_timer = None

        def _read_edit_text() -> str:
            if not edit_hwnd:
                return ""
            length = int(self._u32.GetWindowTextLengthW(edit_hwnd) or 0)
            if length <= 0:
                return ""
            buf = ctypes.create_unicode_buffer(length + 2)
            self._u32.GetWindowTextW(edit_hwnd, buf, length + 1)
            return buf.value.strip()

        def _close_with(choice: tuple[str, str] | None) -> None:
            _cancel_timer()
            result[0] = choice
            if hwnd:
                self._u32.PostMessageW(hwnd, WM_CLOSE, 0, 0)

        load_cur = getattr(self._u32, "LoadCursorW", None)
        set_cur = getattr(self._u32, "SetCursor", None)
        arrow_cursor = (
            int(load_cur(None, ctypes.c_void_p(_IDC_ARROW)) or 0)
            if callable(load_cur)
            else 0
        )

        def _wndproc(cur_hwnd: int, msg: int, wparam: int, lparam: int) -> int:
            nonlocal user_interacted
            if msg == WM_NCHITTEST:
                return _HTCLIENT
            if (
                msg == WM_SETCURSOR
                and (lparam & 0xFFFF) == _HTCLIENT
                and arrow_cursor
                and callable(set_cur)
            ):
                set_cur(arrow_cursor)
                return 1
            if msg == WM_PAINT:
                begin_fn = getattr(self._u32, "BeginPaint", None)
                end_fn = getattr(self._u32, "EndPaint", None)
                if callable(begin_fn) and callable(end_fn):
                    ps = _PAINTSTRUCT()
                    hdc = begin_fn(cur_hwnd, ctypes.byref(ps))
                    if hdc:
                        end_fn(cur_hwnd, ctypes.byref(ps))
                    return 0
            if msg == WM_LBUTTONDOWN:
                user_interacted = True
                _cancel_timer()
                lx = ctypes.c_short(lparam & 0xFFFF).value
                ly = ctypes.c_short((lparam >> 16) & 0xFFFF).value
                for (rx1, ry1, rx2, ry2), act in btn_rects:
                    if rx1 <= lx <= rx2 and ry1 <= ly <= ry2:
                        _close_with((act.action_id, act.prompt))
                        return 0
                return 0
            if msg == WM_COMMAND and ((wparam >> 16) & 0xFFFF) == EN_CHANGE:
                user_interacted = True
                _cancel_timer()
                return 0
            if msg == WM_KEYDOWN:
                if wparam == VK_ESCAPE:
                    _close_with(None)
                    return 0
                if wparam == VK_RETURN:
                    txt = _read_edit_text()
                    _close_with(("custom", txt) if txt else ("auto", DEFAULT_CIRCLE_PROMPT))
                    return 0
            if msg == WM_RBUTTONUP:
                _close_with(None)
                return 0
            if msg == WM_APP_CIRCLE_DISMISS:
                if not user_interacted and not _read_edit_text():
                    _close_with(("auto", DEFAULT_CIRCLE_PROMPT))
                return 0
            if msg == WM_CLOSE:
                self._u32.DestroyWindow(cur_hwnd)
                return 0
            if msg == WM_DESTROY:
                self._u32.PostQuitMessage(0)
                return 0
            return int(self._u32.DefWindowProcW(cur_hwnd, msg, wparam, lparam))

        self._prompt_wndproc_ref = _WNDPROC_TYPE(_wndproc)
        wc = _WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(_WNDCLASSEXW)
        wc.lpfnWndProc = self._prompt_wndproc_ref
        wc.hInstance = hinst
        wc.hCursor = arrow_cursor
        wc.lpszClassName = cls_name
        self._u32.RegisterClassExW(ctypes.byref(wc))

        try:
            hwnd = int(
                self._u32.CreateWindowExW(
                    WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_LAYERED,
                    cls_name,
                    "Sushi Circle Prompt",
                    WS_POPUP | WS_VISIBLE,
                    px,
                    py,
                    pill_w,
                    pill_h,
                    None,
                    None,
                    hinst,
                    None,
                )
                or 0
            )
            if not hwnd:
                return None
            apply_window_capture_exclusion(self._u32, hwnd)
            self._u32.SetLayeredWindowAttributes(hwnd, 0, 255, LWA_ALPHA)

            img = Image.new("RGBA", (pill_w, pill_h), (0, 0, 0, 0))
            try:
                draw = ImageDraw.Draw(img)
                draw.rectangle(
                    (0, 0, pill_w - 1, pill_h - 1),
                    fill=_PILL_BG_RGBA,
                    outline=_PILL_BORDER_RGBA,
                    width=2,
                )
                for (rx1, ry1, rx2, ry2), act in btn_rects:
                    draw.rectangle(
                        (rx1, ry1, rx2, ry2),
                        fill=_BTN_BG_RGBA,
                        outline=_BTN_BORDER_RGBA,
                        width=1,
                    )
                    draw.text((rx1 + 8, ry1 + 6), act.label, fill=_TEXT_RGBA)
                self._blit_rgba_image(hwnd, img)
            finally:
                img.close()

            edit_hwnd = int(
                self._u32.CreateWindowExW(
                    0,
                    "EDIT",
                    "",
                    WS_CHILD | WS_VISIBLE | ES_AUTOHSCROLL,
                    12,
                    42,
                    pill_w - 24,
                    24,
                    hwnd,
                    None,
                    hinst,
                    None,
                )
                or 0
            )
            self._u32.ShowWindow(hwnd, SW_SHOW)
            self._u32.SetForegroundWindow(hwnd)
            if edit_hwnd:
                self._u32.SetFocus(edit_hwnd)

            if auto_submit_s is not None and auto_submit_s > 0:
                def _on_auto_timeout() -> None:
                    if hwnd:
                        self._u32.PostMessageW(hwnd, WM_APP_CIRCLE_DISMISS, 0, 0)

                with timer_lock:
                    auto_timer = threading.Timer(auto_submit_s, _on_auto_timeout)
                    auto_timer.daemon = True
                    auto_timer.start()

            msg = wintypes.MSG()
            while self._u32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == WM_KEYDOWN and msg.wParam in (VK_RETURN, VK_ESCAPE):
                    _wndproc(hwnd, msg.message, msg.wParam, msg.lParam)
                    continue
                self._u32.TranslateMessage(ctypes.byref(msg))
                self._u32.DispatchMessageW(ctypes.byref(msg))
            return result[0]
        finally:
            _cancel_timer()
            self._u32.UnregisterClassW(cls_name, hinst)


class CircleToSearchController:
    """On-demand Freehand Circle-to-Search orchestrator (0 MB idle RAM)."""

    def __init__(
        self,
        *,
        headless: bool = False,
        backend: CircleOverlayBackendProtocol | None = None,
        privacy_guard: PrivacyRouterGuard | None = None,
        on_query: Callable[[CircleCaptureResult], None] | None = None,
        on_privacy_blocked: Callable[[str], None] | None = None,
        auto_submit_s: float | None = 1.5,
        padding_px: int = 16,
    ) -> None:
        self._headless = headless or (not _IS_WIN and backend is None)
        self._backend: CircleOverlayBackendProtocol = backend or (
            _HeadlessCircleOverlayBackend() if self._headless else _Win32CircleOverlayBackend()
        )
        self._privacy_guard = privacy_guard or PrivacyRouterGuard()
        self._on_query = on_query
        self._on_privacy_blocked = on_privacy_blocked
        self._auto_submit_s = auto_submit_s
        self._padding_px = max(0, int(padding_px))
        self._lock = threading.Lock()
        self._active = False

    @property
    def is_active(self) -> bool:
        with self._lock:
            return self._active

    def trigger(
        self,
        *,
        window_titles: Sequence[str] | None = None,
        override_prompt: str | None = None,
        override_action_id: str = "custom",
    ) -> CircleCaptureResult | None:
        """Run one on-demand Circle-to-Search cycle and immediately free all buffers."""
        with self._lock:
            if self._active:
                return None
            self._active = True

        started = time.monotonic()
        screenshot = None
        try:
            check_circle_privacy(
                window_titles=window_titles,
                privacy_guard=self._privacy_guard,
            )
            screenshot, bounds = self._backend.capture_screen()
            _, _, mon_w, mon_h = bounds
            points = self._backend.run_lasso_session(screenshot, bounds)
            if not points or len(points) < 2:
                return None

            bbox = compute_stroke_bbox(points, mon_w, mon_h, padding=self._padding_px)
            img_bytes, mime_type = crop_screenshot_bytes(screenshot, bbox)
            # Immediately release full-screen capture before prompt/query
            with contextlib.suppress(Exception):
                screenshot.close()
            screenshot = None

            if override_prompt is not None:
                action_id = override_action_id
                prompt = override_prompt.strip() or DEFAULT_CIRCLE_PROMPT
            else:
                choice = self._backend.prompt_near_bbox(
                    bbox, bounds, auto_submit_s=self._auto_submit_s
                )
                if choice is None:
                    return None
                action_id, prompt = choice
                prompt = prompt.strip() or DEFAULT_CIRCLE_PROMPT

            elapsed_ms = max(0, int(round((time.monotonic() - started) * 1000.0)))
            result = CircleCaptureResult(
                image_bytes=img_bytes,
                mime_type=mime_type,
                bbox=bbox,
                prompt=prompt,
                action_id=action_id,
                elapsed_ms=elapsed_ms,
            )
            if self._on_query is not None:
                self._on_query(result)
            return result
        except VisionPrivacyBlockedError as exc:
            logger.warning("circle_search.privacy_blocked err=%s", exc.message)
            if self._on_privacy_blocked is not None:
                with contextlib.suppress(Exception):
                    self._on_privacy_blocked(exc.message)
            raise
        finally:
            if screenshot is not None:
                with contextlib.suppress(Exception):
                    screenshot.close()
            with self._lock:
                self._active = False
