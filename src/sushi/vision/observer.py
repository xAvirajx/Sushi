"""Unified Python vision observation service backed by Rust UIA + Set-of-Marks capture.

Zero eager imports of ``PIL``, ``mss``, ``cv2``, or ``torch``: heavy imaging libs load lazily
only when WebP transcoding, pure-Python fallback rendering, or frame-diff pixel decoding runs.
"""

from __future__ import annotations

import hashlib
import io
import logging
import os
import re
import time
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger(__name__)

REDACTED_VALUE = "[REDACTED]"
DEFAULT_UIA_TIMEOUT_MS = 150
DEFAULT_MAX_CONTROLS = 250

_CREDENTIAL_FIELD_KEYWORDS = (
    "password",
    "passwd",
    "passcode",
    "passphrase",
    "pin",
    "secret",
    "token",
    "api_key",
    "apikey",
    "api-key",
    "private key",
    "private_key",
    "cvv",
    "cvc",
    "otp",
    "2fa",
    "mfa",
    "credential",
    "recovery key",
    "seed phrase",
)

_SENSITIVE_WINDOW_VALUE_TYPES = frozenset({"Edit", "Document", "ComboBox", "Custom", "Text"})


@dataclass(frozen=True, slots=True)
class EncodingPreset:
    """High-resolution vision encoding configuration."""

    name: str
    image_format: str
    quality: int
    max_width: int
    max_height: int


ENCODING_PRESETS: dict[str, EncodingPreset] = {
    "png": EncodingPreset("png", "png", 90, 1920, 1080),
    "native_png": EncodingPreset("native_png", "png", 90, 1920, 1080),
    "webp": EncodingPreset("webp", "webp", 90, 1920, 1080),
    "high_webp": EncodingPreset("high_webp", "webp", 90, 1920, 1080),
    "jpeg": EncodingPreset("jpeg", "jpeg", 90, 1920, 1080),
    "high_jpeg": EncodingPreset("high_jpeg", "jpeg", 90, 1920, 1080),
    "1366x768": EncodingPreset("1366x768", "png", 90, 1366, 768),
    "compact_1366": EncodingPreset("compact_1366", "png", 90, 1366, 768),
    "laptop_1366": EncodingPreset("laptop_1366", "png", 90, 1366, 768),
}


@dataclass(frozen=True, slots=True)
class ActiveWindowMeta:
    """Metadata describing the target or active Win32 desktop window."""

    hwnd: int
    pid: int
    process_name: str
    title: str
    bbox_screen: tuple[int, int, int, int] = (0, 0, 0, 0)
    dpi_scale: float = 1.0


