"""Pure Win32 ctypes System Tray controller (`<= 25 MB` RSS, zero Electron/Qt/pystray)."""

from __future__ import annotations

import atexit
import contextlib
import ctypes
import logging
import sys
import threading
from collections import deque
from collections.abc import Callable, Sequence
from ctypes import wintypes
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from sushi.body.focus_guard import FocusGuardProtocol
    from sushi.presence.deck_launcher import DeckLauncherProtocol

logger = logging.getLogger(__name__)

_IS_WIN = sys.platform == "win32"

NIM_ADD = 0x00000000
NIM_MODIFY = 0x00000001
NIM_DELETE = 0x00000002
NIM_SETVERSION = 0x00000004
NIF_MESSAGE = 0x00000001
NIF_ICON = 0x00000002
NIF_TIP = 0x00000004
NIF_INFO = 0x00000010
NIIF_INFO = 0x00000001
NOTIFYICON_VERSION_4 = 4

WM_DESTROY = 0x0002
WM_CLOSE = 0x0010
WM_ENDSESSION = 0x0016
WM_COMMAND = 0x0111
WM_USER = 0x0400
WM_TRAYICON = WM_USER + 101
WM_APP_TRAY_UPDATE = 0x8001
WM_APP_TRAY_BALLOON = 0x8002
WM_APP_TRAY_READD = 0x8003
WM_LBUTTONUP = 0x0202
WM_RBUTTONUP = 0x0205
WM_CONTEXTMENU = 0x007B

TPM_LEFTALIGN = 0x0000
TPM_RIGHTBUTTON = 0x0002
MF_STRING = 0x0000
MF_SEPARATOR = 0x0800


class PresenceState(StrEnum):
    """Canonical live states rendered by TrayController and PresencePill."""

    IDLE = "idle"
    LISTENING = "listening"
    THINKING = "thinking"
    SPEAKING = "speaking"
    APPROVAL_NEEDED = "approval_needed"
    OFFLINE_ERROR = "offline_error"


_STATE_COLORS_RGB: dict[PresenceState, tuple[int, int, int]] = {
    PresenceState.IDLE: (16, 185, 129),
    PresenceState.LISTENING: (6, 182, 212),
    PresenceState.THINKING: (245, 158, 11),
    PresenceState.SPEAKING: (59, 130, 246),
    PresenceState.APPROVAL_NEEDED: (239, 68, 68),
    PresenceState.OFFLINE_ERROR: (107, 114, 128),
}


@dataclass(frozen=True, slots=True)
class PairingTicket:
    """Single-use 6-digit Side-Panel pairing ticket."""

    code: str
    expires_at: str
    attempts: int = 0


@dataclass(frozen=True, slots=True)
class TrayMenuItem:
    """Declarative menu entry for the native Windows System Tray context menu."""

    action: str
    label: str
    is_separator: bool = False


DEFAULT_TRAY_MENU: tuple[TrayMenuItem, ...] = (
    TrayMenuItem("open_pwa", "Open Workbench"),
    TrayMenuItem("type_ask", "Type / Ask (Pill)"),
    TrayMenuItem("open_settings", "Settings"),
    TrayMenuItem("open_setup", "Setup Wizard"),
    TrayMenuItem("circle_search", "Circle to Search (Ctrl+Alt+C)"),
    TrayMenuItem("toggle_wake", "Toggle Voice Wake"),
    TrayMenuItem("toggle_live", "Toggle Live Voice"),
    TrayMenuItem("toggle_screen_share", "Screen Share (1 FPS)"),
    TrayMenuItem("mute_tts", "Mute / Unmute TTS"),
    TrayMenuItem("toggle_focus_guard", "Focus Guard: Toggle Quiet Mode"),
    TrayMenuItem("show_pairing_code", "Show 6-Digit Pairing Code"),
    TrayMenuItem("sep", "", is_separator=True),
    TrayMenuItem("quit", "Quit Sushi"),
)


