"""Red-first TDD tests for Phase 5 Slice 4: AgentShield Audit, verify_phase5 & v1.0.0."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent


def _load_script(
    name: str, filename: str, monkeypatch: pytest.MonkeyPatch | None = None
) -> object:
    script = REPO_ROOT / "scripts" / filename
    assert script.is_file(), f"scripts/{filename} does not exist"
    spec = importlib.util.spec_from_file_location(name, script)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    if monkeypatch is not None:
        monkeypatch.setitem(sys.modules, name, mod)
        spec.loader.exec_module(mod)
        return mod
    had_prev = name in sys.modules
    prev = sys.modules.get(name)
    sys.modules[name] = mod
    try:
        spec.loader.exec_module(mod)
    finally:
        if had_prev and prev is not None:
            sys.modules[name] = prev
        else:
            sys.modules.pop(name, None)
    return mod


def _seed_clean_release_repo(root: Path) -> None:
    (root / "src" / "sushi" / "core").mkdir(parents=True, exist_ok=True)
    (root / "scripts" / "hooks").mkdir(parents=True, exist_ok=True)
    (root / ".agents" / "skills").mkdir(parents=True, exist_ok=True)
    (root / ".claude" / "rules").mkdir(parents=True, exist_ok=True)

    agents = "# Rules\n- Keep lean\n"
    (root / "AGENTS.md").write_text(agents, encoding="utf-8")
    (root / "CLAUDE.md").write_text(agents, encoding="utf-8")
    (root / "lessons.md").write_text("# Lessons\n- Verified\n", encoding="utf-8")
    (root / "LICENSE").write_text(
        "MIT License\n\n"
        "Permission is hereby granted, free of charge, to any person obtaining a copy",
        encoding="utf-8",
    )
    (root / "pyproject.toml").write_text(
        '[project]\nname = "sushi"\nversion = "2.0.0"\n',
        encoding="utf-8",
    )
    (root / "README.md").write_text(
        "# Sushi\nsushi start\nsushi status\nsushi watchdog\nsushi mic-test\nsushi batch\n",
        encoding="utf-8",
    )
    (root / "src" / "sushi" / "core" / "config.py").write_text(
        'skills_write_approval: bool = True\nmemory_write_approval: bool = True\n'
        'agy_backend: str = "cli"\n',
        encoding="utf-8",
    )
    (root / ".agents" / "hooks.json").write_text(
        json.dumps(
            {
                "hooks": {
                    "PreToolUse": [{"command": "python scripts/hooks/block_secrets.py"}],
                    "PostToolUse": [{"command": "python scripts/hooks/fast_lint.py"}],
                    "Stop": [{"command": "python scripts/hooks/verify_before_stop.py"}],
                }
            }
        ),
        encoding="utf-8",
    )


def test_agentshield_audit_detects_secrets_shell_true_license_version_and_budget(
    tmp_path: Path,
) -> None:
    """agentshield_audit.py catches token leaks, shell=True AST, missing LICENSE, and bad ver."""
    mod = _load_script("agentshield_audit", "agentshield_audit.py")

    # 1. Clean synthetic repo passes
    clean_repo = tmp_path / "clean"
    _seed_clean_release_repo(clean_repo)
    assert mod.run_audit(clean_repo) == []

    # 2. Leaked token in src/ fails
    leak_repo = tmp_path / "leak"
    _seed_clean_release_repo(leak_repo)
    (leak_repo / "src" / "sushi" / "leak.py").write_text(
        'KEY = "AIzaSyFakeRealLookingLeakSecret1234567890"\n',
        encoding="utf-8",
    )
    leak_issues = mod.run_audit(leak_repo)
    assert any("secret" in i.lower() or "token" in i.lower() for i in leak_issues)

    # 3. shell=True / create_subprocess_shell AST fails
    shell_repo = tmp_path / "shell_bad"
    _seed_clean_release_repo(shell_repo)
    (shell_repo / "src" / "sushi" / "bad_sub.py").write_text(
        "import subprocess\nsubprocess.run(['echo', 'hi'], shell=True)\n",
        encoding="utf-8",
    )
    shell_issues = mod.run_audit(shell_repo)
    assert any("shell" in i.lower() for i in shell_issues)

    # 4. Missing MIT LICENSE fails
    no_lic = tmp_path / "no_lic"
    _seed_clean_release_repo(no_lic)
    (no_lic / "LICENSE").unlink()
    lic_issues = mod.run_audit(no_lic)
    assert any("license" in i.lower() for i in lic_issues)

    # 5. Non-1.0.0 version fails
    bad_ver = tmp_path / "bad_ver"
    _seed_clean_release_repo(bad_ver)
    (bad_ver / "pyproject.toml").write_text(
        '[project]\nname = "sushi"\nversion = "0.1.0"\n',
        encoding="utf-8",
    )
    ver_issues = mod.run_audit(bad_ver)
    assert any("2.0.0" in i for i in ver_issues)

    # 6. Harness budget violation (>= 60 lines AGENTS.md) fails
    bloat_repo = tmp_path / "bloat"
    _seed_clean_release_repo(bloat_repo)
    agents_bloat = "\n".join(f"rule {i}" for i in range(60)) + "\n"
    (bloat_repo / "AGENTS.md").write_text(agents_bloat, encoding="utf-8")
    (bloat_repo / "CLAUDE.md").write_text(agents_bloat, encoding="utf-8")
    budget_issues = mod.run_audit(bloat_repo)
    assert any("AGENTS.md" in i or "budget" in i.lower() for i in budget_issues)


def test_release_assets_and_live_agentshield_audit_pass() -> None:
    """Real repo has MIT LICENSE, v1.0.0 pyproject, aligned README, and passes agentshield."""
    mod = _load_script("agentshield_audit", "agentshield_audit.py")
    assert (REPO_ROOT / "LICENSE").is_file()
    assert "MIT License" in (REPO_ROOT / "LICENSE").read_text(encoding="utf-8")
    assert 'version = "2.0.0"' in (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")

    readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    for cmd in ("sushi start", "sushi status", "sushi watchdog", "sushi mic-test", "sushi batch"):
        assert cmd in readme

    issues = mod.run_audit(REPO_ROOT)
    assert issues == [], f"AgentShield audit reported issues: {issues}"

    proc = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts" / "agentshield_audit.py")],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        shell=False,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr


def test_verify_phase5_cli_flags_env_guards_and_offline_gates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """verify_phase5.py enforces NO_PROXY, trust_env=False, >=85% cov, <50ms, <=1024MB, batch."""
    mod = _load_script("verify_phase5", "verify_phase5.py")

    args_default = mod.parse_args([])
    assert args_default.live is False
    assert args_default.live_sdk_bench is False
    assert args_default.skip_suite is False

    args_all = mod.parse_args(["--live", "--live-sdk-bench", "--skip-suite"])
    assert args_all.live is True
    assert args_all.live_sdk_bench is True
    assert args_all.skip_suite is True

    monkeypatch.setenv("NO_PROXY", "10.0.0.2")
    env = mod._subprocess_env()
    assert "127.0.0.1" in env["NO_PROXY"]
    assert "localhost" in env["NO_PROXY"]
    assert env["no_proxy"] == env["NO_PROXY"]

    src_text = (REPO_ROOT / "scripts" / "verify_phase5.py").read_text(encoding="utf-8")
    assert "trust_env=False" in src_text
    assert "--cov-fail-under=85" in src_text

    # Must catch pytest-cov failure string even if exit code is 0
    with monkeypatch.context() as mp:
        mp.setattr(
            mod.subprocess,
            "run",
            lambda *_a, **_kw: SimpleNamespace(
                returncode=0,
                stdout="FAIL Required test coverage of 85% not reached.\n",
                stderr="",
            ),
        )
        with pytest.raises(RuntimeError, match="coverage|failed"):
            mod._run_cmd(["pytest"], label="cov-check")

    with pytest.raises(RuntimeError, match="50.0 ms"):
        mod._assert_fast_path_p99(50.2)
    with pytest.raises(RuntimeError, match="1024"):
        mod._assert_rss_bounds(1024.5)
    with pytest.raises(RuntimeError, match="1536"):
        mod._assert_rss_bounds(1536.5)

    # Real offline Phase 5 gates
    mod._check_no_torch_installed()
    p99_ms = mod._check_fast_path_benchmark()
    assert 0.0 <= p99_ms < 50.0
    mod._check_batch_dry_run_zero_soft_denials()
    mod._check_sdk_benchmark_status(require_sdk=False)
    rss_mb = mod._check_integrated_live_rss_mb()
    assert 0.0 < rss_mb <= 1024.0


def test_agentshield_scans_docs_and_catches_popen_bare_shell_and_nonfalse_shell(
    tmp_path: Path,
) -> None:
    """F-11: AgentShield scans docs/ for keys, tests/ for private keys, and catches os.popen."""
    mod = _load_script("agentshield_audit", "agentshield_audit.py")

    # 1. Real key in docs/ must fail
    docs_leak = tmp_path / "docs_leak"
    _seed_clean_release_repo(docs_leak)
    (docs_leak / "docs").mkdir()
    (docs_leak / "docs" / "leaked.md").write_text(
        "AIzaSyLeakedDocSecretKey1234567890\n", encoding="utf-8"
    )
    assert any("docs/leaked.md" in i for i in mod.run_audit(docs_leak))

    # 2. Private key block in tests/ must fail
    tests_pk = tmp_path / "tests_pk"
    _seed_clean_release_repo(tests_pk)
    (tests_pk / "tests").mkdir()
    (tests_pk / "tests" / "test_pk.py").write_text(
        "KEY = '-----BEGIN RSA " + "PRIVATE KEY-----'\n", encoding="utf-8"
    )
    assert any("tests/test_pk.py" in i for i in mod.run_audit(tests_pk))

    # 3. os.popen, bare create_subprocess_shell, and shell=1 must fail AST check
    for snippet in (
        "import os\nos.popen('whoami')\n",
        "from asyncio import create_subprocess_shell\ncreate_subprocess_shell('whoami')\n",
        "import subprocess\nsubprocess.run(['echo'], shell=1)\n",
    ):
        bad_ast = tmp_path / f"bad_ast_{abs(hash(snippet))}"
        _seed_clean_release_repo(bad_ast)
        (bad_ast / "src" / "sushi" / "evil.py").write_text(snippet, encoding="utf-8")
        assert any("shell" in i.lower() or "popen" in i.lower() for i in mod.run_audit(bad_ast))

