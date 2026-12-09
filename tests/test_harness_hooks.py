"""Tests for Slice 1 parity/line-count and Slice 2 deterministic lifecycle hooks."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
HOOKS_DIR = REPO_ROOT / "scripts" / "hooks"
BLOCK_SECRETS = HOOKS_DIR / "block_secrets.py"
FAST_LINT = HOOKS_DIR / "fast_lint.py"
VERIFY_BEFORE_STOP = HOOKS_DIR / "verify_before_stop.py"
HOOKS_JSON = REPO_ROOT / ".agents" / "hooks.json"


def _run_hook(
    script: Path,
    *,
    stdin_text: str = "",
    args: list[str] | None = None,
    extra_env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env.setdefault("NO_PROXY", "127.0.0.1,localhost")
    if extra_env:
        env.update(extra_env)
    cmd = [sys.executable, str(script), *(args or [])]
    return subprocess.run(
        cmd,
        cwd=REPO_ROOT,
        input=stdin_text,
        text=True,
        capture_output=True,
        env=env,
        shell=False,
        check=False,
    )


def test_agents_md_under_60_lines_and_claude_md_parity() -> None:
    agents_path = REPO_ROOT / "AGENTS.md"
    claude_path = REPO_ROOT / "CLAUDE.md"
    assert agents_path.is_file()
    assert claude_path.is_file()
    agents_text = agents_path.read_text(encoding="utf-8")
    claude_text = claude_path.read_text(encoding="utf-8")
    assert len(agents_text.splitlines()) < 60
    assert claude_text == agents_text


@pytest.mark.parametrize(
    "payload",
    [
        {"tool_name": "read_file", "tool_input": {"Path": ".env"}},
        {"tool_name": "read_file", "tool_input": {"Path": ".env.local"}},
        {"tool_name": "read_file", "tool_input": {"Path": ".env.production"}},
        {"tool_name": "view_file", "tool_input": {"AbsolutePath": r"D:\Sushi V2\.env"}},
        {"tool_name": "read_file", "tool_input": {"Path": ".ENV"}},
        {"tool_name": "read_file", "tool_input": {"Path": ".git/config"}},
        {"tool_name": "read_file", "tool_input": {"Path": r"C:\Users\hp\.ssh\id_rsa"}},
        {"tool_name": "read_file", "tool_input": {"Path": "certs/server.pem"}},
        {"tool_name": "read_file", "tool_input": {"Path": "certs/private.key"}},
        {"tool_name": "read_file", "tool_input": {"Path": "secrets/credentials.json"}},
        {"tool_name": "run_command", "tool_input": {"CommandLine": "Get-Content .env"}},
        {"tool_name": "run_command", "tool_input": {"CommandLine": r"type D:\Sushi V2\.ENV.local"}},
        {"tool_name": "run_command", "tool_input": {"CommandLine": "cat .git/config"}},
    ],
)
def test_block_secrets_blocks_sensitive_targets(payload: dict[str, object]) -> None:
    res = _run_hook(BLOCK_SECRETS, stdin_text=json.dumps(payload))
    assert res.returncode != 0
    assert "block_secrets:" in res.stderr
    assert "Traceback" not in res.stderr


@pytest.mark.parametrize(
    "payload",
    [
        {"tool_name": "read_file", "tool_input": {"Path": ".env.example"}},
        {"tool_name": "read_file", "tool_input": {"Path": r"D:\Sushi V2\.env.example"}},
        {"tool_name": "read_file", "tool_input": {"Path": "src/sushi/core/config.py"}},
        {"tool_name": "read_file", "tool_input": {"Path": "tests/test_antigravity_bridge.py"}},
        {"tool_name": "run_command", "tool_input": {"CommandLine": "uv run pytest"}},
        {
            "tool_name": "write_file",
            "tool_input": {
                "Path": "tests/test_harness_hooks.py",
                "Content": 'sample = ".env"',
            },
        },
    ],
)
def test_block_secrets_allows_safe_targets(payload: dict[str, object]) -> None:
    res = _run_hook(BLOCK_SECRETS, stdin_text=json.dumps(payload))
    assert res.returncode == 0, res.stderr


@pytest.mark.parametrize("bad_stdin", ["", "   \n", "{not-valid-json"])
def test_block_secrets_handles_malformed_or_empty_stdin_fail_closed(bad_stdin: str) -> None:
    res = _run_hook(BLOCK_SECRETS, stdin_text=bad_stdin)
    assert res.returncode != 0
    assert "block_secrets:" in res.stderr
    assert "Traceback" not in res.stderr


def test_fast_lint_passes_clean_py_and_ignores_non_py(tmp_path: Path) -> None:
    clean_py = tmp_path / "clean_mod.py"
    clean_py.write_text('"""Clean module."""\n\nX = 1\n', encoding="utf-8")
    md_file = tmp_path / "notes.md"
    md_file.write_text("# Notes\n", encoding="utf-8")

    res_py = _run_hook(
        FAST_LINT,
        stdin_text=json.dumps({"tool_name": "write_file", "tool_input": {"Path": str(clean_py)}}),
    )
    assert res_py.returncode == 0, res_py.stderr

    res_md = _run_hook(
        FAST_LINT,
        stdin_text=json.dumps({"tool_name": "write_file", "tool_input": {"Path": str(md_file)}}),
    )
    assert res_md.returncode == 0, res_md.stderr


def test_fast_lint_propagates_ruff_failure_for_bad_py(tmp_path: Path) -> None:
    bad_py = tmp_path / "bad_mod.py"
    bad_py.write_text("import os\n\nx = 1\n", encoding="utf-8")

    res = _run_hook(
        FAST_LINT,
        stdin_text=json.dumps({"tool_name": "edit_file", "tool_input": {"Path": str(bad_py)}}),
    )
    assert res.returncode != 0
    assert "F401" in (res.stdout + res.stderr)


def test_verify_before_stop_returns_0_on_pass() -> None:
    res = _run_hook(
        VERIFY_BEFORE_STOP,
        extra_env={
            "SUSHI_STOP_LINT_CMD": f"{sys.executable} -c \"print('lint ok')\"",
            "SUSHI_STOP_TEST_CMD": f"{sys.executable} -c \"print('tests ok')\"",
        },
    )
    assert res.returncode == 0, res.stderr


def test_verify_before_stop_returns_2_with_last_40_lines_on_fail() -> None:
    fail_script = "import sys; print('\\n'.join(f'line_{i}' for i in range(60))); sys.exit(1)"
    res = _run_hook(
        VERIFY_BEFORE_STOP,
        extra_env={
            "SUSHI_STOP_LINT_CMD": f"{sys.executable} -c \"print('lint ok')\"",
            "SUSHI_STOP_TEST_CMD": f'{sys.executable} -c "{fail_script}"',
        },
    )
    assert res.returncode == 2
    err_lines = [line for line in res.stderr.splitlines() if line.strip()]
    assert len(err_lines) <= 42
    assert "line_59" in res.stderr
    assert "line_0\n" not in res.stderr


def test_hooks_json_wiring_and_no_shell_true() -> None:
    assert HOOKS_JSON.is_file()
    data = json.loads(HOOKS_JSON.read_text(encoding="utf-8"))
    hooks = data["hooks"]

    pre = hooks["PreToolUse"]
    assert pre[0]["matcher"] == "read_file|view_file|run_command"
    assert pre[0]["hooks"][0]["command"] == "uv run python ../scripts/hooks/block_secrets.py"
    assert pre[0]["hooks"][0]["timeout"] == 5

    post = hooks["PostToolUse"]
    assert post[0]["matcher"] == "write_file|edit_file|replace_file_content"
    assert post[0]["hooks"][0]["command"] == "uv run python ../scripts/hooks/fast_lint.py"
    assert post[0]["hooks"][0]["timeout"] == 15

    # Verify hook script paths resolve from .agents/ (Antigravity hook cwd)
    agents_dir = REPO_ROOT / ".agents"
    assert (agents_dir / "../scripts/hooks/block_secrets.py").resolve() == BLOCK_SECRETS
    assert (agents_dir / "../scripts/hooks/fast_lint.py").resolve() == FAST_LINT

    for script in (BLOCK_SECRETS, FAST_LINT, VERIFY_BEFORE_STOP):
        source = script.read_text(encoding="utf-8")
        assert "shell=True" not in source


def test_hooks_json_wires_stop_hook_and_write_secret_guard() -> None:
    """Stop hook runs verify_before_stop.py and PreToolUse also guards write/edit tools."""
    data = json.loads(HOOKS_JSON.read_text(encoding="utf-8"))
    hooks = data["hooks"]

    stop_entries = hooks.get("Stop")
    assert isinstance(stop_entries, list) and len(stop_entries) >= 1
    stop_cmd = stop_entries[0]["hooks"][0]["command"]
    assert stop_cmd == "uv run python ../scripts/hooks/verify_before_stop.py"
    assert stop_entries[0]["hooks"][0]["timeout"] >= 60

    agents_dir = REPO_ROOT / ".agents"
    assert (agents_dir / "../scripts/hooks/verify_before_stop.py").resolve() == VERIFY_BEFORE_STOP

    pre_matchers = [entry["matcher"] for entry in hooks["PreToolUse"]]
    assert any("write_file" in m and "edit_file" in m for m in pre_matchers)


@pytest.mark.parametrize(
    "payload",
    [
        {"tool_name": "read_file", "tool_input": {"Path": ".git/HEAD"}},
        {"tool_name": "read_file", "tool_input": {"Path": r".GIT\logs\HEAD"}},
        {"tool_name": "read_file", "tool_input": {"Path": ".git/index"}},
        {"tool_name": "read_file", "tool_input": {"Path": ".envrc"}},
        {"tool_name": "read_file", "tool_input": {"Path": ".Env."}},
        {"tool_name": "read_file", "tool_input": {"Path": ".ssh/config"}},
        {"tool_name": "read_file", "tool_input": {"Path": r"C:\Users\hp\.SSH\id_ed25519"}},
        {"tool_name": "read_file", "tool_input": {"Path": ".aws/credentials"}},
        {"tool_name": "read_file", "tool_input": {"Path": "secrets/api_key.txt"}},
        {"tool_name": "read_file", "tool_input": {"Path": "SECRETS/token.json"}},
        {"tool_name": "read_file", "tool_input": {"Path": "data/sushi.db"}},
        {"tool_name": "read_file", "tool_input": {"Path": "DATA/sushi.db-wal"}},
        {"tool_name": "read_file", "tool_input": {"Path": "data/USER.md"}},
        {"tool_name": "read_file", "tool_input": {"Path": "certs/client.PFX"}},
        {"tool_name": "read_file", "tool_input": {"Path": "certs/server.P12"}},
        {"tool_name": "read_file", "tool_input": {"Path": "secrets.JSON"}},
        {"tool_name": "read_file", "tool_input": {"Path": ".npmrc"}},
        {"tool_name": "read_file", "tool_input": {"Path": ".pypirc"}},
        {"tool_name": "write_file", "tool_input": {"Path": "config/SOUL.md"}},
        {"tool_name": "edit_file", "tool_input": {"Path": "skills/custom/SKILL.md"}},
        {"tool_name": "write_file", "tool_input": {"Path": r"D:\sushi-v1-archive\foo.py"}},
        {"tool_name": "run_command", "tool_input": {"CommandLine": "cat .git/HEAD"}},
        {"tool_name": "run_command", "tool_input": {"CommandLine": "type .SSH\\config"}},
        {
            "tool_name": "run_command",
            "tool_input": {"CommandLine": r"Remove-Item D:\sushi-v1-archive\x"},
        },
    ],
)
def test_block_secrets_blocks_git_dir_protected_prefixes_and_case_variants(
    payload: dict[str, object],
) -> None:
    res = _run_hook(BLOCK_SECRETS, stdin_text=json.dumps(payload))
    assert res.returncode != 0
    assert "block_secrets:" in res.stderr
    assert "Traceback" not in res.stderr


@pytest.mark.parametrize(
    "payload",
    [
        {"tool_name": "read_file", "tool_input": {"Path": "config/SOUL.md"}},
        {"tool_name": "read_file", "tool_input": {"Path": "config/USER.md.template"}},
        {
            "tool_name": "read_file",
            "tool_input": {"Path": ".claude/skills/vertical-slice-build/SKILL.md"},
        },
        {"tool_name": "read_file", "tool_input": {"Path": ".gitignore"}},
        {"tool_name": "read_file", "tool_input": {"Path": ".github/workflows/ci.yml"}},
        {"tool_name": "run_command", "tool_input": {"CommandLine": "git status"}},
        {"tool_name": "run_command", "tool_input": {"CommandLine": "git diff config/SOUL.md"}},
    ],
)
def test_block_secrets_preserves_safe_config_gitignore_and_skill_reads(
    payload: dict[str, object],
) -> None:
    res = _run_hook(BLOCK_SECRETS, stdin_text=json.dumps(payload))
    assert res.returncode == 0, res.stderr


def test_fast_lint_resolves_relative_path_from_agents_hook_cwd() -> None:
    """When invoked from .agents/, fast_lint resolves repo-relative .py paths against REPO_ROOT."""
    env = dict(os.environ)
    env.setdefault("NO_PROXY", "127.0.0.1,localhost")
    rel_clean = "scripts/hooks/fast_lint.py"
    res = subprocess.run(
        [sys.executable, str(FAST_LINT)],
        cwd=REPO_ROOT / ".agents",
        input=json.dumps({"tool_name": "edit_file", "tool_input": {"Path": rel_clean}}),
        text=True,
        capture_output=True,
        env=env,
        shell=False,
        check=False,
    )
    assert res.returncode == 0, res.stderr

    probe_rel = ".pytest_fast_lint_probe.py"
    probe_abs = REPO_ROOT / probe_rel
    probe_abs.write_text("import os\n\nx = 1\n", encoding="utf-8")
    try:
        bad_res = subprocess.run(
            [sys.executable, str(FAST_LINT)],
            cwd=REPO_ROOT / ".agents",
            input=json.dumps({"tool_name": "edit_file", "tool_input": {"Path": probe_rel}}),
            text=True,
            capture_output=True,
            env=env,
            shell=False,
            check=False,
        )
        assert bad_res.returncode != 0
        assert "F401" in (bad_res.stdout + bad_res.stderr)
    finally:
        probe_abs.unlink(missing_ok=True)


def test_audit_harness_budget_passes_and_validates_skills() -> None:
    audit_script = REPO_ROOT / "scripts" / "audit_harness_budget.py"
    res = _run_hook(audit_script)
    assert res.returncode == 0, res.stderr
    assert "AGENTS.md lines:" in res.stdout
    assert "20,000" in res.stdout or "20000" in res.stdout

    for skill_name in ("harness-ablation-audit", "vertical-slice-build", "headless-batch-loop"):
        claude_skill = REPO_ROOT / ".claude" / "skills" / skill_name / "SKILL.md"
        agents_skill = REPO_ROOT / ".agents" / "skills" / skill_name / "SKILL.md"
        assert claude_skill.is_file()
        assert agents_skill.is_file()
        text = claude_skill.read_text(encoding="utf-8")
        assert text == agents_skill.read_text(encoding="utf-8")
        assert "disable-model-invocation: true" in text
        assert "don't use" in text.lower()


@pytest.mark.parametrize(
    "payload",
    [
        {"tool_name": "write_file", "tool_input": {"path": "tests/../config/SOUL.md"}},
        {"tool_name": "edit_file", "tool_input": {"TargetFile": "./src/../skills/custom/SKILL.md"}},
        {"tool_name": "write_file", "tool_input": {"path": "docs/../data/memory.txt"}},
        {
            "tool_name": "run_command",
            "tool_input": {"CommandLine": "python -c 'open(id_rsa).read()'"},
        },
        {"tool_name": "run_command", "tool_input": {"CommandLine": "echo [credentials.json]"}},
        {
            "tool_name": "run_command",
            "tool_input": {"CommandLine": r"echo hack > D:\sushi-v1-archive\leak.txt"},
        },
        {
            "tool_name": "run_command",
            "tool_input": {"CommandLine": r"Copy-Item foo.txt D:\sushi-v1-archive\foo.txt"},
        },
    ],
)
def test_block_secrets_blocks_traversal_redirection_and_bracketed_names(
    payload: dict[str, object],
) -> None:
    res = _run_hook(BLOCK_SECRETS, stdin_text=json.dumps(payload))
    assert res.returncode == 2, f"Expected exit 2 for {payload}, got {res.returncode}"


def test_block_secrets_allows_safe_redirection_outside_archive() -> None:
    payload = {"tool_name": "run_command", "tool_input": {"CommandLine": "echo ok > scratch.txt"}}
    res = _run_hook(BLOCK_SECRETS, stdin_text=json.dumps(payload))
    assert res.returncode == 0, res.stderr


@pytest.mark.parametrize(
    "payload",
    [
        {"tool_name": "write_file", "tool_input": {"Path": "MEMORY.md"}},
        {"tool_name": "edit_file", "tool_input": {"TargetFile": "AGENTS.md"}},
        {"tool_name": "write_file", "tool_input": {"path": "CLAUDE.md"}},
        {"tool_name": "edit_file", "tool_input": {"TargetFile": "docs/../MEMORY.md"}},
        {"tool_name": "write_file", "tool_input": {"Path": "nested/AGENTS.md"}},
    ],
)
def test_block_secrets_blocks_immutable_governance_files(payload: dict[str, object]) -> None:
    res = _run_hook(BLOCK_SECRETS, stdin_text=json.dumps(payload))
    assert res.returncode == 2, f"Expected exit 2 for {payload}, got {res.returncode}"



