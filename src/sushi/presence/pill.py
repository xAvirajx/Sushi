"""Pure Win32 ctypes always-on-top Floating Status Pill (`WS_EX_NOACTIVATE`, native EDIT)."""

from __future__ import annotations

import asyncio
import contextlib
import ctypes
import inspect
import json
import logging
import math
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
WM_LBUTTONDBLCLK = 0x0203
WM_MOUSELEAVE = 0x02A3
WM_TIMER = 0x0113
WM_CAPTURECHANGED = 0x0215
WM_KEYDOWN = 0x0100
WM_APP_PILL_RENDER = 0x8011
WM_APP_PILL_NOACTIVATE = 0x8012
WM_APP_PILL_CLEAR_EDIT = 0x8013
WM_APP_PILL_FOCUS_CHIP = 0x8014
CS_DBLCLKS = 0x0008
TME_LEAVE = 0x00000002
_TIMER_ORB_ANIM_ID = 7801
_ORB_ANIM_INTERVAL_MS = 60
_ORB_DIAMETER_PX = 44
_ORB_HALO_PAD_PX = 16
_ORB_TO_PILL_GAP_PX = 6
_MICRO_PILL_HEIGHT_PX = 30
_AUDIO_LEVEL_MIN_INTERVAL_S = 0.04
WM_COMMAND = 0x0111
CMD_PILL_STOP = 1001
CMD_PILL_CIRCLE = 1002
CMD_PILL_SKYDIVE = 1003
CMD_PILL_MODE = 1004
CMD_PILL_PRIVATE = 1005
CMD_PILL_UNDO = 1006
CMD_PILL_FOCUS = 1007
CMD_PILL_TYPE = 1008
CMD_PILL_MIC = 1009
CMD_PILL_OPEN = 1010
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
    "background": "Quiet",
    "guide": "Guide Me",
    "dry_run": "Preview Only",
    "drive": "Active Control",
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


