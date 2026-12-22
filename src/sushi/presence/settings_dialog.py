"""Pure Win32 ctypes Settings dialog reusing Sushi's Session 1 native window discipline."""

from __future__ import annotations

import contextlib
import ctypes
import logging
import sys
import threading
from collections.abc import Callable
from ctypes import wintypes
from typing import Any, Protocol

logger = logging.getLogger(__name__)

_IS_WIN = sys.platform == "win32"

WS_POPUP = 0x80000000
WS_CAPTION = 0x00C00000
WS_SYSMENU = 0x00080000
WS_VISIBLE = 0x10000000
WS_CHILD = 0x40000000
WS_TABSTOP = 0x00010000
WS_EX_TOPMOST = 0x00000008
WS_EX_TOOLWINDOW = 0x00000080

CBS_DROPDOWNLIST = 0x0003
BS_AUTOCHECKBOX = 0x0003
BS_PUSHBUTTON = 0x00000000
BS_DEFPUSHBUTTON = 0x00000001
BM_GETCHECK = 0x00F0
BM_SETCHECK = 0x00F1
BST_CHECKED = 1
BST_UNCHECKED = 0
CB_ADDSTRING = 0x0143
CB_GETCURSEL = 0x0147
CB_SETCURSEL = 0x014E

WM_CREATE = 0x0001
WM_DESTROY = 0x0002
WM_CLOSE = 0x0010
WM_COMMAND = 0x0111
SW_SHOW = 5

_ID_COMBO_SHORTCUT = 3001
_ID_CHK_AUTOSTART = 3002
_ID_BTN_SAVE = 3003
_ID_BTN_CANCEL = 3004
_ID_BTN_WORKBENCH = 3005
_ID_BTN_UPDATE = 3006

SHORTCUT_CHOICES: tuple[tuple[str, str], ...] = (
    ("ctrl+space", "Ctrl + Space (Default)"),
    ("ctrl+win+space", "Ctrl + Win + Space"),
    ("alt+space", "Alt + Space"),
    ("ctrl+shift+space", "Ctrl + Shift + Space"),
)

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


class SettingsDialogProtocol(Protocol):
    """Protocol for native or headless Sushi Settings dialog."""

    def open(
        self,
        *,
        current_shortcut: str = "ctrl+space",
        start_at_login: bool = False,
    ) -> None: ...

    def close(self) -> None: ...


