"""Stage 16 Slice 3 tests: Parallel DecisionBrain & closed-loop BrainOrchestrator."""

from __future__ import annotations

import asyncio
import io
from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from sushi.body.executor import ActionExecutor
from sushi.body.fast_path import FastPathRouter, OSHandlers
from sushi.body.modes import DemoScriptProvider, ExecutionMode
from sushi.brain.decision import DecisionBrain
from sushi.brain.line_parser import CommandKind, ParsedCommand
from sushi.brain.orchestrator import BrainOrchestrator
from sushi.brain.providers.base import (
    JsonCompletionResult,
    ProviderMessage,
    ProviderStreamChunk,
    ProviderTelemetry,
)
from sushi.brain.providers.demo import DemoProvider
from sushi.core.memory import MemoryStore
from sushi.safety.gate import SafetyGate, SafetyTier
from sushi.vision.observer import (
    ActiveWindowMeta,
    DesktopObservation,
    UiaControlRecord,
    ZoomObservation,
)


def _make_memory(tmp_path: Path) -> MemoryStore:
    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("# SOUL\nTest", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("# USER\nOwner", encoding="utf-8")
    return MemoryStore(data_dir=data_dir, config_dir=cfg_dir, root_dir=tmp_path)


def _png_bytes(rgb: tuple[int, int, int]) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (4, 4), color=rgb).save(buf, format="PNG")
    return buf.getvalue()


def _make_obs(
    *,
    hwnd: int = 7001,
    title: str = "Demo Workspace",
    process_name: str = "demo_app.exe",
    frame_hash: int = 100,
    raw_frame: bytes | None = None,
    controls: tuple[UiaControlRecord, ...] | None = None,
) -> DesktopObservation:
    if raw_frame is None:
        raw_frame = _png_bytes((10, 20, 30))
    if controls is None:
        controls = DemoScriptProvider.default_offline_suite().observation.controls
    return DesktopObservation(
        timestamp=0.0,
        window=ActiveWindowMeta(
            hwnd=hwnd,
            pid=7000,
            process_name=process_name,
            title=title,
            bbox_screen=(0, 0, 1920, 1080),
            dpi_scale=1.0,
        ),
        frame_hash=frame_hash,
        frame_unchanged=False,
        raw_frame=raw_frame,
        som_frame=raw_frame,
        image_format="png",
        width=1920,
        height=1080,
        source_width=1920,
        source_height=1080,
        origin_x=0,
        origin_y=0,
        dpi_scale=1.0,
        controls=controls,
        controls_text="",
    )


class _FakeObserver:
    def __init__(self, obs_seq: list[DesktopObservation]) -> None:
        self._seq = obs_seq
        self._idx = 0
        self.zoom_calls: list[tuple[int, int, int, int]] = []

    def observe(self) -> DesktopObservation:
        obs = self._seq[min(self._idx, len(self._seq) - 1)]
        self._idx += 1
        return obs

    def zoom_region(
        self, x: int, y: int, w: int, h: int, include_som: bool = True
    ) -> ZoomObservation:
        del include_som
        self.zoom_calls.append((x, y, w, h))
        return ZoomObservation(
            timestamp=0.0,
            crop_x=x,
            crop_y=y,
            width=w,
            height=h,
            source_width=1920,
            source_height=1080,
            dpi_scale=1.0,
            image_format="png",
            frame_bytes=b"zoom-png",
            raw_crop_bytes=b"zoom-png",
            frame_hash=999,
            controls=(),
            controls_text="",
        )


@pytest.mark.asyncio
async def test_decision_brain_is_risky_600ms_timeout_falls_back_to_safety_gate(
    tmp_path: Path,
) -> None:
    """is_risky falls back cleanly to SafetyGate rules when Decision model exceeds 600ms."""
    mem = _make_memory(tmp_path)
    try:
        gate = SafetyGate(mem)
        slow_provider = DemoProvider(
            json_responses=[{"risky": False, "reason": "too slow"}],
            json_delay_s=0.30,  # exceeds test timeout below & simulates >600ms stall
        )
        decision = DecisionBrain(
            safety_gate=gate,
            provider=slow_provider,
            timeout_s=0.05,
        )
        pay_ctrl = DemoScriptProvider.default_offline_suite().observation.controls[2]  # Pay ₹4,999
        cmd = ParsedCommand(
            kind=CommandKind.CLICK_ID, raw_line="click_id 3", line_number=1, target_id=3
        )
        win = ActiveWindowMeta(hwnd=7001, pid=7000, process_name="demo_app.exe", title="Checkout")

        verdict = await decision.is_risky(cmd, pay_ctrl, win)
        assert verdict.timed_out is True
        assert verdict.used_fallback is True
        assert verdict.is_risky is True
        assert verdict.tier == SafetyTier.RED
        assert verdict.decision_ms >= 40.0

        # Non-blocking local heuristic is_addressed filters chatter vs Sushi intent
        local_decision = DecisionBrain(safety_gate=gate, provider=None)
        assert await local_decision.is_addressed("Hey Sushi, click save") is True
        assert await local_decision.is_addressed("Pass me the water bottle please") is False
    finally:
        mem.close()