class _TRACKMOUSEEVENT(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("hwndTrack", wintypes.HWND),
        ("dwHoverTime", wintypes.DWORD),
    ]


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
        self._orb_rects: dict[int, tuple[int, int, int, int]] = {}
        self._mic_rects: dict[int, tuple[int, int, int, int]] = {}
        self._open_rects: dict[int, tuple[int, int, int, int]] = {}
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
        self._on_mic: Callable[[], None] | None = None
        self._on_open: Callable[[], None] | None = None
        self._on_orb_click: Callable[[], None] | None = None
        self._compact_skydive: bool = False
        self._execution_mode: str = "background"
        self._private_mode: bool = False
        self._focus_quiet: bool = False
        self._hovered: dict[int, bool] = {}
        self._tracking_leave: set[int] = set()
        self._audio_level: float = 0.0
        self._last_audio_render_mono: float = 0.0
        self._anim_phase: float = 0.0
        self._anim_timer_active: set[int] = set()
        self._last_orb_center_x: dict[int, int] = {}
        self._last_win_rect: dict[int, tuple[int, int, int, int]] = {}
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

    def set_on_mic(self, on_mic: Callable[[], None] | None) -> None:
        """Register callback invoked when the inline Mic button or orb is clicked."""
        self._on_mic = on_mic

    def set_on_open(self, on_open: Callable[[], None] | None) -> None:
        """Register callback invoked when the inline Open button is clicked."""
        self._on_open = on_open

    def set_on_orb_click(self, on_orb_click: Callable[[], None] | None) -> None:
        """Register callback invoked when the glowing left Sushi orb is clicked."""
        self._on_orb_click = on_orb_click

    def set_compact_skydive(self, enabled: bool) -> None:
        """Enable sleek Skydive compact capsule mode (~160x38 idle, ~340x42 active)."""
        self._compact_skydive = bool(enabled)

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
        default_y = 14
        if self._position_path is None or not self._position_path.is_file():
            return default_x, default_y
        try:
            raw = json.loads(self._position_path.read_text(encoding="utf-8"))
            sx = int(raw["x"])
            sy = int(raw["y"])
            get_m = getattr(self._u32, "GetSystemMetrics", None)
            if callable(get_m):
                vx = int(get_m(76) or 0)
                vy = int(get_m(77) or 0)
                vw = int(get_m(78) or 0)
                vh = int(get_m(79) or 0)
                if vw <= 0 or vh <= 0:
                    vx, vy = 0, 0
                    vw = max(1, int(screen_w))
                    vh = max(1, int(get_m(1) or 1080))
            else:
                vx, vy, vw, vh = 0, 0, max(1, int(screen_w)), 1080
            if vx <= sx <= (vx + vw - 60) and vy <= sy <= (vy + vh - 24):
                return sx, sy
            logger.info(
                "pill.saved_position_offscreen_reset saved=(%d,%d) "
                "bounds=(%d,%d,%d,%d) reset=(%d,%d)",
                sx, sy, vx, vy, vw, vh, default_x, default_y,
            )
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

    def get_orb_rect(self, hwnd: int) -> tuple[int, int, int, int] | None:
        """Return glowing Sushi orb hit-test rectangle `(x1, y1, x2, y2)` or None."""
        return self._orb_rects.get(hwnd)

    def get_mic_rect(self, hwnd: int) -> tuple[int, int, int, int] | None:
        """Return inline `[Mic]` hit-test rectangle `(x1, y1, x2, y2)` or None."""
        return self._mic_rects.get(hwnd)

    def get_open_rect(self, hwnd: int) -> tuple[int, int, int, int] | None:
        """Return inline `[Open]` hit-test rectangle `(x1, y1, x2, y2)` or None."""
        return self._open_rects.get(hwnd)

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

    def hit_test_orb(self, hwnd: int, x: int, y: int) -> bool:
        """Return True when client coordinate `(x, y)` lies inside the left Sushi orb."""
        return self._rect_contains(self._orb_rects.get(hwnd), x, y)

    def hit_test_mic(self, hwnd: int, x: int, y: int) -> bool:
        """Return True when client coordinate `(x, y)` lies inside the Mic button."""
        return self._rect_contains(self._mic_rects.get(hwnd), x, y)

    def hit_test_open(self, hwnd: int, x: int, y: int) -> bool:
        """Return True when client coordinate `(x, y)` lies inside the Open button."""
        return self._rect_contains(self._open_rects.get(hwnd), x, y)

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
            or self.hit_test_mic(hwnd, x, y)
            or self.hit_test_open(hwnd, x, y)
            or self.hit_test_orb(hwnd, x, y)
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
        if hasattr(u32, "SetTimer"):
            u32.SetTimer.argtypes = [wintypes.HWND, ctypes.c_size_t, wintypes.UINT, ctypes.c_void_p]
            u32.SetTimer.restype = ctypes.c_size_t
        if hasattr(u32, "KillTimer"):
            u32.KillTimer.argtypes = [wintypes.HWND, ctypes.c_size_t]
            u32.KillTimer.restype = wintypes.BOOL
        if hasattr(u32, "TrackMouseEvent"):
            u32.TrackMouseEvent.argtypes = [ctypes.POINTER(_TRACKMOUSEEVENT)]
            u32.TrackMouseEvent.restype = wintypes.BOOL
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
            if msg == WM_LBUTTONDBLCLK:
                lx = ctypes.c_short(lparam & 0xFFFF).value
                ly = ctypes.c_short((lparam >> 16) & 0xFFFF).value
                if self.hit_test_orb(hwnd, lx, ly) and self._on_open is not None:
                    self._dispatch_action(self._on_open)
                    return 0
                return 0
            if msg == WM_MOUSEMOVE:
                if hwnd not in self._tracking_leave:
                    tme_fn = getattr(self._u32, "TrackMouseEvent", None)
                    if callable(tme_fn):
                        tme = _TRACKMOUSEEVENT(
                            ctypes.sizeof(_TRACKMOUSEEVENT), TME_LEAVE, hwnd, 0
                        )
                        if bool(tme_fn(ctypes.byref(tme))):
                            self._tracking_leave.add(hwnd)
                was_hovered = self._hovered.get(hwnd, False)
                self._hovered[hwnd] = True
                if not was_hovered and hwnd not in self._drag_origin:
                    self._repaint_cached_state(hwnd)
                self._update_non_modal_drag(hwnd)
                return 0
            if msg == WM_MOUSELEAVE:
                self._tracking_leave.discard(hwnd)
                if self._hovered.get(hwnd, False):
                    self._hovered[hwnd] = False
                    self._repaint_cached_state(hwnd)
                return 0
            if msg == WM_TIMER and int(wparam) == _TIMER_ORB_ANIM_ID:
                self._anim_phase = (self._anim_phase + 0.24) % math.tau
                self._repaint_cached_state(hwnd)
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
                    if self.hit_test_open(hwnd, lx, ly) and self._on_open is not None:
                        self._dispatch_action(self._on_open)
                        return 0
                    if self.hit_test_mic(hwnd, lx, ly):
                        self._dispatch_action(
                            self._on_mic or self._on_orb_click or self._on_skydive
                        )
                        return 0
                    if self.hit_test_orb(hwnd, lx, ly):
                        self._dispatch_action(
                            self._on_orb_click or self._on_mic or self._on_skydive or self._on_click
                        )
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
                if cmd_id == CMD_PILL_MIC:
                    self._dispatch_action(self._on_mic or self._on_orb_click or self._on_skydive)
                    return 0
                if cmd_id == CMD_PILL_OPEN and self._on_open is not None:
                    self._dispatch_action(self._on_open)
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
                self._sync_anim_timer(hwnd, active=False)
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
        wc.style = CS_DBLCLKS
        wc.lpfnWndProc = self._wndproc_ref
        wc.hInstance = hinst
        wc.hCursor = self._arrow_cursor
        wc.lpszClassName = cls_name
        self._u32.RegisterClassExW(ctypes.byref(wc))

        screen_w = int(self._u32.GetSystemMetrics(0) or 1920)
        init_w = _ORB_DIAMETER_PX + _ORB_HALO_PAD_PX * 2
        init_h = _ORB_DIAMETER_PX + _ORB_HALO_PAD_PX * 2
        x, y = self._load_saved_position(screen_w, init_w)
        hwnd = int(
            self._u32.CreateWindowExW(
                ex_style, cls_name, "Sushi Orb", WS_POPUP | WS_VISIBLE,
                x, y, init_w, init_h, None, None, hinst, None,
            )
            or 0
        )
        if not hwnd:
            self._u32.UnregisterClassW(cls_name, hinst)
            raise RuntimeError("CreateWindowExW failed for PresencePill.")
        self._classes[hwnd] = cls_name
        self._last_orb_center_x[hwnd] = x + init_w // 2
        self._last_win_rect[hwnd] = (x, y, x + init_w, y + init_h)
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

    def set_audio_level(self, hwnd: int, level: float) -> None:
        """Update normalized live mic amplitude (`0.0..1.0`) driving the listening halo."""
        clamped = max(0.0, min(1.0, float(level)))
        self._audio_level = clamped
        now = time.monotonic()
        if now - self._last_audio_render_mono < _AUDIO_LEVEL_MIN_INTERVAL_S:
            return
        params = self._last_render_params.get(hwnd)
        if params is None or params[0] != PresenceState.LISTENING:
            return
        self._last_audio_render_mono = now
        self.render_pill(hwnd, *params)

    def get_window_rect(self, hwnd: int) -> tuple[int, int, int, int] | None:
        """Return current screen rect `(left, top, right, bottom)` for anchoring bubbles."""
        get_rc = getattr(self._u32, "GetWindowRect", None)
        if callable(get_rc):
            rc = wintypes.RECT()
            if bool(get_rc(hwnd, ctypes.byref(rc))):
                rect = (int(rc.left), int(rc.top), int(rc.right), int(rc.bottom))
                self._last_win_rect[hwnd] = rect
                return rect
        return self._last_win_rect.get(hwnd)

    def _sync_anim_timer(self, hwnd: int, *, active: bool) -> None:
        if active and hwnd not in self._anim_timer_active:
            set_tm = getattr(self._u32, "SetTimer", None)
            if callable(set_tm):
                set_tm(hwnd, _TIMER_ORB_ANIM_ID, _ORB_ANIM_INTERVAL_MS, None)
                self._anim_timer_active.add(hwnd)
        elif not active and hwnd in self._anim_timer_active:
            kill_tm = getattr(self._u32, "KillTimer", None)
            if callable(kill_tm):
                with contextlib.suppress(Exception):
                    kill_tm(hwnd, _TIMER_ORB_ANIM_ID)
            self._anim_timer_active.discard(hwnd)

    def _uses_lwa_bitblt(self) -> bool:
        # Always use true 32-bit premultiplied ARGB UpdateLayeredWindow (zero jagged borders).
        return False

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
        from PIL import Image, ImageDraw, ImageFilter

        self._last_render_params[hwnd] = (state, label, input_visible, dpi_scale)
        scale = max(0.75, float(dpi_scale))
        ss = 2

        active_stage = (not input_visible) and state in (
            PresenceState.THINKING,
            PresenceState.LISTENING,
            PresenceState.SPEAKING,
            PresenceState.APPROVAL_NEEDED,
        )
        hovered = bool(self._hovered.get(hwnd, False))
        show_pill = bool(active_stage or hovered or input_visible)
        needs_anim = state in (PresenceState.THINKING, PresenceState.APPROVAL_NEEDED)
        self._sync_anim_timer(hwnd, active=needs_anim)

        cleaned_raw = _BRACKET_TAG_RE.sub("", str(label or "")).strip()
        default_lbl = {
            PresenceState.IDLE: "Sushi",
            PresenceState.LISTENING: "Listening…",
            PresenceState.THINKING: "Working…",
            PresenceState.SPEAKING: "Speaking…",
            PresenceState.APPROVAL_NEEDED: "Waiting for approval",
            PresenceState.OFFLINE_ERROR: "Offline",
        }.get(state, "Sushi")
        if not cleaned_raw or cleaned_raw.lower() in {"ready", "idle"}:
            status_txt = default_lbl
        else:
            status_txt = cleaned_raw[:48]

        amp = self._audio_level if state == PresenceState.LISTENING else 0.0
        pulse = 0.5 + 0.5 * math.sin(self._anim_phase * 1.4)
        if state == PresenceState.LISTENING:
            core_a = (251, 113, 133, 255)   # Coral
            core_b = (34, 211, 238, 255)    # Cyan
            halo_rgb = (251, 113, 133)
            rim_rgb = (103, 232, 249)
        elif state == PresenceState.THINKING:
            core_a = (56, 189, 248, 255)    # Sky Azure
            core_b = (129, 140, 248, 255)   # Aurora Indigo
            halo_rgb = (56, 189, 248)
            rim_rgb = (165, 243, 252)
        elif state == PresenceState.APPROVAL_NEEDED:
            core_a = (251, 191, 36, 255)    # Warm Amber-Gold
            core_b = (245, 158, 11, 255)
            halo_rgb = (251, 191, 36)
            rim_rgb = (254, 240, 138)
        elif state == PresenceState.SPEAKING:
            core_a = (45, 212, 191, 255)    # Sea-Teal
            core_b = (167, 243, 208, 255)   # Mint
            halo_rgb = (45, 212, 191)
            rim_rgb = (204, 251, 241)
        elif state == PresenceState.OFFLINE_ERROR:
            core_a = (100, 116, 139, 245)   # Muted Slate
            core_b = (71, 85, 105, 245)
            halo_rgb = (100, 116, 139)
            rim_rgb = (148, 163, 184)
        else:
            core_a = (45, 212, 191, 240)
            core_b = (99, 102, 241, 240)
            halo_rgb = (56, 189, 248)
            rim_rgb = (165, 243, 252)

        orb_d = int(round(_ORB_DIAMETER_PX * scale))
        halo_pad = int(round(_ORB_HALO_PAD_PX * scale))
        gap_y = int(round(_ORB_TO_PILL_GAP_PX * scale))
        pill_h = int(round((38 if input_visible else _MICRO_PILL_HEIGHT_PX) * scale))

        font_main = _load_pill_font(max(11, int(round(12 * scale))) * ss)
        tmp_img = Image.new("RGBA", (8, 8), (0, 0, 0, 0))
        tmp_draw = ImageDraw.Draw(tmp_img)

        self._circle_rects.pop(hwnd, None)
        self._skydive_rects.pop(hwnd, None)
        self._mode_rects.pop(hwnd, None)
        self._private_rects.pop(hwnd, None)
        self._ask_rects.pop(hwnd, None)
        self._undo_rects.pop(hwnd, None)
        self._focus_rects.pop(hwnd, None)

        show_icons = show_pill and (not input_visible)
        icon_btn_sz = int(round(20 * scale))
        icon_gap = int(round(4 * scale))
        n_icons = (1 if (self._on_mic or self._on_orb_click) else 0) + (
            1 if self._on_open else 0
        ) + (1 if (active_stage and self._on_stop) else 0)
        icons_total_w = (
            (n_icons * icon_btn_sz + max(0, n_icons - 1) * icon_gap + 6)
            if show_icons
            else 0
        )

        if input_visible:
            pill_w = int(round(320 * scale))
        elif show_pill:
            tbx0, _tby0, tbx1, _tby1 = tmp_draw.textbbox((0, 0), status_txt, font=font_main)
            text_px_w = max(32, (tbx1 - tbx0) // ss)
            pill_w = max(
                int(round(120 * scale)),
                min(int(round(460 * scale)), text_px_w + int(round(26 * scale)) + icons_total_w),
            )
        else:
            pill_w = 0

        orb_zone_w = orb_d + halo_pad * 2
        w = max(orb_zone_w, (pill_w + 16) if show_pill else orb_zone_w)
        h = (halo_pad + orb_d + gap_y + pill_h + 10) if show_pill else (orb_d + halo_pad * 2)

        sw, sh = w * ss, h * ss
        orb_cx = sw // 2
        orb_cy = (halo_pad + orb_d // 2) * ss
        orb_r = (orb_d * ss) // 2

        orb_r_px = orb_d // 2
        orb_cx_px = w // 2
        orb_cy_px = halo_pad + orb_r_px
        self._orb_rects[hwnd] = (
            orb_cx_px - orb_r_px - 4,
            orb_cy_px - orb_r_px - 4,
            orb_cx_px + orb_r_px + 4,
            orb_cy_px + orb_r_px + 4,
        )

        halo_layer = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
        hd = ImageDraw.Draw(halo_layer)
        halo_expand = (
            int(
                round(
                    (5 + 8 * amp + (4 * pulse if state == PresenceState.APPROVAL_NEEDED else 0))
                    * scale
                )
            )
            * ss
        )
        halo_alpha = int(
            min(
                185,
                round(
                    68
                    + 90 * amp
                    + (45 if active_stage else 0)
                    + (36 * pulse if state == PresenceState.APPROVAL_NEEDED else 0)
                ),
            )
        )
        hd.ellipse(
            (
                orb_cx - orb_r - halo_expand,
                orb_cy - orb_r - halo_expand,
                orb_cx + orb_r + halo_expand,
                orb_cy + orb_r + halo_expand,
            ),
            fill=(*halo_rgb, halo_alpha),
        )
        halo_layer = halo_layer.filter(ImageFilter.GaussianBlur(radius=7 * ss))

        orb_layer = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
        od = ImageDraw.Draw(orb_layer)
        od.ellipse(
            (orb_cx - orb_r, orb_cy - orb_r, orb_cx + orb_r, orb_cy + orb_r),
            fill=(11, 14, 24, 215),
        )
        blobs = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
        bd = ImageDraw.Draw(blobs)
        b_off = orb_r // 3
        bd.ellipse(
            (
                orb_cx - orb_r + b_off // 2,
                orb_cy - orb_r + b_off // 2,
                orb_cx + b_off,
                orb_cy + b_off,
            ),
            fill=(*core_a, 225),
        )
        bd.ellipse(
            (
                orb_cx - b_off,
                orb_cy - b_off // 2,
                orb_cx + orb_r - b_off // 3,
                orb_cy + orb_r - b_off // 3,
            ),
            fill=(*core_b, 220),
        )
        blobs = blobs.filter(ImageFilter.GaussianBlur(radius=5 * ss))
        orb_mask = Image.new("L", (sw, sh), 0)
        ImageDraw.Draw(orb_mask).ellipse(
            (
                orb_cx - orb_r + ss,
                orb_cy - orb_r + ss,
                orb_cx + orb_r - ss,
                orb_cy + orb_r - ss,
            ),
            fill=255,
        )
        orb_layer.paste(Image.alpha_composite(orb_layer, blobs), (0, 0), orb_mask)

        od = ImageDraw.Draw(orb_layer)
        spec_w = int(orb_r * 0.62)
        spec_h = int(orb_r * 0.34)
        od.ellipse(
            (
                orb_cx - spec_w,
                orb_cy - orb_r + 3 * ss,
                orb_cx + spec_w // 2,
                orb_cy - orb_r + 3 * ss + spec_h * 2,
            ),
            fill=(255, 255, 255, 92),
        )
        od.ellipse(
            (orb_cx - orb_r, orb_cy - orb_r, orb_cx + orb_r, orb_cy + orb_r),
            outline=(*rim_rgb, 175 if active_stage or hovered else 118),
            width=max(2, int(round(1.5 * ss))),
        )

        if state == PresenceState.THINKING:
            arc_pad = 4 * ss
            start_deg = math.degrees(self._anim_phase) % 360.0
            od.arc(
                (
                    orb_cx - orb_r - arc_pad,
                    orb_cy - orb_r - arc_pad,
                    orb_cx + orb_r + arc_pad,
                    orb_cy + orb_r + arc_pad,
                ),
                start=start_deg,
                end=start_deg + 105.0,
                fill=(186, 230, 253, 240),
                width=max(2, int(round(2.4 * ss))),
            )

        canvas = Image.alpha_composite(halo_layer, orb_layer)

        self._mic_rects.pop(hwnd, None)
        self._open_rects.pop(hwnd, None)
        self._stop_rects.pop(hwnd, None)
        pill_top_px = halo_pad + orb_d + gap_y
        pill_left_px = (w - pill_w) // 2

        if show_pill:
            px1 = pill_left_px * ss
            py1 = pill_top_px * ss
            px2 = (pill_left_px + pill_w) * ss
            py2 = (pill_top_px + pill_h) * ss
            p_radius = (pill_h * ss) // 2

            p_shadow = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
            ImageDraw.Draw(p_shadow).rounded_rectangle(
                (px1, py1 + 2 * ss, px2, py2 + 2 * ss),
                radius=p_radius,
                fill=(0, 0, 0, 110),
            )
            p_shadow = p_shadow.filter(ImageFilter.GaussianBlur(radius=4 * ss))
            canvas = Image.alpha_composite(canvas, p_shadow)

            pill_layer = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
            pd = ImageDraw.Draw(pill_layer)
            pd.rounded_rectangle(
                (px1, py1, px2, py2),
                radius=p_radius,
                fill=(11, 13, 20, 224),
                outline=(255, 255, 255, 48),
                width=ss,
            )

            if not input_visible:
                right_px = pill_left_px + pill_w - int(round(6 * scale))
                mid_py_px = pill_top_px + pill_h // 2

                if active_stage and self._on_stop:
                    bx2 = right_px
                    bx1 = bx2 - icon_btn_sz
                    by1 = mid_py_px - icon_btn_sz // 2
                    by2 = by1 + icon_btn_sz
                    self._stop_rects[hwnd] = (bx1, by1, bx2, by2)
                    pd.ellipse(
                        (bx1 * ss, by1 * ss, bx2 * ss, by2 * ss),
                        fill=(127, 29, 29, 220),
                        outline=(248, 113, 113, 220),
                        width=ss,
                    )
                    sq = int(round(3.5 * scale)) * ss
                    scx, scy = ((bx1 + bx2) * ss) // 2, ((by1 + by2) * ss) // 2
                    pd.rounded_rectangle(
                        (scx - sq, scy - sq, scx + sq, scy + sq),
                        radius=ss,
                        fill=(254, 202, 202, 255),
                    )
                    right_px = bx1 - icon_gap

                if self._on_open:
                    bx2 = right_px
                    bx1 = bx2 - icon_btn_sz
                    by1 = mid_py_px - icon_btn_sz // 2
                    by2 = by1 + icon_btn_sz
                    self._open_rects[hwnd] = (bx1, by1, bx2, by2)
                    pd.ellipse(
                        (bx1 * ss, by1 * ss, bx2 * ss, by2 * ss),
                        fill=(255, 255, 255, 20),
                        outline=(255, 255, 255, 42),
                        width=ss,
                    )
                    ocx, ocy = ((bx1 + bx2) * ss) // 2, ((by1 + by2) * ss) // 2
                    r_g = 3 * ss
                    pd.rectangle(
                        (ocx - r_g, ocy - r_g, ocx + r_g, ocy + r_g),
                        outline=(226, 232, 240, 235),
                        width=ss,
                    )
                    right_px = bx1 - icon_gap

                if self._on_mic or self._on_orb_click:
                    bx2 = right_px
                    bx1 = bx2 - icon_btn_sz
                    by1 = mid_py_px - icon_btn_sz // 2
                    by2 = by1 + icon_btn_sz
                    self._mic_rects[hwnd] = (bx1, by1, bx2, by2)
                    mic_fill = (
                        (251, 113, 133, 95)
                        if state == PresenceState.LISTENING
                        else (255, 255, 255, 20)
                    )
                    pd.ellipse(
                        (bx1 * ss, by1 * ss, bx2 * ss, by2 * ss),
                        fill=mic_fill,
                        outline=(
                            (*rim_rgb, 140)
                            if state == PresenceState.LISTENING
                            else (255, 255, 255, 42)
                        ),
                        width=ss,
                    )
                    mcx, mcy = ((bx1 + bx2) * ss) // 2, ((by1 + by2) * ss) // 2
                    pd.rounded_rectangle(
                        (mcx - 2 * ss, mcy - 4 * ss, mcx + 2 * ss, mcy + 1 * ss),
                        radius=2 * ss,
                        fill=(248, 250, 252, 245),
                    )
                    pd.arc(
                        (mcx - 4 * ss, mcy - 2 * ss, mcx + 4 * ss, mcy + 4 * ss),
                        start=0,
                        end=180,
                        fill=(248, 250, 252, 230),
                        width=ss,
                    )

                tbx0, tby0, _tbx1, tby1 = pd.textbbox((0, 0), status_txt, font=font_main)
                tx = (pill_left_px + int(round(12 * scale))) * ss - tbx0
                ty = (py1 + py2) // 2 - (tby1 - tby0) // 2 - tby0
                pd.text((tx, ty), status_txt, fill=(248, 250, 252, 255), font=font_main)

            canvas = Image.alpha_composite(canvas, pill_layer)

        img = canvas.resize((w, h), Image.Resampling.LANCZOS)
        if state in (PresenceState.IDLE, PresenceState.OFFLINE_ERROR):
            self._idle_redraw_hz = 0

        premul = _premultiply_bgra(img)
        self._last_surface[hwnd] = (w, h, premul)

        scr_w = int(self._u32.GetSystemMetrics(0) or 1920)
        get_rc = getattr(self._u32, "GetWindowRect", None)
        cur_y = 14
        orb_center_x = self._last_orb_center_x.get(hwnd, scr_w // 2)
        if callable(get_rc):
            rc = wintypes.RECT()
            if bool(get_rc(hwnd, ctypes.byref(rc))):
                orb_center_x = (int(rc.left) + int(rc.right)) // 2
                cur_y = int(rc.top)
        dst_x = max(4, min(scr_w - w - 4, orb_center_x - w // 2))
        self._last_orb_center_x[hwnd] = dst_x + w // 2
        self._last_win_rect[hwnd] = (dst_x, cur_y, dst_x + w, cur_y + h)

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
                dst_pt = wintypes.POINT(dst_x, cur_y)
                sz = wintypes.SIZE(w, h)
                src_pt = wintypes.POINT(0, 0)
                blend = _BLENDFUNCTION(AC_SRC_OVER, 0, 255, AC_SRC_ALPHA)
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
                    pill_left_px + 14,
                    pill_top_px + 7,
                    max(60, pill_w - 28),
                    max(20, pill_h - 14),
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
        self._orb_rects.pop(hwnd, None)
        self._mic_rects.pop(hwnd, None)
        self._open_rects.pop(hwnd, None)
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
        width: int = 160,
        height: int = 38,
        on_submit: Callable[[str], None] | None = None,
        on_barge_in: Callable[[], None] | None = None,
        on_stop: Callable[[], None] | None = None,
        on_circle: Callable[[], None] | None = None,
        on_skydive: Callable[[], None] | None = None,
        on_mode_change: Callable[[str], None] | None = None,
        on_private_toggle: Callable[[bool], None] | None = None,
        on_undo: Callable[[], Any] | None = None,
        on_focus_toggle: Callable[[bool], None] | None = None,
        on_mic: Callable[[], None] | None = None,
        on_open: Callable[[], None] | None = None,
        on_orb_click: Callable[[], None] | None = None,
        compact_skydive: bool = False,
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
        self._on_mic_cb = on_mic
        self._on_open_cb = on_open
        self._on_orb_click_cb = on_orb_click
        self._compact_skydive = bool(compact_skydive)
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
                    set_mic_fn = getattr(self._backend, "set_on_mic", None)
                    if callable(set_mic_fn) and self._on_mic_cb is not None:
                        set_mic_fn(self._on_mic_cb)
                    set_open_fn = getattr(self._backend, "set_on_open", None)
                    if callable(set_open_fn) and self._on_open_cb is not None:
                        set_open_fn(self._on_open_cb)
                    set_orb_fn = getattr(self._backend, "set_on_orb_click", None)
                    if callable(set_orb_fn) and (self._on_orb_click_cb or self._on_mic_cb):
                        set_orb_fn(self._on_orb_click_cb or self._on_mic_cb)
                    set_sky_compact = getattr(self._backend, "set_compact_skydive", None)
                    if callable(set_sky_compact):
                        set_sky_compact(self._compact_skydive)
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

    def set_audio_level(self, level: float) -> None:
        """Update live mic amplitude (`0.0..1.0`) driving the Floating Orb listening glow."""
        with self._lock:
            hwnd = self._hwnd
        fn = getattr(self._backend, "set_audio_level", None)
        if hwnd and callable(fn):
            fn(hwnd, level)

    def get_window_rect(self) -> tuple[int, int, int, int] | None:
        """Return current orb screen rect `(left, top, right, bottom)` for bubble anchoring."""
        with self._lock:
            hwnd = self._hwnd
        fn = getattr(self._backend, "get_window_rect", None)
        if hwnd and callable(fn):
            return fn(hwnd)
        return None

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
