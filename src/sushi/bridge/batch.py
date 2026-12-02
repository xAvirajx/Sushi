"""Bounded headless Antigravity batch runner with worktree isolation & 3-strike rollback."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from sushi.body.path_jail import (
    PathJailViolation,
    is_symlink_or_junction,
    normalize_win_segment,
    validate_workspace_segment,
)
from sushi.body.safety import ExecutionRequest, SafetyGate, SafetyTier
from sushi.body.watchdog import kill_proc_tree
from sushi.bridge.antigravity import (
    _MAX_CLI_PROMPT_CHARS,
    MAX_PROCESS_OUTPUT_BYTES,
    AgyCliBackend,
    AntigravityBackend,
    BackendExecutionResult,
    StreamOverflowError,
    read_process_streams_bounded,
)
from sushi.bridge.models import (
    BatchManifest,
    BatchMaxRetriesError,
    BatchRunReport,
    BatchSoftDenialError,
    BatchTarget,
    BatchTargetOutcome,
    BridgeAuthError,
    BridgeError,
    BridgeMemoryBudgetError,
    BridgeSafetyError,
    BridgeTimeoutError,
    BridgeUnavailableError,
    DelegationMode,
    DelegationRequest,
)
from sushi.bridge.safety_guard import (
    GitCommandRunner,
    classify_delegation_tier,
    inspect_git_state,
    is_protected_path,
    validate_workspace_paths,
)
from sushi.core.config import SushiConfig, validate_model_allowed
from sushi.core.redaction import redact_secrets, redact_value, scrub_child_env
from sushi.verification.checks import _validate_schema
from sushi.verification.evidence import truncate_excerpt

logger = logging.getLogger(__name__)

_IS_WIN = sys.platform == "win32"
_CREATE_NO_WINDOW = 0x08000000 if _IS_WIN else 0
_MAX_BATCH_ATTEMPTS = 3
_MAX_CONSECUTIVE_INFRA_FAILURES = 3
_DEFAULT_SCHEMA_PATH = (
    Path(__file__).resolve().parents[3] / "prompts" / "batch_manifest.schema.json"
)
_SLUG_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_VERIFY_SCRIPT_RE = re.compile(r"^scripts/verify_[A-Za-z0-9_.-]+\.py$")
_BATCH_PROTECTED_SEGMENTS = frozenset({".agents", ".claude"})
_SHELL_OPERATOR_TOKENS = frozenset({"&&", "||", ";", "|", ">", ">>", "<", "<<"})
_SHELL_OPERATOR_SUBSTRINGS = ("&&", "||", ";", "|", ">", "<", "`", "$(", "\n", "\r")
_ALLOWED_VERIFY_PREFIXES: tuple[tuple[str, ...], ...] = (
    ("uv", "run", "pytest"),
    ("uv", "run", "ruff"),
    ("uv", "run", "mypy"),
    ("npx", "vitest", "run"),
)
_INFRA_ERROR_CODES = frozenset(
    {
        "BRIDGE_AUTH_REQUIRED",
        "BRIDGE_UNAVAILABLE",
        "BRIDGE_MEMORY_BUDGET_EXCEEDED",
        "BRIDGE_TIMEOUT",
    }
)

VerifyCommandRunner = Callable[
    [list[str], Path, dict[str, str], float],
    Awaitable[tuple[int, str, str]],
]


def _default_batch_git_runner(cmd: list[str]) -> tuple[int, str, str]:
    try:
        proc = subprocess.run(
            cmd,
            shell=False,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            env=scrub_child_env(os.environ),
            timeout=30.0,
            check=False,
            creationflags=_CREATE_NO_WINDOW,
        )
        return (proc.returncode, proc.stdout or "", proc.stderr or "")
    except (OSError, subprocess.TimeoutExpired) as exc:
        logger.warning("bridge.batch_git_failed cmd=%s err=%s", cmd, exc)
        return (1, "", str(exc))


async def _kill_verify_proc_async(proc: Any) -> None:
    pid = getattr(proc, "pid", None)
    try:
        if isinstance(pid, int) and pid > 0:
            await asyncio.shield(asyncio.to_thread(kill_proc_tree, pid))
    except asyncio.CancelledError:
        if isinstance(pid, int) and pid > 0:
            kill_proc_tree(pid)
        if getattr(proc, "returncode", None) is None:
            with contextlib.suppress(ProcessLookupError, OSError):
                proc.kill()
        raise
    if getattr(proc, "returncode", None) is None:
        with contextlib.suppress(ProcessLookupError, OSError):
            proc.kill()
    with contextlib.suppress(Exception):
        await asyncio.wait_for(proc.wait(), timeout=2.0)
    transport = getattr(proc, "_transport", None)
    if transport is not None and hasattr(transport, "close"):
        with contextlib.suppress(Exception):
            transport.close()
    await asyncio.sleep(0)


async def _default_verify_runner(
    cmd: list[str],
    cwd: Path,
    env: dict[str, str],
    timeout_s: float,
) -> tuple[int, str, str]:
    kwargs: dict[str, Any] = {
        "cwd": str(cwd),
        "stdin": asyncio.subprocess.DEVNULL,
        "stdout": asyncio.subprocess.PIPE,
        "stderr": asyncio.subprocess.PIPE,
        "env": env,
    }
    if _IS_WIN:
        kwargs["creationflags"] = _CREATE_NO_WINDOW

    proc = await asyncio.create_subprocess_exec(*cmd, **kwargs)
    try:
        raw_out, raw_err = await asyncio.wait_for(
            read_process_streams_bounded(proc, max_bytes=MAX_PROCESS_OUTPUT_BYTES),
            timeout=max(1.0, float(timeout_s)),
        )
    except StreamOverflowError as exc:
        await _kill_verify_proc_async(proc)
        raise BridgeMemoryBudgetError(
            "Batch verify_cmd output exceeded 4 MiB RAM safety cap (tree killed)."
        ) from exc
    except (TimeoutError, asyncio.CancelledError):
        await _kill_verify_proc_async(proc)
        raise

    rc = int(proc.returncode if proc.returncode is not None else 1)
    out_str = (raw_out or b"").decode("utf-8", errors="replace")
    err_str = (raw_err or b"").decode("utf-8", errors="replace")
    return (rc, out_str, err_str)


def _validate_slug(value: str, *, label: str) -> str:
    cleaned = value.strip()
    if (
        not cleaned
        or cleaned in {".", ".."}
        or ".." in cleaned
        or cleaned.startswith("-")
        or not _SLUG_RE.fullmatch(cleaned)
    ):
        raise BridgeSafetyError(f"Invalid batch {label} '{value}'.")
    try:
        validate_workspace_segment(cleaned, kind=f"batch {label}")
    except PathJailViolation as exc:
        raise BridgeSafetyError(f"Invalid batch {label} '{value}': {exc}") from exc
    return cleaned


def _validate_base_ref(value: str) -> str:
    cleaned = value.strip()
    if (
        not cleaned
        or "\x00" in cleaned
        or cleaned.startswith("-")
        or ".." in cleaned
        or any(ch.isspace() for ch in cleaned)
    ):
        raise BridgeSafetyError(f"Invalid batch base_ref '{value}'.")
    return cleaned


def _validate_strict_schema(value: Any, schema: dict[str, Any], *, path: str = "$") -> list[str]:
    errors = _validate_schema(value, schema, path=path)
    if isinstance(value, dict):
        if schema.get("additionalProperties") is False:
            allowed_keys = set(schema.get("properties", {}).keys())
            for key in value:
                if key not in allowed_keys:
                    errors.append(f"{path}.{key}: unexpected property")
        props = schema.get("properties")
        if isinstance(props, dict):
            for key, sub_schema in props.items():
                if key in value and isinstance(sub_schema, dict):
                    errors.extend(
                        _validate_strict_schema(value[key], sub_schema, path=f"{path}.{key}")
                    )
        return errors
    if isinstance(value, list):
        min_items = schema.get("minItems")
        if isinstance(min_items, int) and len(value) < min_items:
            errors.append(f"{path}: length {len(value)} < minItems {min_items}")
        items_schema = schema.get("items")
        if isinstance(items_schema, dict):
            for idx, item in enumerate(value):
                errors.extend(_validate_strict_schema(item, items_schema, path=f"{path}[{idx}]"))
        return errors
    if isinstance(value, str):
        max_len = schema.get("maxLength")
        if isinstance(max_len, int) and len(value) > max_len:
            errors.append(f"{path}: length {len(value)} > maxLength {max_len}")
        pattern = schema.get("pattern")
        if isinstance(pattern, str) and not re.fullmatch(pattern, value):
            errors.append(f"{path}: does not match pattern '{pattern}'")
    return errors


def _is_batch_protected_rel(
    rel_path: Path,
    *,
    manifest_rel: Path | None = None,
) -> bool:
    if is_protected_path(rel_path):
        return True
    parts = [normalize_win_segment(p) for p in rel_path.parts if p and p != "."]
    if any(p in _BATCH_PROTECTED_SEGMENTS for p in parts):
        return True
    if manifest_rel is not None:
        rel_posix = rel_path.as_posix().strip("/").lower()
        man_posix = manifest_rel.as_posix().strip("/").lower()
        if rel_posix == man_posix or man_posix.startswith(f"{rel_posix}/"):
            return True
    return False


def _is_within_target_paths(dirty_rel: str, target_paths: Sequence[str]) -> bool:
    d = Path(dirty_rel).as_posix().strip("/").lower()
    if not d:
        return False
    for raw_target in target_paths:
        t = Path(raw_target).as_posix().strip("/").lower()
        if t and (d == t or d.startswith(f"{t}/")):
            return True
    return False


def validate_verify_cmd(verify_cmd: Sequence[str]) -> tuple[str, ...]:
    """Enforce allowlisted test/lint runner prefixes and reject shell metacharacters."""
    if not verify_cmd:
        raise BridgeSafetyError("Batch verify_cmd cannot be empty.")
    cleaned: list[str] = []
    for token in verify_cmd:
        if not isinstance(token, str) or not token.strip() or "\x00" in token:
            raise BridgeSafetyError(f"Invalid verify_cmd token {token!r}.")
        tok = token.strip()
        if tok in _SHELL_OPERATOR_TOKENS or any(op in tok for op in _SHELL_OPERATOR_SUBSTRINGS):
            raise BridgeSafetyError(f"Shell operator disallowed in verify_cmd token '{tok}'.")
        cleaned.append(tok)

    prefix3 = tuple(cleaned[:3])
    if prefix3 in _ALLOWED_VERIFY_PREFIXES:
        return tuple(cleaned)

    if prefix3 == ("uv", "run", "python"):
        if len(cleaned) < 4:
            raise BridgeSafetyError("verify_cmd 'uv run python' requires a verification script.")
        script_norm = cleaned[3].replace("\\", "/")
        if ".." in script_norm or not _VERIFY_SCRIPT_RE.fullmatch(script_norm):
            raise BridgeSafetyError(
                f"verify_cmd Python target '{cleaned[3]}' must match scripts/verify_*.py."
            )
        return tuple(cleaned)

    raise BridgeSafetyError(
        f"Disallowed verify_cmd prefix {list(prefix3)!r}; must use allowlisted pytest/ruff/mypy/"
        "scripts/verify_*/vitest runner."
    )


def _load_manifest_schema(workspace_root: Path) -> dict[str, Any]:
    repo_schema = workspace_root / "prompts" / "batch_manifest.schema.json"
    schema_file = repo_schema if repo_schema.is_file() else _DEFAULT_SCHEMA_PATH
    try:
        parsed = json.loads(schema_file.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise BridgeSafetyError(f"Unable to read batch manifest schema: {exc}") from exc
    if not isinstance(parsed, dict):
        raise BridgeSafetyError("Batch manifest schema must be a JSON object.")
    return parsed


def load_batch_manifest(manifest_path: Path, workspace_root: Path) -> BatchManifest:
    """Load and strictly validate a headless batch manifest against schema and path/cmd rules."""
    root, resolved_list = validate_workspace_paths(workspace_root, (manifest_path,))
    resolved_manifest = resolved_list[0]
    if not resolved_manifest.is_file():
        raise BridgeSafetyError(f"Batch manifest '{manifest_path}' does not exist.")
    manifest_rel = resolved_manifest.relative_to(root)

    try:
        raw_payload = json.loads(resolved_manifest.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise BridgeSafetyError(f"Invalid JSON in batch manifest '{manifest_path}': {exc}") from exc

    schema = _load_manifest_schema(root)
    schema_errors = _validate_strict_schema(raw_payload, schema)
    if schema_errors:
        raise BridgeSafetyError(
            "Batch manifest failed schema validation: " + "; ".join(schema_errors[:5])
        )

    batch_id = _validate_slug(str(raw_payload["batch_id"]), label="batch_id")
    base_ref = _validate_base_ref(str(raw_payload.get("base_ref", "HEAD")))
    raw_max = raw_payload.get("max_targets")
    max_targets = int(raw_max) if raw_max is not None else None

    seen_ids: set[str] = set()
    targets: list[BatchTarget] = []
    prompts_root = (root / "prompts").resolve(strict=False)

    for raw_target in raw_payload["targets"]:
        tid = _validate_slug(str(raw_target["id"]), label="target.id")
        tid_key = tid.lower()
        if tid_key in seen_ids:
            raise BridgeSafetyError(f"Duplicate batch target id '{tid}'.")
        seen_ids.add(tid_key)

        raw_mode = str(raw_target["mode"]).strip().lower()
        if raw_mode == "plan":
            mode = DelegationMode.PLAN
        elif raw_mode == "accept-edits":
            mode = DelegationMode.ACCEPT_EDITS
        else:
            raise BridgeSafetyError(
                f"Forbidden batch target mode '{raw_target['mode']}' (only plan|accept-edits)."
            )

        raw_tpl = str(raw_target["prompt_template"])
        _, tpl_resolved = validate_workspace_paths(root, (raw_tpl,))
        tpl_path = tpl_resolved[0]
        try:
            tpl_path.relative_to(prompts_root)
        except ValueError as exc:
            raise BridgeSafetyError(
                f"prompt_template '{raw_tpl}' must reside under prompts/."
            ) from exc
        if not tpl_path.is_file():
            raise BridgeSafetyError(f"prompt_template '{raw_tpl}' does not exist.")

        raw_schema_path = str(raw_target["json_schema_path"])
        _, schema_resolved = validate_workspace_paths(root, (raw_schema_path,))
        json_schema_file = schema_resolved[0]
        if not json_schema_file.is_file():
            raise BridgeSafetyError(f"json_schema_path '{raw_schema_path}' does not exist.")
        try:
            schema_obj = json.loads(json_schema_file.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise BridgeSafetyError(
                f"json_schema_path '{raw_schema_path}' contains invalid JSON: {exc}"
            ) from exc
        if not isinstance(schema_obj, dict):
            raise BridgeSafetyError(
                f"json_schema_path '{raw_schema_path}' must contain a JSON object."
            )

        raw_paths = [str(p) for p in raw_target["target_paths"]]
        _, resolved_targets = validate_workspace_paths(root, raw_paths)
        for resolved_t in resolved_targets:
            rel_t = resolved_t.relative_to(root)
            if _is_batch_protected_rel(rel_t, manifest_rel=manifest_rel):
                raise BridgeSafetyError(
                    f"Target '{tid}' references protected path '{rel_t.as_posix()}'."
                )

        verify_cmd = validate_verify_cmd([str(x) for x in raw_target["verify_cmd"]])

        targets.append(
            BatchTarget(
                id=tid,
                prompt_template=tpl_path.relative_to(root).as_posix(),
                target_paths=tuple(p.relative_to(root).as_posix() for p in resolved_targets),
                verify_cmd=verify_cmd,
                json_schema_path=json_schema_file.relative_to(root).as_posix(),
                mode=mode,
            )
        )

    return BatchManifest(
        batch_id=batch_id,
        targets=tuple(targets),
        base_ref=base_ref,
        max_targets=max_targets,
    )


def _render_target_prompt(
    worktree_path: Path,
    workspace_root: Path,
    target: BatchTarget,
) -> str:
    wt_tpl = worktree_path / target.prompt_template
    tpl_file = wt_tpl if wt_tpl.is_file() else (workspace_root / target.prompt_template)
    template_text = tpl_file.read_text(encoding="utf-8")
    rendered = (
        template_text.replace("{target_id}", target.id)
        .replace("{target_paths}", ", ".join(target.target_paths))
        .replace("{verify_cmd}", " ".join(target.verify_cmd))
    )
    if target.id not in rendered:
        paths_csv = ", ".join(target.target_paths)
        rendered = f"{rendered.rstrip()}\n\nTarget: {target.id}\nPaths: {paths_csv}"
    return rendered


def _select_output_format(prompt: str) -> Literal["json", "stream-json"]:
    if len(prompt) > _MAX_CLI_PROMPT_CHARS or len(prompt.encode("utf-8")) > _MAX_CLI_PROMPT_CHARS:
        return "stream-json"
    return "json"


def _tail_lines(text: str, *, max_lines: int = 40, max_chars: int = 2000) -> str:
    if not text.strip():
        return ""
    lines = text.splitlines()[-max_lines:]
    return truncate_excerpt("\n".join(lines), max_chars)


class BatchRunner:
    """Bounded headless Antigravity batch orchestrator with isolated worktrees."""

    def __init__(
        self,
        *,
        config: SushiConfig,
        workspace_root: Path,
        backend: AntigravityBackend | None = None,
        safety_gate: SafetyGate | None = None,
        verify_runner: VerifyCommandRunner | None = None,
        git_runner: GitCommandRunner | None = None,
    ) -> None:
        self._config = config
        self._root, _ = validate_workspace_paths(workspace_root)
        self._enforce_batch_config()
        self._backend: AntigravityBackend = backend or AgyCliBackend(config)
        self._safety_gate = safety_gate
        self._verify_runner = verify_runner or _default_verify_runner
        self._git_runner = git_runner or _default_batch_git_runner

    def _enforce_batch_config(self) -> None:
        if self._config.agy_auth_mode.strip().lower() != "api_key":
            raise BridgeAuthError(
                "Headless batch runner requires SUSHI_AGY_AUTH_MODE=api_key "
                "(consumer OAuth fallback is forbidden)."
            )
        if not self._config.gemini_api_key.strip():
            raise BridgeAuthError(
                "GEMINI_API_KEY is required when SUSHI_AGY_AUTH_MODE=api_key for batch execution."
            )
        if not self._config.agy_sandbox:
            raise BridgeSafetyError(
                "Headless batch runner requires --sandbox (SUSHI_AGY_SANDBOX=true)."
            )
        pinned_model = (self._config.agy_model or self._config.primary_model).strip()
        validate_model_allowed(pinned_model)

    def _redact(self, text: str) -> str:
        return redact_secrets(
            text,
            extra_secrets=(self._config.gemini_api_key.strip(),),
            config=self._config,
        )

    def _run_git(self, *args: str, cwd: Path | None = None) -> tuple[int, str, str]:
        target_cwd = cwd or self._root
        return self._git_runner(["git", "-C", str(target_cwd), *args])

    def _ensure_not_red_tier(
        self,
        target: BatchTarget,
        *,
        manifest_rel: Path,
    ) -> SafetyTier:
        req = DelegationRequest(
            prompt=f"Batch target {target.id}",
            workspace_root=self._root,
            mode=target.mode,
            target_paths=tuple(Path(p) for p in target.target_paths),
            timeout_s=self._config.batch_timeout_s,
            json_schema_path=Path(target.json_schema_path),
            verify=False,
        )
        # Validate against clean git state since target executes in a clean isolated worktree
        clean_state = inspect_git_state(self._root, runner=self._git_runner)
        tier = classify_delegation_tier(
            req,
            git_state=type(clean_state)(
                is_git_repo=True,
                porcelain="",
                dirty_paths=(),
            ),
            git_runner=self._git_runner,
        )
        if tier == SafetyTier.RED:
            raise BridgeSafetyError(
                f"Unattended batch execution refuses RED-tier target '{target.id}'."
            )
        for p_str in target.target_paths:
            if _is_batch_protected_rel(Path(p_str), manifest_rel=manifest_rel):
                raise BridgeSafetyError(
                    f"Target '{target.id}' touches protected path '{p_str}'."
                )
        if self._safety_gate is not None:
            exec_req = ExecutionRequest(
                tool_name=f"antigravity_{target.mode.value}",
                tier_level=0,
                args={
                    "workspace_root": str(self._root),
                    "target_paths": list(target.target_paths),
                    "dirty_git": False,
                    "protected_path": False,
                    "mode": target.mode.value,
                    "batch_target_id": target.id,
                },
                source="antigravity_batch",
                summary=f"Batch target {target.id}",
            )
            if self._safety_gate.classify(exec_req) == SafetyTier.RED:
                raise BridgeSafetyError(
                    f"Unattended batch execution refuses RED-tier target '{target.id}' "
                    "classified by SafetyGate."
                )
        return tier

    def _resolve_base_commit(self, base_ref: str) -> str:
        code, out, err = self._run_git("rev-parse", "--verify", f"{base_ref}^{{commit}}")
        if code != 0 or not out.strip():
            raise BridgeSafetyError(
                f"Unable to resolve batch base_ref '{base_ref}': {self._redact(err.strip())}"
            )
        return out.strip()

    def _ensure_batch_branch(self, batch_branch: str, base_sha: str) -> str:
        ref = f"refs/heads/{batch_branch}"
        code, out, _ = self._run_git("rev-parse", "--verify", ref)
        if code == 0 and out.strip():
            raise BridgeSafetyError(
                f"Batch branch '{batch_branch}' already exists at {out.strip()[:12]}; "
                "choose a new batch_id or remove the stale branch."
            )
        b_code, _, b_err = self._run_git("branch", batch_branch, base_sha)
        if b_code != 0:
            raise BridgeSafetyError(
                f"Failed to create batch branch '{batch_branch}': {self._redact(b_err.strip())}"
            )
        return base_sha

    def _is_valid_isolated_worktree(self, worktree_path: Path) -> bool:
        sushi_dir = self._root / ".sushi"
        worktrees_root = sushi_dir / "worktrees"
        for candidate in (sushi_dir, worktrees_root, worktree_path.parent, worktree_path):
            if is_symlink_or_junction(candidate):
                return False
        resolved_root = worktrees_root.resolve(strict=False)
        resolved_wt = worktree_path.resolve(strict=False)
        if not resolved_wt.is_relative_to(resolved_root) or resolved_wt == resolved_root:
            return False
        dot_git = worktree_path / ".git"
        if is_symlink_or_junction(dot_git) or not dot_git.is_file():
            return False
        code, top_out, _ = self._run_git("rev-parse", "--show-toplevel", cwd=worktree_path)
        if code != 0 or not top_out.strip():
            return False
        resolved_top = Path(top_out.strip()).resolve(strict=False)
        if _IS_WIN:
            return os.path.normcase(str(resolved_top)) == os.path.normcase(str(resolved_wt))
        return resolved_top == resolved_wt

    def _create_worktree(self, worktree_path: Path, commit_sha: str) -> None:
        worktree_path.parent.mkdir(parents=True, exist_ok=True)
        if worktree_path.exists():
            self._remove_worktree(worktree_path)
        code, _, err = self._run_git(
            "worktree",
            "add",
            "--detach",
            str(worktree_path),
            commit_sha,
        )
        if code != 0:
            raise BridgeSafetyError(
                f"Failed to create isolated batch worktree '{worktree_path}': "
                f"{self._redact(err.strip())}"
            )

    def _remove_worktree(self, worktree_path: Path) -> None:
        if is_symlink_or_junction(worktree_path):
            with contextlib.suppress(OSError):
                if worktree_path.is_symlink():
                    worktree_path.unlink()
                else:
                    worktree_path.rmdir()
            self._run_git("worktree", "prune")
            return
        if worktree_path.exists() and self._is_valid_isolated_worktree(worktree_path):
            # Reset & clean ONLY after verifying worktree owns its own .git boundary
            self._run_git("reset", "--hard", cwd=worktree_path)
            self._run_git("clean", "-fd", cwd=worktree_path)
            self._run_git("worktree", "remove", "--force", str(worktree_path))
        self._run_git("worktree", "prune")
        if worktree_path.exists() and not is_symlink_or_junction(worktree_path):
            shutil.rmtree(worktree_path, ignore_errors=True)
        parent_dir = worktree_path.parent
        if (
            not is_symlink_or_junction(parent_dir)
            and parent_dir.is_dir()
            and not any(parent_dir.iterdir())
        ):
            with contextlib.suppress(OSError):
                parent_dir.rmdir()

    def _capture_worktree_diff(self, worktree_path: Path) -> str:
        _, diff_out, _ = self._run_git("diff", "--stat", cwd=worktree_path)
        _, status_out, _ = self._run_git("status", "--short", cwd=worktree_path)
        _, patch_out, _ = self._run_git("diff", cwd=worktree_path)
        parts = [p.strip() for p in (diff_out, status_out, patch_out) if p.strip()]
        return truncate_excerpt(self._redact("\n".join(parts)), 3000)

    def _commit_and_land(
        self,
        *,
        worktree_path: Path,
        batch_branch: str,
        parent_sha: str,
        batch_id: str,
        target_id: str,
        target_paths: Sequence[str] = (),
    ) -> str | None:
        if not self._is_valid_isolated_worktree(worktree_path):
            raise BridgeSafetyError(
                f"Refusing to commit from unisolated worktree '{worktree_path}'."
            )
        state = inspect_git_state(worktree_path, runner=self._git_runner)
        if not state.dirty_paths:
            return None
        scoped_paths = (
            [p for p in state.dirty_paths if _is_within_target_paths(p, target_paths)]
            if target_paths
            else list(state.dirty_paths)
        )
        if len(scoped_paths) != len(state.dirty_paths):
            out_of_scope = [p for p in state.dirty_paths if p not in set(scoped_paths)]
            raise BridgeSafetyError(
                "Refusing to stage out-of-scope edits outside target_paths: "
                f"{', '.join(out_of_scope)}"
            )
        add_code, _, add_err = self._run_git(
            "add", "-A", "--", *scoped_paths, cwd=worktree_path
        )
        if add_code != 0:
            raise BridgeSafetyError(
                f"Failed to stage batch changes in '{worktree_path}': "
                f"{self._redact(add_err.strip())}"
            )
        u_code, u_name, _ = self._run_git("config", "user.name", cwd=worktree_path)
        e_code, u_email, _ = self._run_git("config", "user.email", cwd=worktree_path)
        commit_args: list[str] = []
        if u_code != 0 or not u_name.strip() or e_code != 0 or not u_email.strip():
            commit_args.extend(
                ["-c", "user.name=Sushi Batch", "-c", "user.email=sushi-batch@local"]
            )
        commit_args.extend(
            ["commit", "--no-gpg-sign", "-m", f"batch({batch_id}): {target_id}"]
        )
        c_code, _, c_err = self._run_git(*commit_args, cwd=worktree_path)
        if c_code != 0:
            raise BridgeSafetyError(
                f"Failed to commit batch target '{target_id}': {self._redact(c_err.strip())}"
            )
        r_code, sha_out, r_err = self._run_git("rev-parse", "HEAD", cwd=worktree_path)
        if r_code != 0 or not sha_out.strip():
            raise BridgeSafetyError(
                f"Failed to read commit SHA for '{target_id}': {self._redact(r_err.strip())}"
            )
        new_sha = sha_out.strip()
        ref = f"refs/heads/{batch_branch}"
        up_code, _, up_err = self._run_git("update-ref", ref, new_sha, parent_sha)
        if up_code != 0:
            raise BridgeSafetyError(
                f"Failed to land '{target_id}' onto '{batch_branch}': "
                f"{self._redact(up_err.strip())}"
            )
        return new_sha

    def _append_failure_record(
        self,
        failures_path: Path,
        *,
        batch_id: str,
        outcome: BatchTargetOutcome,
    ) -> None:
        failures_path.parent.mkdir(parents=True, exist_ok=True)
        record = redact_value(
            {
                "batch_id": batch_id,
                "target_id": outcome.target_id,
                "conversation_id": outcome.conversation_id,
                "attempt": outcome.attempts_used,
                "exit_code": outcome.exit_code,
                "error_code": outcome.error_code,
                "soft_denials": list(outcome.soft_denials),
                "stderr_tail": outcome.stderr_tail,
                "discrepancies": list(outcome.discrepancies),
                "timestamp": datetime.now(UTC).isoformat(),
            },
            extra_secrets=(self._config.gemini_api_key.strip(),),
            config=self._config,
        )
        with failures_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")

    async def _run_target(
        self,
        *,
        manifest: BatchManifest,
        target: BatchTarget,
        worktree_path: Path,
        manifest_rel: Path,
        batch_branch: str,
        parent_sha: str,
        dry_run: bool,
    ) -> tuple[BatchTargetOutcome, bool]:
        base_prompt = _render_target_prompt(worktree_path, self._root, target)
        conversation_id: str | None = None
        last_exit_code = 1
        last_error_code: str | None = None
        last_soft_denials: tuple[str, ...] = ()
        last_stderr_tail = ""
        last_discrepancies: tuple[str, ...] = ()
        last_summary = ""
        last_diff = ""
        infra_failed = False
        attempts_used_final = _MAX_BATCH_ATTEMPTS

        for attempt in range(1, _MAX_BATCH_ATTEMPTS + 1):
            if attempt == 1:
                prompt = base_prompt
            else:
                feedback_block = (
                    f"[Verification Failure Feedback - Attempt {attempt - 1}]\n"
                    f"Discrepancies: {'; '.join(last_discrepancies)}\n"
                    f"Stderr Tail:\n{last_stderr_tail}"
                )
                prompt = self._redact(
                    feedback_block if conversation_id else f"{base_prompt}\n\n{feedback_block}"
                )

            output_format = _select_output_format(prompt)
            req = DelegationRequest(
                prompt=prompt,
                workspace_root=worktree_path,
                mode=target.mode,
                target_paths=tuple(Path(p) for p in target.target_paths),
                timeout_s=self._config.batch_timeout_s,
                extra_args=("--disable-slash-commands",),
                verify=False,
                goal=f"batch:{manifest.batch_id}:{target.id}",
                output_format=output_format,
                json_schema_path=Path(target.json_schema_path),
                conversation_id=conversation_id,
            )

            try:
                backend_res: BackendExecutionResult = await self._backend.execute(
                    req,
                    resolved_root=worktree_path,
                    timeout_s=self._config.batch_timeout_s,
                )
            except (
                BridgeAuthError,
                BridgeUnavailableError,
                BridgeMemoryBudgetError,
                BridgeTimeoutError,
            ) as exc:
                infra_failed = True
                last_exit_code = 1
                last_error_code = exc.error_code
                last_stderr_tail = self._redact(str(exc))
                last_discrepancies = (last_stderr_tail,)
                return (
                    BatchTargetOutcome(
                        target_id=target.id,
                        ok=False,
                        attempts_used=attempt,
                        exit_code=last_exit_code,
                        conversation_id=conversation_id,
                        error_code=last_error_code,
                        soft_denials=(),
                        stderr_tail=last_stderr_tail,
                        discrepancies=last_discrepancies,
                        worktree_path=str(worktree_path),
                    ),
                    infra_failed,
                )
            except BridgeSafetyError as exc:
                last_exit_code = 1
                last_error_code = exc.error_code
                last_stderr_tail = self._redact(str(exc))
                last_discrepancies = (last_stderr_tail,)
                attempts_used_final = attempt
                break
            except BridgeError as exc:
                last_exit_code = 1
                last_error_code = exc.error_code
                last_stderr_tail = self._redact(str(exc))
                last_discrepancies = (last_stderr_tail,)
                continue

            if backend_res.conversation_id:
                conversation_id = backend_res.conversation_id
            last_exit_code = backend_res.exit_code
            last_summary = self._redact(backend_res.summary)
            last_soft_denials = tuple(self._redact(d) for d in backend_res.soft_denials)
            last_stderr_tail = _tail_lines(self._redact(backend_res.stderr_excerpt))

            if backend_res.soft_denials or backend_res.error_code == "BRIDGE_SOFT_DENIAL":
                soft_err = BatchSoftDenialError(
                    "Soft denial detected during headless batch execution.",
                    soft_denials=last_soft_denials,
                )
                last_error_code = soft_err.error_code
                last_discrepancies = last_soft_denials or (soft_err.message,)
                continue

            if not backend_res.ok or backend_res.exit_code != 0:
                last_error_code = backend_res.error_code or "BRIDGE_EXECUTION_FAILED"
                last_discrepancies = (last_stderr_tail or last_summary or last_error_code,)
                continue

            valid_wt = await asyncio.to_thread(self._is_valid_isolated_worktree, worktree_path)
            if not valid_wt:
                last_exit_code = 1
                last_error_code = "BRIDGE_SAFETY_VIOLATION"
                last_discrepancies = (
                    "Isolated batch worktree metadata (.git) missing or compromised.",
                )
                last_stderr_tail = last_discrepancies[0]
                attempts_used_final = attempt
                break

            post_state = await asyncio.to_thread(
                inspect_git_state, worktree_path, runner=self._git_runner
            )
            protected_hits = [
                p
                for p in post_state.dirty_paths
                if _is_batch_protected_rel(Path(p), manifest_rel=manifest_rel)
            ]
            if protected_hits:
                last_error_code = "BRIDGE_SAFETY_VIOLATION"
                last_discrepancies = (
                    f"Protected path modified inside batch worktree: {', '.join(protected_hits)}",
                )
                last_stderr_tail = last_discrepancies[0]
                attempts_used_final = attempt
                break

            out_of_scope = [
                p
                for p in post_state.dirty_paths
                if not _is_within_target_paths(p, target.target_paths)
            ]
            if out_of_scope:
                last_exit_code = 1
                last_error_code = "BRIDGE_SCOPE_VIOLATION"
                last_discrepancies = (
                    f"Out-of-scope edits outside target_paths: {', '.join(out_of_scope)}",
                )
                last_stderr_tail = last_stderr_tail or last_discrepancies[0]
                continue

            verify_env = scrub_child_env(os.environ)
            try:
                v_code, v_out, v_err = await self._verify_runner(
                    list(target.verify_cmd),
                    worktree_path,
                    verify_env,
                    self._config.batch_timeout_s,
                )
            except (BridgeMemoryBudgetError, BridgeTimeoutError) as exc:
                infra_failed = True
                last_exit_code = 1
                last_error_code = exc.error_code
                last_stderr_tail = self._redact(str(exc))
                last_discrepancies = (last_stderr_tail,)
                return (
                    BatchTargetOutcome(
                        target_id=target.id,
                        ok=False,
                        attempts_used=attempt,
                        exit_code=last_exit_code,
                        conversation_id=conversation_id,
                        error_code=last_error_code,
                        soft_denials=(),
                        stderr_tail=last_stderr_tail,
                        discrepancies=last_discrepancies,
                        worktree_path=str(worktree_path),
                    ),
                    infra_failed,
                )

            if v_code != 0:
                last_exit_code = v_code
                last_error_code = "BATCH_VERIFY_FAILED"
                raw_combined = "\n".join(part.strip() for part in (v_out, v_err) if part.strip())
                combined_err = self._redact(raw_combined)
                last_stderr_tail = _tail_lines(combined_err)
                last_discrepancies = (
                    last_stderr_tail or f"verify_cmd exited with {v_code}",
                )
                continue

            last_diff = await asyncio.to_thread(self._capture_worktree_diff, worktree_path)
            landed_commit: str | None = None
            if not dry_run and target.mode is DelegationMode.ACCEPT_EDITS:
                landed_commit = await asyncio.to_thread(
                    self._commit_and_land,
                    worktree_path=worktree_path,
                    batch_branch=batch_branch,
                    parent_sha=parent_sha,
                    batch_id=manifest.batch_id,
                    target_id=target.id,
                    target_paths=target.target_paths,
                )

            return (
                BatchTargetOutcome(
                    target_id=target.id,
                    ok=True,
                    attempts_used=attempt,
                    exit_code=0,
                    conversation_id=conversation_id,
                    error_code=None,
                    soft_denials=(),
                    stderr_tail=last_stderr_tail,
                    discrepancies=(),
                    landed_commit=landed_commit,
                    diff_stat=last_diff,
                    summary=last_summary,
                    worktree_path=str(worktree_path),
                ),
                False,
            )

        max_err = BatchMaxRetriesError(
            f"Target '{target.id}' failed after {_MAX_BATCH_ATTEMPTS} attempts."
        )
        final_code = (
            "BRIDGE_SAFETY_VIOLATION"
            if last_error_code == "BRIDGE_SAFETY_VIOLATION"
            else max_err.error_code
        )
        return (
            BatchTargetOutcome(
                target_id=target.id,
                ok=False,
                attempts_used=attempts_used_final,
                exit_code=last_exit_code,
                conversation_id=conversation_id,
                error_code=final_code,
                soft_denials=last_soft_denials,
                stderr_tail=last_stderr_tail,
                discrepancies=last_discrepancies or (max_err.message,),
                diff_stat=last_diff,
                summary=last_summary,
                worktree_path=str(worktree_path),
            ),
            infra_failed,
        )

    async def run(
        self,
        manifest_path: Path,
        *,
        confirm_batch: bool = False,
    ) -> BatchRunReport:
        """Execute 1-target dry-run by default, or all targets sequentially on `confirm_batch`."""
        manifest = load_batch_manifest(manifest_path, self._root)
        _, resolved_list = validate_workspace_paths(self._root, (manifest_path,))
        manifest_rel = resolved_list[0].relative_to(self._root)

        selected_targets = manifest.targets
        if manifest.max_targets is not None:
            selected_targets = selected_targets[: manifest.max_targets]

        dry_run = not confirm_batch
        if dry_run:
            selected_targets = selected_targets[:1]

        for target in selected_targets:
            self._ensure_not_red_tier(target, manifest_rel=manifest_rel)

        base_sha = await asyncio.to_thread(self._resolve_base_commit, manifest.base_ref)
        batch_branch = f"batch/{manifest.batch_id}"
        current_branch_sha = base_sha
        if not dry_run:
            current_branch_sha = await asyncio.to_thread(
                self._ensure_batch_branch, batch_branch, base_sha
            )

        failures_path = self._root / ".sushi" / "batch_logs" / manifest.batch_id / "failures.jsonl"
        outcomes: list[BatchTargetOutcome] = []
        consecutive_infra = 0
        halted_early = False
        halt_reason: str | None = None
        wrote_failures = False

        for target in selected_targets:
            wt_path = self._root / ".sushi" / "worktrees" / manifest.batch_id / target.id
            await asyncio.to_thread(self._create_worktree, wt_path, current_branch_sha)
            try:
                outcome, infra_failed = await self._run_target(
                    manifest=manifest,
                    target=target,
                    worktree_path=wt_path,
                    manifest_rel=manifest_rel,
                    batch_branch=batch_branch,
                    parent_sha=current_branch_sha,
                    dry_run=dry_run,
                )
            finally:
                await asyncio.to_thread(self._remove_worktree, wt_path)

            outcomes.append(outcome)
            if outcome.ok:
                consecutive_infra = 0
                if outcome.landed_commit:
                    current_branch_sha = outcome.landed_commit
            else:
                self._append_failure_record(
                    failures_path,
                    batch_id=manifest.batch_id,
                    outcome=outcome,
                )
                wrote_failures = True
                if infra_failed or outcome.error_code in _INFRA_ERROR_CODES:
                    consecutive_infra += 1
                    if consecutive_infra >= _MAX_CONSECUTIVE_INFRA_FAILURES:
                        halted_early = True
                        halt_reason = "3 consecutive infrastructure/auth failures"
                        break
                else:
                    consecutive_infra = 0

        succeeded = sum(1 for o in outcomes if o.ok)
        failed = len(outcomes) - succeeded
        return BatchRunReport(
            batch_id=manifest.batch_id,
            batch_branch=batch_branch,
            dry_run=dry_run,
            total_targets=len(manifest.targets),
            attempted_targets=len(outcomes),
            succeeded=succeeded,
            failed=failed,
            halted_early=halted_early,
            halt_reason=halt_reason,
            failures_log_path=str(failures_path) if wrote_failures else None,
            outcomes=tuple(outcomes),
        )


def _format_report_json(report: BatchRunReport, config: SushiConfig) -> str:
    payload = redact_value(
        {
            "batch_id": report.batch_id,
            "batch_branch": report.batch_branch,
            "dry_run": report.dry_run,
            "total_targets": report.total_targets,
            "attempted_targets": report.attempted_targets,
            "succeeded": report.succeeded,
            "failed": report.failed,
            "halted_early": report.halted_early,
            "halt_reason": report.halt_reason,
            "failures_log_path": report.failures_log_path,
            "outcomes": [
                {
                    "target_id": o.target_id,
                    "ok": o.ok,
                    "attempts_used": o.attempts_used,
                    "exit_code": o.exit_code,
                    "conversation_id": o.conversation_id,
                    "error_code": o.error_code,
                    "soft_denials": list(o.soft_denials),
                    "stderr_tail": o.stderr_tail,
                    "discrepancies": list(o.discrepancies),
                    "landed_commit": o.landed_commit,
                    "diff_stat": o.diff_stat,
                    "summary": o.summary,
                }
                for o in report.outcomes
            ],
        },
        extra_secrets=(config.gemini_api_key.strip(),),
        config=config,
    )
    return json.dumps(payload, indent=2, ensure_ascii=False)


async def run_batch_cli(
    manifest_path: Path,
    *,
    config: SushiConfig,
    confirm_batch: bool = False,
    workspace_root: Path | None = None,
) -> int:
    """Execute `sushi batch` dry-run or confirmed batch and print redacted JSON output."""
    ws = workspace_root or Path.cwd()
    runner = BatchRunner(config=config, workspace_root=ws)
    report = await runner.run(manifest_path, confirm_batch=confirm_batch)
    print(_format_report_json(report, config))
    return 0 if report.failed == 0 and not report.halted_early else 1
