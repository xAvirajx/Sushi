"""Stage 10 Slice 2 tests: Customizable cursor glide & typing action speed."""

from __future__ import annotations

import pytest

from sushi.body.fast_path import FastPathRouter
from sushi.body.os_primitives import (
    ACTION_SPEED_PROFILES,
    OSPrimitiveError,
    click_mouse_win32,
    get_action_speed,
    get_action_speed_profile,
    move_mouse_win32,
    send_win32_text,
    set_action_speed,
)
from sushi.body.safety import SafetyGate
from sushi.core.config import ConfigError, load_config


def test_stage10_config_action_speed_validation(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SUSHI_ACTION_SPEED", "deliberate")
    cfg = load_config()
    assert cfg.action_speed == "deliberate"

    monkeypatch.setenv("SUSHI_ACTION_SPEED", "invalid_speed")
    with pytest.raises(ConfigError):
        load_config()


def test_stage10_action_speed_profiles_exact_specs() -> None:
    delib = ACTION_SPEED_PROFILES["deliberate"]
    assert delib.glide_ms == 280
    assert delib.glide_steps == 18
    assert delib.key_delay_ms == 25

    norm = ACTION_SPEED_PROFILES["normal"]
    assert norm.glide_ms == 90
    assert norm.key_delay_ms == 8

    inst = ACTION_SPEED_PROFILES["instant"]
    assert inst.glide_ms == 0
    assert inst.key_delay_ms == 0


def test_stage10_set_action_speed_live_and_rejects_invalid() -> None:
    prev = get_action_speed()
    try:
        set_action_speed("deliberate")
        assert get_action_speed() == "deliberate"
        assert get_action_speed_profile().glide_ms == 280

        set_action_speed("instant")
        assert get_action_speed() == "instant"

        with pytest.raises(OSPrimitiveError):
            set_action_speed("ludicrous")
    finally:
        set_action_speed(prev)


def test_stage10_move_mouse_deliberate_ease_out_18_steps() -> None:
    moves: list[tuple[int, int]] = []
    sleeps: list[float] = []

    res = move_mouse_win32(
        1000,
        500,
        speed="deliberate",
        start_pos=(0, 0),
        move_fn=lambda x, y: moves.append((x, y)),
        sleep_fn=lambda s: sleeps.append(s),
    )
    assert "1000" in res and "500" in res
    assert len(moves) == 18
    assert moves[-1] == (1000, 500)
    # Ease-out: first step travels more than last step
    first_dx = moves[0][0]
    last_dx = moves[-1][0] - moves[-2][0]
    assert first_dx > last_dx
    assert pytest.approx(sum(sleeps), rel=0.05) == 0.280


def test_stage10_move_mouse_normal_and_instant_profiles() -> None:
    norm_moves: list[tuple[int, int]] = []
    norm_sleeps: list[float] = []
    move_mouse_win32(
        900,
        450,
        speed="normal",
        start_pos=(0, 0),
        move_fn=lambda x, y: norm_moves.append((x, y)),
        sleep_fn=lambda s: norm_sleeps.append(s),
    )
    assert norm_moves[-1] == (900, 450)
    assert len(norm_moves) > 1
    assert pytest.approx(sum(norm_sleeps), rel=0.05) == 0.090

    inst_moves: list[tuple[int, int]] = []
    inst_sleeps: list[float] = []
    move_mouse_win32(
        900,
        450,
        speed="instant",
        start_pos=(0, 0),
        move_fn=lambda x, y: inst_moves.append((x, y)),
        sleep_fn=lambda s: inst_sleeps.append(s),
    )
    assert inst_moves == [(900, 450)]
    assert inst_sleeps == []


def test_stage10_click_mouse_updates_expected_cursor_and_clicks() -> None:
    events: list[str] = []
    click_mouse_win32(
        640,
        360,
        speed="instant",
        start_pos=(0, 0),
        move_fn=lambda x, y: events.append(f"move:{x},{y}"),
        click_fn=lambda btn: events.append(f"click:{btn}"),
        sleep_fn=lambda _s: None,
    )
    assert events == ["move:640,360", "click:left"]


def test_stage10_send_win32_text_honors_cadence_and_instant_bulk() -> None:
    delib_sleeps: list[float] = []
    delib_chars: list[tuple[int, bool]] = []
    send_win32_text(
        "abc",
        speed="deliberate",
        unicode_event_fn=lambda cu, up: delib_chars.append((cu, up)),
        sleep_fn=lambda s: delib_sleeps.append(s),
    )
    assert len(delib_chars) == 6
    assert len(delib_sleeps) == 2
    assert all(pytest.approx(s, rel=0.01) == 0.025 for s in delib_sleeps)

    norm_sleeps: list[float] = []
    send_win32_text(
        "abc",
        speed="normal",
        unicode_event_fn=lambda _cu, _up: None,
        sleep_fn=lambda s: norm_sleeps.append(s),
    )
    assert len(norm_sleeps) == 2
    assert all(pytest.approx(s, rel=0.01) == 0.008 for s in norm_sleeps)

    bulk_calls: list[str] = []
    inst_sleeps: list[float] = []
    send_win32_text(
        "hello",
        speed="instant",
        bulk_text_fn=lambda txt: bulk_calls.append(txt),
        sleep_fn=lambda s: inst_sleeps.append(s),
    )
    assert bulk_calls == ["hello"]
    assert inst_sleeps == []


@pytest.mark.asyncio
async def test_stage10_fast_path_voice_commands_switch_action_speed() -> None:
    class _StubMemory:
        def register_approval_listener(self, _cb: object) -> object:
            return lambda: None

        def log_audit(self, *_args: object, **_kwargs: object) -> None:
            return None

    gate = SafetyGate(memory=_StubMemory())  # type: ignore[arg-type]
    prev = get_action_speed()
    try:
        router = FastPathRouter(safety_gate=gate)
        r1 = await router.handle("slow down your mouse")
        assert r1.matched is True
        assert get_action_speed() == "deliberate"

        r2 = await router.handle("move mouse faster")
        assert r2.matched is True
        assert get_action_speed() == "instant"

        r3 = await router.handle("set mouse speed to normal")
        assert r3.matched is True
        assert get_action_speed() == "normal"
    finally:
        set_action_speed(prev)