class NativeSettingsDialog:
    """Native Win32 settings dialog for hold-to-talk shortcut, Start at login, and updates."""

    _CLASS_NAME = "SushiNativeSettingsDialog"

    def __init__(
        self,
        *,
        headless: bool = False,
        on_save: Callable[[str, bool], None] | None = None,
        on_open_workbench: Callable[[], None] | None = None,
        on_check_updates: Callable[[], None] | None = None,
    ) -> None:
        self._headless = headless or (not _IS_WIN)
        self._on_save = on_save
        self._on_open_workbench = on_open_workbench
        self._on_check_updates = on_check_updates
        self._lock = threading.RLock()
        self._thread: threading.Thread | None = None
        self._hwnd: int = 0
        self._is_open = False
        self._current_shortcut = "ctrl+space"
        self._start_at_login = False
        self._wndproc_ref: Any = None

    @property
    def is_open(self) -> bool:
        """True while the settings dialog is currently open."""
        with self._lock:
            return self._is_open

    def open(self, *, current_shortcut: str = "ctrl+space", start_at_login: bool = False) -> None:
        """Show the native Settings dialog (non-blocking)."""
        with self._lock:
            self._current_shortcut = str(current_shortcut or "ctrl+space").strip().lower()
            self._start_at_login = bool(start_at_login)
            if self._headless:
                self._is_open = True
                return
            if self._hwnd and self._thread is not None and self._thread.is_alive():
                with contextlib.suppress(Exception):
                    ctypes.windll.user32.SetForegroundWindow(self._hwnd)
                return
            self._is_open = True

            def _ui_thread() -> None:
                try:
                    self._run_win32_window()
                except Exception:
                    logger.exception("settings_dialog.win32_failed")
                finally:
                    with self._lock:
                        self._is_open = False
                        self._hwnd = 0

            self._thread = threading.Thread(
                target=_ui_thread, name="sushi-settings-dialog", daemon=True
            )
            self._thread.start()

    def submit(self, *, shortcut: str, start_at_login: bool) -> None:
        """Commit updated settings programmatically (used in tests and Win32 Save button)."""
        clean_shortcut = str(shortcut or "ctrl+space").strip().lower()
        flag = bool(start_at_login)
        with self._lock:
            self._current_shortcut = clean_shortcut
            self._start_at_login = flag
            self._is_open = False
        if self._on_save is not None:
            self._on_save(clean_shortcut, flag)

    def _run_win32_window(self) -> None:
        u32 = ctypes.windll.user32
        k32 = ctypes.windll.kernel32
        g32 = ctypes.windll.gdi32
        hinst = k32.GetModuleHandleW(None)
        cls_name = f"{self._CLASS_NAME}_{threading.get_ident()}"

        combo_hwnd = 0
        chk_hwnd = 0

        def _wndproc(hwnd: int, msg: int, wparam: int, lparam: int) -> int:
            if msg == WM_COMMAND:
                cid = wparam & 0xFFFF
                if cid == _ID_BTN_SAVE:
                    idx = int(u32.SendMessageW(combo_hwnd, CB_GETCURSEL, 0, 0))
                    sel = (
                        SHORTCUT_CHOICES[idx][0]
                        if 0 <= idx < len(SHORTCUT_CHOICES)
                        else self._current_shortcut
                    )
                    checked = int(u32.SendMessageW(chk_hwnd, BM_GETCHECK, 0, 0)) == BST_CHECKED
                    u32.DestroyWindow(hwnd)
                    self.submit(shortcut=sel, start_at_login=checked)
                    return 0
                if cid == _ID_BTN_CANCEL:
                    u32.DestroyWindow(hwnd)
                    return 0
                if cid == _ID_BTN_WORKBENCH and self._on_open_workbench is not None:
                    self._on_open_workbench()
                    return 0
                if cid == _ID_BTN_UPDATE and self._on_check_updates is not None:
                    self._on_check_updates()
                    return 0
            if msg == WM_CLOSE:
                u32.DestroyWindow(hwnd)
                return 0
            if msg == WM_DESTROY:
                u32.PostQuitMessage(0)
                return 0
            return int(u32.DefWindowProcW(hwnd, msg, wparam, lparam))

        self._wndproc_ref = _WNDPROC_TYPE(_wndproc)
        wc = _WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(_WNDCLASSEXW)
        wc.lpfnWndProc = self._wndproc_ref
        wc.hInstance = hinst
        wc.hbrBackground = g32.GetStockObject(0)
        wc.lpszClassName = cls_name
        u32.RegisterClassExW(ctypes.byref(wc))

        style = WS_POPUP | WS_CAPTION | WS_SYSMENU | WS_VISIBLE
        hwnd = int(
            u32.CreateWindowExW(
                WS_EX_TOPMOST | WS_EX_TOOLWINDOW,
                cls_name,
                "Sushi Settings",
                style,
                220,
                160,
                420,
                260,
                None,
                None,
                hinst,
                None,
            )
            or 0
        )
        if not hwnd:
            u32.UnregisterClassW(cls_name, hinst)
            return
        with self._lock:
            self._hwnd = hwnd

        try:
            u32.CreateWindowExW(
                0,
                "STATIC",
                "Hold-to-talk shortcut:",
                WS_CHILD | WS_VISIBLE,
                20,
                20,
                180,
                22,
                hwnd,
                None,
                hinst,
                None,
            )
            combo_hwnd = int(
                u32.CreateWindowExW(
                    0,
                    "COMBOBOX",
                    "",
                    WS_CHILD | WS_VISIBLE | WS_TABSTOP | CBS_DROPDOWNLIST,
                    20,
                    46,
                    360,
                    140,
                    hwnd,
                    wintypes.HMENU(_ID_COMBO_SHORTCUT),
                    hinst,
                    None,
                )
                or 0
            )
            sel_idx = 0
            for idx, (slug, label) in enumerate(SHORTCUT_CHOICES):
                u32.SendMessageW(combo_hwnd, CB_ADDSTRING, 0, ctypes.c_wchar_p(label))
                if slug == self._current_shortcut:
                    sel_idx = idx
            u32.SendMessageW(combo_hwnd, CB_SETCURSEL, sel_idx, 0)

            chk_hwnd = int(
                u32.CreateWindowExW(
                    0,
                    "BUTTON",
                    "Start Sushi automatically at Windows login",
                    WS_CHILD | WS_VISIBLE | WS_TABSTOP | BS_AUTOCHECKBOX,
                    20,
                    92,
                    360,
                    26,
                    hwnd,
                    wintypes.HMENU(_ID_CHK_AUTOSTART),
                    hinst,
                    None,
                )
                or 0
            )
            u32.SendMessageW(
                chk_hwnd,
                BM_SETCHECK,
                BST_CHECKED if self._start_at_login else BST_UNCHECKED,
                0,
            )

            u32.CreateWindowExW(
                0,
                "BUTTON",
                "Check for updates",
                WS_CHILD | WS_VISIBLE | WS_TABSTOP | BS_PUSHBUTTON,
                20,
                134,
                160,
                30,
                hwnd,
                wintypes.HMENU(_ID_BTN_UPDATE),
                hinst,
                None,
            )
            u32.CreateWindowExW(
                0,
                "BUTTON",
                "Open Workbench",
                WS_CHILD | WS_VISIBLE | WS_TABSTOP | BS_PUSHBUTTON,
                195,
                134,
                185,
                30,
                hwnd,
                wintypes.HMENU(_ID_BTN_WORKBENCH),
                hinst,
                None,
            )
            u32.CreateWindowExW(
                0,
                "BUTTON",
                "Save",
                WS_CHILD | WS_VISIBLE | WS_TABSTOP | BS_DEFPUSHBUTTON,
                200,
                182,
                85,
                30,
                hwnd,
                wintypes.HMENU(_ID_BTN_SAVE),
                hinst,
                None,
            )
            u32.CreateWindowExW(
                0,
                "BUTTON",
                "Cancel",
                WS_CHILD | WS_VISIBLE | WS_TABSTOP | BS_PUSHBUTTON,
                295,
                182,
                85,
                30,
                hwnd,
                wintypes.HMENU(_ID_BTN_CANCEL),
                hinst,
                None,
            )

            u32.ShowWindow(hwnd, SW_SHOW)
            u32.SetForegroundWindow(hwnd)
            msg = wintypes.MSG()
            while int(u32.GetMessageW(ctypes.byref(msg), None, 0, 0)) > 0:
                if not bool(u32.IsDialogMessageW(hwnd, ctypes.byref(msg))):
                    u32.TranslateMessage(ctypes.byref(msg))
                    u32.DispatchMessageW(ctypes.byref(msg))
        finally:
            with contextlib.suppress(Exception):
                u32.UnregisterClassW(cls_name, hinst)

    def close(self) -> None:
        """Close the Win32 Settings dialog if open."""
        with self._lock:
            hwnd = self._hwnd
            thread = self._thread
            self._is_open = False
        if hwnd and _IS_WIN:
            with contextlib.suppress(Exception):
                ctypes.windll.user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=1.5)
