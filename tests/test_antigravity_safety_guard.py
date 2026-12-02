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


def test_validate_workspace_paths_rejects_drive_relative_ads_and_trailing_dots(
    tmp_path: Path,
) -> None:
    """Path jail blocks Windows drive-relative paths, NTFS ADS streams, and trailing dots/spaces."""
    workspace = tmp_path / "repo"
    workspace.mkdir()

    for bad_target in (
        "D:foo.py",
        "C:.env",
        ".env:$DATA",
        "src/app.py:stream",
        "skills /evil.md",
        "config.",
        ".env ",
    ):
        with pytest.raises(BridgeSafetyError):
            validate_workspace_paths(workspace, (bad_target,))


def test_is_protected_path_catches_windows_ads_trailing_dots_and_env_variants() -> None:
    """is_protected_path catches NTFS ADS, trailing spaces/dots, and all .env* filenames."""
    from sushi.bridge.safety_guard import is_protected_path

    for sneaky in (
        ".env:$DATA",
        ".env ",
        ".env-prod",
        "config.",
        "skills /x.md",
        "data./sushi.db",
        ".git./config",
        "lessons.md:$DATA",
        "lessons.md.",
    ):
        assert is_protected_path(Path(sneaky)) is True, f"Missed protected path: {sneaky}"