@pytest.mark.asyncio
async def test_streaming_line1_executes_before_line2_finishes(tmp_path: Path) -> None:
    """Line 1 executes via SafetyGate + Executor BEFORE stream finishes emitting line 2."""
    mem = _make_memory(tmp_path)
    try:
        gate = SafetyGate(mem)
        obs1 = _make_obs(frame_hash=1, raw_frame=_png_bytes((0, 0, 0)))
        obs2 = _make_obs(frame_hash=2, raw_frame=_png_bytes((255, 255, 255)))
        observer = _FakeObserver([obs1, obs2, obs2])

        line1_executed = asyncio.Event()
        line2_gate = asyncio.Event()
        loop = asyncio.get_running_loop()
        events_order: list[str] = []

        class _GatedStreamProvider:
            name = "mock"
            model = "mock-planner"
            supports_vision = True

            async def stream(
                self,
                messages: Sequence[ProviderMessage],
                *,
                system_prompt: str = "",
                temperature: float = 0.1,
                max_tokens: int | None = None,
            ) -> AsyncIterator[ProviderStreamChunk]:
                del messages, system_prompt, temperature, max_tokens
                events_order.append("emit_line1_part1")
                yield ProviderStreamChunk(delta="click_", provider="mock", model="mock-planner")
                events_order.append("emit_line1_part2")
                yield ProviderStreamChunk(delta="id 2\n", provider="mock", model="mock-planner")
                # Block emission of line 2 until line 1 ACTUALLY finishes executing!
                await asyncio.wait_for(line2_gate.wait(), timeout=2.0)
                events_order.append("emit_line2")
                yield ProviderStreamChunk(
                    delta='done "Saved"\n',
                    provider="mock",
                    model="mock-planner",
                    done=True,
                    telemetry=ProviderTelemetry(provider="mock", model="mock-planner"),
                )

            async def complete_json(
                self,
                messages: Sequence[ProviderMessage],
                *,
                json_schema: dict[str, Any],
                system_prompt: str = "",
                temperature: float = 0.0,
                max_tokens: int | None = None,
            ) -> JsonCompletionResult:
                del messages, json_schema, system_prompt, temperature, max_tokens
                return JsonCompletionResult(
                    data={},
                    raw_text="{}",
                    telemetry=ProviderTelemetry(provider="mock", model="mock-planner"),
                )

            async def aclose(self) -> None:
                return None

        invoked_ids: list[int] = []

        class _FakeUiaBackend:
            def uia_invoke(self, **kwargs: Any) -> dict[str, Any]:
                events_order.append("exec_line1")
                invoked_ids.append(int(kwargs.get("runtime_id", [0, 0])[1]))
                loop.call_soon_threadsafe(line1_executed.set)
                loop.call_soon_threadsafe(line2_gate.set)
                return {"ok": True, "action": "invoke", "error_code": None, "message": "ok"}

        executor = ActionExecutor(
            safety_gate=gate,
            observe_fn=observer.observe,
            uia_actions_backend=_FakeUiaBackend(),
            refresh_bbox_fn=lambda rid, hwnd: (120, 120, 240, 160),
            default_mode=ExecutionMode.BACKGROUND,
        )
        decision = DecisionBrain(safety_gate=gate, provider=None)
        orchestrator = BrainOrchestrator(
            planner=_GatedStreamProvider(),
            decision=decision,
            observer=observer,
            executor=executor,
            safety_gate=gate,
        )

        result = await orchestrator.run("Click Save Draft")
        assert result.status == "done"
        assert result.summary == "Saved"
        assert line1_executed.is_set()
        assert invoked_ids == [2]
        assert events_order.index("exec_line1") < events_order.index("emit_line2")
    finally:
        mem.close()


