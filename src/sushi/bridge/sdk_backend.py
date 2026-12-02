"""Opt-in Antigravity Python SDK backend (`google-antigravity>=0.1.24`) with pre-tool jail."""

from __future__ import annotations

import asyncio
import contextlib
import importlib
import importlib.util
import json
import logging
import os
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from sushi.body.safety import ExecutionRequest, SafetyGate, SafetyTier
from sushi.body.watchdog import process_tree_rss_mb
from sushi.bridge.antigravity import (
    _TIER_RANK,
    BackendExecutionResult,
    _extract_token_usage,
    _validate_conversation_id,
)
from sushi.bridge.models import (
    BridgeAuthError,
    BridgeMemoryBudgetError,
    BridgeSafetyError,
    BridgeTimeoutError,
    BridgeUnavailableError,
    DelegationMode,
    DelegationRequest,
)
from sushi.bridge.safety_guard import (
    is_protected_path,
    validate_delegation_flags,
    validate_workspace_paths,
)
from sushi.core.config import SushiConfig, validate_model_allowed
from sushi.core.redaction import redact_secrets, redact_value
from sushi.verification import truncate_excerpt

logger = logging.getLogger(__name__)

_READ_ONLY_TOOL_NAMES = frozenset(
    {
        "view_file",
        "read_file",
        "list_dir",
        "find_by_name",
        "grep_search",
        "view_file_outline",
        "view_code_item",
    }
)
_MUTATING_TOOL_NAMES = frozenset(
    {
        "create_file",
        "edit_file",
        "write_to_file",
        "replace_file_content",
        "multi_replace_file_content",
        "delete_file",
        "move_file",
        "copy_file",
    }
)
_REVERSIBLE_EDIT_TOOL_NAMES = frozenset(
    {
        "create_file",
        "edit_file",
        "write_to_file",
        "replace_file_content",
        "multi_replace_file_content",
    }
)
_SHELL_TOOL_NAMES = frozenset(
    {
        "run_command",
        "execute_command",
        "bash",
        "powershell",
        "cmd",
        "shell",
    }
)
_PATH_ARG_KEYS = (
    "AbsolutePath",
    "TargetFile",
    "DirectoryPath",
    "SearchPath",
    "path",
    "file_path",
    "target_path",
    "destination",
    "source",
    "cwd",
)
_PATH_LIST_ARG_KEYS = ("paths", "target_paths")


def _default_sdk_loader() -> Any:
    """Lazily import `google.antigravity` only when the optional `agy-sdk` extra is active."""
    try:
        return importlib.import_module("google.antigravity")
    except ImportError as exc:
        raise BridgeUnavailableError(
            "Optional dependency 'google-antigravity>=0.1.24' is not installed. "
            "Install with `uv sync --extra agy-sdk` or keep SUSHI_AGY_BACKEND=cli."
        ) from exc


def _extract_tool_paths(args: Mapping[str, Any], canonical_path: str | None) -> list[Path]:
    paths: list[Path] = []
    if canonical_path and canonical_path.strip():
        paths.append(Path(canonical_path.strip()))
    for key in _PATH_ARG_KEYS:
        raw = args.get(key)
        if isinstance(raw, str) and raw.strip():
            paths.append(Path(raw.strip()))
    for key in _PATH_LIST_ARG_KEYS:
        raw_list = args.get(key)
        if isinstance(raw_list, (list, tuple)):
            for item in raw_list:
                if isinstance(item, str) and item.strip():
                    paths.append(Path(item.strip()))
    return paths


