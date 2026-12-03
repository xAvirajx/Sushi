"""Typed data models and exceptions for the 4-stage verification pipeline."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal

from sushi.body.safety import SafetyTier

MAX_VERIFICATION_ATTEMPTS_CAP = 3
VisualVerdictAction = Literal["PASS", "PATCH", "ESCALATE"]
EscalationDecisionType = Literal["retry_hint", "take_over", "abort", "expired"]


class VerificationStatus(StrEnum):
    """Terminal or per-run status of the 4-stage verification pipeline."""

    PASSED = "passed"
    FAILED = "failed"
    CIRCUIT_OPEN = "circuit_open"
    CRITIC_UNAVAILABLE = "critic_unavailable"


class VerificationError(RuntimeError):
    """Base structured error raised by the 4-stage verification subsystem."""

    def __init__(self, error_code: str, message: str) -> None:
        self.error_code = error_code
        self.message = message
        super().__init__(f"[{error_code}] {message}")


class VerificationCircuitOpenError(VerificationError):
    """Raised when verification halts after exhausting allowed retry attempts."""

    def __init__(self, message: str) -> None:
        super().__init__("VERIFICATION_CIRCUIT_OPEN", message)


class CriticUnavailableError(VerificationError):
    """Raised fail-closed when no independent non-Gemini critic can grade evidence."""

    def __init__(self, message: str) -> None:
        super().__init__("CRITIC_UNAVAILABLE", message)


class EscalationTimeoutError(VerificationError):
    """Raised fail-closed when an interactive PWA escalation ticket expires."""

    def __init__(self, message: str) -> None:
        super().__init__("ESCALATION_TIMEOUT_FAIL_CLOSED", message)


@dataclass(frozen=True, slots=True)
class VerificationSpec:
    """Immutable specification binding a task run, safety tier, and verification checks."""

    task_id: str
    session_id: str
    goal: str
    safety_tier: SafetyTier
    critical: bool = False
    max_attempts: int = MAX_VERIFICATION_ATTEMPTS_CAP
    expected_paths: tuple[Path, ...] = ()
    required_exit_code: int | None = 0
    output_schema: dict[str, Any] | None = None
    generator_provider: str = "gemini"
    generator_model: str = ""
    require_non_empty_output: bool = True
    require_workspace_mutations: bool = False
    initial_tier_level: int = 1
    enable_tier_shift: bool = False
    visual_critic: bool = False
    tool_calls: tuple[str, ...] = ()
    repetition_count: int = 1

    def __post_init__(self) -> None:
        normalized_tier = SafetyTier.normalize(str(self.safety_tier))
        clamped = max(1, min(MAX_VERIFICATION_ATTEMPTS_CAP, int(self.max_attempts)))
        clamped_lvl = max(0, min(3, int(self.initial_tier_level)))
        object.__setattr__(self, "safety_tier", normalized_tier)
        object.__setattr__(self, "max_attempts", clamped)
        object.__setattr__(self, "initial_tier_level", clamped_lvl)


@dataclass(frozen=True, slots=True)
class EvidenceBundle:
    """Bounded Stage 1 ground-truth proof captured post-action."""

    attempt: int
    exit_code: int | None = None
    stdout_excerpt: str = ""
    stderr_excerpt: str = ""
    http_status: int | None = None
    dom_excerpt: str = ""
    uia_excerpt: str = ""
    ocr_excerpt: str = ""
    git_diff_stat: str = ""
    file_hashes: dict[str, str] = field(default_factory=dict)
    pre_file_hashes: dict[str, str] = field(default_factory=dict)
    screenshot_ref: str | None = None
    after_screenshot_ref: str | None = None
    captured_at: str = ""
    soft_denials: tuple[str, ...] = ()
    collector_reports: tuple[dict[str, Any], ...] = ()
    collector_errors: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class CollectorEvidence:
    """Generic non-code collector report summary."""

    kind: str
    ok: bool
    summary: str
    details: dict[str, Any] = field(default_factory=dict)
    errors: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class DeterministicCheckResult:
    """Outcome of Stage 2 deterministic checks."""

    ok: bool
    failed_checks: tuple[str, ...] = ()
    details: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class CriticVerdict:
    """Strict structured verdict emitted by Stage 3 Cross-Model ACR Critic."""

    verdict: Literal["pass", "fail"]
    confidence: float
    discrepancies: tuple[str, ...] = ()
    retry_hint: str = ""
    critic_provider: str = ""
    critic_model: str = ""


@dataclass(frozen=True, slots=True)
class VisualCriticVerdict:
    """Strict structured Outskill ACR verdict emitted by Stage 3 Visual VLM Critic."""

    action: VisualVerdictAction
    confidence: float
    unmet_criteria: tuple[str, ...] = ()
    weakest_assumptions: tuple[str, ...] = ()
    retry_hint: str = ""
    critic_provider: str = ""
    critic_model: str = ""


@dataclass(frozen=True, slots=True)
class EscalationTicket:
    """Interactive PWA escalation payload emitted when verification halts or stalls."""

    ticket_id: str
    task_id: str
    session_id: str
    reason: str
    attempt: int
    tier_level: int
    unmet_criteria: tuple[str, ...] = ()
    weakest_assumptions: tuple[str, ...] = ()
    confidence: float = 0.0
    expires_at: str = ""


@dataclass(frozen=True, slots=True)
class EscalationDecision:
    """User resolution or fail-closed expiry for an `EscalationTicket`."""

    decision: EscalationDecisionType
    hint: str = ""
    resolved_at: str = ""


@dataclass(frozen=True, slots=True)
class VerificationResult:
    """Aggregate result returned by `VerificationPipeline.run()`."""

    ok: bool
    status: VerificationStatus
    attempts_used: int
    evidence: EvidenceBundle
    deterministic: DeterministicCheckResult
    critic: CriticVerdict | None = None
    escalated: bool = False
    audit_id: int | None = None
    visual_critic: VisualCriticVerdict | None = None
    escalation_ticket_id: str | None = None
    escalation_decision: str | None = None