@pytest.mark.asyncio
async def test_plan_stale_cancels_remaining_lines_and_replans(tmp_path: Path) -> None:
    """When plan_stale is True after line 1, remaining lines are cancelled and planner re-runs."""
    mem = _make_memory(tmp_path)
    try:
        gate = SafetyGate(mem)
        obs_initial = _make_obs(
            hwnd=7001, title="Editor", frame_hash=1, raw_frame=_png_bytes((20, 20, 20))
        )
        # Unexpected modal popup / window switch after line 1!
        obs_popup = _make_obs(
            hwnd=9999,
            title="Unexpected Confirm Dialog",
            frame_hash=2,
            raw_frame=_png_bytes((240, 240, 240)),
            controls=(),
        )
        observer = _FakeObserver([obs_initial, obs_popup, obs_popup])

        stream_cancelled = False
        planner_calls = 0
        executed_actions: list[str] = []

        class _StalePlanProvider:
            name = "mock"
            model = "mock-planner"
            supports_vision = True

            async def stream(
                self,
                messages: Sequence[ProviderMessage],
                *,
                system_prompt: str = "",
                temperature: float = 0.1,
                max_tokens: int | None = None,
            ) -> AsyncIterator[ProviderStreamChunk]:
                nonlocal stream_cancelled, planner_calls
                del messages, system_prompt, temperature, max_tokens
                planner_calls += 1
                if planner_calls == 1:
                    try:
                        # Emit line 1 & line 2 immediately, then keep streaming line 3 slowly
                        yield ProviderStreamChunk(
                            delta="click_id 2\nclick_id 1\n",
                            provider="mock",
                            model="mock-planner",
                        )
                        await asyncio.sleep(5.0)
                        yield ProviderStreamChunk(
                            delta='done "stale"\n',
                            provider="mock",
                            model="mock-planner",
                            done=True,
                        )
                    except asyncio.CancelledError:
                        stream_cancelled = True
                        raise
                else:
                    yield ProviderStreamChunk(
                        delta='done "Recovered after popup"\n',
                        provider="mock",
                        model="mock-planner",
                        done=True,
                        telemetry=ProviderTelemetry(provider="mock", model="mock-planner"),
                    )

            async def complete_json(self, *args: Any, **kwargs: Any) -> JsonCompletionResult:
                raise NotImplementedError

            async def aclose(self) -> None:
                return None

        class _FakeUiaBackend:
            def uia_invoke(self, **kwargs: Any) -> dict[str, Any]:
                executed_actions.append(f"invoke:{kwargs.get('runtime_id')}")
                return {"ok": True, "action": "invoke", "error_code": None, "message": "ok"}

        executor = ActionExecutor(
            safety_gate=gate,
            observe_fn=observer.observe,
            uia_actions_backend=_FakeUiaBackend(),
            refresh_bbox_fn=lambda rid, hwnd: (120, 120, 240, 160),
            default_mode=ExecutionMode.BACKGROUND,
        )
        decision = DecisionBrain(safety_gate=gate, provider=None)
        orchestrator = BrainOrchestrator(
            planner=_StalePlanProvider(),
            decision=decision,
            observer=observer,
            executor=executor,
            safety_gate=gate,
        )

        result = await orchestrator.run("Save draft")
        assert result.status == "done"
        assert result.summary == "Recovered after popup"
        assert planner_calls == 2
        assert stream_cancelled is True
        # click_id 1 from stale stream was flushed and NEVER executed!
        assert executed_actions == ["invoke:[70, 2]"]
    finally:
        mem.close()


