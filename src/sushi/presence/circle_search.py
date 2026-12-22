"""On-demand Win32 ctypes Freehand Circle-to-Search overlay (0 MB idle, zero GPU shaders)."""

from __future__ import annotations

import contextlib
import ctypes
import io
import logging
import math
import sys
import threading
import time
from collections.abc import Callable, Sequence
from ctypes import wintypes
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal, Protocol

import numpy as np

from sushi.body.vision_grounding import (
    _SENSITIVE_WINDOW_RE,
    DEFAULT_MAX_IMAGE_BYTES,
    VALID_REGION_ACTION_MODES,
    RegionActionMode,
    VisionGroundingEngine,
    VisionGroundingError,
    VisionPrivacyBlockedError,
    VisionRegionResult,
    _query_monitor_dpi_scale,
    assert_app_trust_capture_allowed,
    execute_region_analysis,
)
from sushi.core.privacy_guard import PrivacyRouterGuard
from sushi.core.router import LLMRouter, TaskProfile

if TYPE_CHECKING:
    from sushi.core.outbound_log import OutboundPayloadLog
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


@dataclass(frozen=True, slots=True)
class RegionActionChip:
    """Descriptor for a Screen-Region floating action chip."""

    action_id: RegionActionMode
    label: str
    prompt: str
    requires_input: bool = False
    requires_safety_gate: bool = False

    def to_dict(self) -> dict[str, Any]:
        """Serialize chip descriptor to a JSON-safe dict for UI/WebSocket consumers."""
        return {
            "action_id": self.action_id,
            "label": self.label,
            "prompt": self.prompt,
            "requires_input": self.requires_input,
            "requires_safety_gate": self.requires_safety_gate,
        }


SCREEN_REGION_CHIPS: tuple[RegionActionChip, ...] = (
    RegionActionChip(
        action_id="explain",
        label="Explain",
        prompt="Explain what is shown in this selected screen region clearly and concisely.",
    ),
    RegionActionChip(
        action_id="summarize",
        label="Summarize",
        prompt="Summarize the key points visible in this selected screen region.",
    ),
    RegionActionChip(
        action_id="translate",
        label="Translate",
        prompt="Translate all visible text in this selected screen region accurately.",
    ),
    RegionActionChip(
        action_id="click_act",
        label="Click / Act",
        prompt="Locate and interact with the primary interactive target in this selected region.",
        requires_safety_gate=True,
    ),
    RegionActionChip(
        action_id="ask",
        label="Ask",
        prompt="",
        requires_input=True,
    ),
)

_REGION_CHIP_MAP: dict[str, RegionActionChip] = {
    chip.action_id: chip for chip in SCREEN_REGION_CHIPS
}


def get_region_chip(action_id: str) -> RegionActionChip:
    """Return the `RegionActionChip` descriptor for `action_id` or raise `ValueError`."""
    cleaned = action_id.strip().lower()
    chip = _REGION_CHIP_MAP.get(cleaned)
    if chip is None:
        raise ValueError(
            f"Unsupported region chip action '{action_id}'. "
            f"Expected one of {VALID_REGION_ACTION_MODES}."
        )
    return chip


@dataclass(frozen=True, slots=True)
class RegionChipAnchor:
    """Clamped viewport anchor coordinates for the floating Screen-Region chip bar."""

    x: int
    y: int
    placement: Literal["below", "above", "inside"]
    width: int
    height: int

    def to_dict(self) -> dict[str, Any]:
        """Serialize anchor metadata to a JSON-safe dict."""
        return {
            "x": self.x,
            "y": self.y,
            "placement": self.placement,
            "width": self.width,
            "height": self.height,
        }


