"""Native Win32 click-through Guide, Dry-Run, and Drive HUD (`sushi_native::hud_overlay`)."""

from __future__ import annotations

import contextlib
import sys
import threading
from collections.abc import Sequence
from typing import Any

from sushi.body.modes import DryRunActionEvent, GuideStep

_IS_WIN = sys.platform == "win32"


def _format_dry_run_caption(marker: DryRunActionEvent | dict[str, Any]) -> str:
    if isinstance(marker, DryRunActionEvent):
        act = marker.action_type
        tid = marker.target_id
        reason = marker.reason
    else:
        act = str(marker.get("action_type") or "action")
        tid = marker.get("target_id")
        reason = str(marker.get("reason") or "")
    target_part = f" #{tid}" if tid is not None else ""
    label_part = f' "{reason[:28]}"' if reason else ""
    return f"[DRY-RUN] {act}{target_part}{label_part}"


def _coerce_guide_step_tuple(
    step: GuideStep | dict[str, Any],
    default_idx: int,
) -> tuple[int, int, int, int, int, int, int, int, int, str]:
    if isinstance(step, GuideStep):
        bbox = step.bbox_screen
        af = step.arrow_from
        at = step.arrow_to
        num = max(1, int(step.step_index) + 1)
        label = step.label
    else:
        raw_box = step.get("bbox_screen") or (0, 0, 0, 0)
        bbox = (int(raw_box[0]), int(raw_box[1]), int(raw_box[2]), int(raw_box[3]))
        raw_af = step.get("arrow_from") or (max(0, bbox[0] - 60), max(0, bbox[1] - 40))
        raw_at = step.get("arrow_to") or ((bbox[0] + bbox[2]) // 2, (bbox[1] + bbox[3]) // 2)
        af = (int(raw_af[0]), int(raw_af[1]))
        at = (int(raw_at[0]), int(raw_at[1]))
        raw_idx = step.get("step_index")
        num = max(1, int(raw_idx) + 1) if raw_idx is not None else max(1, default_idx + 1)
        label = str(step.get("label") or "")
    return (bbox[0], bbox[1], bbox[2], bbox[3], af[0], af[1], at[0], at[1], num, label)


class GuideHud:
    """Thread-safe controller for the native Win32 click-through Guide & Dry-Run Overlay HUD."""

    def __init__(
        self,
        *,
        headless: bool = False,
        monitor_bounds: tuple[int, int, int, int] | None = None,
        dpi_scale: float | None = None,
    ) -> None:
        import sushi_native

        self._headless = bool(headless or not _IS_WIN)
        self._monitor_bounds = monitor_bounds
        self._dpi_scale = float(dpi_scale) if dpi_scale is not None else None
        self._lock = threading.Lock()
        self._native = sushi_native.hud_overlay.NativeHudOverlay(headless=self._headless)
        self._accent = "teal"
        self._appearance = "dark"

    @property
    def theme_state(self) -> dict[str, str]:
        """Current Liquid Glass theme (`accent`, `appearance`) applied to HUD overlays."""
        with self._lock:
            acc, app = self._native.theme_info
            return {"accent": str(acc), "appearance": str(app)}

    def set_theme(self, accent: str = "teal", appearance: str = "dark") -> None:
        """Synchronize HUD overlay colors live without restarting the window."""
        with self._lock:
            self._accent = str(accent)
            self._appearance = str(appearance)
            self._native.set_theme(self._accent, self._appearance)

    @property
    def hwnd(self) -> int:
        """Return native Win32 HWND (or `0` when headless/unstarted)."""
        return int(self._native.hwnd)

    @property
    def ex_style(self) -> int:
        """Return enforced Win32 extended window style flags."""
        return int(self._native.ex_style)

    @property
    def is_visible(self) -> bool:
        """True while the HUD is actively displaying an overlay."""
        return bool(self._native.is_visible)

    @property
    def current_mode(self) -> str:
        """Current HUD overlay mode (`idle`, `guide`, `dry_run`, or `drive`)."""
        return str(self._native.current_mode)

    @property
    def last_clamped_labels(self) -> list[tuple[int, int, int, int]]:
        """Last monitor-clamped callout pill rectangles `(l, t, r, b)`."""
        return [tuple(int(v) for v in r) for r in self._native.last_clamped_labels]  # type: ignore[misc]

    def show_guide_steps(
        self, steps: Sequence[GuideStep | dict[str, Any]]
    ) -> list[tuple[int, int, int, int]]:
        """Render GUIDE mode bounding boxes, pointer arrows, step badges, and clamped pills."""
        payload = [_coerce_guide_step_tuple(st, i) for i, st in enumerate(steps)]
        with self._lock:
            res = self._native.show_guide_steps(
                payload,
                monitor_bounds=self._monitor_bounds,
                dpi_scale=self._dpi_scale,
            )
            return [tuple(int(v) for v in r) for r in res]  # type: ignore[misc]

    def show_dry_run_marker(
        self,
        marker: DryRunActionEvent | dict[str, Any],
        *,
        caption: str | None = None,
    ) -> tuple[int, int, int, int]:
        """Render DRY_RUN dashed target outline, crosshair, and planned action caption."""
        if isinstance(marker, DryRunActionEvent):
            bbox = marker.bbox_screen or (0, 0, 0, 0)
            coords = marker.target_coords or (
                (bbox[0] + bbox[2]) // 2,
                (bbox[1] + bbox[3]) // 2,
            )
            is_red = bool(marker.confirmation_required)
        else:
            raw_box = marker.get("bbox_screen") or (0, 0, 0, 0)
            bbox = (int(raw_box[0]), int(raw_box[1]), int(raw_box[2]), int(raw_box[3]))
            raw_pt = marker.get("target_coords") or (
                (bbox[0] + bbox[2]) // 2,
                (bbox[1] + bbox[3]) // 2,
            )
            coords = (int(raw_pt[0]), int(raw_pt[1]))
            is_red = bool(marker.get("confirmation_required", False))
        eff_caption = caption if caption is not None else _format_dry_run_caption(marker)
        with self._lock:
            rect = self._native.show_dry_run_marker(
                bbox,
                coords,
                eff_caption,
                is_red=is_red,
                monitor_bounds=self._monitor_bounds,
                dpi_scale=self._dpi_scale,
            )
            return (int(rect[0]), int(rect[1]), int(rect[2]), int(rect[3]))

    def show_drive_indicator(
        self, active: bool = True, *, label: str = "Drive active · Esc twice to stop"
    ) -> None:
        """Show or hide the non-intrusive DRIVE mode active border/pill indicator."""
        with self._lock:
            self._native.show_drive_indicator(
                bool(active),
                label=label,
                monitor_bounds=self._monitor_bounds,
                dpi_scale=self._dpi_scale,
            )

    def clear(self) -> None:
        """Immediately hide and clear any active HUD overlay."""
        with self._lock, contextlib.suppress(Exception):
            self._native.clear()

    def shutdown(self) -> None:
        """Destroy the native HUD window and stop its Win32 message thread."""
        with self._lock, contextlib.suppress(Exception):
            self._native.shutdown()
