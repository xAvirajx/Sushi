"""Lightweight pure-ctypes Win32 Amber click-through consent overlay (< 1 MB, zero Tk/Electron)."""

from __future__ import annotations

import ctypes
import logging
import sys
import threading
from ctypes import wintypes
from typing import Protocol

logger = logging.getLogger(__name__)

_IS_WIN = sys.platform == "win32"

WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOPMOST = 0x00000008
WS_EX_TOOLWINDOW = 0x00000080
AMBER_EX_STYLE = WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST | WS_EX_TOOLWINDOW

WS_POPUP = 0x80000000
WS_VISIBLE = 0x10000000
LWA_COLORKEY = 0x00000001
LWA_ALPHA = 0x00000002
WM_CLOSE = 0x0010
WM_DESTROY = 0x0002
WM_PAINT = 0x000F
WM_SETCURSOR = 0x0020
WM_TIMER = 0x0113
_HTCLIENT = 1
_IDC_ARROW = 32512

AMBER_COLOR_RGB: tuple[int, int, int] = (245, 158, 11)  # Tailwind Amber-500 (#F59E0B)
_TRANSPARENT_KEY_RGB: tuple[int, int, int] = (1, 2, 3)


def _rgb_to_colorref(rgb: tuple[int, int, int]) -> int:
    r, g, b = rgb
    return (b << 16) | (g << 8) | r


class ConsentOverlayProtocol(Protocol):
    """Minimal lifecycle interface for Amber GUI consent countdown overlays."""

    @property
    def is_active(self) -> bool: ...

    def show(self, label: str, countdown_s: float) -> None: ...

    def close(self) -> None: ...


class OverlayBackendProtocol(Protocol):
    """Testable Win32/headless backend interface for layered overlay windows."""

    def create_overlay_window(
        self,
        *,
        label: str,
        countdown_s: float,
        ex_style: int,
        border_px: int,
        color_rgb: tuple[int, int, int],
    ) -> int: ...

    def pump_until_closed(
        self, hwnd: int, stop_event: threading.Event, countdown_s: float
    ) -> None: ...

    def destroy_overlay_window(self, hwnd: int) -> None: ...


class _HeadlessOverlayBackend:
    """No-op CI/non-GUI backend recording overlay lifecycle without opening windows."""

    def __init__(self) -> None:
        self._next_hwnd = 1

    def create_overlay_window(
        self,
        *,
        label: str,
        countdown_s: float,
        ex_style: int,
        border_px: int,
        color_rgb: tuple[int, int, int],
    ) -> int:
        del label, countdown_s, ex_style, border_px, color_rgb
        hwnd = self._next_hwnd
        self._next_hwnd += 1
        return hwnd

    def pump_until_closed(
        self, hwnd: int, stop_event: threading.Event, countdown_s: float
    ) -> None:
        del hwnd
        stop_event.wait(timeout=max(0.05, min(countdown_s + 0.5, 30.0)))

    def destroy_overlay_window(self, hwnd: int) -> None:
        del hwnd


_SM_XVIRTUALSCREEN = 76
_SM_YVIRTUALSCREEN = 77
_SM_CXVIRTUALSCREEN = 78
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