@dataclass(frozen=True, slots=True)
class RegionCaptureResult:
    """In-memory DPI-normalized cropped PNG and anchored Screen-Region action chips."""

    image_bytes: bytes
    mime_type: str
    bbox: tuple[int, int, int, int]
    logical_bbox: tuple[int, int, int, int]
    dpi_scale: float
    chips: tuple[RegionActionChip, ...]
    anchor: RegionChipAnchor
    window_title: str = ""
    process_name: str = ""
    elapsed_ms: int = 0

    def to_descriptor_dict(self) -> dict[str, Any]:
        """JSON-safe descriptor for UI/WS chip rendering (never includes raw image bytes)."""
        return {
            "bbox": list(self.bbox),
            "logical_bbox": list(self.logical_bbox),
            "dpi_scale": self.dpi_scale,
            "anchor": self.anchor.to_dict(),
            "chips": [chip.to_dict() for chip in self.chips],
            "window_title": self.window_title,
            "process_name": self.process_name,
            "elapsed_ms": self.elapsed_ms,
        }


def normalize_region_bbox(
    x1: int | float,
    y1: int | float,
    x2: int | float,
    y2: int | float,
    screen_width: int,
    screen_height: int,
    *,
    dpi_scale: float = 1.0,
    coords_are_logical: bool = False,
    origin_left: int = 0,
    origin_top: int = 0,
    min_size: int = 1,
) -> tuple[int, int, int, int]:
    """Normalize drag-box `(x1, y1, x2, y2)` with optional DPI scaling and screen clamping."""
    if screen_width <= 0 or screen_height <= 0:
        raise ValueError("Screen dimensions must be positive.")
    if not math.isfinite(dpi_scale) or dpi_scale <= 0.0:
        raise ValueError(f"Invalid DPI scale {dpi_scale}.")
    for coord in (x1, y1, x2, y2):
        if isinstance(coord, bool) or not math.isfinite(float(coord)):
            raise ValueError("Region coordinates must be finite numbers.")

    lx1 = min(float(x1), float(x2)) - origin_left
    lx2 = max(float(x1), float(x2)) - origin_left
    ly1 = min(float(y1), float(y2)) - origin_top
    ly2 = max(float(y1), float(y2)) - origin_top

    if coords_are_logical:
        px1 = round(lx1 * dpi_scale)
        py1 = round(ly1 * dpi_scale)
        px2 = round(lx2 * dpi_scale)
        py2 = round(ly2 * dpi_scale)
    else:
        px1 = round(lx1)
        py1 = round(ly1)
        px2 = round(lx2)
        py2 = round(ly2)

    left = max(0, min(screen_width - 1, px1))
    top = max(0, min(screen_height - 1, py1))
    right = max(0, min(screen_width, px2))
    bottom = max(0, min(screen_height, py2))

    eff_min = max(1, int(min_size))
    if right - left < eff_min:
        right = min(screen_width, left + eff_min)
        if right - left < eff_min:
            left = max(0, right - eff_min)
    if bottom - top < eff_min:
        bottom = min(screen_height, top + eff_min)
        if bottom - top < eff_min:
            top = max(0, bottom - eff_min)
    return (left, top, right, bottom)


