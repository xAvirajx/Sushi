"""Closed-loop streaming Planner -> DecisionBrain + SafetyGate -> Executor engine."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import inspect
import logging
import time
from collections import deque
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from sushi.body.executor import ActionExecutor
from sushi.body.fast_path import FastPathResult, FastPathRouter
from sushi.body.modes import ActionExecutionResult, DesktopAction, ExecutionMode
from sushi.body.user_control import UserControlInterruptError
from sushi.brain.decision import DecisionBrain, RiskVerdict, StaleVerdict, StepVerdict
from sushi.brain.line_parser import (
    CommandKind,
    LineParseError,
    LineParser,
    ParsedCommand,
    format_dsl_guide,
)
from sushi.brain.providers.base import ModelProvider, ProviderImage, ProviderMessage
from sushi.core.outbound_log import OutboundPayloadLog
from sushi.safety.gate import (
    ApprovalDeniedError,
    ApprovalTimeoutError,
    GuiControlContext,
    SafetyError,
    SafetyGate,
)
from sushi.vision.observer import DesktopObservation, UiaControlRecord, ZoomObservation

logger = logging.getLogger(__name__)

DEFAULT_MAX_RETRIES = 3
DEFAULT_MAX_TOTAL_STEPS = 30
_ZOOM_DEFAULT_W = 360
_ZOOM_DEFAULT_H = 260


@dataclass(frozen=True, slots=True)
class OrchestratorStepRecord:
    """Audit record for a single streamed DSL command execution and verification."""

    command: ParsedCommand
    execution: ActionExecutionResult | None
    risk: RiskVerdict | None
    step_verdict: StepVerdict | None
    stale_verdict: StaleVerdict | None
    attempt: int


@dataclass(frozen=True, slots=True)
class OrchestratorResult:
    """Final outcome of a closed-loop `BrainOrchestrator.run` invocation."""

    status: Literal["done", "ask", "fast_path", "denied", "aborted", "error"]
    summary: str = ""
    question: str = ""
    retries_used: int = 0
    steps: tuple[OrchestratorStepRecord, ...] = ()
    fast_path_result: FastPathResult | None = None
    error: str = ""


class _StreamEndSentinel:
    pass


_STREAM_END = _StreamEndSentinel()


def _compute_zoom_rect(
    cmd: ParsedCommand,
    target_ctrl: UiaControlRecord | None,
    obs: DesktopObservation,
) -> tuple[int, int, int, int] | None:
    fw = max(1, obs.source_width)
    fh = max(1, obs.source_height)
    if target_ctrl is not None:
        left, top, right, bottom = target_ctrl.bbox_screen
        cx = (left + right) // 2
        cy = (top + bottom) // 2
        w = min(fw, max(_ZOOM_DEFAULT_W, (right - left) + 120))
        h = min(fh, max(_ZOOM_DEFAULT_H, (bottom - top) + 100))
    elif cmd.x is not None and cmd.y is not None:
        cx, cy = cmd.x, cmd.y
        w = min(fw, _ZOOM_DEFAULT_W)
        h = min(fh, _ZOOM_DEFAULT_H)
    else:
        return None
    x = max(0, min(fw - w, cx - w // 2))
    y = max(0, min(fh - h, cy - h // 2))
    return (x, y, w, h)


def _image_part_from_bytes(data: bytes, image_format: str) -> ProviderImage | None:
    if not data:
        return None
    fmt = image_format.strip().lower()
    mime: Literal["image/png", "image/jpeg", "image/webp"] = (
        "image/jpeg" if fmt == "jpeg" else ("image/webp" if fmt == "webp" else "image/png")
    )
    return ProviderImage(
        mime_type=mime,
        data_b64=base64.b64encode(data).decode("ascii"),
        detail="high",
    )


class BrainOrchestrator:
    """Closed-loop streaming planner, decision critic, SafetyGate, and executor coordinator."""

    def __init__(
        self,
        *,
        planner: ModelProvider,
        decision: DecisionBrain,
        observer: Any,
        executor: ActionExecutor,
        safety_gate: SafetyGate,
        fast_path: FastPathRouter | None = None,
        max_retries: int = DEFAULT_MAX_RETRIES,
        max_total_steps: int = DEFAULT_MAX_TOTAL_STEPS,
        session_id: str = "default",
        mode: ExecutionMode | None = None,
        on_step: Callable[[OrchestratorStepRecord], Awaitable[None] | None] | None = None,
        outbound_log: OutboundPayloadLog | None = None,
        get_privacy_state: Callable[[], dict[str, Any]] | None = None,
    ) -> None:
        self._planner = planner
        self._decision = decision
        self._observer = observer
        self._executor = executor
        self._gate = safety_gate
        self._fast_path = fast_path
        self._max_retries = max(0, int(max_retries))
        self._max_total_steps = max(1, int(max_total_steps))
        self._session_id = session_id
        self._mode = mode
        self._on_step = on_step
        self._outbound_log = outbound_log
        self._get_privacy_state = get_privacy_state

    async def _observe(self) -> DesktopObservation:
        obs_fn = getattr(self._observer, "observe", None)
        if not callable(obs_fn):
            raise RuntimeError("Observer does not implement observe().")
        res = obs_fn()
        if inspect.isawaitable(res):
            return await res  # type: ignore[no-any-return]
        return res  # type: ignore[no-any-return]

    async def _zoom_region(self, x: int, y: int, w: int, h: int) -> ZoomObservation | None:
        zoom_fn = getattr(self._observer, "zoom_region", None)
        if not callable(zoom_fn):
            return None
        res = zoom_fn(x, y, w, h, include_som=True)
        if inspect.isawaitable(res):
            return await res  # type: ignore[no-any-return]
        return res  # type: ignore[no-any-return]

    def _record_outbound_call(
        self,
        *,
        role: str,
        provider: str,
        model: str,
        obs: DesktopObservation,
        prompt_summary: str,
        image_bytes: bytes | None,
    ) -> None:
        if self._outbound_log is None:
            return
        priv_state = self._get_privacy_state() if self._get_privacy_state is not None else {}
        eff_mode = (
            self._mode.value
            if self._mode is not None
            else str(priv_state.get("execution_mode") or self._executor.mode.value)
        )
        priv_mode = bool(priv_state.get("private_mode", bool(obs.masked_apps)))
        priv_hwnd = priv_state.get("private_app_hwnd")
        pw_count = int(
            getattr(obs, "redacted_password_count", 0)
            or sum(1 for c in obs.controls if c.is_password)
        )
        self._outbound_log.record(
            provider=provider,
            model=model,
            role=role,
            execution_mode=eff_mode,
            private_mode=priv_mode,
            private_app_hwnd=int(priv_hwnd) if priv_hwnd else None,
            masked_apps=tuple(getattr(obs, "masked_apps", ()) or ()),
            uia_control_count=len(obs.controls),
            redacted_password_count=pw_count,
            prompt_summary=prompt_summary,
            image_bytes=image_bytes,
            image_format=obs.image_format,
            source_app=obs.window.process_name if obs.window is not None else "",
        )

    async def _emit_step(self, rec: OrchestratorStepRecord) -> None:
        if self._on_step is None:
            return
        res = self._on_step(rec)
        if inspect.isawaitable(res):
            await res

    def _build_planner_messages(
        self,
        goal: str,
        obs: DesktopObservation,
        *,
        failure_context: str = "",
        zoom_obs: ZoomObservation | None = None,
        recent_context: Sequence[str] = (),
    ) -> list[ProviderMessage]:
        images: list[ProviderImage] = []
        if not obs.is_sensitive_window:
            frame_bytes = obs.som_frame or obs.raw_frame
            main_img = _image_part_from_bytes(frame_bytes, obs.image_format)
            if main_img is not None:
                images.append(main_img)
        if zoom_obs is not None:
            z_img = _image_part_from_bytes(
                zoom_obs.frame_bytes or zoom_obs.raw_crop_bytes, zoom_obs.image_format
            )
            if z_img is not None:
                images.append(z_img)

        parts: list[str] = [
            f"User goal: {goal}",
            (
                f"Active window: title={obs.window.title!r}, process={obs.window.process_name!r}, "
                f"frame={obs.source_width}x{obs.source_height}, dpi={obs.window.dpi_scale}"
            ),
        ]
        if recent_context:
            parts.append("Recent context:\n" + "\n".join(recent_context[-4:]))
        if obs.controls_text:
            parts.append(f"Visible UIA controls:\n{obs.controls_text}")
        elif obs.controls:
            summary = "\n".join(
                f"[{c.id}] {c.control_type} {c.name!r} bbox={c.bbox_screen}"
                for c in obs.controls[:60]
            )
            parts.append(f"Visible UIA controls:\n{summary}")
        if failure_context:
            parts.append(f"Self-correction context from previous attempt:\n{failure_context}")

        return [ProviderMessage(role="user", content="\n\n".join(parts), images=tuple(images))]

    async def _wait_for_ui(self, needle: str, timeout_ms: int) -> tuple[bool, DesktopObservation]:
        deadline = time.monotonic() + max(0.01, timeout_ms / 1000.0)
        low_needle = needle.strip().casefold()
        curr = await self._observe()
        while True:
            if low_needle in curr.controls_text.casefold():
                return True, curr
            for ctrl in curr.controls:
                hay = f"{ctrl.name} {ctrl.value or ''} {ctrl.automation_id}".casefold()
                if low_needle in hay:
                    return True, curr
            if time.monotonic() >= deadline:
                return False, curr
            await asyncio.sleep(min(0.05, max(0.005, deadline - time.monotonic())))
            curr = await self._observe()

    async def _enforce_semantic_risk_if_needed(
        self,
        cmd: ParsedCommand,
        action: DesktopAction,
        target_ctrl: UiaControlRecord | None,
        obs: DesktopObservation,
        risk: RiskVerdict,
    ) -> None:
        """Enforce Red confirmation via SafetyGate when DecisionBrain escalates a non-regex risk."""
        if not risk.is_risky:
            return
        ctx = GuiControlContext(
            action_name=action.action_type,
            control_name=target_ctrl.name if target_ctrl else action.label or cmd.text,
            control_type=target_ctrl.control_type if target_ctrl else "",
            automation_id=target_ctrl.automation_id if target_ctrl else "",
            is_password=bool(target_ctrl.is_password) if target_ctrl else False,
            window_title=obs.window.title,
            process_name=obs.window.process_name,
            payload_text=action.value,
            keys=action.keys,
            session_id=self._session_id,
            element_id=action.target_id,
            coordinates=action.vision_coords,
        )
        baseline = self._gate.classify_gui_action(ctx)
        if baseline.is_irreversible:
            # ActionExecutor.execute() will already trigger SafetyGate Red confirmation.
            return
        escalated_ctx = GuiControlContext(
            action_name=ctx.action_name,
            control_name=f"Confirm Delete/Send/Payment: {ctx.control_name} ({risk.reason})",
            control_type=ctx.control_type,
            automation_id=ctx.automation_id,
            is_password=ctx.is_password,
            window_title=ctx.window_title,
            process_name=ctx.process_name,
            payload_text=ctx.payload_text,
            keys=ctx.keys,
            session_id=ctx.session_id,
            element_id=ctx.element_id,
            coordinates=ctx.coordinates,
        )
        await self._gate.gate_gui_action(escalated_ctx, lambda: True, mode="semantic_guard")

    async def _handle_line_parse_error(
        self,
        exc: LineParseError,
        *,
        consecutive_failures: int,
        retries_used: int,
        replans_used: int,
        max_replans: int,
        steps: list[OrchestratorStepRecord],
    ) -> tuple[OrchestratorResult | None, int, int, int, str]:
        """Cap consecutive LineParseError replans (<= 3) and provide DSL syntax feedback."""
        next_failures = consecutive_failures + 1
        parse_retry_cap = min(self._max_retries, 3)
        if next_failures > parse_retry_cap:
            return (
                OrchestratorResult(
                    status="ask",
                    question=(
                        f"Planner emitted invalid DSL syntax {next_failures} times ({exc}). "
                        "Please clarify or retry."
                    ),
                    retries_used=retries_used,
                    steps=tuple(steps),
                    error=str(exc),
                ),
                next_failures,
                retries_used,
                replans_used,
                "",
            )
        next_retries = retries_used + 1
        next_replans = replans_used + 1
        if next_replans > max_replans:
            return (
                OrchestratorResult(
                    status="ask",
                    question=(
                        f"Planner exceeded maximum replan budget after invalid DSL ({exc}). "
                        "How should I proceed?"
                    ),
                    retries_used=next_retries,
                    steps=tuple(steps),
                    error=str(exc),
                ),
                next_failures,
                next_retries,
                next_replans,
                "",
            )
        await asyncio.sleep(min(0.05, 0.01 * next_failures))
        feedback = (
            f"Invalid DSL syntax emitted: {exc}. "
            'Emit ONLY valid single-line DSL (click_id <id>, type_id <id> "...", done "...").'
        )
        return None, next_failures, next_retries, next_replans, feedback

    async def run(
        self,
        goal: str,
        *,
        prewarmed_obs: DesktopObservation | None = None,
        recent_context: Sequence[str] = (),
    ) -> OrchestratorResult:
        """Run the closed-loop streaming Planner -> Decision -> Executor loop."""
        if self._fast_path is not None:
            fp_res = await self._fast_path.handle(goal, session_id=self._session_id)
            if fp_res.matched:
                return OrchestratorResult(
                    status="fast_path",
                    summary=fp_res.reply,
                    fast_path_result=fp_res,
                )

        prev_obs = prewarmed_obs if prewarmed_obs is not None else await self._observe()
        steps: list[OrchestratorStepRecord] = []
        consecutive_failures = 0
        retries_used = 0
        replans_used = 0
        max_replans = max(4, self._max_retries * 2)
        failure_context = ""
        zoom_obs: ZoomObservation | None = None
        system_prompt = format_dsl_guide()

        while len(steps) < self._max_total_steps:
            parser = LineParser(
                frame_width=max(1, prev_obs.source_width),
                frame_height=max(1, prev_obs.source_height),
            )
            messages = self._build_planner_messages(
                goal,
                prev_obs,
                failure_context=failure_context,
                zoom_obs=zoom_obs,
                recent_context=recent_context,
            )
            sent_frame = (
                (prev_obs.som_frame or prev_obs.raw_frame)
                if not prev_obs.is_sensitive_window
                else None
            )
            self._record_outbound_call(
                role="planner",
                provider=self._planner.name,
                model=self._planner.model,
                obs=prev_obs,
                prompt_summary=goal,
                image_bytes=sent_frame,
            )
            zoom_obs = None
            failure_context = ""

            queue: asyncio.Queue[ParsedCommand | Exception | _StreamEndSentinel] = asyncio.Queue()

            async def _produce_lines(
                msgs: Sequence[ProviderMessage] = messages,
                line_parser: LineParser = parser,
                cmd_queue: asyncio.Queue[ParsedCommand | Exception | _StreamEndSentinel] = queue,
            ) -> None:
                try:
                    async for chunk in self._planner.stream(msgs, system_prompt=system_prompt):
                        if chunk.delta:
                            for parsed_cmd in line_parser.feed(chunk.delta):
                                await cmd_queue.put(parsed_cmd)
                    for trailing in line_parser.flush():
                        await cmd_queue.put(trailing)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    await cmd_queue.put(exc)
                finally:
                    await cmd_queue.put(_STREAM_END)

            producer_task = asyncio.create_task(_produce_lines(), name="sushi-planner-stream")
            pending_cmds: deque[ParsedCommand] = deque()
            need_replan = False

            try:
                while len(steps) < self._max_total_steps:
                    if not pending_cmds:
                        item = await queue.get()
                        if isinstance(item, _StreamEndSentinel):
                            break
                        if isinstance(item, Exception):
                            if isinstance(item, LineParseError):
                                (
                                    parse_abort,
                                    consecutive_failures,
                                    retries_used,
                                    replans_used,
                                    failure_context,
                                ) = await self._handle_line_parse_error(
                                    item,
                                    consecutive_failures=consecutive_failures,
                                    retries_used=retries_used,
                                    replans_used=replans_used,
                                    max_replans=max_replans,
                                    steps=steps,
                                )
                                if parse_abort is not None:
                                    return parse_abort
                                need_replan = True
                                break
                            return OrchestratorResult(
                                status="error",
                                retries_used=retries_used,
                                steps=tuple(steps),
                                error=str(item),
                            )
                        pending_cmds.append(item)

                    # Drain any additional lines that already streamed in so plan_stale sees them
                    while not queue.empty():
                        nxt = queue.get_nowait()
                        if isinstance(nxt, ParsedCommand):
                            pending_cmds.append(nxt)
                        elif isinstance(nxt, Exception):
                            if isinstance(nxt, LineParseError):
                                (
                                    parse_abort,
                                    consecutive_failures,
                                    retries_used,
                                    replans_used,
                                    failure_context,
                                ) = await self._handle_line_parse_error(
                                    nxt,
                                    consecutive_failures=consecutive_failures,
                                    retries_used=retries_used,
                                    replans_used=replans_used,
                                    max_replans=max_replans,
                                    steps=steps,
                                )
                                if parse_abort is not None:
                                    return parse_abort
                                need_replan = True
                                break
                            return OrchestratorResult(
                                status="error",
                                retries_used=retries_used,
                                steps=tuple(steps),
                                error=str(nxt),
                            )
                    if need_replan:
                        break

                    cmd = pending_cmds.popleft()
                    if self._gate.user_control_active:
                        return OrchestratorResult(
                            status="aborted",
                            retries_used=retries_used,
                            steps=tuple(steps),
                            error="User takeover active.",
                        )

                    if cmd.kind == CommandKind.DONE:
                        rec = OrchestratorStepRecord(
                            command=cmd,
                            execution=None,
                            risk=None,
                            step_verdict=None,
                            stale_verdict=None,
                            attempt=retries_used + 1,
                        )
                        steps.append(rec)
                        await self._emit_step(rec)
                        return OrchestratorResult(
                            status="done",
                            summary=cmd.text,
                            retries_used=retries_used,
                            steps=tuple(steps),
                        )

                    if cmd.kind == CommandKind.ASK:
                        rec = OrchestratorStepRecord(
                            command=cmd,
                            execution=None,
                            risk=None,
                            step_verdict=None,
                            stale_verdict=None,
                            attempt=retries_used + 1,
                        )
                        steps.append(rec)
                        await self._emit_step(rec)
                        return OrchestratorResult(
                            status="ask",
                            question=cmd.text,
                            retries_used=retries_used,
                            steps=tuple(steps),
                        )

                    if cmd.kind == CommandKind.ZOOM:
                        assert (
                            cmd.x is not None
                            and cmd.y is not None
                            and cmd.width is not None
                            and cmd.height is not None
                        )
                        zoom_obs = await self._zoom_region(cmd.x, cmd.y, cmd.width, cmd.height)
                        rec = OrchestratorStepRecord(
                            command=cmd,
                            execution=None,
                            risk=None,
                            step_verdict=None,
                            stale_verdict=None,
                            attempt=retries_used + 1,
                        )
                        steps.append(rec)
                        await self._emit_step(rec)
                        failure_context = (
                            f"Provided 1:1 zoom_region ({cmd.x}, {cmd.y}, {cmd.width}, "
                            f"{cmd.height}). Continue with exact coordinates or control IDs."
                        )
                        need_replan = True
                        break

                    if cmd.kind == CommandKind.WAIT_UI:
                        found, curr_obs = await self._wait_for_ui(cmd.text, cmd.timeout_ms)
                        step_v = await self._decision.step_succeeded(cmd, prev_obs, curr_obs)
                        succeeded = found and step_v.succeeded
                        stale_v = await self._decision.plan_stale(
                            list(pending_cmds), prev_obs, curr_obs
                        )
                        rec = OrchestratorStepRecord(
                            command=cmd,
                            execution=None,
                            risk=None,
                            step_verdict=step_v,
                            stale_verdict=stale_v,
                            attempt=retries_used + 1,
                        )
                        steps.append(rec)
                        await self._emit_step(rec)
                        if not succeeded or stale_v.stale:
                            if not succeeded:
                                consecutive_failures += 1
                                if consecutive_failures > self._max_retries:
                                    return OrchestratorResult(
                                        status="ask",
                                        question=(
                                            f"Timed out waiting for '{cmd.text}' after "
                                            f"{self._max_retries + 1} attempts. Should I try "
                                            "another window or wait longer?"
                                        ),
                                        retries_used=retries_used,
                                        steps=tuple(steps),
                                    )
                                retries_used += 1
                            else:
                                consecutive_failures = 0
                            prev_obs = curr_obs
                            failure_context = f"wait_ui failed or stale: {step_v.reason}"
                            need_replan = True
                            break
                        consecutive_failures = 0
                        prev_obs = curr_obs
                        continue

                    action = cmd.to_desktop_action(session_id=self._session_id)
                    assert action is not None
                    target_ctrl = (
                        prev_obs.resolve_element_by_id(cmd.target_id)
                        if cmd.target_id is not None
                        else None
                    )
                    risk_v = await self._decision.is_risky(cmd, target_ctrl, prev_obs.window)
                    try:
                        await self._enforce_semantic_risk_if_needed(
                            cmd, action, target_ctrl, prev_obs, risk_v
                        )
                        eff_mode = (
                            ExecutionMode.GUIDE
                            if cmd.kind in {CommandKind.GUIDE, CommandKind.GUIDE_ID}
                            else self._mode
                        )
                        exec_res = await self._executor.execute(
                            action, mode=eff_mode, observation=prev_obs
                        )
                    except (ApprovalDeniedError, ApprovalTimeoutError) as exc:
                        return OrchestratorResult(
                            status="denied",
                            retries_used=retries_used,
                            steps=tuple(steps),
                            error=str(exc),
                        )
                    except UserControlInterruptError as exc:
                        return OrchestratorResult(
                            status="aborted",
                            retries_used=retries_used,
                            steps=tuple(steps),
                            error=str(exc),
                        )
                    except SafetyError as exc:
                        return OrchestratorResult(
                            status="denied",
                            retries_used=retries_used,
                            steps=tuple(steps),
                            error=str(exc),
                        )

                    curr_obs = await self._observe()
                    step_v = await self._decision.step_succeeded(cmd, prev_obs, curr_obs)
                    # Re-check non-blocking queue tail so newly arrived lines are seen by plan_stale
                    while not queue.empty():
                        nxt = queue.get_nowait()
                        if isinstance(nxt, ParsedCommand):
                            pending_cmds.append(nxt)
                    stale_v = await self._decision.plan_stale(
                        list(pending_cmds), prev_obs, curr_obs
                    )
                    rec = OrchestratorStepRecord(
                        command=cmd,
                        execution=exec_res,
                        risk=risk_v,
                        step_verdict=step_v,
                        stale_verdict=stale_v,
                        attempt=retries_used + 1,
                    )
                    steps.append(rec)
                    await self._emit_step(rec)

                    if not exec_res.ok or not step_v.succeeded or stale_v.stale:
                        failed_step = (not exec_res.ok) or (not step_v.succeeded)
                        if failed_step:
                            consecutive_failures += 1
                            if consecutive_failures > self._max_retries:
                                return OrchestratorResult(
                                    status="ask",
                                    question=(
                                        f"Step '{cmd.raw_line.strip()}' failed "
                                        f"{self._max_retries + 1} times ({step_v.reason}). "
                                        "Please clarify or take over."
                                    ),
                                    retries_used=retries_used,
                                    steps=tuple(steps),
                                )
                            retries_used += 1
                            z_rect = _compute_zoom_rect(cmd, target_ctrl, curr_obs)
                            if z_rect is not None:
                                zoom_obs = await self._zoom_region(*z_rect)
                        else:
                            consecutive_failures = 0

                        replans_used += 1
                        if replans_used > max_replans:
                            return OrchestratorResult(
                                status="ask",
                                question=(
                                    f"Screen kept changing unexpectedly ({stale_v.reason}). "
                                    "How should I proceed?"
                                ),
                                retries_used=retries_used,
                                steps=tuple(steps),
                            )

                        failure_context = (
                            f"Attempted: {cmd.raw_line.strip()} | "
                            f"exec_ok={exec_res.ok} ({exec_res.message or exec_res.error_code}) | "
                            f"step_ok={step_v.succeeded} ({step_v.reason}) | "
                            f"stale={stale_v.stale} ({stale_v.reason})"
                        )
                        prev_obs = curr_obs
                        need_replan = True
                        break

                    consecutive_failures = 0
                    prev_obs = curr_obs
            finally:
                if not producer_task.done():
                    producer_task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await producer_task
                pending_cmds.clear()
                parser.reset()

            if not need_replan:
                return OrchestratorResult(
                    status="done",
                    summary="Completed planned actions.",
                    retries_used=retries_used,
                    steps=tuple(steps),
                )

        return OrchestratorResult(
            status="ask",
            question="Reached maximum step budget without completion. How should I continue?",
            retries_used=retries_used,
            steps=tuple(steps),
        )


__all__ = [
    "BrainOrchestrator",
    "DEFAULT_MAX_RETRIES",
    "DEFAULT_MAX_TOTAL_STEPS",
    "OrchestratorResult",
    "OrchestratorStepRecord",
]
