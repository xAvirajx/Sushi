"""Lightweight pure Win32 layered floating answer bubble (`ULW_ALPHA`, click-through)."""

from __future__ import annotations

import contextlib
import ctypes
import logging
import sys
import textwrap
import threading
import time
from ctypes import wintypes
from typing import Any

import numpy as np

logger = logging.getLogger(__name__)

_IS_WIN = sys.platform == "win32"

WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOPMOST = 0x00000008
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOACTIVATE = 0x08000000
BUBBLE_EX_STYLE = (
    WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
)
WS_POPUP = 0x80000000
SW_HIDE = 0
SW_SHOWNOACTIVATE = 4
WM_DESTROY = 0x0002
WM_CLOSE = 0x0010
WM_TIMER = 0x0113
WM_APP_BUBBLE_SHOW = 0x8021
WM_APP_BUBBLE_HIDE = 0x8022
_TIMER_FADE_ID = 8801
_FADE_INTERVAL_MS = 33
_FADE_DURATION_S = 0.45
ULW_ALPHA = 0x00000002
AC_SRC_OVER = 0x00
AC_SRC_ALPHA = 0x01
WDA_MONITOR = 0x00000001
WDA_EXCLUDEFROMCAPTURE = 0x00000011

_BUBBLE_BG_RGBA: tuple[int, int, int, int] = (11, 13, 20, 235)  # #0B0D14 @ 92% alpha
_BUBBLE_RIM_RGBA: tuple[int, int, int, int] = (148, 163, 184, 72)
_BUBBLE_SPECULAR_RGBA: tuple[int, int, int, int] = (255, 255, 255, 34)
_BUBBLE_TEXT_RGBA: tuple[int, int, int, int] = (248, 250, 252, 255)
_FONT_CACHE: dict[int, Any] = {}


def _load_bubble_font(size_px: int) -> Any:
    cached = _FONT_CACHE.get(size_px)
    if cached is not None:
        return cached
    from PIL import ImageFont

    font_obj: Any = None
    for candidate in (
        r"C:\Windows\Fonts\SegUIVar.ttf",
        r"C:\Windows\Fonts\segoeui.ttf",
        r"C:\Windows\Fonts\arial.ttf",
    ):
        try:
            font_obj = ImageFont.truetype(candidate, size=max(10, int(size_px)))
            break
        except OSError:
            continue
    if font_obj is None:
        font_obj = ImageFont.load_default()
    _FONT_CACHE[size_px] = font_obj
    return font_obj


def _premultiply_bgra(img: Any) -> bytes:
    arr = np.asarray(img.convert("RGBA"), dtype=np.uint16)
    alpha = arr[..., 3:4]
    rgb = (arr[..., :3] * alpha + 127) // 255
    bgra = np.concatenate((rgb[..., ::-1], alpha), axis=-1).astype(np.uint8)
    return bgra.tobytes()


def _wrap_bubble_lines(text: str, *, max_chars_per_line: int = 44, max_lines: int = 3) -> list[str]:
    clean = " ".join(str(text or "").split()).strip()
    if not clean:
        return []
    lines = textwrap.wrap(clean, width=max_chars_per_line, break_long_words=True)
    if not lines:
        return []
    if len(lines) > max_lines:
        kept = lines[:max_lines]
        tail = kept[-1].rstrip(". ")
        kept[-1] = (tail[: max(1, max_chars_per_line - 1)] + "…") if tail else "…"
        return kept
    return lines


