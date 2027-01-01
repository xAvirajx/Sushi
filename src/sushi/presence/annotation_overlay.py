"""Click-through native Win32 vector annotation overlay for Skydive & Coach Mode."""

from __future__ import annotations

import contextlib
import ctypes
import logging
import math
import re
import sys
import threading
from collections.abc import Callable
from ctypes import wintypes
from dataclasses import dataclass
from typing import Any, Literal, Protocol

from sushi.presence.pill import (
    _BITMAPINFO,
    _BITMAPINFOHEADER,
    _BLENDFUNCTION,
    _PAINTSTRUCT,
    _WNDCLASSEXW,
    AC_SRC_ALPHA,
    AC_SRC_OVER,
    SW_HIDE,
    SW_SHOWNOACTIVATE,
    ULW_ALPHA,
    WDA_EXCLUDEFROMCAPTURE,
    WS_EX_LAYERED,
    WS_EX_NOACTIVATE,
    WS_EX_TOOLWINDOW,
    WS_EX_TOPMOST,
    WS_POPUP,
    _premultiply_bgra,
)

logger = logging.getLogger(__name__)

_IS_WIN = sys.platform == "win32"

WS_EX_TRANSPARENT = 0x00000020
OVERLAY_EX_STYLE = (
    WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
)

_WM_DESTROY = 0x0002
_WM_PAINT = 0x000F
_WM_SETCURSOR = 0x0020
_WM_NCHITTEST = 0x0084
_WM_APP_QUIT = 0x8031
_HTTRANSPARENT = -1
_HTCLIENT = 1
_IDC_ARROW = 32512
_GWL_EXSTYLE = -20
_MONITOR_DEFAULTTOPRIMARY = 0x00000001
_MDT_EFFECTIVE_DPI = 0

_HEX_COLOR_RE = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$")

NAMED_OVERLAY_COLORS: dict[str, tuple[int, int, int, int]] = {
    "warm bone": (240, 233, 221, 255),
    "deep espresso": (21, 18, 15, 255),
    "warm charcoal": (42, 37, 31, 255),
    "amber": (234, 177, 67, 255),
    "amber ochre": (234, 177, 67, 255),
    "warm taupe": (136, 126, 114, 255),
    "terracotta": (204, 102, 73, 255),
    "sage": (122, 168, 130, 255),
    "white": (255, 255, 255, 255),
    "black": (0, 0, 0, 255),
    "red": (220, 68, 55, 255),
    "green": (64, 180, 102, 255),
    "blue": (66, 133, 244, 255),
    "yellow": (234, 177, 67, 255),
    "cyber": (0, 240, 255, 255),
    "cyberpunk": (0, 240, 255, 255),
    "neon": (255, 43, 214, 255),
}

DEFAULT_ACCENT_RGBA: tuple[int, int, int, int] = (234, 177, 67, 255)  # #EAB143
DEFAULT_CARD_BG_RGBA: tuple[int, int, int, int] = (21, 18, 15, 235)  # #15120F
DEFAULT_CARD_TEXT_RGBA: tuple[int, int, int, int] = (240, 233, 221, 255)  # #F0E9DD

TextPosition = Literal["top-center", "bottom-center", "near-cursor"]


def parse_overlay_color(color: str) -> tuple[int, int, int, int]:
    """Parse a `#RGB`, `#RRGGBB`, `#RRGGBBAA`, or named preset into `(r, g, b, a)`."""
    if not isinstance(color, str):
        raise ValueError(f"Overlay color must be a string, got {type(color).__name__}.")
    raw = color.strip()
    if not raw:
        raise ValueError("Overlay color cannot be empty.")

    named = NAMED_OVERLAY_COLORS.get(raw.lower())
    if named is not None:
        return named

    if not _HEX_COLOR_RE.match(raw):
        raise ValueError(
            f"Malformed overlay color '{color}'. Expected #RGB, #RRGGBB, #RRGGBBAA, or preset."
        )

    hex_digits = raw[1:]
    if len(hex_digits) == 3:
        r = int(hex_digits[0] * 2, 16)
        g = int(hex_digits[1] * 2, 16)
        b = int(hex_digits[2] * 2, 16)
        return (r, g, b, 255)
    if len(hex_digits) == 6:
        r = int(hex_digits[0:2], 16)
        g = int(hex_digits[2:4], 16)
        b = int(hex_digits[4:6], 16)
        return (r, g, b, 255)
    r = int(hex_digits[0:2], 16)
    g = int(hex_digits[2:4], 16)
    b = int(hex_digits[4:6], 16)
    a = int(hex_digits[6:8], 16)
    return (r, g, b, a)


def map_normalized_coord(
    nx: float,
    ny: float,
    *,
    width: int,
    height: int,
    origin_x: int = 0,
    origin_y: int = 0,
) -> tuple[int, int]:
    """Map normalized `0..1000` coordinates to physical monitor pixels."""
    clamped_x = max(0.0, min(1000.0, float(nx)))
    clamped_y = max(0.0, min(1000.0, float(ny)))
    px = origin_x + round((clamped_x / 1000.0) * max(1, int(width)))
    py = origin_y + round((clamped_y / 1000.0) * max(1, int(height)))
    return (px, py)


def scale_for_dpi(logical_px: float, dpi_scale: float = 1.0) -> int:
    """Scale logical pixels by monitor DPI factor (`1.0`, `1.25`, `1.5`, etc.)."""
    return max(1, round(float(logical_px) * max(0.5, float(dpi_scale))))


