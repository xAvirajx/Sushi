"""TDD tests for Slice 4: Antigravity delegation envelope, workspace jail & data-loss guards."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from sushi.body.safety import SafetyTier
from sushi.bridge.models import (
    BridgeBusyError,
    BridgeMemoryBudgetError,
    BridgeSafetyError,
    BridgeTimeoutError,
    BridgeUnavailableError,
    DelegationMode,
    DelegationRequest,
)
from sushi.bridge.safety_guard import (
    PROTECTED_PATH_PREFIXES,
    GitState,
    classify_delegation_tier,
    inspect_git_state,
    validate_workspace_paths,
)


def test_bridge_error_codes_and_delegation_mode_flags() -> None:
    """Structured bridge errors carry deterministic error codes and modes map safely."""
    assert DelegationMode.PLAN.cli_flag_value == "plan"
    assert DelegationMode.ACCEPT_EDITS.cli_flag_value == "accept-edits"
    assert BridgeUnavailableError("missing").error_code == "BRIDGE_UNAVAILABLE"
    assert BridgeBusyError("busy").error_code == "BRIDGE_BUSY"
    assert BridgeMemoryBudgetError("low ram").error_code == "BRIDGE_MEMORY_BUDGET_EXCEEDED"
    assert BridgeSafetyError("escape").error_code == "BRIDGE_SAFETY_VIOLATION"
    assert BridgeTimeoutError("timeout").error_code == "BRIDGE_TIMEOUT"
    for prefix in (".env", ".git", "skills", "config", "data"):
        assert prefix in PROTECTED_PATH_PREFIXES


def test_validate_workspace_paths_rejects_traversal_outside_and_symlink_escapes(
    tmp_path: Path,
) -> None:
    """Path resolution rejects .. traversal, outside paths, and escaping symlinks."""
    workspace = tmp_path / "repo"
    workspace.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    secret_outside = outside / "secret.txt"
    secret_outside.write_text("top-secret", encoding="utf-8")

    # Valid relative & absolute in-workspace targets succeed
    (workspace / "src").mkdir()
    (workspace / "src" / "main.py").write_text("print('ok')\n", encoding="utf-8")
    root, resolved = validate_workspace_paths(
        workspace,
        (Path("src/main.py"), workspace / "README.md"),
    )
    assert root == workspace.resolve()
    assert resolved == (
        (workspace / "src" / "main.py").resolve(),
        (workspace / "README.md").resolve(),
    )

    # Reject `..` traversal escaping workspace
    with pytest.raises(BridgeSafetyError, match="escape|traversal"):
        validate_workspace_paths(workspace, (Path("../outside/secret.txt"),))

    # Reject sneaky `src/../../outside/secret.txt`
    with pytest.raises(BridgeSafetyError, match="escape|traversal"):
        validate_workspace_paths(workspace, (Path("src/../../outside/secret.txt"),))

    # Reject absolute path outside workspace
    with pytest.raises(BridgeSafetyError, match="escape"):
        validate_workspace_paths(workspace, (secret_outside,))


def test_validate_workspace_paths_rejects_symlink_escape(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Symlink escaping workspace_root is rejected (real symlink or simulated resolve)."""
    workspace = tmp_path / "repo"
    workspace.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    secret_outside = outside / "secret.txt"
    secret_outside.write_text("top-secret", encoding="utf-8")

    link_path = workspace / "evil_link.txt"
    try:
        os.symlink(secret_outside, link_path)
    except OSError:
        orig_resolve = Path.resolve

        def fake_resolve(self: Path, strict: bool = False) -> Path:
            if self == workspace / "evil_link.txt":
                return secret_outside
            return orig_resolve(self, strict=strict)

        monkeypatch.setattr(Path, "resolve", fake_resolve)

    with pytest.raises(BridgeSafetyError, match="escape"):
        validate_workspace_paths(workspace, (Path("evil_link.txt"),))


def test_classify_delegation_tier_plan_green_and_clean_accept_edits_yellow(
    tmp_path: Path,
) -> None:
    """PLAN inside workspace is GREEN; clean ACCEPT_EDITS on normal paths is YELLOW."""
    workspace = tmp_path / "repo"
    (workspace / "src").mkdir(parents=True)
    clean_git = GitState(is_git_repo=True, porcelain="", dirty_paths=())

    plan_req = DelegationRequest(
        prompt="Inspect module architecture",
        workspace_root=workspace,
        mode=DelegationMode.PLAN,
        target_paths=(Path("src/app.py"),),
    )
    assert classify_delegation_tier(plan_req, git_state=clean_git) == SafetyTier.GREEN

    edit_req = DelegationRequest(
        prompt="Refactor helper function",
        workspace_root=workspace,
        mode=DelegationMode.ACCEPT_EDITS,
        target_paths=(Path("src/app.py"),),
    )
    assert classify_delegation_tier(edit_req, git_state=clean_git) == SafetyTier.YELLOW