class AgySdkBackend:
    """Opt-in `AntigravityBackend` wrapping `google-antigravity` with canonical Sushi safety."""

    def __init__(
        self,
        config: SushiConfig,
        *,
        safety_gate: SafetyGate | None = None,
        sdk_loader: Callable[[], Any] | None = None,
        rss_fn: Callable[[int], float] | None = None,
    ) -> None:
        if sdk_loader is None and importlib.util.find_spec("google.antigravity") is None:
            raise BridgeUnavailableError(
                "Optional dependency 'google-antigravity>=0.1.24' is not installed. "
                "Install with `uv sync --extra agy-sdk` or keep SUSHI_AGY_BACKEND=cli."
            )
        self._config = config
        self._safety_gate = safety_gate
        self._sdk_loader = sdk_loader or _default_sdk_loader
        self._rss_fn = rss_fn or process_tree_rss_mb
        self._exec_lock = asyncio.Lock()
        self._active_agents: set[Any] = set()

    def _validate_auth_and_key(self) -> str:
        auth_mode = self._config.agy_auth_mode.strip().lower()
        if auth_mode not in {"api_key", "consumer_override"}:
            raise BridgeAuthError(
                f"Invalid SUSHI_AGY_AUTH_MODE='{self._config.agy_auth_mode}'. "
                "Expected 'api_key' or 'consumer_override'."
            )
        api_key = self._config.gemini_api_key.strip()
        if auth_mode == "api_key" and not api_key:
            raise BridgeAuthError(
                "GEMINI_API_KEY is required when SUSHI_AGY_AUTH_MODE=api_key "
                "(consumer-plan wrapping is disabled)."
            )
        return api_key

    def _check_rss_headroom(self) -> None:
        current_rss = float(self._rss_fn(os.getpid()))
        free_mb = float(self._config.max_ram_mb) - current_rss
        required_mb = float(self._config.agy_min_free_mb)
        if free_mb < required_mb:
            raise BridgeMemoryBudgetError(
                f"Insufficient RAM headroom for AgySdkBackend: "
                f"rss={current_rss:.1f} MB, cap={self._config.max_ram_mb} MB, "
                f"free={free_mb:.1f} MB < required {required_mb:.1f} MB."
            )

    def _evaluate_tool_call(
        self,
        *,
        tool_name: str,
        args: Mapping[str, Any],
        canonical_path: str | None,
        resolved_root: Path,
        request: DelegationRequest,
        safety_tier: SafetyTier,
    ) -> tuple[bool, str]:
        normalized_tool = tool_name.strip().lower()

        if normalized_tool in _SHELL_TOOL_NAMES and safety_tier != SafetyTier.RED:
            return (
                False,
                f"Tool '{tool_name}' blocked: shell execution requires RED approval.",
            )

        if request.mode is DelegationMode.PLAN and (
            normalized_tool in _MUTATING_TOOL_NAMES or normalized_tool in _SHELL_TOOL_NAMES
        ):
            return (
                False,
                f"Tool '{tool_name}' blocked in plan mode.",
            )

        candidate_paths = _extract_tool_paths(args, canonical_path)
        rel_paths: list[str] = []
        any_protected = False
        if candidate_paths:
            try:
                _, resolved_targets = validate_workspace_paths(resolved_root, candidate_paths)
            except BridgeSafetyError as exc:
                return (False, str(exc))
            for resolved_target in resolved_targets:
                rel = resolved_target.relative_to(resolved_root)
                rel_posix = rel.as_posix()
                rel_paths.append(rel_posix)
                if is_protected_path(rel):
                    any_protected = True
                    if safety_tier != SafetyTier.RED:
                        return (
                            False,
                            f"Protected path '{rel_posix}' requires RED approval.",
                        )

        if self._safety_gate is not None:
            if normalized_tool in _READ_ONLY_TOOL_NAMES:
                gate_tool = "antigravity_plan"
                gate_args: dict[str, Any] = {
                    "target_paths": rel_paths,
                    "protected_path": any_protected,
                }
            elif normalized_tool in _REVERSIBLE_EDIT_TOOL_NAMES:
                gate_tool = "antigravity_accept_edits"
                gate_args = {
                    "target_paths": rel_paths,
                    "protected_path": any_protected,
                    "dirty_git": False,
                }
            else:
                gate_tool = normalized_tool
                gate_args = {"target_paths": rel_paths}
            gate_req = ExecutionRequest(
                tool_name=gate_tool,
                tier_level=0,
                args=gate_args,
                session_id=request.session_id,
                source="antigravity_sdk",
                summary=f"SDK tool {tool_name}",
            )
            classified = self._safety_gate.classify(gate_req)
            if _TIER_RANK[classified] > _TIER_RANK[safety_tier]:
                return (
                    False,
                    f"Tool '{tool_name}' tier {classified.value} exceeds {safety_tier.value}.",
                )

        return (True, "")

    @staticmethod
    async def _close_agent(agent: Any) -> None:
        aclose_fn = getattr(agent, "aclose", None)
        if callable(aclose_fn):
            res = aclose_fn()
            if asyncio.iscoroutine(res):
                await res
            return
        close_fn = getattr(agent, "close", None)
        if callable(close_fn):
            res = close_fn()
            if asyncio.iscoroutine(res):
                await res

    async def aclose(self) -> None:
        """Close any active SDK agent sessions cleanly during bridge shutdown."""
        for agent in list(self._active_agents):
            with contextlib.suppress(Exception):
                await self._close_agent(agent)
            self._active_agents.discard(agent)

    async def execute(
        self,
        request: DelegationRequest,
        *,
        resolved_root: Path,
        timeout_s: float,
        safety_tier: SafetyTier = SafetyTier.GREEN,
    ) -> BackendExecutionResult:
        """Execute a validated delegation request via the optional `google-antigravity` SDK."""
        if "\x00" in request.prompt:
            raise BridgeSafetyError("Delegation prompt contains disallowed NUL byte.")
        if request.output_format not in {"stream-json", "json"}:
            raise BridgeSafetyError(
                f"Unsupported Antigravity output_format '{request.output_format}'."
            )
        conv_id = _validate_conversation_id(request.conversation_id)
        validate_delegation_flags(request.extra_args)

        response_schema: dict[str, Any] | None = None
        if request.json_schema_path is not None:
            _, schema_targets = validate_workspace_paths(
                resolved_root, (request.json_schema_path,)
            )
            try:
                loaded_schema = json.loads(schema_targets[0].read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                raise BridgeSafetyError(f"Invalid json_schema_path: {exc}") from exc
            if not isinstance(loaded_schema, dict):
                raise BridgeSafetyError("json_schema_path must contain a JSON object.")
            response_schema = loaded_schema

        pinned_model = (self._config.agy_model or self._config.primary_model).strip()
        validate_model_allowed(pinned_model)
        api_key = self._validate_auth_and_key()

        sdk = self._sdk_loader()
        types_mod = getattr(sdk, "types", None)
        if types_mod is None:
            types_mod = importlib.import_module("google.antigravity.types")
        hooks_mod = getattr(sdk, "hooks", None)
        if hooks_mod is None:
            hooks_mod = importlib.import_module("google.antigravity.hooks")
        hooks_ns = getattr(hooks_mod, "hooks", hooks_mod)

        agent_cls = sdk.Agent
        config_cls = sdk.LocalAgentConfig

        save_dir = (self._config.data_dir / "agy_sdk_sessions").resolve()
        save_dir.mkdir(parents=True, exist_ok=True)
        effective_timeout = max(0.01, float(timeout_s))

        soft_denials: list[str] = []

        async def _pre_tool_decide(data: Any) -> Any:
            tool_name = str(getattr(data, "name", "") or "unknown")
            raw_args = getattr(data, "args", None)
            args: Mapping[str, Any] = raw_args if isinstance(raw_args, Mapping) else {}
            canonical_path = getattr(data, "canonical_path", None)
            allowed, reason = self._evaluate_tool_call(
                tool_name=tool_name,
                args=args,
                canonical_path=canonical_path if isinstance(canonical_path, str) else None,
                resolved_root=resolved_root,
                request=request,
                safety_tier=safety_tier,
            )
            if not allowed:
                cleaned = truncate_excerpt(reason, 300)
                if cleaned and cleaned not in soft_denials and len(soft_denials) < 8:
                    soft_denials.append(cleaned)
                return types_mod.HookResult(allow=False, message=cleaned)
            return types_mod.HookResult(allow=True)

        registered_hook = hooks_ns.pre_tool_call_decide(_pre_tool_decide)

        cfg_kwargs: dict[str, Any] = {
            "model": pinned_model,
            "workspaces": [str(resolved_root)],
            "save_dir": str(save_dir),
            "hooks": [registered_hook],
        }
        if api_key:
            cfg_kwargs["api_key"] = api_key
        if conv_id is not None:
            cfg_kwargs["conversation_id"] = conv_id
        if response_schema is not None:
            cfg_kwargs["response_schema"] = response_schema

        agent_cfg = config_cls(**cfg_kwargs)

        async with self._exec_lock:
            self._check_rss_headroom()
            agent = agent_cls(agent_cfg)
            self._active_agents.add(agent)
            entered = False
            try:
                if hasattr(agent, "__aenter__"):
                    agent = await agent.__aenter__()
                    entered = True
                response = await asyncio.wait_for(
                    agent.chat(request.prompt),
                    timeout=effective_timeout,
                )
                text_attr = getattr(response, "text", None)
                if callable(text_attr):
                    raw_summary = await text_attr()
                elif isinstance(text_attr, str):
                    raw_summary = text_attr
                else:
                    raw_summary = str(response)

                out_conv_id = getattr(agent, "conversation_id", None)
                if not isinstance(out_conv_id, str) or not out_conv_id.strip():
                    out_conv_id = conv_id
                else:
                    out_conv_id = out_conv_id.strip()

                raw_usage = getattr(response, "usage", None)
                token_usage = (
                    _extract_token_usage({"usage": raw_usage})
                    if isinstance(raw_usage, dict)
                    else None
                )
            except TimeoutError as exc:
                raise BridgeTimeoutError(
                    f"Antigravity SDK timed out after {effective_timeout:.2f}s."
                ) from exc
            finally:
                try:
                    if entered and hasattr(agent, "__aexit__"):
                        await asyncio.shield(agent.__aexit__(None, None, None))
                    else:
                        await asyncio.shield(self._close_agent(agent))
                finally:
                    self._active_agents.discard(agent)

        summary = redact_secrets(str(raw_summary), extra_secrets=(api_key,), config=self._config)
        redacted_denials = tuple(
            redact_secrets(d, extra_secrets=(api_key,), config=self._config)
            for d in soft_denials
        )
        ok = not bool(redacted_denials)
        error_code = "BRIDGE_SOFT_DENIAL" if redacted_denials else None
        event_payload = redact_value(
            {"type": "result", "backend": "sdk", "summary": summary},
            extra_secrets=(api_key,),
            config=self._config,
        )
        return BackendExecutionResult(
            ok=ok,
            exit_code=0 if ok else 1,
            summary=summary,
            events=(event_payload,) if isinstance(event_payload, dict) else (),
            stdout_excerpt=truncate_excerpt(summary, 4000),
            stderr_excerpt="",
            error_code=error_code,
            soft_denials=redacted_denials,
            conversation_id=out_conv_id,
            token_usage=token_usage,
        )