class _Win32LayeredOverlayBackend:
    """Pure `ctypes` Win32 click-through layered amber border window (< 1 MB RAM)."""

    _CLASS_NAME = "SushiAmberConsentOverlay"

    def __init__(self) -> None:
        if not _IS_WIN:
            raise RuntimeError("Win32 layered overlay requires Windows.")
        self._u32 = ctypes.windll.user32
        self._g32 = ctypes.windll.gdi32
        self._k32 = ctypes.windll.kernel32
        self._bind_win32_types()
        self._brushes: dict[int, int] = {}
        self._classes: dict[int, str] = {}

    def _bind_win32_types(self) -> None:
        u32 = self._u32
        g32 = self._g32
        k32 = self._k32
        k32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        k32.GetModuleHandleW.restype = wintypes.HMODULE
        g32.CreateSolidBrush.argtypes = [wintypes.DWORD]
        g32.CreateSolidBrush.restype = wintypes.HBRUSH
        g32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
        g32.DeleteObject.restype = wintypes.BOOL
        u32.RegisterClassExW.argtypes = [ctypes.c_void_p]
        u32.RegisterClassExW.restype = wintypes.ATOM
        u32.UnregisterClassW.argtypes = [wintypes.LPCWSTR, wintypes.HMODULE]
        u32.UnregisterClassW.restype = wintypes.BOOL
        u32.GetSystemMetrics.argtypes = [ctypes.c_int]
        u32.GetSystemMetrics.restype = ctypes.c_int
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
        u32.SetLayeredWindowAttributes.argtypes = [
            wintypes.HWND,
            wintypes.DWORD,
            wintypes.BYTE,
            wintypes.DWORD,
        ]
        u32.SetLayeredWindowAttributes.restype = wintypes.BOOL
        u32.DefWindowProcW.argtypes = [
            wintypes.HWND,
            wintypes.UINT,
            wintypes.WPARAM,
            wintypes.LPARAM,
        ]
        u32.DefWindowProcW.restype = ctypes.c_ssize_t
        u32.PostQuitMessage.argtypes = [ctypes.c_int]
        u32.PostQuitMessage.restype = None
        u32.SetTimer.argtypes = [wintypes.HWND, ctypes.c_size_t, wintypes.UINT, ctypes.c_void_p]
        u32.SetTimer.restype = ctypes.c_size_t
        u32.GetMessageW.argtypes = [
            ctypes.POINTER(wintypes.MSG),
            wintypes.HWND,
            wintypes.UINT,
            wintypes.UINT,
        ]
        u32.GetMessageW.restype = ctypes.c_int
        u32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
        u32.TranslateMessage.restype = wintypes.BOOL
        u32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
        u32.DispatchMessageW.restype = ctypes.c_ssize_t
        u32.PostMessageW.argtypes = [
            wintypes.HWND,
            wintypes.UINT,
            wintypes.WPARAM,
            wintypes.LPARAM,
        ]
        u32.PostMessageW.restype = wintypes.BOOL
        if hasattr(u32, "LoadCursorW"):
            u32.LoadCursorW.argtypes = [wintypes.HMODULE, ctypes.c_void_p]
            u32.LoadCursorW.restype = wintypes.HANDLE
        if hasattr(u32, "SetCursor"):
            u32.SetCursor.argtypes = [wintypes.HANDLE]
            u32.SetCursor.restype = wintypes.HANDLE
        u32.DestroyWindow.argtypes = [wintypes.HWND]
        u32.DestroyWindow.restype = wintypes.BOOL

    def create_overlay_window(
        self,
        *,
        label: str,
        countdown_s: float,
        ex_style: int,
        border_px: int,
        color_rgb: tuple[int, int, int],
    ) -> int:
        del label, countdown_s, border_px
        u32 = self._u32
        g32 = self._g32
        k32 = self._k32
        hinst = k32.GetModuleHandleW(None)
        bg_brush = g32.CreateSolidBrush(_rgb_to_colorref(color_rgb))
        cls_name = f"{self._CLASS_NAME}_{threading.get_ident()}"

        load_cur = getattr(u32, "LoadCursorW", None)
        set_cur = getattr(u32, "SetCursor", None)
        arrow_cursor = (
            int(load_cur(None, ctypes.c_void_p(_IDC_ARROW)) or 0) if callable(load_cur) else 0
        )

        def _wndproc(hwnd: int, msg: int, wparam: int, lparam: int) -> int:
            if (
                msg == WM_SETCURSOR
                and (lparam & 0xFFFF) == _HTCLIENT
                and arrow_cursor
                and callable(set_cur)
            ):
                set_cur(arrow_cursor)
                return 1
            if msg in (WM_CLOSE, WM_DESTROY):
                u32.PostQuitMessage(0)
                return 0
            return int(u32.DefWindowProcW(hwnd, msg, wparam, lparam))

        self._wndproc_ref = _WNDPROC_TYPE(_wndproc)

        wc = _WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(_WNDCLASSEXW)
        wc.lpfnWndProc = self._wndproc_ref
        wc.hInstance = hinst
        wc.hCursor = arrow_cursor
        wc.hbrBackground = bg_brush
        wc.lpszClassName = cls_name
        u32.RegisterClassExW(ctypes.byref(wc))

        virt_x = int(u32.GetSystemMetrics(_SM_XVIRTUALSCREEN) or 0)
        virt_y = int(u32.GetSystemMetrics(_SM_YVIRTUALSCREEN) or 0)
        virt_w = int(u32.GetSystemMetrics(_SM_CXVIRTUALSCREEN) or u32.GetSystemMetrics(0) or 1920)
        hwnd = int(
            u32.CreateWindowExW(
                ex_style,
                cls_name,
                "Sushi Amber Consent",
                WS_POPUP | WS_VISIBLE,
                virt_x,
                virt_y,
                max(1, virt_w),
                4,
                None,
                None,
                hinst,
                None,
            )
            or 0
        )
        if not hwnd:
            u32.UnregisterClassW(cls_name, hinst)
            if bg_brush:
                g32.DeleteObject(bg_brush)
            raise RuntimeError("CreateWindowExW failed for Amber ConsentOverlay.")

        u32.SetLayeredWindowAttributes(hwnd, _rgb_to_colorref(_TRANSPARENT_KEY_RGB), 220, LWA_ALPHA)
        self._brushes[hwnd] = int(bg_brush)
        self._classes[hwnd] = cls_name
        return hwnd

    def pump_until_closed(
        self, hwnd: int, stop_event: threading.Event, countdown_s: float
    ) -> None:
        u32 = self._u32
        msg = wintypes.MSG()
        u32.SetTimer(hwnd, 1, 50, None)
        deadline_ms = max(50, int(countdown_s * 1000))
        elapsed = 0
        while not stop_event.is_set() and elapsed < deadline_ms + 500:
            res = int(u32.GetMessageW(ctypes.byref(msg), hwnd, 0, 0))
            if res <= 0:
                break
            u32.TranslateMessage(ctypes.byref(msg))
            u32.DispatchMessageW(ctypes.byref(msg))
            if msg.message == WM_TIMER:
                elapsed += 50
                if stop_event.is_set():
                    u32.PostMessageW(hwnd, WM_CLOSE, 0, 0)

    def destroy_overlay_window(self, hwnd: int) -> None:
        u32 = self._u32
        g32 = self._g32
        k32 = self._k32
        try:
            u32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
            u32.DestroyWindow(hwnd)
        except Exception as exc:
            logger.debug("consent_overlay.destroy_hwnd_warn hwnd=%s err=%s", hwnd, exc)
        cls_name = self._classes.pop(hwnd, None)
        if cls_name:
            u32.UnregisterClassW(cls_name, k32.GetModuleHandleW(None))
        brush = self._brushes.pop(hwnd, None)
        if brush:
            g32.DeleteObject(brush)


