"""Stage 10 Slice 1 tests: Win32 click-through annotation overlay & Coach Mode."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from sushi.body.safety import ExecutionRequest, SafetyGate, SafetyTier
from sushi.presence.annotation_overlay import (
    OVERLAY_EX_STYLE,
    WDA_EXCLUDEFROMCAPTURE,
    WS_EX_LAYERED,
    WS_EX_NOACTIVATE,
    WS_EX_TOOLWINDOW,
    WS_EX_TOPMOST,
    WS_EX_TRANSPARENT,
    AnnotationOverlay,
    map_normalized_coord,
    parse_overlay_color,
    scale_for_dpi,
)
from sushi.voice.skydive_session import SKYDIVE_OVERLAY_TOOLS, _skydive_tool_schemas


class _FakeWin32OverlayBackend:
    """In-memory fake Win32 backend capturing style, WDA, and UpdateLayeredWindow calls."""

    def __init__(self, *, width: int = 1920, height: int = 1080, dpi: int = 96) -> None:
        self.width = width
        self.height = height
        self.dpi = dpi
        self.created_ex_style: int = 0
        self.created_hwnd: int = 0x1001
        self.wda_calls: list[tuple[int, int]] = []
        self.updates: list[tuple[int, int, bytes]] = []
        self.shown_states: list[bool] = []
        self.destroyed: bool = False
        self.cursor_pos: tuple[int, int] = (400, 300)

    def get_monitor_metrics(self) -> tuple[int, int, int, int, float]:
        return (0, 0, self.width, self.height, self.dpi / 96.0)

    def get_cursor_pos(self) -> tuple[int, int]:
        return self.cursor_pos

    def create_overlay_window(self, ex_style: int, x: int, y: int, w: int, h: int) -> int:
        del x, y, w, h
        self.created_ex_style = ex_style
        return self.created_hwnd

    def set_window_display_affinity(self, hwnd: int, affinity: int) -> bool:
        self.wda_calls.append((hwnd, affinity))
        return True

    def update_layered_bitmap(self, hwnd: int, width: int, height: int, premul_bgra: bytes) -> bool:
        del hwnd
        self.updates.append((width, height, premul_bgra))
        return True

    def set_visible(self, hwnd: int, visible: bool) -> None:
        del hwnd
        self.shown_states.append(visible)

    def destroy_window(self, hwnd: int) -> None:
        del hwnd
        self.destroyed = True


@pytest.mark.parametrize(
    ("width", "height", "dpi_pct", "nx", "ny", "expected_x", "expected_y"),
    [
        # 1366x768 at 100%, 125%, 150% DPI
        (1366, 768, 100, 500, 500, 683, 384),
        (1366, 768, 125, 250, 750, 342, 576),
        (1366, 768, 150, 1000, 1000, 1366, 768),
        # 1920x1080 at 100%, 125%, 150% DPI
        (1920, 1080, 100, 0, 0, 0, 0),
        (1920, 1080, 125, 500, 500, 960, 540),
        (1920, 1080, 150, 750, 250, 1440, 270),
    ],
)
def test_stage10_dpi_coordinate_normalization(
    width: int,
    height: int,
    dpi_pct: int,
    nx: int,
    ny: int,
    expected_x: int,
    expected_y: int,
) -> None:
    dpi_scale = dpi_pct / 100.0
    px, py = map_normalized_coord(nx, ny, width=width, height=height, origin_x=0, origin_y=0)
    assert (px, py) == (expected_x, expected_y)
    assert scale_for_dpi(10, dpi_scale) == round(10 * dpi_scale)


def test_stage10_overlay_creation_enforces_clickthrough_styles_and_wda_exclusion() -> None:
    backend = _FakeWin32OverlayBackend(width=1920, height=1080, dpi=120)
    overlay = AnnotationOverlay(backend=backend)
    try:
        overlay.draw_circle(500, 500, radius=40, label="Click here")
        expected_flags = (
            WS_EX_LAYERED
            | WS_EX_TRANSPARENT
            | WS_EX_TOPMOST
            | WS_EX_TOOLWINDOW
            | WS_EX_NOACTIVATE
        )
        assert expected_flags == OVERLAY_EX_STYLE
        assert (backend.created_ex_style & expected_flags) == expected_flags
        assert (backend.created_hwnd, WDA_EXCLUDEFROMCAPTURE) in backend.wda_calls
        assert len(backend.updates) == 1
        assert backend.shown_states[-1] is True
    finally:
        overlay.close()
    assert backend.destroyed is True


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("#EAB143", (234, 177, 67, 255)),
        ("#abc", (170, 187, 204, 255)),
        ("#15120FCC", (21, 18, 15, 204)),
        ("warm bone", (240, 233, 221, 255)),
    ],
)
def test_stage10_overlay_color_validation_accepts_valid_and_named(
    raw: str, expected: tuple[int, int, int, int]
) -> None:
    assert parse_overlay_color(raw) == expected


@pytest.mark.parametrize(
    "bad_color",
    ["", "   ", "#12", "#12345", "#1234567", "#GGGGGG", "rgb(1,2,3)", "not-a-color"],
)
def test_stage10_overlay_color_validation_rejects_malformed_hex(bad_color: str) -> None:
    with pytest.raises(ValueError):
        parse_overlay_color(bad_color)


def test_stage10_overlay_primitives_render_once_and_clear_to_zero_pixels() -> None:
    backend = _FakeWin32OverlayBackend(width=1366, height=768, dpi=144)
    overlay = AnnotationOverlay(backend=backend)
    try:
        overlay.draw_circle(250, 300, radius=32, label="Step 1", color="#EAB143")
        overlay.draw_box(100, 100, 400, 250, label="Panel", color="#F0E9DD")
        overlay.draw_arrow(100, 100, 250, 300, color="#EAB143")
        overlay.show_overlay_text(
            "Click File -> Save",
            position="near-cursor",
            bg_color="warm bone",
            text_color="#15120F",
        )
        # 4 mutations -> 4 UpdateLayeredWindow blits (0 Hz idle between mutations)
        assert len(backend.updates) == 4
        w, h, buf = backend.updates[-1]
        assert (w, h) == (1366, 768)
        assert len(buf) == w * h * 4
        assert any(buf)

        overlay.clear_overlay()
        assert backend.shown_states[-1] is False
        assert overlay.primitive_count == 0
    finally:
        overlay.close()


def test_stage10_coach_tools_registered_in_safety_and_skydive() -> None:
    for tool_name in ("coach_highlight", "coach_text", "coach_clear"):
        assert tool_name in SKYDIVE_OVERLAY_TOOLS
    schema_names = {s["name"] for s in _skydive_tool_schemas()}
    assert {"coach_highlight", "coach_text", "coach_clear"}.issubset(schema_names)

    class _StubMemory:
        def register_approval_listener(self, _cb: Any) -> Any:
            return lambda: None

    gate = SafetyGate(memory=_StubMemory())  # type: ignore[arg-type]
    for tool_name in ("coach_highlight", "coach_text", "coach_clear"):
        tier = gate.classify(ExecutionRequest(tool_name=tool_name, tier_level=0, args={}))
        assert tier == SafetyTier.GREEN


def test_stage10_overlay_handle_tool_action_dispatches_coach_and_legacy_tools() -> None:
    backend = _FakeWin32OverlayBackend(width=1920, height=1080, dpi=96)
    overlay = AnnotationOverlay(backend=backend)
    try:
        res1 = overlay.handle_tool_action(
            "coach_highlight", {"kind": "circle", "x": 500, "y": 500, "label": "Save"}
        )
        assert "circle" in res1.lower()
        res2 = overlay.handle_tool_action(
            "coach_text", {"text": "Press Save", "position": "top-center"}
        )
        assert "overlay" in res2.lower() or "text" in res2.lower()
        res3 = overlay.handle_tool_action("coach_clear", {})
        assert "clear" in res3.lower()
        assert overlay.primitive_count == 0
    finally:
        overlay.close()


def test_stage10_overlay_ttl_auto_clears() -> None:
    async def _run() -> None:
        backend = _FakeWin32OverlayBackend()
        overlay = AnnotationOverlay(backend=backend)
        try:
            overlay.show_overlay_text("Brief note", ttl_ms=50)
            assert overlay.primitive_count == 1
            await asyncio.sleep(0.15)
            assert overlay.primitive_count == 0
            assert backend.shown_states[-1] is False
        finally:
            overlay.close()

    asyncio.run(_run())
