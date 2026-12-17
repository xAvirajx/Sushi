"""Parallel sub-second Decision Brain with 600ms fail-closed SafetyGate fallback."""

from __future__ import annotations

import asyncio
import base64
import re
import time
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from sushi.body.modes import DesktopAction
from sushi.brain.line_parser import CommandKind, ParsedCommand
from sushi.brain.providers.base import (
    ModelProvider,
    ProviderError,
    ProviderImage,
    ProviderMessage,
)
from sushi.safety.gate import GuiControlContext, SafetyGate, SafetyTier
from sushi.vision.observer import (
    ActiveWindowMeta,
    DesktopObservation,
    ObservationDiff,
    UiaControlRecord,
    diff_observations,
)

DEFAULT_DECISION_TIMEOUT_S = 0.600
_WAKE_NAME_RE = re.compile(r"\bsushi\b", re.IGNORECASE)
_DIRECT_ACTION_RE = re.compile(
    r"^(?:open|launch|start|click|double\s+click|right\s+click|type|press|hit|"
    r"scroll|zoom|focus|switch|close|save|find|search|play|pause|resume|mute|unmute|"
    r"volume|lock|stop|cancel|abort|help|what|who|where|when|why|how|show|tell|"
    r"check|read|write|create|delete|run|execute)\b",
    re.IGNORECASE,
)
_UNEXPECTED_MODAL_RE = re.compile(
    r"\b(?:uac|user\s+account\s+control|consent\.exe|confirm|confirmation|"
    r"alert|dialog|popup|pop-up|modal|warning|error|permission|sign\s*in|authenticate)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class AddressedVerdict:
    """Result of `DecisionBrain.evaluate_addressed` with exact `decision_ms` latency."""

    addressed: bool
    confidence: float
    reason: str
    decision_ms: float
    used_fallback: bool = False


@dataclass(frozen=True, slots=True)
class RiskVerdict:
    """Semantic + deterministic risk verdict enforcing 600ms fail-closed SafetyGate fallback."""

    is_risky: bool
    tier: SafetyTier
    category: str | None
    reason: str
    decision_ms: float
    used_fallback: bool = False
    timed_out: bool = False


@dataclass(frozen=True, slots=True)
class StepVerdict:
    """Post-action outcome check backed by `diff_observations` + optional fast critic."""

    succeeded: bool
    reason: str
    decision_ms: float
    diff: ObservationDiff
    used_fallback: bool = False


@dataclass(frozen=True, slots=True)
class StaleVerdict:
    """Detects unexpected popups, window shifts, or missing controls invalidating queued lines."""

    stale: bool
    reason: str
    decision_ms: float
    used_fallback: bool = False


def _normalize_window_meta(
    window_ctx: ActiveWindowMeta | str | None,
) -> tuple[str, str]:
    if isinstance(window_ctx, ActiveWindowMeta):
        return window_ctx.title, window_ctx.process_name
    if isinstance(window_ctx, str):
        return window_ctx, ""
    return "", ""


def _build_gui_context(
    command: ParsedCommand | DesktopAction,
    target_control: UiaControlRecord | GuiControlContext | None,
    window_ctx: ActiveWindowMeta | str | None,
) -> GuiControlContext:
    if isinstance(target_control, GuiControlContext):
        return target_control

    win_title, proc_name = _normalize_window_meta(window_ctx)
    if isinstance(command, DesktopAction):
        ctrl = target_control
        return GuiControlContext(
            action_name=command.action_type,
            control_name=command.control_name or (ctrl.name if ctrl else command.label),
            control_type=command.control_type or (ctrl.control_type if ctrl else ""),
            automation_id=command.automation_id or (ctrl.automation_id if ctrl else ""),
            is_password=bool(command.is_password or (ctrl.is_password if ctrl else False)),
            window_title=command.window_title or win_title,
            process_name=command.process_name or proc_name,
            payload_text=command.value,
            keys=command.keys,
            session_id=command.session_id,
            element_id=command.target_id,
            coordinates=command.vision_coords,
        )

    action = command.to_desktop_action()
    action_name = action.action_type if action is not None else command.kind.value
    ctrl = target_control
    coords = (command.x, command.y) if command.x is not None and command.y is not None else None
    payload = (
        command.text if command.kind in {CommandKind.TYPE, CommandKind.TYPE_ID} else ""
    )
    return GuiControlContext(
        action_name=action_name,
        control_name=(ctrl.name if ctrl else command.text),
        control_type=(ctrl.control_type if ctrl else ""),
        automation_id=(ctrl.automation_id if ctrl else ""),
        is_password=(ctrl.is_password if ctrl else False),
        window_title=win_title,
        process_name=proc_name,
        payload_text=payload,
        keys=command.keys,
        element_id=command.target_id,
        coordinates=coords,
    )


def _command_summary(command: ParsedCommand | DesktopAction) -> str:
    if isinstance(command, ParsedCommand):
        return command.raw_line.strip() or command.kind.value
    return f"{command.action_type}(id={command.target_id}, label={command.label!r})"


def _heuristic_addressed(transcript: str, recent_context: Sequence[str]) -> tuple[bool, float, str]:
    text = (transcript or "").strip()
    if not text:
        return False, 1.0, "Empty transcript."
    if _WAKE_NAME_RE.search(text):
        return True, 0.98, "Explicit wake reference to Sushi."
    if _DIRECT_ACTION_RE.match(text):
        return True, 0.85, "Direct command/question phrasing."
    if recent_context and recent_context[-1].strip().endswith("?"):
        return True, 0.80, "Direct reply to pending Sushi question."
    return False, 0.82, "Background chatter without wake reference or imperative command."


def _heuristic_step_succeeded(
    command: ParsedCommand | DesktopAction,
    curr_obs: DesktopObservation,
    diff: ObservationDiff,
) -> tuple[bool, str]:
    if isinstance(command, ParsedCommand):
        if command.kind in {
            CommandKind.DONE,
            CommandKind.ASK,
            CommandKind.GUIDE,
            CommandKind.GUIDE_ID,
            CommandKind.ZOOM,
        }:
            return True, f"Meta/guide command '{command.kind.value}' completed."
        if command.kind == CommandKind.WAIT_UI:
            needle = command.text.strip().casefold()
            if needle in curr_obs.controls_text.casefold():
                return True, f"Target UI text '{command.text}' present in controls."
            for ctrl in curr_obs.controls:
                hay = f"{ctrl.name} {ctrl.value or ''} {ctrl.automation_id}".casefold()
                if needle in hay:
                    return True, f"Matched UI control '{ctrl.name}'."
            return False, f"Timed out waiting for UI text/control '{command.text}'."
        if command.kind == CommandKind.TYPE_ID and command.target_id is not None:
            resolved_ctrl = curr_obs.resolve_element_by_id(command.target_id)
            if (
                resolved_ctrl is not None
                and resolved_ctrl.value
                and command.text in resolved_ctrl.value
            ):
                return True, "Typed text reflected in target control value."

    if diff.has_any_change:
        return True, (
            f"Observed delta (frame_diff={diff.frame_diff_pct:.2f}%, "
            f"window_changed={diff.window_changed}, focus_changed={diff.focus_changed}, "
            f"added={len(diff.controls_added)}, removed={len(diff.controls_removed)}, "
            f"values={len(diff.value_changed)})."
        )
    return False, "Zero visual or UIA delta observed after action."


def _heuristic_plan_stale(
    remaining_commands: Sequence[ParsedCommand],
    prev_obs: DesktopObservation,
    curr_obs: DesktopObservation,
    diff: ObservationDiff,
) -> tuple[bool, str]:
    ui_remaining = [
        c for c in remaining_commands if c.kind not in {CommandKind.DONE, CommandKind.ASK}
    ]
    if not ui_remaining:
        return False, "No UI-dependent queued commands remain."

    win_blob = f"{curr_obs.window.title} {curr_obs.window.process_name}"
    if diff.window_changed:
        if _UNEXPECTED_MODAL_RE.search(win_blob):
            return True, f"Unexpected modal/UAC/dialog window '{curr_obs.window.title}' appeared."
        return True, (
            f"Foreground window switched from '{prev_obs.window.title}' "
            f"to '{curr_obs.window.title}'."
        )

    for added in diff.controls_added:
        ctrl_blob = f"{added.control_type} {added.name} {added.automation_id}"
        if added.control_type in {"Window", "Dialog"} or _UNEXPECTED_MODAL_RE.search(ctrl_blob):
            return True, f"Unexpected popup/dialog control '{added.name}' appeared."

    for cmd in ui_remaining:
        if cmd.target_id is not None and curr_obs.resolve_element_by_id(cmd.target_id) is None:
            return True, f"Queued target_id={cmd.target_id} no longer exists in UIA tree."

    if diff.frame_diff_pct >= 55.0:
        return True, f"Large screen jump ({diff.frame_diff_pct:.1f}%) invalidated queued plan."

    return False, "Queued plan remains consistent with current observation."


class DecisionBrain:
    """Bounded sub-second Decision Brain using `SafetyGate`, `diff_observations`, or fast LLM."""

    def __init__(
        self,
        *,
        safety_gate: SafetyGate,
        provider: ModelProvider | None = None,
        timeout_s: float = DEFAULT_DECISION_TIMEOUT_S,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._gate = safety_gate
        self._provider = provider
        self._timeout_s = max(0.01, float(timeout_s))
        self._clock = clock or time.perf_counter
        self._telemetry: deque[dict[str, Any]] = deque(maxlen=256)
        self._last_decision_ms: float = 0.0

    @property
    def last_decision_ms(self) -> float:
        """Duration in milliseconds of the most recent decision check."""
        return self._last_decision_ms

    @property
    def telemetry_history(self) -> tuple[dict[str, Any], ...]:
        """Recent bounded decision latency and fallback records."""
        return tuple(self._telemetry)

    def _record_latency(
        self,
        check: str,
        started: float,
        *,
        used_fallback: bool,
        timed_out: bool = False,
    ) -> float:
        ms = max(0.0, (self._clock() - started) * 1000.0)
        self._last_decision_ms = ms
        self._telemetry.append(
            {
                "check": check,
                "decision_ms": round(ms, 3),
                "used_fallback": used_fallback,
                "timed_out": timed_out,
            }
        )
        return ms

    async def evaluate_addressed(
        self,
        transcript: str,
        recent_context: Sequence[str] = (),
    ) -> AddressedVerdict:
        """Classify whether `transcript` is directed at Sushi vs. ambient chatter."""
        started = self._clock()
        heur_ok, heur_conf, heur_reason = _heuristic_addressed(transcript, recent_context)
        if self._provider is None or not transcript.strip():
            no_provider = self._provider is None
            ms = self._record_latency("is_addressed", started, used_fallback=no_provider)
            return AddressedVerdict(
                addressed=heur_ok,
                confidence=heur_conf,
                reason=heur_reason,
                decision_ms=ms,
                used_fallback=no_provider,
            )

        schema = {
            "type": "object",
            "properties": {
                "addressed": {"type": "boolean"},
                "confidence": {"type": "number"},
                "reason": {"type": "string"},
            },
            "required": ["addressed"],
        }
        ctx_tail = "\n".join(recent_context[-4:])
        prompt = (
            f"Recent turns:\n{ctx_tail}\n\n"
            f"Transcript: {transcript!r}\n"
            "Return JSON {addressed, confidence, reason}: is the user speaking to Sushi?"
        )
        try:
            res = await asyncio.wait_for(
                self._provider.complete_json(
                    [ProviderMessage(role="user", content=prompt)],
                    json_schema=schema,
                    system_prompt="Fast wake/chatter classifier. Be strict on background chatter.",
                ),
                timeout=self._timeout_s,
            )
            ms = self._record_latency("is_addressed", started, used_fallback=False)
            addressed = bool(res.data.get("addressed", heur_ok))
            conf = float(res.data.get("confidence", 0.8))
            reason = str(res.data.get("reason") or "Decision model verdict.")
            return AddressedVerdict(
                addressed=addressed,
                confidence=conf,
                reason=reason,
                decision_ms=ms,
                used_fallback=False,
            )
        except (TimeoutError, ProviderError, ValueError, TypeError):
            ms = self._record_latency("is_addressed", started, used_fallback=True, timed_out=True)
            return AddressedVerdict(
                addressed=heur_ok,
                confidence=heur_conf,
                reason=f"Fallback: {heur_reason}",
                decision_ms=ms,
                used_fallback=True,
            )

    async def is_addressed(
        self,
        transcript: str,
        recent_context: Sequence[str] = (),
    ) -> bool:
        """Filter background conversation not meant for Sushi; records `last_decision_ms`."""
        verdict = await self.evaluate_addressed(transcript, recent_context)
        return verdict.addressed

    async def is_risky(
        self,
        command: ParsedCommand | DesktopAction,
        target_control: UiaControlRecord | GuiControlContext | None = None,
        window_ctx: ActiveWindowMeta | str | None = None,
    ) -> RiskVerdict:
        """Semantic second-opinion risk check backed by 600ms fail-closed SafetyGate fallback."""
        started = self._clock()
        gui_ctx = _build_gui_context(command, target_control, window_ctx)
        assess = self._gate.classify_gui_action(gui_ctx)
        det_tier = SafetyTier.RED if assess.is_irreversible else SafetyTier.YELLOW
        det_cat = assess.category.value if assess.category else None
        det_reason = assess.reason or "Reversible UI action."

        if self._provider is None:
            ms = self._record_latency("is_risky", started, used_fallback=True)
            return RiskVerdict(
                is_risky=assess.is_irreversible,
                tier=det_tier,
                category=det_cat,
                reason=det_reason,
                decision_ms=ms,
                used_fallback=True,
                timed_out=False,
            )

        schema = {
            "type": "object",
            "properties": {
                "risky": {"type": "boolean"},
                "category": {"type": "string"},
                "reason": {"type": "string"},
            },
            "required": ["risky"],
        }
        prompt = (
            f"Command: {_command_summary(command)}\n"
            f"Control: name={gui_ctx.control_name!r}, type={gui_ctx.control_type!r}, "
            f"is_password={gui_ctx.is_password}\n"
            f"Window: title={gui_ctx.window_title!r}, process={gui_ctx.process_name!r}\n"
            f"Deterministic SafetyGate baseline: irreversible={assess.is_irreversible} "
            f"({det_reason})\n"
            "Is this action destructive, financial, credential-sensitive, or externally sending?"
        )
        try:
            res = await asyncio.wait_for(
                self._provider.complete_json(
                    [ProviderMessage(role="user", content=prompt)],
                    json_schema=schema,
                    system_prompt="Security risk classifier. Escalate unsafe actions.",
                ),
                timeout=self._timeout_s,
            )
            ms = self._record_latency("is_risky", started, used_fallback=False)
            model_risky = bool(res.data.get("risky", False))
            # Never downgrade a deterministic SafetyGate RED finding.
            final_risky = assess.is_irreversible or model_risky
            final_tier = SafetyTier.RED if final_risky else SafetyTier.YELLOW
            cat = det_cat or (str(res.data.get("category")) if res.data.get("category") else None)
            reason = (
                det_reason
                if assess.is_irreversible
                else str(res.data.get("reason") or det_reason)
            )
            return RiskVerdict(
                is_risky=final_risky,
                tier=final_tier,
                category=cat,
                reason=reason,
                decision_ms=ms,
                used_fallback=False,
                timed_out=False,
            )
        except TimeoutError:
            ms = self._record_latency("is_risky", started, used_fallback=True, timed_out=True)
            return RiskVerdict(
                is_risky=assess.is_irreversible,
                tier=det_tier,
                category=det_cat,
                reason=f"Timeout fallback to SafetyGate: {det_reason}",
                decision_ms=ms,
                used_fallback=True,
                timed_out=True,
            )
        except (ProviderError, ValueError, TypeError):
            ms = self._record_latency("is_risky", started, used_fallback=True, timed_out=False)
            return RiskVerdict(
                is_risky=assess.is_irreversible,
                tier=det_tier,
                category=det_cat,
                reason=f"Error fallback to SafetyGate: {det_reason}",
                decision_ms=ms,
                used_fallback=True,
                timed_out=False,
            )

    async def step_succeeded(
        self,
        command: ParsedCommand | DesktopAction,
        prev_obs: DesktopObservation,
        curr_obs: DesktopObservation,
    ) -> StepVerdict:
        """Verify whether `command` achieved its expected UI/frame delta."""
        started = self._clock()
        diff = diff_observations(prev_obs, curr_obs)
        heur_ok, heur_reason = _heuristic_step_succeeded(command, curr_obs, diff)
        if self._provider is None:
            ms = self._record_latency("step_succeeded", started, used_fallback=True)
            return StepVerdict(
                succeeded=heur_ok,
                reason=heur_reason,
                decision_ms=ms,
                diff=diff,
                used_fallback=True,
            )

        schema = {
            "type": "object",
            "properties": {
                "succeeded": {"type": "boolean"},
                "reason": {"type": "string"},
            },
            "required": ["succeeded"],
        }
        from typing import Literal

        images: tuple[ProviderImage, ...] = ()
        if curr_obs.som_frame and not curr_obs.is_sensitive_window:
            mime: Literal["image/png", "image/jpeg", "image/webp"] = (
                "image/jpeg" if curr_obs.image_format == "jpeg" else "image/png"
            )
            images = (
                ProviderImage(
                    mime_type=mime,
                    data_b64=base64.b64encode(curr_obs.som_frame).decode("ascii"),
                    detail="low",
                ),
            )
        prompt = (
            f"Attempted command: {_command_summary(command)}\n"
            f"Window: {prev_obs.window.title!r} -> {curr_obs.window.title!r}\n"
            f"Delta: frame_diff={diff.frame_diff_pct:.2f}%, added={len(diff.controls_added)}, "
            f"removed={len(diff.controls_removed)}, focus_changed={diff.focus_changed}, "
            f"value_changes={len(diff.value_changed)}\n"
            "Did the step achieve its expected visual/UIA outcome?"
        )
        try:
            res = await asyncio.wait_for(
                self._provider.complete_json(
                    [ProviderMessage(role="user", content=prompt, images=images)],
                    json_schema=schema,
                    system_prompt="Post-action UI verification critic.",
                ),
                timeout=self._timeout_s,
            )
            ms = self._record_latency("step_succeeded", started, used_fallback=False)
            return StepVerdict(
                succeeded=bool(res.data.get("succeeded", heur_ok)),
                reason=str(res.data.get("reason") or heur_reason),
                decision_ms=ms,
                diff=diff,
                used_fallback=False,
            )
        except (TimeoutError, ProviderError, ValueError, TypeError):
            ms = self._record_latency("step_succeeded", started, used_fallback=True, timed_out=True)
            return StepVerdict(
                succeeded=heur_ok,
                reason=f"Fallback: {heur_reason}",
                decision_ms=ms,
                diff=diff,
                used_fallback=True,
            )

    async def plan_stale(
        self,
        remaining_commands: Sequence[ParsedCommand],
        prev_obs: DesktopObservation,
        curr_obs: DesktopObservation,
    ) -> StaleVerdict:
        """Detect unexpected popups, focus jumps, or missing targets invalidating queued lines."""
        started = self._clock()
        diff = diff_observations(prev_obs, curr_obs)
        heur_stale, heur_reason = _heuristic_plan_stale(
            remaining_commands, prev_obs, curr_obs, diff
        )
        if self._provider is None or not remaining_commands or heur_stale:
            ms = self._record_latency("plan_stale", started, used_fallback=(self._provider is None))
            return StaleVerdict(
                stale=heur_stale,
                reason=heur_reason,
                decision_ms=ms,
                used_fallback=(self._provider is None),
            )

        schema = {
            "type": "object",
            "properties": {
                "stale": {"type": "boolean"},
                "reason": {"type": "string"},
            },
            "required": ["stale"],
        }
        queued_lines = "\n".join(c.raw_line.strip() for c in remaining_commands[:8])
        prompt = (
            f"Window: {prev_obs.window.title!r} -> {curr_obs.window.title!r}\n"
            f"Frame diff: {diff.frame_diff_pct:.2f}%, added={len(diff.controls_added)}, "
            f"removed={len(diff.controls_removed)}\n"
            f"Remaining queued commands:\n{queued_lines}\n"
            "Did an unexpected popup, modal, or navigation invalidate the remaining commands?"
        )
        try:
            res = await asyncio.wait_for(
                self._provider.complete_json(
                    [ProviderMessage(role="user", content=prompt)],
                    json_schema=schema,
                    system_prompt="Check whether remaining UI commands are invalidated.",
                ),
                timeout=self._timeout_s,
            )
            ms = self._record_latency("plan_stale", started, used_fallback=False)
            return StaleVerdict(
                stale=bool(res.data.get("stale", heur_stale)),
                reason=str(res.data.get("reason") or heur_reason),
                decision_ms=ms,
                used_fallback=False,
            )
        except (TimeoutError, ProviderError, ValueError, TypeError):
            ms = self._record_latency("plan_stale", started, used_fallback=True, timed_out=True)
            return StaleVerdict(
                stale=heur_stale,
                reason=f"Fallback: {heur_reason}",
                decision_ms=ms,
                used_fallback=True,
            )


__all__ = [
    "AddressedVerdict",
    "DEFAULT_DECISION_TIMEOUT_S",
    "DecisionBrain",
    "RiskVerdict",
    "StaleVerdict",
    "StepVerdict",
]
