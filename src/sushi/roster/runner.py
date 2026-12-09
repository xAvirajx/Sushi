"""Single-harness in-process `RosterRunner` (`0 MB` extra daemons, `max_steps <= 10`)."""

from __future__ import annotations

import secrets
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from sushi.body.path_jail import is_protected_relative_path
from sushi.body.safety import ExecutionRequest, ExecutionResult, SafetyGate
from sushi.bridge.models import BridgeSafetyError
from sushi.bridge.safety_guard import validate_workspace_paths
from sushi.core.config import SushiConfig
from sushi.core.memory import MemoryStore
from sushi.core.router import ChatMessage, LLMRouter, TaskProfile
from sushi.roster.locks import DirectoryWriteLockManager
from sushi.roster.profiles import (
    ROSTER_PROFILES,
    RosterIsolationViolationError,
    RosterProfile,
    RosterStepLimitExceededError,
    RosterToolForbiddenError,
    RosterWriteForbiddenError,
)
from sushi.verification.evidence import wrap_untrusted_block

MAX_ROSTER_STEPS = 10


class RosterTask(BaseModel):
    """Bounded single-harness dispatch request targeting one immutable `RosterProfile`."""

    profile_name: str
    goal: str = Field(min_length=1, max_length=4000)
    workspace_root: Path
    requested_tools: tuple[str, ...] = ()
    write_targets: tuple[Path, ...] = ()
    max_steps: int = Field(default=4, ge=1)
    session_id: str = "default"
    prior_history: tuple[ChatMessage, ...] = ()
    evidence_text: str = ""
    generator_provider: str = ""
    generator_model: str = ""


class RosterRunResult(BaseModel):
    """Structured outcome returned by `RosterRunner.run_task()`."""

    ok: bool
    profile_name: str
    model_tier: TaskProfile
    provider: str
    model: str
    output: str
    locked_paths: tuple[str, ...] = ()


def _is_under_allowed_write_root(rel_posix: str, allowed_roots: Sequence[str]) -> bool:
    norm = rel_posix.strip("/").lower()
    if not norm or norm == ".":
        return False
    for root in allowed_roots:
        r = root.strip("/").lower()
        if norm == r or norm.startswith(f"{r}/"):
            return True
    return False