class TrayControllerProtocol(Protocol):
    """Public lifecycle and state protocol for the native System Tray."""

    def start(self) -> None: ...

    def stop(self) -> None: ...

    def set_state(self, state: PresenceState, detail: str = "") -> None: ...

    def show_pairing_code(self, code: str, ttl_s: float) -> None: ...

    def show_alert(self, title: str, message: str) -> None: ...


class TrayBackendProtocol(Protocol):
    """Testable Win32/headless backend interface for System Tray icons."""

    def create_tray_icon(
        self,
        tooltip: str,
        state: PresenceState,
        menu_items: Sequence[TrayMenuItem],
        on_command: Callable[[str], None],
        on_taskbar_created: Callable[[], None],
        on_click: Callable[[], None],
    ) -> int: ...

    def update_tray_icon(self, handle: int, state: PresenceState, tooltip: str) -> None: ...

    def show_balloon(self, handle: int, title: str, message: str) -> None: ...

    def pump_messages(self, handle: int, stop_event: threading.Event) -> None: ...

    def delete_tray_icon(self, handle: int) -> None: ...


class _HeadlessTrayBackend:
    """CI/non-Windows no-op Tray backend recording lifecycle transitions."""

    def __init__(self) -> None:
        self._next_handle = 1
        self.created = False
        self.deleted = False
        self.state = PresenceState.IDLE
        self.tooltip = "Sushi"
        self.alerts: list[tuple[str, str]] = []

    def create_tray_icon(
        self,
        tooltip: str,
        state: PresenceState,
        menu_items: Sequence[TrayMenuItem],
        on_command: Callable[[str], None],
        on_taskbar_created: Callable[[], None],
        on_click: Callable[[], None],
    ) -> int:
        del menu_items, on_command, on_taskbar_created, on_click
        self.created = True
        self.deleted = False
        self.tooltip = tooltip
        self.state = state
        handle = self._next_handle
        self._next_handle += 1
        return handle

    def update_tray_icon(self, handle: int, state: PresenceState, tooltip: str) -> None:
        del handle
        self.state = state
        self.tooltip = tooltip

    def readd_tray_icon(self, handle: int, state: PresenceState, tooltip: str) -> None:
        del handle
        self.created = True
        self.state = state
        self.tooltip = tooltip

    def show_balloon(self, handle: int, title: str, message: str) -> None:
        del handle
        self.alerts.append((title, message))

    def pump_messages(self, handle: int, stop_event: threading.Event) -> None:
        del handle
        stop_event.wait(timeout=3600.0)

    def delete_tray_icon(self, handle: int) -> None:
        del handle
        self.deleted = True

    def set_menu_items(self, menu_items: Sequence[TrayMenuItem]) -> None:
        del menu_items


_WNDPROC_TYPE = ctypes.WINFUNCTYPE(
    ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
)


class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", wintypes.BYTE * 8),
    ]


class _NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("hWnd", wintypes.HWND),
        ("uID", wintypes.UINT),
        ("uFlags", wintypes.UINT),
        ("uCallbackMessage", wintypes.UINT),
        ("hIcon", wintypes.HICON),
        ("szTip", wintypes.WCHAR * 128),
        ("dwState", wintypes.DWORD),
        ("dwStateMask", wintypes.DWORD),
        ("szInfo", wintypes.WCHAR * 256),
        ("uVersion", wintypes.UINT),
        ("szInfoTitle", wintypes.WCHAR * 64),
        ("dwInfoFlags", wintypes.DWORD),
        ("guidItem", _GUID),
        ("hBalloonIcon", wintypes.HICON),
    ]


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


class _ICONINFO(ctypes.Structure):
    _fields_ = [
        ("fIcon", wintypes.BOOL),
        ("xHotspot", wintypes.DWORD),
        ("yHotspot", wintypes.DWORD),
        ("hbmMask", wintypes.HBITMAP),
        ("hbmColor", wintypes.HBITMAP),
    ]