@dataclass(frozen=True, slots=True)
class UiaControlRecord:
    """Normalized representation of an extracted Windows UIA control."""

    id: int
    hwnd: int
    runtime_id: tuple[int, ...]
    name: str
    control_type: str
    automation_id: str
    class_name: str
    value: str | None
    bbox_screen: tuple[int, int, int, int]
    bbox_normalized: tuple[float, float, float, float]
    is_enabled: bool
    is_offscreen: bool
    is_password: bool
    supported_patterns: tuple[str, ...]
    has_keyboard_focus: bool = False

    def center(self) -> tuple[int, int]:
        """Return screen center point ``(x, y)`` of this control."""
        left, top, right, bottom = self.bbox_screen
        return ((left + right) // 2, (top + bottom) // 2)


@dataclass(frozen=True, slots=True)
class DesktopObservation:
    """Combined screen, Set-of-Marks, window metadata, DPI, and UIA control snapshot."""

    timestamp: float
    window: ActiveWindowMeta
    frame_hash: int
    frame_unchanged: bool
    raw_frame: bytes
    som_frame: bytes
    image_format: str
    width: int
    height: int
    source_width: int
    source_height: int
    origin_x: int
    origin_y: int
    dpi_scale: float
    controls: tuple[UiaControlRecord, ...]
    controls_text: str
    badge_rects: tuple[tuple[int, int, int, int, int], ...] = ()
    is_sensitive_window: bool = False
    privacy_redacted: bool = False
    masked_apps: tuple[str, ...] = ()
    redacted_password_count: int = 0

    def resolve_element_by_id(self, element_id: int) -> UiaControlRecord | None:
        """Fast sequential ID lookup matching SoM badges ``[1]``, ``[2]``, ..."""
        for ctrl in self.controls:
            if ctrl.id == element_id:
                return ctrl
        return None


@dataclass(frozen=True, slots=True)
class ZoomObservation:
    """1:1 native-pixel desktop crop with screen-space coordinate mapping helpers."""

    timestamp: float
    crop_x: int
    crop_y: int
    width: int
    height: int
    source_width: int
    source_height: int
    dpi_scale: float
    image_format: str
    frame_bytes: bytes
    raw_crop_bytes: bytes
    frame_hash: int
    controls: tuple[UiaControlRecord, ...]
    controls_text: str
    badge_rects: tuple[tuple[int, int, int, int, int], ...] = ()

    def map_local_to_screen(self, local_x: int, local_y: int) -> tuple[int, int]:
        """Map local crop pixels ``(local_x, local_y)`` back to screen space."""
        max_x = max(0, self.width - 1)
        max_y = max(0, self.height - 1)
        cx = min(max(0, int(local_x)), max_x)
        cy = min(max(0, int(local_y)), max_y)
        return (self.crop_x + cx, self.crop_y + cy)

    def map_normalized_to_screen(self, nx: float, ny: float) -> tuple[int, int]:
        """Map normalized crop coordinates ``[0.0, 1.0]`` back to physical screen pixels."""
        cn_x = min(max(0.0, float(nx)), 1.0)
        cn_y = min(max(0.0, float(ny)), 1.0)
        px = int(round(cn_x * float(self.width)))
        py = int(round(cn_y * float(self.height)))
        return (self.crop_x + px, self.crop_y + py)

    def map_local_bbox_to_screen(
        self,
        left: int,
        top: int,
        right: int,
        bottom: int,
    ) -> tuple[int, int, int, int]:
        """Shift a local crop bounding box back to physical screen coordinates."""
        return (
            self.crop_x + int(left),
            self.crop_y + int(top),
            self.crop_x + int(right),
            self.crop_y + int(bottom),
        )


@dataclass(frozen=True, slots=True)
class ControlValueDelta:
    """Post-action value change detected on a matched UIA control."""

    control_id: int
    runtime_id: tuple[int, ...]
    name: str
    control_type: str
    old_value: str | None
    new_value: str | None


@dataclass(frozen=True, slots=True)
class ObservationDiff:
    """Combined visual frame-diff and UIA structural/focus/value verification delta."""

    frame_diff_pct: float
    frame_hash_changed: bool
    window_changed: bool
    controls_added: tuple[UiaControlRecord, ...]
    controls_removed: tuple[UiaControlRecord, ...]
    focus_changed: bool
    prev_focused_control: UiaControlRecord | None
    curr_focused_control: UiaControlRecord | None
    value_changed: tuple[ControlValueDelta, ...]
    has_any_change: bool


def _rust_native_enabled() -> bool:
    flag = os.environ.get("SUSHI_DISABLE_RUST_NATIVE", "").strip().lower()
    return flag not in {"1", "true", "yes", "on"}


def _get_native_modules() -> tuple[Any, Any] | None:
    if not _rust_native_enabled():
        return None
    try:
        import sushi_native

        return (sushi_native.uia_tree, sushi_native.screen_streamer)
    except Exception:
        return None


def _is_sensitive_window(title: str) -> bool:
    if not title:
        return False
    from sushi.body.vision_grounding import is_sensitive_window_title

    return bool(is_sensitive_window_title(title))


def _is_excluded_window(win_info: ActiveWindowMeta, exclude_apps: Sequence[str]) -> bool:
    """Return True if *win_info* process_name or title matches any exclude pattern."""
    proc_low = (win_info.process_name or "").casefold()
    title_low = (win_info.title or "").casefold()
    for pat in exclude_apps:
        p = str(pat).strip().casefold()
        if not p:
            continue
        if (proc_low and p in proc_low) or (title_low and p in title_low):
            return True
    return False


def _raise_privacy_blocked(message: str) -> None:
    from sushi.body.vision_grounding import VisionPrivacyBlockedError

    raise VisionPrivacyBlockedError(message)


def _contains_token_py(haystack_low: str, token: str) -> bool:
    pattern = rf"(?<![a-z0-9]){re.escape(token)}(?![a-z0-9])"
    return bool(re.search(pattern, haystack_low))


def _is_credential_control_py(
    *,
    name: str,
    automation_id: str,
    class_name: str,
    control_type: str,
    window_title: str,
) -> bool:
    fields_low = (name.lower(), automation_id.lower(), class_name.lower())
    for kw in _CREDENTIAL_FIELD_KEYWORDS:
        if any(_contains_token_py(field, kw) for field in fields_low if field):
            return True
    return bool(
        control_type in _SENSITIVE_WINDOW_VALUE_TYPES and _is_sensitive_window(window_title)
    )


def _normalize_bbox_py(
    bbox: tuple[int, int, int, int],
    origin_x: int,
    origin_y: int,
    frame_w: int,
    frame_h: int,
) -> tuple[float, float, float, float]:
    if frame_w <= 0 or frame_h <= 0:
        return (0.0, 0.0, 0.0, 0.0)
    fw = float(frame_w)
    fh = float(frame_h)
    nx0 = min(max(float(bbox[0] - origin_x) / fw, 0.0), 1.0)
    ny0 = min(max(float(bbox[1] - origin_y) / fh, 0.0), 1.0)
    nx1 = min(max(float(bbox[2] - origin_x) / fw, 0.0), 1.0)
    ny1 = min(max(float(bbox[3] - origin_y) / fh, 0.0), 1.0)
    return (nx0, ny0, nx1, ny1)


def _coerce_control_record(
    raw: Any,
    *,
    origin_x: int = 0,
    origin_y: int = 0,
    frame_w: int = 0,
    frame_h: int = 0,
    window_title: str = "",
) -> UiaControlRecord:
    if isinstance(raw, UiaControlRecord):
        return raw

    def _dict_or_attr_get(k: str, default: Any = None) -> Any:
        if isinstance(raw, dict):
            return raw.get(k, default)
        return getattr(raw, k, default)

    get = _dict_or_attr_get

    cid = int(get("id", 0) or 0)
    hwnd = int(get("hwnd", 0) or 0)
    runtime_id = tuple(int(x) for x in (get("runtime_id", ()) or ()))
    name = str(get("name", "") or "")
    control_type = str(get("control_type", "Custom") or "Custom")
    automation_id = str(get("automation_id", "") or "")
    class_name = str(get("class_name", "") or "")
    raw_value = get("value", None)
    value_str: str | None = None if raw_value is None else str(raw_value)
    raw_bbox = get("bbox_screen", (0, 0, 0, 0)) or (0, 0, 0, 0)
    bbox_screen = (int(raw_bbox[0]), int(raw_bbox[1]), int(raw_bbox[2]), int(raw_bbox[3]))

    raw_norm = get("bbox_normalized", None)
    if raw_norm is not None:
        bbox_norm = (
            float(raw_norm[0]),
            float(raw_norm[1]),
            float(raw_norm[2]),
            float(raw_norm[3]),
        )
    elif frame_w > 0 and frame_h > 0:
        bbox_norm = _normalize_bbox_py(bbox_screen, origin_x, origin_y, frame_w, frame_h)
    else:
        bbox_norm = (0.0, 0.0, 0.0, 0.0)

    is_enabled = bool(get("is_enabled", True))
    is_offscreen = bool(get("is_offscreen", False))
    raw_pw = bool(get("is_password", False))
    supported_patterns = tuple(str(p) for p in (get("supported_patterns", ()) or ()))
    has_focus = bool(get("has_keyboard_focus", False))

    is_password = raw_pw or _is_credential_control_py(
        name=name,
        automation_id=automation_id,
        class_name=class_name,
        control_type=control_type,
        window_title=window_title,
    )
    if is_password:
        value_str = REDACTED_VALUE

    return UiaControlRecord(
        id=cid,
        hwnd=hwnd,
        runtime_id=runtime_id,
        name=name,
        control_type=control_type,
        automation_id=automation_id,
        class_name=class_name,
        value=value_str,
        bbox_screen=bbox_screen,
        bbox_normalized=bbox_norm,
        is_enabled=is_enabled,
        is_offscreen=is_offscreen,
        is_password=is_password,
        supported_patterns=supported_patterns,
        has_keyboard_focus=has_focus,
    )


def _format_controls_table_py(controls: Sequence[UiaControlRecord]) -> str:
    lines: list[str] = []
    for ctrl in controls:
        clean_name = " ".join(ctrl.name.replace('"', "'").split())[:80]
        patterns = ",".join(ctrl.supported_patterns) if ctrl.supported_patterns else "none"
        l_, t_, r_, b_ = ctrl.bbox_screen
        line = (
            f'#{ctrl.id} [{ctrl.control_type}] "{clean_name}" '
            f"patterns=[{patterns}] bbox=({l_},{t_},{r_},{b_})"
        )
        if ctrl.value is not None:
            clean_val = REDACTED_VALUE if ctrl.is_password else " ".join(ctrl.value.split())[:64]
            line = f'{line} value="{clean_val}"'
        lines.append(line)
    return "\n".join(lines)


def _encode_pil_image(img: Any, image_format: str, quality: int) -> bytes:
    fmt = image_format.strip().lower()
    buf = io.BytesIO()
    if fmt == "webp":
        img.save(buf, format="WEBP", quality=max(1, min(100, quality)), method=4)
    elif fmt in {"jpeg", "jpg"}:
        img.save(buf, format="JPEG", quality=max(1, min(100, quality)), optimize=True)
    else:
        img.save(buf, format="PNG")
    return buf.getvalue()


def _transcode_frame_webp(frame_bytes: bytes, quality: int) -> bytes:
    from PIL import Image

    with Image.open(io.BytesIO(frame_bytes)) as img:
        return _encode_pil_image(img.convert("RGB"), "webp", quality)


def _fit_dimensions_py(sw: int, sh: int, mw: int, mh: int) -> tuple[int, int]:
    if sw <= mw and sh <= mh:
        return (sw, sh)
    if sw * mh >= sh * mw:
        return (mw, min(mh, max(1, (sh * mw + sw // 2) // sw)))
    return (min(mw, max(1, (sw * mh + sh // 2) // sh)), mh)


def _capture_desktop_py() -> tuple[bytes, int, int, int, int]:
    import mss

    with mss.mss() as sct:
        mon = sct.monitors[0]
        raw = sct.grab(mon)
        return (
            bytes(raw.bgra),
            int(mon["left"]),
            int(mon["top"]),
            int(raw.width),
            int(raw.height),
        )


def _python_som_compose(
    bgra: bytes,
    src_w: int,
    src_h: int,
    origin_x: int,
    origin_y: int,
    controls: Sequence[UiaControlRecord],
    *,
    max_width: int,
    max_height: int,
    image_format: str,
    quality: int,
    include_som: bool = True,
) -> tuple[bytes, bytes, int, int, int, tuple[tuple[int, int, int, int, int], ...]]:
    from PIL import Image, ImageDraw

    frame_hash = int.from_bytes(hashlib.blake2b(bgra, digest_size=8).digest(), "little")
    dst_w, dst_h = _fit_dimensions_py(src_w, src_h, max_width, max_height)
    base_img = Image.frombytes("RGBA", (src_w, src_h), bgra, "raw", "BGRA").convert("RGB")
    if (dst_w, dst_h) != (src_w, src_h):
        base_img = base_img.resize((dst_w, dst_h), Image.Resampling.BILINEAR)

    raw_bytes = _encode_pil_image(base_img, image_format, quality)
    if not include_som or not controls:
        return (raw_bytes, raw_bytes, frame_hash, dst_w, dst_h, ())

    som_img = base_img.copy()
    draw = ImageDraw.Draw(som_img)
    palette = (
        (225, 55, 45),
        (13, 148, 136),
        (217, 119, 6),
        (37, 99, 235),
        (5, 150, 105),
    )
    badge_rects: list[tuple[int, int, int, int, int]] = []
    for ctrl in controls:
        color = palette[ctrl.id % len(palette)]
        x0 = max(0, min(dst_w - 1, ((ctrl.bbox_screen[0] - origin_x) * dst_w) // src_w))
        y0 = max(0, min(dst_h - 1, ((ctrl.bbox_screen[1] - origin_y) * dst_h) // src_h))
        x1 = max(x0 + 1, min(dst_w, ((ctrl.bbox_screen[2] - origin_x) * dst_w) // src_w))
        y1 = max(y0 + 1, min(dst_h, ((ctrl.bbox_screen[3] - origin_y) * dst_h) // src_h))
        draw.rectangle((x0, y0, x1, y1), outline=color, width=2)
        tag = f"[{ctrl.id}]"
        bw = max(18, len(tag) * 7 + 4)
        bh = 13
        bx = min(max(0, x0), max(0, dst_w - bw))
        by = max(0, y0 - bh - 1) if y0 >= bh + 1 else min(max(0, y0 + 1), max(0, dst_h - bh))
        draw.rectangle((bx, by, bx + bw, by + bh), fill=color, outline=(15, 15, 18))
        draw.text((bx + 2, by + 1), tag, fill=(255, 255, 255))
        badge_rects.append((ctrl.id, bx, by, bx + bw, by + bh))

    som_bytes = _encode_pil_image(som_img, image_format, quality)
    return (raw_bytes, som_bytes, frame_hash, dst_w, dst_h, tuple(badge_rects))


class DesktopObserver:
    """Unified high-resolution Windows UIA + Set-of-Marks desktop observation service."""

    def __init__(
        self,
        *,
        preset: str = "png",
        image_format: str | None = None,
        quality: int | None = None,
        max_width: int | None = None,
        max_height: int | None = None,
        max_edge: int | None = None,
        uia_timeout_ms: int = DEFAULT_UIA_TIMEOUT_MS,
        max_controls: int = DEFAULT_MAX_CONTROLS,
        respect_privacy: bool = True,
        raise_on_sensitive: bool = False,
        exclude_apps: Sequence[str] | None = None,
        private_app_hwnd: int | None = None,
    ) -> None:
        preset_key = preset.strip().lower()
        if preset_key not in ENCODING_PRESETS:
            valid = ", ".join(sorted(ENCODING_PRESETS))
            raise ValueError(f"Unknown encoding preset {preset!r}; expected one of: {valid}")
        base = ENCODING_PRESETS[preset_key]

        eff_fmt = (image_format or base.image_format).strip().lower()
        if eff_fmt == "jpg":
            eff_fmt = "jpeg"
        if eff_fmt not in {"png", "webp", "jpeg"}:
            raise ValueError(f"Unsupported image_format {eff_fmt!r} (expected png, webp, jpeg)")

        self.preset = base.name
        self.image_format = eff_fmt
        self.quality = max(1, min(100, quality if quality is not None else base.quality))
        if max_edge is not None:
            edge = max(160, int(max_edge))
            self.max_width = max_width if max_width is not None else edge
            self.max_height = max_height if max_height is not None else edge
        else:
            self.max_width = max_width if max_width is not None else base.max_width
            self.max_height = max_height if max_height is not None else base.max_height

        self.uia_timeout_ms = max(10, int(uia_timeout_ms))
        self.max_controls = max(1, min(500, int(max_controls)))
        self.respect_privacy = bool(respect_privacy)
        self.raise_on_sensitive = bool(raise_on_sensitive)
        self.exclude_apps: tuple[str, ...] = (
            tuple(str(a).strip() for a in exclude_apps if str(a).strip())
            if exclude_apps is not None
            else ()
        )
        self.private_app_hwnd: int | None = (
            int(private_app_hwnd) if private_app_hwnd and int(private_app_hwnd) > 0 else None
        )

        self._streamer: Any = None
        self._last_hash: int | None = None
        self.last_observation: DesktopObservation | None = None

    def set_private_app_hwnd(self, hwnd: int | None) -> None:
        """Lock or unlock Single-App Private Mode HWND in both Python and Rust."""
        self.private_app_hwnd = int(hwnd) if hwnd and int(hwnd) > 0 else None
        native = _get_native_modules()
        if native is not None:
            uia_mod, ss_mod = native
            if hasattr(uia_mod, "set_private_app_hwnd"):
                uia_mod.set_private_app_hwnd(self.private_app_hwnd)
            if hasattr(ss_mod, "set_private_app_hwnd"):
                ss_mod.set_private_app_hwnd(self.private_app_hwnd)

    def set_exclude_apps(self, apps: Sequence[str]) -> None:
        """Configure excluded process/title patterns in both Python and Rust."""
        self.exclude_apps = tuple(str(a).strip() for a in apps if str(a).strip())
        native = _get_native_modules()
        if native is not None:
            _, ss_mod = native
            if hasattr(ss_mod, "set_exclude_apps"):
                ss_mod.set_exclude_apps(list(self.exclude_apps))

    def _get_native_streamer(self, screen_streamer_mod: Any) -> Any:
        if self._streamer is None:
            rust_fmt = "jpeg" if self.image_format == "jpeg" else "png"
            self._streamer = screen_streamer_mod.NativeScreenStreamer.high_res(
                max_width=self.max_width,
                max_height=self.max_height,
                image_format=rust_fmt,
                quality=self.quality,
            )
        return self._streamer

    def reset(self) -> None:
        """Clear cached frame hash state so the next observation marks frame_unchanged=False."""
        self._last_hash = None
        self.last_observation = None
        if self._streamer is not None:
            self._streamer.reset()

    def observe(
        self,
        *,
        hwnd: int | None = None,
        controls: Sequence[Any] | None = None,
        bgra_frame: tuple[bytes, int, int] | None = None,
        window_meta: ActiveWindowMeta | None = None,
    ) -> DesktopObservation:
        """Capture a unified desktop observation combining UIA tree, DPI, window, and SoM frame."""
        ts = time.time()
        native = _get_native_modules()
        rust_fmt = "jpeg" if self.image_format == "jpeg" else "png"

        if native is not None:
            uia_mod, ss_mod = native
            win_info = window_meta or self._window_meta_from_native(
                uia_mod.get_active_window_info(hwnd)
            )
            is_sensitive = _is_sensitive_window(win_info.title)
            if self.respect_privacy and is_sensitive:
                if self.raise_on_sensitive:
                    _raise_privacy_blocked(
                        f"Refused vision observation of sensitive window: {win_info.title}"
                    )
                redacted_obs = self._build_redacted_observation(ts, win_info, controls)
                self.last_observation = redacted_obs
                return redacted_obs

            streamer = self._get_native_streamer(ss_mod)
            eff_excludes = list(self.exclude_apps) if self.exclude_apps else None
            if bgra_frame is not None:
                bgra_bytes, fw, fh = bgra_frame
                res = streamer.process_bgra_with_som(
                    bgra_bytes,
                    fw,
                    fh,
                    controls=list(controls or ()),
                    image_format=rust_fmt,
                    quality=self.quality,
                    max_width=self.max_width,
                    max_height=self.max_height,
                    exclude_apps=eff_excludes,
                    private_app_hwnd=self.private_app_hwnd,
                )
            else:
                res = streamer.capture_with_som(
                    controls=list(controls) if controls is not None else None,
                    hwnd=hwnd,
                    timeout_ms=self.uia_timeout_ms,
                    max_controls=self.max_controls,
                    image_format=rust_fmt,
                    quality=self.quality,
                    max_width=self.max_width,
                    max_height=self.max_height,
                    exclude_apps=eff_excludes,
                    private_app_hwnd=self.private_app_hwnd,
                )

            raw_frame = bytes(res.raw_frame_bytes)
            som_frame = bytes(res.som_frame_bytes)
            if self.image_format == "webp":
                raw_frame = _transcode_frame_webp(raw_frame, self.quality)
                som_frame = _transcode_frame_webp(som_frame, self.quality)

            ctrl_records = tuple(
                _coerce_control_record(
                    c,
                    origin_x=res.origin_x,
                    origin_y=res.origin_y,
                    frame_w=res.source_width,
                    frame_h=res.source_height,
                    window_title=win_info.title,
                )
                for c in res.controls
            )
            self._last_hash = int(res.frame_hash)
            masked_apps_list = [str(x) for x in getattr(res, "masked_apps", ()) or ()]
            win_excluded = _is_excluded_window(win_info, self.exclude_apps)
            if win_excluded:
                ctrl_records = ()
                label = (win_info.process_name or win_info.title).strip()
                if label and label not in masked_apps_list:
                    masked_apps_list.append(label)
            controls_text = "" if win_excluded else str(res.controls_text)
            badge_rects: tuple[tuple[int, int, int, int, int], ...] = (
                ()
                if win_excluded
                else tuple(
                    (int(r[0]), int(r[1]), int(r[2]), int(r[3]), int(r[4]))
                    for r in res.badge_rects
                )
            )
            masked_apps = tuple(masked_apps_list)
            pw_redacted_count = sum(1 for c in ctrl_records if c.is_password)
            privacy_redacted = bool(
                getattr(res, "privacy_redacted", False)
                or bool(masked_apps)
                or pw_redacted_count > 0
                or win_excluded
                or is_sensitive
                or (self.private_app_hwnd is not None and self.private_app_hwnd > 0)
            )
            obs = DesktopObservation(
                timestamp=ts,
                window=win_info,
                frame_hash=int(res.frame_hash),
                frame_unchanged=bool(res.frame_unchanged),
                raw_frame=raw_frame,
                som_frame=som_frame,
                image_format=self.image_format,
                width=int(res.width),
                height=int(res.height),
                source_width=int(res.source_width),
                source_height=int(res.source_height),
                origin_x=int(res.origin_x),
                origin_y=int(res.origin_y),
                dpi_scale=float(win_info.dpi_scale),
                controls=ctrl_records,
                controls_text=controls_text,
                badge_rects=badge_rects,
                is_sensitive_window=is_sensitive,
                privacy_redacted=privacy_redacted,
                masked_apps=masked_apps,
                redacted_password_count=pw_redacted_count,
            )
            self.last_observation = obs
            return obs

        # Pure-Python fallback when native extension is disabled or unavailable.
        win_info = window_meta or ActiveWindowMeta(
            hwnd=hwnd or 0,
            pid=0,
            process_name="",
            title="",
            bbox_screen=(0, 0, 0, 0),
            dpi_scale=1.0,
        )
        is_sensitive = _is_sensitive_window(win_info.title)
        if self.respect_privacy and is_sensitive:
            if self.raise_on_sensitive:
                _raise_privacy_blocked(
                    f"Refused vision observation of sensitive window: {win_info.title}"
                )
            redacted_obs = self._build_redacted_observation(ts, win_info, controls)
            self.last_observation = redacted_obs
            return redacted_obs

        if bgra_frame is not None:
            bgra_bytes, src_w, src_h = bgra_frame
            ox, oy = 0, 0
        else:
            bgra_bytes, ox, oy, src_w, src_h = _capture_desktop_py()

        ctrl_records = tuple(
            _coerce_control_record(
                c,
                origin_x=ox,
                origin_y=oy,
                frame_w=src_w,
                frame_h=src_h,
                window_title=win_info.title,
            )
            for c in (controls or ())
        )
        win_excluded = _is_excluded_window(win_info, self.exclude_apps)
        fb_masked: tuple[str, ...] = ()
        if win_excluded:
            ctrl_records = ()
            label = (win_info.process_name or win_info.title).strip()
            fb_masked = (label,) if label else ()
        raw_bytes, som_bytes, frame_hash, dst_w, dst_h, badges = _python_som_compose(
            bgra_bytes,
            src_w,
            src_h,
            ox,
            oy,
            ctrl_records,
            max_width=self.max_width,
            max_height=self.max_height,
            image_format=self.image_format,
            quality=self.quality,
            include_som=True,
        )
        unchanged = self._last_hash is not None and self._last_hash == frame_hash
        self._last_hash = frame_hash
        pw_redacted_count = sum(1 for c in ctrl_records if c.is_password)
        fb_privacy_redacted = bool(
            is_sensitive
            or win_excluded
            or pw_redacted_count > 0
            or (self.private_app_hwnd is not None and self.private_app_hwnd > 0)
        )
        obs = DesktopObservation(
            timestamp=ts,
            window=win_info,
            frame_hash=frame_hash,
            frame_unchanged=unchanged,
            raw_frame=raw_bytes,
            som_frame=som_bytes,
            image_format=self.image_format,
            width=dst_w,
            height=dst_h,
            source_width=src_w,
            source_height=src_h,
            origin_x=ox,
            origin_y=oy,
            dpi_scale=float(win_info.dpi_scale),
            controls=ctrl_records,
            controls_text=_format_controls_table_py(ctrl_records),
            badge_rects=badges,
            is_sensitive_window=is_sensitive,
            privacy_redacted=fb_privacy_redacted,
            masked_apps=fb_masked,
            redacted_password_count=pw_redacted_count,
        )
        self.last_observation = obs
        return obs

    def zoom_region(
        self,
        x: int,
        y: int,
        w: int,
        h: int,
        *,
        include_som: bool = True,
        hwnd: int | None = None,
        controls: Sequence[Any] | None = None,
        bgra_frame: tuple[bytes, int, int] | None = None,
    ) -> ZoomObservation:
        """Crop a desktop region at 1:1 native pixel fidelity with optional SoM & remapping."""
        ts = time.time()
        native = _get_native_modules()
        rust_fmt = "jpeg" if self.image_format == "jpeg" else "png"

        if native is not None:
            uia_mod, ss_mod = native
            win_info = self._window_meta_from_native(uia_mod.get_active_window_info(hwnd))
            if self.respect_privacy and _is_sensitive_window(win_info.title):
                _raise_privacy_blocked(
                    f"Refused zoom_region on sensitive window: {win_info.title}"
                )

            streamer = self._get_native_streamer(ss_mod)
            if bgra_frame is not None:
                bgra_bytes, fw, fh = bgra_frame
                res = streamer.zoom_region_bgra(
                    bgra_bytes,
                    fw,
                    fh,
                    x=x,
                    y=y,
                    w=w,
                    h=h,
                    controls=list(controls) if controls is not None else None,
                    include_som=include_som,
                    image_format=rust_fmt,
                    quality=self.quality,
                )
            else:
                res = streamer.zoom_region(
                    x=x,
                    y=y,
                    w=w,
                    h=h,
                    include_som=include_som,
                    hwnd=hwnd,
                    controls=list(controls) if controls is not None else None,
                    timeout_ms=self.uia_timeout_ms,
                    image_format=rust_fmt,
                    quality=self.quality,
                    exclude_apps=list(self.exclude_apps) if self.exclude_apps else None,
                )

            raw_crop = bytes(res.raw_crop_bytes)
            frame_bytes = bytes(res.frame_bytes)
            if self.image_format == "webp":
                raw_crop = _transcode_frame_webp(raw_crop, self.quality)
                frame_bytes = (
                    _transcode_frame_webp(frame_bytes, self.quality) if include_som else raw_crop
                )

            ctrl_records = tuple(
                _coerce_control_record(
                    c,
                    origin_x=res.crop_x,
                    origin_y=res.crop_y,
                    frame_w=res.width,
                    frame_h=res.height,
                    window_title=win_info.title,
                )
                for c in res.controls
            )
            return ZoomObservation(
                timestamp=ts,
                crop_x=int(res.crop_x),
                crop_y=int(res.crop_y),
                width=int(res.width),
                height=int(res.height),
                source_width=int(res.source_width),
                source_height=int(res.source_height),
                dpi_scale=float(win_info.dpi_scale),
                image_format=self.image_format,
                frame_bytes=frame_bytes,
                raw_crop_bytes=raw_crop,
                frame_hash=int(res.frame_hash),
                controls=ctrl_records,
                controls_text=str(res.controls_text),
                badge_rects=tuple(tuple(int(v) for v in r) for r in res.badge_rects),  # type: ignore[misc]
            )

        # Pure-Python 1:1 fallback
        if w <= 0 or h <= 0:
            raise ValueError("zoom_region width and height must be > 0")
        if bgra_frame is not None:
            bgra_bytes, src_w, src_h = bgra_frame
            ox, oy = 0, 0
        else:
            bgra_bytes, ox, oy, src_w, src_h = _capture_desktop_py()

        cx0 = max(ox, min(ox + src_w, x))
        cy0 = max(oy, min(oy + src_h, y))
        cx1 = max(ox, min(ox + src_w, x + w))
        cy1 = max(oy, min(oy + src_h, y + h))
        cw = cx1 - cx0
        ch = cy1 - cy0
        if cw <= 0 or ch <= 0:
            raise ValueError("zoom_region lies outside source frame bounds")

        lx = cx0 - ox
        ly = cy0 - oy
        crop_chunks = [
            bgra_bytes[(row * src_w + lx) * 4 : (row * src_w + lx + cw) * 4]
            for row in range(ly, ly + ch)
        ]
        crop_bgra = b"".join(crop_chunks)

        filtered: list[UiaControlRecord] = []
        for raw_ctrl in controls or ():
            rec = _coerce_control_record(
                raw_ctrl,
                origin_x=cx0,
                origin_y=cy0,
                frame_w=cw,
                frame_h=ch,
            )
            bl, bt, br, bb = rec.bbox_screen
            if br <= cx0 or bl >= cx1 or bb <= cy0 or bt >= cy1:
                continue
            filtered.append(rec)

        raw_crop, frame_bytes, frame_hash, _, _, badges = _python_som_compose(
            crop_bgra,
            cw,
            ch,
            cx0,
            cy0,
            filtered,
            max_width=cw,
            max_height=ch,
            image_format=self.image_format,
            quality=self.quality,
            include_som=include_som,
        )
        return ZoomObservation(
            timestamp=ts,
            crop_x=cx0,
            crop_y=cy0,
            width=cw,
            height=ch,
            source_width=src_w,
            source_height=src_h,
            dpi_scale=1.0,
            image_format=self.image_format,
            frame_bytes=frame_bytes if include_som else raw_crop,
            raw_crop_bytes=raw_crop,
            frame_hash=frame_hash,
            controls=tuple(filtered),
            controls_text=_format_controls_table_py(filtered),
            badge_rects=badges if include_som else (),
        )

    def resolve_element_by_id(
        self,
        observation: DesktopObservation,
        element_id: int,
    ) -> UiaControlRecord | None:
        """Resolve a numbered control by its sequential SoM badge ID."""
        return observation.resolve_element_by_id(element_id)

    def refresh_control_bbox(
        self,
        control: UiaControlRecord | Sequence[int],
        *,
        hwnd: int | None = None,
        timeout_ms: int | None = None,
    ) -> tuple[int, int, int, int] | None:
        """Re-query live physical coordinates via runtime_id immediately before GUI execution."""
        native = _get_native_modules()
        if native is None:
            return control.bbox_screen if isinstance(control, UiaControlRecord) else None
        uia_mod, _ = native
        rt_id = list(control.runtime_id if isinstance(control, UiaControlRecord) else control)
        target_hwnd = (
            control.hwnd if isinstance(control, UiaControlRecord) and hwnd is None else hwnd
        )
        res = uia_mod.refresh_element_bbox(
            rt_id,
            hwnd=target_hwnd,
            timeout_ms=timeout_ms or self.uia_timeout_ms,
        )
        if res is None:
            return None
        return (int(res[0]), int(res[1]), int(res[2]), int(res[3]))

    def resolve_element_at_point(
        self,
        x: int,
        y: int,
        *,
        timeout_ms: int | None = None,
        observation: DesktopObservation | None = None,
    ) -> dict[str, Any] | None:
        """Resolve the underlying UIA element and window metadata at physical screen `(x, y)`."""
        px, py = int(x), int(y)
        native = _get_native_modules()
        if native is not None:
            uia_mod, _ = native
            if hasattr(uia_mod, "element_from_point"):
                try:
                    raw = uia_mod.element_from_point(
                        px,
                        py,
                        timeout_ms=timeout_ms or self.uia_timeout_ms,
                    )
                    if isinstance(raw, dict):
                        cname = str(raw.get("control_name") or "")
                        ctype = str(raw.get("control_type") or "")
                        aid = str(raw.get("automation_id") or "")
                        cls_name = str(raw.get("class_name") or "")
                        wtitle = str(raw.get("window_title") or "")
                        is_pw = bool(
                            raw.get("is_password", False)
                        ) or _is_credential_control_py(
                            name=cname,
                            automation_id=aid,
                            class_name=cls_name,
                            control_type=ctype,
                            window_title=wtitle,
                        )
                        raw_box = raw.get("bbox_screen") or (0, 0, 0, 0)
                        bbox = (
                            (int(raw_box[0]), int(raw_box[1]), int(raw_box[2]), int(raw_box[3]))
                            if isinstance(raw_box, (list, tuple)) and len(raw_box) == 4
                            else (0, 0, 0, 0)
                        )
                        return {
                            "hwnd": int(raw.get("hwnd") or 0),
                            "pid": int(raw.get("pid") or 0),
                            "process_name": str(raw.get("process_name") or ""),
                            "window_title": wtitle,
                            "runtime_id": [int(v) for v in (raw.get("runtime_id") or ())],
                            "control_name": cname,
                            "control_type": ctype,
                            "automation_id": aid,
                            "class_name": cls_name,
                            "bbox_screen": bbox,
                            "is_enabled": bool(raw.get("is_enabled", True)),
                            "is_password": is_pw,
                            "supported_patterns": [
                                str(p) for p in (raw.get("supported_patterns") or ())
                            ],
                        }
                except Exception as exc:
                    logger.debug("observer.element_from_point failed (%d, %d): %s", px, py, exc)

        if observation is not None:
            best: UiaControlRecord | None = None
            best_area = 10**18
            for ctrl in observation.controls:
                left, top, right, bottom = ctrl.bbox_screen
                if left <= px <= right and top <= py <= bottom:
                    area = max(1, (right - left) * (bottom - top))
                    if area < best_area:
                        best_area = area
                        best = ctrl
            win = observation.window
            if best is not None:
                is_pw = bool(best.is_password) or _is_credential_control_py(
                    name=best.name,
                    automation_id=best.automation_id,
                    class_name=best.class_name,
                    control_type=best.control_type,
                    window_title=win.title,
                )
                return {
                    "hwnd": best.hwnd or win.hwnd,
                    "pid": win.pid,
                    "process_name": win.process_name,
                    "window_title": win.title,
                    "runtime_id": list(best.runtime_id),
                    "control_name": best.name,
                    "control_type": best.control_type,
                    "automation_id": best.automation_id,
                    "class_name": best.class_name,
                    "bbox_screen": best.bbox_screen,
                    "is_enabled": best.is_enabled,
                    "is_password": is_pw,
                    "supported_patterns": list(best.supported_patterns),
                }
            if win.hwnd > 0 or win.title:
                return {
                    "hwnd": win.hwnd,
                    "pid": win.pid,
                    "process_name": win.process_name,
                    "window_title": win.title,
                    "runtime_id": [],
                    "control_name": "",
                    "control_type": "",
                    "automation_id": "",
                    "class_name": "",
                    "bbox_screen": win.bbox_screen,
                    "is_enabled": True,
                    "is_password": False,
                    "supported_patterns": [],
                }
        return None

    @staticmethod
    def _window_meta_from_native(info: Any) -> ActiveWindowMeta:
        raw_box = getattr(info, "bbox_screen", (0, 0, 0, 0))
        return ActiveWindowMeta(
            hwnd=int(getattr(info, "hwnd", 0)),
            pid=int(getattr(info, "pid", 0)),
            process_name=str(getattr(info, "process_name", "") or ""),
            title=str(getattr(info, "title", "") or ""),
            bbox_screen=(int(raw_box[0]), int(raw_box[1]), int(raw_box[2]), int(raw_box[3])),
            dpi_scale=float(getattr(info, "dpi_scale", 1.0)),
        )

    def _build_redacted_observation(
        self,
        ts: float,
        win_info: ActiveWindowMeta,
        controls: Sequence[Any] | None,
    ) -> DesktopObservation:
        scrubbed: list[UiaControlRecord] = []
        for raw_c in controls or ():
            rec = _coerce_control_record(raw_c, window_title=win_info.title)
            scrubbed.append(
                UiaControlRecord(
                    id=rec.id,
                    hwnd=rec.hwnd,
                    runtime_id=rec.runtime_id,
                    name=rec.name,
                    control_type=rec.control_type,
                    automation_id=rec.automation_id,
                    class_name=rec.class_name,
                    value=REDACTED_VALUE if rec.value is not None else None,
                    bbox_screen=rec.bbox_screen,
                    bbox_normalized=rec.bbox_normalized,
                    is_enabled=rec.is_enabled,
                    is_offscreen=rec.is_offscreen,
                    is_password=True,
                    supported_patterns=rec.supported_patterns,
                    has_keyboard_focus=rec.has_keyboard_focus,
                )
            )
        controls_tuple = tuple(scrubbed)
        return DesktopObservation(
            timestamp=ts,
            window=win_info,
            frame_hash=0,
            frame_unchanged=False,
            raw_frame=b"",
            som_frame=b"",
            image_format=self.image_format,
            width=0,
            height=0,
            source_width=0,
            source_height=0,
            origin_x=0,
            origin_y=0,
            dpi_scale=float(win_info.dpi_scale),
            controls=controls_tuple,
            controls_text=_format_controls_table_py(controls_tuple),
            badge_rects=(),
            is_sensitive_window=True,
            privacy_redacted=True,
        )


def zoom_region(
    x: int,
    y: int,
    w: int,
    h: int,
    include_som: bool = True,
    *,
    hwnd: int | None = None,
    image_format: str = "png",
    quality: int = 90,
) -> ZoomObservation:
    """Inspect a screen rectangle ``(x, y, w, h)`` at 1:1 native pixel fidelity with SoM overlay."""
    return DesktopObserver(image_format=image_format, quality=quality).zoom_region(
        x,
        y,
        w,
        h,
        include_som=include_som,
        hwnd=hwnd,
    )


def _control_identity_map(
    controls: Sequence[UiaControlRecord],
) -> dict[tuple[Any, ...], UiaControlRecord]:
    mapped: dict[tuple[Any, ...], UiaControlRecord] = {}
    counts: dict[tuple[Any, ...], int] = {}
    for ctrl in controls:
        if ctrl.runtime_id:
            base: tuple[Any, ...] = ("rt", ctrl.runtime_id)
        else:
            base = (
                "sig",
                ctrl.hwnd,
                ctrl.control_type,
                ctrl.automation_id,
                ctrl.name,
                ctrl.bbox_screen if not ctrl.automation_id else (),
            )
        occ = counts.get(base, 0)
        counts[base] = occ + 1
        mapped[(base, occ)] = ctrl
    return mapped


def _focused_entry(
    mapped: dict[tuple[Any, ...], UiaControlRecord],
) -> tuple[tuple[Any, ...] | None, UiaControlRecord | None]:
    for key, ctrl in mapped.items():
        if ctrl.has_keyboard_focus:
            return key, ctrl
    return None, None


def _compute_frame_diff_pct_obs(prev: DesktopObservation, curr: DesktopObservation) -> float:
    if prev.raw_frame == curr.raw_frame:
        if prev.raw_frame:
            return 0.0
        return 0.0 if prev.frame_hash == curr.frame_hash else 100.0
    if not prev.raw_frame or not curr.raw_frame:
        return 100.0

    from PIL import Image

    with (
        Image.open(io.BytesIO(prev.raw_frame)) as im_a,
        Image.open(io.BytesIO(curr.raw_frame)) as im_b,
    ):
        rgba_b = im_b.convert("RGBA")
        rgba_a = im_a.convert("RGBA")
        if rgba_a.size != rgba_b.size:
            rgba_a = rgba_a.resize(rgba_b.size, Image.Resampling.NEAREST)
        bytes_a = rgba_a.tobytes()
        bytes_b = rgba_b.tobytes()

    native = _get_native_modules()
    if native is not None:
        _, ss_mod = native
        return float(ss_mod.compute_frame_diff_pct(bytes_a, bytes_b))

    total = len(bytes_a) // 4
    if total == 0:
        return 0.0
    changed = 0
    for idx in range(0, len(bytes_a), 4):
        delta = (
            abs(bytes_a[idx] - bytes_b[idx])
            + abs(bytes_a[idx + 1] - bytes_b[idx + 1])
            + abs(bytes_a[idx + 2] - bytes_b[idx + 2])
        )
        if delta > 3:
            changed += 1
    return (changed * 100.0) / float(total)


def diff_observations(prev: DesktopObservation, curr: DesktopObservation) -> ObservationDiff:
    """Compute visual pixel-diff % and UIA structural/focus/value delta between observations."""
    frame_hash_changed = (prev.frame_hash != curr.frame_hash) or (
        prev.raw_frame != curr.raw_frame
    )
    frame_diff_pct = _compute_frame_diff_pct_obs(prev, curr)
    window_changed = (prev.window.hwnd != curr.window.hwnd) or (
        prev.window.title != curr.window.title
    )

    prev_map = _control_identity_map(prev.controls)
    curr_map = _control_identity_map(curr.controls)

    controls_added = tuple(ctrl for key, ctrl in curr_map.items() if key not in prev_map)
    controls_removed = tuple(ctrl for key, ctrl in prev_map.items() if key not in curr_map)

    prev_focus_key, prev_focused = _focused_entry(prev_map)
    curr_focus_key, curr_focused = _focused_entry(curr_map)
    focus_changed = prev_focus_key != curr_focus_key

    value_deltas: list[ControlValueDelta] = []
    for key, curr_ctrl in curr_map.items():
        prev_ctrl = prev_map.get(key)
        if prev_ctrl is None:
            continue
        if prev_ctrl.is_password or curr_ctrl.is_password:
            continue
        if prev_ctrl.value != curr_ctrl.value:
            value_deltas.append(
                ControlValueDelta(
                    control_id=curr_ctrl.id,
                    runtime_id=curr_ctrl.runtime_id,
                    name=curr_ctrl.name,
                    control_type=curr_ctrl.control_type,
                    old_value=prev_ctrl.value,
                    new_value=curr_ctrl.value,
                )
            )

    value_changed = tuple(value_deltas)
    has_any_change = bool(
        frame_hash_changed
        or frame_diff_pct > 0.0
        or window_changed
        or controls_added
        or controls_removed
        or focus_changed
        or value_changed
    )
    return ObservationDiff(
        frame_diff_pct=frame_diff_pct,
        frame_hash_changed=frame_hash_changed,
        window_changed=window_changed,
        controls_added=controls_added,
        controls_removed=controls_removed,
        focus_changed=focus_changed,
        prev_focused_control=prev_focused,
        curr_focused_control=curr_focused,
        value_changed=value_changed,
        has_any_change=has_any_change,
    )
