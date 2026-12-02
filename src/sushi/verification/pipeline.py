"""Stage 4: Bounded repair loop, 3-attempt circuit breaker, and fail-closed escalation."""

from __future__ import annotations

import asyncio
import inspect
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from typing import Any

from sushi.body.safety import SafetyError, SafetyTier
from sushi.channels.urgent_alerts import (
    AlertDeliveryError,
    AlertResult,
    AlertSent,
    send_urgent_alert,
)
from sushi.core.config import SushiConfig
from sushi.core.memory import MemoryStore
from sushi.core.redaction import redact_secrets
from sushi.core.router import LLMRouter
from sushi.verification.checks import run_deterministic_checks
from sushi.verification.critic import CrossModelCritic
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
        on_verification_failed: Callable[[dict[str, Any]], Awaitable[None] | None] | None = None,
        alert_fn: Callable[..., Awaitable[AlertResult]] | None = None,
    ) -> None:
        self._config = config
        self._memory = memory
        self._router = router
        self._critic = critic or CrossModelCritic(router)
        self._on_verification_failed = on_verification_failed
        self._alert_fn = alert_fn or send_urgent_alert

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
        last_discrepancies: tuple[str, ...] = ()
        critic_unavailable = False
        attempts_used = 0

        for attempt in range(1, attempt_cap + 1):
            attempts_used = attempt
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
                critic_unavailable = False
                last_discrepancies = (safe_err,)
                feedback = AttemptFeedback(
                    attempt=attempt,
                    discrepancies=last_discrepancies,
                    retry_hint="Resolve execution error before retrying.",
                    failed_checks=last_det.failed_checks,
                    tail_logs=_build_tail_failure_logs(last_evidence, last_det),
                )
                if err_code in _ABORT_AFTER_AUDIT_ERROR_CODES:
                    break
                continue

            last_evidence = outcome.evidence
            attempt_spec = replace(
                spec,
                generator_provider=outcome.generator_provider or spec.generator_provider,
                generator_model=outcome.generator_model or spec.generator_model,
            )
            last_det = run_deterministic_checks(
                attempt_spec,
                last_evidence,
                output_payload=outcome.output_payload,
            )

            if not last_det.ok:
                last_critic = None
                critic_unavailable = False
                last_discrepancies = last_det.failed_checks
                feedback = AttemptFeedback(
                    attempt=attempt,
                    discrepancies=last_discrepancies,
                    retry_hint=(
                        "Fix deterministic check failures: "
                        + ", ".join(last_det.failed_checks)
                    ),
                    failed_checks=last_det.failed_checks,
                    tail_logs=_build_tail_failure_logs(last_evidence, last_det),
                )
                continue

            try:
                last_critic = await self._critic.evaluate(attempt_spec, last_evidence)
                critic_unavailable = False
            except CriticUnavailableError as exc:
                last_critic = None
                critic_unavailable = True
                last_discrepancies = (str(exc),)
                break

            if last_critic.verdict == "pass":
                audit_row = self._memory.record_verification_run(
                    task_id=spec.task_id,
                    session_id=spec.session_id,
                    safety_tier=spec.safety_tier.value,
                    attempts_used=attempt,
                    status=VerificationStatus.PASSED.value,
                    critic_provider=last_critic.critic_provider,
                    critic_model=last_critic.critic_model,
                    discrepancies=(),
                    evidence_hash=evidence_digest(last_evidence),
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
                )

            last_discrepancies = last_critic.discrepancies or (
                "Cross-model critic rejected output.",
            )
            feedback = AttemptFeedback(
                attempt=attempt,
                discrepancies=last_discrepancies,
                retry_hint=last_critic.retry_hint or "Address critic discrepancies.",
                failed_checks=last_det.failed_checks,
                tail_logs=_build_tail_failure_logs(last_evidence, last_det),
            )

        # Stage 4: Circuit breaker tripped -> SQLite audit + WS event + selective ntfy P5
        terminal_status = (
            VerificationStatus.CRITIC_UNAVAILABLE
            if critic_unavailable
            else VerificationStatus.CIRCUIT_OPEN
        )
        audit_row = self._memory.record_verification_run(
            task_id=spec.task_id,
            session_id=spec.session_id,
            safety_tier=spec.safety_tier.value,
            attempts_used=attempts_used,
            status=terminal_status.value,
            critic_provider=last_critic.critic_provider if last_critic else None,
            critic_model=last_critic.critic_model if last_critic else None,
            discrepancies=last_discrepancies,
            evidence_hash=evidence_digest(last_evidence),
        )

        safe_discrepancies = [
            redact_secrets(item, config=self._config) for item in last_discrepancies
        ]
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

        return VerificationResult(
            ok=False,
            status=terminal_status,
            attempts_used=attempts_used,
            evidence=last_evidence,
            deterministic=last_det,
            critic=last_critic,
            escalated=True,
            audit_id=audit_row.id,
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