class OverlayBackendProtocol(Protocol):
    """Abstract Win32 layered-window backend for testability."""

    def get_monitor_metrics(self) -> tuple[int, int, int, int, float]: ...
    def get_cursor_pos(self) -> tuple[int, int]: ...
    def create_overlay_window(self, ex_style: int, x: int, y: int, w: int, h: int) -> int: ...
    def set_window_display_affinity(self, hwnd: int, affinity: int) -> bool: ...
    def update_layered_bitmap(
        self, hwnd: int, width: int, height: int, premul_bgra: bytes
    ) -> bool: ...
    def set_visible(self, hwnd: int, visible: bool) -> None: ...
    def destroy_window(self, hwnd: int) -> None: ...


class _MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
    ]


class _Win32AnnotationOverlayBackend:
    """Native Win32 `UpdateLayeredWindow` + `WDA_EXCLUDEFROMCAPTURE` backend."""

    def __init__(self) -> None:
        if not _IS_WIN:
            raise RuntimeError("Win32 annotation overlay requires Windows.")
        self._u32 = ctypes.windll.user32
        self._g32 = ctypes.windll.gdi32
        self._k32 = ctypes.windll.kernel32
        self._shcore = getattr(ctypes.windll, "shcore", None)
        self._bind_apis()
        self._wndproc_ref: Any = None
        self._pump_thread: threading.Thread | None = None
        self._hwnd: int = 0

    def _bind_apis(self) -> None:
        u32 = self._u32
        g32 = self._g32
        k32 = self._k32

        u32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
        u32.GetCursorPos.restype = wintypes.BOOL
        u32.MonitorFromPoint.argtypes = [wintypes.POINT, wintypes.DWORD]
        u32.MonitorFromPoint.restype = wintypes.HMONITOR
        u32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(_MONITORINFO)]
        u32.GetMonitorInfoW.restype = wintypes.BOOL
        u32.GetSystemMetrics.argtypes = [ctypes.c_int]
        u32.GetSystemMetrics.restype = ctypes.c_int

        u32.RegisterClassExW.argtypes = [ctypes.POINTER(_WNDCLASSEXW)]
        u32.RegisterClassExW.restype = wintypes.ATOM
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
        u32.DefWindowProcW.argtypes = [
            wintypes.HWND,
            wintypes.UINT,
            wintypes.WPARAM,
            wintypes.LPARAM,
        ]
        u32.DefWindowProcW.restype = ctypes.c_ssize_t
        u32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        u32.ShowWindow.restype = wintypes.BOOL
        u32.DestroyWindow.argtypes = [wintypes.HWND]
        u32.DestroyWindow.restype = wintypes.BOOL
        u32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        u32.PostMessageW.restype = wintypes.BOOL
        u32.PostQuitMessage.argtypes = [ctypes.c_int]
        u32.PostQuitMessage.restype = None
        u32.GetMessageW.argtypes = [
            ctypes.POINTER(wintypes.MSG),
            wintypes.HWND,
            wintypes.UINT,
            wintypes.UINT,
        ]
        u32.GetMessageW.restype = wintypes.BOOL
        u32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
        u32.TranslateMessage.restype = wintypes.BOOL
        u32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
        u32.DispatchMessageW.restype = ctypes.c_ssize_t
        if hasattr(u32, "LoadCursorW"):
            u32.LoadCursorW.argtypes = [wintypes.HMODULE, ctypes.c_void_p]
            u32.LoadCursorW.restype = wintypes.HANDLE
        if hasattr(u32, "SetCursor"):
            u32.SetCursor.argtypes = [wintypes.HANDLE]
            u32.SetCursor.restype = wintypes.HANDLE
        if hasattr(u32, "BeginPaint"):
            u32.BeginPaint.argtypes = [wintypes.HWND, ctypes.POINTER(_PAINTSTRUCT)]
            u32.BeginPaint.restype = wintypes.HDC
        if hasattr(u32, "EndPaint"):
            u32.EndPaint.argtypes = [wintypes.HWND, ctypes.POINTER(_PAINTSTRUCT)]
            u32.EndPaint.restype = wintypes.BOOL
        u32.SetWindowDisplayAffinity.argtypes = [wintypes.HWND, wintypes.DWORD]
        u32.SetWindowDisplayAffinity.restype = wintypes.BOOL
        u32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
        u32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
        u32.UpdateLayeredWindow.argtypes = [
            wintypes.HWND,
            wintypes.HDC,
            ctypes.POINTER(wintypes.POINT),
            ctypes.POINTER(wintypes.SIZE),
            wintypes.HDC,
            ctypes.POINTER(wintypes.POINT),
            wintypes.COLORREF,
            ctypes.POINTER(_BLENDFUNCTION),
            wintypes.DWORD,
        ]
        u32.UpdateLayeredWindow.restype = wintypes.BOOL
        u32.GetDC.argtypes = [wintypes.HWND]
        u32.GetDC.restype = wintypes.HDC
        u32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
        u32.ReleaseDC.restype = ctypes.c_int

        g32.CreateCompatibleDC.argtypes = [wintypes.HDC]
        g32.CreateCompatibleDC.restype = wintypes.HDC
        g32.DeleteDC.argtypes = [wintypes.HDC]
        g32.DeleteDC.restype = wintypes.BOOL
        g32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
        g32.SelectObject.restype = wintypes.HGDIOBJ
        g32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
        g32.DeleteObject.restype = wintypes.BOOL
        g32.CreateDIBSection.argtypes = [
            wintypes.HDC,
            ctypes.POINTER(_BITMAPINFO),
            wintypes.UINT,
            ctypes.POINTER(ctypes.c_void_p),
            wintypes.HANDLE,
            wintypes.DWORD,
        ]
        g32.CreateDIBSection.restype = wintypes.HBITMAP

        k32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        k32.GetModuleHandleW.restype = wintypes.HMODULE

        if self._shcore is not None and hasattr(self._shcore, "GetDpiForMonitor"):
            self._shcore.GetDpiForMonitor.argtypes = [
                wintypes.HMONITOR,
                ctypes.c_int,
                ctypes.POINTER(wintypes.UINT),
                ctypes.POINTER(wintypes.UINT),
            ]
            self._shcore.GetDpiForMonitor.restype = ctypes.c_long

    def get_cursor_pos(self) -> tuple[int, int]:
        pt = wintypes.POINT()
        if not self._u32.GetCursorPos(ctypes.byref(pt)):
            return (0, 0)
        return (int(pt.x), int(pt.y))

    def get_monitor_metrics(self) -> tuple[int, int, int, int, float]:
        cx, cy = self.get_cursor_pos()
        hmon = self._u32.MonitorFromPoint(wintypes.POINT(cx, cy), _MONITOR_DEFAULTTOPRIMARY)
        mi = _MONITORINFO()
        mi.cbSize = ctypes.sizeof(_MONITORINFO)
        if hmon and self._u32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
            rc = mi.rcMonitor
            w = max(1, int(rc.right - rc.left))
            h = max(1, int(rc.bottom - rc.top))
            dpi_scale = 1.0
            if self._shcore is not None and hasattr(self._shcore, "GetDpiForMonitor"):
                dx = wintypes.UINT(96)
                dy = wintypes.UINT(96)
                if self._shcore.GetDpiForMonitor(
                    hmon, _MDT_EFFECTIVE_DPI, ctypes.byref(dx), ctypes.byref(dy)
                ) == 0 and dx.value > 0:
                    dpi_scale = float(dx.value) / 96.0
            return (int(rc.left), int(rc.top), w, h, dpi_scale)
        w = max(1, int(self._u32.GetSystemMetrics(0)))
        h = max(1, int(self._u32.GetSystemMetrics(1)))
        return (0, 0, w, h, 1.0)

    def create_overlay_window(self, ex_style: int, x: int, y: int, w: int, h: int) -> int:
        ready = threading.Event()
        hwnd_box: list[int] = [0]
        wda_box: list[bool] = [False]

        def _pump() -> None:
            hinst = self._k32.GetModuleHandleW(None)
            cls_name = f"SushiAnnotationOverlay_{threading.get_ident()}"
            wndproc_t = ctypes.WINFUNCTYPE(
                ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
            )

            load_cur = getattr(self._u32, "LoadCursorW", None)
            set_cur = getattr(self._u32, "SetCursor", None)
            arrow_cursor = (
                int(load_cur(None, ctypes.c_void_p(_IDC_ARROW)) or 0)
                if callable(load_cur)
                else 0
            )

            def _wndproc(hwnd: int, msg: int, wparam: int, lparam: int) -> int:
                if msg == _WM_NCHITTEST:
                    return _HTTRANSPARENT
                if (
                    msg == _WM_SETCURSOR
                    and (lparam & 0xFFFF) == _HTCLIENT
                    and arrow_cursor
                    and callable(set_cur)
                ):
                    set_cur(arrow_cursor)
                    return 1
                if msg == _WM_PAINT:
                    begin_fn = getattr(self._u32, "BeginPaint", None)
                    end_fn = getattr(self._u32, "EndPaint", None)
                    if callable(begin_fn) and callable(end_fn):
                        ps = _PAINTSTRUCT()
                        hdc = begin_fn(hwnd, ctypes.byref(ps))
                        if hdc:
                            end_fn(hwnd, ctypes.byref(ps))
                        return 0
                if msg == _WM_APP_QUIT:
                    self._u32.DestroyWindow(hwnd)
                    return 0
                if msg == _WM_DESTROY:
                    self._u32.PostQuitMessage(0)
                    return 0
                return int(self._u32.DefWindowProcW(hwnd, msg, wparam, lparam))

            self._wndproc_ref = wndproc_t(_wndproc)
            wc = _WNDCLASSEXW()
            wc.cbSize = ctypes.sizeof(_WNDCLASSEXW)
            wc.lpfnWndProc = self._wndproc_ref
            wc.hInstance = hinst
            wc.hCursor = arrow_cursor
            wc.lpszClassName = cls_name
            self._u32.RegisterClassExW(ctypes.byref(wc))

            initial_ex_style = int(ex_style) & ~WS_EX_LAYERED
            hwnd = int(
                self._u32.CreateWindowExW(
                    initial_ex_style,
                    cls_name,
                    "SushiAnnotationOverlay",
                    WS_POPUP,
                    int(x),
                    int(y),
                    int(w),
                    int(h),
                    None,
                    None,
                    hinst,
                    None,
                )
            )
            hwnd_box[0] = hwnd
            self._hwnd = hwnd
            if hwnd:
                # Set WDA_EXCLUDEFROMCAPTURE before enabling WS_EX_LAYERED for Win10/11 DWM.
                wda_box[0] = bool(self._u32.SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE))
                if int(ex_style) & WS_EX_LAYERED:
                    self._u32.SetWindowLongPtrW(hwnd, _GWL_EXSTYLE, int(ex_style))
            ready.set()
            if not hwnd:
                return

            msg = wintypes.MSG()
            while self._u32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                self._u32.TranslateMessage(ctypes.byref(msg))
                self._u32.DispatchMessageW(ctypes.byref(msg))

        t = threading.Thread(target=_pump, name="sushi-annotation-overlay", daemon=True)
        self._pump_thread = t
        t.start()
        ready.wait(timeout=1.0)
        self._wda_excluded = wda_box[0]
        return hwnd_box[0]

    def set_window_display_affinity(self, hwnd: int, affinity: int) -> bool:
        if not hwnd:
            return False
        if affinity == WDA_EXCLUDEFROMCAPTURE and getattr(self, "_wda_excluded", False):
            return True
        return bool(self._u32.SetWindowDisplayAffinity(hwnd, affinity))

    def update_layered_bitmap(
        self, hwnd: int, width: int, height: int, premul_bgra: bytes
    ) -> bool:
        if not hwnd:
            return False
        bmi = _BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = width
        bmi.bmiHeader.biHeight = -height
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32

        hdc_screen = self._u32.GetDC(None)
        hdc_mem = self._g32.CreateCompatibleDC(hdc_screen)
        bits = ctypes.c_void_p()
        hbmp = self._g32.CreateDIBSection(
            hdc_mem, ctypes.byref(bmi), 0, ctypes.byref(bits), None, 0
        )
        old_obj = 0
        ok = False
        try:
            if hbmp and bits.value:
                ctypes.memmove(bits.value, premul_bgra, len(premul_bgra))
                old_obj = self._g32.SelectObject(hdc_mem, hbmp)
                pt_src = wintypes.POINT(0, 0)
                sz = wintypes.SIZE(width, height)
                blend = _BLENDFUNCTION(AC_SRC_OVER, 0, 255, AC_SRC_ALPHA)
                ok = bool(
                    self._u32.UpdateLayeredWindow(
                        hwnd,
                        hdc_screen,
                        None,
                        ctypes.byref(sz),
                        hdc_mem,
                        ctypes.byref(pt_src),
                        0,
                        ctypes.byref(blend),
                        ULW_ALPHA,
                    )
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
        return ok

    def set_visible(self, hwnd: int, visible: bool) -> None:
        if not hwnd:
            return
        self._u32.ShowWindow(hwnd, SW_SHOWNOACTIVATE if visible else SW_HIDE)

    def destroy_window(self, hwnd: int) -> None:
        if hwnd:
            with contextlib.suppress(Exception):
                self._u32.PostMessageW(hwnd, _WM_APP_QUIT, 0, 0)
        if self._pump_thread is not None and self._pump_thread.is_alive():
            self._pump_thread.join(timeout=1.0)
        self._pump_thread = None
        self._hwnd = 0


class _HeadlessAnnotationOverlayBackend:
    """No-op headless backend for non-Windows CI or headless runs."""

    def __init__(self, width: int = 1920, height: int = 1080, dpi_scale: float = 1.0) -> None:
        self._w = width
        self._h = height
        self._dpi = dpi_scale
        self._hwnd = 0xBEEF

    def get_monitor_metrics(self) -> tuple[int, int, int, int, float]:
        return (0, 0, self._w, self._h, self._dpi)

    def get_cursor_pos(self) -> tuple[int, int]:
        return (self._w // 2, self._h // 2)

    def create_overlay_window(self, ex_style: int, x: int, y: int, w: int, h: int) -> int:
        del ex_style, x, y, w, h
        return self._hwnd

    def set_window_display_affinity(self, hwnd: int, affinity: int) -> bool:
        del hwnd, affinity
        return True

    def update_layered_bitmap(
        self, hwnd: int, width: int, height: int, premul_bgra: bytes
    ) -> bool:
        del hwnd, width, height, premul_bgra
        return True

    def set_visible(self, hwnd: int, visible: bool) -> None:
        del hwnd, visible

    def destroy_window(self, hwnd: int) -> None:
        del hwnd


@dataclass(frozen=True, slots=True)
class _CirclePrim:
    x: float
    y: float
    radius: float
    label: str | None
    color: tuple[int, int, int, int]


@dataclass(frozen=True, slots=True)
class _BoxPrim:
    x1: float
    y1: float
    x2: float
    y2: float
    label: str | None
    color: tuple[int, int, int, int]


@dataclass(frozen=True, slots=True)
class _ArrowPrim:
    x1: float
    y1: float
    x2: float
    y2: float
    color: tuple[int, int, int, int]


@dataclass(frozen=True, slots=True)
class _TextCardPrim:
    text: str
    position: TextPosition
    bg_color: tuple[int, int, int, int]
    text_color: tuple[int, int, int, int]


@dataclass(frozen=True, slots=True)
class _VirtualPointerPrim:
    x: float
    y: float
    label: str | None
    color: tuple[int, int, int, int]
    normalized: bool = True


_Primitive = _CirclePrim | _BoxPrim | _ArrowPrim | _TextCardPrim | _VirtualPointerPrim


class AnnotationOverlay:
    """Click-through, capture-excluded Win32 vector annotation overlay (`0 Hz` idle)."""

    def __init__(
        self,
        *,
        backend: OverlayBackendProtocol | None = None,
        headless: bool = False,
        default_accent_color: str = "#EAB143",
        default_bg_color: str = "#15120FEB",
        default_text_color: str = "#F0E9DD",
        on_change: Callable[[str], None] | None = None,
    ) -> None:
        if backend is not None:
            self._backend: OverlayBackendProtocol = backend
        elif headless or not _IS_WIN:
            self._backend = _HeadlessAnnotationOverlayBackend()
        else:
            self._backend = _Win32AnnotationOverlayBackend()

        self._accent_rgba = parse_overlay_color(default_accent_color)
        self._bg_rgba = parse_overlay_color(default_bg_color)
        self._text_rgba = parse_overlay_color(default_text_color)
        self._on_change = on_change

        self._lock = threading.RLock()
        self._hwnd: int = 0
        self._wda_affinity: int = 0
        self._primitives: list[_Primitive] = []
        self._ttl_timer: threading.Timer | None = None
        self._pointer_ttl_timer: threading.Timer | None = None
        self._virtual_pointer_enabled: bool = False
        self._closed: bool = False

    @property
    def virtual_pointer_enabled(self) -> bool:
        """True when optional secondary virtual pointer rendering is enabled."""
        with self._lock:
            return self._virtual_pointer_enabled

    def set_virtual_pointer_enabled(self, enabled: bool) -> bool:
        """Enable or disable the secondary click-through virtual pointer overlay."""
        flag = bool(enabled)
        with self._lock:
            self._virtual_pointer_enabled = flag
            if not flag:
                self._cancel_pointer_ttl_locked()
                had_ptr = any(isinstance(p, _VirtualPointerPrim) for p in self._primitives)
                if had_ptr:
                    self._primitives = [
                        p for p in self._primitives if not isinstance(p, _VirtualPointerPrim)
                    ]
                    self._render_locked()
        return flag

    @property
    def primitive_count(self) -> int:
        with self._lock:
            return len(self._primitives)

    @property
    def wda_affinity(self) -> int:
        with self._lock:
            return self._wda_affinity

    def set_theme_colors(
        self,
        *,
        bg_color: str | None = None,
        text_color: str | None = None,
        accent_color: str | None = None,
    ) -> None:
        """Validate and update default overlay colors; re-renders if primitives are visible."""
        new_bg = parse_overlay_color(bg_color) if bg_color is not None else None
        new_txt = parse_overlay_color(text_color) if text_color is not None else None
        new_acc = parse_overlay_color(accent_color) if accent_color is not None else None
        with self._lock:
            if new_bg is not None:
                self._bg_rgba = new_bg
            if new_txt is not None:
                self._text_rgba = new_txt
            if new_acc is not None:
                self._accent_rgba = new_acc
            if self._primitives:
                self._render_locked()

    def _ensure_window_locked(self) -> tuple[int, int, int, int, int, float]:
        ox, oy, w, h, dpi_scale = self._backend.get_monitor_metrics()
        if not self._hwnd:
            hwnd = self._backend.create_overlay_window(OVERLAY_EX_STYLE, ox, oy, w, h)
            if not hwnd:
                raise RuntimeError("Failed to create Win32 annotation overlay window.")
            ok = self._backend.set_window_display_affinity(hwnd, WDA_EXCLUDEFROMCAPTURE)
            if not ok:
                logger.warning("annotation_overlay.wda_exclude_failed hwnd=%s", hwnd)
            else:
                self._wda_affinity = WDA_EXCLUDEFROMCAPTURE
            self._hwnd = hwnd
        return (self._hwnd, ox, oy, w, h, dpi_scale)

    def _cancel_ttl_locked(self) -> None:
        if self._ttl_timer is not None:
            self._ttl_timer.cancel()
            self._ttl_timer = None

    def _cancel_pointer_ttl_locked(self) -> None:
        if self._pointer_ttl_timer is not None:
            self._pointer_ttl_timer.cancel()
            self._pointer_ttl_timer = None

    def _render_locked(self) -> None:
        from PIL import Image, ImageDraw, ImageFont

        if self._closed:
            return
        hwnd, ox, oy, w, h, dpi_scale = self._ensure_window_locked()
        if not self._primitives:
            self._backend.set_visible(hwnd, False)
            return

        canvas = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        stroke_w = scale_for_dpi(3.0, dpi_scale)
        font_px = scale_for_dpi(16.0, dpi_scale)
        try:
            font: Any = ImageFont.truetype("segoeui.ttf", font_px)
        except OSError:
            font = ImageFont.load_default()

        for prim in self._primitives:
            if isinstance(prim, _CirclePrim):
                cx, cy = map_normalized_coord(prim.x, prim.y, width=w, height=h)
                r = scale_for_dpi(prim.radius, dpi_scale)
                pad = stroke_w + 4
                x0 = max(0, cx - r - pad)
                y0 = max(0, cy - r - pad)
                x1 = min(w, cx + r + pad)
                y1 = min(h, cy + r + pad)
                bw, bh = max(1, x1 - x0), max(1, y1 - y0)
                ss = Image.new("RGBA", (bw * 2, bh * 2), (0, 0, 0, 0))
                sd = ImageDraw.Draw(ss)
                lcx, lcy = (cx - x0) * 2, (cy - y0) * 2
                lr = r * 2
                sd.ellipse(
                    [lcx - lr, lcy - lr, lcx + lr, lcy + lr],
                    outline=prim.color,
                    width=stroke_w * 2,
                )
                aa = ss.resize((bw, bh), Image.Resampling.LANCZOS)
                canvas.alpha_composite(aa, (x0, y0))
                ss.close()
                aa.close()
                if prim.label:
                    self._draw_label_pill(
                        canvas, font, prim.label, cx, max(8, cy - r - font_px - 14), dpi_scale
                    )
            elif isinstance(prim, _BoxPrim):
                px1, py1 = map_normalized_coord(prim.x1, prim.y1, width=w, height=h)
                px2, py2 = map_normalized_coord(prim.x2, prim.y2, width=w, height=h)
                lx0, lx1 = min(px1, px2), max(px1, px2)
                ly0, ly1 = min(py1, py2), max(py1, py2)
                draw = ImageDraw.Draw(canvas)
                draw.rectangle([lx0, ly0, lx1, ly1], outline=prim.color, width=stroke_w)
                if prim.label:
                    self._draw_label_pill(
                        canvas, font, prim.label, (lx0 + lx1) // 2, max(8, ly0 - font_px - 14),
                        dpi_scale,
                    )
            elif isinstance(prim, _ArrowPrim):
                px1, py1 = map_normalized_coord(prim.x1, prim.y1, width=w, height=h)
                px2, py2 = map_normalized_coord(prim.x2, prim.y2, width=w, height=h)
                self._draw_arrow_aa(canvas, px1, py1, px2, py2, prim.color, stroke_w, dpi_scale)
            elif isinstance(prim, _TextCardPrim):
                self._draw_text_card(
                    canvas,
                    font,
                    prim.text,
                    prim.position,
                    prim.bg_color,
                    prim.text_color,
                    ox,
                    oy,
                    w,
                    h,
                    dpi_scale,
                )
            elif isinstance(prim, _VirtualPointerPrim):
                if prim.normalized:
                    px, py = map_normalized_coord(prim.x, prim.y, width=w, height=h)
                else:
                    px = max(0, min(w - 1, round(prim.x - ox)))
                    py = max(0, min(h - 1, round(prim.y - oy)))
                self._draw_virtual_pointer(canvas, font, px, py, prim.label, prim.color, dpi_scale)

        premul = _premultiply_bgra(canvas)
        canvas.close()
        self._backend.update_layered_bitmap(hwnd, w, h, premul)
        self._backend.set_visible(hwnd, True)

    def _draw_arrow_aa(
        self,
        canvas: Any,
        x1: int,
        y1: int,
        x2: int,
        y2: int,
        color: tuple[int, int, int, int],
        stroke_w: int,
        dpi_scale: float,
    ) -> None:
        from PIL import Image, ImageDraw

        head_len = scale_for_dpi(16.0, dpi_scale)
        pad = head_len + stroke_w + 4
        bx0 = max(0, min(x1, x2) - pad)
        by0 = max(0, min(y1, y2) - pad)
        bx1 = min(canvas.width, max(x1, x2) + pad)
        by1 = min(canvas.height, max(y1, y2) + pad)
        bw, bh = max(1, bx1 - bx0), max(1, by1 - by0)
        ss = Image.new("RGBA", (bw * 2, bh * 2), (0, 0, 0, 0))
        sd = ImageDraw.Draw(ss)
        sx1, sy1 = (x1 - bx0) * 2, (y1 - by0) * 2
        sx2, sy2 = (x2 - bx0) * 2, (y2 - by0) * 2
        sd.line([(sx1, sy1), (sx2, sy2)], fill=color, width=stroke_w * 2)
        angle = math.atan2(sy2 - sy1, sx2 - sx1)
        wing = head_len * 2
        p1 = (
            sx2 - wing * math.cos(angle - math.pi / 6),
            sy2 - wing * math.sin(angle - math.pi / 6),
        )
        p2 = (
            sx2 - wing * math.cos(angle + math.pi / 6),
            sy2 - wing * math.sin(angle + math.pi / 6),
        )
        sd.polygon([(sx2, sy2), p1, p2], fill=color)
        aa = ss.resize((bw, bh), Image.Resampling.LANCZOS)
        canvas.alpha_composite(aa, (bx0, by0))
        ss.close()
        aa.close()

    def _draw_label_pill(
        self,
        canvas: Any,
        font: Any,
        label: str,
        cx: int,
        top_y: int,
        dpi_scale: float,
    ) -> None:
        from PIL import ImageDraw

        draw = ImageDraw.Draw(canvas)
        bbox = draw.textbbox((0, 0), label, font=font)
        tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
        pad_x = scale_for_dpi(10.0, dpi_scale)
        pad_y = scale_for_dpi(5.0, dpi_scale)
        rw, rh = tw + pad_x * 2, th + pad_y * 2
        rx0 = max(8, min(canvas.width - rw - 8, cx - rw // 2))
        ry0 = max(8, min(canvas.height - rh - 8, top_y))
        draw.rectangle(
            [rx0, ry0, rx0 + rw, ry0 + rh],
            fill=self._bg_rgba,
            outline=self._accent_rgba,
        )
        draw.text((rx0 + pad_x, ry0 + pad_y - bbox[1]), label, fill=self._text_rgba, font=font)

    def _draw_text_card(
        self,
        canvas: Any,
        font: Any,
        text: str,
        position: TextPosition,
        bg_color: tuple[int, int, int, int],
        text_color: tuple[int, int, int, int],
        ox: int,
        oy: int,
        w: int,
        h: int,
        dpi_scale: float,
    ) -> None:
        from PIL import ImageDraw

        draw = ImageDraw.Draw(canvas)
        bbox = draw.textbbox((0, 0), text, font=font)
        tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
        pad_x = scale_for_dpi(16.0, dpi_scale)
        pad_y = scale_for_dpi(10.0, dpi_scale)
        rw, rh = tw + pad_x * 2, th + pad_y * 2
        margin = scale_for_dpi(28.0, dpi_scale)

        if position == "bottom-center":
            rx0 = (w - rw) // 2
            ry0 = h - rh - margin
        elif position == "near-cursor":
            cur_x, cur_y = self._backend.get_cursor_pos()
            lx, ly = cur_x - ox, cur_y - oy
            rx0 = max(12, min(w - rw - 12, lx + scale_for_dpi(18.0, dpi_scale)))
            ry0 = max(12, min(h - rh - 12, ly + scale_for_dpi(18.0, dpi_scale)))
        else:
            rx0 = (w - rw) // 2
            ry0 = margin

        draw.rectangle(
            [rx0, ry0, rx0 + rw, ry0 + rh],
            fill=bg_color,
            outline=self._accent_rgba,
            width=scale_for_dpi(2.0, dpi_scale),
        )
        draw.text((rx0 + pad_x, ry0 + pad_y - bbox[1]), text, fill=text_color, font=font)

    def _draw_virtual_pointer(
        self,
        canvas: Any,
        font: Any,
        px: int,
        py: int,
        label: str | None,
        color: tuple[int, int, int, int],
        dpi_scale: float,
    ) -> None:
        from PIL import Image, ImageDraw

        size = scale_for_dpi(26.0, dpi_scale)
        pad = scale_for_dpi(6.0, dpi_scale)
        bx0 = max(0, px - pad)
        by0 = max(0, py - pad)
        bx1 = min(canvas.width, px + size + pad)
        by1 = min(canvas.height, py + size + pad)
        bw, bh = max(1, bx1 - bx0), max(1, by1 - by0)
        ss = Image.new("RGBA", (bw * 2, bh * 2), (0, 0, 0, 0))
        sd = ImageDraw.Draw(ss)
        lx, ly = (px - bx0) * 2, (py - by0) * 2
        s = size * 2
        poly = [
            (lx, ly),
            (lx, ly + int(s * 0.88)),
            (lx + int(s * 0.24), ly + int(s * 0.66)),
            (lx + int(s * 0.42), ly + int(s * 0.96)),
            (lx + int(s * 0.56), ly + int(s * 0.88)),
            (lx + int(s * 0.38), ly + int(s * 0.58)),
            (lx + int(s * 0.68), ly + int(s * 0.56)),
        ]
        # Dark outer halo + crisp accent pointer arrow (does not move physical mouse)
        sd.polygon(poly, fill=color, outline=(12, 18, 22, 245))
        halo_ring = max(4, scale_for_dpi(3.0, dpi_scale) * 2)
        sd.ellipse(
            [lx - halo_ring, ly - halo_ring, lx + halo_ring, ly + halo_ring],
            outline=color,
            width=max(2, scale_for_dpi(1.5, dpi_scale) * 2),
        )
        aa = ss.resize((bw, bh), Image.Resampling.LANCZOS)
        canvas.alpha_composite(aa, (bx0, by0))
        ss.close()
        aa.close()
        if label:
            pill_cx = min(canvas.width - 24, px + size + scale_for_dpi(28.0, dpi_scale))
            pill_y = max(8, min(canvas.height - 28, py + scale_for_dpi(6.0, dpi_scale)))
            self._draw_label_pill(canvas, font, label, pill_cx, pill_y, dpi_scale)

    def show_virtual_pointer(
        self,
        x: float,
        y: float,
        *,
        label: str | None = None,
        color: str | None = None,
        normalized: bool = True,
        ttl_ms: int | None = 1500,
    ) -> str:
        """Render a click-through secondary pointer indicator without moving the real cursor."""
        rgba = parse_overlay_color(color) if color is not None else self._accent_rgba
        with self._lock:
            if not self._virtual_pointer_enabled:
                return "Virtual pointer disabled"
            self._cancel_pointer_ttl_locked()
            self._primitives = [
                p for p in self._primitives if not isinstance(p, _VirtualPointerPrim)
            ]
            self._primitives.append(
                _VirtualPointerPrim(
                    x=float(x),
                    y=float(y),
                    label=label.strip() if label else None,
                    color=rgba,
                    normalized=bool(normalized),
                )
            )
            self._render_locked()
            if ttl_ms is not None and int(ttl_ms) > 0:
                timer = threading.Timer(int(ttl_ms) / 1000.0, self.clear_virtual_pointer)
                timer.daemon = True
                timer.start()
                self._pointer_ttl_timer = timer
        return f"Moved virtual pointer to ({x}, {y})"

    def clear_virtual_pointer(self) -> str:
        """Remove only the secondary virtual pointer primitive and hide if overlay is empty."""
        with self._lock:
            self._cancel_pointer_ttl_locked()
            before = len(self._primitives)
            self._primitives = [
                p for p in self._primitives if not isinstance(p, _VirtualPointerPrim)
            ]
            if len(self._primitives) != before:
                if self._primitives:
                    self._render_locked()
                elif self._hwnd:
                    self._backend.set_visible(self._hwnd, False)
        return "Cleared virtual pointer"

    def draw_circle(
        self,
        x: float,
        y: float,
        radius: float = 36,
        label: str | None = None,
        color: str | None = None,
    ) -> str:
        """Draw an anti-aliased circle at normalized `0..1000` coordinates."""
        rgba = parse_overlay_color(color) if color is not None else self._accent_rgba
        with self._lock:
            self._primitives.append(_CirclePrim(x=x, y=y, radius=radius, label=label, color=rgba))
            self._render_locked()
        return f"Drew circle at ({x}, {y})"

    def draw_box(
        self,
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        label: str | None = None,
        color: str | None = None,
    ) -> str:
        """Draw a bounding box at normalized `0..1000` coordinates."""
        rgba = parse_overlay_color(color) if color is not None else self._accent_rgba
        with self._lock:
            self._primitives.append(_BoxPrim(x1=x1, y1=y1, x2=x2, y2=y2, label=label, color=rgba))
            self._render_locked()
        return f"Drew box ({x1}, {y1})->({x2}, {y2})"

    def draw_arrow(
        self,
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        color: str | None = None,
    ) -> str:
        """Draw an anti-aliased directional arrow at normalized `0..1000` coordinates."""
        rgba = parse_overlay_color(color) if color is not None else self._accent_rgba
        with self._lock:
            self._primitives.append(_ArrowPrim(x1=x1, y1=y1, x2=x2, y2=y2, color=rgba))
            self._render_locked()
        return f"Drew arrow ({x1}, {y1})->({x2}, {y2})"

    def show_overlay_text(
        self,
        text: str,
        position: TextPosition = "top-center",
        bg_color: str | None = None,
        text_color: str | None = None,
        ttl_ms: int | None = None,
    ) -> str:
        """Show a sleek floating on-screen text card without stealing focus."""
        bg_rgba = parse_overlay_color(bg_color) if bg_color is not None else self._bg_rgba
        txt_rgba = parse_overlay_color(text_color) if text_color is not None else self._text_rgba
        pos: TextPosition = (
            position if position in ("top-center", "bottom-center", "near-cursor") else "top-center"
        )
        with self._lock:
            self._cancel_ttl_locked()
            self._primitives = [p for p in self._primitives if not isinstance(p, _TextCardPrim)]
            self._primitives.append(
                _TextCardPrim(
                    text=text.strip(), position=pos, bg_color=bg_rgba, text_color=txt_rgba
                )
            )
            self._render_locked()
            if ttl_ms is not None and int(ttl_ms) > 0:
                timer = threading.Timer(int(ttl_ms) / 1000.0, self.clear_overlay)
                timer.daemon = True
                timer.start()
                self._ttl_timer = timer
        return f"Displayed overlay text ({pos})"

    def clear_overlay(self) -> str:
        """Instantly clear all annotations and hide the overlay (`0` visible pixels)."""
        with self._lock:
            self._cancel_ttl_locked()
            self._cancel_pointer_ttl_locked()
            self._primitives.clear()
            if self._hwnd:
                self._backend.set_visible(self._hwnd, False)
        return "Cleared overlay"

    def handle_tool_action(self, action: str, args: dict[str, Any]) -> str:
        """Dispatch Skydive / Coach Mode tool calls (`coach_*` or legacy `annotate_*`)."""
        act = action.strip().lower()
        if act in ("clear_overlay", "coach_clear"):
            return self.clear_overlay()
        if act == "clear_virtual_pointer":
            return self.clear_virtual_pointer()
        if act == "virtual_pointer":
            raw_ttl = args.get("ttl_ms", 1500)
            return self.show_virtual_pointer(
                x=float(args.get("x", 500)),
                y=float(args.get("y", 500)),
                label=str(args["label"]) if args.get("label") else None,
                color=str(args["color"]) if args.get("color") else None,
                normalized=bool(args.get("normalized", True)),
                ttl_ms=int(raw_ttl) if raw_ttl is not None else None,
            )
        if act in ("show_overlay_text", "coach_text"):
            return self.show_overlay_text(
                text=str(args.get("text") or ""),
                position=str(args.get("position") or "top-center"),  # type: ignore[arg-type]
                bg_color=str(args["bg_color"]) if args.get("bg_color") else None,
                text_color=str(args["text_color"]) if args.get("text_color") else None,
                ttl_ms=int(args["ttl_ms"]) if args.get("ttl_ms") is not None else None,
            )
        if act in ("annotate_screen", "coach_highlight"):
            kind = str(args.get("kind") or "circle").strip().lower()
            color = str(args["color"]) if args.get("color") else None
            label = str(args["label"]) if args.get("label") else None
            if kind == "box":
                return self.draw_box(
                    float(args.get("x1", 0)),
                    float(args.get("y1", 0)),
                    float(args.get("x2", 100)),
                    float(args.get("y2", 100)),
                    label=label,
                    color=color,
                )
            if kind == "arrow":
                return self.draw_arrow(
                    float(args.get("x1", 0)),
                    float(args.get("y1", 0)),
                    float(args.get("x2", 100)),
                    float(args.get("y2", 100)),
                    color=color,
                )
            return self.draw_circle(
                float(args.get("x", 500)),
                float(args.get("y", 500)),
                radius=float(args.get("radius", 36)),
                label=label,
                color=color,
            )
        raise ValueError(f"Unsupported overlay action '{action}'.")

    def close(self) -> None:
        """Tear down overlay timers and destroy the Win32 window."""
        with self._lock:
            self._closed = True
            self._cancel_ttl_locked()
            self._cancel_pointer_ttl_locked()
            self._primitives.clear()
            hwnd = self._hwnd
            self._hwnd = 0
        if hwnd:
            self._backend.destroy_window(hwnd)
