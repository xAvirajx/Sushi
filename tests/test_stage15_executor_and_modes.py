"""Stage 15 Slice 4 tests: 4-Mode Executor, ActionQueue, Hard Takeover & DEMO mode."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest


def _make_memory(tmp_path: Path) -> Any:
    from sushi.core.memory import MemoryStore

    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("# SOUL\nTest", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("# USER\nOwner", encoding="utf-8")
    return MemoryStore(data_dir=data_dir, config_dir=cfg_dir, root_dir=tmp_path)


def _sample_observation() -> Any:
    from sushi.vision.observer import ActiveWindowMeta, DesktopObservation, UiaControlRecord

    controls = (
        UiaControlRecord(
            id=1,
            hwnd=5050,
            runtime_id=(42, 1),
            name="Save Draft",
            control_type="Button",
            automation_id="btn_save",
            class_name="Button",
            value=None,
            bbox_screen=(100, 200, 220, 240),
            bbox_normalized=(0.1, 0.2, 0.22, 0.24),
            is_enabled=True,
            is_offscreen=False,
            is_password=False,
            supported_patterns=("Invoke",),
        ),
        UiaControlRecord(
            id=2,
            hwnd=5050,
            runtime_id=(42, 2),
            name="Canvas",
            control_type="Pane",
            automation_id="canvas_pane",
            class_name="Pane",
            value=None,
            bbox_screen=(300, 300, 700, 600),
            bbox_normalized=(0.3, 0.3, 0.7, 0.6),
            is_enabled=True,
            is_offscreen=False,
            is_password=False,
            supported_patterns=(),
        ),
        UiaControlRecord(
            id=3,
            hwnd=5050,
            runtime_id=(42, 3),
            name="Send Email",
            control_type="Button",
            automation_id="btn_send",
            class_name="Button",
            value=None,
            bbox_screen=(400, 500, 480, 540),
            bbox_normalized=(0.4, 0.5, 0.48, 0.54),
            is_enabled=True,
            is_offscreen=False,
            is_password=False,
            supported_patterns=("Invoke",),
        ),
    )
    return DesktopObservation(
        timestamp=1.0,
        window=ActiveWindowMeta(
            hwnd=5050,
            pid=999,
            process_name="notepad.exe",
            title="Draft - Editor",
            bbox_screen=(0, 0, 1920, 1080),
            dpi_scale=1.25,
        ),
        frame_hash=123456,
        frame_unchanged=False,
        raw_frame=b"",
        som_frame=b"",
        image_format="png",
        width=1920,
        height=1080,
        source_width=1920,
        source_height=1080,
        origin_x=0,
        origin_y=0,
        dpi_scale=1.25,
        controls=controls,
        controls_text="",
    )


class _SpyUiaBackend:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def uia_invoke(self, **kwargs: Any) -> Any:
        import sushi_native

        self.calls.append(("uia_invoke", kwargs))
        if kwargs.get("runtime_id") == [42, 2]:
            return sushi_native.uia_actions.UiaActionResult(
                False, "invoke", "PatternUnsupported", "No InvokePattern"
            )
        return sushi_native.uia_actions.UiaActionResult(True, "invoke", None, "Invoked")

    def uia_set_value(self, **kwargs: Any) -> Any:
        import sushi_native

        self.calls.append(("uia_set_value", kwargs))
        return sushi_native.uia_actions.UiaActionResult(True, "set_value", None, "Set")

    def uia_toggle(self, **kwargs: Any) -> Any:
        import sushi_native

        self.calls.append(("uia_toggle", kwargs))
        return sushi_native.uia_actions.UiaActionResult(
            True, "toggle", None, "Toggled", state="On"
        )

    def uia_select(self, **kwargs: Any) -> Any:
        import sushi_native

        self.calls.append(("uia_select", kwargs))
        return sushi_native.uia_actions.UiaActionResult(
            True, "select", None, "Selected", state="Selected"
        )

    def uia_scroll(self, **kwargs: Any) -> Any:
        import sushi_native

        self.calls.append(("uia_scroll", kwargs))
        return sushi_native.uia_actions.UiaActionResult(True, "scroll", None, "Scrolled")

    def uia_expand_collapse(self, **kwargs: Any) -> Any:
        import sushi_native

        self.calls.append(("uia_expand_collapse", kwargs))
        return sushi_native.uia_actions.UiaActionResult(
            True, "expand_collapse", None, "Expanded", state="Expanded"
        )

    def uia_focus(self, **kwargs: Any) -> Any:
        import sushi_native

        self.calls.append(("uia_focus", kwargs))
        return sushi_native.uia_actions.UiaActionResult(True, "focus", None, "Focused")


async def test_background_dry_run_guide_and_drive_mode_contracts(tmp_path: Path) -> None:
    from sushi.body.executor import ActionExecutor
    from sushi.body.modes import (
        BackgroundUnsupportedResult,
        CursorProfile,
        DesktopAction,
        ExecutionMode,
    )
    from sushi.safety.gate import SafetyGate

    mem = _make_memory(tmp_path)
    try:
        gate = SafetyGate(mem, gui_confirmation_timeout_s=0.2)
        obs = _sample_observation()
        uia_spy = _SpyUiaBackend()
        os_calls: list[tuple[str, Any]] = []
        dry_events: list[Any] = []
        guide_steps: list[Any] = []

        executor = ActionExecutor(
            safety_gate=gate,
            observe_fn=lambda: obs,
            uia_actions_backend=uia_spy,
            refresh_bbox_fn=lambda rid, hwnd: (110, 210, 230, 250) if rid == (42, 1) else None,
            mouse_move_fn=lambda x, y, **kw: os_calls.append(("move", (x, y, kw))),
            mouse_click_fn=lambda x, y, **kw: os_calls.append(("click", (x, y, kw))),
            mouse_double_click_fn=lambda x, y, **kw: os_calls.append(("dblclick", (x, y, kw))),
            type_text_fn=lambda text, **kw: os_calls.append(("type", text)),
            hotkey_fn=lambda keys, **kw: os_calls.append(("hotkey", keys)),
            on_dry_run_event=dry_events.append,
            on_guide_step=guide_steps.append,
        )

        # 1. Default mode is BACKGROUND; invokes UIA without moving mouse
        assert executor.mode == ExecutionMode.BACKGROUND
        res_bg = await executor.execute(
            DesktopAction(action_type="invoke", target_id=1),
            mode=ExecutionMode.BACKGROUND,
        )
        assert res_bg.ok is True
        assert len(uia_spy.calls) == 1
        assert os_calls == []

        # Unsupported UIA pattern returns BackgroundUnsupportedResult offering DRIVE elevation
        res_unsup = await executor.execute(
            DesktopAction(action_type="invoke", target_id=2),
            mode=ExecutionMode.BACKGROUND,
        )
        assert res_unsup.ok is False
        assert isinstance(res_unsup.unsupported, BackgroundUnsupportedResult)
        assert res_unsup.unsupported.suggested_mode == ExecutionMode.DRIVE
        assert res_unsup.unsupported.elevation_offered is True
        assert os_calls == []

        # 2. DRY_RUN emits planned-action event and executes ZERO OS/UIA mutating calls
        uia_count_before = len(uia_spy.calls)
        res_dry = await executor.execute(
            DesktopAction(action_type="invoke", target_id=1),
            mode=ExecutionMode.DRY_RUN,
        )
        assert res_dry.ok is True
        assert res_dry.dry_run_event is not None
        assert res_dry.dry_run_event.target_id == 1
        assert res_dry.dry_run_event.target_coords == (170, 230)
        assert len(dry_events) == 1
        assert len(uia_spy.calls) == uia_count_before
        assert os_calls == []

        # 3. GUIDE emits GuideStep with 8-turn rolling context and ZERO OS/UIA mutating calls
        for idx in range(10):
            res_guide = await executor.execute(
                DesktopAction(action_type="click", target_id=1, label=f"Step {idx}"),
                mode=ExecutionMode.GUIDE,
            )
            assert res_guide.ok is True
            assert res_guide.guide_step is not None
            assert res_guide.guide_step.target_id == 1
            assert res_guide.guide_step.step_index == idx
        assert len(guide_steps) == 10
        assert len(executor.guide_session.history()) == 8
        assert len(uia_spy.calls) == uia_count_before
        assert os_calls == []

        # 4. DRIVE uses fresh UIA bbox centroid first, vision fallback when UIA unavailable
        import sushi_native

        guard = sushi_native.input_guard.NativeInputGuard(
            deadzone_px=6.0, double_esc_window_ms=500, require_extra_info=True
        )
        guard.arm_for_test(expected_x=0, expected_y=0, execution_active=True)
        executor.attach_guard_for_test(guard, mode=ExecutionMode.DRIVE)
        executor.set_cursor_profile(CursorProfile.DELIBERATE)

        res_drive = await executor.execute(
            DesktopAction(action_type="click", target_id=1),
            mode=ExecutionMode.DRIVE,
        )
        assert res_drive.ok is True
        assert os_calls[-1][0] == "click"
        assert os_calls[-1][1][0:2] == (170, 230)
        assert os_calls[-1][1][2]["speed"] == "deliberate"

        # Vision fallback when UIA #99 unavailable
        res_vis = await executor.execute(
            DesktopAction(
                action_type="click",
                target_id=99,
                label="Canvas",
                vision_coords=(888, 444),
            ),
            mode=ExecutionMode.DRIVE,
        )
        assert res_vis.ok is True
        assert os_calls[-1][1][0:2] == (888, 444)
    finally:
        gate.close()
        mem.close()


async def test_drive_mode_refuses_to_arm_when_hook_binding_fails(tmp_path: Path) -> None:
    from sushi.body.executor import ActionExecutor, InputGuardUnavailableError
    from sushi.body.modes import ExecutionMode
    from sushi.safety.gate import SafetyGate

    class _FailingGuard:
        def start(self, *_args: Any, **_kwargs: Any) -> bool:
            return False

        def hooks_alive(self) -> bool:
            return False

        def stop(self) -> None:
            return None

    mem = _make_memory(tmp_path)
    try:
        gate = SafetyGate(mem)
        executor = ActionExecutor(
            safety_gate=gate,
            input_guard_factory=lambda **_kw: _FailingGuard(),
        )
        with pytest.raises(InputGuardUnavailableError):
            executor.arm(ExecutionMode.DRIVE)
        assert executor.armed is False
    finally:
        gate.close()
        mem.close()


async def test_mid_batch_6px_takeover_flushes_queue_to_zero_and_halts_remaining(
    tmp_path: Path,
) -> None:
    import sushi_native

    from sushi.body.executor import ActionExecutor
    from sushi.body.modes import DesktopAction, ExecutionMode
    from sushi.safety.gate import SafetyGate

    mem = _make_memory(tmp_path)
    try:
        gate = SafetyGate(mem)
        obs = _sample_observation()
        executed_steps: list[int] = []
        guard = sushi_native.input_guard.NativeInputGuard(
            deadzone_px=6.0, double_esc_window_ms=500, require_extra_info=True
        )
        guard.arm_for_test(expected_x=100, expected_y=100, execution_active=True)

        def _click_and_nudge(x: int, y: int, **_kw: Any) -> str:
            executed_steps.append(len(executed_steps) + 1)
            if len(executed_steps) == 1:
                # Simulate > 6px human physical mouse movement immediately after step 1!
                guard.simulate_mouse_event(x=x + 12, y=y, flags=0, wparam=0x0200, dw_extra_info=0)
            return "clicked"

        executor = ActionExecutor(
            safety_gate=gate,
            observe_fn=lambda: obs,
            mouse_click_fn=_click_and_nudge,
        )
        executor.attach_guard_for_test(guard, mode=ExecutionMode.DRIVE)

        batch = [DesktopAction(action_type="click", target_id=1) for _ in range(5)]
        results = await executor.execute_batch(batch, mode=ExecutionMode.DRIVE)

        assert len(executed_steps) == 1
        assert len(results) == 1
        assert executor.action_queue.qsize() == 0
        assert guard.queued_len == 0
        assert guard.abort_flag is True
        assert gate.user_control_active is True
    finally:
        gate.close()
        mem.close()


async def test_demo_mode_offline_scripted_sequences_cover_all_modes_and_safety(
    tmp_path: Path,
) -> None:
    from sushi.body.executor import ActionExecutor
    from sushi.body.modes import DemoScriptProvider, ExecutionMode
    from sushi.safety.gate import ApprovalTimeoutError, SafetyGate

    mem = _make_memory(tmp_path)
    try:
        gate = SafetyGate(mem, gui_confirmation_timeout_s=0.05)
        provider = DemoScriptProvider.default_offline_suite()
        executor = ActionExecutor(
            safety_gate=gate,
            demo_provider=provider,
        )

        safe_results = await executor.run_demo_sequence("safe_walkthrough")
        assert len(safe_results) >= 3
        assert all(r.ok for r in safe_results)
        assert any(r.mode == ExecutionMode.GUIDE for r in safe_results)
        assert any(r.mode == ExecutionMode.DRY_RUN for r in safe_results)
        assert any(r.mode == ExecutionMode.BACKGROUND for r in safe_results)

        with pytest.raises(ApprovalTimeoutError):
            await executor.run_demo_sequence("irreversible_payment")
    finally:
        gate.close()
        mem.close()


async def test_background_send_email_requires_confirmation_and_drive_arms_live_hooks(
    tmp_path: Path,
) -> None:
    import asyncio
    import sys

    from sushi.body.executor import ActionExecutor, compute_interior_centroid
    from sushi.body.modes import DesktopAction, ExecutionMode
    from sushi.safety.gate import ApprovalTimeoutError, ConfirmationState, SafetyGate

    assert compute_interior_centroid(
        (100, 200, 140, 240), dpi_scale=1.5, coords_are_logical=True
    ) == (180, 330)

    mem = _make_memory(tmp_path)
    try:
        gate = SafetyGate(mem, gui_confirmation_timeout_s=0.05)
        obs = _sample_observation()
        uia_spy = _SpyUiaBackend()
        prompts: list[dict[str, Any]] = []

        async def _on_prompt(p: dict[str, Any]) -> None:
            prompts.append(p)

        executor = ActionExecutor(
            safety_gate=gate,
            observe_fn=lambda: obs,
            uia_actions_backend=uia_spy,
            on_confirmation_prompt=_on_prompt,
        )

        # Control #3 is "Send Email" -> paused in PENDING_CONFIRMATION, defaults to DENY on timeout
        with pytest.raises(ApprovalTimeoutError):
            await executor.execute(
                DesktopAction(action_type="invoke", target_id=3),
                mode=ExecutionMode.BACKGROUND,
            )
        assert uia_spy.calls == []
        assert len(prompts) == 1
        assert prompts[0]["state"] == ConfirmationState.PENDING_CONFIRMATION.value

        # Now approve explicitly via voice and confirm execution completes
        prompts.clear()
        task = asyncio.create_task(
            executor.execute(
                DesktopAction(action_type="invoke", target_id=3),
                mode=ExecutionMode.BACKGROUND,
            )
        )
        while not prompts:
            await asyncio.sleep(0.005)
        gate.confirm_gui_action(prompts[0]["request_id"], approved=True, source="voice")
        res = await task
        assert res.ok is True
        assert len(uia_spy.calls) == 1

        # Real Win32 hook binding test for DRIVE mode
        if sys.platform == "win32":
            assert executor.arm(ExecutionMode.DRIVE) is True
            assert executor.armed is True
            executor.disarm()
            assert executor.armed is False
    finally:
        gate.close()
        mem.close()


async def test_def14_background_mode_vision_coords_returns_background_unsupported(
    tmp_path: Path,
) -> None:
    """DEF-14: Raw vision_coords and non-UIA <canvas> targets return BackgroundUnsupported."""
    from sushi.body.executor import ActionExecutor
    from sushi.body.modes import BackgroundUnsupportedResult, DesktopAction, ExecutionMode
    from sushi.safety.gate import SafetyGate

    mem = _make_memory(tmp_path)
    try:
        gate = SafetyGate(mem, gui_confirmation_timeout_s=0.1)
        os_calls: list[tuple[str, Any]] = []

        class _CanvasObserver:
            def __init__(self, hit: dict[str, Any] | None) -> None:
                self._hit = hit

            def resolve_element_at_point(
                self, _x: int, _y: int, **_kw: Any
            ) -> dict[str, Any] | None:
                return self._hit

        class _FailIfCalledUia(_SpyUiaBackend):
            def uia_invoke(self, **kwargs: Any) -> Any:
                import sushi_native

                self.calls.append(("uia_invoke", kwargs))
                return sushi_native.uia_actions.UiaActionResult(
                    False, "invoke", "ElementNotFound", "No element found"
                )

        uia_spy = _FailIfCalledUia()
        # Case 1: raw vision_coords with no observer/UIA hit
        ex1 = ActionExecutor(
            safety_gate=gate,
            observer=_CanvasObserver(None),  # type: ignore[arg-type]
            uia_actions_backend=uia_spy,
            mouse_move_fn=lambda x, y, **kw: os_calls.append(("move", (x, y))),
            mouse_click_fn=lambda x, y, **kw: os_calls.append(("click", (x, y))),
        )
        res1 = await ex1.execute(
            DesktopAction(
                action_type="click",
                label="canvas",
                window_title="Sandbox - Chrome",
                process_name="chrome.exe",
                vision_coords=(500, 350),
            ),
            mode=ExecutionMode.BACKGROUND,
        )
        assert res1.ok is False
        assert res1.error_code == "BackgroundUnsupported"
        assert isinstance(res1.unsupported, BackgroundUnsupportedResult)
        assert res1.unsupported.error_code == "BackgroundUnsupported"
        assert res1.unsupported.suggested_mode == ExecutionMode.DRIVE
        assert res1.unsupported.elevation_offered is True
        assert "drive" in res1.message.lower()
        assert os_calls == []
        assert uia_spy.calls == []

        # Case 2: <canvas> point hit with runtime_id but empty supported_patterns=()
        ex2 = ActionExecutor(
            safety_gate=gate,
            observer=_CanvasObserver(  # type: ignore[arg-type]
                {
                    "hwnd": 77,
                    "runtime_id": (77, 9),
                    "window_title": "Sandbox - Chrome",
                    "process_name": "chrome.exe",
                    "control_name": "canvas",
                    "control_type": "Custom",
                    "supported_patterns": (),
                }
            ),
            uia_actions_backend=uia_spy,
            mouse_move_fn=lambda x, y, **kw: os_calls.append(("move", (x, y))),
            mouse_click_fn=lambda x, y, **kw: os_calls.append(("click", (x, y))),
        )
        res2 = await ex2.execute(
            DesktopAction(action_type="click", vision_coords=(510, 360)),
            mode=ExecutionMode.BACKGROUND,
        )
        assert res2.ok is False
        assert res2.error_code == "BackgroundUnsupported"
        assert isinstance(res2.unsupported, BackgroundUnsupportedResult)
        assert res2.unsupported.suggested_mode == ExecutionMode.DRIVE
        assert res2.unsupported.elevation_offered is True
        assert os_calls == []
        assert uia_spy.calls == []
    finally:
        gate.close()
        mem.close()


def test_natural_mode_switch_replay_and_persistence(tmp_path: Path) -> None:
    """FIX 1.2: Natural mode switch phrases work, replay pending elevation tasks, and persist."""
    from collections.abc import AsyncIterator, Sequence

    from fastapi.testclient import TestClient

    from sushi.body.fast_path import OSHandlers
    from sushi.core.config import SushiConfig
    from sushi.core.router import ChatMessage, StreamChunk, TaskProfile
    from sushi.server.app import create_app

    class _ModeRouter:
        def __init__(self) -> None:
            self.calls = 0

        async def stream(
            self,
            _messages: Sequence[ChatMessage],
            *,
            profile: TaskProfile = TaskProfile.FAST,
            **_kwargs: object,
        ) -> AsyncIterator[StreamChunk]:
            self.calls += 1
            if self.calls == 1:
                yield StreamChunk(
                    delta='{"tool":"focus_window","args":{"title":"Chrome"}}',
                    provider="gemini",
                    model="gemini-3.8-flash",
                )
            elif self.calls == 2:
                yield StreamChunk(
                    delta="Please switch to drive mode so I can focus Chrome.",
                    provider="gemini",
                    model="gemini-3.8-flash",
                )
            elif self.calls == 3:
                yield StreamChunk(
                    delta='{"tool":"focus_window","args":{"title":"Chrome"}}',
                    provider="gemini",
                    model="gemini-3.8-flash",
                )
            else:
                yield StreamChunk(
                    delta="Focused Chrome in drive mode.",
                    provider="gemini",
                    model="gemini-3.8-flash",
                )

        async def aclose(self) -> None:
            return None

    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("# SOUL\nYou are Sushi.", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("# USER\nOwner", encoding="utf-8")
    cfg = SushiConfig(
        app_secret="mode-secret-123",
        gemini_api_key="gk",
        data_dir=data_dir,
        config_dir=cfg_dir,
    )
    mem = _make_memory(tmp_path)
    focused: list[str] = []
    handlers = OSHandlers(
        workspace_dir=data_dir / "workspace",
        focus_window_fn=lambda t: focused.append(t) or f"Focused {t}",
    )
    router = _ModeRouter()
    app = create_app(cfg, memory=mem, router=router, os_handlers=handlers)  # type: ignore[arg-type]
    with TestClient(app) as client:
        assert client.post("/api/auth/login", json={"secret": "mode-secret-123"}).status_code == 200
        # 1. focus_window in background mode triggers BackgroundUnsupported & queues elevation task
        with client.websocket_connect("/ws", headers={"Origin": "http://testserver"}) as ws:
            ws.send_json(
                {
                    "type": "user_message",
                    "session_id": "ms1",
                    "text": "please bring the Chrome window forward for me",
                }
            )
            for _ in range(30):
                ev = ws.receive_json()
                if ev["type"] == "assistant_done":
                    break
        assert focused == []

        # 2. Natural affirmation + generic continuation switches to drive AND replays pending task!
        with client.websocket_connect("/ws", headers={"Origin": "http://testserver"}) as ws:
            ws.send_json(
                {
                    "type": "user_message",
                    "session_id": "ms1",
                    "text": "Yes, switch to drive mode and perform.",
                }
            )
            events: list[dict[str, object]] = []
            for _ in range(40):
                ev = ws.receive_json()
                events.append(ev)
                if ev["type"] == "assistant_done":
                    break
        assert focused == ["Chrome"]
        assert client.get("/api/presence/status").json()["execution_mode"] == "drive"

        # 3. Bare "switch back to background mode" flips mode cleanly without LLM call
        calls_before = router.calls
        with client.websocket_connect("/ws", headers={"Origin": "http://testserver"}) as ws:
            ws.send_json(
                {
                    "type": "user_message",
                    "session_id": "ms1",
                    "text": "switch back to background mode",
                }
            )
            for _ in range(15):
                ev = ws.receive_json()
                if ev["type"] == "assistant_done":
                    break
        assert router.calls == calls_before
        assert client.get("/api/presence/status").json()["execution_mode"] == "background"

        # 4. Persistence across restart: switch to drive, build fresh app2
        with client.websocket_connect("/ws", headers={"Origin": "http://testserver"}) as ws:
            ws.send_json(
                {
                    "type": "user_message",
                    "session_id": "ms1",
                    "text": "switch to drive mode",
                }
            )
            for _ in range(15):
                ev = ws.receive_json()
                if ev["type"] == "assistant_done":
                    break
    app2 = create_app(cfg)
    with TestClient(app2) as client2:
        assert (
            client2.post("/api/auth/login", json={"secret": "mode-secret-123"}).status_code == 200
        )
        assert client2.get("/api/presence/status").json()["execution_mode"] == "drive"
    mem.close()