class Win32ConsentOverlay:
    """Non-blocking Amber screen-edge countdown overlay with deterministic handle cleanup."""

    def __init__(
        self,
        *,
        headless: bool = False,
        backend: OverlayBackendProtocol | None = None,
        border_px: int = 4,
        color_rgb: tuple[int, int, int] = AMBER_COLOR_RGB,
    ) -> None:
        self._headless = headless or (not _IS_WIN and backend is None)
        self._backend: OverlayBackendProtocol = backend or (
            _HeadlessOverlayBackend() if self._headless else _Win32LayeredOverlayBackend()
        )
        self._border_px = max(2, int(border_px))
        self._color_rgb = color_rgb
        self._lock = threading.Lock()
        self._stop_event: threading.Event | None = None
        self._thread: threading.Thread | None = None
        self._hwnd: int | None = None
        self._active = False

    @property
    def is_active(self) -> bool:
        """Return True while an Amber countdown window is currently displayed."""
        return self._active

    def show(self, label: str, countdown_s: float) -> None:
        """Display the Amber layered click-through border without blocking asyncio."""
        self.close()
        stop_ev = threading.Event()
        ready_ev = threading.Event()
        err_box: list[BaseException] = []

        def _worker() -> None:
            hwnd = 0
            try:
                hwnd = self._backend.create_overlay_window(
                    label=label,
                    countdown_s=countdown_s,
                    ex_style=AMBER_EX_STYLE,
                    border_px=self._border_px,
                    color_rgb=self._color_rgb,
                )
                self._hwnd = hwnd
                self._active = True
                ready_ev.set()
                self._backend.pump_until_closed(hwnd, stop_ev, countdown_s)
            except BaseException as exc:
                err_box.append(exc)
                ready_ev.set()
            finally:
                if hwnd:
                    try:
                        self._backend.destroy_overlay_window(hwnd)
                    except Exception as exc:
                        logger.warning("consent_overlay.cleanup_failed hwnd=%s err=%s", hwnd, exc)
                self._hwnd = None
                self._active = False

        thread = threading.Thread(target=_worker, name="sushi-amber-overlay", daemon=True)
        with self._lock:
            self._stop_event = stop_ev
            self._thread = thread
        thread.start()
        ready_ev.wait(timeout=1.5)
        if err_box:
            self.close()
            raise err_box[0]

    def close(self) -> None:
        """Deterministically signal WM_CLOSE, join helper thread, and release Win32 handles."""
        with self._lock:
            stop_ev = self._stop_event
            thread = self._thread
            self._stop_event = None
            self._thread = None
        if stop_ev is not None:
            stop_ev.set()
        if thread is not None and thread.is_alive():
            thread.join(timeout=2.0)
        self._active = False


ConsentOverlay = Win32ConsentOverlay
