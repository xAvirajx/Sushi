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