class _Win32TrayBackend:
    """Pure Win32 `ctypes` `Shell_NotifyIconW` tray icon with Pillow HICON cache."""

    _CLASS_NAME = "SushiTrayMessageWindow"
    _ICON_ID = 1001

    def __init__(self) -> None:
        if not _IS_WIN:
            raise RuntimeError("Win32 tray backend requires Windows.")
        self._u32 = ctypes.windll.user32
        self._s32 = ctypes.windll.shell32
        self._g32 = ctypes.windll.gdi32
        self._k32 = ctypes.windll.kernel32
        self._bind_types()
        self._icon_cache: dict[PresenceState, int] = {}
        self._classes: dict[int, str] = {}
        self._lock = threading.Lock()
        self._ui_thread_ident = 0
        self._pending_updates: dict[int, tuple[PresenceState, str]] = {}
        self._pending_balloons: dict[int, deque[tuple[str, str]]] = {}
        self._wndproc_ref: Any = None
        self._taskbar_created_msg: int = int(
            self._u32.RegisterWindowMessageW("TaskbarCreated") or 0
        )
        self._menu_items: list[TrayMenuItem] = []
        self._on_command: Callable[[str], None] | None = None
        self._on_taskbar_created: Callable[[], None] | None = None
        self._on_click: Callable[[], None] | None = None

    def _bind_types(self) -> None:
        u32, s32, g32, k32 = self._u32, self._s32, self._g32, self._k32
        k32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        k32.GetModuleHandleW.restype = wintypes.HMODULE
        s32.Shell_NotifyIconW.argtypes = [wintypes.DWORD, ctypes.POINTER(_NOTIFYICONDATAW)]
        s32.Shell_NotifyIconW.restype = wintypes.BOOL
        u32.RegisterWindowMessageW.argtypes = [wintypes.LPCWSTR]
        u32.RegisterWindowMessageW.restype = wintypes.UINT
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
            wintypes.HWND,
            wintypes.UINT,
            wintypes.WPARAM,
            wintypes.LPARAM,
        ]
        u32.DefWindowProcW.restype = ctypes.c_ssize_t
        u32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        u32.PostMessageW.restype = wintypes.BOOL
        u32.PostQuitMessage.argtypes = [ctypes.c_int]
        u32.PostQuitMessage.restype = None
        u32.DestroyWindow.argtypes = [wintypes.HWND]
        u32.DestroyWindow.restype = wintypes.BOOL
        u32.GetMessageW.argtypes = [
            ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT
        ]
        u32.GetMessageW.restype = ctypes.c_int
        u32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
        u32.TranslateMessage.restype = wintypes.BOOL
        u32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
        u32.DispatchMessageW.restype = ctypes.c_ssize_t
        u32.CreatePopupMenu.argtypes = []
        u32.CreatePopupMenu.restype = wintypes.HMENU
        u32.AppendMenuW.argtypes = [
            wintypes.HMENU,
            wintypes.UINT,
            ctypes.c_size_t,
            wintypes.LPCWSTR,
        ]
        u32.AppendMenuW.restype = wintypes.BOOL
        u32.TrackPopupMenu.argtypes = [
            wintypes.HMENU, wintypes.UINT, ctypes.c_int, ctypes.c_int,
            ctypes.c_int, wintypes.HWND, ctypes.c_void_p,
        ]
        u32.TrackPopupMenu.restype = wintypes.BOOL
        u32.DestroyMenu.argtypes = [wintypes.HMENU]
        u32.DestroyMenu.restype = wintypes.BOOL
        u32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
        u32.GetCursorPos.restype = wintypes.BOOL
        u32.SetForegroundWindow.argtypes = [wintypes.HWND]
        u32.SetForegroundWindow.restype = wintypes.BOOL
        u32.CreateIconIndirect.argtypes = [ctypes.POINTER(_ICONINFO)]
        u32.CreateIconIndirect.restype = wintypes.HICON
        u32.DestroyIcon.argtypes = [wintypes.HICON]
        u32.DestroyIcon.restype = wintypes.BOOL
        g32.CreateBitmap.argtypes = [
            ctypes.c_int, ctypes.c_int, wintypes.UINT, wintypes.UINT, ctypes.c_void_p
        ]
        g32.CreateBitmap.restype = wintypes.HBITMAP
        g32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
        g32.DeleteObject.restype = wintypes.BOOL

    def _get_hicon(self, state: PresenceState) -> int:
        cached = self._icon_cache.get(state)
        if cached:
            return cached
        from PIL import Image, ImageDraw

        size = 32
        img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        rgb = _STATE_COLORS_RGB.get(state, (16, 185, 129))
        draw.ellipse(
            (2, 2, size - 3, size - 3),
            fill=(*rgb, 255),
            outline=(255, 255, 255, 230),
            width=2,
        )
        draw.ellipse((11, 11, size - 12, size - 12), fill=(255, 255, 255, 220))
        bgra_bytes = img.tobytes("raw", "BGRA")
        mask_bytes = bytes([0] * (size * size // 8))
        hbm_color = self._g32.CreateBitmap(size, size, 1, 32, bgra_bytes)
        hbm_mask = self._g32.CreateBitmap(size, size, 1, 1, mask_bytes)
        icon_info = _ICONINFO(
            fIcon=True, xHotspot=0, yHotspot=0, hbmMask=hbm_mask, hbmColor=hbm_color
        )
        hicon = int(self._u32.CreateIconIndirect(ctypes.byref(icon_info)) or 0)
        if hbm_color:
            self._g32.DeleteObject(hbm_color)
        if hbm_mask:
            self._g32.DeleteObject(hbm_mask)
        if hicon:
            self._icon_cache[state] = hicon
        return hicon

    def _nid(
        self,
        hwnd: int,
        *,
        flags: int,
        state: PresenceState = PresenceState.IDLE,
        tooltip: str = "Sushi",
    ) -> _NOTIFYICONDATAW:
        nid = _NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(_NOTIFYICONDATAW)
        nid.hWnd = hwnd
        nid.uID = self._ICON_ID
        nid.uFlags = flags
        nid.uCallbackMessage = WM_TRAYICON
        nid.hIcon = self._get_hicon(state) if (flags & NIF_ICON) else None
        nid.szTip = tooltip[:127]
        nid.uVersion = NOTIFYICON_VERSION_4
        return nid

    def set_menu_items(self, menu_items: Sequence[TrayMenuItem]) -> None:
        with self._lock:
            self._menu_items = list(menu_items)

    def _show_context_menu(self, hwnd: int) -> None:
        with self._lock:
            menu_items = list(self._menu_items)
        hmenu = self._u32.CreatePopupMenu()
        if not hmenu:
            return
        try:
            for idx, item in enumerate(menu_items, start=100):
                if item.is_separator:
                    self._u32.AppendMenuW(hmenu, MF_SEPARATOR, 0, None)
                else:
                    self._u32.AppendMenuW(hmenu, MF_STRING, idx, item.label)
            pt = wintypes.POINT()
            self._u32.GetCursorPos(ctypes.byref(pt))
            self._u32.SetForegroundWindow(hwnd)
            self._u32.TrackPopupMenu(
                hmenu, TPM_LEFTALIGN | TPM_RIGHTBUTTON, pt.x, pt.y, 0, hwnd, None
            )
        finally:
            self._u32.DestroyMenu(hmenu)

    def create_tray_icon(
        self,
        tooltip: str,
        state: PresenceState,
        menu_items: Sequence[TrayMenuItem],
        on_command: Callable[[str], None],
        on_taskbar_created: Callable[[], None],
        on_click: Callable[[], None],
    ) -> int:
        self._menu_items = list(menu_items)
        self._on_command = on_command
        self._on_taskbar_created = on_taskbar_created
        self._on_click = on_click
        self._ui_thread_ident = threading.get_ident()
        cls_name = f"{self._CLASS_NAME}_{self._ui_thread_ident}"
        hinst = self._k32.GetModuleHandleW(None)

        def _wndproc(hwnd: int, msg: int, wparam: int, lparam: int) -> int:
            if self._taskbar_created_msg and msg == self._taskbar_created_msg:
                if self._on_taskbar_created is not None:
                    self._on_taskbar_created()
                return 0
            if msg == WM_APP_TRAY_UPDATE:
                with self._lock:
                    upd = self._pending_updates.pop(hwnd, None)
                if upd is not None:
                    self._apply_update_icon(hwnd, upd[0], upd[1])
                return 0
            if msg == WM_APP_TRAY_BALLOON:
                with self._lock:
                    q = self._pending_balloons.get(hwnd)
                    item = q.popleft() if q else None
                if item is not None:
                    self._apply_balloon(hwnd, item[0], item[1])
                return 0
            if msg == WM_APP_TRAY_READD:
                with self._lock:
                    readd = self._pending_updates.get(hwnd)
                if readd is not None:
                    self._apply_readd_icon(hwnd, readd[0], readd[1])
                return 0
            if msg == WM_TRAYICON:
                event = lparam & 0xFFFF
                if event in (WM_RBUTTONUP, WM_CONTEXTMENU):
                    self._show_context_menu(hwnd)
                elif event == WM_LBUTTONUP and self._on_click is not None:
                    self._on_click()
                return 0
            if msg == WM_COMMAND:
                cmd_id = (wparam & 0xFFFF) - 100
                if 0 <= cmd_id < len(self._menu_items) and self._on_command is not None:
                    self._on_command(self._menu_items[cmd_id].action)
                return 0
            if msg == WM_CLOSE:
                self._u32.DestroyWindow(hwnd)
                return 0
            if msg in (WM_DESTROY, WM_ENDSESSION):
                self._cleanup_handle(hwnd)
                self._u32.PostQuitMessage(0)
                return 0
            return int(self._u32.DefWindowProcW(hwnd, msg, wparam, lparam))

        self._wndproc_ref = _WNDPROC_TYPE(_wndproc)
        wc = _WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(_WNDCLASSEXW)
        wc.lpfnWndProc = self._wndproc_ref
        wc.hInstance = hinst
        wc.lpszClassName = cls_name
        self._u32.RegisterClassExW(ctypes.byref(wc))

        hwnd = int(
            self._u32.CreateWindowExW(
                0, cls_name, "Sushi Tray", 0, 0, 0, 0, 0, None, None, hinst, None
            )
            or 0
        )
        if not hwnd:
            self._u32.UnregisterClassW(cls_name, hinst)
            raise RuntimeError("CreateWindowExW failed for Win32 Tray icon.")
        self._classes[hwnd] = cls_name
        nid = self._nid(hwnd, flags=NIF_MESSAGE | NIF_ICON | NIF_TIP, state=state, tooltip=tooltip)
        self._s32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid))
        return hwnd

    def _apply_update_icon(self, handle: int, state: PresenceState, tooltip: str) -> None:
        nid = self._nid(handle, flags=NIF_ICON | NIF_TIP, state=state, tooltip=tooltip)
        self._s32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid))

    def _apply_readd_icon(self, handle: int, state: PresenceState, tooltip: str) -> None:
        nid = self._nid(
            handle, flags=NIF_MESSAGE | NIF_ICON | NIF_TIP, state=state, tooltip=tooltip
        )
        self._s32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid))

    def _apply_balloon(self, handle: int, title: str, message: str) -> None:
        nid = self._nid(handle, flags=NIF_INFO)
        nid.szInfoTitle = title[:63]
        nid.szInfo = message[:255]
        nid.dwInfoFlags = NIIF_INFO
        self._s32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid))

    def update_tray_icon(self, handle: int, state: PresenceState, tooltip: str) -> None:
        if threading.get_ident() == self._ui_thread_ident:
            self._apply_update_icon(handle, state, tooltip)
            return
        with self._lock:
            self._pending_updates[handle] = (state, tooltip)
        self._u32.PostMessageW(handle, WM_APP_TRAY_UPDATE, 0, 0)

    def readd_tray_icon(self, handle: int, state: PresenceState, tooltip: str) -> None:
        if threading.get_ident() == self._ui_thread_ident:
            self._apply_readd_icon(handle, state, tooltip)
            return
        with self._lock:
            self._pending_updates[handle] = (state, tooltip)
        self._u32.PostMessageW(handle, WM_APP_TRAY_READD, 0, 0)

    def show_balloon(self, handle: int, title: str, message: str) -> None:
        if threading.get_ident() == self._ui_thread_ident:
            self._apply_balloon(handle, title, message)
            return
        with self._lock:
            q = self._pending_balloons.setdefault(handle, deque(maxlen=16))
            q.append((title, message))
        self._u32.PostMessageW(handle, WM_APP_TRAY_BALLOON, 0, 0)

    def pump_messages(self, handle: int, stop_event: threading.Event) -> None:
        del handle
        msg = wintypes.MSG()
        while not stop_event.is_set():
            res = int(self._u32.GetMessageW(ctypes.byref(msg), None, 0, 0))
            if res <= 0:
                break
            self._u32.TranslateMessage(ctypes.byref(msg))
            self._u32.DispatchMessageW(ctypes.byref(msg))

    def _cleanup_handle(self, handle: int) -> None:
        cls_name = self._classes.pop(handle, None)
        if handle and cls_name is not None:
            nid = self._nid(handle, flags=0)
            with contextlib.suppress(Exception):
                self._s32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(nid))
            with contextlib.suppress(Exception):
                self._u32.UnregisterClassW(cls_name, self._k32.GetModuleHandleW(None))
        for hicon in list(self._icon_cache.values()):
            with contextlib.suppress(Exception):
                self._u32.DestroyIcon(hicon)
        self._icon_cache.clear()
        with self._lock:
            self._pending_updates.pop(handle, None)
            self._pending_balloons.pop(handle, None)

    def delete_tray_icon(self, handle: int) -> None:
        if threading.get_ident() != self._ui_thread_ident:
            if handle:
                with contextlib.suppress(Exception):
                    self._u32.PostMessageW(handle, WM_CLOSE, 0, 0)
            return
        if handle and handle in self._classes:
            nid = self._nid(handle, flags=0)
            with contextlib.suppress(Exception):
                self._s32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(nid))
            with contextlib.suppress(Exception):
                self._u32.DestroyWindow(handle)
        self._cleanup_handle(handle)


