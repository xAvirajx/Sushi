"""Stage 4: Bounded repair loop, 3-attempt circuit breaker, and fail-closed escalation."""

from __future__ import annotations

import asyncio
import inspect
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from sushi.learning.skill_distiller import SkillDistiller

from sushi.body.safety import SafetyError, SafetyTier
from sushi.channels.urgent_alerts import (
    AlertDeliveryError,
    AlertResult,
    AlertSent,
    send_urgent_alert,
)
from sushi.core.config import SushiConfig
from sushi.core.memory import MemoryStore
from sushi.core.privacy_guard import PrivacyBlockedError
from sushi.core.redaction import redact_secrets
from sushi.core.router import ImagePart, LLMRouter
from sushi.verification.checks import run_deterministic_checks
from sushi.verification.critic import CrossModelCritic, VisualVlmCritic
from sushi.verification.escalation import EscalationWaiter
from sushi.verification.evidence import (
    capture_evidence,
    evidence_digest,
    sanitize_untrusted_text,
    truncate_excerpt,
)
from sushi.verification.models import (
    MAX_VERIFICATION_ATTEMPTS_CAP,
    CriticUnavailableError,
    CriticVerdict,
    DeterministicCheckResult,
    EvidenceBundle,
    VerificationResult,
    VerificationSpec,
    VerificationStatus,
    VisualCriticVerdict,
)

logger = logging.getLogger(__name__)

_NON_RETRYABLE_BRIDGE_ERROR_CODES = frozenset(
    {
        "BRIDGE_SAFETY_VIOLATION",
        "BRIDGE_AUTH_REQUIRED",
        "APPROVAL_REQUIRED",
        "APPROVAL_DENIED",
        "APPROVAL_TIMEOUT_FAIL_CLOSED",
    }
)
_ABORT_AFTER_AUDIT_ERROR_CODES = frozenset(
    {"BRIDGE_MEMORY_BUDGET_EXCEEDED", "BRIDGE_UNAVAILABLE"}
)


@dataclass(frozen=True, slots=True)
class AttemptFeedback:
    """Structured Stage 2/3 discrepancy feedback fed into bounded repair attempts."""

    attempt: int
    discrepancies: tuple[str, ...]
    retry_hint: str
    failed_checks: tuple[str, ...] = ()
    tail_logs: str = ""
    tier_level: int = 1


def _build_tail_failure_logs(
    evidence: EvidenceBundle,
    det: DeterministicCheckResult,
    *,
    max_lines: int = 50,
    max_chars: int = 3000,
) -> str:
    """Return sanitized last 40-60 failure log lines from Stage 1/2 evidence."""
    raw_lines: list[str] = []
    if det.failed_checks:
        raw_lines.append("failed_checks=" + ",".join(det.failed_checks))
    for denial in evidence.soft_denials:
        raw_lines.append(f"soft_denial: {denial}")
    if evidence.stderr_excerpt.strip():
        raw_lines.extend(evidence.stderr_excerpt.splitlines())
    elif evidence.stdout_excerpt.strip():
        raw_lines.extend(evidence.stdout_excerpt.splitlines())

    tail = raw_lines[-max_lines:]
    joined = sanitize_untrusted_text("\n".join(tail))
    return truncate_excerpt(joined, max_chars)


@dataclass(frozen=True, slots=True)
class AttemptOutcome:
    """Optional wrapper when an action returns both `EvidenceBundle` and structured payload."""

    evidence: EvidenceBundle
    output_payload: Any = None
    generator_provider: str | None = None
    generator_model: str | None = None
    before_image: ImagePart | None = None
    after_image: ImagePart | None = None


ActionCallback = Callable[
    [int, AttemptFeedback | None],
    Awaitable[EvidenceBundle | AttemptOutcome] | EvidenceBundle | AttemptOutcome,
]


async def _invoke_action(
    action_fn: ActionCallback,
    attempt: int,
    feedback: AttemptFeedback | None,
) -> AttemptOutcome:
    raw = action_fn(attempt, feedback)
    if inspect.isawaitable(raw):
        raw = await raw
    if isinstance(raw, AttemptOutcome):
        return raw
    return AttemptOutcome(evidence=raw, output_payload=None)