def test_porcelain_dotfiles_root_dot_non_git_and_safety_gate_unification(
    tmp_path: Path,
) -> None:
    """Dotfiles stay intact, Path('.')/non-git escalate to RED, and SafetyGate matches."""
    from sushi.body.safety import ExecutionRequest, SafetyGate
    from sushi.bridge.safety_guard import _parse_porcelain_paths
    from sushi.core.memory import MemoryStore

    parsed = _parse_porcelain_paths(" M .env.example\n M .github/workflows/ci.yml\n?? .gitignore\n")
    assert parsed == (".env.example", ".github/workflows/ci.yml", ".gitignore")

    workspace = tmp_path / "repo"
    (workspace / "sub").mkdir(parents=True)
    dirty_git = GitState(is_git_repo=True, porcelain=" M src/app.py\n", dirty_paths=("src/app.py",))

    # Path(".") targets entire repo, so dirty git must escalate to RED
    dot_req = DelegationRequest(
        prompt="Edit workspace",
        workspace_root=workspace,
        mode=DelegationMode.ACCEPT_EDITS,
        target_paths=(Path("."),),
    )
    assert classify_delegation_tier(dot_req, git_state=dirty_git) == SafetyTier.RED

    # Non-git or errored git state must fail closed to RED for ACCEPT_EDITS
    non_git = GitState(is_git_repo=False, porcelain="", dirty_paths=())
    edit_req = DelegationRequest(
        prompt="Edit app",
        workspace_root=workspace,
        mode=DelegationMode.ACCEPT_EDITS,
        target_paths=(Path("src/app.py"),),
    )
    assert classify_delegation_tier(edit_req, git_state=non_git) == SafetyTier.RED

    # Subdirectory workspace inside a git repo must strip --show-prefix before overlap check
    def subdir_git(cmd: list[str]) -> tuple[int, str, str]:
        if "rev-parse" in cmd:
            return (0, "sub/\n", "")
        if "status" in cmd:
            return (0, " M sub/app.py\n", "")
        return (0, "", "")

    sub_state = inspect_git_state(workspace / "sub", runner=subdir_git)
    assert "app.py" in sub_state.dirty_paths
    sub_req = DelegationRequest(
        prompt="Edit sub/app.py",
        workspace_root=workspace / "sub",
        mode=DelegationMode.ACCEPT_EDITS,
        target_paths=(Path("app.py"),),
    )
    assert classify_delegation_tier(sub_req, git_state=sub_state) == SafetyTier.RED

    # SafetyGate direct classification without bridge's protected_path flag must still escalate
    cfg_dir = tmp_path / "cfg"
    data_dir = tmp_path / "dat"
    cfg_dir.mkdir()
    (cfg_dir / "SOUL.md").write_text("# SOUL", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("# USER", encoding="utf-8")
    mem = MemoryStore(data_dir=data_dir, config_dir=cfg_dir, root_dir=tmp_path)
    try:
        gate = SafetyGate(mem)
        for p in ("config/foo.json", ".git/config", "skills/new/SKILL.md", "data/extra.db"):
            tier = gate.classify(
                ExecutionRequest("antigravity_accept_edits", 0, {"target_paths": [p]})
            )
            assert tier == SafetyTier.RED, f"SafetyGate missed protected path {p}"
    finally:
        mem.close()


def test_validate_delegation_flags_strict_allowlist_blocks_bypass_variants(
    tmp_path: Path,
) -> None:
    """Allowlist rejects single-dash Go flags, = overrides, --add-dir escapes, and bad models."""
    from sushi.bridge.safety_guard import validate_delegation_flags

    for sneaky_args in (
        ("-mode=auto",),
        ("-mode", "auto"),
        ("--dangerously-skip-permissions=true",),
        ("-dangerously-skip-permissions",),
        ("--sandbox=false",),
        ("--sandbox=0",),
        ("-sandbox=false",),
        ("--mode", "accept-edits"),
        ("--mode=accept-edits",),
        ("--add-dir", str(tmp_path)),
        ("--settings", "evil.json"),
        ("--print-timeout", "0s"),
        ("-p", "hijack"),
        ("positional-arg",),
        ("--model", "gemini-2.0-flash"),
        ("--effort", "invalid-level"),
    ):
        with pytest.raises(BridgeSafetyError):
            validate_delegation_flags(sneaky_args)

    # Safe allowlisted flags succeed
    validate_delegation_flags(
        ("--model", "gemini-3.8-flash", "--effort=high", "--disable-slash-commands")
    )


def test_validate_workspace_paths_blocks_win_devices_unc_roots_junctions_and_quoted_porcelain(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Path jail blocks Windows reserved devices, UNC/device roots, junctions, and C-quoted git."""
    from sushi.bridge.safety_guard import _parse_porcelain_paths

    workspace = tmp_path / "repo"
    (workspace / "src").mkdir(parents=True)

    # 1. Windows reserved device names (bare, with extension, or nested)
    for bad_dev in (
        "CON",
        "NUL",
        "PRN",
        "AUX",
        "COM1",
        "LPT1",
        "CON.txt",
        "NUL.py",
        "src/CON.py",
        "CONIN$",
        "CONOUT$",
    ):
        with pytest.raises(BridgeSafetyError):
            validate_workspace_paths(workspace, (bad_dev,))

    # 2. UNC and Win32 device namespace workspace roots and targets
    for bad_root in (
        Path(r"\\server\share\repo"),
        Path("//server/share/repo"),
        Path("//?/C:/repo"),
        Path(r"\\?\C:\repo"),
        Path(r"\\.\pipe\evil"),
    ):
        with pytest.raises(BridgeSafetyError):
            validate_workspace_paths(bad_root, ("src/app.py",))

    for bad_target in (
        r"\\server\share\file",
        "//server/share/file",
        "//?/C:/Windows/win.ini",
        r"\\.\NUL",
    ):
        with pytest.raises(BridgeSafetyError):
            validate_workspace_paths(workspace, (bad_target,))

    # 3. Junction / symlink component inside workspace pointing to protected or external dir
    junction_target = workspace / "src" / "linked_dir"
    junction_target.mkdir()
    monkeypatch.setattr(
        os.path,
        "isjunction",
        lambda p: Path(p) == junction_target,
        raising=False,
    )
    with pytest.raises(BridgeSafetyError, match="escape|symlink|junction"):
        validate_workspace_paths(workspace, (Path("src/linked_dir/app.py"),))

    # 4. C-quoted and -z git porcelain paths preserve exact dirty path overlap
    quoted_porcelain = ' M "src/my\\tfile.py"\n?? "skills/\\303\\251vil.md"\n'
    parsed = _parse_porcelain_paths(quoted_porcelain)
    assert "src/my\tfile.py" in parsed
    assert "skills/\u00e9vil.md" in parsed

    nul_porcelain = " M src/app.py\x00R  src/new name.py\x00src/old name.py\x00"
    parsed_nul = _parse_porcelain_paths(nul_porcelain)
    assert parsed_nul == ("src/app.py", "src/new name.py", "src/old name.py")

    dirty_quoted = GitState(is_git_repo=True, porcelain=quoted_porcelain, dirty_paths=parsed)
    req_quoted = DelegationRequest(
        prompt="Edit file",
        workspace_root=workspace,
        mode=DelegationMode.ACCEPT_EDITS,
        target_paths=(Path("src/my\tfile.py"),),
    )
    assert classify_delegation_tier(req_quoted, git_state=dirty_quoted) == SafetyTier.RED


def test_resolve_agy_honors_custom_environ_path_and_protects_sushi_db_anywhere(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """resolve_agy_executable honors custom environ PATH and sushi.db* is protected anywhere."""
    from sushi.bridge import resolve_agy_executable
    from sushi.bridge.safety_guard import is_protected_path, validate_delegation_flags

    custom_bin = tmp_path / "custom_bin"
    custom_bin.mkdir()
    exe_name = "agy.exe" if os.name == "nt" else "agy"
    fake_exe = custom_bin / exe_name
    fake_exe.write_bytes(b"#!/bin/sh\n")
    if os.name != "nt":
        fake_exe.chmod(0o755)

    monkeypatch.setenv("PATH", str(tmp_path / "empty_global_path"))
    resolved = resolve_agy_executable("agy", environ={"PATH": str(custom_bin)})
    assert Path(resolved).resolve() == fake_exe.resolve()

    for db_variant in (
        Path("backup/sushi.db"),
        Path("backup/sushi.db-wal"),
        Path("backup/sushi.db-shm"),
        Path("SUSHI.DB"),
    ):
        assert is_protected_path(db_variant) is True, f"Missed db protection: {db_variant}"

    normalized = validate_delegation_flags((" --model ", " gemini-3.8-flash "))
    assert normalized == ("--model", "gemini-3.8-flash")


def test_case_insensitive_protected_paths_nt_prefix_and_symlink_workspace_root(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Case-insensitive protected prefixes, NT \\??\\ paths, and symlink workspace_root fail."""
    from sushi.bridge.safety_guard import is_protected_path, validate_delegation_flags

    workspace = tmp_path / "repo"
    (workspace / "src").mkdir(parents=True)
    clean_git = GitState(is_git_repo=True, porcelain="", dirty_paths=())

    for variant in (
        Path(".ENV"),
        Path(".Env.Local"),
        Path(".GIT/HEAD"),
        Path(".Git/config"),
        Path("SKILLS/custom/SKILL.md"),
        Path("Config/SOUL.md"),
        Path("DATA/USER.md"),
        Path("LESSONS.MD"),
        Path(".SSH/id_rsa"),
    ):
        assert is_protected_path(variant) is True, f"Missed case variant {variant}"
        req = DelegationRequest(
            prompt="Edit path",
            workspace_root=workspace,
            mode=DelegationMode.ACCEPT_EDITS,
            target_paths=(variant,),
        )
        assert classify_delegation_tier(req, git_state=clean_git) == SafetyTier.RED

    for bad_nt in (Path(r"\??\C:\repo"), r"\??\C:\Windows\win.ini"):
        with pytest.raises(BridgeSafetyError):
            validate_workspace_paths(
                bad_nt if isinstance(bad_nt, Path) else workspace,
                ("src/app.py",) if isinstance(bad_nt, Path) else (bad_nt,),
            )

    for bad_flags in (
        ("--",),
        ("--mode=plan",),
        ("--MODE=auto",),
        ("-p=hijack",),
        ("--print-timeout=0s",),
        ("--conversation", "conv-1"),
    ):
        with pytest.raises(BridgeSafetyError):
            validate_delegation_flags(bad_flags)

    # Workspace root itself being a symlink/junction MUST be rejected
    monkeypatch.setattr(
        os.path,
        "isjunction",
        lambda p: Path(p) == workspace,
        raising=False,
    )
    with pytest.raises(BridgeSafetyError, match="symlink|junction"):
        validate_workspace_paths(workspace, ("src/app.py",))

    # Junction inside workspace pointing back to workspace_root MUST still be rejected
    alias_dir = workspace / "self_alias"
    alias_dir.mkdir()
    monkeypatch.setattr(
        os.path,
        "isjunction",
        lambda p: Path(p) == alias_dir,
        raising=False,
    )
    orig_resolve = Path.resolve

    def fake_resolve(self: Path, strict: bool = False) -> Path:
        if self == alias_dir:
            return workspace.resolve()
        return orig_resolve(self, strict=strict)

    monkeypatch.setattr(Path, "resolve", fake_resolve)
    with pytest.raises(BridgeSafetyError, match="symlink|junction"):
        validate_workspace_paths(workspace, (alias_dir / "file.py",))


def test_unscoped_accept_edits_on_clean_repo_requires_red_approval(tmp_path: Path) -> None:
    """ACCEPT_EDITS with empty or root target_paths must classify as RED even on clean git."""
    workspace = tmp_path / "repo"
    (workspace / "src").mkdir(parents=True)
    clean_git = GitState(is_git_repo=True, porcelain="", dirty_paths=())

    for unscoped_targets in ((), (Path("."),), (".",)):
        req = DelegationRequest(
            prompt="Refactor across workspace",
            workspace_root=workspace,
            mode=DelegationMode.ACCEPT_EDITS,
            target_paths=unscoped_targets,  # type: ignore[arg-type]
        )
        assert classify_delegation_tier(req, git_state=clean_git) == SafetyTier.RED

    scoped_req = DelegationRequest(
        prompt="Refactor src only",
        workspace_root=workspace,
        mode=DelegationMode.ACCEPT_EDITS,
        target_paths=(Path("src/app.py"),),
    )
    assert classify_delegation_tier(scoped_req, git_state=clean_git) == SafetyTier.YELLOW


def test_path_jail_8_3_prefix_posix_backslash_and_utf16_prompt_cap(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """F-10: 8.3 prefix expansion, POSIX backslash normalization, and UTF-16 CLI length cap."""
    import asyncio
    from pathlib import PurePosixPath

    import sushi.body.path_jail as pj_mod
    from sushi.bridge import AgyCliBackend
    from sushi.core.config import SushiConfig

    # 1. Workspace path using an 8.3 alias prefix when leaf doesn't exist yet
    ws_long = tmp_path / "runneradmin" / "nonexistent_ws"
    short_target = tmp_path / "RUNNER~1" / "nonexistent_ws" / "SKILLS~1" / "evil.py"
    monkeypatch.setattr(
        pj_mod,
        "expand_windows_short_path",
        lambda p: Path(str(p).replace("RUNNER~1", "runneradmin")),
    )
    with pytest.raises(BridgeSafetyError):
        validate_workspace_paths(ws_long, (short_target,))

    # 2. POSIX Path does not split '\', so check_windows_path_hygiene must still catch '\..'
    with pytest.raises(pj_mod.PathJailViolation):
        pj_mod.check_windows_path_hygiene(
            PurePosixPath("src\\..\\outside.txt"),  # type: ignore[arg-type]
            "src\\..\\outside.txt",
            workspace_root=tmp_path,
        )

    # 3. Astral emojis (>16k chars => >32k UTF-16 units) must trigger stdin/stream-json guard
    cfg = SushiConfig(
        gemini_api_key="AIzaSyUtf16CapTestKey12345",
        data_dir=tmp_path / "data",
        config_dir=tmp_path / "config",
    )
    backend = AgyCliBackend(cfg, which_fn=lambda _n: "/usr/bin/agy", rss_fn=lambda _p: 100.0)
    astral_prompt = "\U0001f600" * 18_000  # 18k codepoints, 36k UTF-16 code units
    with pytest.raises(BridgeSafetyError, match="CLI length limit"):
        asyncio.run(
            backend.execute(
                DelegationRequest(
                    prompt=astral_prompt,
                    workspace_root=tmp_path,
                    output_format="json",
                ),
                resolved_root=tmp_path.resolve(),
                timeout_s=5.0,
            )
        )