class TrayController:
    """Thread-safe native Windows System Tray controller with deterministic NIM_DELETE."""

    def __init__(
        self,
        *,
        headless: bool = False,
        backend: TrayBackendProtocol | None = None,
        on_action: Callable[[str], None] | None = None,
        on_click: Callable[[], None] | None = None,
        menu_items: Sequence[TrayMenuItem] = DEFAULT_TRAY_MENU,
        deck_launcher: DeckLauncherProtocol | None = None,
        pwa_url: str = "http://127.0.0.1:8090/",
        focus_guard: FocusGuardProtocol | None = None,
    ) -> None:
        self._headless = headless or (not _IS_WIN and backend is None)
        self._backend: TrayBackendProtocol = backend or (
            _HeadlessTrayBackend() if self._headless else _Win32TrayBackend()
        )
        self._on_action = on_action
        self._on_click = on_click
        self._menu_items = tuple(menu_items)
        self._deck_launcher = deck_launcher
        self._pwa_url = pwa_url
        self._focus_guard = focus_guard
        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._handle: int | None = None
        self._state = PresenceState.IDLE
        self._detail = "Ready"
        self._atexit_registered = False

    @property
    def state(self) -> PresenceState:
        """Current tray presence state."""
        with self._lock:
            return self._state

    @property
    def is_running(self) -> bool:
        """True while the tray UI thread is alive."""
        with self._lock:
            return self._thread is not None and self._thread.is_alive()

    @property
    def focus_guard(self) -> FocusGuardProtocol:
        """Active FocusGuard instance for this tray controller."""
        if self._focus_guard is not None:
            return self._focus_guard
        from sushi.body.focus_guard import get_focus_guard

        return get_focus_guard()

    def focus_status(self) -> dict[str, Any]:
        """Return current FocusGuard quiet status, reason, override, and queue count."""
        snap = self.focus_guard.state
        return {
            "is_quiet": snap.is_quiet,
            "reason": str(snap.reason) if snap.reason is not None else None,
            "detail": snap.detail,
            "manual_override": snap.manual_override,
            "queued_count": snap.queued_count,
        }

    def effective_menu_items(self) -> tuple[TrayMenuItem, ...]:
        """Return tray menu items with live FocusGuard quiet state reflected in the label."""
        snap = self.focus_guard.state
        if snap.is_quiet:
            reason_label = str(snap.reason or "quiet")
            fg_label = f"Focus Guard: Quiet On ({reason_label})"
        elif snap.manual_override is False:
            fg_label = "Focus Guard: Override Off (Allow)"
        else:
            fg_label = "Focus Guard: Auto (Off)"
        return tuple(
            TrayMenuItem(item.action, fg_label, is_separator=item.is_separator)
            if item.action == "toggle_focus_guard"
            else item
            for item in self._menu_items
        )

    def _tooltip_text(self) -> str:
        with self._lock:
            state_val = self._state.value.replace("_", " ").title()
            detail = self._detail
        snap = self.focus_guard.state
        quiet_suffix = f" [Quiet: {snap.reason}]" if snap.is_quiet and snap.reason else ""
        base = f"Sushi — {state_val}{quiet_suffix}"
        return f"{base}: {detail}"[:127] if detail else base[:127]

    def _get_or_create_deck_launcher(self) -> DeckLauncherProtocol | None:
        if self._deck_launcher is not None:
            return self._deck_launcher
        if self._headless:
            return None
        from sushi.presence.deck_launcher import DeckLauncher

        self._deck_launcher = DeckLauncher()
        return self._deck_launcher

    def _handle_command(self, action: str) -> None:
        act = action.strip().lower()
        if act == "open_pwa":
            launcher = self._get_or_create_deck_launcher()
            if launcher is not None:
                try:
                    launcher.launch_or_focus(self._pwa_url)
                except Exception as exc:
                    logger.warning("tray.open_pwa_launch_failed err=%s", exc)
        elif act == "open_setup":
            launcher = self._get_or_create_deck_launcher()
            if launcher is not None:
                try:
                    setup_url = f"{self._pwa_url.rstrip('/')}/?setup=1"
                    launcher.launch_or_focus(setup_url)
                except Exception as exc:
                    logger.warning("tray.open_setup_launch_failed err=%s", exc)
        elif act in ("toggle_focus_guard", "focus_guard_toggle"):
            self.focus_guard.toggle_manual_override()
            set_menu_fn = getattr(self._backend, "set_menu_items", None)
            if callable(set_menu_fn):
                with contextlib.suppress(Exception):
                    set_menu_fn(self.effective_menu_items())
            with self._lock:
                cur_handle = self._handle
                cur_state = self._state
            if cur_handle:
                with contextlib.suppress(Exception):
                    self._backend.update_tray_icon(cur_handle, cur_state, self._tooltip_text())
        elif act in ("quit", "exit_app") and self._deck_launcher is not None:
            try:
                self._deck_launcher.close_deck()
            except Exception as exc:
                logger.warning("tray.close_deck_failed err=%s", exc)
        if self._on_action is not None:
            try:
                self._on_action(action)
            except Exception as exc:
                logger.warning("tray.action_callback_failed action=%s err=%s", action, exc)

    def _handle_taskbar_created(self) -> None:
        logger.info("tray.taskbar_created_recovered")
        with self._lock:
            cur_handle = self._handle
            cur_state = self._state
        tooltip = self._tooltip_text()
        menu_items = self.effective_menu_items()
        set_menu_fn = getattr(self._backend, "set_menu_items", None)
        if callable(set_menu_fn):
            with contextlib.suppress(Exception):
                set_menu_fn(menu_items)
        readd_fn = getattr(self._backend, "readd_tray_icon", None)
        if callable(readd_fn) and cur_handle:
            readd_fn(cur_handle, cur_state, tooltip)
            return
        with self._lock:
            self._handle = self._backend.create_tray_icon(
                tooltip,
                cur_state,
                menu_items,
                self._handle_command,
                self._handle_taskbar_created,
                self._handle_click,
            )

    def _handle_click(self) -> None:
        if self._on_click is not None:
            try:
                self._on_click()
            except Exception as exc:
                logger.warning("tray.click_callback_failed err=%s", exc)

    def start(self) -> None:
        """Start the dedicated tray message-pump thread and register `atexit` cleanup."""
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            ready_ev = threading.Event()
            err_box: list[BaseException] = []

            def _worker() -> None:
                handle = 0
                try:
                    handle = self._backend.create_tray_icon(
                        self._tooltip_text(),
                        self._state,
                        self.effective_menu_items(),
                        self._handle_command,
                        self._handle_taskbar_created,
                        self._handle_click,
                    )
                    with self._lock:
                        self._handle = handle
                    ready_ev.set()
                    self._backend.pump_messages(handle, self._stop_event)
                except BaseException as exc:
                    err_box.append(exc)
                    ready_ev.set()
                finally:
                    with self._lock:
                        cur = self._handle
                        self._handle = None
                    if cur:
                        with contextlib.suppress(Exception):
                            self._backend.delete_tray_icon(cur)

            self._thread = threading.Thread(target=_worker, name="sushi-tray-ui", daemon=True)
            self._thread.start()
            if not self._atexit_registered:
                atexit.register(self.stop)
                self._atexit_registered = True

        ready_ev.wait(timeout=2.0)
        if err_box:
            raise RuntimeError(f"Failed to start TrayController: {err_box[0]}") from err_box[0]

    def set_state(self, state: PresenceState, detail: str = "") -> None:
        """Update tray icon state and tooltip safely."""
        with self._lock:
            self._state = state
            self._detail = detail
            handle = self._handle
        if handle:
            with contextlib.suppress(Exception):
                self._backend.update_tray_icon(handle, state, self._tooltip_text())

    def show_pairing_code(self, code: str, ttl_s: float) -> None:
        """Display a 6-digit Side-Panel pairing code in a native tray balloon."""
        self.show_alert(
            "Sushi Side-Panel Pairing Code",
            f"Enter code {code} in the Chrome/Edge Side-Panel (expires in {int(ttl_s)}s).",
            urgent=True,
        )

    def show_alert(self, title: str, message: str, *, urgent: bool = False) -> None:
        """Show a native tray notification without stealing focus, respecting FocusGuard."""
        guard = self.focus_guard
        if guard.should_suppress_popups(urgent=urgent):
            guard.enqueue_notification(
                title=title,
                message=message,
                category="tray_alert",
                urgent=urgent,
            )
            logger.info(
                "tray.alert_suppressed_by_focus_guard reason=%s title=%s", guard.reason, title
            )
            return
        with self._lock:
            handle = self._handle
        if handle:
            with contextlib.suppress(Exception):
                self._backend.show_balloon(handle, title, message)

    def flush_queued_alerts(self) -> int:
        """Deliver queued tray alerts once FocusGuard quiet mode has ended."""
        guard = self.focus_guard
        if guard.is_quiet:
            return 0
        items = guard.drain_queued_notifications(category="tray_alert")
        with self._lock:
            handle = self._handle
        for item in items:
            if handle:
                with contextlib.suppress(Exception):
                    self._backend.show_balloon(handle, item.title, item.message)
        return len(items)

    def stop(self) -> None:
        """Deterministically delete tray icon (`NIM_DELETE`) and close Deck Job Object."""
        if self._deck_launcher is not None:
            try:
                self._deck_launcher.close_deck()
            except Exception as exc:
                logger.warning("tray.stop_close_deck_failed err=%s", exc)
        with self._lock:
            self._stop_event.set()
            handle = self._handle
            self._handle = None
            thread = self._thread
            self._thread = None
        if handle:
            with contextlib.suppress(Exception):
                self._backend.delete_tray_icon(handle)
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=2.0)
