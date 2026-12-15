"""Stage 10 Slice 3 tests: Global Double-Esc (<800ms) instant Skydive kill switch."""

from __future__ import annotations

import asyncio
import time
from typing import Any

import pytest

from sushi.body.user_control import (
    DOUBLE_ESC_WINDOW_MS,
    VK_ESCAPE,
    WM_KEYDOWN,
    WM_KEYUP,
    DoubleEscTracker,
    GlobalDoubleEscMonitor,
)
from sushi.presence.annotation_overlay import AnnotationOverlay
from sushi.voice.skydive_session import SkydiveSession, SkydiveState


def test_stage10_double_esc_window_constant() -> None:
    assert DOUBLE_ESC_WINDOW_MS == 800.0


def test_stage10_double_esc_tracker_timing_and_single_tap_safety() -> None:
    tracker = DoubleEscTracker(window_ms=800.0)
    # Single tap at t=1000ms -> does not trigger
    assert tracker.record_key_event(VK_ESCAPE, flags=0, wparam=WM_KEYDOWN, now_ms=1000.0) is False
    assert tracker.record_key_event(VK_ESCAPE, flags=0, wparam=WM_KEYUP, now_ms=1050.0) is False

    # Second tap > 1000ms later (t=2100ms) -> does NOT trigger
    assert tracker.record_key_event(VK_ESCAPE, flags=0, wparam=WM_KEYDOWN, now_ms=2100.0) is False
    assert tracker.record_key_event(VK_ESCAPE, flags=0, wparam=WM_KEYUP, now_ms=2140.0) is False

    # Third tap within < 800ms of second tap (t=2450ms) -> TRIGGERS kill!
    assert tracker.record_key_event(VK_ESCAPE, flags=0, wparam=WM_KEYDOWN, now_ms=2450.0) is True


def test_stage10_double_esc_tracker_ignores_injected_and_autorepeat() -> None:
    tracker = DoubleEscTracker(window_ms=800.0)
    # Injected Esc never counts
    assert (
        tracker.record_key_event(VK_ESCAPE, flags=0x10, wparam=WM_KEYDOWN, now_ms=100.0) is False
    )
    assert (
        tracker.record_key_event(VK_ESCAPE, flags=0x10, wparam=WM_KEYDOWN, now_ms=200.0) is False
    )

    # Physical Esc held down (auto-repeat WM_KEYDOWN without WM_KEYUP) must NOT double-trigger
    assert tracker.record_key_event(VK_ESCAPE, flags=0, wparam=WM_KEYDOWN, now_ms=500.0) is False
    assert tracker.record_key_event(VK_ESCAPE, flags=0, wparam=WM_KEYDOWN, now_ms=650.0) is False
    assert tracker.record_key_event(VK_ESCAPE, flags=0, wparam=WM_KEYUP, now_ms=700.0) is False

    # Second distinct physical tap within < 800ms of initial press (500ms -> 850ms = 350ms) -> True
    assert tracker.record_key_event(VK_ESCAPE, flags=0, wparam=WM_KEYDOWN, now_ms=850.0) is True


def test_stage10_global_double_esc_monitor_invokes_callback_fast() -> None:
    fired: list[float] = []
    mon = GlobalDoubleEscMonitor(
        on_double_esc=lambda: fired.append(time.perf_counter()),
        use_ll_hooks=False,
    )
    t0 = time.perf_counter()
    mon.process_ll_keyboard_event(vk_code=VK_ESCAPE, flags=0, wparam=WM_KEYDOWN, now_ms=100.0)
    mon.process_ll_keyboard_event(vk_code=VK_ESCAPE, flags=0, wparam=WM_KEYUP, now_ms=140.0)
    assert fired == []

    mon.process_ll_keyboard_event(vk_code=VK_ESCAPE, flags=0, wparam=WM_KEYDOWN, now_ms=350.0)
    assert len(fired) == 1
    assert (fired[0] - t0) * 1000.0 < 30.0


@pytest.mark.asyncio
async def test_stage10_double_esc_halts_skydive_flushes_tts_and_clears_overlay() -> None:
    class _FakeOverlayBackend:
        def __init__(self) -> None:
            self.visible = False

        def get_monitor_metrics(self) -> tuple[int, int, int, int, float]:
            return (0, 0, 1920, 1080, 1.0)

        def get_cursor_pos(self) -> tuple[int, int]:
            return (100, 100)

        def create_overlay_window(self, ex_style: int, x: int, y: int, w: int, h: int) -> int:
            del ex_style, x, y, w, h
            return 0x2002

        def set_window_display_affinity(self, hwnd: int, affinity: int) -> bool:
            del hwnd, affinity
            return True

        def update_layered_bitmap(
            self, hwnd: int, width: int, height: int, premul_bgra: bytes
        ) -> bool:
            del hwnd, width, height, premul_bgra
            return True

        def set_visible(self, hwnd: int, visible: bool) -> None:
            del hwnd
            self.visible = visible

        def destroy_window(self, hwnd: int) -> None:
            del hwnd

    class _FakeTts:
        def __init__(self) -> None:
            self.barge_in_reasons: list[str] = []

        def barge_in(self, *, reason: str = "user") -> None:
            self.barge_in_reasons.append(reason)

        async def synthesize(self, text: str) -> bytes:
            del text
            return b""

    overlay = AnnotationOverlay(backend=_FakeOverlayBackend())
    overlay.draw_circle(500, 500, radius=40, label="Test")
    assert overlay.primitive_count == 1

    tts = _FakeTts()
    events: list[dict[str, Any]] = []

    async def _on_event(ev: dict[str, Any]) -> None:
        events.append(ev)

    from sushi.body.safety import SafetyGate
    from sushi.core.config import SushiConfig

    class _StubMemory:
        def register_approval_listener(self, _cb: Any) -> Any:
            return lambda: None

        def log_audit(self, *_a: Any, **_kw: Any) -> None:
            return None

    class _StubAudioBus:
        def set_mode(self, *_a: Any, **_kw: Any) -> None:
            return None

    class _StubReaper:
        def touch(self, *_a: Any, **_kw: Any) -> None:
            return None

    class _StubDispatcher:
        pass

    cfg = SushiConfig(gemini_api_key="test-key")
    session = SkydiveSession(
        config=cfg,
        audio_bus=_StubAudioBus(),  # type: ignore[arg-type]
        reaper=_StubReaper(),  # type: ignore[arg-type]
        dispatcher=_StubDispatcher(),  # type: ignore[arg-type]
        safety_gate=SafetyGate(memory=_StubMemory()),  # type: ignore[arg-type]
        offline_tts=tts,  # type: ignore[arg-type]
        overlay_handler=overlay.handle_tool_action,
        on_event=_on_event,
    )
    session._running = True
    session._skydive_state = SkydiveState.SKYDIVE_ACTING

    t_start = time.perf_counter()
    await session.emergency_kill(reason="double_esc")
    elapsed_ms = (time.perf_counter() - t_start) * 1000.0
    await asyncio.sleep(0)

    assert elapsed_ms < 30.0
    assert session.is_running is False
    assert session.skydive_state == SkydiveState.IDLE
    assert overlay.primitive_count == 0
    assert "hotkey" in tts.barge_in_reasons
    assert any(ev.get("type") == "skydive_state" and ev.get("state") == "IDLE" for ev in events)
    overlay.close()