class RosterRunner:
    """Executes specialist teammate profiles in-process over existing Sushi primitives."""

    def __init__(
        self,
        *,
        config: SushiConfig,
        memory: MemoryStore,
        safety_gate: SafetyGate,
        router: LLMRouter | None = None,
        lock_manager: DirectoryWriteLockManager | None = None,
    ) -> None:
        self._config = config
        self._memory = memory
        self._safety_gate = safety_gate
        self._router = router or LLMRouter(config)
        self._lock_manager = lock_manager
        self._lock_managers: dict[Path, DirectoryWriteLockManager] = {}

    def _get_lock_manager(self, workspace_root: Path) -> DirectoryWriteLockManager:
        if self._lock_manager is not None:
            return self._lock_manager
        resolved_root, _ = validate_workspace_paths(workspace_root, ())
        cached = self._lock_managers.get(resolved_root)
        if cached is None:
            cached = DirectoryWriteLockManager(workspace_root=resolved_root)
            self._lock_managers[resolved_root] = cached
        return cached

    def get_profile(self, name: str) -> RosterProfile:
        """Look up an immutable `RosterProfile` or raise `RosterToolForbiddenError`."""
        key = name.strip().lower()
        if key not in ROSTER_PROFILES:
            raise RosterToolForbiddenError(f"Unknown roster profile '{name}'.")
        return ROSTER_PROFILES[key]

    def _validate_write_targets(
        self,
        profile: RosterProfile,
        workspace_root: Path,
        write_targets: Sequence[Path],
    ) -> None:
        if not write_targets:
            return
        if profile.read_only:
            raise RosterWriteForbiddenError(
                f"Profile '{profile.name}' is read_only=True and cannot declare write_targets."
            )
        try:
            root, resolved = validate_workspace_paths(workspace_root, write_targets)
        except BridgeSafetyError as exc:
            raise RosterWriteForbiddenError(str(exc)) from exc

        for abs_path in resolved:
            rel_posix = abs_path.relative_to(root).as_posix()
            if is_protected_relative_path(rel_posix):
                raise RosterWriteForbiddenError(
                    f"Profile '{profile.name}' cannot write to protected path '{rel_posix}'."
                )
            if not _is_under_allowed_write_root(rel_posix, profile.write_paths):
                raise RosterWriteForbiddenError(
                    f"Path '{rel_posix}' is outside write_paths {profile.write_paths} "
                    f"for profile '{profile.name}'."
                )

    async def run_task(self, task: RosterTask) -> RosterRunResult:
        """Validate profile policy, acquire directory write locks, and run bounded LLM turn."""
        profile = self.get_profile(task.profile_name)
        if task.max_steps > MAX_ROSTER_STEPS:
            raise RosterStepLimitExceededError(
                f"Requested max_steps={task.max_steps} exceeds flat bound {MAX_ROSTER_STEPS}."
            )

        allowed_set = set(profile.allowed_tools)
        for tool in task.requested_tools:
            if tool not in allowed_set:
                raise RosterToolForbiddenError(
                    f"Tool '{tool}' is forbidden for profile '{profile.name}'."
                )

        self._validate_write_targets(profile, task.workspace_root, task.write_targets)

        if profile.clean_context and task.prior_history:
            raise RosterIsolationViolationError(
                f"Profile '{profile.name}' requires clean_context=True; "
                "prior coder/architect conversation history is forbidden."
            )

        messages: list[ChatMessage] = [
            ChatMessage(
                role="system",
                content=(
                    f"Sushi Teammate Role: {profile.name} "
                    f"(read_only={profile.read_only}, max_steps={task.max_steps}).\n"
                    f"Allowed tools: {', '.join(profile.allowed_tools)}."
                ),
            )
        ]
        if not profile.clean_context and task.prior_history:
            messages.extend(task.prior_history[-6:])

        user_content = f"Goal: {task.goal}"
        if task.evidence_text.strip():
            nonce = secrets.token_hex(8)
            fenced = wrap_untrusted_block("untrusted_evidence", task.evidence_text, nonce=nonce)
            user_content = f"{user_content}\n\n{fenced}"
        messages.append(ChatMessage(role="user", content=user_content))

        exclude_providers: set[str] | None = None
        exclude_models: set[str] | None = None
        gen_prov = task.generator_provider.strip().lower()
        gen_model = task.generator_model.strip().lower()
        complete_kwargs: dict[str, Any] = {}
        if profile.model_tier == TaskProfile.CRITIC:
            exclude_providers = {"gemini"}
            if gen_prov and gen_prov not in {"antigravity", "none", "unknown"}:
                exclude_providers.add(gen_prov)
            if gen_model:
                exclude_models = {gen_model}
                complete_kwargs["exclude_models"] = exclude_models
            complete_kwargs["temperature"] = 0.0

        lock_mgr = self._get_lock_manager(task.workspace_root)
        async with lock_mgr.acquire(task.write_targets) as locked_paths:
            resp = await self._router.complete(
                messages,
                profile=profile.model_tier,
                max_tokens=profile.max_tokens,
                exclude_providers=exclude_providers,
                **complete_kwargs,
            )

        if profile.model_tier == TaskProfile.CRITIC:
            resp_prov = resp.provider.strip().lower()
            resp_model = resp.model.strip().lower()
            same_provider = (
                bool(gen_prov)
                and gen_prov not in {"antigravity", "none", "unknown"}
                and resp_prov == gen_prov
            )
            if same_provider or (gen_model and resp_model == gen_model):
                raise RosterIsolationViolationError(
                    f"Reviewer response model '{resp.provider}:{resp.model}' violates "
                    "cross-model independence against generator."
                )

        self._memory.log_audit(
            "roster_run",
            profile.name,
            {
                "session_id": task.session_id,
                "model_tier": profile.model_tier.value,
                "provider": resp.provider,
                "model": resp.model,
                "locked_paths": list(locked_paths),
            },
        )
        return RosterRunResult(
            ok=True,
            profile_name=profile.name,
            model_tier=profile.model_tier,
            provider=resp.provider,
            model=resp.model,
            output=resp.text,
            locked_paths=locked_paths,
        )

    async def execute_ops_tool(
        self,
        *,
        tool_name: str,
        tier_level: int,
        args: dict[str, Any],
        executor: Callable[[], Awaitable[Any] | Any],
        session_id: str = "ops",
    ) -> ExecutionResult:
        """Route an `ops` side-effecting tool strictly through `SafetyGate`."""
        req = ExecutionRequest(
            tool_name=tool_name,
            tier_level=tier_level,
            args=args,
            session_id=session_id,
            source="roster_ops",
        )
        return await self._safety_gate.gate_and_execute(req, executor)