def test_classify_delegation_tier_escalates_protected_paths_and_dirty_git_to_red(
    tmp_path: Path,
) -> None:
    """Protected paths (.env*, .git/, skills/, config/, data/) and dirty git overlap -> RED."""
    workspace = tmp_path / "repo"
    workspace.mkdir()
    clean_git = GitState(is_git_repo=True, porcelain="", dirty_paths=())

    for protected in (
        Path(".env"),
        Path(".env.local"),
        Path(".git/config"),
        Path("skills/custom/SKILL.md"),
        Path("config/SOUL.md"),
        Path("data/USER.md"),
        Path("lessons.md"),
    ):
        req = DelegationRequest(
            prompt="Modify file",
            workspace_root=workspace,
            mode=DelegationMode.ACCEPT_EDITS,
            target_paths=(protected,),
        )
        assert classify_delegation_tier(req, git_state=clean_git) == SafetyTier.RED, (
            f"Expected RED for protected path {protected}"
        )

    # Plan mode touching .env / secret paths also escalates to RED
    plan_env = DelegationRequest(
        prompt="Read env",
        workspace_root=workspace,
        mode=DelegationMode.PLAN,
        target_paths=(Path(".env.local"),),
    )
    assert classify_delegation_tier(plan_env, git_state=clean_git) == SafetyTier.RED

    # Dirty git overlap with target_paths escalates ACCEPT_EDITS to RED
    dirty_git = GitState(
        is_git_repo=True,
        porcelain=" M src/app.py\n?? scratch.txt\n",
        dirty_paths=("src/app.py", "scratch.txt"),
    )
    overlapping_edit = DelegationRequest(
        prompt="Edit app",
        workspace_root=workspace,
        mode=DelegationMode.ACCEPT_EDITS,
        target_paths=(Path("src/app.py"),),
    )
    assert classify_delegation_tier(overlapping_edit, git_state=dirty_git) == SafetyTier.RED

    # Non-overlapping clean target stays YELLOW even if another file is dirty
    non_overlapping_edit = DelegationRequest(
        prompt="Edit router",
        workspace_root=workspace,
        mode=DelegationMode.ACCEPT_EDITS,
        target_paths=(Path("src/router.py"),),
    )
    assert classify_delegation_tier(non_overlapping_edit, git_state=dirty_git) == SafetyTier.YELLOW

    # Unscoped ACCEPT_EDITS (empty target_paths) on dirty tree escalates to RED
    unscoped_edit = DelegationRequest(
        prompt="Fix repo",
        workspace_root=workspace,
        mode=DelegationMode.ACCEPT_EDITS,
        target_paths=(),
    )
    assert classify_delegation_tier(unscoped_edit, git_state=dirty_git) == SafetyTier.RED


def test_classify_delegation_tier_blocks_forbidden_auto_and_skip_permission_flags(
    tmp_path: Path,
) -> None:
    """Requests attempting --mode auto or --dangerously-skip-permissions are blocked."""
    workspace = tmp_path / "repo"
    workspace.mkdir()
    clean_git = GitState(is_git_repo=True, porcelain="", dirty_paths=())

    for bad_args in (
        ("--dangerously-skip-permissions",),
        ("--mode", "auto"),
        ("--mode=auto",),
        ("--yolo",),
    ):
        req = DelegationRequest(
            prompt="Do thing",
            workspace_root=workspace,
            mode=DelegationMode.PLAN,
            extra_args=bad_args,
        )
        with pytest.raises(BridgeSafetyError, match="Forbidden|forbidden|blocked"):
            classify_delegation_tier(req, git_state=clean_git)


def test_inspect_git_state_parses_porcelain_without_stripping_leading_space(
    tmp_path: Path,
) -> None:
    """inspect_git_state preserves leading space on first porcelain line and normalizes paths."""
    workspace = tmp_path / "repo"
    workspace.mkdir()

    def fake_runner(cmd: list[str]) -> tuple[int, str, str]:
        assert cmd[:2] == ["git", "-C"]
        return (0, " M src/app.py\n?? notes.md\nR  old.py -> src/new.py\n", "")

    state = inspect_git_state(workspace, runner=fake_runner)
    assert state.is_git_repo is True
    assert "src/app.py" in state.dirty_paths
    assert "notes.md" in state.dirty_paths
    assert "old.py" in state.dirty_paths
    assert "src/new.py" in state.dirty_paths

    def non_git_runner(_cmd: list[str]) -> tuple[int, str, str]:
        return (128, "", "fatal: not a git repository")

    non_git = inspect_git_state(workspace, runner=non_git_runner)
    assert non_git.is_git_repo is False
    assert non_git.dirty_paths == ()
