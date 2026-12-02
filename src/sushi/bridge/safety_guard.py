"""Workspace jail, protected-path denylist, and git dirty-tree safety guards."""

from __future__ import annotations

import logging
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from sushi.body.safety import SafetyTier
from sushi.bridge.models import BridgeSafetyError, DelegationMode, DelegationRequest

logger = logging.getLogger(__name__)

_IS_WIN = sys.platform == "win32"
_CREATE_NO_WINDOW = 0x08000000 if _IS_WIN else 0

PROTECTED_PATH_PREFIXES: tuple[str, ...] = (".env", ".git", "skills", "config", "data")
_PROTECTED_FILENAMES = frozenset(
    {
        "soul.md",
        "user.md",
        "user.md.template",
        "lessons.md",
        "id_rsa",
        "id_ed25519",
    }
)
_FORBIDDEN_EXACT_FLAGS = frozenset(
    {
        "--dangerously-skip-permissions",
        "--yolo",
        "--allow-all",
        "--no-sandbox",
        "--sandbox=false",
    }
)

GitCommandRunner = Callable[[list[str]], tuple[int, str, str]]


@dataclass(frozen=True, slots=True)
class GitState:
    """Snapshot of repository status captured before delegating edits."""

    is_git_repo: bool
    porcelain: str
    dirty_paths: tuple[str, ...]


def _default_git_runner(cmd: list[str]) -> tuple[int, str, str]:
    try:
        proc = subprocess.run(
            cmd,
            shell=False,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=5.0,
            check=False,
            creationflags=_CREATE_NO_WINDOW,
        )
        return (proc.returncode, proc.stdout or "", proc.stderr or "")
    except (OSError, subprocess.TimeoutExpired) as exc:
        logger.warning("bridge.git_runner_failed cmd=%s err=%s", cmd, exc)
        return (1, "", str(exc))


def _unquote_git_path(raw: str) -> str:
    cleaned = raw.strip()
    if len(cleaned) >= 2 and cleaned[0] == '"' and cleaned[-1] == '"':
        cleaned = cleaned[1:-1]
    return cleaned.replace("\\", "/").lstrip("./")


def _parse_porcelain_paths(porcelain: str) -> tuple[str, ...]:
    paths: list[str] = []
    seen: set[str] = set()
    for line in porcelain.splitlines():
        if len(line) < 4:
            continue
        raw_path = line[3:]
        candidates = raw_path.split(" -> ") if " -> " in raw_path else [raw_path]
        for candidate in candidates:
            norm = _unquote_git_path(candidate)
            if norm and norm not in seen:
                seen.add(norm)
                paths.append(norm)
    return tuple(paths)


def inspect_git_state(
    workspace_root: Path,
    *,
    runner: GitCommandRunner | None = None,
) -> GitState:
    """Inspect `git status --porcelain` inside `workspace_root` (`shell=False`)."""
    run_git = runner or _default_git_runner
    root = workspace_root.expanduser().resolve(strict=False)
    code, stdout, stderr = run_git(
        ["git", "-C", str(root), "status", "--porcelain=v1", "--untracked-files=all"]
    )
    if code != 0:
        logger.debug(
            "bridge.git_status_non_repo root=%s code=%s err=%s",
            root,
            code,
            stderr.strip(),
        )
        return GitState(is_git_repo=False, porcelain="", dirty_paths=())
    return GitState(
        is_git_repo=True,
        porcelain=stdout,
        dirty_paths=_parse_porcelain_paths(stdout),
    )


def capture_git_diff_stat(
    workspace_root: Path,
    *,
    runner: GitCommandRunner | None = None,
) -> str:
    """Capture bounded `git diff --stat` inside `workspace_root` (`shell=False`)."""
    run_git = runner or _default_git_runner
    root = workspace_root.expanduser().resolve(strict=False)
    code, stdout, _stderr = run_git(["git", "-C", str(root), "diff", "--stat"])
    if code != 0:
        return ""
    return stdout.strip()