@pytest.mark.asyncio
async def test_self_correction_retries_3_times_on_zero_delta_then_asks_user(
    tmp_path: Path,
) -> None:
    """Zero-delta failures trigger zoom_region + 3 recovery retries before pausing with ask."""
    mem = _make_memory(tmp_path)
    try:
        gate = SafetyGate(mem)
        # Identical observations -> zero visual/UIA delta every time!
        same_obs = _make_obs(frame_hash=777, raw_frame=_png_bytes((42, 42, 42)))
        observer = _FakeObserver([same_obs] * 20)

        planner = DemoProvider(
            scripts=[
                "click_id 2\n",  # initial attempt
                "click_id 2\n",  # retry 1
                "click_id 2\n",  # retry 2
                "click_id 2\n",  # retry 3 -> fails 4th time -> pauses with ask!
            ]
        )

        class _FakeUiaBackend:
            def uia_invoke(self, **kwargs: Any) -> dict[str, Any]:
                return {"ok": True, "action": "invoke", "error_code": None, "message": "ok"}

        executor = ActionExecutor(
            safety_gate=gate,
            observe_fn=observer.observe,
            uia_actions_backend=_FakeUiaBackend(),
            refresh_bbox_fn=lambda rid, hwnd: (120, 120, 240, 160),
            default_mode=ExecutionMode.BACKGROUND,
        )
        decision = DecisionBrain(safety_gate=gate, provider=None)
        orchestrator = BrainOrchestrator(
            planner=planner,
            decision=decision,
            observer=observer,
            executor=executor,
            safety_gate=gate,
            max_retries=3,
        )

        result = await orchestrator.run("Click Save Draft")
        assert result.status == "ask"
        assert result.retries_used == 3
        assert len(planner.recorded_calls) == 4  # 1 initial + 3 retries
        assert len(observer.zoom_calls) >= 1

        # Also verify fast-path bypasses Planner completely when matched
        fp = FastPathRouter(
            safety_gate=gate,
            handlers=OSHandlers(scroll_fn=lambda d, a: f"Scrolled {d} {a}"),
        )
        fp_orchestrator = BrainOrchestrator(
            planner=planner,
            decision=decision,
            observer=observer,
            executor=executor,
            safety_gate=gate,
            fast_path=fp,
        )
        calls_before = len(planner.recorded_calls)
        fp_res = await fp_orchestrator.run("scroll down 2")
        assert fp_res.status == "fast_path"
        assert len(planner.recorded_calls) == calls_before
    finally:
        mem.close()


@pytest.mark.asyncio
async def test_orchestrator_handles_zoom_wait_ui_and_guide_id(tmp_path: Path) -> None:
    """BrainOrchestrator executes zoom, wait_ui, and guide_id commands cleanly."""
    mem = _make_memory(tmp_path)
    try:
        gate = SafetyGate(mem)
        obs_initial = _make_obs(frame_hash=1, raw_frame=_png_bytes((15, 15, 15)))
        obs_ready = _make_obs(
            frame_hash=2,
            raw_frame=_png_bytes((220, 220, 220)),
            controls=DemoScriptProvider.default_offline_suite().observation.controls,
        )
        observer = _FakeObserver([obs_initial, obs_ready, obs_ready, obs_ready])

        guided: list[Any] = []
        executor = ActionExecutor(
            safety_gate=gate,
            observe_fn=observer.observe,
            on_guide_step=guided.append,
            default_mode=ExecutionMode.GUIDE,
        )
        planner = DemoProvider(
            scripts=[
                "zoom 10 20 300 200\n",
                'wait_ui "Save Draft" 200\n'
                'guide_id 2 "Click Save Draft here"\n'
                'done "Guided user"\n',
            ]
        )
        decision = DecisionBrain(safety_gate=gate, provider=None)
        orchestrator = BrainOrchestrator(
            planner=planner,
            decision=decision,
            observer=observer,
            executor=executor,
            safety_gate=gate,
        )

        res = await orchestrator.run("Guide me to Save Draft")
        assert res.status == "done"
        assert res.summary == "Guided user"
        assert observer.zoom_calls == [(10, 20, 300, 200)]
        assert len(guided) == 1
        assert guided[0].target_id == 2
    finally:
        mem.close()


@pytest.mark.asyncio
async def test_orchestrator_caps_line_parse_error_replans(tmp_path: Path) -> None:
    """DEF-05: Repeated LineParseError emissions must cap replans <= 3 and exit into ask/error."""
    import time

    mem = _make_memory(tmp_path)
    try:
        gate = SafetyGate(mem)
        obs = _make_obs(frame_hash=1, raw_frame=_png_bytes((20, 20, 20)))
        observer = _FakeObserver([obs])
        executor = ActionExecutor(
            safety_gate=gate,
            observe_fn=observer.observe,
            default_mode=ExecutionMode.BACKGROUND,
        )
        planner = DemoProvider(scripts=["click #14 not valid dsl\n"] * 20)
        decision = DecisionBrain(safety_gate=gate, provider=None)
        orchestrator = BrainOrchestrator(
            planner=planner,
            decision=decision,
            observer=observer,
            executor=executor,
            safety_gate=gate,
            max_retries=3,
        )

        started = time.monotonic()
        res = await asyncio.wait_for(orchestrator.run("Open Settings"), timeout=2.0)
        elapsed = time.monotonic() - started

        assert res.status == "ask"
        assert res.retries_used <= 3
        assert len(planner.recorded_calls) <= 4
        assert elapsed < 1.0
    finally:
        mem.close()
