"""Stage 15 Slice 2 tests: Hardened Rust input_guard (6px, 500ms Double-Esc, flush, key-up)."""

from __future__ import annotations

import pytest

ALL_MODIFIER_VKS: tuple[int, ...] = (
    0x11,  # VK_CONTROL
    0xA2,  # VK_LCONTROL
    0xA3,  # VK_RCONTROL
    0x12,  # VK_MENU
    0xA4,  # VK_LMENU
    0xA5,  # VK_RMENU
    0x10,  # VK_SHIFT
    0xA0,  # VK_LSHIFT
    0xA1,  # VK_RSHIFT
    0x5B,  # VK_LWIN
    0x5C,  # VK_RWIN
)

LLKHF_INJECTED = 0x10
LLMHF_INJECTED = 0x01
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_MOUSEMOVE = 0x0200
VK_ESCAPE = 0x1B


def test_input_guard_stage15_defaults_and_magic_signature() -> None:
    import sushi_native

    ig = sushi_native.input_guard
    assert hasattr(ig, "SUSHI_SYNTHETIC_EXTRA_INFO")
    magic = int(ig.SUSHI_SYNTHETIC_EXTRA_INFO)
    assert magic != 0

    from sushi.body.os_primitives import SUSHI_SYNTHETIC_EXTRA_INFO as py_magic

    assert py_magic == magic

    guard = ig.NativeInputGuard()
    assert guard.deadzone_px == pytest.approx(6.0)
    assert guard.double_esc_window_ms == 500
    assert guard.abort_flag is False
    assert guard.queued_len == 0
    assert tuple(ig.MODIFIER_VKS) == ALL_MODIFIER_VKS


def test_input_guard_6px_threshold_filters_magic_only_and_flushes_queue() -> None:
    import sushi_native

    ig = sushi_native.input_guard
    magic = int(ig.SUSHI_SYNTHETIC_EXTRA_INFO)
    guard = ig.NativeInputGuard(
        deadzone_px=6.0,
        double_esc_only=False,
        double_esc_window_ms=500,
        require_extra_info=True,
    )
    guard.arm_for_test(expected_x=100, expected_y=100, execution_active=True)

    # Enqueue 5 actions in Rust dispatcher
    for idx in range(5):
        assert guard.enqueue_action(f"step_{idx}", x=100 + idx * 10, y=100) is True
    assert guard.queued_len == 5

    # 1. Sushi-tagged injected move updates expected cursor and does NOT abort
    tripped = guard.simulate_mouse_event(
        x=200,
        y=200,
        flags=LLMHF_INJECTED,
        wparam=WM_MOUSEMOVE,
        dw_extra_info=magic,
    )
    assert tripped is False
    assert guard.abort_flag is False
    assert guard.queued_len == 5

    # 2. Sub-threshold physical drift (<= 6px Euclidean: (204, 204) -> sqrt(32) ~= 5.66px)
    tripped = guard.simulate_mouse_event(
        x=204,
        y=204,
        flags=0,
        wparam=WM_MOUSEMOVE,
        dw_extra_info=0,
    )
    assert tripped is False
    assert guard.abort_flag is False
    assert guard.queued_len == 5

    # 3. Execute 1 step, leaving 4 queued
    popped = guard.dispatch_next_queued_for_test()
    assert popped == "step_0"
    assert guard.queued_len == 4

    # 4. Physical move > 6px ((207, 200) -> 7.0px from (200, 200)) aborts and flushes all 4
    tripped = guard.simulate_mouse_event(
        x=207,
        y=200,
        flags=0,
        wparam=WM_MOUSEMOVE,
        dw_extra_info=0,
    )
    assert tripped is True
    assert guard.abort_flag is True
    assert guard.triggered_reason == "cursor_divergence"
    assert guard.queued_len == 0
    assert guard.flushed_count == 4
    assert guard.dispatch_next_queued_for_test() is None
    assert guard.enqueue_action("after_abort", x=0, y=0) is False


def test_input_guard_untagged_injected_event_triggers_when_extra_info_required() -> None:
    import sushi_native

    ig = sushi_native.input_guard
    guard = ig.NativeInputGuard(
        deadzone_px=6.0,
        double_esc_only=False,
        double_esc_window_ms=500,
        require_extra_info=True,
    )
    guard.arm_for_test(expected_x=50, expected_y=50, execution_active=True)
    # Injected WITHOUT Sushi's magic dwExtraInfo -> treated as external/non-Sushi input -> aborts
    tripped = guard.simulate_keyboard_event(
        vk_code=0x41,
        flags=LLKHF_INJECTED,
        wparam=WM_KEYDOWN,
        dw_extra_info=0,
        now_ms=100,
    )
    assert tripped is True
    assert guard.abort_flag is True
    assert guard.triggered_reason == "keyboard_input"


def test_double_esc_within_500ms_triggers_in_any_mode_and_releases_all_modifiers() -> None:
    import sushi_native

    ig = sushi_native.input_guard
    guard = ig.NativeInputGuard(
        deadzone_px=6.0,
        double_esc_only=False,
        double_esc_window_ms=500,
        require_extra_info=True,
    )
    # Idle / non-DRIVE mode (execution_active=False): normal typing/mouse must NOT abort
    guard.arm_for_test(expected_x=100, expected_y=100, execution_active=False)
    guard.mark_modifiers_held_for_test([0x11, 0x10])  # Ctrl + Shift held

    assert (
        guard.simulate_mouse_event(
            x=500, y=500, flags=0, wparam=WM_MOUSEMOVE, dw_extra_info=0
        )
        is False
    )
    assert (
        guard.simulate_keyboard_event(
            vk_code=0x41, flags=0, wparam=WM_KEYDOWN, dw_extra_info=0, now_ms=100
        )
        is False
    )
    # First Esc + second Esc at 700ms (> 500ms) -> must NOT trip
    assert (
        guard.simulate_keyboard_event(
            vk_code=VK_ESCAPE, flags=0, wparam=WM_KEYDOWN, dw_extra_info=0, now_ms=200
        )
        is False
    )
    assert (
        guard.simulate_keyboard_event(
            vk_code=VK_ESCAPE, flags=0, wparam=WM_KEYUP, dw_extra_info=0, now_ms=240
        )
        is False
    )
    assert (
        guard.simulate_keyboard_event(
            vk_code=VK_ESCAPE, flags=0, wparam=WM_KEYDOWN, dw_extra_info=0, now_ms=750
        )
        is False
    )
    assert (
        guard.simulate_keyboard_event(
            vk_code=VK_ESCAPE, flags=0, wparam=WM_KEYUP, dw_extra_info=0, now_ms=790
        )
        is False
    )
    # Third Esc at 1050ms (300ms after 750ms <= 500ms) -> TRIPS & releases ALL 11 modifiers!
    assert (
        guard.simulate_keyboard_event(
            vk_code=VK_ESCAPE, flags=0, wparam=WM_KEYDOWN, dw_extra_info=0, now_ms=1050
        )
        is True
    )
    assert guard.abort_flag is True
    assert guard.triggered_reason == "escape_key"
    released = guard.recorded_modifier_releases()
    assert tuple(released) == ALL_MODIFIER_VKS
