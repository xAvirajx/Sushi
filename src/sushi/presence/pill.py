"""Pure Win32 ctypes always-on-top Floating Status Pill (`WS_EX_NOACTIVATE`, native EDIT)."""

from __future__ import annotations

import asyncio
import contextlib
import ctypes
import inspect
import json
import logging
import os
import re
import sys
import threading
import time
from collections.abc import Callable
from ctypes import wintypes
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

import numpy as np

from sushi.presence.tray import PresenceState
from sushi.ui.themes import (
    DEFAULT_UI_THEME,
    NativeThemePalette,
    UIThemeState,
    apply_ui_theme_patch,
)

if TYPE_CHECKING:
    from sushi.body.focus_guard import FocusGuardProtocol
    from sushi.body.undo_journal import UndoJournal

logger = logging.getLogger(__name__)

_IS_WIN = sys.platform == "win32"

WS_EX_LAYERED = 0x00080000
WS_EX_TOPMOST = 0x00000008
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOACTIVATE = 0x08000000
PILL_EX_STYLE_IDLE = WS_EX_LAYERED | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE

WS_POPUP = 0x80000000
WS_VISIBLE = 0x10000000
WS_CHILD = 0x40000000
ES_AUTOHSCROLL = 0x0080

GWL_EXSTYLE = -20
SW_SHOWNOACTIVATE = 4
SW_SHOW = 5
SW_HIDE = 0
SWP_NOMOVE = 0x0002
SWP_NOSIZE = 0x0001
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_FRAMECHANGED = 0x0020
SWP_SHOWWINDOW = 0x0040
_HWND_TOPMOST = -1
_VK_MENU = 0x12
_INPUT_KEYBOARD = 1
_KEYEVENTF_KEYUP = 0x0002

WM_DESTROY = 0x0002
WM_CLOSE = 0x0010
WM_KILLFOCUS = 0x0008
WM_PAINT = 0x000F
WM_SETCURSOR = 0x0020
WM_MOUSEACTIVATE = 0x0021
WM_GETOBJECT = 0x003D
WM_NCHITTEST = 0x0084
WM_HOTKEY = 0x0312
UIA_ROOT_OBJECT_ID = -25
_HTCLIENT = 1
_IDC_ARROW = 32512
_PILL_BG_COLORREF = 0x000F1215  # #15120F Deep Espresso in COLORREF (0x00BBGGRR)
WM_DPICHANGED = 0x02E0
WM_MOUSEMOVE = 0x0200
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
WM_CAPTURECHANGED = 0x0215
WM_KEYDOWN = 0x0100
WM_APP_PILL_RENDER = 0x8011
WM_APP_PILL_NOACTIVATE = 0x8012
WM_APP_PILL_CLEAR_EDIT = 0x8013
WM_APP_PILL_FOCUS_CHIP = 0x8014
WM_COMMAND = 0x0111
CMD_PILL_STOP = 1001
CMD_PILL_CIRCLE = 1002
CMD_PILL_SKYDIVE = 1003
CMD_PILL_MODE = 1004
CMD_PILL_PRIVATE = 1005
CMD_PILL_UNDO = 1006
CMD_PILL_FOCUS = 1007
CMD_PILL_TYPE = 1008
MA_NOACTIVATE = 3


def _load_native_pill_uia() -> Any | None:
    """Return `sushi_native.pill_uia` when compiled and not disabled via env."""
    if os.environ.get("SUSHI_DISABLE_RUST_NATIVE") == "1":
        return None
    try:
        import sushi_native

        return getattr(sushi_native, "pill_uia", None)
    except Exception:
        return None

EXECUTION_MODE_ORDER: tuple[str, ...] = ("background", "guide", "dry_run", "drive")
_MODE_CHIP_LABELS: dict[str, str] = {
    "background": "Background",
    "guide": "Guide",
    "dry_run": "Dry-Run",
    "drive": "Drive",
}
_BRACKET_TAG_RE = re.compile(r"^(?:\[[^\]]+\]\s*)+")
_WCA_ACCENT_POLICY = 19
_ACCENT_DISABLED = 0
_ACCENT_ENABLE_BLURBEHIND = 3
_ACCENT_ENABLE_ACRYLICBLURBEHIND = 4


class _ACCENT_POLICY(ctypes.Structure):
    _fields_ = [
        ("AccentState", ctypes.c_int),
        ("AccentFlags", ctypes.c_int),
        ("GradientColor", ctypes.c_uint32),
        ("AnimationId", ctypes.c_int),
    ]


class _WINDOWCOMPOSITIONATTRIBDATA(ctypes.Structure):
    _fields_ = [
        ("Attribute", ctypes.c_int),
        ("Data", ctypes.c_void_p),
        ("SizeOfData", ctypes.c_size_t),
    ]


def apply_dwm_acrylic_composition(
    u32: Any,
    hwnd: int,
    *,
    gradient_abgr: int,
    reduce_transparency: bool = False,
) -> bool:
    """Apply Windows 10 DWM Acrylic glass behind the capsule, falling back gracefully."""
    if not hwnd:
        return False
    swca = getattr(u32, "SetWindowCompositionAttribute", None)
    if not callable(swca):
        return False
    with contextlib.suppress(Exception):
        if hasattr(swca, "argtypes"):
            swca.argtypes = [wintypes.HWND, ctypes.POINTER(_WINDOWCOMPOSITIONATTRIBDATA)]
            swca.restype = wintypes.BOOL
        states: tuple[tuple[int, int, int], ...] = (
            ((_ACCENT_DISABLED, 0, 0),)
            if reduce_transparency
            else (
                (_ACCENT_ENABLE_ACRYLICBLURBEHIND, 2, int(gradient_abgr) & 0xFFFFFFFF),
                (_ACCENT_ENABLE_BLURBEHIND, 2, 0),
            )
        )
        for state_code, flags, grad in states:
            policy = _ACCENT_POLICY(state_code, flags, grad, 0)
            data = _WINDOWCOMPOSITIONATTRIBDATA(
                _WCA_ACCENT_POLICY,
                ctypes.cast(ctypes.pointer(policy), ctypes.c_void_p),
                ctypes.sizeof(policy),
            )
            if bool(swca(hwnd, ctypes.byref(data))):
                return True
    return False

LWA_ALPHA = 0x00000002
SRCCOPY = 0x00CC0020
WDA_NONE = 0x00000000
WDA_MONITOR = 0x00000001
WDA_EXCLUDEFROMCAPTURE = 0x00000011
_DRAG_THRESHOLD_PX = 3


def _premultiply_bgra(img: Any) -> bytes:
    """Premultiply RGBA pixels by alpha and swizzle to BGRA for `UpdateLayeredWindow`."""
    arr = np.asarray(img.convert("RGBA"), dtype=np.uint16)
    alpha = arr[..., 3:4]
    rgb = (arr[..., :3] * alpha + 127) // 255
    bgra = np.concatenate((rgb[..., ::-1], alpha), axis=-1).astype(np.uint8)
    return bgra.tobytes()
VK_TAB = 0x09
VK_RETURN = 0x0D
VK_SHIFT = 0x10
VK_ESCAPE = 0x1B
VK_SPACE = 0x20
VK_LEFT = 0x25
VK_RIGHT = 0x27
VK_Z = 0x5A
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
ULW_ALPHA = 0x00000002
AC_SRC_OVER = 0x00
AC_SRC_ALPHA = 0x01

_PILL_GROUND_RGBA: tuple[int, int, int, int] = (10, 26, 30, 168)    # #0A1A1E Oceanic Teal
_PILL_RIM_HIGHLIGHT_RGBA: tuple[int, int, int, int] = (153, 246, 228, 128) # Aquamarine rim
_PILL_BORDER_RGBA: tuple[int, int, int, int] = (45, 212, 191, 148)      # Subtle glass border
_PILL_ACTIVE_RGBA: tuple[int, int, int, int] = (45, 212, 191, 255)       # #2DD4BF Sea-Teal
_PILL_TEXT_RGBA: tuple[int, int, int, int] = (240, 253, 250, 255)        # #F0FDFA Teal-White
_PILL_STOP_BG_RGBA: tuple[int, int, int, int] = (68, 22, 24, 216)        # Crimson glass chip
_PILL_CHIP_BG_RGBA: tuple[int, int, int, int] = (16, 38, 44, 196)        # Translucent chip
_PILL_STOP_BORDER_RGBA: tuple[int, int, int, int] = (248, 113, 113, 255) # Coral Stop rim

_FONT_CACHE: dict[int, Any] = {}


