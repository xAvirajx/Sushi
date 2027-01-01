"""Pure Win32 GDI Skydive-style branded live cursor, ripple & target highlight overlay."""

from __future__ import annotations

import contextlib
import ctypes
import logging
import sys
import threading
import time
from ctypes import wintypes
from typing import Any, Protocol

from sushi.presence.pill import (
    _BITMAPINFO,
    _BITMAPINFOHEADER,
    _BLENDFUNCTION,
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
from sushi.ui.themes import get_theme_palette

logger = logging.getLogger(__name__)

_IS_WIN = sys.platform == "win32"

WS_EX_TRANSPARENT = 0x00000020
CURSOR_OVERLAY_EX_STYLE = (
    WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
)

_WM_DESTROY = 0x0002
_WM_NCHITTEST = 0x0084
_WM_APP_QUIT = 0x8041
_HTTRANSPARENT = -1
_GWL_EXSTYLE = -20
_FRAME_INTERVAL_S = 1.0 / 60.0


def ease_out_cubic(t: float) -> float:
    """Smooth ease-out cubic interpolation curve in `[0.0, 1.0]`."""
    clamped = max(0.0, min(1.0, float(t)))
    return 1.0 - (1.0 - clamped) ** 3


def _hex_to_rgb(
    hex_color: str, fallback: tuple[int, int, int] = (45, 212, 191)
) -> tuple[int, int, int]:
    raw = str(hex_color or "").strip().lstrip("#")
    if len(raw) != 6:
        return fallback
    try:
        return (int(raw[0:2], 16), int(raw[2:4], 16), int(raw[4:6], 16))
    except ValueError:
        return fallback


class CursorOverlayBackendProtocol(Protocol):
    """Testable layered-window backend for the branded live cursor overlay."""

    def get_monitor_metrics(self) -> tuple[int, int, int, int, float]: ...

    def create_overlay_window(self, ex_style: int, x: int, y: int, w: int, h: int) -> int: ...

    def set_window_display_affinity(self, hwnd: int, affinity: int) -> bool: ...

    def update_layered_bitmap(
        self, hwnd: int, x: int, y: int, width: int, height: int, premul_bgra: bytes
    ) -> bool: ...

    def set_visible(self, hwnd: int, visible: bool) -> None: ...

    def destroy_window(self, hwnd: int) -> None: ...


class _HeadlessCursorOverlayBackend:
    """No-op headless backend for non-Windows CI or `--headless` runs."""

    def __init__(self, width: int = 1920, height: int = 1080) -> None:
        self._w = width
        self._h = height

    def get_monitor_metrics(self) -> tuple[int, int, int, int, float]:
        return (0, 0, self._w, self._h, 1.0)

    def create_overlay_window(self, ex_style: int, x: int, y: int, w: int, h: int) -> int:
        del ex_style, x, y, w, h
        return 0xC000

    def set_window_display_affinity(self, hwnd: int, affinity: int) -> bool:
        del hwnd, affinity
        return True

    def update_layered_bitmap(
        self, hwnd: int, x: int, y: int, width: int, height: int, premul_bgra: bytes
    ) -> bool:
        del hwnd, x, y, width, height, premul_bgra
        return True

    def set_visible(self, hwnd: int, visible: bool) -> None:
        del hwnd, visible

    def destroy_window(self, hwnd: int) -> None:
        del hwnd


class _Win32CursorOverlayBackend:
    """Lightweight pure-Win32 GDI `UpdateLayeredWindow` click-through sprite backend."""

    def __init__(self) -> None:
        if not _IS_WIN:
            raise RuntimeError("Win32 cursor overlay requires Windows.")
        self._u32 = ctypes.windll.user32
        self._g32 = ctypes.windll.gdi32
        self._k32 = ctypes.windll.kernel32
        self._bind_apis()
        self._wndproc_ref: Any = None
        self._pump_thread: threading.Thread | None = None
        self._wda_excluded = False

    def _bind_apis(self) -> None:
        u32, g32, k32 = self._u32, self._g32, self._k32
        u32.GetSystemMetrics.argtypes = [ctypes.c_int]
        u32.GetSystemMetrics.restype = ctypes.c_int
        u32.RegisterClassExW.argtypes = [ctypes.POINTER(_WNDCLASSEXW)]
        u32.RegisterClassExW.restype = wintypes.ATOM
        u32.CreateWindowExW.argtypes = [
            wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            wintypes.HWND, wintypes.HMENU, wintypes.HMODULE, wintypes.LPVOID,
        ]
        u32.CreateWindowExW.restype = wintypes.HWND
        u32.DefWindowProcW.argtypes = [
            wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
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
            ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT
        ]
        u32.GetMessageW.restype = ctypes.c_int
        u32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
        u32.TranslateMessage.restype = wintypes.BOOL
        u32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
        u32.DispatchMessageW.restype = ctypes.c_ssize_t
        u32.SetWindowDisplayAffinity.argtypes = [wintypes.HWND, wintypes.DWORD]
        u32.SetWindowDisplayAffinity.restype = wintypes.BOOL
        u32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
        u32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
        u32.UpdateLayeredWindow.argtypes = [
            wintypes.HWND, wintypes.HDC, ctypes.POINTER(wintypes.POINT),
            ctypes.POINTER(wintypes.SIZE), wintypes.HDC, ctypes.POINTER(wintypes.POINT),
            wintypes.COLORREF, ctypes.POINTER(_BLENDFUNCTION), wintypes.DWORD,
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
            wintypes.HDC, ctypes.POINTER(_BITMAPINFO), wintypes.UINT,
            ctypes.POINTER(ctypes.c_void_p), wintypes.HANDLE, wintypes.DWORD,
        ]
        g32.CreateDIBSection.restype = wintypes.HBITMAP

        k32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        k32.GetModuleHandleW.restype = wintypes.HMODULE

    def get_monitor_metrics(self) -> tuple[int, int, int, int, float]:
        vx = int(self._u32.GetSystemMetrics(76) or 0)
        vy = int(self._u32.GetSystemMetrics(77) or 0)
        vw = int(self._u32.GetSystemMetrics(78) or 0)
        vh = int(self._u32.GetSystemMetrics(79) or 0)
        if vw <= 0 or vh <= 0:
            vx, vy = 0, 0
            vw = max(1, int(self._u32.GetSystemMetrics(0) or 1920))
            vh = max(1, int(self._u32.GetSystemMetrics(1) or 1080))
        return (vx, vy, vw, vh, 1.0)

    def create_overlay_window(self, ex_style: int, x: int, y: int, w: int, h: int) -> int:
        ready = threading.Event()
        hwnd_box: list[int] = [0]
        wda_box: list[bool] = [False]

        def _pump() -> None:
            hinst = self._k32.GetModuleHandleW(None)
            cls_name = f"SushiCursorOverlay_{threading.get_ident()}"
            wndproc_t = ctypes.WINFUNCTYPE(
                ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
            )

            def _wndproc(hwnd: int, msg: int, wparam: int, lparam: int) -> int:
                if msg == _WM_NCHITTEST:
                    return _HTTRANSPARENT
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
            wc.lpszClassName = cls_name
            self._u32.RegisterClassExW(ctypes.byref(wc))

            initial_ex_style = int(ex_style) & ~WS_EX_LAYERED
            hwnd = int(
                self._u32.CreateWindowExW(
                    initial_ex_style,
                    cls_name,
                    "SushiCursorOverlay",
                    WS_POPUP,
                    int(x),
                    int(y),
                    max(1, int(w)),
                    max(1, int(h)),
                    None,
                    None,
                    hinst,
                    None,
                )
                or 0
            )
            hwnd_box[0] = hwnd
            if hwnd:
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

        t = threading.Thread(target=_pump, name="sushi-cursor-overlay", daemon=True)
        self._pump_thread = t
        t.start()
        ready.wait(timeout=1.0)
        self._wda_excluded = wda_box[0]
        return hwnd_box[0]

    def set_window_display_affinity(self, hwnd: int, affinity: int) -> bool:
        if not hwnd:
            return False
        if affinity == WDA_EXCLUDEFROMCAPTURE and self._wda_excluded:
            return True
        return bool(self._u32.SetWindowDisplayAffinity(hwnd, affinity))

    def update_layered_bitmap(
        self, hwnd: int, x: int, y: int, width: int, height: int, premul_bgra: bytes
    ) -> bool:
        if not hwnd or width <= 0 or height <= 0:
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
                pt_dst = wintypes.POINT(int(x), int(y))
                pt_src = wintypes.POINT(0, 0)
                sz = wintypes.SIZE(int(width), int(height))
                blend = _BLENDFUNCTION(AC_SRC_OVER, 0, 255, AC_SRC_ALPHA)
                ok = bool(
                    self._u32.UpdateLayeredWindow(
                        hwnd,
                        hdc_screen,
                        ctypes.byref(pt_dst),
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
        if hwnd:
            self._u32.ShowWindow(hwnd, SW_SHOWNOACTIVATE if visible else SW_HIDE)

    def destroy_window(self, hwnd: int) -> None:
        if hwnd:
            with contextlib.suppress(Exception):
                self._u32.PostMessageW(hwnd, _WM_APP_QUIT, 0, 0)
        if self._pump_thread is not None and self._pump_thread.is_alive():
            self._pump_thread.join(timeout=1.0)
        self._pump_thread = None


class CursorOverlay:
    """Click-through Skydive-style branded pointer with glide, ripples & target highlight."""

    def __init__(
        self,
        *,
        backend: CursorOverlayBackendProtocol | None = None,
        headless: bool = False,
        accent_hex: str = "#2DD4BF",
        badge_text: str = "Sushi",
        hide_after_ms: int = 1500,
    ) -> None:
        if backend is not None:
            self._backend: CursorOverlayBackendProtocol = backend
        elif headless or not _IS_WIN:
            self._backend = _HeadlessCursorOverlayBackend()
        else:
            self._backend = _Win32CursorOverlayBackend()

        self._accent_rgb = _hex_to_rgb(accent_hex)
        self._badge_text = badge_text
        self._hide_after_ms = max(0, int(hide_after_ms))
        self._lock = threading.RLock()
        self._hwnd: int = 0
        self._pos: tuple[int, int] = (400, 300)
        self._visible: bool = False
        self._highlight: tuple[int, int, int, int, str] | None = None
        self._hide_timer: threading.Timer | None = None
        self._closed: bool = False
        self.click_ripple_count: int = 0
        self._font_cache: dict[int, Any] = {}

    @property
    def position(self) -> tuple[int, int]:
        with self._lock:
            return self._pos

    @property
    def visible(self) -> bool:
        with self._lock:
            return self._visible

    @property
    def active_highlight(self) -> tuple[int, int, int, int, str] | None:
        with self._lock:
            return self._highlight

    def set_theme(
        self,
        accent: str = "teal",
        appearance: str = "dark",
        reduce_transparency: bool = False,
    ) -> None:
        """Match branded cursor accent glow to Sushi's active theme."""
        del reduce_transparency
        with contextlib.suppress(ValueError):
            pal = get_theme_palette(accent, appearance)
            with self._lock:
                self._accent_rgb = _hex_to_rgb(pal.accent_hex)

    def _load_font(self, size_px: int) -> Any:
        cached = self._font_cache.get(size_px)
        if cached is not None:
            return cached
        from PIL import ImageFont

        font: Any = None
        for candidate in (
            r"C:\Windows\Fonts\segoeuib.ttf",
            r"C:\Windows\Fonts\segoeui.ttf",
            r"C:\Windows\Fonts\arial.ttf",
        ):
            try:
                font = ImageFont.truetype(candidate, size=max(10, int(size_px)))
                break
            except OSError:
                continue
        if font is None:
            font = ImageFont.load_default()
        self._font_cache[size_px] = font
        return font

    def _ensure_window_locked(self) -> int:
        if self._hwnd:
            return self._hwnd
        hwnd = self._backend.create_overlay_window(CURSOR_OVERLAY_EX_STYLE, 0, 0, 140, 80)
        if hwnd:
            if not self._backend.set_window_display_affinity(hwnd, WDA_EXCLUDEFROMCAPTURE):
                logger.warning("cursor_overlay.wda_exclude_failed hwnd=%s", hwnd)
            self._hwnd = hwnd
        return self._hwnd

    def _cancel_hide_timer_locked(self) -> None:
        if self._hide_timer is not None:
            self._hide_timer.cancel()
            self._hide_timer = None

    def _arm_auto_hide_locked(self) -> None:
        self._cancel_hide_timer_locked()
        if self._hide_after_ms <= 0 or self._closed:
            return
        timer = threading.Timer(self._hide_after_ms / 1000.0, self.hide)
        timer.daemon = True
        self._hide_timer = timer
        timer.start()

    def _render_scene_locked(
        self,
        *,
        cx: int,
        cy: int,
        ripple_progress: float | None = None,
    ) -> None:
        from PIL import Image, ImageDraw

        if self._closed:
            return
        hwnd = self._ensure_window_locked()
        if not hwnd:
            return

        acc = self._accent_rgb
        hl = self._highlight

        # Bounding box around pointer sprite + badge + optional ripple + optional highlight box
        pad_r = 44 if ripple_progress is not None else 18
        x0 = cx - pad_r
        y0 = cy - pad_r
        x1 = cx + max(pad_r, 98)
        y1 = cy + max(pad_r, 56)

        if hl is not None:
            hx, hy, hw, hh, _hlabel = hl
            x0 = min(x0, hx - 12)
            y0 = min(y0, hy - 34)
            x1 = max(x1, hx + max(1, hw) + 12)
            y1 = max(y1, hy + max(1, hh) + 12)

        vx, vy, vw, vh, _dpi = self._backend.get_monitor_metrics()
        x0 = max(vx, int(x0))
        y0 = max(vy, int(y0))
        x1 = min(vx + vw, int(x1))
        y1 = min(vy + vh, int(y1))
        w = max(2, x1 - x0)
        h = max(2, y1 - y0)

        img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)

        # 1. Optional glowing rounded highlight box + floating pill label
        if hl is not None:
            hx, hy, hw, hh, hlabel = hl
            rx0, ry0 = hx - x0, hy - y0
            rx1, ry1 = rx0 + max(1, hw), ry0 + max(1, hh)
            draw.rounded_rectangle(
                [rx0 - 3, ry0 - 3, rx1 + 3, ry1 + 3],
                radius=11,
                outline=(*acc, 100),
                width=4,
            )
            draw.rounded_rectangle(
                [rx0, ry0, rx1, ry1],
                radius=8,
                fill=(*acc, 28),
                outline=(*acc, 240),
                width=2,
            )
            if hlabel:
                lbl_font = self._load_font(12)
                tb = draw.textbbox((0, 0), hlabel, font=lbl_font)
                tw, th = tb[2] - tb[0], tb[3] - tb[1]
                px0 = max(2, rx0)
                py0 = max(2, ry0 - th - 12)
                px1 = min(w - 2, px0 + tw + 16)
                py1 = py0 + th + 8
                draw.rounded_rectangle(
                    [px0, py0, px1, py1],
                    radius=10,
                    fill=(15, 19, 28, 232),
                    outline=(*acc, 220),
                    width=1,
                )
                draw.text(
                    (px0 + 8 - tb[0], py0 + 4 - tb[1]),
                    hlabel,
                    fill=(245, 250, 255, 255),
                    font=lbl_font,
                )

        # 2. Optional expanding concentric click ripple
        lx, ly = cx - x0, cy - y0
        if ripple_progress is not None:
            p = max(0.0, min(1.0, float(ripple_progress)))
            r_outer = int(8 + 30 * ease_out_cubic(p))
            r_inner = int(4 + 18 * ease_out_cubic(p))
            a_outer = int(220 * (1.0 - p))
            a_inner = int(170 * (1.0 - p))
            draw.ellipse(
                [lx - r_outer, ly - r_outer, lx + r_outer, ly + r_outer],
                outline=(*acc, a_outer),
                width=3,
            )
            draw.ellipse(
                [lx - r_inner, ly - r_inner, lx + r_inner, ly + r_inner],
                outline=(255, 255, 255, a_inner),
                width=2,
            )

        # 3. Crisp glowing pointer arrow + attached rounded "Sushi" pill badge
        arrow = [
            (lx, ly),
            (lx + 2, ly + 22),
            (lx + 8, ly + 17),
            (lx + 15, ly + 26),
            (lx + 19, ly + 23),
            (lx + 12, ly + 14),
            (lx + 20, ly + 13),
        ]
        # Soft outer glow under arrow
        draw.polygon([(px + 1, py + 2) for px, py in arrow], fill=(*acc, 90))
        draw.polygon(arrow, fill=(*acc, 255), outline=(255, 255, 255, 255), width=2)

        badge_font = self._load_font(12)
        bb = draw.textbbox((0, 0), self._badge_text, font=badge_font)
        bw, bh = bb[2] - bb[0], bb[3] - bb[1]
        bx0, by0 = lx + 18, ly + 20
        bx1, by1 = min(w - 2, bx0 + bw + 16), min(h - 2, by0 + bh + 10)
        if bx1 > bx0 + 8 and by1 > by0 + 8:
            draw.rounded_rectangle(
                [bx0, by0, bx1, by1],
                radius=9,
                fill=(14, 18, 28, 236),
                outline=(*acc, 235),
                width=2,
            )
            draw.text(
                (bx0 + 8 - bb[0], by0 + 5 - bb[1]),
                self._badge_text,
                fill=(245, 250, 255, 255),
                font=badge_font,
            )

        premul = _premultiply_bgra(img)
        img.close()
        self._backend.update_layered_bitmap(hwnd, x0, y0, w, h, premul)
        if not self._visible:
            self._backend.set_visible(hwnd, True)
            self._visible = True

    def move_to(self, x: int, y: int, *, duration_ms: int = 260) -> None:
        """Smoothly glide the branded cursor to `(x, y)` using ease-out cubic @ 60 FPS."""
        tx, ty = int(x), int(y)
        with self._lock:
            if self._closed:
                return
            sx, sy = self._pos
            self._cancel_hide_timer_locked()

        dur_s = max(0.0, float(duration_ms) / 1000.0)
        if dur_s <= 0.005 or (sx == tx and sy == ty):
            with self._lock:
                self._pos = (tx, ty)
                self._render_scene_locked(cx=tx, cy=ty)
                self._arm_auto_hide_locked()
            return

        start = time.monotonic()
        while True:
            t = min(1.0, (time.monotonic() - start) / dur_s)
            e = ease_out_cubic(t)
            cx = round(sx + (tx - sx) * e)
            cy = round(sy + (ty - sy) * e)
            with self._lock:
                if self._closed:
                    return
                self._pos = (cx, cy)
                self._render_scene_locked(cx=cx, cy=cy)
            if t >= 1.0:
                break
            time.sleep(_FRAME_INTERVAL_S)

        with self._lock:
            self._arm_auto_hide_locked()

    def pulse_click(self, x: int, y: int, *, duration_ms: int = 320) -> None:
        """Render expanding concentric accent click ripples centered at `(x, y)`."""
        tx, ty = int(x), int(y)
        with self._lock:
            if self._closed:
                return
            self._pos = (tx, ty)
            self.click_ripple_count += 1
            self._cancel_hide_timer_locked()

        dur_s = max(0.02, float(duration_ms) / 1000.0)
        start = time.monotonic()
        while True:
            p = min(1.0, (time.monotonic() - start) / dur_s)
            with self._lock:
                if self._closed:
                    return
                self._render_scene_locked(cx=tx, cy=ty, ripple_progress=p)
            if p >= 1.0:
                break
            time.sleep(_FRAME_INTERVAL_S)

        with self._lock:
            self._render_scene_locked(cx=tx, cy=ty, ripple_progress=None)
            self._arm_auto_hide_locked()

    def highlight_rect(self, x: int, y: int, w: int, h: int, label: str = "") -> None:
        """Show a subtle glowing rounded highlight box around the target control."""
        hx, hy, hw, hh = int(x), int(y), max(1, int(w)), max(1, int(h))
        clean_lbl = str(label or "").strip()[:36]
        with self._lock:
            if self._closed:
                return
            self._highlight = (hx, hy, hw, hh, clean_lbl)
            self._cancel_hide_timer_locked()
            self._render_scene_locked(cx=self._pos[0], cy=self._pos[1])
            self._arm_auto_hide_locked()

    def clear_highlight(self) -> None:
        """Remove any active target highlight box while leaving cursor state clean."""
        with self._lock:
            self._highlight = None
            if self._visible and self._hwnd:
                self._render_scene_locked(cx=self._pos[0], cy=self._pos[1])

    def hide(self) -> None:
        """Immediately hide the cursor overlay and clear any target highlight."""
        with self._lock:
            self._cancel_hide_timer_locked()
            self._highlight = None
            self._visible = False
            if self._hwnd:
                with contextlib.suppress(Exception):
                    self._backend.set_visible(self._hwnd, False)

    def close(self) -> None:
        """Destroy the layered cursor overlay window cleanly."""
        with self._lock:
            self._closed = True
            self._cancel_hide_timer_locked()
            hwnd = self._hwnd
            self._hwnd = 0
            self._visible = False
            self._highlight = None
        if hwnd:
            with contextlib.suppress(Exception):
                self._backend.destroy_window(hwnd)


__all__ = [
    "CURSOR_OVERLAY_EX_STYLE",
    "WDA_EXCLUDEFROMCAPTURE",
    "WS_EX_LAYERED",
    "WS_EX_NOACTIVATE",
    "WS_EX_TOOLWINDOW",
    "WS_EX_TOPMOST",
    "WS_EX_TRANSPARENT",
    "CursorOverlay",
    "CursorOverlayBackendProtocol",
    "ease_out_cubic",
]