async def _emit_async(
    callback: Callable[[dict[str, Any]], Awaitable[None] | None] | None,
    payload: dict[str, Any],
) -> None:
    if callback is None:
        return
    res = callback(payload)
    if inspect.isawaitable(res):
        await res


class VerificationPipeline:
    """Orchestrates Stages 1-4: Evidence -> Deterministic -> ACR Critic -> Circuit Breaker."""

    def __init__(
        self,
        *,
        config: SushiConfig,
        memory: MemoryStore,
        router: LLMRouter,
        critic: CrossModelCritic | None = None,
        visual_critic: VisualVlmCritic | None = None,
        on_verification_failed: Callable[[dict[str, Any]], Awaitable[None] | None] | None = None,
        escalation_waiter: EscalationWaiter | None = None,
        lessons_log_fn: Callable[[str], None] | None = None,
        alert_fn: Callable[..., Awaitable[AlertResult]] | None = None,
        skill_distiller: SkillDistiller | None = None,
    ) -> None:
        self._config = config
        self._memory = memory
        self._router = router
        self._critic = critic or CrossModelCritic(router)
        self._visual_critic = visual_critic or VisualVlmCritic(router)
        self._on_verification_failed = on_verification_failed
        self._escalation_waiter = escalation_waiter
        self._lessons_log_fn = lessons_log_fn
        self._alert_fn = alert_fn or send_urgent_alert
        self._skill_distiller = skill_distiller

    def _effective_attempt_cap(self, spec: VerificationSpec) -> int:
        # RED-tier side-effecting tasks must never auto-retry blindly on Attempt 1 failure.
        if spec.safety_tier == SafetyTier.RED:
            return 1
        return max(
            1,
            min(
                spec.max_attempts,
                self._config.max_verification_attempts,
                MAX_VERIFICATION_ATTEMPTS_CAP,
            ),
        )

    def _next_tier_for_attempt(self, spec: VerificationSpec, *, failed_attempt: int) -> int:
        base = max(0, min(3, int(spec.initial_tier_level)))
        if not spec.enable_tier_shift or spec.safety_tier == SafetyTier.RED:
            return base
        # Attempts 1-2 stay in-tier; Attempt 3 automatically shifts up one Pyramid tier.
        if failed_attempt + 1 >= 3:
            return min(3, base + 1)
        return base

    async def _evaluate_outcome(
        self,
        spec: VerificationSpec,
        outcome: AttemptOutcome,
    ) -> tuple[
        DeterministicCheckResult,
        CriticVerdict | None,
        VisualCriticVerdict | None,
        bool,
        bool,
        tuple[str, ...],
        str,
    ]:
        attempt_spec = replace(
            spec,
            generator_provider=outcome.generator_provider or spec.generator_provider,
            generator_model=outcome.generator_model or spec.generator_model,
        )
        det = run_deterministic_checks(
            attempt_spec,
            outcome.evidence,
            output_payload=outcome.output_payload,
        )
        if not det.ok:
            return (
                det,
                None,
                None,
                False,
                False,
                det.failed_checks,
                "Fix deterministic check failures: " + ", ".join(det.failed_checks),
            )

        if (
            attempt_spec.visual_critic
            and outcome.before_image is not None
            and outcome.after_image is not None
        ):
            try:
                vis_verdict = await self._visual_critic.evaluate(
                    attempt_spec,
                    outcome.evidence,
                    before_image=outcome.before_image,
                    after_image=outcome.after_image,
                )
            except (CriticUnavailableError, PrivacyBlockedError) as exc:
                return (det, None, None, True, True, (str(exc),), "")
            if vis_verdict.action == "PASS":
                return (det, None, vis_verdict, False, False, (), "")
            disc = vis_verdict.unmet_criteria or ("Visual VLM critic rejected outcome.",)
            should_break = vis_verdict.action == "ESCALATE"
            return (
                det,
                None,
                vis_verdict,
                False,
                should_break,
                disc,
                vis_verdict.retry_hint or "Address unmet visual criteria.",
            )

        try:
            critic_verdict = await self._critic.evaluate(attempt_spec, outcome.evidence)
        except (CriticUnavailableError, PrivacyBlockedError) as exc:
            return (det, None, None, True, True, (str(exc),), "")

        if critic_verdict.verdict == "pass":
            return (det, critic_verdict, None, False, False, (), "")

        disc = critic_verdict.discrepancies or ("Cross-model critic rejected output.",)
        return (
            det,
            critic_verdict,
            None,
            False,
            False,
            disc,
            critic_verdict.retry_hint or "Address critic discrepancies.",
        )

    async def run(
        self,
        spec: VerificationSpec,
        action_fn: ActionCallback,
    ) -> VerificationResult:
        """Execute up to `attempt_cap` verification attempts and trip fail-closed on failure."""
        attempt_cap = self._effective_attempt_cap(spec)
        feedback: AttemptFeedback | None = None

        last_evidence = capture_evidence(attempt=1)
        last_det = DeterministicCheckResult(ok=False, failed_checks=("not_executed",))
        last_critic: CriticVerdict | None = None
        last_visual: VisualCriticVerdict | None = None
        last_discrepancies: tuple[str, ...] = ()
        critic_unavailable = False
        attempts_used = 0
        current_tier = max(0, min(3, int(spec.initial_tier_level)))

        for attempt in range(1, attempt_cap + 1):
            attempts_used = attempt
            if feedback is not None:
                current_tier = feedback.tier_level
            try:
                outcome = await _invoke_action(action_fn, attempt, feedback)
            except asyncio.CancelledError:
                raise
            except SafetyError:
                raise
            except Exception as exc:
                err_code = str(getattr(exc, "error_code", "") or "")
                if err_code in _NON_RETRYABLE_BRIDGE_ERROR_CODES:
                    raise
                safe_err = redact_secrets(str(exc), config=self._config)
                logger.warning(
                    "verification.action_failed task_id=%s attempt=%s code=%s err=%s",
                    spec.task_id,
                    attempt,
                    err_code or type(exc).__name__,
                    safe_err,
                )
                last_evidence = capture_evidence(
                    attempt=attempt,
                    exit_code=1,
                    stderr=safe_err,
                )
                last_det = run_deterministic_checks(spec, last_evidence)
                last_critic = None
                last_visual = None
                critic_unavailable = False
                last_discrepancies = (safe_err,)
                next_tier = self._next_tier_for_attempt(spec, failed_attempt=attempt)
                feedback = AttemptFeedback(
                    attempt=attempt,
                    discrepancies=last_discrepancies,
                    retry_hint="Resolve execution error before retrying.",
                    failed_checks=last_det.failed_checks,
                    tail_logs=_build_tail_failure_logs(last_evidence, last_det),
                    tier_level=next_tier,
                )
                if err_code in _ABORT_AFTER_AUDIT_ERROR_CODES:
                    break
                continue

            last_evidence = outcome.evidence
            (
                last_det,
                last_critic,
                last_visual,
                critic_unavailable,
                should_break,
                last_discrepancies,
                retry_hint,
            ) = await self._evaluate_outcome(spec, outcome)

            passed = (
                last_det.ok
                and not critic_unavailable
                and (
                    (last_critic is not None and last_critic.verdict == "pass")
                    or (last_visual is not None and last_visual.action == "PASS")
                )
            )
            if passed:
                c_prov = (
                    last_critic.critic_provider
                    if last_critic
                    else last_visual.critic_provider
                    if last_visual
                    else None
                )
                c_mod = (
                    last_critic.critic_model
                    if last_critic
                    else last_visual.critic_model
                    if last_visual
                    else None
                )
                audit_row = self._memory.record_verification_run(
                    task_id=spec.task_id,
                    session_id=spec.session_id,
                    safety_tier=spec.safety_tier.value,
                    attempts_used=attempt,
                    status=VerificationStatus.PASSED.value,
                    critic_provider=c_prov,
                    critic_model=c_mod,
                    discrepancies=(),
                    evidence_hash=evidence_digest(last_evidence),
                )
                if self._skill_distiller is not None and (
                    len(spec.tool_calls) >= 2 or spec.repetition_count >= 2
                ):
                    from sushi.learning.skill_distiller import DistillationCandidate

                    try:
                        await self._skill_distiller.propose_from_verification_pass(
                            DistillationCandidate(
                                task_id=spec.task_id,
                                session_id=spec.session_id,
                                goal=spec.goal,
                                tool_calls=spec.tool_calls,
                                steps_summary=last_evidence.stdout_excerpt[:600],
                                repetition_count=spec.repetition_count,
                            )
                        )
                    except Exception as exc:
                        logger.warning(
                            "verification.skill_distill_failed task_id=%s err=%s",
                            spec.task_id,
                            redact_secrets(str(exc), config=self._config),
                        )
                return VerificationResult(
                    ok=True,
                    status=VerificationStatus.PASSED,
                    attempts_used=attempt,
                    evidence=last_evidence,
                    deterministic=last_det,
                    critic=last_critic,
                    escalated=False,
                    audit_id=audit_row.id,
                    visual_critic=last_visual,
                )

            if should_break:
                break

            next_tier = self._next_tier_for_attempt(spec, failed_attempt=attempt)
            feedback = AttemptFeedback(
                attempt=attempt,
                discrepancies=last_discrepancies,
                retry_hint=retry_hint,
                failed_checks=last_det.failed_checks,
                tail_logs=_build_tail_failure_logs(last_evidence, last_det),
                tier_level=next_tier,
            )

        # Stage 4: Circuit breaker tripped -> SQLite audit + WS event + selective ntfy P5
        terminal_status = (
            VerificationStatus.CRITIC_UNAVAILABLE
            if critic_unavailable
            else VerificationStatus.CIRCUIT_OPEN
        )
        c_prov = (
            last_critic.critic_provider
            if last_critic
            else last_visual.critic_provider
            if last_visual
            else None
        )
        c_mod = (
            last_critic.critic_model
            if last_critic
            else last_visual.critic_model
            if last_visual
            else None
        )
        audit_row = self._memory.record_verification_run(
            task_id=spec.task_id,
            session_id=spec.session_id,
            safety_tier=spec.safety_tier.value,
            attempts_used=attempts_used,
            status=terminal_status.value,
            critic_provider=c_prov,
            critic_model=c_mod,
            discrepancies=last_discrepancies,
            evidence_hash=evidence_digest(last_evidence),
        )

        safe_discrepancies = [
            redact_secrets(item, config=self._config) for item in last_discrepancies
        ]
        if self._lessons_log_fn is not None:
            try:
                self._lessons_log_fn(
                    f"task={spec.task_id} status={terminal_status.value} "
                    f"tier={current_tier} discrepancies={'; '.join(safe_discrepancies[:3])}"
                )
            except Exception as exc:
                logger.warning("verification.lessons_log_failed err=%s", exc)

        escalated_ntfy = False
        if spec.critical or spec.safety_tier == SafetyTier.RED:
            try:
                alert_res = await self._alert_fn(
                    self._config,
                    title=f"Sushi Verification Halted ({spec.safety_tier.value.upper()})",
                    message=(
                        f"Task '{spec.task_id}' failed verification "
                        f"({terminal_status.value}, attempts={attempts_used}): "
                        f"{'; '.join(safe_discrepancies[:3])}"
                    ),
                )
                escalated_ntfy = isinstance(alert_res, AlertSent)
            except AlertDeliveryError as exc:
                logger.error(
                    "verification.ntfy_escalation_failed task_id=%s err=%s",
                    spec.task_id,
                    redact_secrets(str(exc), config=self._config),
                )

        ws_payload: dict[str, Any] = {
            "type": "verification_failed",
            "task_id": spec.task_id,
            "session_id": spec.session_id,
            "status": terminal_status.value,
            "attempts_used": attempts_used,
            "safety_tier": spec.safety_tier.value,
            "discrepancies": safe_discrepancies,
            "escalated_ntfy": escalated_ntfy,
        }
        try:
            await _emit_async(self._on_verification_failed, ws_payload)
        except Exception:
            logger.exception(
                "verification.ws_broadcast_failed task_id=%s",
                spec.task_id,
            )

        esc_decision_str: str | None = None
        if self._escalation_waiter is not None:
            unmet = tuple(safe_discrepancies)
            weak = last_visual.weakest_assumptions if last_visual is not None else ()
            conf = (
                last_visual.confidence
                if last_visual is not None
                else last_critic.confidence
                if last_critic is not None
                else 0.0
            )
            esc_dec = await self._escalation_waiter.open_ticket(
                task_id=spec.task_id,
                session_id=spec.session_id,
                reason="; ".join(safe_discrepancies[:2]) or terminal_status.value,
                attempt=attempts_used,
                tier_level=current_tier,
                unmet_criteria=unmet,
                weakest_assumptions=weak,
                confidence=conf,
            )
            esc_decision_str = esc_dec.decision
            if esc_dec.decision == "retry_hint" and spec.safety_tier != SafetyTier.RED:
                hint_tier = min(3, current_tier + 1)
                hint_fb = AttemptFeedback(
                    attempt=attempts_used + 1,
                    discrepancies=last_discrepancies,
                    retry_hint=(
                        sanitize_untrusted_text(esc_dec.hint)
                        if esc_dec.hint
                        else "Follow human escalation hint."
                    ),
                    failed_checks=last_det.failed_checks,
                    tail_logs=_build_tail_failure_logs(last_evidence, last_det),
                    tier_level=hint_tier,
                )
                try:
                    hint_out = await _invoke_action(action_fn, attempts_used + 1, hint_fb)
                    (
                        h_det,
                        h_critic,
                        h_vis,
                        h_unavail,
                        _,
                        _,
                        _,
                    ) = await self._evaluate_outcome(spec, hint_out)
                    if (
                        h_det.ok
                        and not h_unavail
                        and (
                            (h_critic is not None and h_critic.verdict == "pass")
                            or (h_vis is not None and h_vis.action == "PASS")
                        )
                    ):
                        pass_row = self._memory.record_verification_run(
                            task_id=spec.task_id,
                            session_id=spec.session_id,
                            safety_tier=spec.safety_tier.value,
                            attempts_used=attempts_used + 1,
                            status=VerificationStatus.PASSED.value,
                            critic_provider=(
                                h_critic.critic_provider
                                if h_critic
                                else h_vis.critic_provider
                                if h_vis
                                else None
                            ),
                            critic_model=(
                                h_critic.critic_model
                                if h_critic
                                else h_vis.critic_model
                                if h_vis
                                else None
                            ),
                            discrepancies=(),
                            evidence_hash=evidence_digest(hint_out.evidence),
                        )
                        return VerificationResult(
                            ok=True,
                            status=VerificationStatus.PASSED,
                            attempts_used=attempts_used + 1,
                            evidence=hint_out.evidence,
                            deterministic=h_det,
                            critic=h_critic,
                            escalated=True,
                            audit_id=pass_row.id,
                            visual_critic=h_vis,
                            escalation_decision="retry_hint",
                        )
                except Exception as exc:
                    logger.warning(
                        "verification.retry_hint_failed task_id=%s err=%s",
                        spec.task_id,
                        redact_secrets(str(exc), config=self._config),
                    )

        return VerificationResult(
            ok=False,
            status=terminal_status,
            attempts_used=attempts_used,
            evidence=last_evidence,
            deterministic=last_det,
            critic=last_critic,
            escalated=True,
            audit_id=audit_row.id,
            visual_critic=last_visual,
            escalation_decision=esc_decision_str,
        )


async def verify_and_repair(
    *,
    config: SushiConfig,
    memory: MemoryStore,
    router: LLMRouter,
    spec: VerificationSpec,
    action_fn: ActionCallback,
    on_verification_failed: Callable[[dict[str, Any]], Awaitable[None] | None] | None = None,
) -> VerificationResult:
    """Convenience helper running a single `VerificationPipeline.run()` cycle."""
    pipeline = VerificationPipeline(
        config=config,
        memory=memory,
        router=router,
        on_verification_failed=on_verification_failed,
    )
    return await pipeline.run(spec, action_fn)
