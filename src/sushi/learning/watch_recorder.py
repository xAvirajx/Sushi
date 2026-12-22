"""Consent-gated 'watch me do this once' recorder (#2) feeding SkillDistiller + SkillScanner."""

from __future__ import annotations

import inspect
import logging
import re
import secrets
import threading
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sushi.core.config import SushiConfig
from sushi.core.redaction import redact_secrets
from sushi.learning.skill_distiller import DistillationCandidate, SkillDistiller
from sushi.safety.app_trust import AppTrustManager

logger = logging.getLogger(__name__)

MASKED_PASSWORD = "[MASKED_PASSWORD]"
DEFAULT_MAX_WATCH_STEPS = 100

_PASSWORD_FIELD_RE = re.compile(
    r"(?i)\b(?:password|passwd|pwd|passcode|pin\s*code|otp|one[- ]time\s*code|"
    r"verification\s*code|cvv|cvc|secret\s*key|api\s*key|token)\b"
)


@dataclass(frozen=True, slots=True)
class WatchStep:
    """Single redacted, app-trust-filtered UI demonstration step."""

    index: int
    timestamp: str
    process_name: str
    window_title: str
    control_name: str
    control_type: str
    action_kind: str
    value_summary: str
    is_password: bool = False

    def to_dict(self) -> dict[str, Any]:
        """Serialize step for status endpoints and UI previews."""
        return {
            "index": self.index,
            "timestamp": self.timestamp,
            "process_name": self.process_name,
            "window_title": self.window_title,
            "control_name": self.control_name,
            "control_type": self.control_type,
            "action_kind": self.action_kind,
            "value_summary": self.value_summary,
            "is_password": self.is_password,
        }