def _load_pill_font(size_px: int) -> Any:
    """Load crisp system sans font for the native pill, with clean PIL fallback."""
    cached = _FONT_CACHE.get(size_px)
    if cached is not None:
        return cached
    from PIL import ImageFont

    font_obj: Any = None
    for candidate in (
        r"C:\Windows\Fonts\SegUIVar.ttf",
        r"C:\Windows\Fonts\segoeui.ttf",
        r"C:\Windows\Fonts\segoeuib.ttf",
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

_STATE_DOT_RGB: dict[PresenceState, tuple[int, int, int]] = {
    PresenceState.IDLE: (45, 212, 191),             # Luminous Sea-Teal Ready
    PresenceState.LISTENING: (251, 146, 60),        # Warm Copper Listening
    PresenceState.THINKING: (56, 189, 248),         # Sky Azure Working
    PresenceState.SPEAKING: (167, 243, 208),        # Soft Mint Speaking
    PresenceState.APPROVAL_NEEDED: (248, 113, 113), # Coral Vermilion Confirmation
    PresenceState.OFFLINE_ERROR: (148, 163, 184),   # Cool Slate Offline
}


_EXPECTED_NONFATAL_WDA_ERRORS = frozenset({5, 8, 50, 87})


def _get_win32_last_error(k32: Any = None) -> int:
    """Return Win32 GetLastError() code when available, else 0."""
    target_k32 = k32
    if target_k32 is None and _IS_WIN:
        target_k32 = getattr(ctypes, "windll", None)
        if target_k32 is not None:
            target_k32 = getattr(target_k32, "kernel32", None)
    fn = getattr(target_k32, "GetLastError", None) if target_k32 is not None else None
    if callable(fn):
        try:
            return int(fn() or 0)
        except Exception:
            return 0
    return 0


def apply_window_capture_exclusion(u32: Any, hwnd: int, *, k32: Any = None) -> int:
    """Enforce `WDA_EXCLUDEFROMCAPTURE` (0x11) with clean fallback to `WDA_MONITOR` (0x01)."""
    wda_fn = getattr(u32, "SetWindowDisplayAffinity", None)
    if not callable(wda_fn):
        logger.warning("pill.set_window_display_affinity_unavailable hwnd=%s", hwnd)
        return 0
    if bool(wda_fn(hwnd, WDA_EXCLUDEFROMCAPTURE)):
        return WDA_EXCLUDEFROMCAPTURE
    err_excl = _get_win32_last_error(k32)
    if bool(wda_fn(hwnd, WDA_MONITOR)):
        logger.warning(
            "pill.wda_exclude_from_capture_failed hwnd=%s affinity=0x%08x "
            "win32_err=%d fallback=WDA_MONITOR",
            hwnd,
            WDA_EXCLUDEFROMCAPTURE,
            err_excl,
        )
        return WDA_MONITOR
    err_mon = _get_win32_last_error(k32)
    if err_excl in _EXPECTED_NONFATAL_WDA_ERRORS or err_mon in _EXPECTED_NONFATAL_WDA_ERRORS:
        logger.debug(
            "pill.wda_nonfatal_skipped hwnd=%s err_exclude=%d err_monitor=%d",
            hwnd,
            err_excl,
            err_mon,
        )
    else:
        logger.warning(
            "pill.wda_exclude_from_capture_failed hwnd=%s affinity=0x%08x "
            "win32_err=%d fallback=WDA_MONITOR",
            hwnd,
            WDA_EXCLUDEFROMCAPTURE,
            err_excl,
        )
        logger.warning(
            "pill.wda_monitor_fallback_failed hwnd=%s affinity=0x%08x win32_err=%d",
            hwnd,
            WDA_MONITOR,
            err_mon,
        )
    return 0


class PresencePillProtocol(Protocol):
    """Lifecycle and dictation focus interface for the floating status pill."""

    def show_state(self, state: PresenceState, label: str = "") -> None: ...

    def focus(self) -> None: ...

    def await_text(self, timeout_s: float) -> str: ...

    def request_dictation_focus(self, timeout_s: float) -> str: ...

    def hide_input(self) -> None: ...

    def set_theme(
        self,
        accent: str = "teal",
        appearance: str = "dark",
        reduce_transparency: bool = False,
    ) -> None: ...

    @property
    def theme_state(self) -> dict[str, Any]: ...

    def destroy(self) -> None: ...

    def close(self) -> None: ...


class PillBackendProtocol(Protocol):
    """Testable Win32/headless backend interface for the layered floating pill."""

    def create_pill_window(
        self,
        ex_style: int,
        width: int,
        height: int,
        on_submit: Callable[[str], None],
        on_click: Callable[[], None],
        on_escape: Callable[[], None],
        on_hotkey: Callable[[], None],
        hotkey: str,
    ) -> int: ...

    def render_pill(
        self,
        hwnd: int,
        state: PresenceState,
        label: str,
        input_visible: bool,
        dpi_scale: float,
    ) -> None: ...

    def set_noactivate(self, hwnd: int, noactivate: bool) -> None: ...

    def get_edit_text(self, hwnd: int) -> str: ...

    def clear_edit_text(self, hwnd: int) -> None: ...

    def pump_until_closed(self, hwnd: int, stop_event: threading.Event) -> None: ...

    def destroy_pill_window(self, hwnd: int) -> None: ...


class _HeadlessPillBackend:
    """CI/non-Windows headless Pill backend preserving `WS_EX_NOACTIVATE` contract."""

    def __init__(self) -> None:
        self._next_hwnd = 1
        self.noactivate = True
        self.input_visible = False
        self.state = PresenceState.IDLE
        self.label = ""
        self.edit_text = ""
        self.focus_quiet = False
        self._on_stop: Callable[[], None] | None = None
        self._on_undo: Callable[[], Any] | None = None
        self._undo_hotkey: str = "ctrl+shift+z"
        self._on_focus_toggle: Callable[[], Any] | None = None

    def set_on_stop(self, on_stop: Callable[[], None] | None) -> None:
        self._on_stop = on_stop

    def set_on_undo(
        self, on_undo: Callable[[], Any] | None, *, hotkey: str = "ctrl+shift+z"
    ) -> None:
        self._on_undo = on_undo
        self._undo_hotkey = hotkey

    def set_on_focus_toggle(self, on_focus_toggle: Callable[[], Any] | None) -> None:
        self._on_focus_toggle = on_focus_toggle

    def set_focus_guard_display(self, quiet: bool) -> None:
        self.focus_quiet = bool(quiet)

    def create_pill_window(
        self,
        ex_style: int,
        width: int,
        height: int,
        on_submit: Callable[[str], None],
        on_click: Callable[[], None],
        on_escape: Callable[[], None],
        on_hotkey: Callable[[], None],
        hotkey: str,
    ) -> int:
        del width, height, on_submit, on_click, on_escape, on_hotkey, hotkey
        self.noactivate = bool(ex_style & WS_EX_NOACTIVATE)
        hwnd = self._next_hwnd
        self._next_hwnd += 1
        return hwnd

    def render_pill(
        self,
        hwnd: int,
        state: PresenceState,
        label: str,
        input_visible: bool,
        dpi_scale: float,
    ) -> None:
        del hwnd, dpi_scale
        self.state = state
        self.label = label
        self.input_visible = input_visible

    def set_noactivate(self, hwnd: int, noactivate: bool) -> None:
        del hwnd
        self.noactivate = noactivate

    def get_edit_text(self, hwnd: int) -> str:
        del hwnd
        return self.edit_text

    def clear_edit_text(self, hwnd: int) -> None:
        del hwnd
        self.edit_text = ""

    def pump_until_closed(self, hwnd: int, stop_event: threading.Event) -> None:
        del hwnd
        stop_event.wait(timeout=3600.0)

    def destroy_pill_window(self, hwnd: int) -> None:
        del hwnd


_WNDPROC_TYPE = ctypes.WINFUNCTYPE(
    ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
)


class _PAINTSTRUCT(ctypes.Structure):
    _fields_ = [
        ("hdc", wintypes.HDC),
        ("fErase", wintypes.BOOL),
        ("rcPaint", wintypes.RECT),
        ("fRestore", wintypes.BOOL),
        ("fIncUpdate", wintypes.BOOL),
        ("rgbReserved", wintypes.BYTE * 32),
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


def _parse_hotkey(hotkey: str) -> tuple[int, int]:
    mods = 0
    vk = 0x53  # 'S'
    for tok in (t.strip().lower() for t in hotkey.split("+") if t.strip()):
        if tok in {"ctrl", "control"}:
            mods |= MOD_CONTROL
        elif tok == "alt":
            mods |= MOD_ALT
        elif tok == "shift":
            mods |= MOD_SHIFT
        elif tok in {"win", "lwin", "rwin"}:
            mods |= MOD_WIN
        elif tok == "space":
            vk = 0x20
        elif len(tok) == 1 and tok.isalnum():
            vk = ord(tok.upper())
    return mods, vk


class _PillMouseInput(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _PillKeybdInput(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _PillHardwareInput(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _PillInputUnion(ctypes.Union):
    _fields_ = [
        ("mi", _PillMouseInput),
        ("ki", _PillKeybdInput),
        ("hi", _PillHardwareInput),
    ]


class _PillInput(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("union", _PillInputUnion)]


class _Win32PillBackend:
    """Pure `ctypes` `UpdateLayeredWindow` BGRA Floating Pill + native `EDIT` bar."""

    _CLASS_NAME = "SushiPresencePillWindow"
    _HOTKEY_ID = 7701
    _CIRCLE_HOTKEY_ID = 7702
    _SKYDIVE_HOTKEY_ID = 7703
    _UNDO_HOTKEY_ID = 7704
    _FOCUS_HOTKEY_ID = 7705

    def __init__(self) -> None:
        if not _IS_WIN:
            raise RuntimeError("Win32 pill requires Windows.")
        self._u32 = ctypes.windll.user32
        self._g32 = ctypes.windll.gdi32
        self._k32 = ctypes.windll.kernel32
        self._bind_types()
        self._edit_hwnds: dict[int, int] = {}
        self._classes: dict[int, str] = {}
        self._lock = threading.Lock()
        self._ui_thread_ident = 0
        self._pumping_loop = False
        self._focus_sync_event = threading.Event()
        self._pending_render: dict[int, tuple[PresenceState, str, bool, float]] = {}
        self._last_surface: dict[int, tuple[int, int, bytes]] = {}
        self._stop_rects: dict[int, tuple[int, int, int, int]] = {}
        self._circle_rects: dict[int, tuple[int, int, int, int]] = {}
        self._skydive_rects: dict[int, tuple[int, int, int, int]] = {}
        self._mode_rects: dict[int, tuple[int, int, int, int]] = {}
        self._private_rects: dict[int, tuple[int, int, int, int]] = {}
        self._ask_rects: dict[int, tuple[int, int, int, int]] = {}
        self._undo_rects: dict[int, tuple[int, int, int, int]] = {}
        self._focus_rects: dict[int, tuple[int, int, int, int]] = {}
        self._drag_origin: dict[int, tuple[int, int, int, int, bool]] = {}
        self._position_path: Path | None = None
        self._theme_state: UIThemeState = DEFAULT_UI_THEME
        self._arrow_cursor: int = 0
        self._noactivate = True
        self._idle_redraw_hz = 0
        self._width = 180
        self._height = 28
        self._wndproc_ref: Any = None
        self._on_submit: Callable[[str], None] | None = None
        self._on_click: Callable[[], None] | None = None
        self._on_escape: Callable[[], None] | None = None
        self._on_hotkey: Callable[[], None] | None = None
        self._on_stop: Callable[[], None] | None = None
        self._on_circle: Callable[[], None] | None = None
        self._circle_hotkey: str = "ctrl+alt+c"
        self._on_skydive: Callable[[], None] | None = None
        self._skydive_hotkey: str = "ctrl+alt+v"
        self._on_mode_cycle: Callable[[], None] | None = None
        self._on_private_toggle: Callable[[], None] | None = None
        self._on_undo: Callable[[], None] | None = None
        self._undo_hotkey: str = "ctrl+shift+z"
        self._focus_hotkey: str = "ctrl+alt+shift+p"
        self._on_focus_toggle: Callable[[], None] | None = None
        self._execution_mode: str = "background"
        self._private_mode: bool = False
        self._focus_quiet: bool = False
        self._wda_affinity: dict[int, int] = {}
        self._wda_retried: set[int] = set()
        self._pill_uia: Any | None = _load_native_pill_uia()
        self._focused_chip_id: dict[int, str | None] = {}
        self._kbd_nav_active: set[int] = set()
        self._prev_foreground_hwnd: dict[int, int] = {}
        self._last_render_params: dict[int, tuple[PresenceState, str, bool, float]] = {}

    def set_on_mode_cycle(self, on_mode_cycle: Callable[[], None] | None) -> None:
        """Register callback invoked when the inline mode chip (`BG/GUIDE/DRY/DRIVE`) is clicked."""
        self._on_mode_cycle = on_mode_cycle

    def set_on_private_toggle(self, on_private_toggle: Callable[[], None] | None) -> None:
        """Register callback invoked when the inline `[PRIV]` toggle chip is clicked."""
        self._on_private_toggle = on_private_toggle

    def set_execution_mode_display(self, mode: str) -> None:
        """Store execution mode displayed on the Pill mode chip."""
        self._execution_mode = str(mode or "background").strip().lower()

    def set_private_mode_display(self, enabled: bool) -> None:
        """Store Private Mode flag displayed on the Pill shield chip."""
        self._private_mode = bool(enabled)

    def set_on_undo(
        self,
        on_undo: Callable[[], None] | None,
        *,
        hotkey: str = "ctrl+shift+z",
    ) -> None:
        """Register callback and global hotkey (`Ctrl+Shift+Z`) for the inline `[Undo]` chip."""
        self._on_undo = on_undo
        self._undo_hotkey = hotkey

    def set_on_focus_toggle(self, on_focus_toggle: Callable[[], None] | None) -> None:
        """Register callback invoked when the inline Focus Guard `[Quiet/Focus]` chip is clicked."""
        self._on_focus_toggle = on_focus_toggle

    def set_focus_hotkey(self, hotkey: str) -> None:
        """Configure global hotkey that activates Pill keyboard chip navigation."""
        clean = str(hotkey or "").strip()
        if clean:
            self._focus_hotkey = clean

    def set_focus_guard_display(self, quiet: bool) -> None:
        """Store FocusGuard quiet flag displayed on the Pill focus chip."""
        self._focus_quiet = bool(quiet)

    def set_theme_state(self, state: UIThemeState) -> None:
        """Update active Liquid Glass theme state and refresh DWM composition."""
        self._theme_state = state
        pal = state.palette
        for hwnd in list(self._classes):
            apply_dwm_acrylic_composition(
                self._u32,
                hwnd,
                gradient_abgr=pal.acrylic_abgr,
                reduce_transparency=state.reduce_transparency,
            )

    def set_position_path(self, path: Path | None) -> None:
        """Configure optional JSON file where user-dragged pill coordinates persist."""
        self._position_path = path

    def _load_saved_position(self, screen_w: int, width: int) -> tuple[int, int]:
        default_x = max(16, (screen_w - width) // 2)
        default_y = 16
        if self._position_path is None or not self._position_path.is_file():
            return default_x, default_y
        try:
            raw = json.loads(self._position_path.read_text(encoding="utf-8"))
            sx = int(raw["x"])
            sy = int(raw["y"])
            if 0 <= sx <= max(16, screen_w - 80) and 0 <= sy <= 2400:
                return sx, sy
        except Exception as exc:
            logger.debug("pill.load_position_failed path=%s err=%s", self._position_path, exc)
        return default_x, default_y

    def _save_position(self, hwnd: int) -> None:
        if self._position_path is None:
            return
        get_rect = getattr(self._u32, "GetWindowRect", None)
        if not callable(get_rect):
            return
        rc = wintypes.RECT()
        if not bool(get_rect(hwnd, ctypes.byref(rc))):
            return
        try:
            self._position_path.parent.mkdir(parents=True, exist_ok=True)
            self._position_path.write_text(
                json.dumps({"x": int(rc.left), "y": int(rc.top)}),
                encoding="utf-8",
            )
        except Exception as exc:
            logger.debug("pill.save_position_failed path=%s err=%s", self._position_path, exc)

    def set_on_stop(self, on_stop: Callable[[], None] | None) -> None:
        """Register callback invoked when the inline `[STOP]` button is clicked."""
        self._on_stop = on_stop

    def set_on_circle(
        self,
        on_circle: Callable[[], None] | None,
        *,
        hotkey: str = "ctrl+alt+c",
    ) -> None:
        """Register callback and global hotkey for the inline `[Circle]` trigger."""
        self._on_circle = on_circle
        self._circle_hotkey = hotkey

    def set_on_skydive(
        self,
        on_skydive: Callable[[], None] | None,
        *,
        hotkey: str = "ctrl+alt+v",
    ) -> None:
        """Register callback and global hotkey (`Ctrl+Alt+V`) for Skydive toggle."""
        self._on_skydive = on_skydive
        self._skydive_hotkey = hotkey

    def get_stop_rect(self, hwnd: int) -> tuple[int, int, int, int] | None:
        """Return active inline `[STOP]` hit-test rectangle `(x1, y1, x2, y2)` or None."""
        return self._stop_rects.get(hwnd)

    def get_circle_rect(self, hwnd: int) -> tuple[int, int, int, int] | None:
        """Return active inline `[Circle]` hit-test rectangle `(x1, y1, x2, y2)` or None."""
        return self._circle_rects.get(hwnd)

    def get_skydive_rect(
        self, hwnd: int
    ) -> tuple[int, int, int, int] | None:
        """Return inline `[Sky]` hit-test rectangle `(x1, y1, x2, y2)` or None."""
        return self._skydive_rects.get(hwnd)

    def get_undo_rect(self, hwnd: int) -> tuple[int, int, int, int] | None:
        """Return inline `[Undo]` hit-test rectangle `(x1, y1, x2, y2)` or None."""
        return self._undo_rects.get(hwnd)

    def get_focus_rect(self, hwnd: int) -> tuple[int, int, int, int] | None:
        """Return inline `[Focus/Quiet]` hit-test rectangle `(x1, y1, x2, y2)` or None."""
        return self._focus_rects.get(hwnd)

    def _dispatch_action(self, cb: Callable[[], None] | None) -> None:
        """Invoke pill callbacks without blocking the Win32 GetMessageW/DispatchMessageW loop."""
        if cb is None:
            return
        if not self._pumping_loop:
            cb()
            return

        def _runner() -> None:
            try:
                cb()
            except Exception as exc:
                logger.warning("pill.action_callback_failed err=%s", exc)

        threading.Thread(target=_runner, name="sushi-pill-action", daemon=True).start()

    @staticmethod
    def _rect_contains(rect: tuple[int, int, int, int] | None, x: int, y: int) -> bool:
        if rect is None:
            return False
        x1, y1, x2, y2 = rect
        return x1 <= x <= x2 and y1 <= y <= y2

    def hit_test_stop(self, hwnd: int, x: int, y: int) -> bool:
        """Return True when client coordinate `(x, y)` lies inside the inline `[STOP]` button."""
        return self._rect_contains(self._stop_rects.get(hwnd), x, y)

    def hit_test_circle(self, hwnd: int, x: int, y: int) -> bool:
        """Return True when client coordinate `(x, y)` lies inside the inline `[Circle]` button."""
        return self._rect_contains(self._circle_rects.get(hwnd), x, y)

    def hit_test_skydive(self, hwnd: int, x: int, y: int) -> bool:
        """Return True when client coordinate `(x, y)` lies inside the inline `[Sky]` button."""
        return self._rect_contains(self._skydive_rects.get(hwnd), x, y)

    def hit_test_mode(self, hwnd: int, x: int, y: int) -> bool:
        """Return True when client coordinate `(x, y)` lies inside the inline mode chip."""
        return self._rect_contains(self._mode_rects.get(hwnd), x, y)

    def hit_test_private(self, hwnd: int, x: int, y: int) -> bool:
        """Return True when client coordinate `(x, y)` lies inside the Private shield chip."""
        return self._rect_contains(self._private_rects.get(hwnd), x, y)

    def hit_test_ask(self, hwnd: int, x: int, y: int) -> bool:
        """Return True when client coordinate `(x, y)` lies inside the inline Type/Ask chip."""
        return self._rect_contains(self._ask_rects.get(hwnd), x, y)

    def hit_test_undo(self, hwnd: int, x: int, y: int) -> bool:
        """Return True when client coordinate `(x, y)` lies inside the inline `[Undo]` chip."""
        return self._rect_contains(self._undo_rects.get(hwnd), x, y)

    def hit_test_focus(self, hwnd: int, x: int, y: int) -> bool:
        """Return True when client coordinate `(x, y)` lies inside the Focus Guard chip."""
        return self._rect_contains(self._focus_rects.get(hwnd), x, y)

    def _is_on_action_chip(self, hwnd: int, x: int, y: int) -> bool:
        return (
            self.hit_test_stop(hwnd, x, y)
            or self.hit_test_circle(hwnd, x, y)
            or self.hit_test_skydive(hwnd, x, y)
            or self.hit_test_mode(hwnd, x, y)
            or self.hit_test_private(hwnd, x, y)
            or self.hit_test_ask(hwnd, x, y)
            or self.hit_test_undo(hwnd, x, y)
            or self.hit_test_focus(hwnd, x, y)
        )

    def _build_uia_chip_specs(self, hwnd: int) -> list[Any]:
        """Build ordered UIA chip specs strictly from live `_render_pill_ui` hit-rects."""
        pill_uia = self._pill_uia
        if pill_uia is None:
            return []
        spec_cls = getattr(pill_uia, "PillChipSpec", None)
        if spec_cls is None:
            return []
        mode_lbl = _MODE_CHIP_LABELS.get(self._execution_mode, "Background")
        focused_id = self._focused_chip_id.get(hwnd)
        entries: tuple[
            tuple[str, str, str, int, dict[int, tuple[int, int, int, int]], bool, bool, bool],
            ...,
        ] = (
            (
                "focus",
                "Focus",
                "Focus Guard: Quiet" if self._focus_quiet else "Focus Guard: Off",
                CMD_PILL_FOCUS,
                self._focus_rects,
                self._on_focus_toggle is not None,
                True,
                self._focus_quiet,
            ),
            (
                "undo",
                "Undo",
                f"Undo last action ({self._undo_hotkey})",
                CMD_PILL_UNDO,
                self._undo_rects,
                self._on_undo is not None,
                False,
                False,
            ),
            (
                "type",
                "Type",
                "Type a command to Sushi",
                CMD_PILL_TYPE,
                self._ask_rects,
                self._on_click is not None,
                False,
                False,
            ),
            (
                "voice",
                "Voice",
                f"Toggle voice mode ({self._skydive_hotkey})",
                CMD_PILL_SKYDIVE,
                self._skydive_rects,
                self._on_skydive is not None,
                False,
                False,
            ),
            (
                "circle",
                "Circle",
                f"Circle to search ({self._circle_hotkey})",
                CMD_PILL_CIRCLE,
                self._circle_rects,
                self._on_circle is not None,
                False,
                False,
            ),
            (
                "mode",
                "Mode",
                f"Mode: {mode_lbl}",
                CMD_PILL_MODE,
                self._mode_rects,
                self._on_mode_cycle is not None,
                False,
                False,
            ),
            (
                "private",
                "Private",
                "Private Mode: On" if self._private_mode else "Private Mode: Off",
                CMD_PILL_PRIVATE,
                self._private_rects,
                self._on_private_toggle is not None,
                True,
                self._private_mode,
            ),
            (
                "stop",
                "Stop",
                "Emergency Stop: Abort active task",
                CMD_PILL_STOP,
                self._stop_rects,
                self._on_stop is not None,
                False,
                False,
            ),
        )
        specs: list[Any] = []
        for chip_id, name, help_text, cmd_id, rect_map, enabled, is_toggle, toggle_state in entries:
            rect = rect_map.get(hwnd)
            if rect is None:
                continue
            specs.append(
                spec_cls(
                    chip_id=chip_id,
                    automation_id=f"sushi.pill.{chip_id}",
                    name=name,
                    help_text=help_text,
                    command_id=cmd_id,
                    rect_client=rect,
                    is_enabled=enabled,
                    is_toggle=is_toggle,
                    toggle_state=toggle_state,
                    has_keyboard_focus=(focused_id == chip_id),
                )
            )
        return specs

    def _sync_uia_chips(self, hwnd: int, *, visible: bool = True) -> None:
        pill_uia = self._pill_uia
        if pill_uia is None:
            return
        with contextlib.suppress(Exception):
            pill_uia.sync_chips(hwnd, self._build_uia_chip_specs(hwnd), visible)

    def _ordered_chip_ids(self, hwnd: int) -> list[str]:
        return [s.chip_id for s in self._build_uia_chip_specs(hwnd)]

    def _repaint_cached_state(self, hwnd: int) -> None:
        params = self._last_render_params.get(hwnd)
        if params is not None:
            self._render_pill_ui(hwnd, *params)

    def _enter_chip_keyboard_nav(self, hwnd: int, *, chip_index: int = 0) -> bool:
        chip_ids = self._ordered_chip_ids(hwnd)
        if not chip_ids:
            return False
        if hwnd not in self._kbd_nav_active:
            fg = int(self._u32.GetForegroundWindow() or 0)
            edit_hwnd = self._edit_hwnds.get(hwnd, 0)
            if fg and fg != hwnd and fg != edit_hwnd:
                self._prev_foreground_hwnd[hwnd] = fg
            self._kbd_nav_active.add(hwnd)
        focused_id = chip_ids[chip_index % len(chip_ids)]
        self._focused_chip_id[hwnd] = focused_id
        self._noactivate = False
        cur_style = int(self._u32.GetWindowLongPtrW(hwnd, GWL_EXSTYLE))
        self._u32.SetWindowLongPtrW(hwnd, GWL_EXSTYLE, cur_style & ~WS_EX_NOACTIVATE)
        self._u32.SetWindowPos(
            hwnd,
            wintypes.HWND(_HWND_TOPMOST),
            0,
            0,
            0,
            0,
            SWP_NOMOVE | SWP_NOSIZE | SWP_SHOWWINDOW | SWP_FRAMECHANGED,
        )
        self._u32.SetForegroundWindow(hwnd)
        self._u32.SetFocus(hwnd)
        self._repaint_cached_state(hwnd)
        if self._pill_uia is not None:
            with contextlib.suppress(Exception):
                self._pill_uia.set_focused_chip(hwnd, focused_id)
        return True

    def _exit_chip_keyboard_nav(self, hwnd: int, *, restore_foreground: bool = True) -> None:
        self._kbd_nav_active.discard(hwnd)
        self._focused_chip_id[hwnd] = None
        if self._pill_uia is not None:
            with contextlib.suppress(Exception):
                self._pill_uia.set_focused_chip(hwnd, None)
        self._noactivate = True
        cur_style = int(self._u32.GetWindowLongPtrW(hwnd, GWL_EXSTYLE))
        self._u32.SetWindowLongPtrW(hwnd, GWL_EXSTYLE, cur_style | WS_EX_NOACTIVATE)
        self._u32.SetWindowPos(
            hwnd,
            None,
            0,
            0,
            0,
            0,
            SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED,
        )
        self._repaint_cached_state(hwnd)
        prev_fg = self._prev_foreground_hwnd.pop(hwnd, 0)
        if restore_foreground and prev_fg and prev_fg != hwnd:
            is_win = getattr(self._u32, "IsWindow", None)
            if not callable(is_win) or bool(is_win(prev_fg)):
                self._u32.SetForegroundWindow(prev_fg)

    def _cycle_focused_chip(self, hwnd: int, step: int) -> str | None:
        chip_ids = self._ordered_chip_ids(hwnd)
        if not chip_ids:
            return None
        cur_id = self._focused_chip_id.get(hwnd)
        cur_idx = chip_ids.index(cur_id) if cur_id in chip_ids else 0
        next_id = chip_ids[(cur_idx + step) % len(chip_ids)]
        self._focused_chip_id[hwnd] = next_id
        self._repaint_cached_state(hwnd)
        if self._pill_uia is not None:
            with contextlib.suppress(Exception):
                self._pill_uia.set_focused_chip(hwnd, next_id)
        return next_id

    def _invoke_focused_chip(self, hwnd: int) -> bool:
        chip_id = self._focused_chip_id.get(hwnd)
        if not chip_id:
            return False
        if chip_id == "type":
            self._exit_chip_keyboard_nav(hwnd, restore_foreground=False)
            self._dispatch_action(self._on_click)
            return True
        dispatch_map: dict[str, Callable[[], None] | None] = {
            "focus": self._on_focus_toggle,
            "undo": self._on_undo,
            "voice": self._on_skydive,
            "circle": self._on_circle,
            "mode": self._on_mode_cycle,
            "private": self._on_private_toggle,
            "stop": self._on_stop,
        }
        cb = dispatch_map.get(chip_id)
        if cb is None:
            return False
        self._dispatch_action(cb)
        return True

    def _trigger_undo_if_hit(self, hwnd: int, x: int, y: int) -> bool:
        if self.hit_test_undo(hwnd, x, y):
            self._dispatch_action(self._on_undo)
            return True
        return False

    def _trigger_focus_if_hit(self, hwnd: int, x: int, y: int) -> bool:
        if self.hit_test_focus(hwnd, x, y):
            self._dispatch_action(self._on_focus_toggle)
            return True
        return False

    def _trigger_mode_if_hit(self, hwnd: int, x: int, y: int) -> bool:
        if self.hit_test_mode(hwnd, x, y):
            self._dispatch_action(self._on_mode_cycle)
            return True
        return False

    def _trigger_private_if_hit(self, hwnd: int, x: int, y: int) -> bool:
        if self.hit_test_private(hwnd, x, y):
            self._dispatch_action(self._on_private_toggle)
            return True
        return False

    def _trigger_stop_if_hit(self, hwnd: int, x: int, y: int) -> bool:
        if self.hit_test_stop(hwnd, x, y):
            self._dispatch_action(self._on_stop)
            return True
        return False

    def _trigger_circle_if_hit(self, hwnd: int, x: int, y: int) -> bool:
        if self.hit_test_circle(hwnd, x, y):
            self._dispatch_action(self._on_circle)
            return True
        return False

    def _trigger_skydive_if_hit(self, hwnd: int, x: int, y: int) -> bool:
        if self.hit_test_skydive(hwnd, x, y):
            self._dispatch_action(self._on_skydive)
            return True
        return False

    def _bind_types(self) -> None:
        u32, g32, k32 = self._u32, self._g32, self._k32
        k32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        k32.GetModuleHandleW.restype = wintypes.HMODULE
        k32.GetCurrentThreadId.argtypes = []
        k32.GetCurrentThreadId.restype = wintypes.DWORD
        if hasattr(k32, "GetLastError"):
            k32.GetLastError.argtypes = []
            k32.GetLastError.restype = wintypes.DWORD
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
        u32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        u32.ShowWindow.restype = wintypes.BOOL
        u32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
        u32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
        u32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
        u32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
        u32.SetWindowPos.argtypes = [
            wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
            ctypes.c_int, ctypes.c_int, wintypes.UINT,
        ]
        u32.SetWindowPos.restype = wintypes.BOOL
        u32.GetForegroundWindow.argtypes = []
        u32.GetForegroundWindow.restype = wintypes.HWND
        u32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        u32.GetWindowThreadProcessId.restype = wintypes.DWORD
        u32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
        u32.AttachThreadInput.restype = wintypes.BOOL
        if hasattr(u32, "BringWindowToTop"):
            u32.BringWindowToTop.argtypes = [wintypes.HWND]
            u32.BringWindowToTop.restype = wintypes.BOOL
        if hasattr(u32, "SendInput"):
            u32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(_PillInput), ctypes.c_int]
            u32.SendInput.restype = wintypes.UINT
        if hasattr(u32, "SetWindowDisplayAffinity"):
            u32.SetWindowDisplayAffinity.argtypes = [wintypes.HWND, wintypes.DWORD]
            u32.SetWindowDisplayAffinity.restype = wintypes.BOOL
        if hasattr(u32, "GetCursorPos"):
            u32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
            u32.GetCursorPos.restype = wintypes.BOOL
        if hasattr(u32, "GetWindowRect"):
            u32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
            u32.GetWindowRect.restype = wintypes.BOOL
        if hasattr(u32, "SetCapture"):
            u32.SetCapture.argtypes = [wintypes.HWND]
            u32.SetCapture.restype = wintypes.HWND
        if hasattr(u32, "ReleaseCapture"):
            u32.ReleaseCapture.argtypes = []
            u32.ReleaseCapture.restype = wintypes.BOOL
        if hasattr(u32, "SetLayeredWindowAttributes"):
            u32.SetLayeredWindowAttributes.argtypes = [
                wintypes.HWND,
                wintypes.DWORD,
                wintypes.BYTE,
                wintypes.DWORD,
            ]
            u32.SetLayeredWindowAttributes.restype = wintypes.BOOL
        if hasattr(u32, "BeginPaint"):
            u32.BeginPaint.argtypes = [wintypes.HWND, ctypes.POINTER(_PAINTSTRUCT)]
            u32.BeginPaint.restype = wintypes.HDC
        if hasattr(u32, "EndPaint"):
            u32.EndPaint.argtypes = [wintypes.HWND, ctypes.POINTER(_PAINTSTRUCT)]
            u32.EndPaint.restype = wintypes.BOOL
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
        if hasattr(u32, "LoadCursorW"):
            u32.LoadCursorW.argtypes = [wintypes.HMODULE, ctypes.c_void_p]
            u32.LoadCursorW.restype = wintypes.HANDLE
        if hasattr(u32, "SetCursor"):
            u32.SetCursor.argtypes = [wintypes.HANDLE]
            u32.SetCursor.restype = wintypes.HANDLE
        if hasattr(u32, "FillRect"):
            u32.FillRect.argtypes = [wintypes.HDC, ctypes.POINTER(wintypes.RECT), wintypes.HBRUSH]
            u32.FillRect.restype = ctypes.c_int
        if hasattr(g32, "CreateSolidBrush"):
            g32.CreateSolidBrush.argtypes = [wintypes.DWORD]
            g32.CreateSolidBrush.restype = wintypes.HBRUSH
        if hasattr(u32, "GetClientRect"):
            u32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
            u32.GetClientRect.restype = wintypes.BOOL
        u32.SetForegroundWindow.argtypes = [wintypes.HWND]
        u32.SetForegroundWindow.restype = wintypes.BOOL
        u32.SetFocus.argtypes = [wintypes.HWND]
        u32.SetFocus.restype = wintypes.HWND
        u32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        u32.GetWindowTextLengthW.restype = ctypes.c_int
        u32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        u32.GetWindowTextW.restype = ctypes.c_int
        u32.SetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPCWSTR]
        u32.SetWindowTextW.restype = wintypes.BOOL
        u32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
        u32.RegisterHotKey.restype = wintypes.BOOL
        u32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
        u32.UnregisterHotKey.restype = wintypes.BOOL
        if hasattr(u32, "GetKeyState"):
            u32.GetKeyState.argtypes = [ctypes.c_int]
            u32.GetKeyState.restype = ctypes.c_short
        if hasattr(u32, "IsWindow"):
            u32.IsWindow.argtypes = [wintypes.HWND]
            u32.IsWindow.restype = wintypes.BOOL
        u32.GetMessageW.argtypes = [
            ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT
        ]
        u32.GetMessageW.restype = ctypes.c_int
        u32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
        u32.TranslateMessage.restype = wintypes.BOOL
        u32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
        u32.DispatchMessageW.restype = ctypes.c_ssize_t
        u32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        u32.PostMessageW.restype = wintypes.BOOL
        u32.PostQuitMessage.argtypes = [ctypes.c_int]
        u32.PostQuitMessage.restype = None
        u32.DestroyWindow.argtypes = [wintypes.HWND]
        u32.DestroyWindow.restype = wintypes.BOOL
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
        if hasattr(g32, "CreateRoundRectRgn"):
            g32.CreateRoundRectRgn.argtypes = [
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
            ]
            g32.CreateRoundRectRgn.restype = wintypes.HRGN
        if hasattr(u32, "SetWindowRgn"):
            u32.SetWindowRgn.argtypes = [wintypes.HWND, wintypes.HRGN, wintypes.BOOL]
            u32.SetWindowRgn.restype = ctypes.c_int

    @property
    def idle_redraw_hz(self) -> int:
        """Idle/offline redraw cadence (strictly 0 Hz for Broadwell-U GPU/CPU headroom)."""
        return self._idle_redraw_hz

    def _begin_non_modal_drag(self, hwnd: int) -> None:
        get_cursor = getattr(self._u32, "GetCursorPos", None)
        get_rect = getattr(self._u32, "GetWindowRect", None)
        if not callable(get_cursor) or not callable(get_rect):
            return
        pt = wintypes.POINT()
        rc = wintypes.RECT()
        if not bool(get_cursor(ctypes.byref(pt))) or not bool(get_rect(hwnd, ctypes.byref(rc))):
            return
        self._drag_origin[hwnd] = (int(pt.x), int(pt.y), int(rc.left), int(rc.top), False)
        set_capture = getattr(self._u32, "SetCapture", None)
        if callable(set_capture):
            set_capture(hwnd)

    def _update_non_modal_drag(self, hwnd: int) -> None:
        drag = self._drag_origin.get(hwnd)
        if drag is None:
            return
        get_cursor = getattr(self._u32, "GetCursorPos", None)
        if not callable(get_cursor):
            return
        pt = wintypes.POINT()
        if not bool(get_cursor(ctypes.byref(pt))):
            return
        start_cx, start_cy, start_wx, start_wy, moved = drag
        dx = int(pt.x) - start_cx
        dy = int(pt.y) - start_cy
        if dx != 0 or dy != 0:
            moved = moved or abs(dx) >= _DRAG_THRESHOLD_PX or abs(dy) >= _DRAG_THRESHOLD_PX
            self._drag_origin[hwnd] = (start_cx, start_cy, start_wx, start_wy, moved)
            self._u32.SetWindowPos(
                hwnd,
                None,
                start_wx + dx,
                start_wy + dy,
                0,
                0,
                SWP_NOSIZE | SWP_NOACTIVATE | SWP_NOZORDER,
            )

    def _end_non_modal_drag(self, hwnd: int) -> bool:
        drag = self._drag_origin.pop(hwnd, None)
        if drag is None:
            return False
        release_capture = getattr(self._u32, "ReleaseCapture", None)
        if callable(release_capture):
            release_capture()
        if drag[4]:
            self._save_position(hwnd)
        return drag[4]

    def create_pill_window(
        self,
        ex_style: int,
        width: int,
        height: int,
        on_submit: Callable[[str], None],
        on_click: Callable[[], None],
        on_escape: Callable[[], None],
        on_hotkey: Callable[[], None],
        hotkey: str,
    ) -> int:
        self._width = width
        self._height = height
        self._on_submit = on_submit
        self._on_click = on_click
        self._on_escape = on_escape
        self._on_hotkey = on_hotkey
        self._noactivate = bool(ex_style & WS_EX_NOACTIVATE)
        self._ui_thread_ident = threading.get_ident()

        hinst = self._k32.GetModuleHandleW(None)
        cls_name = f"{self._CLASS_NAME}_{self._ui_thread_ident}"

        def _wndproc(hwnd: int, msg: int, wparam: int, lparam: int) -> int:
            if msg == WM_GETOBJECT and ctypes.c_int32(lparam).value == UIA_ROOT_OBJECT_ID:
                pill_uia = self._pill_uia
                if pill_uia is not None:
                    with contextlib.suppress(Exception):
                        uia_res = pill_uia.handle_wm_getobject(hwnd, wparam, lparam)
                        if uia_res is not None:
                            return int(uia_res)
            if msg == WM_NCHITTEST:
                return _HTCLIENT
            if msg == WM_SETCURSOR:
                set_cur = getattr(self._u32, "SetCursor", None)
                if (lparam & 0xFFFF) == _HTCLIENT and self._arrow_cursor and callable(set_cur):
                    set_cur(self._arrow_cursor)
                    return 1
            if msg == WM_MOUSEACTIVATE and self._noactivate:
                return MA_NOACTIVATE
            if msg == WM_LBUTTONDOWN:
                lx = ctypes.c_short(lparam & 0xFFFF).value
                ly = ctypes.c_short((lparam >> 16) & 0xFFFF).value
                if not self._is_on_action_chip(hwnd, lx, ly):
                    self._begin_non_modal_drag(hwnd)
                return 0
            if msg == WM_MOUSEMOVE:
                self._update_non_modal_drag(hwnd)
                return 0
            if msg == WM_LBUTTONUP:
                was_drag = self._end_non_modal_drag(hwnd)
                if not was_drag:
                    lx = ctypes.c_short(lparam & 0xFFFF).value
                    ly = ctypes.c_short((lparam >> 16) & 0xFFFF).value
                    if self._trigger_stop_if_hit(hwnd, lx, ly):
                        return 0
                    if self._trigger_mode_if_hit(hwnd, lx, ly):
                        return 0
                    if self._trigger_private_if_hit(hwnd, lx, ly):
                        return 0
                    if self._trigger_skydive_if_hit(hwnd, lx, ly):
                        return 0
                    if self._trigger_circle_if_hit(hwnd, lx, ly):
                        return 0
                    if self._trigger_undo_if_hit(hwnd, lx, ly):
                        return 0
                    if self._trigger_focus_if_hit(hwnd, lx, ly):
                        return 0
                    self._dispatch_action(self._on_click)
                return 0
            if msg == WM_CAPTURECHANGED:
                self._end_non_modal_drag(hwnd)
                return 0
            if msg == WM_COMMAND:
                cmd_id = wparam & 0xFFFF
                if cmd_id == CMD_PILL_STOP and self._on_stop is not None:
                    self._dispatch_action(self._on_stop)
                    return 0
                if cmd_id == CMD_PILL_CIRCLE and self._on_circle is not None:
                    self._dispatch_action(self._on_circle)
                    return 0
                if cmd_id == CMD_PILL_SKYDIVE and self._on_skydive is not None:
                    self._dispatch_action(self._on_skydive)
                    return 0
                if cmd_id == CMD_PILL_MODE and self._on_mode_cycle is not None:
                    self._dispatch_action(self._on_mode_cycle)
                    return 0
                if cmd_id == CMD_PILL_PRIVATE and self._on_private_toggle is not None:
                    self._dispatch_action(self._on_private_toggle)
                    return 0
                if cmd_id == CMD_PILL_UNDO and self._on_undo is not None:
                    self._dispatch_action(self._on_undo)
                    return 0
                if cmd_id == CMD_PILL_FOCUS and self._on_focus_toggle is not None:
                    self._dispatch_action(self._on_focus_toggle)
                    return 0
                if cmd_id == CMD_PILL_TYPE and self._on_click is not None:
                    self._dispatch_action(self._on_click)
                    return 0
            if msg == WM_HOTKEY and wparam == self._HOTKEY_ID and self._on_hotkey is not None:
                self._dispatch_action(self._on_hotkey)
                return 0
            if (
                msg == WM_HOTKEY
                and wparam == self._CIRCLE_HOTKEY_ID
                and self._on_circle is not None
            ):
                self._dispatch_action(self._on_circle)
                return 0
            if (
                msg == WM_HOTKEY
                and wparam == self._SKYDIVE_HOTKEY_ID
                and self._on_skydive is not None
            ):
                self._dispatch_action(self._on_skydive)
                return 0
            if (
                msg == WM_HOTKEY
                and wparam == self._UNDO_HOTKEY_ID
                and self._on_undo is not None
            ):
                self._dispatch_action(self._on_undo)
                return 0
            if msg == WM_HOTKEY and wparam == self._FOCUS_HOTKEY_ID:
                if hwnd in self._kbd_nav_active:
                    self._exit_chip_keyboard_nav(hwnd, restore_foreground=True)
                else:
                    self._enter_chip_keyboard_nav(hwnd, chip_index=0)
                return 0
            if msg == WM_APP_PILL_FOCUS_CHIP:
                if wparam:
                    self._enter_chip_keyboard_nav(hwnd, chip_index=int(lparam))
                else:
                    self._exit_chip_keyboard_nav(hwnd, restore_foreground=True)
                return 0
            if msg == WM_KEYDOWN and hwnd in self._kbd_nav_active:
                vk = int(wparam)
                if vk == VK_TAB:
                    get_key = getattr(self._u32, "GetKeyState", None)
                    shift_down = bool(callable(get_key) and (int(get_key(VK_SHIFT)) & 0x8000))
                    self._cycle_focused_chip(hwnd, -1 if shift_down else 1)
                    return 0
                if vk == VK_RIGHT:
                    self._cycle_focused_chip(hwnd, 1)
                    return 0
                if vk == VK_LEFT:
                    self._cycle_focused_chip(hwnd, -1)
                    return 0
                if vk in (VK_RETURN, VK_SPACE):
                    self._invoke_focused_chip(hwnd)
                    return 0
                if vk == VK_ESCAPE:
                    self._exit_chip_keyboard_nav(hwnd, restore_foreground=True)
                    return 0
            if msg == WM_KILLFOCUS and hwnd in self._kbd_nav_active:
                if int(wparam or 0) != self._edit_hwnds.get(hwnd, -1):
                    self._exit_chip_keyboard_nav(hwnd, restore_foreground=False)
                return 0
            if msg == WM_PAINT:
                self._paint_cached_surface(hwnd)
                return 0
            if msg == WM_DPICHANGED:
                self._render_pill_ui(hwnd, PresenceState.IDLE, "DPI", False, 1.0)
                return 0
            if msg == WM_APP_PILL_RENDER:
                with self._lock:
                    params = self._pending_render.pop(hwnd, None)
                if params is not None:
                    self._render_pill_ui(hwnd, *params)
                return 0
            if msg == WM_APP_PILL_NOACTIVATE:
                try:
                    self._set_noactivate_ui(hwnd, bool(lparam))
                finally:
                    if not lparam:
                        self._focus_sync_event.set()
                return 0
            if msg == WM_APP_PILL_CLEAR_EDIT:
                self._clear_edit_text_ui(hwnd)
                return 0
            if msg == WM_CLOSE:
                if self._pill_uia is not None:
                    with contextlib.suppress(Exception):
                        self._pill_uia.unregister_pill(hwnd)
                self._u32.DestroyWindow(hwnd)
                return 0
            if msg == WM_DESTROY:
                self._cleanup_pill_handle(hwnd)
                self._u32.PostQuitMessage(0)
                return 0
            return int(self._u32.DefWindowProcW(hwnd, msg, wparam, lparam))

        load_cur = getattr(self._u32, "LoadCursorW", None)
        self._arrow_cursor = (
            int(load_cur(None, ctypes.c_void_p(_IDC_ARROW)) or 0) if callable(load_cur) else 0
        )
        self._wndproc_ref = _WNDPROC_TYPE(_wndproc)
        wc = _WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(_WNDCLASSEXW)
        wc.lpfnWndProc = self._wndproc_ref
        wc.hInstance = hinst
        wc.hCursor = self._arrow_cursor
        wc.lpszClassName = cls_name
        self._u32.RegisterClassExW(ctypes.byref(wc))

        screen_w = int(self._u32.GetSystemMetrics(0) or 1920)
        x, y = self._load_saved_position(screen_w, width)
        hwnd = int(
            self._u32.CreateWindowExW(
                ex_style, cls_name, "Sushi Pill", WS_POPUP | WS_VISIBLE,
                x, y, width, height, None, None, hinst, None,
            )
            or 0
        )
        if not hwnd:
            self._u32.UnregisterClassW(cls_name, hinst)
            raise RuntimeError("CreateWindowExW failed for PresencePill.")
        self._classes[hwnd] = cls_name
        if self._uses_lwa_bitblt():
            self._u32.SetLayeredWindowAttributes(hwnd, 0, 255, LWA_ALPHA)
        self._u32.ShowWindow(hwnd, SW_SHOWNOACTIVATE)
        pal = self._theme_state.palette
        apply_dwm_acrylic_composition(
            self._u32,
            hwnd,
            gradient_abgr=pal.acrylic_abgr,
            reduce_transparency=self._theme_state.reduce_transparency,
        )
        self._wda_affinity[hwnd] = apply_window_capture_exclusion(
            self._u32, hwnd, k32=self._k32
        )
        if self._pill_uia is not None:
            with contextlib.suppress(Exception):
                self._pill_uia.register_pill(hwnd, "Sushi Pill")

        edit_hwnd = int(
            self._u32.CreateWindowExW(
                0, "EDIT", "", WS_CHILD | ES_AUTOHSCROLL,
                38, 10, max(60, width - 52), 24, hwnd, None, hinst, None,
            )
            or 0
        )
        if edit_hwnd:
            self._edit_hwnds[hwnd] = edit_hwnd
            self._u32.ShowWindow(edit_hwnd, SW_HIDE)

        mods, vk = _parse_hotkey(hotkey)
        self._u32.RegisterHotKey(hwnd, self._HOTKEY_ID, mods, vk)
        if self._on_circle is not None and self._circle_hotkey.strip():
            c_mods, c_vk = _parse_hotkey(self._circle_hotkey)
            self._u32.RegisterHotKey(hwnd, self._CIRCLE_HOTKEY_ID, c_mods, c_vk)
        if self._on_skydive is not None and self._skydive_hotkey.strip():
            s_mods, s_vk = _parse_hotkey(self._skydive_hotkey)
            self._u32.RegisterHotKey(hwnd, self._SKYDIVE_HOTKEY_ID, s_mods, s_vk)
        if self._on_undo is not None and self._undo_hotkey.strip():
            u_mods, u_vk = _parse_hotkey(self._undo_hotkey)
            self._u32.RegisterHotKey(hwnd, self._UNDO_HOTKEY_ID, u_mods, u_vk)
        if self._focus_hotkey.strip():
            f_mods, f_vk = _parse_hotkey(self._focus_hotkey)
            self._u32.RegisterHotKey(hwnd, self._FOCUS_HOTKEY_ID, f_mods, f_vk)
        return hwnd

    def _uses_lwa_bitblt(self) -> bool:
        return hasattr(self._u32, "SetLayeredWindowAttributes") and hasattr(self._g32, "BitBlt")

    def _blit_premul_to_dc(self, hdc_dst: Any, w: int, h: int, premul: bytes) -> None:
        bmi = _BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = w
        bmi.bmiHeader.biHeight = -h
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32

        hdc_mem = self._g32.CreateCompatibleDC(hdc_dst)
        bits = ctypes.c_void_p()
        hbmp = self._g32.CreateDIBSection(
            hdc_mem, ctypes.byref(bmi), 0, ctypes.byref(bits), None, 0
        )
        old_obj = None
        try:
            if hbmp and bits.value:
                ctypes.memmove(bits.value, premul, len(premul))
                old_obj = self._g32.SelectObject(hdc_mem, hbmp)
                self._g32.BitBlt(hdc_dst, 0, 0, w, h, hdc_mem, 0, 0, SRCCOPY)
        finally:
            if old_obj:
                self._g32.SelectObject(hdc_mem, old_obj)
            if hbmp:
                self._g32.DeleteObject(hbmp)
            self._g32.DeleteDC(hdc_mem)

    def _paint_cached_surface(self, hwnd: int) -> None:
        surf = self._last_surface.get(hwnd)
        begin_fn = getattr(self._u32, "BeginPaint", None)
        end_fn = getattr(self._u32, "EndPaint", None)
        if not callable(begin_fn) or not callable(end_fn):
            return
        ps = _PAINTSTRUCT()
        hdc = begin_fn(hwnd, ctypes.byref(ps))
        if not hdc:
            return
        try:
            if surf is not None and hasattr(self._g32, "BitBlt"):
                w, h, premul = surf
                self._blit_premul_to_dc(hdc, w, h, premul)
            else:
                fill_fn = getattr(self._u32, "FillRect", None)
                brush_fn = getattr(self._g32, "CreateSolidBrush", None)
                del_fn = getattr(self._g32, "DeleteObject", None)
                get_rc = getattr(self._u32, "GetClientRect", None)
                if callable(fill_fn) and callable(brush_fn):
                    rc = wintypes.RECT(0, 0, self._width, self._height)
                    if callable(get_rc):
                        get_rc(hwnd, ctypes.byref(rc))
                    br = brush_fn(_PILL_BG_COLORREF)
                    if br:
                        fill_fn(hdc, ctypes.byref(rc), br)
                        if callable(del_fn):
                            del_fn(br)
        finally:
            end_fn(hwnd, ctypes.byref(ps))

    def render_pill(
        self,
        hwnd: int,
        state: PresenceState,
        label: str,
        input_visible: bool,
        dpi_scale: float,
    ) -> None:
        if threading.get_ident() != self._ui_thread_ident:
            with self._lock:
                self._pending_render[hwnd] = (state, label, input_visible, dpi_scale)
            self._u32.PostMessageW(hwnd, WM_APP_PILL_RENDER, 0, 0)
            return
        self._render_pill_ui(hwnd, state, label, input_visible, dpi_scale)

    def _apply_round_rect_region(self, hwnd: int, w: int, h: int, radius: int) -> None:
        create_rgn = getattr(self._g32, "CreateRoundRectRgn", None)
        set_rgn = getattr(self._u32, "SetWindowRgn", None)
        if not callable(create_rgn) or not callable(set_rgn):
            return
        diam = max(2, int(radius) * 2)
        hrgn = create_rgn(0, 0, w + 1, h + 1, diam, diam)
        if not hrgn:
            return
        if not bool(set_rgn(hwnd, hrgn, True)):
            self._g32.DeleteObject(hrgn)

    def _render_pill_ui(
        self,
        hwnd: int,
        state: PresenceState,
        label: str,
        input_visible: bool,
        dpi_scale: float,
    ) -> None:
        from PIL import Image, ImageDraw

        self._last_render_params[hwnd] = (state, label, input_visible, dpi_scale)
        pal: NativeThemePalette = self._theme_state.palette
        reduce_tx = self._theme_state.reduce_transparency
        bg_rgba = pal.effective_bg_rgba(reduce_transparency=reduce_tx)
        rim_rgba = pal.rim_rgba
        accent_rgba = pal.accent_rgba
        ink_rgba = pal.ink_rgba
        muted_rgba = pal.muted_ink_rgba
        chip_fill_rgba = (
            (pal.scrim_rgba[0], pal.scrim_rgba[1], pal.scrim_rgba[2], 230)
            if reduce_tx
            else pal.scrim_rgba
        )
        is_light = pal.appearance == "light"
        stop_bg = (254, 226, 226, 232) if is_light else (72, 22, 24, 212)
        stop_rim = pal.danger_rgba
        priv_glow = pal.good_rgba

        w_base = max(120, int(round(self._width * dpi_scale)))
        h_base = max(24, int(round(self._height * dpi_scale)))
        active_stage = (not input_visible) and state in (
            PresenceState.THINKING,
            PresenceState.LISTENING,
            PresenceState.SPEAKING,
            PresenceState.APPROVAL_NEEDED,
        )
        cleaned_raw = _BRACKET_TAG_RE.sub("", str(label or "")).strip()
        txt = (cleaned_raw or state.value.replace("_", " ").title())[:36]
        has_circle = self._on_circle is not None
        has_skydive = self._on_skydive is not None
        has_mode = self._on_mode_cycle is not None
        has_priv = self._on_private_toggle is not None
        has_undo = self._on_undo is not None
        has_focus = self._on_focus_toggle is not None
        has_ask = bool(has_mode or has_priv or has_skydive or has_circle)
        mode_lbl = _MODE_CHIP_LABELS.get(self._execution_mode, "Background")
        pad_est = max(4, int(round((6 if active_stage else 5) * dpi_scale)))
        mode_chip_w = (
            (max(64, int(round((len(mode_lbl) * 6.8 + 22) * dpi_scale))) + pad_est)
            if has_mode
            else 0
        )
        has_stop = active_stage or (
            self._on_stop is not None
            and (
                has_mode
                or has_priv
                or self._execution_mode != "background"
                or self._private_mode
            )
        )
        stop_w_est = (
            (max(46, int(round(50 * dpi_scale))) + pad_est)
            if has_stop and not active_stage
            else 0
        )
        extra_controls_w = (
            stop_w_est
            + mode_chip_w
            + ((max(56, int(round(60 * dpi_scale))) + pad_est) if has_priv else 0)
            + ((max(46, int(round(48 * dpi_scale))) + pad_est) if has_undo else 0)
            + ((max(48, int(round(50 * dpi_scale))) + pad_est) if has_focus else 0)
            + ((max(42, int(round(44 * dpi_scale))) + pad_est) if has_ask else 0)
        )
        has_any_controls = bool(
            has_circle or has_skydive or has_mode or has_priv or has_undo or has_focus
        )
        if input_visible:
            w = max(w_base, int(round(320 * dpi_scale)))
            h = max(h_base, int(round(42 * dpi_scale)))
        elif active_stage:
            extra_circle = (max(52, int(round(54 * dpi_scale))) + pad_est) if has_circle else 0
            extra_sky = (max(48, int(round(52 * dpi_scale))) + pad_est) if has_skydive else 0
            est_w = (
                int(round((120 + len(txt) * 7) * dpi_scale))
                + extra_circle
                + extra_sky
                + extra_controls_w
            )
            w = max(
                w_base,
                min(int(round(660 * dpi_scale)), max(int(round(340 * dpi_scale)), est_w)),
            )
            h = max(h_base, int(round(38 * dpi_scale)))
        else:
            extra_chips = (
                ((max(52, int(round(54 * dpi_scale))) + pad_est) if has_circle else 0)
                + ((max(48, int(round(52 * dpi_scale))) + pad_est) if has_skydive else 0)
                + extra_controls_w
            )
            w = max(w_base, int(round((130 * dpi_scale + extra_chips) if extra_chips else w_base)))
            h = max(h_base, int(round(36 * dpi_scale))) if has_any_controls else h_base

        # 2x supersampled RGBA canvas with true Porter-Duff compositing layers
        ss = 2
        sw, sh = w * ss, h * ss
        img_hi = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
        base_draw = ImageDraw.Draw(img_hi)

        if state == PresenceState.IDLE:
            dot_rgb = pal.accent_rgba[:3]
        elif state in (PresenceState.APPROVAL_NEEDED,):
            dot_rgb = pal.danger_rgba[:3]
        else:
            dot_rgb = _STATE_DOT_RGB.get(state, pal.accent_rgba[:3])
        is_active = bool(input_visible or not self._noactivate or active_stage)
        border_rgba = accent_rgba if is_active else rim_rgba
        border_width = 2 if is_active else 1
        outer_r = min(sh // 2, int(round((h // 2) * ss)))

        base_draw.rounded_rectangle(
            (0, 0, sw - 1, sh - 1),
            radius=outer_r,
            fill=bg_rgba,
            outline=border_rgba,
            width=border_width * ss,
        )
        # Subtle directional upper glass sheen + 1px specular refraction rim
        sheen_alpha = 54 if is_light else 24
        sheen_img = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
        sheen_draw = ImageDraw.Draw(sheen_img)
        if not reduce_tx and sw > 24 and sh > 16:
            sheen_draw.rounded_rectangle(
                (3 * ss, 2 * ss, sw - 3 * ss, sh // 2),
                radius=max(4, outer_r - 3 * ss),
                fill=(255, 255, 255, sheen_alpha),
            )
        inner_pad = (border_width + 1) * ss
        if sw > inner_pad * 2 + 8 and sh > inner_pad * 2 + 8:
            sheen_draw.rounded_rectangle(
                (inner_pad, inner_pad, sw - 1 - inner_pad, sh - 1 - inner_pad),
                radius=max(2, outer_r - inner_pad),
                fill=None,
                outline=rim_rgba,
                width=1,
            )
        img_hi.alpha_composite(sheen_img)

        chips_img = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
        chips_draw = ImageDraw.Draw(chips_img)
        text_img = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
        draw = ImageDraw.Draw(text_img)

        dot_r = (5 if h <= 30 else 6) * ss
        dot_left = (11 if h <= 30 else 13) * ss
        if active_stage or input_visible:
            halo_r = dot_r + 3 * ss
            chips_draw.ellipse(
                (
                    dot_left - 3 * ss,
                    sh // 2 - halo_r,
                    dot_left - 3 * ss + halo_r * 2,
                    sh // 2 + halo_r,
                ),
                fill=pal.accent_soft_rgba,
            )
        draw.ellipse(
            (dot_left, sh // 2 - dot_r, dot_left + dot_r * 2, sh // 2 + dot_r),
            fill=(*dot_rgb, 255),
        )

        text_x = dot_left + dot_r * 2 + 8 * ss
        font_main = _load_pill_font(max(11, int(round(12 * dpi_scale))) * ss)
        font_chip = _load_pill_font(max(10, int(round(11 * dpi_scale))) * ss)

        def _draw_centered(
            box: tuple[int, int, int, int],
            lbl_text: str,
            font_obj: Any,
            fill_rgba: tuple[int, int, int, int],
        ) -> None:
            bx1, by1, bx2, by2 = box
            tbx0, tby0, tbx1, tby1 = draw.textbbox((0, 0), lbl_text, font=font_obj)
            cx = (bx1 + bx2) // 2 - (tbx1 - tbx0) // 2 - tbx0
            cy = (by1 + by2) // 2 - (tby1 - tby0) // 2 - tby0
            draw.text((cx, cy), lbl_text, fill=fill_rgba, font=font_obj)

        def _draw_chip(
            rect: tuple[int, int, int, int],
            lbl_text: str,
            fill_rgba: tuple[int, int, int, int],
            outline_rgba: tuple[int, int, int, int],
            text_rgba: tuple[int, int, int, int],
        ) -> None:
            x1, y1, x2, y2 = rect
            r_px = max(4 * ss, ((y2 - y1) * ss) // 2)
            box_hi = (x1 * ss, y1 * ss, x2 * ss, y2 * ss)
            chips_draw.rounded_rectangle(
                box_hi, radius=r_px, fill=fill_rgba, outline=outline_rgba, width=ss
            )
            _draw_centered(box_hi, lbl_text, font_chip, text_rgba)

        if input_visible:
            self._stop_rects.pop(hwnd, None)
            self._circle_rects.pop(hwnd, None)
            self._skydive_rects.pop(hwnd, None)
            self._mode_rects.pop(hwnd, None)
            self._private_rects.pop(hwnd, None)
            self._ask_rects.pop(hwnd, None)
            self._undo_rects.pop(hwnd, None)
            self._focus_rects.pop(hwnd, None)
        else:
            pad = max(4, int(round((6 if active_stage else 5) * dpi_scale)))
            right_edge = w

            if has_stop:
                stop_w = max(46, int(round(50 * dpi_scale)))
                sx1, sy1, sx2, sy2 = w - stop_w - pad, pad, w - pad, h - pad
                self._stop_rects[hwnd] = (sx1, sy1, sx2, sy2)
                right_edge = sx1
            else:
                self._stop_rects.pop(hwnd, None)

            if has_priv:
                pw = max(56, int(round(60 * dpi_scale)))
                px1, py1, px2, py2 = right_edge - pw - pad, pad, right_edge - pad, h - pad
                self._private_rects[hwnd] = (px1, py1, px2, py2)
                right_edge = px1
            else:
                self._private_rects.pop(hwnd, None)

            if has_mode:
                mode_lbl = _MODE_CHIP_LABELS.get(self._execution_mode, "Background")
                mw = max(64, int(round((len(mode_lbl) * 6.8 + 22) * dpi_scale)))
                mx1, my1, mx2, my2 = right_edge - mw - pad, pad, right_edge - pad, h - pad
                self._mode_rects[hwnd] = (mx1, my1, mx2, my2)
                right_edge = mx1
            else:
                self._mode_rects.pop(hwnd, None)

            if has_circle:
                cw = max(52, int(round(54 * dpi_scale)))
                cx1, cy1, cx2, cy2 = right_edge - cw - pad, pad, right_edge - pad, h - pad
                self._circle_rects[hwnd] = (cx1, cy1, cx2, cy2)
                right_edge = cx1
            else:
                self._circle_rects.pop(hwnd, None)

            if has_skydive:
                sw_chip = max(48, int(round(52 * dpi_scale)))
                kx1, ky1, kx2, ky2 = right_edge - sw_chip - pad, pad, right_edge - pad, h - pad
                self._skydive_rects[hwnd] = (kx1, ky1, kx2, ky2)
                right_edge = kx1
            else:
                self._skydive_rects.pop(hwnd, None)

            if has_ask:
                aw = max(42, int(round(44 * dpi_scale)))
                ax1, ay1, ax2, ay2 = right_edge - aw - pad, pad, right_edge - pad, h - pad
                self._ask_rects[hwnd] = (ax1, ay1, ax2, ay2)
                right_edge = ax1
            else:
                self._ask_rects.pop(hwnd, None)

            if has_undo:
                uw = max(46, int(round(48 * dpi_scale)))
                ux1, uy1, ux2, uy2 = right_edge - uw - pad, pad, right_edge - pad, h - pad
                self._undo_rects[hwnd] = (ux1, uy1, ux2, uy2)
                right_edge = ux1
            else:
                self._undo_rects.pop(hwnd, None)

            if has_focus:
                fw = max(48, int(round(50 * dpi_scale)))
                fx1, fy1, fx2, fy2 = right_edge - fw - pad, pad, right_edge - pad, h - pad
                self._focus_rects[hwnd] = (fx1, fy1, fx2, fy2)
                right_edge = fx1
            else:
                self._focus_rects.pop(hwnd, None)

            max_chars = max(5, (right_edge - (text_x // ss) - 6) // 6)
            disp_main = txt[:max_chars]
            mb0, mby0, mb1, mby1 = draw.textbbox((0, 0), disp_main, font=font_main)
            main_y = sh // 2 - (mby1 - mby0) // 2 - mby0
            draw.text((text_x, main_y), disp_main, fill=ink_rgba, font=font_main)

            if has_focus:
                _draw_chip(
                    self._focus_rects[hwnd],
                    "Quiet" if self._focus_quiet else "Focus",
                    pal.accent_soft_rgba if self._focus_quiet else chip_fill_rgba,
                    accent_rgba if self._focus_quiet else rim_rgba,
                    accent_rgba if self._focus_quiet else muted_rgba,
                )

            if has_undo:
                _draw_chip(
                    self._undo_rects[hwnd], "Undo", chip_fill_rgba, rim_rgba, ink_rgba
                )

            if has_ask:
                _draw_chip(self._ask_rects[hwnd], "Type", chip_fill_rgba, rim_rgba, muted_rgba)

            if has_skydive:
                _draw_chip(
                    self._skydive_rects[hwnd], "Voice", chip_fill_rgba, accent_rgba, accent_rgba
                )

            if has_circle:
                _draw_chip(self._circle_rects[hwnd], "Circle", chip_fill_rgba, rim_rgba, ink_rgba)

            if has_mode:
                mode_lbl = _MODE_CHIP_LABELS.get(self._execution_mode, "Background")
                mode_active = self._execution_mode != "background"
                _draw_chip(
                    self._mode_rects[hwnd],
                    mode_lbl,
                    pal.accent_soft_rgba if mode_active else chip_fill_rgba,
                    accent_rgba if mode_active else rim_rgba,
                    ink_rgba if mode_active else muted_rgba,
                )

            if has_priv:
                _draw_chip(
                    self._private_rects[hwnd],
                    "Private",
                    pal.accent_soft_rgba if self._private_mode else chip_fill_rgba,
                    priv_glow if self._private_mode else rim_rgba,
                    priv_glow if self._private_mode else muted_rgba,
                )

            if has_stop:
                _draw_chip(self._stop_rects[hwnd], "Stop", stop_bg, stop_rim, stop_rim)

            focused_chip = self._focused_chip_id.get(hwnd)
            if focused_chip:
                focus_rect_map: dict[str, dict[int, tuple[int, int, int, int]]] = {
                    "focus": self._focus_rects,
                    "undo": self._undo_rects,
                    "type": self._ask_rects,
                    "voice": self._skydive_rects,
                    "circle": self._circle_rects,
                    "mode": self._mode_rects,
                    "private": self._private_rects,
                    "stop": self._stop_rects,
                }
                f_rect = focus_rect_map.get(focused_chip, {}).get(hwnd)
                if f_rect is not None:
                    fx1, fy1, fx2, fy2 = f_rect
                    fr_px = max(5 * ss, ((fy2 - fy1) * ss) // 2 + 2 * ss)
                    chips_draw.rounded_rectangle(
                        (
                            max(0, fx1 * ss - 2 * ss),
                            max(0, fy1 * ss - 2 * ss),
                            min(sw - 1, fx2 * ss + 2 * ss),
                            min(sh - 1, fy2 * ss + 2 * ss),
                        ),
                        radius=fr_px,
                        fill=None,
                        outline=ink_rgba,
                        width=2 * ss,
                    )

        img_hi.alpha_composite(chips_img)
        img_hi.alpha_composite(text_img)
        img = img_hi.resize((w, h), Image.Resampling.LANCZOS)
        if state in (PresenceState.IDLE, PresenceState.OFFLINE_ERROR):
            self._idle_redraw_hz = 0

        # Pre-multiply RGB by alpha and swizzle to BGRA
        premul = _premultiply_bgra(img)
        self._last_surface[hwnd] = (w, h, premul)

        if self._uses_lwa_bitblt():
            self._u32.SetWindowPos(
                hwnd,
                None,
                0,
                0,
                w,
                h,
                SWP_NOMOVE | SWP_NOACTIVATE | SWP_NOZORDER,
            )
            self._apply_round_rect_region(hwnd, w, h, h // 2)
            hdc_win = self._u32.GetDC(hwnd)
            try:
                if hdc_win:
                    self._blit_premul_to_dc(hdc_win, w, h, premul)
            finally:
                if hdc_win:
                    self._u32.ReleaseDC(hwnd, hdc_win)
        else:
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
                    sz = wintypes.SIZE(w, h)
                    src_pt = wintypes.POINT(0, 0)
                    blend = _BLENDFUNCTION(AC_SRC_OVER, 0, 255, AC_SRC_ALPHA)
                    self._u32.UpdateLayeredWindow(
                        hwnd, hdc_screen, None, ctypes.byref(sz), hdc_mem, ctypes.byref(src_pt),
                        0, ctypes.byref(blend), ULW_ALPHA,
                    )
            finally:
                if old_obj:
                    self._g32.SelectObject(hdc_mem, old_obj)
                if hbmp:
                    self._g32.DeleteObject(hbmp)
                self._g32.DeleteDC(hdc_mem)
                self._u32.ReleaseDC(None, hdc_screen)

        if self._wda_affinity.get(hwnd, 0) == 0 and hwnd not in self._wda_retried:
            self._wda_retried.add(hwnd)
            self._wda_affinity[hwnd] = apply_window_capture_exclusion(
                self._u32, hwnd, k32=self._k32
            )

        edit_hwnd = self._edit_hwnds.get(hwnd)
        if edit_hwnd:
            if input_visible:
                self._u32.SetWindowPos(
                    edit_hwnd,
                    None,
                    38,
                    8,
                    max(60, w - 52),
                    max(20, h - 16),
                    SWP_NOZORDER | SWP_NOACTIVATE,
                )
            self._u32.ShowWindow(edit_hwnd, SW_SHOW if input_visible else SW_HIDE)
        self._sync_uia_chips(hwnd, visible=True)

    def set_noactivate(self, hwnd: int, noactivate: bool) -> None:
        if threading.get_ident() != self._ui_thread_ident:
            if not noactivate:
                self._focus_sync_event.clear()
            self._u32.PostMessageW(hwnd, WM_APP_PILL_NOACTIVATE, 0, 1 if noactivate else 0)
            if not noactivate and self._pumping_loop:
                self._focus_sync_event.wait(timeout=0.5)
            return
        self._set_noactivate_ui(hwnd, noactivate)

    def _set_noactivate_ui(self, hwnd: int, noactivate: bool) -> None:
        self._noactivate = noactivate
        cur_style = int(self._u32.GetWindowLongPtrW(hwnd, GWL_EXSTYLE))
        new_style = (
            (cur_style | WS_EX_NOACTIVATE) if noactivate else (cur_style & ~WS_EX_NOACTIVATE)
        )
        self._u32.SetWindowLongPtrW(hwnd, GWL_EXSTYLE, new_style)
        if noactivate:
            self._u32.SetWindowPos(
                hwnd, None, 0, 0, 0, 0,
                SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED,
            )
            return

        edit_hwnd = self._edit_hwnds.get(hwnd) or hwnd
        if edit_hwnd != hwnd:
            self._u32.ShowWindow(edit_hwnd, SW_SHOW)
        self._u32.SetWindowPos(
            hwnd, wintypes.HWND(_HWND_TOPMOST), 0, 0, 0, 0,
            SWP_NOMOVE | SWP_NOSIZE | SWP_SHOWWINDOW | SWP_FRAMECHANGED,
        )
        self._u32.ShowWindow(hwnd, SW_SHOW)
        bring_fn = getattr(self._u32, "BringWindowToTop", None)
        if callable(bring_fn):
            bring_fn(hwnd)

        fg = self._u32.GetForegroundWindow()
        fg_tid = int(self._u32.GetWindowThreadProcessId(fg, None)) if fg else 0
        cur_tid = int(self._k32.GetCurrentThreadId())
        attached = False
        if fg_tid and cur_tid and fg_tid != cur_tid:
            attached = bool(self._u32.AttachThreadInput(cur_tid, fg_tid, True))
        try:
            fg_ok = bool(self._u32.SetForegroundWindow(hwnd))
            if not fg_ok:
                send_input_fn = getattr(self._u32, "SendInput", None)
                if callable(send_input_fn):
                    alt_rel = _PillInput(
                        type=_INPUT_KEYBOARD,
                        union=_PillInputUnion(
                            ki=_PillKeybdInput(
                                wVk=_VK_MENU,
                                wScan=0,
                                dwFlags=_KEYEVENTF_KEYUP,
                                time=0,
                                dwExtraInfo=0,
                            )
                        ),
                    )
                    send_input_fn(1, ctypes.byref(alt_rel), ctypes.sizeof(_PillInput))
                if callable(bring_fn):
                    bring_fn(hwnd)
                fg_ok = bool(self._u32.SetForegroundWindow(hwnd))
            if not fg_ok:
                logger.warning("pill.set_foreground_denied hwnd=%s", hwnd)
            self._u32.SetFocus(edit_hwnd)
        finally:
            if attached:
                self._u32.AttachThreadInput(cur_tid, fg_tid, False)

    def get_edit_text(self, hwnd: int) -> str:
        edit_hwnd = self._edit_hwnds.get(hwnd)
        if not edit_hwnd:
            return ""
        length = int(self._u32.GetWindowTextLengthW(edit_hwnd))
        if length <= 0:
            return ""
        buf = ctypes.create_unicode_buffer(length + 1)
        self._u32.GetWindowTextW(edit_hwnd, buf, length + 1)
        return buf.value

    def clear_edit_text(self, hwnd: int) -> None:
        if threading.get_ident() != self._ui_thread_ident:
            self._u32.PostMessageW(hwnd, WM_APP_PILL_CLEAR_EDIT, 0, 0)
            return
        self._clear_edit_text_ui(hwnd)

    def _clear_edit_text_ui(self, hwnd: int) -> None:
        edit_hwnd = self._edit_hwnds.get(hwnd)
        if edit_hwnd:
            self._u32.SetWindowTextW(edit_hwnd, "")

    def pump_until_closed(self, hwnd: int, stop_event: threading.Event) -> None:
        msg = wintypes.MSG()
        edit_hwnd = self._edit_hwnds.get(hwnd)
        self._pumping_loop = True
        try:
            while not stop_event.is_set():
                res = int(self._u32.GetMessageW(ctypes.byref(msg), None, 0, 0))
                if res <= 0:
                    break
                if msg.message == WM_KEYDOWN and msg.hwnd == edit_hwnd:
                    submit_cb = self._on_submit
                    if msg.wParam == VK_RETURN and submit_cb is not None:
                        txt_val = self.get_edit_text(hwnd)

                        def _submit_txt(
                            t_val: str = txt_val,
                            cb: Callable[[str], None] = submit_cb,
                        ) -> None:
                            cb(t_val)

                        self._dispatch_action(_submit_txt)
                        continue
                    if msg.wParam == VK_ESCAPE and self._on_escape is not None:
                        self._dispatch_action(self._on_escape)
                        continue
                self._u32.TranslateMessage(ctypes.byref(msg))
                self._u32.DispatchMessageW(ctypes.byref(msg))
        finally:
            self._pumping_loop = False
            self._focus_sync_event.set()

    def _cleanup_pill_handle(self, hwnd: int) -> None:
        if self._pill_uia is not None:
            with contextlib.suppress(Exception):
                self._pill_uia.unregister_pill(hwnd)
        self._focused_chip_id.pop(hwnd, None)
        self._kbd_nav_active.discard(hwnd)
        self._prev_foreground_hwnd.pop(hwnd, None)
        self._last_render_params.pop(hwnd, None)
        self._edit_hwnds.pop(hwnd, None)
        self._last_surface.pop(hwnd, None)
        self._stop_rects.pop(hwnd, None)
        self._circle_rects.pop(hwnd, None)
        self._skydive_rects.pop(hwnd, None)
        self._mode_rects.pop(hwnd, None)
        self._private_rects.pop(hwnd, None)
        self._ask_rects.pop(hwnd, None)
        self._undo_rects.pop(hwnd, None)
        self._focus_rects.pop(hwnd, None)
        self._drag_origin.pop(hwnd, None)
        self._wda_affinity.pop(hwnd, None)
        self._wda_retried.discard(hwnd)
        with self._lock:
            self._pending_render.pop(hwnd, None)
        cls_name = self._classes.pop(hwnd, None)
        if cls_name:
            with contextlib.suppress(Exception):
                self._u32.UnregisterHotKey(hwnd, self._HOTKEY_ID)
            with contextlib.suppress(Exception):
                self._u32.UnregisterHotKey(hwnd, self._CIRCLE_HOTKEY_ID)
            with contextlib.suppress(Exception):
                self._u32.UnregisterHotKey(hwnd, self._SKYDIVE_HOTKEY_ID)
            with contextlib.suppress(Exception):
                self._u32.UnregisterHotKey(hwnd, self._UNDO_HOTKEY_ID)
            with contextlib.suppress(Exception):
                self._u32.UnregisterHotKey(hwnd, self._FOCUS_HOTKEY_ID)
            with contextlib.suppress(Exception):
                self._u32.UnregisterClassW(cls_name, self._k32.GetModuleHandleW(None))

    def destroy_pill_window(self, hwnd: int) -> None:
        if threading.get_ident() != self._ui_thread_ident:
            if hwnd:
                with contextlib.suppress(Exception):
                    self._u32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
            return
        if hwnd and hwnd in self._classes:
            with contextlib.suppress(Exception):
                self._u32.UnregisterHotKey(hwnd, self._HOTKEY_ID)
            with contextlib.suppress(Exception):
                self._u32.UnregisterHotKey(hwnd, self._CIRCLE_HOTKEY_ID)
            with contextlib.suppress(Exception):
                self._u32.UnregisterHotKey(hwnd, self._SKYDIVE_HOTKEY_ID)
            with contextlib.suppress(Exception):
                self._u32.UnregisterHotKey(hwnd, self._UNDO_HOTKEY_ID)
            with contextlib.suppress(Exception):
                self._u32.UnregisterHotKey(hwnd, self._FOCUS_HOTKEY_ID)
            with contextlib.suppress(Exception):
                self._u32.DestroyWindow(hwnd)
        self._cleanup_pill_handle(hwnd)


class PresencePill:
    """Always-on-top Floating Status Pill preserving idle `WS_EX_NOACTIVATE` discipline."""

    def __init__(
        self,
        *,
        headless: bool = False,
        backend: PillBackendProtocol | None = None,
        hotkey: str = "ctrl+alt+s",
        circle_hotkey: str = "ctrl+alt+c",
        skydive_hotkey: str = "ctrl+alt+v",
        undo_hotkey: str = "ctrl+shift+z",
        focus_hotkey: str = "ctrl+alt+shift+p",
        width: int = 180,
        height: int = 28,
        on_submit: Callable[[str], None] | None = None,
        on_barge_in: Callable[[], None] | None = None,
        on_stop: Callable[[], None] | None = None,
        on_circle: Callable[[], None] | None = None,
        on_skydive: Callable[[], None] | None = None,
        on_mode_change: Callable[[str], None] | None = None,
        on_private_toggle: Callable[[bool], None] | None = None,
        on_undo: Callable[[], Any] | None = None,
        on_focus_toggle: Callable[[bool], None] | None = None,
        undo_journal: UndoJournal | None = None,
        focus_guard: FocusGuardProtocol | None = None,
        position_path: Path | None = None,
        initial_theme: UIThemeState | None = None,
    ) -> None:
        self._headless = headless or (not _IS_WIN and backend is None)
        self._backend: PillBackendProtocol = backend or (
            _HeadlessPillBackend() if self._headless else _Win32PillBackend()
        )
        pos_setter = getattr(self._backend, "set_position_path", None)
        if callable(pos_setter) and position_path is not None:
            pos_setter(Path(position_path))
        self._theme_state: UIThemeState = initial_theme or DEFAULT_UI_THEME
        theme_setter = getattr(self._backend, "set_theme_state", None)
        if callable(theme_setter):
            theme_setter(self._theme_state)
        self._hotkey = hotkey
        self._hold_to_talk_shortcut = "ctrl+space"
        self._circle_hotkey = circle_hotkey
        self._skydive_hotkey = skydive_hotkey
        self._undo_hotkey = undo_hotkey
        self._focus_hotkey = focus_hotkey
        self._width = width
        self._height = height
        self._on_submit_cb = on_submit
        self._on_barge_in = on_barge_in
        self._on_stop_cb = on_stop
        self._on_circle_cb = on_circle
        self._on_skydive_cb = on_skydive
        self._on_mode_change_cb = on_mode_change
        self._on_private_toggle_cb = on_private_toggle
        self._on_undo_cb = on_undo
        self._on_focus_toggle_cb = on_focus_toggle
        self._undo_journal = undo_journal
        self._focus_guard = focus_guard

        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._hwnd: int | None = None
        self._state = PresenceState.IDLE
        self._label = "Ready"
        self._mode_badge = ""
        self._skydive_badge = ""
        self._skydive_active = False
        self._execution_mode = "background"
        self._private_mode = False
        self._private_app_hwnd: int | None = None
        self._tts_muted = False
        self._input_visible = False
        self._submitted_event = threading.Event()
        self._submitted_text = ""

    def _ensure_started(self) -> int:
        with self._lock:
            if self._hwnd is not None and self._thread is not None and self._thread.is_alive():
                return self._hwnd
            self._stop_event.clear()
            ready_ev = threading.Event()
            err_box: list[BaseException] = []

            def _worker() -> None:
                hwnd = 0
                try:
                    set_stop_fn = getattr(self._backend, "set_on_stop", None)
                    if callable(set_stop_fn):
                        set_stop_fn(self._handle_stop)
                    set_circle_fn = getattr(self._backend, "set_on_circle", None)
                    if callable(set_circle_fn):
                        set_circle_fn(self._handle_circle, hotkey=self._circle_hotkey)
                    set_skydive_fn = getattr(self._backend, "set_on_skydive", None)
                    if callable(set_skydive_fn):
                        set_skydive_fn(self._handle_skydive, hotkey=self._skydive_hotkey)
                    set_mode_fn = getattr(self._backend, "set_on_mode_cycle", None)
                    if callable(set_mode_fn):
                        set_mode_fn(self.cycle_execution_mode)
                    set_priv_fn = getattr(self._backend, "set_on_private_toggle", None)
                    if callable(set_priv_fn):
                        set_priv_fn(self.toggle_private_mode)
                    set_undo_fn = getattr(self._backend, "set_on_undo", None)
                    if callable(set_undo_fn):
                        set_undo_fn(self._handle_undo_dispatch, hotkey=self._undo_hotkey)
                    set_focus_fn = getattr(self._backend, "set_on_focus_toggle", None)
                    if callable(set_focus_fn):
                        set_focus_fn(self._handle_focus_toggle_dispatch)
                    set_focus_hk_fn = getattr(self._backend, "set_focus_hotkey", None)
                    if callable(set_focus_hk_fn):
                        set_focus_hk_fn(self._focus_hotkey)
                    if self._focus_guard is not None:
                        set_fg_disp = getattr(self._backend, "set_focus_guard_display", None)
                        if callable(set_fg_disp):
                            set_fg_disp(self._focus_guard.is_quiet)
                    hwnd = self._backend.create_pill_window(
                        PILL_EX_STYLE_IDLE,
                        self._width,
                        self._height,
                        self._handle_submit,
                        self._handle_click,
                        self._handle_escape,
                        self._handle_hotkey,
                        self._hotkey,
                    )
                    with self._lock:
                        self._hwnd = hwnd
                    ready_ev.set()
                    self._backend.pump_until_closed(hwnd, self._stop_event)
                except BaseException as exc:
                    err_box.append(exc)
                    ready_ev.set()
                finally:
                    with self._lock:
                        cur = self._hwnd
                        self._hwnd = None
                    if cur:
                        with contextlib.suppress(Exception):
                            self._backend.destroy_pill_window(cur)

            self._thread = threading.Thread(target=_worker, name="sushi-presence-pill", daemon=True)
            self._thread.start()
        ready_ev.wait(timeout=2.0)
        if err_box:
            raise RuntimeError(f"Failed to start PresencePill: {err_box[0]}") from err_box[0]
        with self._lock:
            return self._hwnd or 0

    def _handle_submit(self, text: str) -> None:
        cleaned = text.strip()
        with self._lock:
            self._submitted_text = cleaned
            self._input_visible = False
            hwnd = self._hwnd
        self._submitted_event.set()
        if hwnd:
            self._backend.set_noactivate(hwnd, True)
            self._backend.render_pill(hwnd, self._state, self._label, False, 1.0)
        if cleaned and self._on_submit_cb is not None:
            self._on_submit_cb(cleaned)

    def set_hold_to_talk_shortcut(self, shortcut: str) -> str:
        """Update the hold-to-talk shortcut displayed/tracked by the floating pill."""
        clean = str(shortcut or "ctrl+space").strip().lower()[:32] or "ctrl+space"
        with self._lock:
            self._hold_to_talk_shortcut = clean
        return clean

    @property
    def hold_to_talk_shortcut(self) -> str:
        """Current configured hold-to-talk shortcut."""
        with self._lock:
            return self._hold_to_talk_shortcut

    @property
    def state(self) -> PresenceState:
        """Current pill presence state."""
        with self._lock:
            return self._state

    @property
    def is_running(self) -> bool:
        """True while pill UI thread is alive."""
        with self._lock:
            return self._thread is not None and self._thread.is_alive()

    def _handle_stop(self) -> None:
        if self._on_stop_cb is not None:
            self._on_stop_cb()
        elif self._on_barge_in is not None:
            self._on_barge_in()

    def trigger_stop(self) -> None:
        """Programmatically invoke the Pill emergency STOP callback."""
        self._handle_stop()

    @property
    def execution_mode(self) -> str:
        """Current Pill execution mode (`background`, `guide`, `dry_run`, `drive`)."""
        with self._lock:
            return self._execution_mode

    @property
    def private_mode(self) -> bool:
        """True while Single-App Private Mode lock is active on the Pill."""
        with self._lock:
            return self._private_mode

    @property
    def theme_state(self) -> dict[str, Any]:
        """Current Liquid Glass theme (`accent`, `appearance`, `reduce_transparency`) on Pill."""
        with self._lock:
            return self._theme_state.to_dict()

    def set_theme(
        self,
        accent: str = "teal",
        appearance: str = "dark",
        reduce_transparency: bool = False,
    ) -> None:
        """Apply Liquid Glass theme to Pill DWM backdrop & capsule palette immediately."""
        with self._lock:
            next_state = apply_ui_theme_patch(
                self._theme_state,
                accent=accent,
                appearance=appearance,
                reduce_transparency=bool(reduce_transparency),
                allow_aliases=True,
            )
            self._theme_state = next_state
        theme_setter = getattr(self._backend, "set_theme_state", None)
        if callable(theme_setter):
            theme_setter(next_state)
        self._refresh_pill_display()

    @property
    def focus_guard(self) -> FocusGuardProtocol:
        """Active FocusGuard instance for this pill."""
        if self._focus_guard is not None:
            return self._focus_guard
        from sushi.body.focus_guard import get_focus_guard

        return get_focus_guard()

    def _is_focus_suppressed(self, *, urgent: bool = False) -> bool:
        if urgent:
            return False
        guard = self.focus_guard
        return guard.should_suppress_overlays(urgent=urgent) or guard.should_suppress_popups(
            urgent=urgent
        )

    def focus_status(self) -> dict[str, Any]:
        """Return current FocusGuard quiet status, reason, override, and queued count."""
        snap = self.focus_guard.state
        return {
            "is_quiet": snap.is_quiet,
            "reason": str(snap.reason) if snap.reason is not None else None,
            "detail": snap.detail,
            "manual_override": snap.manual_override,
            "queued_count": snap.queued_count,
        }

    def toggle_focus_guard(self) -> bool:
        """Toggle FocusGuard manual quiet override and sync Pill backend state."""
        snap = self.focus_guard.toggle_manual_override()
        set_fg_disp = getattr(self._backend, "set_focus_guard_display", None)
        if callable(set_fg_disp):
            set_fg_disp(snap.is_quiet)
        if self._on_focus_toggle_cb is not None:
            self._on_focus_toggle_cb(snap.is_quiet)
        self._refresh_pill_display(urgent=True)
        return snap.is_quiet

    def set_focus_guard_override(self, enabled: bool | None) -> bool:
        """Set (`True`/`False`) or clear (`None`) FocusGuard manual override."""
        if enabled is None:
            snap = self.focus_guard.clear_manual_override()
        else:
            snap = self.focus_guard.set_manual_override(enabled)
        set_fg_disp = getattr(self._backend, "set_focus_guard_display", None)
        if callable(set_fg_disp):
            set_fg_disp(snap.is_quiet)
        if self._on_focus_toggle_cb is not None:
            self._on_focus_toggle_cb(snap.is_quiet)
        self._refresh_pill_display(urgent=True)
        return snap.is_quiet

    def _handle_focus_toggle_dispatch(self) -> None:
        self.toggle_focus_guard()

    @property
    def undo_journal(self) -> UndoJournal | None:
        """Optional UndoJournal wired to the Pill bar Undo button / Ctrl+Shift+Z."""
        with self._lock:
            return self._undo_journal

    def set_undo_journal(self, journal: UndoJournal | None) -> None:
        """Attach or replace the UndoJournal used by the Pill Undo control."""
        with self._lock:
            self._undo_journal = journal

    def set_on_undo(self, callback: Callable[[], Any] | None) -> None:
        """Attach or replace the custom Undo callback invoked by Pill Undo / Ctrl+Shift+Z."""
        with self._lock:
            self._on_undo_cb = callback

    @staticmethod
    def _run_coro_sync(coro: Any) -> Any:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(coro)
        result_box: list[Any] = []
        err_box: list[BaseException] = []

        def _runner() -> None:
            try:
                result_box.append(asyncio.run(coro))
            except BaseException as exc:
                err_box.append(exc)

        thread = threading.Thread(target=_runner, name="sushi-pill-undo-sync", daemon=True)
        thread.start()
        thread.join(timeout=10.0)
        if err_box:
            raise err_box[0]
        return result_box[0] if result_box else None

    async def trigger_undo_async(self) -> Any:
        """Invoke custom `on_undo` or `UndoJournal.undo_last()` asynchronously."""
        with self._lock:
            cb = self._on_undo_cb
            journal = self._undo_journal
        if cb is not None:
            res = cb()
            if inspect.isawaitable(res):
                return await res
            return res
        if journal is None:
            return None
        undo_res = await journal.undo_last()
        msg = getattr(undo_res, "message", "") or (
            "Undone" if getattr(undo_res, "ok", False) else "Undo unavailable"
        )
        self.show_state(PresenceState.IDLE, msg[:36], urgent=True)
        return undo_res

    def trigger_undo(self) -> Any:
        """Invoke custom `on_undo` or `UndoJournal.undo_last()` synchronously."""
        with self._lock:
            cb = self._on_undo_cb
            journal = self._undo_journal
        if cb is not None:
            res = cb()
            if inspect.isawaitable(res):
                return self._run_coro_sync(res)
            return res
        if journal is None:
            return None
        undo_res = self._run_coro_sync(journal.undo_last())
        msg = getattr(undo_res, "message", "") or (
            "Undone" if getattr(undo_res, "ok", False) else "Undo unavailable"
        )
        self.show_state(PresenceState.IDLE, msg[:36], urgent=True)
        return undo_res

    def _handle_undo_dispatch(self) -> None:
        self.trigger_undo()

    def _refresh_pill_display(self, *, urgent: bool = False) -> None:
        if self._is_focus_suppressed(urgent=urgent):
            return
        with self._lock:
            hwnd = self._hwnd
            st = self._state
            lbl = self._label
            input_vis = self._input_visible
            raw_badge = self._skydive_badge if self._skydive_active else self._mode_badge
            clean_badge = _BRACKET_TAG_RE.sub("", raw_badge).strip()
        if hwnd and not input_vis:
            combined = f"{clean_badge} {lbl}".strip() if clean_badge else lbl
            self._backend.render_pill(hwnd, st, combined, False, 1.0)

    def set_execution_mode(self, mode: str) -> str:
        """Update execution mode on the Pill (`background`/`guide`/`dry_run`/`drive`)."""
        norm = str(mode or "background").strip().lower().replace("-", "_")
        if norm not in EXECUTION_MODE_ORDER:
            norm = "background"
        with self._lock:
            self._execution_mode = norm
        set_disp = getattr(self._backend, "set_execution_mode_display", None)
        if callable(set_disp):
            set_disp(norm)
        self._refresh_pill_display()
        return norm

    def cycle_execution_mode(self) -> str:
        """Cycle the Pill execution mode (`background` -> `guide` -> `dry_run` -> `drive`)."""
        with self._lock:
            idx = (
                EXECUTION_MODE_ORDER.index(self._execution_mode)
                if self._execution_mode in EXECUTION_MODE_ORDER
                else 0
            )
            nxt = EXECUTION_MODE_ORDER[(idx + 1) % len(EXECUTION_MODE_ORDER)]
        self.set_execution_mode(nxt)
        if self._on_mode_change_cb is not None:
            self._on_mode_change_cb(nxt)
        return nxt

    def set_private_mode(self, enabled: bool, *, hwnd: int | None = None) -> bool:
        """Update Single-App Private Mode indicator on the Pill."""
        with self._lock:
            self._private_mode = bool(enabled)
            self._private_app_hwnd = int(hwnd) if (enabled and hwnd and int(hwnd) > 0) else None
        set_disp = getattr(self._backend, "set_private_mode_display", None)
        if callable(set_disp):
            set_disp(bool(enabled))
        self._refresh_pill_display()
        return bool(enabled)

    def toggle_private_mode(self) -> bool:
        """Toggle Private Mode on the Pill and notify callback."""
        with self._lock:
            nxt = not self._private_mode
        self.set_private_mode(nxt)
        if self._on_private_toggle_cb is not None:
            self._on_private_toggle_cb(nxt)
        return nxt

    def _handle_circle(self) -> None:
        if self._on_circle_cb is not None:
            self._on_circle_cb()

    def trigger_circle(self) -> None:
        """Programmatically invoke the Pill's Circle-to-Search trigger."""
        self._handle_circle()

    def _handle_skydive(self) -> None:
        if self._on_skydive_cb is not None:
            self._on_skydive_cb()

    def trigger_skydive(self) -> None:
        """Programmatically invoke the Pill's Skydive toggle trigger (`Ctrl+Alt+V`)."""
        self._handle_skydive()

    @property
    def skydive_active(self) -> bool:
        """True while Skydive mode is active on the Pill."""
        with self._lock:
            return self._skydive_active

    def set_skydive_badge(
        self, badge: str = "", *, active: bool = False, urgent: bool = False
    ) -> None:
        """Update Pill Skydive mode badge and active flag."""
        with self._lock:
            self._skydive_badge = badge.strip()
            self._skydive_active = bool(active)
            st = self._state
            lbl = self._label
            input_vis = self._input_visible
            active_badge = self._skydive_badge if self._skydive_active else self._mode_badge
        if self._is_focus_suppressed(urgent=urgent):
            return
        hwnd = self._ensure_started()
        if hwnd and not input_vis:
            combined = f"{active_badge} {lbl}".strip() if active_badge else lbl
            self._backend.render_pill(hwnd, st, combined, False, 1.0)

    def _handle_click(self) -> None:
        with self._lock:
            st = self._state
        if st == PresenceState.SPEAKING and self._on_barge_in is not None:
            self._on_barge_in()
            return
        self.focus()

    def _handle_escape(self) -> None:
        with self._lock:
            self._submitted_text = ""
        self._submitted_event.set()
        self.hide_input()

    def _handle_hotkey(self) -> None:
        self.focus()

    @property
    def voice_badge_text(self) -> str:
        """Formatted mode and TTS status badge string for UI/Pill parity."""
        tts_tag = "[MUTED]" if self._tts_muted else "[TTS ON]"
        if self._mode_badge:
            return f"{self._mode_badge} {tts_tag}"
        return tts_tag

    def set_voice_badges(
        self, mode_badge: str = "", *, tts_muted: bool = False, urgent: bool = False
    ) -> None:
        """Update Pill voice mode (`[ONE-SHOT]` / `[LIVE JARVIS]`) and TTS badge."""
        with self._lock:
            self._mode_badge = mode_badge.strip()
            self._tts_muted = bool(tts_muted)
            st = self._state
            lbl = self._label
            input_vis = self._input_visible
            hwnd = self._hwnd
        if self._is_focus_suppressed(urgent=urgent):
            return
        if hwnd and not input_vis:
            clean_badge = _BRACKET_TAG_RE.sub("", self._mode_badge).strip()
            combined = f"{clean_badge} {lbl}".strip() if clean_badge else lbl
            self._backend.render_pill(hwnd, st, combined, False, 1.0)

    def show_state(
        self, state: PresenceState, label: str = "", *, urgent: bool = False
    ) -> None:
        """Render live status on the pill, suppressing non-urgent overlays during FocusGuard."""
        with self._lock:
            self._state = state
            clean_lbl = _BRACKET_TAG_RE.sub("", label).strip() if label else ""
            self._label = clean_lbl or state.value.replace("_", " ").title()
            lbl = self._label
            raw_badge = self._skydive_badge if self._skydive_active else self._mode_badge
            clean_badge = _BRACKET_TAG_RE.sub("", raw_badge).strip()
            input_vis = self._input_visible
        if self._is_focus_suppressed(urgent=urgent):
            logger.debug("pill.overlay_suppressed_by_focus_guard state=%s", state)
            return
        hwnd = self._ensure_started()
        if hwnd:
            display = f"{clean_badge} {lbl}".strip() if (clean_badge and not input_vis) else lbl
            self._backend.render_pill(hwnd, state, display, input_vis, 1.0)

    def show_toast(
        self,
        title: str,
        message: str = "",
        *,
        state: PresenceState = PresenceState.IDLE,
        urgent: bool = False,
    ) -> bool:
        """Display a pill toast update, or defer it to FocusGuard queue when quiet."""
        guard = self.focus_guard
        if self._is_focus_suppressed(urgent=urgent):
            guard.enqueue_notification(
                title=title,
                message=message,
                category="pill_toast",
                urgent=urgent,
            )
            logger.info("pill.toast_suppressed_by_focus_guard title=%s", title)
            return False
        text = f"{title}: {message}".strip(": ") if message else title
        self.show_state(state, text, urgent=True)
        return True

    def flush_queued_toasts(self) -> int:
        """Drain and display queued pill toasts once FocusGuard quiet mode ends."""
        guard = self.focus_guard
        if guard.is_quiet:
            return 0
        items = guard.drain_queued_notifications(category="pill_toast")
        if items:
            latest = items[-1]
            text = (
                f"{latest.title}: {latest.message}".strip(": ")
                if latest.message
                else latest.title
            )
            self.show_state(PresenceState.IDLE, text, urgent=True)
        return len(items)

    def focus(self) -> None:
        """Explicitly clear `WS_EX_NOACTIVATE` and focus the native `EDIT` bar."""
        hwnd = self._ensure_started()
        with self._lock:
            self._input_visible = True
            self._submitted_text = ""
            self._submitted_event.clear()
        if hwnd:
            self._backend.clear_edit_text(hwnd)
            self._backend.render_pill(hwnd, PresenceState.LISTENING, "Ask Sushi...", True, 1.0)
            self._backend.set_noactivate(hwnd, False)

    def await_text(self, timeout_s: float, *, auto_settle_s: float | None = None) -> str:
        """Wait for `VK_RETURN` (or `auto_settle_s` dictation paste) up to `timeout_s`."""
        deadline = time.monotonic() + max(0.05, timeout_s)
        last_val = ""
        last_change: float | None = None
        with self._lock:
            hwnd = self._hwnd or 0
        try:
            while not self._submitted_event.is_set() and time.monotonic() < deadline:
                if auto_settle_s is not None and hwnd:
                    cur = self._backend.get_edit_text(hwnd).strip()
                    now = time.monotonic()
                    if cur and cur != last_val:
                        last_val = cur
                        last_change = now
                    elif cur and last_change is not None and (now - last_change) >= auto_settle_s:
                        with self._lock:
                            self._submitted_text = cur
                        break
                self._submitted_event.wait(timeout=0.02)
            fallback_txt = self._backend.get_edit_text(hwnd).strip() if hwnd else ""
            with self._lock:
                submitted = self._submitted_text
            return (submitted or fallback_txt).strip()
        finally:
            self.hide_input()

    def request_dictation_focus(self, timeout_s: float) -> str:
        """Focus the native `EDIT` input bar, await text, and restore `WS_EX_NOACTIVATE`."""
        self.focus()
        return self.await_text(timeout_s)

    def hide_input(self) -> None:
        """Hide the native `EDIT` bar and immediately restore `WS_EX_NOACTIVATE`."""
        with self._lock:
            self._input_visible = False
            hwnd = self._hwnd
            state = self._state
            label = self._label
        if hwnd:
            self._backend.set_noactivate(hwnd, True)
            self._backend.render_pill(hwnd, state, label, False, 1.0)

    def destroy(self) -> None:
        """Alias for `close()` satisfying `CapturePillProtocol`."""
        self.hide_input()

    def close(self) -> None:
        """Destroy the floating pill window and stop its UI thread cleanly."""
        with self._lock:
            self._stop_event.set()
            hwnd = self._hwnd
            self._hwnd = None
            thread = self._thread
            self._thread = None
        if hwnd:
            with contextlib.suppress(Exception):
                self._backend.destroy_pill_window(hwnd)
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=2.0)