def _render_bubble_surface(text: str, *, dpi_scale: float = 1.0) -> tuple[int, int, bytes]:
    from PIL import Image, ImageDraw, ImageFilter

    lines = _wrap_bubble_lines(text, max_chars_per_line=44, max_lines=3)
    if not lines:
        lines = [""]

    ss = 2
    scale = max(0.75, float(dpi_scale))
    font = _load_bubble_font(int(round(12.5 * scale)) * ss)
    tmp_img = Image.new("RGBA", (8, 8), (0, 0, 0, 0))
    tmp_draw = ImageDraw.Draw(tmp_img)

    line_boxes = [tmp_draw.textbbox((0, 0), ln, font=font) for ln in lines]
    max_text_w = max((bx[2] - bx[0] for bx in line_boxes), default=40 * ss)
    line_h = max((bx[3] - bx[1] for bx in line_boxes), default=14 * ss)
    line_gap = int(round(5 * scale)) * ss
    pad_x = int(round(16 * scale)) * ss
    pad_y = int(round(11 * scale)) * ss
    shadow_pad = int(round(12 * scale)) * ss

    card_w = max(int(round(132 * scale)) * ss, min(int(round(344 * scale)) * ss, max_text_w + pad_x * 2))
    text_block_h = line_h * len(lines) + line_gap * max(0, len(lines) - 1)
    card_h = max(int(round(38 * scale)) * ss, text_block_h + pad_y * 2)

    sw = card_w + shadow_pad * 2
    sh = card_h + shadow_pad * 2
    w = max(1, sw // ss)
    h = max(1, sh // ss)
    radius = min(card_h // 2, int(round(16 * scale)) * ss)

    # Soft ambient drop shadow in transparent padding (zero rectangular outer border)
    shadow = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
    sh_draw = ImageDraw.Draw(shadow)
    sh_draw.rounded_rectangle(
        (shadow_pad, shadow_pad + 3 * ss, shadow_pad + card_w, shadow_pad + card_h + 3 * ss),
        radius=radius,
        fill=(0, 0, 0, 125),
    )
    shadow = shadow.filter(ImageFilter.GaussianBlur(radius=6 * ss))

    card = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
    cd = ImageDraw.Draw(card)
    x1, y1, x2, y2 = shadow_pad, shadow_pad, shadow_pad + card_w, shadow_pad + card_h
    cd.rounded_rectangle(
        (x1, y1, x2, y2),
        radius=radius,
        fill=_BUBBLE_BG_RGBA,
        outline=_BUBBLE_RIM_RGBA,
        width=ss,
    )
    cd.rounded_rectangle(
        (x1 + ss, y1 + ss, x2 - ss, y1 + card_h // 2),
        radius=max(2, radius - ss),
        fill=_BUBBLE_SPECULAR_RGBA,
    )

    cur_y = y1 + (card_h - text_block_h) // 2
    for ln, bx in zip(lines, line_boxes, strict=False):
        tx = x1 + pad_x - bx[0]
        ty = cur_y - bx[1]
        cd.text((tx, ty), ln, fill=_BUBBLE_TEXT_RGBA, font=font)
        cur_y += line_h + line_gap

    canvas = Image.alpha_composite(shadow, card)
    final_img = canvas.resize((w, h), Image.Resampling.LANCZOS)
    return w, h, _premultiply_bgra(final_img)


_WNDPROC_TYPE = ctypes.WINFUNCTYPE(
    ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
)


class _WNDCLASSEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.UINT),
        ("style", wintypes.UINT),
        ("lpfnWndProc", _WNDPROC_TYPE),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HMODULE),
        ("hIcon", wintypes.HICON),
        ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
        ("hIconSm", wintypes.HICON),
    ]


class _BLENDFUNCTION(ctypes.Structure):
    _fields_ = [
        ("BlendOp", wintypes.BYTE),
        ("BlendFlags", wintypes.BYTE),
        ("SourceConstantAlpha", wintypes.BYTE),
        ("AlphaFormat", wintypes.BYTE),
    ]


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class _BITMAPINFO(ctypes.Structure):
    _fields_ = [
        ("bmiHeader", _BITMAPINFOHEADER),
        ("bmiColors", wintypes.DWORD * 3),
    ]


class FloatingSpeechBubble:
    """Click-through dark-glass answer bubble shown beneath the Floating Orb."""

    _CLASS_NAME = "SushiFloatingSpeechBubble"

    def __init__(self, *, headless: bool = False, duration_s: float = 5.0) -> None:
        self._headless = headless or (not _IS_WIN)
        self._duration_s = max(1.0, float(duration_s))
        self._lock = threading.RLock()
        self._thread: threading.Thread | None = None
        self._hwnd = 0
        self._cls_name = ""
        self._pending: tuple[str, tuple[int, int, int, int] | None, float] | None = None
        self._surface: tuple[int, int, bytes] | None = None
        self._pos: tuple[int, int] = (0, 0)
        self._hold_until = 0.0
        self._fade_started = 0.0
        self._visible = False
        self._wndproc_ref: Any = None
        self._last_text = ""
        self._u32: Any = None
        self._g32: Any = None
        self._k32: Any = None

    @property
    def last_text(self) -> str:
        with self._lock:
            return self._last_text

    @property
    def is_visible(self) -> bool:
        with self._lock:
            return self._visible

    def show(
        self,
        text: str,
        *,
        anchor_rect: tuple[int, int, int, int] | None = None,
        duration_s: float | None = None,
    ) -> None:
        """Display a concise 2–3 line reply bubble and smoothly fade it out."""
        clean = " ".join(str(text or "").split()).strip()
        if not clean:
            return
        ttl = self._duration_s if duration_s is None else max(0.8, float(duration_s))
        with self._lock:
            self._last_text = clean
            if self._headless:
                self._visible = True
                return
            self._pending = (clean, anchor_rect, ttl)
        hwnd = self._ensure_started()
        if hwnd and self._u32 is not None:
            self._u32.PostMessageW(hwnd, WM_APP_BUBBLE_SHOW, 0, 0)

    def hide(self) -> None:
        with self._lock:
            self._visible = False
            hwnd = self._hwnd
            if self._headless:
                return
        if hwnd and self._u32 is not None:
            self._u32.PostMessageW(hwnd, WM_APP_BUBBLE_HIDE, 0, 0)

    def close(self) -> None:
        with self._lock:
            hwnd = self._hwnd
            self._hwnd = 0
            thread = self._thread
            self._thread = None
            self._visible = False
        if hwnd and self._u32 is not None:
            with contextlib.suppress(Exception):
                self._u32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=2.0)

    def _bind_types(self) -> None:
        u32, g32, k32 = self._u32, self._g32, self._k32
        k32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        k32.GetModuleHandleW.restype = wintypes.HMODULE
        u32.RegisterClassExW.argtypes = [ctypes.c_void_p]
        u32.RegisterClassExW.restype = wintypes.ATOM
        u32.UnregisterClassW.argtypes = [wintypes.LPCWSTR, wintypes.HMODULE]
        u32.UnregisterClassW.restype = wintypes.BOOL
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
        u32.SetTimer.argtypes = [wintypes.HWND, ctypes.c_size_t, wintypes.UINT, ctypes.c_void_p]
        u32.SetTimer.restype = ctypes.c_size_t
        u32.KillTimer.argtypes = [wintypes.HWND, ctypes.c_size_t]
        u32.KillTimer.restype = wintypes.BOOL
        u32.GetSystemMetrics.argtypes = [ctypes.c_int]
        u32.GetSystemMetrics.restype = ctypes.c_int
        u32.GetDC.argtypes = [wintypes.HWND]
        u32.GetDC.restype = wintypes.HDC
        u32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
        u32.ReleaseDC.restype = ctypes.c_int
        u32.UpdateLayeredWindow.argtypes = [
            wintypes.HWND, wintypes.HDC, ctypes.POINTER(wintypes.POINT),
            ctypes.POINTER(wintypes.SIZE), wintypes.HDC, ctypes.POINTER(wintypes.POINT),
            wintypes.DWORD, ctypes.POINTER(_BLENDFUNCTION), wintypes.DWORD,
        ]
        u32.UpdateLayeredWindow.restype = wintypes.BOOL
        if hasattr(u32, "SetWindowDisplayAffinity"):
            u32.SetWindowDisplayAffinity.argtypes = [wintypes.HWND, wintypes.DWORD]
            u32.SetWindowDisplayAffinity.restype = wintypes.BOOL
        g32.CreateCompatibleDC.argtypes = [wintypes.HDC]
        g32.CreateCompatibleDC.restype = wintypes.HDC
        g32.DeleteDC.argtypes = [wintypes.HDC]
        g32.DeleteDC.restype = wintypes.BOOL
        g32.CreateDIBSection.argtypes = [
            wintypes.HDC, ctypes.POINTER(_BITMAPINFO), wintypes.UINT,
            ctypes.POINTER(ctypes.c_void_p), wintypes.HANDLE, wintypes.DWORD,
        ]
        g32.CreateDIBSection.restype = wintypes.HBITMAP
        g32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
        g32.SelectObject.restype = wintypes.HGDIOBJ
        g32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
        g32.DeleteObject.restype = wintypes.BOOL

    def _compute_position(
        self,
        w: int,
        h: int,
        anchor_rect: tuple[int, int, int, int] | None,
    ) -> tuple[int, int]:
        scr_w = int(self._u32.GetSystemMetrics(0) or 1920)
        scr_h = int(self._u32.GetSystemMetrics(1) or 1080)
        if anchor_rect is not None:
            ax1, _ay1, ax2, ay2 = anchor_rect
            cx = (ax1 + ax2) // 2
            x = max(8, min(scr_w - w - 8, cx - w // 2))
            y = min(scr_h - h - 16, ay2 + 6)
            return x, max(8, y)
        return max(8, (scr_w - w) // 2), 78

    def _present_surface(self, hwnd: int, alpha: int) -> None:
        surf = self._surface
        if surf is None:
            return
        w, h, premul = surf
        x, y = self._pos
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
        old_obj = None
        try:
            if hbmp and bits.value:
                ctypes.memmove(bits.value, premul, len(premul))
                old_obj = self._g32.SelectObject(hdc_mem, hbmp)
                dst_pt = wintypes.POINT(int(x), int(y))
                sz = wintypes.SIZE(w, h)
                src_pt = wintypes.POINT(0, 0)
                blend = _BLENDFUNCTION(
                    AC_SRC_OVER, 0, max(0, min(255, int(alpha))), AC_SRC_ALPHA
                )
                self._u32.UpdateLayeredWindow(
                    hwnd, hdc_screen, ctypes.byref(dst_pt), ctypes.byref(sz),
                    hdc_mem, ctypes.byref(src_pt), 0, ctypes.byref(blend), ULW_ALPHA,
                )
        finally:
            if old_obj:
                self._g32.SelectObject(hdc_mem, old_obj)
            if hbmp:
                self._g32.DeleteObject(hbmp)
            self._g32.DeleteDC(hdc_mem)
            self._u32.ReleaseDC(None, hdc_screen)

    def _hide_ui(self, hwnd: int) -> None:
        with contextlib.suppress(Exception):
            self._u32.KillTimer(hwnd, _TIMER_FADE_ID)
        self._u32.ShowWindow(hwnd, SW_HIDE)
        with self._lock:
            self._visible = False
        self._fade_started = 0.0

    def _show_pending_ui(self, hwnd: int) -> None:
        with self._lock:
            pending = self._pending
            self._pending = None
        if pending is None:
            return
        text, anchor_rect, ttl = pending
        try:
            w, h, premul = _render_bubble_surface(text)
        except Exception as exc:
            logger.debug("speech_bubble.render_failed err=%s", exc)
            return
        self._surface = (w, h, premul)
        self._pos = self._compute_position(w, h, anchor_rect)
        self._hold_until = time.monotonic() + ttl
        self._fade_started = 0.0
        self._present_surface(hwnd, 255)
        self._u32.ShowWindow(hwnd, SW_SHOWNOACTIVATE)
        with self._lock:
            self._visible = True
        self._u32.SetTimer(hwnd, _TIMER_FADE_ID, _FADE_INTERVAL_MS, None)

    def _tick_fade(self, hwnd: int) -> None:
        now = time.monotonic()
        if now < self._hold_until:
            return
        if self._fade_started <= 0.0:
            self._fade_started = now
        progress = (now - self._fade_started) / _FADE_DURATION_S
        if progress >= 1.0:
            self._hide_ui(hwnd)
            return
        alpha = int(round(255 * (1.0 - progress)))
        self._present_surface(hwnd, alpha)

    def _ensure_started(self) -> int:
        with self._lock:
            if self._hwnd and self._thread is not None and self._thread.is_alive():
                return self._hwnd
            ready = threading.Event()
            err_box: list[BaseException] = []

            def _worker() -> None:
                hwnd = 0
                hinst = None
                try:
                    self._u32 = ctypes.windll.user32
                    self._g32 = ctypes.windll.gdi32
                    self._k32 = ctypes.windll.kernel32
                    self._bind_types()
                    hinst = self._k32.GetModuleHandleW(None)
                    self._cls_name = f"{self._CLASS_NAME}_{threading.get_ident()}"

                    def _wndproc(hw: int, msg: int, wp: int, lp: int) -> int:
                        if msg == WM_APP_BUBBLE_SHOW:
                            self._show_pending_ui(hw)
                            return 0
                        if msg == WM_APP_BUBBLE_HIDE:
                            self._hide_ui(hw)
                            return 0
                        if msg == WM_TIMER and wp == _TIMER_FADE_ID:
                            self._tick_fade(hw)
                            return 0
                        if msg == WM_CLOSE:
                            self._hide_ui(hw)
                            self._u32.DestroyWindow(hw)
                            return 0
                        if msg == WM_DESTROY:
                            self._u32.PostQuitMessage(0)
                            return 0
                        return int(self._u32.DefWindowProcW(hw, msg, wp, lp))

                    self._wndproc_ref = _WNDPROC_TYPE(_wndproc)
                    wc = _WNDCLASSEXW()
                    wc.cbSize = ctypes.sizeof(_WNDCLASSEXW)
                    wc.lpfnWndProc = self._wndproc_ref
                    wc.hInstance = hinst
                    wc.lpszClassName = self._cls_name
                    self._u32.RegisterClassExW(ctypes.byref(wc))

                    hwnd = int(
                        self._u32.CreateWindowExW(
                            BUBBLE_EX_STYLE, self._cls_name, "Sushi Reply", WS_POPUP,
                            0, 0, 10, 10, None, None, hinst, None,
                        )
                        or 0
                    )
                    if not hwnd:
                        self._u32.UnregisterClassW(self._cls_name, hinst)
                        raise RuntimeError("CreateWindowExW failed for FloatingSpeechBubble.")
                    wda_fn = getattr(self._u32, "SetWindowDisplayAffinity", None)
                    if callable(wda_fn):
                        if not bool(wda_fn(hwnd, WDA_EXCLUDEFROMCAPTURE)):
                            wda_fn(hwnd, WDA_MONITOR)
                    with self._lock:
                        self._hwnd = hwnd
                    ready.set()

                    msg = wintypes.MSG()
                    while self._u32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                        self._u32.TranslateMessage(ctypes.byref(msg))
                        self._u32.DispatchMessageW(ctypes.byref(msg))
                except BaseException as exc:
                    err_box.append(exc)
                    ready.set()
                finally:
                    with self._lock:
                        self._hwnd = 0
                        self._visible = False
                    if self._cls_name and hinst is not None and self._u32 is not None:
                        with contextlib.suppress(Exception):
                            self._u32.UnregisterClassW(self._cls_name, hinst)

            self._thread = threading.Thread(target=_worker, name="sushi-speech-bubble", daemon=True)
            self._thread.start()
        ready.wait(timeout=2.0)
        if err_box:
            logger.debug("speech_bubble.start_failed err=%s", err_box[0])
            return 0
        with self._lock:
            return self._hwnd