class WatchSessionRecorder:
    """Opt-in step recorder that redacts secrets, masks passwords, and drops excluded apps."""

    def __init__(
        self,
        *,
        config: SushiConfig,
        skill_distiller: SkillDistiller,
        app_trust: AppTrustManager | None = None,
        max_steps: int = DEFAULT_MAX_WATCH_STEPS,
        on_state_change: Callable[[dict[str, Any]], Awaitable[None] | None] | None = None,
    ) -> None:
        self._config = config
        self._skill_distiller = skill_distiller
        self._app_trust = app_trust
        self._max_steps = max(1, int(max_steps))
        self._on_state_change = on_state_change

        self._lock = threading.Lock()
        self._recording = False
        self._watch_id = ""
        self._goal = ""
        self._session_id = "default"
        self._started_at = ""
        self._steps: list[WatchStep] = []
        self._skipped_blocked_app_count = 0
        self._masked_password_count = 0

    @property
    def is_recording(self) -> bool:
        """True strictly while a consent-approved demonstration session is active."""
        with self._lock:
            return self._recording

    def status(self) -> dict[str, Any]:
        """Return current recorder status snapshot."""
        with self._lock:
            return {
                "recording": self._recording,
                "watch_id": self._watch_id,
                "goal": self._goal,
                "session_id": self._session_id,
                "started_at": self._started_at,
                "step_count": len(self._steps),
                "skipped_blocked_app_count": self._skipped_blocked_app_count,
                "masked_password_count": self._masked_password_count,
            }

    async def _emit_state(self, extra: dict[str, Any] | None = None) -> None:
        if self._on_state_change is None:
            return
        payload = {"type": "watch_recorder_state", **self.status()}
        if extra:
            payload.update(extra)
        try:
            res = self._on_state_change(payload)
            if inspect.isawaitable(res):
                await res
        except Exception as exc:
            logger.warning("watch_recorder.emit_failed err=%s", exc)

    def start(
        self,
        *,
        goal: str,
        session_id: str = "default",
        consent: bool = False,
    ) -> dict[str, Any]:
        """Start recording a demonstration. Fails closed unless `consent=True`."""
        if consent is not True:
            raise PermissionError(
                "Explicit user consent (consent=true) is required to start watch recording."
            )
        clean_goal = " ".join(redact_secrets(str(goal or ""), config=self._config).split())[:180]
        if not clean_goal:
            raise ValueError("A workflow goal description is required to start watching.")
        with self._lock:
            self._recording = True
            self._watch_id = f"watch-{secrets.token_hex(6)}"
            self._goal = clean_goal
            self._session_id = str(session_id or "default").strip()[:128]
            self._started_at = datetime.now(UTC).isoformat()
            self._steps = []
            self._skipped_blocked_app_count = 0
            self._masked_password_count = 0
        return self.status()

    def record_step(
        self,
        *,
        process_name: str = "",
        window_title: str = "",
        control_name: str = "",
        control_type: str = "",
        action_kind: str = "click",
        value_summary: str = "",
        is_password: bool = False,
    ) -> WatchStep | None:
        """Record a single UI step after app-trust filtering, password masking, and redaction."""
        with self._lock:
            if not self._recording:
                return None

        clean_proc = str(process_name or "").strip()[:128]
        raw_title = str(window_title or "").strip()

        if self._app_trust is not None:
            policy = self._app_trust.evaluate(process_name=clean_proc, window_title=raw_title)
            if not policy.capture_allowed:
                with self._lock:
                    self._skipped_blocked_app_count += 1
                logger.debug(
                    "watch_recorder.step_dropped_trust proc=%s reason=%s",
                    clean_proc,
                    policy.reason,
                )
                return None

        clean_title = " ".join(redact_secrets(raw_title, config=self._config).split())[:180]
        clean_ctrl = " ".join(
            redact_secrets(str(control_name or ""), config=self._config).split()
        )[:120]
        clean_type = str(control_type or "").strip()[:64]
        clean_action = str(action_kind or "click").strip().lower()[:40]

        looks_password = bool(
            is_password
            or _PASSWORD_FIELD_RE.search(clean_ctrl)
            or _PASSWORD_FIELD_RE.search(clean_type)
        )
        if looks_password:
            safe_val = MASKED_PASSWORD
        else:
            safe_val = " ".join(
                redact_secrets(str(value_summary or ""), config=self._config).split()
            )[:240]

        with self._lock:
            if not self._recording:
                return None
            if len(self._steps) >= self._max_steps:
                return None
            if looks_password:
                self._masked_password_count += 1
            step = WatchStep(
                index=len(self._steps) + 1,
                timestamp=datetime.now(UTC).isoformat(),
                process_name=clean_proc,
                window_title=clean_title,
                control_name=clean_ctrl,
                control_type=clean_type,
                action_kind=clean_action,
                value_summary=safe_val,
                is_password=looks_password,
            )
            self._steps.append(step)
            return step

    def cancel(self) -> dict[str, Any]:
        """Cancel active watch session and discard recorded steps cleanly."""
        with self._lock:
            skipped = self._skipped_blocked_app_count
            masked = self._masked_password_count
            self._recording = False
            self._watch_id = ""
            self._goal = ""
            self._started_at = ""
            self._steps = []
            self._skipped_blocked_app_count = 0
            self._masked_password_count = 0
        return {
            "ok": True,
            "recording": False,
            "cancelled": True,
            "skipped_blocked_app_count": skipped,
            "masked_password_count": masked,
        }

    def _build_steps_summary(self, steps: list[WatchStep]) -> str:
        if not steps:
            return "No safe UI steps were recorded during the session."
        lines: list[str] = []
        for step in steps:
            loc_parts = [p for p in (step.process_name, step.window_title) if p]
            loc = " / ".join(loc_parts) if loc_parts else "desktop"
            target = f"{step.control_type} '{step.control_name}'".strip()
            detail = f" with value: {step.value_summary}" if step.value_summary else ""
            lines.append(f"{step.index}. [{loc}] {step.action_kind} {target}{detail}".strip())
        return "\n".join(lines)

    async def finish_and_propose(self, *, goal_override: str = "") -> dict[str, Any]:
        """Stop session, run SkillDistiller + SkillScanner, and queue Red approval if safe."""
        with self._lock:
            if not self._recording:
                return {
                    "ok": False,
                    "recording": False,
                    "status": "not_recording",
                    "scan_passed": False,
                    "approval_request_id": None,
                }
            watch_id = self._watch_id
            goal = goal_override.strip() or self._goal
            session_id = self._session_id
            steps = list(self._steps)
            skipped = self._skipped_blocked_app_count
            masked = self._masked_password_count

            self._recording = False
            self._watch_id = ""
            self._goal = ""
            self._started_at = ""
            self._steps = []
            self._skipped_blocked_app_count = 0
            self._masked_password_count = 0

        safe_goal = " ".join(redact_secrets(goal, config=self._config).split())[:180]
        tool_calls = tuple(
            dict.fromkeys(
                step.action_kind for step in steps if step.action_kind
            )
        ) or ("watched_step",)
        summary = self._build_steps_summary(steps)
        candidate = DistillationCandidate(
            task_id=watch_id,
            session_id=session_id,
            goal=safe_goal,
            tool_calls=tool_calls,
            steps_summary=summary,
            repetition_count=2,
        )
        skill_name, _desc, content_md = self._skill_distiller.draft_skill_markdown(candidate)
        draft = await self._skill_distiller.propose_custom_draft(
            skill_name=skill_name,
            content_md=content_md,
            session_id=session_id,
        )
        payload: dict[str, Any] = {
            "ok": bool(draft.scan_passed),
            "recording": False,
            "watch_id": watch_id,
            "draft_id": draft.draft_id,
            "skill_name": draft.skill_name,
            "status": draft.status,
            "scan_passed": bool(draft.scan_passed),
            "approval_request_id": draft.approval_request_id,
            "step_count": len(steps),
            "skipped_blocked_app_count": skipped,
            "masked_password_count": masked,
        }
        await self._emit_state(payload)
        return payload
