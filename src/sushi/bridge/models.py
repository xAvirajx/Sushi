"""Typed data models, events, and structured exceptions for the Antigravity bridge."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from sushi.body.safety import SafetyTier

if TYPE_CHECKING:
    from sushi.verification.models import VerificationResult


class DelegationMode(StrEnum):
    """Supported Antigravity headless delegation modes (`--mode auto` forbidden)."""

    PLAN = "plan"
    ACCEPT_EDITS = "accept_edits"

    @property
    def cli_flag_value(self) -> str:
        """Return the exact CLI `--mode` flag value."""
        if self is DelegationMode.PLAN:
            return "plan"
        return "accept-edits"


class BridgeError(RuntimeError):
    """Base structured error raised by the Antigravity bridge subsystem."""

    def __init__(self, error_code: str, message: str) -> None:
        self.error_code = error_code
        self.message = message
        super().__init__(f"[{error_code}] {message}")


class BridgeUnavailableError(BridgeError):
    """Raised when the Antigravity CLI binary is missing or not executable."""

    def __init__(self, message: str) -> None:
        super().__init__("BRIDGE_UNAVAILABLE", message)


class BridgeBusyError(BridgeError):
    """Raised when single-flight lock contention times out."""

    def __init__(self, message: str) -> None:
        super().__init__("BRIDGE_BUSY", message)


class BridgeMemoryBudgetError(BridgeError):
    """Raised when free RAM headroom under `WATCHDOG_HARD_MB` is insufficient."""

    def __init__(self, message: str) -> None:
        super().__init__("BRIDGE_MEMORY_BUDGET_EXCEEDED", message)


class BridgeSafetyError(BridgeError):
    """Raised on workspace jail escape, forbidden flags, or denied RED approval."""

    def __init__(self, message: str) -> None:
        super().__init__("BRIDGE_SAFETY_VIOLATION", message)


class BridgeTimeoutError(BridgeError):
    """Raised when the Antigravity subprocess exceeds its bounded timeout."""

    def __init__(self, message: str) -> None:
        super().__init__("BRIDGE_TIMEOUT", message)


class BridgeAuthError(BridgeError):
    """Raised fail-closed when explicit GEMINI_API_KEY auth is missing for `agy`."""

    def __init__(self, message: str) -> None:
        super().__init__("BRIDGE_AUTH_REQUIRED", message)


class BatchSoftDenialError(BridgeError):
    """Raised when headless batch execution hits a soft-denial on stdout or stderr."""

    def __init__(self, message: str, *, soft_denials: tuple[str, ...] = ()) -> None:
        self.soft_denials = soft_denials
        super().__init__("BATCH_SOFT_DENIAL", message)


class BatchMaxRetriesError(BridgeError):
    """Raised when a batch target exhausts the 3-attempt `--conversation` retry cap."""

    def __init__(self, message: str) -> None:
        super().__init__("BATCH_MAX_RETRIES_EXCEEDED", message)


class SdkRssGateError(BridgeError):
    """Raised when AgySdkBackend breaches the 1024 MiB RSS or idle-delta gate."""

    def __init__(self, message: str) -> None:
        super().__init__("SDK_RSS_GATE_FAILED", message)


@dataclass(frozen=True, slots=True)
class BridgeEvent:
    """Single parsed stream-json event emitted by the Antigravity CLI."""

    event_type: str
    payload: dict[str, Any] = field(default_factory=dict)
    raw: str = ""


@dataclass(frozen=True, slots=True)
class TokenUsage:
    """Token accounting telemetry extracted from Antigravity headless output."""

    input_tokens: int = 0
    output_tokens: int = 0
    thinking_tokens: int = 0
    cache_read_tokens: int = 0


@dataclass(frozen=True, slots=True)
class DelegationRequest:
    """Typed request envelope for dispatching an Antigravity headless task."""

    prompt: str
    workspace_root: Path
    mode: DelegationMode = DelegationMode.PLAN
    target_paths: tuple[Path, ...] = ()
    timeout_s: float = 120.0
    session_id: str = "default"
    critical: bool = False
    extra_args: tuple[str, ...] = ()
    verify: bool = True
    goal: str = ""
    output_format: Literal["stream-json", "json"] = "stream-json"
    json_schema_path: Path | None = None
    conversation_id: str | None = None


@dataclass(frozen=True, slots=True)
class DelegationResult:
    """Structured result returned by `AntigravityBridge.delegate()`."""

    ok: bool
    exit_code: int
    mode: DelegationMode
    safety_tier: SafetyTier
    summary: str
    events: tuple[dict[str, Any], ...] = ()
    pre_git_status: str = ""
    post_git_diff_stat: str = ""
    latency_ms: float = 0.0
    error_code: str | None = None
    stdout_excerpt: str = ""
    stderr_excerpt: str = ""
    soft_denials: tuple[str, ...] = ()
    conversation_id: str | None = None
    token_usage: TokenUsage | None = None
    isolated_dirty_paths: tuple[str, ...] = ()
    verification: VerificationResult | None = None


@dataclass(frozen=True, slots=True)
class BatchTarget:
    """Validated target entry inside a headless batch manifest."""

    id: str
    prompt_template: str
    target_paths: tuple[str, ...]
    verify_cmd: tuple[str, ...]
    json_schema_path: str
    mode: DelegationMode


@dataclass(frozen=True, slots=True)
class BatchManifest:
    """Validated headless batch manifest contract."""

    batch_id: str
    targets: tuple[BatchTarget, ...]
    base_ref: str = "HEAD"
    max_targets: int | None = None


@dataclass(frozen=True, slots=True)
class BatchTargetOutcome:
    """Structured per-target outcome emitted by `BatchRunner`."""

    target_id: str
    ok: bool
    attempts_used: int
    exit_code: int
    conversation_id: str | None = None
    error_code: str | None = None
    soft_denials: tuple[str, ...] = ()
    stderr_tail: str = ""
    discrepancies: tuple[str, ...] = ()
    landed_commit: str | None = None
    diff_stat: str = ""
    summary: str = ""
    worktree_path: str = ""


@dataclass(frozen=True, slots=True)
class BatchRunReport:
    """Aggregate report returned by `BatchRunner.run()`."""

    batch_id: str
    batch_branch: str
    dry_run: bool
    total_targets: int
    attempted_targets: int
    succeeded: int
    failed: int
    halted_early: bool = False
    halt_reason: str | None = None
    failures_log_path: str | None = None
    outcomes: tuple[BatchTargetOutcome, ...] = ()