def validate_delegation_flags(extra_args: Sequence[str]) -> None:
    """Reject autonomous permission-bypass or auto-mode flags."""
    tokens = [arg.strip().lower() for arg in extra_args if arg.strip()]
    for idx, token in enumerate(tokens):
        if token in _FORBIDDEN_EXACT_FLAGS:
            raise BridgeSafetyError(f"Forbidden Antigravity flag '{token}' is blocked.")
        if token.startswith("--mode=") and token.split("=", 1)[1] == "auto":
            raise BridgeSafetyError("Forbidden Antigravity flag '--mode=auto' is blocked.")
        if token == "--mode" and idx + 1 < len(tokens) and tokens[idx + 1] == "auto":
            raise BridgeSafetyError("Forbidden Antigravity flag '--mode auto' is blocked.")


def validate_workspace_paths(
    workspace_root: Path,
    target_paths: Sequence[Path | str] = (),
) -> tuple[Path, tuple[Path, ...]]:
    """Resolve and jail `target_paths` strictly inside `workspace_root`."""
    if not str(workspace_root).strip():
        raise BridgeSafetyError("Workspace root cannot be empty.")

    root = workspace_root.expanduser().resolve(strict=False)
    resolved_targets: list[Path] = []
    for raw_target in target_paths:
        raw_path = Path(raw_target)
        if ".." in raw_path.parts:
            raise BridgeSafetyError(
                f"Path '{raw_target}' contains disallowed '..' traversal outside '{root}'."
            )
        candidate = raw_path if raw_path.is_absolute() else (root / raw_path)
        resolved = candidate.expanduser().resolve(strict=False)
        try:
            resolved.relative_to(root)
        except ValueError as exc:
            raise BridgeSafetyError(
                f"Path '{raw_target}' resolves to '{resolved}' and escapes workspace '{root}'."
            ) from exc
        resolved_targets.append(resolved)

    return root, tuple(resolved_targets)


def is_protected_path(rel_path: Path) -> bool:
    """Return True when a workspace-relative path hits protected secrets/skills/config/data."""
    parts = tuple(p.lower() for p in rel_path.parts if p and p != ".")
    if not parts:
        return False
    if parts[0] in {"skills", "config", "data"}:
        return True
    for part in parts:
        if part in {".git", ".ssh", ".env", ".envrc", "skills"} or part.startswith(".env."):
            return True
    return parts[-1] in _PROTECTED_FILENAMES


def _paths_overlap(target_rel: str, dirty_rel: str) -> bool:
    t = target_rel.strip("/").lower()
    d = dirty_rel.strip("/").lower()
    if not t or not d:
        return False
    return t == d or d.startswith(f"{t}/") or t.startswith(f"{d}/")


def classify_delegation_tier(
    request: DelegationRequest,
    *,
    git_state: GitState | None = None,
    git_runner: GitCommandRunner | None = None,
) -> SafetyTier:
    """Classify an Antigravity delegation request into GREEN, YELLOW, or RED."""
    if not request.prompt.strip():
        raise BridgeSafetyError("Delegation prompt cannot be empty.")
    if not isinstance(request.mode, DelegationMode):
        raise BridgeSafetyError(f"Unsupported delegation mode '{request.mode}'.")

    validate_delegation_flags(request.extra_args)
    root, resolved_targets = validate_workspace_paths(request.workspace_root, request.target_paths)
    rel_targets = tuple(t.relative_to(root) for t in resolved_targets)

    if any(is_protected_path(rel) for rel in rel_targets):
        return SafetyTier.RED

    if request.mode is DelegationMode.PLAN:
        return SafetyTier.GREEN

    # ACCEPT_EDITS: check dirty/untracked git overlap to prevent accidental data loss
    state = git_state if git_state is not None else inspect_git_state(root, runner=git_runner)
    if state.dirty_paths:
        if not rel_targets:
            return SafetyTier.RED
        for rel in rel_targets:
            rel_posix = rel.as_posix()
            if any(_paths_overlap(rel_posix, dirty) for dirty in state.dirty_paths):
                return SafetyTier.RED

    return SafetyTier.YELLOW
