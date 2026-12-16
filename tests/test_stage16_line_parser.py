"""Stage 16 Slice 2 tests: Action DSL, streaming LineParser, fast-path, and executor wiring."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from sushi.body.executor import ActionExecutor
from sushi.body.fast_path import FastPathRouter, OSHandlers
from sushi.body.modes import DemoScriptProvider, DesktopAction, ExecutionMode
from sushi.brain.line_parser import CommandKind, LineParseError, LineParser
from sushi.core.memory import MemoryStore
from sushi.safety.gate import SafetyGate, SafetyTier


def _make_memory(tmp_path: Path) -> MemoryStore:
    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("# SOUL\nTest", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("# USER\nOwner", encoding="utf-8")
    return MemoryStore(data_dir=data_dir, config_dir=cfg_dir, root_dir=tmp_path)


def test_line_parser_all_15_commands_and_desktop_action_mapping() -> None:
    """LineParser parses every Stage 16 DSL command and maps UI commands to DesktopAction."""
    parser = LineParser(frame_width=1920, frame_height=1080)
    script = "\n".join(
        [
            "# Comment line ignored",
            "",
            "click_id 1",
            "double_click_id 2",
            "right_click_id 3",
            "click 100 200",
            "double_click 300 400",
            'type_id 4 "hello \\"world\\"\\\\path"',
            'type "plain text"',
            "key ctrl+k",
            "scroll down 5",
            "zoom 10 20 400 300",
            'wait_ui "Save Draft" 1500',
            'guide_id 2 "Click Save Draft"',
            'guide 500 600 "Look here"',
            'ask "Which file should I open?"',
            'done "All steps finished."',
            "",
        ]
    )
    cmds = parser.feed(script)
    assert len(cmds) == 15
    assert [c.kind for c in cmds] == [
        CommandKind.CLICK_ID,
        CommandKind.DOUBLE_CLICK_ID,
        CommandKind.RIGHT_CLICK_ID,
        CommandKind.CLICK,
        CommandKind.DOUBLE_CLICK,
        CommandKind.TYPE_ID,
        CommandKind.TYPE,
        CommandKind.KEY,
        CommandKind.SCROLL,
        CommandKind.ZOOM,
        CommandKind.WAIT_UI,
        CommandKind.GUIDE_ID,
        CommandKind.GUIDE,
        CommandKind.ASK,
        CommandKind.DONE,
    ]
    assert cmds[2].to_desktop_action() == DesktopAction(
        action_type="click", target_id=3, button="right"
    )
    assert cmds[5].text == 'hello "world"\\path'
    assert cmds[5].to_desktop_action() == DesktopAction(
        action_type="type", target_id=4, value='hello "world"\\path'
    )
    assert cmds[7].to_desktop_action() == DesktopAction(action_type="hotkey", keys="ctrl+k")
    assert cmds[8].to_desktop_action() == DesktopAction(
        action_type="scroll", direction="down", amount=5
    )
    assert cmds[9].x == 10 and cmds[9].y == 20 and cmds[9].width == 400 and cmds[9].height == 300
    assert cmds[9].to_desktop_action() is None
    assert cmds[10].text == "Save Draft" and cmds[10].timeout_ms == 1500
    assert cmds[13].to_desktop_action() is None
    assert cmds[14].to_desktop_action() is None


def test_line_parser_arbitrary_mid_token_chunks_and_crlf() -> None:
    """LineParser emits line 1 immediately upon \\n even under 1-char or mid-token splits."""
    parser = LineParser(frame_width=1920, frame_height=1080)
    full = 'type_id 7 "a\\nb # kept"\r\nclick_id 2\n'
    emitted = []
    for ch in full:
        out = parser.feed(ch)
        if out:
            emitted.extend(out)
            if len(emitted) == 1:
                # Line 1 emitted BEFORE line 2 arrives
                assert emitted[0].kind == CommandKind.TYPE_ID
                assert emitted[0].text == "a\nb # kept"
    assert len(emitted) == 2
    assert emitted[1].kind == CommandKind.CLICK_ID
    assert emitted[1].target_id == 2


def test_line_parser_bounds_and_syntax_validation() -> None:
    """LineParser rejects out-of-bounds coordinates, invalid zoom rects, and bad syntax."""
    parser = LineParser(frame_width=1280, frame_height=720)
    with pytest.raises(LineParseError, match="out of bounds"):
        parser.feed("click 1280 100\n")
    with pytest.raises(LineParseError, match="out of bounds"):
        parser.feed("zoom 1000 100 300 100\n")
    with pytest.raises(LineParseError, match="Unknown"):
        parser.feed("hack_system 1\n")
    with pytest.raises(LineParseError, match="Unterminated"):
        parser.feed('type "unclosed\n')
    with pytest.raises(LineParseError, match="direction"):
        parser.feed("scroll diagonal 3\n")
    with pytest.raises(LineParseError, match="positive"):
        parser.feed("click_id 0\n")


@pytest.mark.asyncio
async def test_fast_path_scroll_and_stop_sub_5ms(tmp_path: Path) -> None:
    """FastPathRouter handles scroll and stop locally under 5 ms via SafetyGate."""
    mem = _make_memory(tmp_path)
    try:
        gate = SafetyGate(mem)
        scrolled: list[tuple[str, int]] = []
        stopped: list[str] = []

        handlers = OSHandlers(
            scroll_fn=lambda d, a: scrolled.append((d, a)) or f"Scrolled {d} {a}",
            stop_fn=lambda: stopped.append("stopped") or "Stopped active actions.",
        )
        fp = FastPathRouter(safety_gate=gate, handlers=handlers)

        t0 = time.perf_counter()
        res_scroll = await fp.handle("Hey Sushi, scroll down 4")
        res_stop = await fp.handle("stop")
        elapsed_ms = (time.perf_counter() - t0) * 1000.0

        assert res_scroll.matched is True
        assert res_scroll.intent == "scroll"
        assert res_scroll.tier == SafetyTier.YELLOW
        assert scrolled == [("down", 4)]

        assert res_stop.matched is True
        assert res_stop.intent == "stop"
        assert res_stop.tier == SafetyTier.GREEN
        assert stopped == ["stopped"]
        assert elapsed_ms < 25.0  # generous CI guard around <= 5ms target
    finally:
        mem.close()


@pytest.mark.asyncio
async def test_executor_supports_right_click_and_drive_scroll(tmp_path: Path) -> None:
    """ActionExecutor handles DRIVE scroll and right_click_id cleanly."""
    mem = _make_memory(tmp_path)
    try:
        gate = SafetyGate(mem)
        demo = DemoScriptProvider.default_offline_suite()

        clicks: list[tuple[int, int, str]] = []
        scrolls: list[tuple[str, int]] = []

        class _FakeGuard:
            abort_flag = False

            def hooks_alive(self) -> bool:
                return True

            def reset_trigger(self) -> None:
                return None

            def set_expected_cursor(self, x: int, y: int) -> None:
                return None

            def set_execution_active(self, active: bool) -> None:
                return None

            def stop(self) -> None:
                return None

        executor = ActionExecutor(
            safety_gate=gate,
            observe_fn=lambda: demo.observation,
            mouse_click_fn=lambda x, y, button="left", **_: clicks.append((x, y, button)) or "ok",
            mouse_scroll_fn=(
                lambda direction, amount, **_: scrolls.append((direction, amount)) or "ok"
            ),
            default_mode=ExecutionMode.DRIVE,
        )
        executor.attach_guard_for_test(_FakeGuard(), mode=ExecutionMode.DRIVE)

        res_rc = await executor.execute(
            DesktopAction(action_type="click", target_id=2, button="right")
        )
        assert res_rc.ok is True
        assert clicks and clicks[0][2] == "right"

        res_sc = await executor.execute(
            DesktopAction(action_type="scroll", direction="down", amount=3)
        )
        assert res_sc.ok is True
        assert scrolls == [("down", 3)]
    finally:
        mem.close()
