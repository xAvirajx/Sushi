"""Immutable 5-profile Teammate Roster registry and typed policy errors."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from sushi.core.router import TaskProfile


class RosterError(RuntimeError):
    """Base structured error raised by the single-harness Teammate Roster."""

    def __init__(self, error_code: str, message: str) -> None:
        self.error_code = error_code
        self.message = message
        super().__init__(f"[{error_code}] {message}")


class RosterToolForbiddenError(RosterError):
    """Raised when a profile attempts to invoke a tool outside its allowlist."""

    def __init__(self, message: str) -> None:
        super().__init__("ROSTER_TOOL_FORBIDDEN", message)


class RosterWriteForbiddenError(RosterError):
    """Raised when a read-only profile writes or a writer escapes its `write_paths`."""

    def __init__(self, message: str) -> None:
        super().__init__("ROSTER_WRITE_FORBIDDEN", message)


class RosterWriteLockTimeoutError(RosterError):
    """Raised when concurrent directory write locks contend past timeout."""

    def __init__(self, message: str) -> None:
        super().__init__("ROSTER_WRITE_LOCK_TIMEOUT", message)


class RosterStepLimitExceededError(RosterError):
    """Raised when a roster run exceeds the flat non-recursive `max_steps <= 10` bound."""

    def __init__(self, message: str) -> None:
        super().__init__("ROSTER_STEP_LIMIT_EXCEEDED", message)


class RosterIsolationViolationError(RosterError):
    """Raised when `reviewer` receives prior `coder`/`architect` conversation history."""

    def __init__(self, message: str) -> None:
        super().__init__("ROSTER_ISOLATION_VIOLATION", message)


class RosterProfile(BaseModel):
    """Immutable specialist profile executed inside Sushi's single minimal harness."""

    model_config = ConfigDict(frozen=True)

    name: Literal["researcher", "architect", "coder", "reviewer", "ops"]
    allowed_tools: tuple[str, ...]
    model_tier: TaskProfile
    write_paths: tuple[str, ...] = ()
    read_only: bool
    max_tokens: int = Field(default=8192, ge=1, le=32_768)
    clean_context: bool = False


TeammateProfile = RosterProfile


ROSTER_PROFILES: dict[str, RosterProfile] = {
    "researcher": RosterProfile(
        name="researcher",
        allowed_tools=(
            "read_workspace",
            "search_memory",
            "discover_mcp_tools",
            "browser_read",
            "deep_research",
        ),
        model_tier=TaskProfile.FAST,
        write_paths=(),
        read_only=True,
        max_tokens=8192,
        clean_context=False,
    ),
    "architect": RosterProfile(
        name="architect",
        allowed_tools=(
            "read_workspace",
            "search_memory",
            "emit_spec",
            "emit_adr",
            "emit_plan",
        ),
        model_tier=TaskProfile.REASONING,
        write_paths=(),
        read_only=True,
        max_tokens=16_384,
        clean_context=False,
    ),
    "coder": RosterProfile(
        name="coder",
        allowed_tools=(
            "read_workspace",
            "write_workspace",
            "agy_delegate",
            "verify_cmd",
        ),
        model_tier=TaskProfile.REASONING,
        write_paths=("src", "tests", "scripts", "docs"),
        read_only=False,
        max_tokens=32_768,
        clean_context=False,
    ),
    "reviewer": RosterProfile(
        name="reviewer",
        allowed_tools=(
            "read_workspace",
            "git_diff_read",
            "collect_evidence",
            "visual_qa",
        ),
        model_tier=TaskProfile.CRITIC,
        write_paths=(),
        read_only=True,
        max_tokens=8192,
        clean_context=True,
    ),
    "ops": RosterProfile(
        name="ops",
        allowed_tools=(
            "fast_path",
            "os_primitives",
            "cua_mcp",
            "browser_harness",
            "personal_cron",
            "inbox_draft",
            "whatsapp_draft",
        ),
        model_tier=TaskProfile.FAST,
        write_paths=("data", "workspace"),
        read_only=False,
        max_tokens=8192,
        clean_context=False,
    ),
}
