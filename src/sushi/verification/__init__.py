"""Four-stage verification pipeline, cross-model ACR critic, and circuit breaker."""

from sushi.verification.checks import run_deterministic_checks
from sushi.verification.critic import CrossModelCritic
from sushi.verification.evidence import (
    capture_evidence,
    compute_file_sha256,
    compute_paths_sha256,
    evidence_digest,
    render_sandboxed_evidence,
    sanitize_untrusted_text,
    truncate_excerpt,
)
from sushi.verification.models import (
    MAX_VERIFICATION_ATTEMPTS_CAP,
    CriticUnavailableError,
    CriticVerdict,
    DeterministicCheckResult,
    EvidenceBundle,
    VerificationCircuitOpenError,
    VerificationError,
    VerificationResult,
    VerificationSpec,
    VerificationStatus,
)
from sushi.verification.pipeline import (
    AttemptFeedback,
    AttemptOutcome,
    VerificationPipeline,
    verify_and_repair,
)

__all__ = [
    "MAX_VERIFICATION_ATTEMPTS_CAP",
    "AttemptFeedback",
    "AttemptOutcome",
    "CriticUnavailableError",
    "CriticVerdict",
    "CrossModelCritic",
    "DeterministicCheckResult",
    "EvidenceBundle",
    "VerificationCircuitOpenError",
    "VerificationError",
    "VerificationPipeline",
    "VerificationResult",
    "VerificationSpec",
    "VerificationStatus",
    "capture_evidence",
    "compute_file_sha256",
    "compute_paths_sha256",
    "evidence_digest",
    "render_sandboxed_evidence",
    "run_deterministic_checks",
    "sanitize_untrusted_text",
    "truncate_excerpt",
    "verify_and_repair",
]
