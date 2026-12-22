"""Tier 3 Cloud Vision Grounding fallback with Per-Monitor v2 DPI mapping & privacy gate."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import ctypes
import inspect
import io
import json
import logging
import math
import re
import sys
from collections.abc import Awaitable, Callable
from ctypes import wintypes
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal, Protocol

from sushi.body.safety import ExecutionRequest, SafetyError, SafetyGate, SafetyTier
from sushi.core.config import SushiConfig, validate_model_allowed
from sushi.core.privacy_guard import PrivacyRouterGuard
from sushi.core.router import ChatMessage, ImagePart, LLMRouter, TaskProfile

if TYPE_CHECKING:
    from sushi.body.consent_overlay import ConsentOverlayProtocol
    from sushi.body.user_control import UserControlMonitor
    from sushi.core.outbound_log import OutboundPayloadLog

logger = logging.getLogger(__name__)

_IS_WIN = sys.platform == "win32"
PW_RENDERFULLCONTENT = 2
DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
DEFAULT_MAX_EDGE_PX = 1280
DEFAULT_MAX_IMAGE_BYTES = 512 * 1024
DEFAULT_MIN_CONFIDENCE = 0.35

_SENSITIVE_WINDOW_RE = re.compile(
    r"(?:1password|bitwarden|keepass|credential\s+manager|windows\s+security|"
    r"registry\s+editor|regedit|\.env\b|passwords?|passphrase|incognito|inprivate|"
    r"lastpass|dashlane|authenticator|ssh-keygen)",
    re.IGNORECASE,
)
_FENCE_RE = re.compile(r"^```(?:json)?\s*\n?(.*?)\n?```$", re.DOTALL | re.IGNORECASE)

_GROUNDING_SYSTEM_PROMPT = (
    "You are a precise UI vision grounding module. Locate the requested UI element "
    "in the screenshot using normalized [0..1000] coordinates (origin top-left). "
    "Respond ONLY with strict JSON (no prose): "
    '{"found": true, "label": "<name>", "box_2d": [ymin, xmin, ymax, xmax], "confidence": 0.95} '
    'or {"found": false, "label": "<name>", "confidence": 0.0}.'
)

RegionActionMode = Literal["explain", "summarize", "translate", "click_act", "ask"]
VALID_REGION_ACTION_MODES: tuple[RegionActionMode, ...] = (
    "explain",
    "summarize",
    "translate",
    "click_act",
    "ask",
)

_REGION_SYSTEM_PROMPTS: dict[str, str] = {
    "explain": (
        "You are analyzing a user-selected screen region. Explain what is shown clearly, "
        "accurately, and concisely."
    ),
    "summarize": (
        "You are analyzing a user-selected screen region. Summarize the key information "
        "and structure shown in the region concisely."
    ),
    "translate": (
        "You are analyzing a user-selected screen region. Transcribe and translate all "
        "visible text accurately into the requested target language."
    ),
    "ask": (
        "You are analyzing a user-selected screen region. Answer the user's question "
        "based strictly on what is visible in the region."
    ),
}


class VisionPrivacyBlockedError(RuntimeError):
    """Raised fail-closed when target/foreground window matches sensitive secret/credential UI."""

    error_code = "VISION_PRIVACY_BLOCKED"

    def __init__(self, message: str) -> None:
        self.message = message
        super().__init__(f"[{self.error_code}] {message}")


class VisionStepLimitError(RuntimeError):
    """Raised when Tier 3 Vision loop exceeds `SUSHI_VISION_MAX_STEPS`."""

    error_code = "VISION_STEP_LIMIT_EXCEEDED"

    def __init__(self, steps_used: int, max_steps: int) -> None:
        self.steps_used = steps_used
        self.max_steps = max_steps
        self.message = (
            f"Tier 3 Vision grounding step limit exceeded ({steps_used}/{max_steps})."
        )
        super().__init__(f"[{self.error_code}] {self.message}")


class VisionGroundingError(RuntimeError):
    """Raised when screen capture, image bounding, or Vision JSON grounding fails."""

    error_code = "VISION_GROUNDING_FAILED"

    def __init__(self, message: str) -> None:
        self.message = message
        super().__init__(f"[{self.error_code}] {message}")


@dataclass(frozen=True, slots=True)
class CapturedFrame:
    """Bounded pixel capture metadata and base64-encoded image bytes."""

    mime_type: Literal["image/png", "image/jpeg"]
    data_b64: str
    width: int
    height: int
    left: int
    top: int
    capture_width: int
    capture_height: int
    dpi_scale: float = 1.0
    monitor_id: int = 1
    window_title: str = ""
    hwnd: int = 0


@dataclass(frozen=True, slots=True)
class ParsedVisionTarget:
    """Validated normalized [0..1000] bounding target extracted from VLM JSON."""

    label: str
    norm_x: float
    norm_y: float
    norm_width: float
    norm_height: float
    confidence: float


@dataclass(frozen=True, slots=True)
class VisionTarget:
    """Resolved physical desktop coordinates for a grounded UI element."""

    x: int
    y: int
    width: int
    height: int
    confidence: float
    label: str
    monitor_id: int = 1
    dpi_scale: float = 1.0


@dataclass(frozen=True, slots=True)
class VisionGroundingResult:
    """Result of a Tier 3 Vision ground-click-reverify step."""

    ok: bool
    target: VisionTarget | None
    before_b64: str
    after_b64: str | None
    steps_used: int
    verified_delta: bool
    error_code: str | None = None
    message: str = ""


@dataclass(frozen=True, slots=True)
class VisionRegionResult:
    """Result of analyzing or acting on a cropped screen region."""

    ok: bool
    action: RegionActionMode
    text: str
    provider: str = ""
    model: str = ""
    mime_type: Literal["image/png", "image/jpeg"] = "image/png"
    width: int = 0
    height: int = 0
    dpi_scale: float = 1.0
    target: VisionTarget | None = None
    grounding_result: VisionGroundingResult | None = None
    outbound_entry: dict[str, Any] | None = None
    error_code: str | None = None
    message: str = ""


class GdiCaptureBackendProtocol(Protocol):
    """Minimal Win32 GDI interface for PrintWindow capture and deterministic cleanup."""

    def is_iconic(self, hwnd: int) -> bool: ...

    def get_window_rect(self, hwnd: int) -> tuple[int, int, int, int]: ...

    def get_dpi_for_window(self, hwnd: int) -> int: ...

    def get_window_dc(self, hwnd: int) -> int: ...

    def release_dc(self, hwnd: int, hdc: int) -> int: ...

    def create_compatible_dc(self, hdc: int) -> int: ...

    def delete_dc(self, hdc: int) -> int: ...

    def create_compatible_bitmap(self, hdc: int, width: int, height: int) -> int: ...

    def select_object(self, hdc: int, obj: int) -> int: ...

    def delete_object(self, obj: int) -> int: ...

    def print_window(self, hwnd: int, hdc: int, flags: int) -> int: ...

    def read_bitmap_rgb(self, hdc: int, hbmp: int, width: int, height: int) -> bytes: ...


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


class _Win32GdiCaptureBackend:
    """Production Win32 ctypes PrintWindow capture backend (64-bit safe)."""

    def __init__(self) -> None:
        if not _IS_WIN:
            raise VisionGroundingError("Win32 GDI capture is only available on Windows.")
        self._u32 = ctypes.windll.user32
        self._g32 = ctypes.windll.gdi32
        self._u32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        self._u32.GetWindowRect.restype = wintypes.BOOL
        self._u32.IsIconic.argtypes = [wintypes.HWND]
        self._u32.IsIconic.restype = wintypes.BOOL
        self._u32.GetWindowDC.argtypes = [wintypes.HWND]
        self._u32.GetWindowDC.restype = wintypes.HDC
        self._u32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
        self._u32.ReleaseDC.restype = ctypes.c_int
        self._u32.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
        self._u32.PrintWindow.restype = wintypes.BOOL
        self._g32.CreateCompatibleDC.argtypes = [wintypes.HDC]
        self._g32.CreateCompatibleDC.restype = wintypes.HDC
        self._g32.DeleteDC.argtypes = [wintypes.HDC]
        self._g32.DeleteDC.restype = wintypes.BOOL
        self._g32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
        self._g32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
        self._g32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
        self._g32.SelectObject.restype = wintypes.HGDIOBJ
        self._g32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
        self._g32.DeleteObject.restype = wintypes.BOOL
        self._g32.GetDIBits.argtypes = [
            wintypes.HDC,
            wintypes.HBITMAP,
            wintypes.UINT,
            wintypes.UINT,
            ctypes.c_void_p,
            ctypes.POINTER(_BITMAPINFO),
            wintypes.UINT,
        ]
        self._g32.GetDIBits.restype = ctypes.c_int

    def is_iconic(self, hwnd: int) -> bool:
        return bool(self._u32.IsIconic(hwnd))

    def get_window_rect(self, hwnd: int) -> tuple[int, int, int, int]:
        rect = wintypes.RECT()
        if not self._u32.GetWindowRect(hwnd, ctypes.byref(rect)):
            raise VisionGroundingError(f"GetWindowRect failed for hwnd={hwnd}.")
        return (int(rect.left), int(rect.top), int(rect.right), int(rect.bottom))

    def get_dpi_for_window(self, hwnd: int) -> int:
        get_dpi = getattr(self._u32, "GetDpiForWindow", None)
        if get_dpi is None:
            return 96
        get_dpi.argtypes = [wintypes.HWND]
        get_dpi.restype = wintypes.UINT
        dpi = int(get_dpi(hwnd) or 96)
        return dpi if dpi > 0 else 96

    def get_window_dc(self, hwnd: int) -> int:
        return int(self._u32.GetWindowDC(hwnd) or 0)

    def release_dc(self, hwnd: int, hdc: int) -> int:
        return int(self._u32.ReleaseDC(hwnd, hdc))

    def create_compatible_dc(self, hdc: int) -> int:
        return int(self._g32.CreateCompatibleDC(hdc) or 0)

    def delete_dc(self, hdc: int) -> int:
        return int(self._g32.DeleteDC(hdc))

    def create_compatible_bitmap(self, hdc: int, width: int, height: int) -> int:
        return int(self._g32.CreateCompatibleBitmap(hdc, width, height) or 0)

    def select_object(self, hdc: int, obj: int) -> int:
        return int(self._g32.SelectObject(hdc, obj) or 0)

    def delete_object(self, obj: int) -> int:
        return int(self._g32.DeleteObject(obj))

    def print_window(self, hwnd: int, hdc: int, flags: int) -> int:
        return int(self._u32.PrintWindow(hwnd, hdc, flags))

    def read_bitmap_rgb(self, hdc: int, hbmp: int, width: int, height: int) -> bytes:
        bmi = _BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = width
        bmi.bmiHeader.biHeight = -height  # top-down DIB
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 24
        bmi.bmiHeader.biCompression = 0  # BI_RGB
        stride = ((width * 3 + 3) & ~3)
        buf = ctypes.create_string_buffer(stride * height)
        rows = int(self._g32.GetDIBits(hdc, hbmp, 0, height, buf, ctypes.byref(bmi), 0))
        if rows <= 0:
            raise VisionGroundingError("GetDIBits failed to read captured window bitmap.")
        row_bytes = width * 3
        rgb = bytearray(row_bytes * height)
        view = memoryview(buf)
        if stride == row_bytes:
            rgb[0::3] = view[2::3]
            rgb[1::3] = view[1::3]
            rgb[2::3] = view[0::3]
        else:
            for y in range(height):
                src_off = y * stride
                dst_off = y * row_bytes
                row_slice = view[src_off : src_off + row_bytes]
                rgb[dst_off : dst_off + row_bytes : 3] = row_slice[2::3]
                rgb[dst_off + 1 : dst_off + row_bytes : 3] = row_slice[1::3]
                rgb[dst_off + 2 : dst_off + row_bytes : 3] = row_slice[0::3]
        view.release()
        del buf
        return bytes(rgb)


def _query_monitor_dpi_scale(left: int, top: int) -> float:
    if not _IS_WIN:
        return 1.0
    try:
        u32 = ctypes.windll.user32
        get_sys_dpi = getattr(u32, "GetDpiForSystem", None)
        if get_sys_dpi is not None:
            get_sys_dpi.argtypes = []
            get_sys_dpi.restype = wintypes.UINT
            dpi = int(get_sys_dpi() or 96)
            return max(1.0, float(dpi) / 96.0)
    except OSError:
        pass
    del left, top
    return 1.0


def enable_per_monitor_v2_dpi(
    *, set_context_fn: Callable[[int], bool] | None = None
) -> bool:
    """Enable Win32 Per-Monitor v2 DPI awareness (`SetProcessDpiAwarenessContext(-4)`)."""
    if set_context_fn is not None:
        return bool(set_context_fn(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2))
    if not _IS_WIN:
        return False
    u32 = ctypes.windll.user32
    fn = getattr(u32, "SetProcessDpiAwarenessContext", None)
    if fn is None:
        return False
    fn.argtypes = [ctypes.c_ssize_t]
    fn.restype = wintypes.BOOL
    try:
        return bool(fn(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2))
    except OSError as exc:
        logger.debug("vision_grounding.dpi_awareness_skipped err=%s", exc)
        return False


def is_sensitive_window_title(title: str) -> bool:
    """Return True if `title` matches credential, secret, password, or private UI patterns."""
    return bool(title and _SENSITIVE_WINDOW_RE.search(title))


def assert_window_privacy_allowed(*titles: str) -> None:
    """Fail closed with `VISION_PRIVACY_BLOCKED` if any window title is sensitive."""
    for title in titles:
        cleaned = title.strip()
        if cleaned and is_sensitive_window_title(cleaned):
            raise VisionPrivacyBlockedError(
                f"Cloud Vision blocked for sensitive window title '{cleaned}'."
            )


def _invoke_app_trust_callback(
    fn: Callable[..., Any],
    *,
    window_title: str,
    process_name: str,
) -> bool:
    """Call `is_capture_allowed` or custom callback safely across flexible signatures."""
    sig = inspect.signature(fn)
    params = sig.parameters
    accepts_kwargs = any(
        p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
    )
    if accepts_kwargs or ("window_title" in params or "process_name" in params):
        kwargs: dict[str, Any] = {}
        if accepts_kwargs or "process_name" in params:
            kwargs["process_name"] = process_name
        if accepts_kwargs or "window_title" in params:
            kwargs["window_title"] = window_title
        return bool(fn(**kwargs))

    positional = [
        p
        for p in params.values()
        if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
    ]
    has_varargs = any(p.kind == inspect.Parameter.VAR_POSITIONAL for p in params.values())
    if has_varargs or len(positional) >= 2:
        return bool(fn(process_name or window_title, window_title))
    if len(positional) == 1:
        return bool(fn(process_name or window_title))
    return bool(fn())


def assert_app_trust_capture_allowed(
    app_trust: Any | None,
    *,
    window_title: str = "",
    process_name: str = "",
) -> None:
    """Fail closed with `VISION_PRIVACY_BLOCKED` if `app_trust` denies capture."""
    if app_trust is None:
        return
    if hasattr(app_trust, "is_capture_allowed") and callable(app_trust.is_capture_allowed):
        checker: Callable[..., Any] = app_trust.is_capture_allowed
    elif callable(app_trust):
        checker = app_trust
    else:
        raise VisionPrivacyBlockedError(
            "Invalid app_trust checker configured for screen capture; failing closed."
        )

    try:
        allowed = _invoke_app_trust_callback(
            checker,
            window_title=window_title,
            process_name=process_name,
        )
    except VisionPrivacyBlockedError:
        raise
    except Exception as exc:
        raise VisionPrivacyBlockedError(
            f"AppTrust capture check failed closed: {exc}"
        ) from exc

    if not allowed:
        target = process_name or window_title or "active window"
        raise VisionPrivacyBlockedError(
            f"Screen capture blocked by AppTrust policy for '{target}'."
        )


def assert_app_trust_action_allowed(
    app_trust: Any | None,
    *,
    window_title: str = "",
    process_name: str = "",
) -> bool:
    """Enforce `never_act` before clicking and return True if `always_ask` requires Red."""
    if app_trust is None:
        return False
    if hasattr(app_trust, "check_action_allowed") and callable(app_trust.check_action_allowed):
        app_trust.check_action_allowed(process_name=process_name, window_title=window_title)
    elif hasattr(app_trust, "is_action_allowed") and callable(app_trust.is_action_allowed):
        allowed = bool(
            app_trust.is_action_allowed(process_name=process_name, window_title=window_title)
        )
        if not allowed:
            from sushi.safety.app_trust import AppTrustActionBlockedError

            target = process_name or window_title or "active window"
            raise AppTrustActionBlockedError(
                f"GUI action blocked by AppTrust policy for '{target}'."
            )
    if hasattr(app_trust, "requires_red_approval") and callable(app_trust.requires_red_approval):
        return bool(
            app_trust.requires_red_approval(process_name=process_name, window_title=window_title)
        )
    return False


def _default_foreground_window_info() -> tuple[str, int]:
    if not _IS_WIN:
        return ("", 0)
    u32 = ctypes.windll.user32
    u32.GetForegroundWindow.argtypes = []
    u32.GetForegroundWindow.restype = wintypes.HWND
    u32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    u32.GetWindowTextLengthW.restype = ctypes.c_int
    u32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    u32.GetWindowTextW.restype = ctypes.c_int
    hwnd = int(u32.GetForegroundWindow() or 0)
    if hwnd <= 0:
        return ("", 0)
    length = int(u32.GetWindowTextLengthW(hwnd) or 0)
    if length <= 0:
        return ("", hwnd)
    buf = ctypes.create_unicode_buffer(length + 1)
    u32.GetWindowTextW(hwnd, buf, length + 1)
    return (buf.value.strip(), hwnd)


def _encode_rgb_bounded(
    rgb: bytes,
    width: int,
    height: int,
    *,
    max_edge_px: int = DEFAULT_MAX_EDGE_PX,
    max_bytes: int = DEFAULT_MAX_IMAGE_BYTES,
) -> tuple[Literal["image/png", "image/jpeg"], bytes, int, int]:
    """Lazy-import Pillow to downscale `<= max_edge_px` and cap encoded bytes `<= max_bytes`."""
    from PIL import Image

    Image.preinit()
    if "JPEG" not in Image.SAVE:
        import importlib

        from PIL import JpegImagePlugin

        importlib.reload(JpegImagePlugin)

    if width <= 0 or height <= 0:
        raise VisionGroundingError(f"Invalid capture dimensions {width}x{height}.")
    img = Image.frombytes("RGB", (width, height), rgb)
    resized_img: Image.Image | None = None
    try:
        active_img: Image.Image = img
        if max(width, height) > max_edge_px:
            scale = max_edge_px / float(max(width, height))
            new_w = max(1, int(round(width * scale)))
            new_h = max(1, int(round(height * scale)))
            resized_img = img.resize((new_w, new_h), Image.Resampling.LANCZOS)
            active_img = resized_img
        out_w, out_h = active_img.size

        for quality in (82, 68, 52, 38):
            with io.BytesIO() as buf:
                active_img.save(buf, format="JPEG", quality=quality, optimize=True)
                data = buf.getvalue()
            if len(data) <= max_bytes:
                return ("image/jpeg", data, out_w, out_h)
    finally:
        if resized_img is not None:
            resized_img.close()
        img.close()

    raise VisionGroundingError(
        f"Captured image exceeded max byte cap ({max_bytes} bytes) even after JPEG compression."
    )


def _ensure_pil_formats(image_mod: Any) -> None:
    image_mod.preinit()
    if "PNG" not in image_mod.SAVE:
        import importlib

        from PIL import PngImagePlugin

        importlib.reload(PngImagePlugin)
    if "JPEG" not in image_mod.SAVE:
        import importlib

        from PIL import JpegImagePlugin

        importlib.reload(JpegImagePlugin)


def _prepare_region_image_bytes(
    image_bytes: bytes,
    *,
    max_edge_px: int = DEFAULT_MAX_EDGE_PX,
    max_bytes: int = DEFAULT_MAX_IMAGE_BYTES,
) -> tuple[Literal["image/png", "image/jpeg"], bytes, int, int]:
    """Validate and bound cropped region image bytes, closing all PIL resources."""
    if not image_bytes:
        raise VisionGroundingError("Region image bytes cannot be empty.")
    if max_edge_px <= 0 or max_bytes <= 0:
        raise ValueError("max_edge_px and max_bytes must be positive.")

    from PIL import Image

    _ensure_pil_formats(Image)

    with Image.open(io.BytesIO(image_bytes)) as img:
        img.load()
        orig_w, orig_h = img.size
        if orig_w <= 0 or orig_h <= 0:
            raise VisionGroundingError(f"Invalid region dimensions {orig_w}x{orig_h}.")

        fmt = (img.format or "").upper()
        if (
            max(orig_w, orig_h) <= max_edge_px
            and len(image_bytes) <= max_bytes
            and fmt in {"PNG", "JPEG"}
        ):
            mime: Literal["image/png", "image/jpeg"] = (
                "image/jpeg" if fmt == "JPEG" else "image/png"
            )
            return (mime, image_bytes, orig_w, orig_h)

        resized_img: Image.Image | None = None
        rgb_img: Image.Image | None = None
        try:
            active_img: Image.Image = img
            if max(orig_w, orig_h) > max_edge_px:
                scale = max_edge_px / float(max(orig_w, orig_h))
                new_w = max(1, int(round(orig_w * scale)))
                new_h = max(1, int(round(orig_h * scale)))
                resized_img = img.resize((new_w, new_h), Image.Resampling.LANCZOS)
                active_img = resized_img
            out_w, out_h = active_img.size

            with io.BytesIO() as buf:
                active_img.save(buf, format="PNG", optimize=True)
                png_data = buf.getvalue()
            if len(png_data) <= max_bytes:
                return ("image/png", png_data, out_w, out_h)

            rgb_img = active_img.convert("RGB")
            rgb_bytes = rgb_img.tobytes()
        finally:
            if rgb_img is not None:
                rgb_img.close()
            if resized_img is not None:
                resized_img.close()

    return _encode_rgb_bounded(
        rgb_bytes,
        out_w,
        out_h,
        max_edge_px=max_edge_px,
        max_bytes=max_bytes,
    )


def build_region_prompt(
    action: RegionActionMode,
    *,
    prompt: str | None = None,
    target_language: str | None = None,
) -> tuple[str, str]:
    """Build deterministic `(system_prompt, user_prompt)` for a Screen-Region action mode."""
    if action not in VALID_REGION_ACTION_MODES:
        raise ValueError(
            f"Unsupported region action '{action}'. Expected one of {VALID_REGION_ACTION_MODES}."
        )

    cleaned_prompt = (prompt or "").strip()
    if action == "ask":
        if not cleaned_prompt:
            raise VisionGroundingError("Prompt is required for 'ask' region action.")
        return (_REGION_SYSTEM_PROMPTS["ask"], cleaned_prompt)

    if action == "translate":
        lang = (target_language or "").strip() or "English"
        base = f"Translate all visible text in this selected screen region into {lang}."
        if cleaned_prompt:
            base = f"{base} Additional instructions: {cleaned_prompt}"
        return (_REGION_SYSTEM_PROMPTS["translate"], base)

    if action == "explain":
        base = cleaned_prompt or (
            "Explain what is shown in this selected screen region clearly and concisely."
        )
        return (_REGION_SYSTEM_PROMPTS["explain"], base)

    if action == "summarize":
        base = cleaned_prompt or "Summarize the key points visible in this selected screen region."
        return (_REGION_SYSTEM_PROMPTS["summarize"], base)

    # click_act
    target_desc = cleaned_prompt or "the primary interactive target in this selected region"
    return (_GROUNDING_SYSTEM_PROMPT, f"Locate UI target: {target_desc}")


def map_normalized_point_to_physical(
    norm_x: float,
    norm_y: float,
    *,
    origin_left: int,
    origin_top: int,
    region_width: int,
    region_height: int,
    dpi_scale: float = 1.0,
    logical_coords: bool = False,
) -> tuple[int, int]:
    """Transform `[0..1000]` normalized coordinates to clamped physical desktop pixels."""
    if not (math.isfinite(norm_x) and math.isfinite(norm_y)):
        raise VisionGroundingError("Normalized coordinates must be finite numbers.")
    if not math.isfinite(dpi_scale) or dpi_scale <= 0.0:
        raise VisionGroundingError(f"Invalid DPI scale {dpi_scale}.")
    if region_width <= 0 or region_height <= 0:
        raise VisionGroundingError(
            f"Invalid capture region size {region_width}x{region_height}."
        )

    clamped_nx = max(0.0, min(1000.0, float(norm_x)))
    clamped_ny = max(0.0, min(1000.0, float(norm_y)))

    if logical_coords:
        eff_left = round(origin_left * dpi_scale)
        eff_top = round(origin_top * dpi_scale)
        eff_w = max(1, round(region_width * dpi_scale))
        eff_h = max(1, round(region_height * dpi_scale))
    else:
        eff_left = int(origin_left)
        eff_top = int(origin_top)
        eff_w = int(region_width)
        eff_h = int(region_height)

    px = eff_left + round((clamped_nx / 1000.0) * eff_w)
    py = eff_top + round((clamped_ny / 1000.0) * eff_h)

    max_x = eff_left + max(0, eff_w - 1)
    max_y = eff_top + max(0, eff_h - 1)
    return (max(eff_left, min(max_x, px)), max(eff_top, min(max_y, py)))


def _require_finite_coord(value: Any, *, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise VisionGroundingError(f"Vision JSON coordinate '{name}' must be numeric.")
    fval = float(value)
    if not math.isfinite(fval):
        raise VisionGroundingError(f"Vision JSON coordinate '{name}' is non-finite.")
    if not (0.0 <= fval <= 1000.0):
        raise VisionGroundingError(
            f"Vision JSON coordinate '{name}={fval}' is out of [0, 1000] bounds."
        )
    return fval


def parse_vision_target_json(
    raw_text: str,
    *,
    min_confidence: float = DEFAULT_MIN_CONFIDENCE,
) -> ParsedVisionTarget:
    """Strictly parse Vision grounding JSON and reject malformed or OOB coordinates."""
    stripped = raw_text.strip()
    fence_match = _FENCE_RE.fullmatch(stripped)
    if fence_match:
        stripped = fence_match.group(1).strip()
    try:
        parsed = json.loads(stripped)
    except ValueError as exc:
        raise VisionGroundingError(f"Malformed Vision JSON response: {exc}") from exc

    if not isinstance(parsed, dict):
        raise VisionGroundingError("Vision response must be a JSON object.")

    if parsed.get("found") is False:
        raise VisionGroundingError("Vision model reported target element not found.")

    raw_conf = parsed.get("confidence", 0.8)
    if isinstance(raw_conf, bool) or not isinstance(raw_conf, (int, float)):
        raise VisionGroundingError("Vision confidence must be numeric.")
    confidence = float(raw_conf)
    if not math.isfinite(confidence) or not (0.0 <= confidence <= 1.0):
        raise VisionGroundingError(f"Invalid Vision confidence '{raw_conf}'.")
    if confidence < min_confidence:
        raise VisionGroundingError(
            f"Vision confidence {confidence:.2f} below minimum threshold {min_confidence:.2f}."
        )

    label = str(parsed.get("label") or "target").strip() or "target"
    box_2d = parsed.get("box_2d")
    if box_2d is not None:
        if not isinstance(box_2d, list) or len(box_2d) != 4:
            raise VisionGroundingError(
                "Vision 'box_2d' must be a 4-element [ymin, xmin, ymax, xmax] list."
            )
        ymin = _require_finite_coord(box_2d[0], name="ymin")
        xmin = _require_finite_coord(box_2d[1], name="xmin")
        ymax = _require_finite_coord(box_2d[2], name="ymax")
        xmax = _require_finite_coord(box_2d[3], name="xmax")
        if ymin >= ymax or xmin >= xmax:
            raise VisionGroundingError(
                f"Vision 'box_2d' has inverted or empty bounds: {box_2d}."
            )
        return ParsedVisionTarget(
            label=label,
            norm_x=(xmin + xmax) / 2.0,
            norm_y=(ymin + ymax) / 2.0,
            norm_width=xmax - xmin,
            norm_height=ymax - ymin,
            confidence=confidence,
        )

    if "x" in parsed and "y" in parsed:
        nx = _require_finite_coord(parsed["x"], name="x")
        ny = _require_finite_coord(parsed["y"], name="y")
        raw_w = parsed.get("width", 20.0)
        raw_h = parsed.get("height", 20.0)
        nw = _require_finite_coord(raw_w, name="width")
        nh = _require_finite_coord(raw_h, name="height")
        return ParsedVisionTarget(
            label=label,
            norm_x=nx,
            norm_y=ny,
            norm_width=nw,
            norm_height=nh,
            confidence=confidence,
        )

    raise VisionGroundingError("Vision JSON missing 'box_2d' or 'x'/'y' coordinates.")


def _default_win32_mouse_click(x: int, y: int) -> None:
    if not _IS_WIN:
        raise VisionGroundingError("Win32 mouse click requires Windows.")
    from sushi.body.os_primitives import OSPrimitiveError, click_mouse_win32

    try:
        click_mouse_win32(int(x), int(y))
    except OSPrimitiveError as exc:
        raise VisionGroundingError(str(exc)) from exc


async def execute_region_analysis(
    image_bytes: bytes,
    *,
    router: LLMRouter,
    action: RegionActionMode = "explain",
    prompt: str | None = None,
    target_language: str | None = None,
    window_title: str = "",
    process_name: str = "",
    hwnd: int = 0,
    dpi_scale: float = 1.0,
    profile: TaskProfile = TaskProfile.FAST,
    model_override: str | None = None,
    privacy_guard: PrivacyRouterGuard | None = None,
    app_trust: Any | None = None,
    outbound_log: OutboundPayloadLog | None = None,
    max_edge_px: int = DEFAULT_MAX_EDGE_PX,
    max_bytes: int = DEFAULT_MAX_IMAGE_BYTES,
) -> VisionRegionResult:
    """Analyze a cropped screen region using Cloud Vision with privacy checks & outbound logging."""
    if action == "click_act":
        raise VisionGroundingError(
            "click_act requires VisionGroundingEngine.act_on_region with SafetyGate enforcement."
        )
    if model_override:
        validate_model_allowed(model_override)

    guard = privacy_guard or PrivacyRouterGuard()
    assert_window_privacy_allowed(window_title, process_name)
    for field_val in (window_title, process_name, prompt or "", target_language or ""):
        if field_val.strip():
            scan = guard.scan_text(field_val)
            if scan.sensitive:
                cats = ", ".join(scan.categories) if scan.categories else "sensitive"
                raise VisionPrivacyBlockedError(
                    f"Screen-region dispatch blocked by PrivacyRouterGuard ({cats})."
                )
    assert_app_trust_capture_allowed(
        app_trust,
        window_title=window_title,
        process_name=process_name,
    )

    sys_prompt, user_prompt = build_region_prompt(
        action,
        prompt=prompt,
        target_language=target_language,
    )
    mime_type, prepared_bytes, out_w, out_h = _prepare_region_image_bytes(
        image_bytes,
        max_edge_px=max_edge_px,
        max_bytes=max_bytes,
    )
    data_b64 = base64.b64encode(prepared_bytes).decode("ascii")
    messages = [
        ChatMessage(role="system", content=sys_prompt),
        ChatMessage(
            role="user",
            content=user_prompt,
            has_image=True,
            images=(ImagePart(mime_type=mime_type, data_b64=data_b64, detail="high"),),
        ),
    ]
    response = await router.complete(
        messages,
        profile=profile,
        model_override=model_override,
        exclude_providers=("bedrock", "groq", "nvidia_nim", "cloudflare"),
        requires_vision=True,
    )
    outbound_entry: dict[str, Any] | None = None
    if outbound_log is not None:
        outbound_entry = outbound_log.record(
            provider=response.provider,
            model=response.model,
            role=f"vision_region_{action}",
            execution_mode="region_action",
            private_mode=False,
            private_app_hwnd=hwnd or None,
            masked_apps=(window_title,) if window_title else (),
            prompt_summary=user_prompt,
            image_bytes=prepared_bytes,
            image_format="jpeg" if mime_type == "image/jpeg" else "png",
            source_app=process_name,
        )
    return VisionRegionResult(
        ok=True,
        action=action,
        text=response.text.strip(),
        provider=response.provider,
        model=response.model,
        mime_type=mime_type,
        width=out_w,
        height=out_h,
        dpi_scale=dpi_scale,
        outbound_entry=outbound_entry,
        message=f"Region {action} completed via {response.provider}/{response.model}.",
    )


class VisionGroundingEngine:
    """Tier 3 Cloud Vision grounding with DPI mapping, privacy gate, and re-verification."""

    def __init__(
        self,
        *,
        config: SushiConfig,
        router: LLMRouter,
        gdi_backend: GdiCaptureBackendProtocol | None = None,
        image_encoder: (
            Callable[..., tuple[Literal["image/png", "image/jpeg"], bytes, int, int]] | None
        ) = None,
        capture_fn: Callable[..., CapturedFrame] | None = None,
        click_fn: Callable[[int, int], Awaitable[None] | None] | None = None,
        dpi_awareness_fn: Callable[[], bool] | None = None,
        foreground_title_fn: Callable[[], tuple[str, int]] | None = None,
        safety_gate: SafetyGate | None = None,
        consent_overlay: ConsentOverlayProtocol | None = None,
        user_control_monitor: UserControlMonitor | None = None,
        amber_countdown_s: float | None = None,
        max_edge_px: int = DEFAULT_MAX_EDGE_PX,
        max_image_bytes: int = DEFAULT_MAX_IMAGE_BYTES,
        outbound_log: OutboundPayloadLog | None = None,
        privacy_guard: PrivacyRouterGuard | None = None,
        app_trust: Any | None = None,
    ) -> None:
        self._config = config
        self._router = router
        self._gdi_backend = gdi_backend
        self._image_encoder = image_encoder or _encode_rgb_bounded
        self._capture_fn = capture_fn
        self._click_fn = click_fn
        self._dpi_awareness_fn = dpi_awareness_fn or enable_per_monitor_v2_dpi
        self._foreground_title_fn = foreground_title_fn or _default_foreground_window_info
        self._safety_gate = safety_gate
        self._consent_overlay = consent_overlay
        self._user_control_monitor = user_control_monitor
        self._amber_countdown_s = float(
            config.amber_countdown_s if amber_countdown_s is None else amber_countdown_s
        )
        self._max_edge_px = max_edge_px
        self._max_image_bytes = max_image_bytes
        self._outbound_log = outbound_log
        self._privacy_guard = privacy_guard or PrivacyRouterGuard()
        self._app_trust = app_trust
        self._steps_used = 0
        self._dpi_initialized = False
        self._dpi_awareness_ok = True

    @property
    def steps_used(self) -> int:
        """Number of Tier 3 Vision actuation steps executed in this engine lifecycle."""
        return self._steps_used

    def reset_steps(self) -> None:
        """Reset step counter at task boundary."""
        self._steps_used = 0

    def _ensure_dpi(self) -> None:
        if not self._dpi_initialized:
            ok = bool(self._dpi_awareness_fn())
            self._dpi_awareness_ok = ok
            if not ok and _IS_WIN:
                logger.warning("vision_grounding.dpi_awareness_unavailable_falling_back")
            self._dpi_initialized = True

    def _check_privacy(
        self,
        window_title: str,
        *,
        process_name: str = "",
        app_trust: Any | None = None,
    ) -> tuple[str, int]:
        fg_title, fg_hwnd = self._foreground_title_fn()
        assert_window_privacy_allowed(window_title, fg_title, process_name)
        for text_val in (window_title, fg_title, process_name):
            if text_val.strip() and self._privacy_guard.scan_text(text_val).sensitive:
                raise VisionPrivacyBlockedError(
                    f"Cloud Vision blocked for sensitive context '{text_val.strip()}'."
                )
        eff_trust = app_trust if app_trust is not None else self._app_trust
        if eff_trust is not None:
            assert_app_trust_capture_allowed(
                eff_trust,
                window_title=window_title or fg_title,
                process_name=process_name,
            )
            if (
                fg_title
                and fg_title != window_title
                and fg_title
                not in {"Sushi Pill", "Sushi Tray", "Sushi Circle Overlay", "Sushi Circle Prompt"}
            ):
                assert_app_trust_capture_allowed(
                    eff_trust,
                    window_title=fg_title,
                    process_name=process_name,
                )
        return (fg_title, fg_hwnd)

    def _finalize_frame(
        self,
        rgb: bytes,
        cap_w: int,
        cap_h: int,
        *,
        left: int,
        top: int,
        dpi_scale: float,
        monitor_id: int,
        window_title: str,
        hwnd: int,
    ) -> CapturedFrame:
        mime_type, raw_bytes, out_w, out_h = self._image_encoder(
            rgb,
            cap_w,
            cap_h,
            max_edge_px=self._max_edge_px,
            max_bytes=self._max_image_bytes,
        )
        if len(raw_bytes) > self._max_image_bytes:
            raise VisionGroundingError(
                f"Encoded capture ({len(raw_bytes)} bytes) exceeds "
                f"byte cap ({self._max_image_bytes})."
            )
        return CapturedFrame(
            mime_type=mime_type,
            data_b64=base64.b64encode(raw_bytes).decode("ascii"),
            width=out_w,
            height=out_h,
            left=left,
            top=top,
            capture_width=cap_w,
            capture_height=cap_h,
            dpi_scale=dpi_scale,
            monitor_id=monitor_id,
            window_title=window_title,
            hwnd=hwnd,
        )

    def _capture_hwnd_gdi(self, hwnd: int, window_title: str) -> CapturedFrame:
        backend = self._gdi_backend
        if backend is None:
            backend = _Win32GdiCaptureBackend()

        is_iconic_fn = getattr(backend, "is_iconic", None)
        if callable(is_iconic_fn) and is_iconic_fn(hwnd):
            raise VisionGroundingError(
                f"Window hwnd={hwnd} is minimized (iconic); cannot capture pixels safely."
            )

        left, top, right, bottom = backend.get_window_rect(hwnd)
        if right <= left or bottom <= top or (left <= -32000 and top <= -32000):
            raise VisionGroundingError(
                f"Window hwnd={hwnd} has minimized or empty bounds {(left, top, right, bottom)}."
            )
        cap_w = max(1, right - left)
        cap_h = max(1, bottom - top)
        dpi = backend.get_dpi_for_window(hwnd)
        dpi_scale = max(1.0, float(dpi) / 96.0)

        hdc_win = 0
        hdc_mem = 0
        hbmp = 0
        old_obj = 0
        try:
            hdc_win = backend.get_window_dc(hwnd)
            if not hdc_win:
                raise VisionGroundingError(f"GetWindowDC failed for hwnd={hwnd}.")
            hdc_mem = backend.create_compatible_dc(hdc_win)
            if not hdc_mem:
                raise VisionGroundingError(f"CreateCompatibleDC failed for hwnd={hwnd}.")
            hbmp = backend.create_compatible_bitmap(hdc_win, cap_w, cap_h)
            if not hbmp:
                raise VisionGroundingError(f"CreateCompatibleBitmap failed for hwnd={hwnd}.")
            old_obj = backend.select_object(hdc_mem, hbmp)
            ok = backend.print_window(hwnd, hdc_mem, PW_RENDERFULLCONTENT)
            if not ok:
                raise VisionGroundingError(f"PrintWindow failed for hwnd={hwnd}.")
            rgb = backend.read_bitmap_rgb(hdc_mem, hbmp, cap_w, cap_h)
        finally:
            if hdc_mem and old_obj:
                backend.select_object(hdc_mem, old_obj)
            if hbmp:
                backend.delete_object(hbmp)
            if hdc_mem:
                backend.delete_dc(hdc_mem)
            if hdc_win:
                backend.release_dc(hwnd, hdc_win)

        return self._finalize_frame(
            rgb,
            cap_w,
            cap_h,
            left=left,
            top=top,
            dpi_scale=dpi_scale,
            monitor_id=1,
            window_title=window_title,
            hwnd=hwnd,
        )

    def _capture_monitor_mss(self, monitor_id: int, window_title: str) -> CapturedFrame:
        import mss

        with mss.mss() as sct:
            monitors = sct.monitors
            if monitor_id < 0 or monitor_id >= len(monitors):
                max_idx = max(0, len(monitors) - 1)
                raise VisionGroundingError(
                    f"Invalid monitor_id={monitor_id}; available monitors=0..{max_idx}."
                )
            mon = monitors[monitor_id]
            shot = sct.grab(mon)
            cap_w = int(shot.width)
            cap_h = int(shot.height)
            left = int(mon.get("left", 0))
            top = int(mon.get("top", 0))
            rgb = bytes(shot.rgb)

        dpi_scale = _query_monitor_dpi_scale(left, top)
        return self._finalize_frame(
            rgb,
            cap_w,
            cap_h,
            left=left,
            top=top,
            dpi_scale=dpi_scale,
            monitor_id=monitor_id,
            window_title=window_title,
            hwnd=0,
        )

    def capture(
        self,
        *,
        hwnd: int | None = None,
        window_title: str = "",
        monitor_id: int = 1,
    ) -> CapturedFrame:
        """Capture bounded window/screen pixels after enforcing privacy & Per-Monitor v2 DPI."""
        fg_title, fg_hwnd = self._check_privacy(window_title)
        self._ensure_dpi()
        eff_title = window_title or fg_title
        eff_hwnd = hwnd if (hwnd is not None and hwnd > 0) else fg_hwnd

        if self._capture_fn is not None:
            return self._capture_fn(
                hwnd=eff_hwnd, window_title=eff_title, monitor_id=monitor_id
            )
        if eff_hwnd > 0 and (self._gdi_backend is not None or _IS_WIN):
            return self._capture_hwnd_gdi(eff_hwnd, eff_title)
        return self._capture_monitor_mss(monitor_id, eff_title)

    async def ground_target(
        self,
        instruction: str,
        *,
        frame: CapturedFrame | None = None,
        hwnd: int | None = None,
        window_title: str = "",
        monitor_id: int = 1,
        profile: TaskProfile = TaskProfile.FAST,
        model_override: str | None = None,
    ) -> tuple[VisionTarget, CapturedFrame]:
        """Resolve a target element to physical coordinates using free-tier Cloud Vision."""
        if model_override:
            validate_model_allowed(model_override)
        self._check_privacy(window_title)

        captured = frame or self.capture(
            hwnd=hwnd, window_title=window_title, monitor_id=monitor_id
        )
        messages = [
            ChatMessage(role="system", content=_GROUNDING_SYSTEM_PROMPT),
            ChatMessage(
                role="user",
                content=f"Locate UI target: {instruction}",
                has_image=True,
                images=(ImagePart(mime_type=captured.mime_type, data_b64=captured.data_b64),),
            ),
        ]
        response = await self._router.complete(
            messages,
            profile=profile,
            model_override=model_override,
            exclude_providers=("bedrock", "groq", "nvidia_nim", "cloudflare"),
            requires_vision=True,
        )
        parsed = parse_vision_target_json(response.text)
        phys_x, phys_y = map_normalized_point_to_physical(
            parsed.norm_x,
            parsed.norm_y,
            origin_left=captured.left,
            origin_top=captured.top,
            region_width=captured.capture_width,
            region_height=captured.capture_height,
            dpi_scale=captured.dpi_scale,
            logical_coords=False,
        )
        box_w = max(1, round((parsed.norm_width / 1000.0) * captured.capture_width))
        box_h = max(1, round((parsed.norm_height / 1000.0) * captured.capture_height))
        target = VisionTarget(
            x=phys_x,
            y=phys_y,
            width=box_w,
            height=box_h,
            confidence=parsed.confidence,
            label=parsed.label,
            monitor_id=captured.monitor_id,
            dpi_scale=captured.dpi_scale,
        )
        return (target, captured)

    async def ground_and_act(
        self,
        instruction: str,
        *,
        hwnd: int | None = None,
        window_title: str = "",
        monitor_id: int = 1,
        profile: TaskProfile = TaskProfile.FAST,
        model_override: str | None = None,
        session_id: str = "default",
    ) -> VisionGroundingResult:
        """Capture `before`, gate & click grounded target, re-capture `after`, and verify delta."""
        if model_override:
            validate_model_allowed(model_override)
        self._check_privacy(window_title)

        max_steps = self._config.vision_max_steps
        if self._steps_used >= max_steps:
            raise VisionStepLimitError(self._steps_used, max_steps)

        before = self.capture(hwnd=hwnd, window_title=window_title, monitor_id=monitor_id)
        target, _ = await self.ground_target(
            instruction,
            frame=before,
            hwnd=hwnd,
            window_title=window_title,
            monitor_id=monitor_id,
            profile=profile,
            model_override=model_override,
        )

        await self._gate_and_click_target(
            target,
            window_title=window_title or before.window_title,
            hwnd=before.hwnd,
            session_id=session_id,
        )

        after = self.capture(hwnd=hwnd, window_title=window_title, monitor_id=monitor_id)
        verified_delta = after.data_b64 != before.data_b64
        return VisionGroundingResult(
            ok=verified_delta,
            target=target,
            before_b64=before.data_b64,
            after_b64=after.data_b64,
            steps_used=self._steps_used,
            verified_delta=verified_delta,
            error_code=None if verified_delta else "VISION_NO_UI_DELTA",
            message=(
                f"Clicked '{target.label}' at ({target.x}, {target.y}) with verified UI delta."
                if verified_delta
                else f"Clicked '{target.label}' at ({target.x}, {target.y}); no UI pixel delta."
            ),
        )

    async def _gate_and_click_target(
        self,
        target: VisionTarget,
        *,
        window_title: str,
        hwnd: int,
        session_id: str,
        process_name: str = "",
        app_trust: Any | None = None,
        requires_red: bool = False,
    ) -> None:
        eff_trust = (
            app_trust
            if app_trust is not None
            else (
                self._app_trust
                if self._app_trust is not None
                else getattr(self._safety_gate, "app_trust", None)
            )
        )
        if assert_app_trust_action_allowed(
            eff_trust,
            window_title=window_title,
            process_name=process_name,
        ):
            requires_red = True

        req = ExecutionRequest(
            tool_name="vision_click",
            tier_level=3,
            args={
                "label": target.label,
                "window_title": window_title,
                "process_name": process_name,
                "x": target.x,
                "y": target.y,
                "hwnd": hwnd,
            },
            session_id=session_id,
            source="vision_grounding",
            summary=f"Tier 3 Vision click '{target.label}' at ({target.x}, {target.y})",
        )

        async def _perform_click() -> None:
            with (
                self._user_control_monitor.suppress_synthetic_input(
                    next_cursor=(target.x, target.y)
                )
                if self._user_control_monitor is not None
                else contextlib.nullcontext()
            ):
                if self._click_fn is None:
                    await asyncio.to_thread(_default_win32_mouse_click, target.x, target.y)
                else:
                    res = self._click_fn(target.x, target.y)
                    if inspect.isawaitable(res):
                        await res

        if self._safety_gate is not None:
            await self._safety_gate.gate_and_execute(
                req,
                _perform_click,
                countdown_s=self._amber_countdown_s,
                min_tier=SafetyTier.RED if requires_red else None,
                consent_overlay=self._consent_overlay,
                user_control_monitor=self._user_control_monitor,
            )
        else:
            req_tier = SafetyGate.classify_request(req)
            if self._click_fn is None or req_tier == SafetyTier.RED or requires_red:
                raise SafetyError(
                    "SAFETY_GATE_REQUIRED",
                    "Tier 3 Vision hardware or Red-tier clicks require an active SafetyGate.",
                )
            if self._user_control_monitor is not None:
                ev = await self._user_control_monitor.poll_once()
                if ev is not None:
                    from sushi.body.user_control import UserControlInterruptError

                    raise UserControlInterruptError(
                        f"USER_CONTROL_TAKEN ({ev.reason}) aborted Vision click.",
                        event=ev,
                    )
            await _perform_click()

        self._steps_used += 1

    async def analyze_region(
        self,
        image_bytes: bytes,
        *,
        action: RegionActionMode = "explain",
        prompt: str | None = None,
        target_language: str | None = None,
        window_title: str = "",
        process_name: str = "",
        hwnd: int = 0,
        bbox: tuple[int, int, int, int] | None = None,
        dpi_scale: float = 1.0,
        logical_coords: bool = False,
        profile: TaskProfile = TaskProfile.FAST,
        model_override: str | None = None,
        session_id: str = "default",
        app_trust: Any | None = None,
        outbound_log: OutboundPayloadLog | None = None,
    ) -> VisionRegionResult:
        """Analyze or act on a cropped DPI-scaled PNG region with privacy & outbound logging."""
        if action not in VALID_REGION_ACTION_MODES:
            raise ValueError(
                f"Unsupported region action '{action}'. "
                f"Expected one of {VALID_REGION_ACTION_MODES}."
            )
        if action == "click_act":
            return await self.act_on_region(
                image_bytes,
                prompt=prompt,
                window_title=window_title,
                process_name=process_name,
                hwnd=hwnd,
                bbox=bbox,
                dpi_scale=dpi_scale,
                logical_coords=logical_coords,
                profile=profile,
                model_override=model_override,
                session_id=session_id,
                app_trust=app_trust,
                outbound_log=outbound_log,
            )

        fg_title, fg_hwnd = self._check_privacy(
            window_title,
            process_name=process_name,
            app_trust=app_trust,
        )
        eff_title = window_title or fg_title
        eff_hwnd = hwnd if hwnd > 0 else fg_hwnd
        eff_log = outbound_log if outbound_log is not None else self._outbound_log
        eff_trust = app_trust if app_trust is not None else self._app_trust

        return await execute_region_analysis(
            image_bytes,
            router=self._router,
            action=action,
            prompt=prompt,
            target_language=target_language,
            window_title=eff_title,
            process_name=process_name,
            hwnd=eff_hwnd,
            dpi_scale=dpi_scale,
            profile=profile,
            model_override=model_override,
            privacy_guard=self._privacy_guard,
            app_trust=eff_trust,
            outbound_log=eff_log,
            max_edge_px=self._max_edge_px,
            max_bytes=self._max_image_bytes,
        )

    async def act_on_region(
        self,
        image_bytes: bytes,
        *,
        prompt: str | None = None,
        window_title: str = "",
        process_name: str = "",
        hwnd: int = 0,
        bbox: tuple[int, int, int, int] | None = None,
        dpi_scale: float = 1.0,
        logical_coords: bool = False,
        profile: TaskProfile = TaskProfile.FAST,
        model_override: str | None = None,
        session_id: str = "default",
        app_trust: Any | None = None,
        outbound_log: OutboundPayloadLog | None = None,
    ) -> VisionRegionResult:
        """Ground a target inside a cropped region, map DPI coords, and click via SafetyGate."""
        if model_override:
            validate_model_allowed(model_override)
        fg_title, fg_hwnd = self._check_privacy(
            window_title,
            process_name=process_name,
            app_trust=app_trust,
        )
        eff_title = window_title or fg_title
        eff_hwnd = hwnd if hwnd > 0 else fg_hwnd
        eff_trust = (
            app_trust
            if app_trust is not None
            else (
                self._app_trust
                if self._app_trust is not None
                else getattr(self._safety_gate, "app_trust", None)
            )
        )
        requires_red = assert_app_trust_action_allowed(
            eff_trust,
            window_title=eff_title,
            process_name=process_name,
        )

        if prompt and self._privacy_guard.scan_text(prompt).sensitive:
            raise VisionPrivacyBlockedError(
                "Screen-region action blocked by PrivacyRouterGuard."
            )

        max_steps = self._config.vision_max_steps
        if self._steps_used >= max_steps:
            raise VisionStepLimitError(self._steps_used, max_steps)

        self._ensure_dpi()
        sys_prompt, user_prompt = build_region_prompt("click_act", prompt=prompt)
        mime_type, prepared_bytes, out_w, out_h = _prepare_region_image_bytes(
            image_bytes,
            max_edge_px=self._max_edge_px,
            max_bytes=self._max_image_bytes,
        )
        data_b64 = base64.b64encode(prepared_bytes).decode("ascii")
        messages = [
            ChatMessage(role="system", content=sys_prompt),
            ChatMessage(
                role="user",
                content=user_prompt,
                has_image=True,
                images=(ImagePart(mime_type=mime_type, data_b64=data_b64, detail="high"),),
            ),
        ]
        response = await self._router.complete(
            messages,
            profile=profile,
            model_override=model_override,
            exclude_providers=("bedrock", "groq", "nvidia_nim", "cloudflare"),
            requires_vision=True,
        )

        eff_log = outbound_log if outbound_log is not None else self._outbound_log
        outbound_entry: dict[str, Any] | None = None
        if eff_log is not None:
            outbound_entry = eff_log.record(
                provider=response.provider,
                model=response.model,
                role="vision_region_click_act",
                execution_mode="region_action",
                private_mode=False,
                private_app_hwnd=eff_hwnd or None,
                masked_apps=(eff_title,) if eff_title else (),
                prompt_summary=user_prompt,
                image_bytes=prepared_bytes,
                image_format="jpeg" if mime_type == "image/jpeg" else "png",
            )

        parsed = parse_vision_target_json(response.text)
        if bbox is not None:
            x1, y1, x2, y2 = bbox
            origin_left = min(x1, x2)
            origin_top = min(y1, y2)
            region_w = max(1, abs(x2 - x1))
            region_h = max(1, abs(y2 - y1))
        else:
            origin_left, origin_top = 0, 0
            region_w, region_h = out_w, out_h

        phys_x, phys_y = map_normalized_point_to_physical(
            parsed.norm_x,
            parsed.norm_y,
            origin_left=origin_left,
            origin_top=origin_top,
            region_width=region_w,
            region_height=region_h,
            dpi_scale=dpi_scale,
            logical_coords=logical_coords,
        )
        eff_region_w = max(1, round(region_w * dpi_scale)) if logical_coords else region_w
        eff_region_h = max(1, round(region_h * dpi_scale)) if logical_coords else region_h
        box_w = max(1, round((parsed.norm_width / 1000.0) * eff_region_w))
        box_h = max(1, round((parsed.norm_height / 1000.0) * eff_region_h))
        target = VisionTarget(
            x=phys_x,
            y=phys_y,
            width=box_w,
            height=box_h,
            confidence=parsed.confidence,
            label=parsed.label,
            monitor_id=1,
            dpi_scale=dpi_scale,
        )
        await self._gate_and_click_target(
            target,
            window_title=eff_title,
            hwnd=eff_hwnd,
            session_id=session_id,
            process_name=process_name,
            app_trust=eff_trust,
            requires_red=requires_red,
        )
        return VisionRegionResult(
            ok=True,
            action="click_act",
            text=f"Clicked '{target.label}' at ({target.x}, {target.y}).",
            provider=response.provider,
            model=response.model,
            mime_type=mime_type,
            width=out_w,
            height=out_h,
            dpi_scale=dpi_scale,
            target=target,
            outbound_entry=outbound_entry,
            message=f"Clicked '{target.label}' at ({target.x}, {target.y}).",
        )


def _is_lookup_empty_or_failed(result: Any) -> bool:
    if result is None or result is False:
        return True
    if isinstance(result, str):
        return not result.strip()
    if isinstance(result, (list, tuple, set)):
        return len(result) == 0
    if isinstance(result, dict):
        if result.get("ok") is False:
            return True
        for key in ("elements", "items", "nodes", "tree"):
            if key in result:
                val = result[key]
                if isinstance(val, (list, tuple, dict, str)) and len(val) == 0:
                    return True
        return len(result) == 0
    if hasattr(result, "ok") and getattr(result, "ok", None) is False:
        return True
    if hasattr(result, "output"):
        return _is_lookup_empty_or_failed(result.output)
    return False


async def pyramid_escalate_tier3(
    *,
    tier_lookup_fn: Callable[[], Awaitable[Any] | Any],
    instruction: str,
    vision_engine: VisionGroundingEngine,
    hwnd: int | None = None,
    window_title: str = "",
    monitor_id: int = 1,
) -> dict[str, Any]:
    """Run Tier 1/2 DOM/UIA lookup first; escalate to Tier 3 Vision ONLY on failure/empty tree."""
    try:
        raw = tier_lookup_fn()
        if inspect.isawaitable(raw):
            raw = await raw
    except Exception as exc:
        logger.info("vision_grounding.escalating_after_lookup_error err=%s", exc)
        raw = None

    if not _is_lookup_empty_or_failed(raw):
        return {"tier_used": "tier_1_2", "lookup_result": raw}

    vision_result = await vision_engine.ground_and_act(
        instruction,
        hwnd=hwnd,
        window_title=window_title,
        monitor_id=monitor_id,
    )
    return {"tier_used": "tier_3_vision", "vision_result": vision_result}
