"""Four-stage verification pipeline, cross-model ACR critic, and circuit breaker."""

from sushi.verification.evidence import (
    capture_evidence,
    compute_file_sha256,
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

__all__ = [
    "MAX_VERIFICATION_ATTEMPTS_CAP",
    "CriticUnavailableError",
    "CriticVerdict",
    "DeterministicCheckResult",
    "EvidenceBundle",
    "VerificationCircuitOpenError",
    "VerificationError",
    "VerificationResult",
    "VerificationSpec",
    "VerificationStatus",
    "capture_evidence",
    "compute_file_sha256",
    "evidence_digest",
    "render_sandboxed_evidence",
    "sanitize_untrusted_text",
    "truncate_excerpt",
]