def compute_region_chip_anchor(
    bbox: tuple[int, int, int, int],
    bounds: tuple[int, int, int, int],
    *,
    bar_width: int = 440,
    bar_height: int = 44,
    margin: int = 8,
) -> RegionChipAnchor:
    """Compute clamped `(x, y, placement)` for Screen-Region action chips near `bbox`."""
    mon_left, mon_top, mon_w, mon_h = bounds
    x1, y1, x2, y2 = bbox
    left = min(x1, x2)
    top = min(y1, y2)
    bottom = max(y1, y2)

    eff_w = min(bar_width, max(1, mon_w - 2 * margin))
    eff_h = min(bar_height, max(1, mon_h - 2 * margin))
    max_x = max(mon_left, mon_left + mon_w - eff_w - margin)
    px = max(mon_left + margin, min(max_x, mon_left + left))
    if mon_w <= 2 * margin:
        px = mon_left

    below_y = mon_top + bottom + margin
    if below_y + eff_h <= mon_top + mon_h - margin:
        return RegionChipAnchor(
            x=px,
            y=below_y,
            placement="below",
            width=eff_w,
            height=eff_h,
        )

    above_y = mon_top + top - eff_h - margin
    if above_y >= mon_top + margin:
        return RegionChipAnchor(
            x=px,
            y=above_y,
            placement="above",
            width=eff_w,
            height=eff_h,
        )

    max_y = max(mon_top + margin, mon_top + mon_h - eff_h - margin)
    inside_y = max(mon_top + margin, min(max_y, mon_top + bottom - eff_h - margin))
    return RegionChipAnchor(
        x=px,
        y=inside_y,
        placement="inside",
        width=eff_w,
        height=eff_h,
    )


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
    app_trust: Any | None = None,
    process_names: Sequence[str] | None = None,
) -> None:
    """Fail closed with `VisionPrivacyBlockedError` if any visible non-Sushi window is sensitive."""
    guard = privacy_guard or PrivacyRouterGuard()
    if window_titles is None:
        titles: list[str] = []
        if _IS_WIN:
            try:
                from sushi.body.os_primitives import list_windows

                for _hwnd, raw_title in list_windows():
                    t = str(raw_title or "").strip()
                    if t and t not in titles:
                        titles.append(t)
            except Exception as exc:
                logger.warning("circle_search.list_windows_failed err=%s", exc)
    else:
        titles = [str(t or "").strip() for t in window_titles if str(t or "").strip()]

    procs = [str(p or "").strip() for p in (process_names or ()) if str(p or "").strip()]
    sushi_titles = {"Sushi Pill", "Sushi Tray", "Sushi Circle Overlay", "Sushi Circle Prompt"}

    for title in titles:
        if title in sushi_titles:
            continue
        if _SENSITIVE_WINDOW_RE.search(title) or guard.scan_text(title).sensitive:
            raise VisionPrivacyBlockedError(
                f"Circle-to-Search blocked for sensitive window '{title}'."
            )

    for proc in procs:
        if _SENSITIVE_WINDOW_RE.search(proc) or guard.scan_text(proc).sensitive:
            raise VisionPrivacyBlockedError(
                f"Circle-to-Search blocked for sensitive process '{proc}'."
            )

    if app_trust is not None:
        non_sushi_titles = [t for t in titles if t not in sushi_titles]
        if not non_sushi_titles and not procs:
            assert_app_trust_capture_allowed(app_trust, window_title="", process_name="")
        elif non_sushi_titles:
            for idx, title in enumerate(non_sushi_titles):
                proc = procs[idx] if idx < len(procs) else (procs[0] if len(procs) == 1 else "")
                assert_app_trust_capture_allowed(
                    app_trust,
                    window_title=title,
                    process_name=proc,
                )
            for extra_proc in procs[len(non_sushi_titles) :]:
                assert_app_trust_capture_allowed(
                    app_trust,
                    window_title="",
                    process_name=extra_proc,
                )
        else:
            for proc in procs:
                assert_app_trust_capture_allowed(
                    app_trust,
                    window_title="",
                    process_name=proc,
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
    """On-demand Freehand Circle-to-Search & Screen-Region orchestrator (0 MB idle RAM)."""

    def __init__(
        self,
        *,
        headless: bool = False,
        backend: CircleOverlayBackendProtocol | None = None,
        privacy_guard: PrivacyRouterGuard | None = None,
        app_trust: Any | None = None,
        vision_engine: VisionGroundingEngine | None = None,
        router: LLMRouter | None = None,
        outbound_log: OutboundPayloadLog | None = None,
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
        self._app_trust = app_trust
        self._vision_engine = vision_engine
        self._router = router
        self._outbound_log = outbound_log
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

    def _notify_privacy_blocked(self, message: str) -> None:
        logger.warning("circle_search.privacy_blocked err=%s", message)
        if self._on_privacy_blocked is not None:
            try:
                self._on_privacy_blocked(message)
            except Exception as exc:
                logger.debug("circle_search.privacy_callback_failed err=%s", exc)

    def trigger(
        self,
        *,
        window_titles: Sequence[str] | None = None,
        process_names: Sequence[str] | None = None,
        app_trust: Any | None = None,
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
        eff_trust = app_trust if app_trust is not None else self._app_trust
        try:
            check_circle_privacy(
                window_titles=window_titles,
                privacy_guard=self._privacy_guard,
                app_trust=eff_trust,
                process_names=process_names,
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
            self._notify_privacy_blocked(exc.message)
            raise
        finally:
            if screenshot is not None:
                with contextlib.suppress(Exception):
                    screenshot.close()
            with self._lock:
                self._active = False

    def capture_region(
        self,
        x1: int | float,
        y1: int | float,
        x2: int | float,
        y2: int | float,
        *,
        dpi_scale: float | None = None,
        coords_are_logical: bool = False,
        window_titles: Sequence[str] | None = None,
        process_names: Sequence[str] | None = None,
        window_title: str = "",
        process_name: str = "",
        app_trust: Any | None = None,
        max_bytes: int = DEFAULT_MAX_IMAGE_BYTES,
    ) -> RegionCaptureResult:
        """Capture drag-box `(x1, y1, x2, y2)` with DPI normalization, privacy gate, and chips."""
        with self._lock:
            if self._active:
                raise RuntimeError("Circle/Region capture session already active.")
            self._active = True

        started = time.monotonic()
        screenshot = None
        eff_trust = app_trust if app_trust is not None else self._app_trust
        eff_titles: list[str] | None = list(window_titles) if window_titles is not None else None
        if window_title.strip():
            eff_titles = [*(eff_titles or []), window_title.strip()]
        eff_procs: list[str] | None = list(process_names) if process_names is not None else None
        if process_name.strip():
            eff_procs = [*(eff_procs or []), process_name.strip()]

        try:
            check_circle_privacy(
                window_titles=eff_titles,
                privacy_guard=self._privacy_guard,
                app_trust=eff_trust,
                process_names=eff_procs,
            )
            screenshot, bounds = self._backend.capture_screen()
            mon_left, mon_top, mon_w, mon_h = bounds
            img_w, img_h = getattr(screenshot, "size", (mon_w, mon_h))
            eff_dpi = (
                float(dpi_scale)
                if dpi_scale is not None
                else (_query_monitor_dpi_scale(mon_left, mon_top) if coords_are_logical else 1.0)
            )
            logical_bbox = normalize_region_bbox(
                x1,
                y1,
                x2,
                y2,
                mon_w,
                mon_h,
                dpi_scale=1.0,
                coords_are_logical=False,
                origin_left=mon_left,
                origin_top=mon_top,
            )
            phys_bbox = normalize_region_bbox(
                x1,
                y1,
                x2,
                y2,
                img_w,
                img_h,
                dpi_scale=eff_dpi,
                coords_are_logical=coords_are_logical,
                origin_left=mon_left,
                origin_top=mon_top,
            )
            img_bytes, mime_type = crop_screenshot_bytes(
                screenshot,
                phys_bbox,
                max_bytes=max_bytes,
            )
            with contextlib.suppress(Exception):
                screenshot.close()
            screenshot = None

            anchor = compute_region_chip_anchor(logical_bbox, bounds)
            elapsed_ms = max(0, int(round((time.monotonic() - started) * 1000.0)))
            return RegionCaptureResult(
                image_bytes=img_bytes,
                mime_type=mime_type,
                bbox=phys_bbox,
                logical_bbox=logical_bbox,
                dpi_scale=eff_dpi,
                chips=SCREEN_REGION_CHIPS,
                anchor=anchor,
                window_title=window_title.strip(),
                process_name=process_name.strip(),
                elapsed_ms=elapsed_ms,
            )
        except VisionPrivacyBlockedError as exc:
            self._notify_privacy_blocked(exc.message)
            raise
        finally:
            if screenshot is not None:
                with contextlib.suppress(Exception):
                    screenshot.close()
            with self._lock:
                self._active = False

    async def dispatch_region_action(
        self,
        region: RegionCaptureResult | bytes,
        *,
        action_id: RegionActionMode,
        prompt: str | None = None,
        target_language: str | None = None,
        window_title: str | None = None,
        process_name: str | None = None,
        hwnd: int = 0,
        bbox: tuple[int, int, int, int] | None = None,
        dpi_scale: float | None = None,
        logical_coords: bool = False,
        vision_engine: VisionGroundingEngine | None = None,
        router: LLMRouter | None = None,
        outbound_log: OutboundPayloadLog | None = None,
        app_trust: Any | None = None,
        profile: TaskProfile = TaskProfile.FAST,
        model_override: str | None = None,
        session_id: str = "default",
    ) -> VisionRegionResult:
        """Dispatch a Screen-Region chip action to `VisionGroundingEngine` or `LLMRouter`."""
        chip = get_region_chip(action_id)
        eff_bbox: tuple[int, int, int, int] | None
        if isinstance(region, RegionCaptureResult):
            img_bytes = region.image_bytes
            eff_bbox = bbox if bbox is not None else region.bbox
            eff_dpi = dpi_scale if dpi_scale is not None else region.dpi_scale
            eff_title = window_title if window_title is not None else region.window_title
            eff_proc = process_name if process_name is not None else region.process_name
        else:
            img_bytes = region
            eff_bbox = bbox
            eff_dpi = dpi_scale if dpi_scale is not None else 1.0
            eff_title = window_title or ""
            eff_proc = process_name or ""

        eff_engine = vision_engine if vision_engine is not None else self._vision_engine
        eff_router = router if router is not None else self._router
        eff_log = outbound_log if outbound_log is not None else self._outbound_log
        eff_trust = app_trust if app_trust is not None else self._app_trust

        check_titles = [eff_title] if eff_title.strip() else []
        check_procs = [eff_proc] if eff_proc.strip() else []
        if check_titles or check_procs or eff_trust is not None:
            try:
                check_circle_privacy(
                    window_titles=check_titles,
                    privacy_guard=self._privacy_guard,
                    app_trust=eff_trust,
                    process_names=check_procs,
                )
            except VisionPrivacyBlockedError as exc:
                self._notify_privacy_blocked(exc.message)
                raise

        if eff_engine is not None:
            try:
                return await eff_engine.analyze_region(
                    img_bytes,
                    action=chip.action_id,
                    prompt=prompt,
                    target_language=target_language,
                    window_title=eff_title,
                    process_name=eff_proc,
                    hwnd=hwnd,
                    bbox=eff_bbox,
                    dpi_scale=eff_dpi,
                    logical_coords=logical_coords,
                    profile=profile,
                    model_override=model_override,
                    session_id=session_id,
                    app_trust=eff_trust,
                    outbound_log=eff_log,
                )
            except VisionPrivacyBlockedError as exc:
                self._notify_privacy_blocked(exc.message)
                raise

        if eff_router is None:
            raise VisionGroundingError(
                "Screen-Region dispatch requires a VisionGroundingEngine or LLMRouter."
            )

        try:
            return await execute_region_analysis(
                img_bytes,
                router=eff_router,
                action=chip.action_id,
                prompt=prompt,
                target_language=target_language,
                window_title=eff_title,
                process_name=eff_proc,
                hwnd=hwnd,
                dpi_scale=eff_dpi,
                profile=profile,
                model_override=model_override,
                privacy_guard=self._privacy_guard,
                app_trust=eff_trust,
                outbound_log=eff_log,
            )
        except VisionPrivacyBlockedError as exc:
            self._notify_privacy_blocked(exc.message)
            raise
