"""Typed Pydantic/dataclass models, protocols, and errors for Cross-App Orchestra."""

from __future__ import annotations

from enum import StrEnum
from pathlib import Path
from typing import Protocol

from pydantic import BaseModel, Field

from sushi.body.safety import SafetyTier
from sushi.verification.models import VisualCriticVerdict


class OrchestraStage(StrEnum):
    """Persistent Orchestra pipeline states (with ADR-012 & spec aliases)."""

    RESEARCH = "research"
    DEEP_RESEARCH = "research"
    AWAITING_GRILL = "awaiting_grill"
    GRILL_SPEC = "awaiting_grill"
    SCAFFOLD = "scaffold"
    BUILD = "build"
    ANTIGRAVITY_BUILD = "build"
    VISUAL_QA = "visual_qa"
    COMPLETED = "completed"
    COMPLETE = "completed"
    CIRCUIT_OPEN = "circuit_open"
    ESCALATED = "circuit_open"
    FAILED = "failed"


class OrchestraError(RuntimeError):
    """Base structured exception for Cross-App Orchestra failures."""

    def __init__(self, error_code: str, message: str) -> None:
        self.error_code = error_code
        self.message = message
        super().__init__(f"[{error_code}] {message}")


class OrchestraBusyError(OrchestraError):
    """Raised when single-flight Orchestra lock is held by another active run."""

    def __init__(self, message: str = "Another Orchestra run is currently active.") -> None:
        super().__init__("ORCHESTRA_BUSY", message)


class OrchestraResearchError(OrchestraError):
    """Raised when all configured Deep Research backends fail."""

    def __init__(self, message: str) -> None:
        super().__init__("ORCHESTRA_RESEARCH_FAILED", message)


class OrchestraScaffoldError(OrchestraError):
    """Raised on workspace jail escape or denied RED overwrite approval."""

    def __init__(self, message: str) -> None:
        super().__init__("ORCHESTRA_SCAFFOLD_VIOLATION", message)


class OrchestraCircuitOpenError(OrchestraError):
    """Raised when Orchestra exhausts bounded repair attempts."""

    def __init__(self, message: str) -> None:
        super().__init__("ORCHESTRA_CIRCUIT_OPEN", message)


class OrchestraInvalidStateError(OrchestraError):
    """Raised when resuming or transitioning an Orchestra run in an invalid state."""

    def __init__(self, message: str) -> None:
        super().__init__("ORCHESTRA_INVALID_STATE", message)


class OrchestraNotFoundError(OrchestraError):
    """Raised when an Orchestra run ID does not exist in SQLite."""

    def __init__(self, run_id: str) -> None:
        super().__init__("ORCHESTRA_NOT_FOUND", f"Orchestra run '{run_id}' not found.")


class GrillQuestion(BaseModel):
    """Single Frontier Grill question emitted when pausing at AWAITING_GRILL."""

    key: str
    prompt: str
    required: bool = True


class ResearchArtifact(BaseModel):
    """Bounded Deep Research output returned by `ResearchBackendProtocol`."""

    goal: str
    summary: str
    backend: str
    sources: tuple[str, ...] = ()
    interaction_id: str | None = None


class ScaffoldResult(BaseModel):
    """Result of path-jailed 7-file workspace scaffolding."""

    workspace_root: str
    scaffold_paths: tuple[str, ...]
    safety_tier: SafetyTier
    overwrote_existing: bool = False


class OrchestraRequest(BaseModel):
    """Input envelope to start an Orchestra run."""

    goal: str = Field(min_length=1, max_length=4000)
    workspace_root: Path
    session_id: str = "default"
    critical: bool = False
    max_attempts: int = Field(default=3, ge=1, le=3)
    allow_cdp_fallback: bool = False
    overwrite_existing: bool = False


class OrchestraRunState(BaseModel):
    """Serializable persisted snapshot of an Orchestra run."""

    run_id: str
    session_id: str
    goal: str
    workspace_root: str
    stage: OrchestraStage
    status: str
    attempt: int
    max_attempts: int
    research_summary: str = ""
    grill_questions: list[GrillQuestion] = Field(default_factory=list)
    grill_answers: dict[str, str] = Field(default_factory=dict)
    scaffold_paths: list[str] = Field(default_factory=list)
    before_png_path: str | None = None
    after_png_path: str | None = None
    error_code: str | None = None
    created_at: str = ""
    updated_at: str = ""


class ResearchBackendProtocol(Protocol):
    """Protocol for pluggable Deep Research backends (CLI -> Interactions API -> CDP)."""

    async def run_research(
        self,
        goal: str,
        *,
        workspace_root: Path,
        timeout_s: float = 60.0,
        allow_cdp_fallback: bool = False,
    ) -> ResearchArtifact:
        """Execute bounded Deep Research for `goal` and return a `ResearchArtifact`."""
        ...


class VisualQaProtocol(Protocol):
    """Protocol for cross-provider Visual QA over before/after screenshots."""

    async def evaluate_visual_diff(
        self,
        before_path: Path,
        after_path: Path,
        *,
        goal: str,
        generator_provider: str = "gemini",
        generator_model: str = "",
        dom_excerpt: str = "",
    ) -> VisualCriticVerdict:
        """Evaluate `before_path` vs `after_path` under strict cross-provider independence."""
        ...
