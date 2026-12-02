"""Red-first TDD tests for Phase 5 Slice 2: Hygiene Templates, Lessons Archival & Budget Audit."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
AUDIT_SCRIPT = REPO_ROOT / "scripts" / "audit_harness_budget.py"
HYGIENE_DIR = REPO_ROOT / "prompts" / "hygiene"
HYGIENE_FILES = (
    "daily_dead_code.md",
    "daily_expired_flags.md",
    "daily_missing_tests.md",
    "daily_stale_worktrees.md",
    "weekly_retro_ablation.md",
)


def _seed_minimal_repo(root: Path, *, agents_lines: int = 10, lessons_lines: int = 10) -> None:
    agents_text = "\n".join(f"rule {i}" for i in range(agents_lines)) + "\n"
    (root / "AGENTS.md").write_text(agents_text, encoding="utf-8")
    (root / "CLAUDE.md").write_text(agents_text, encoding="utf-8")
    (root / "lessons.md").write_text(
        "\n".join(f"- lesson {i}" for i in range(lessons_lines)) + "\n",
        encoding="utf-8",
    )
    (root / ".claude" / "rules").mkdir(parents=True, exist_ok=True)
    (root / ".agents" / "skills").mkdir(parents=True, exist_ok=True)
    (root / ".agents" / "hooks.json").write_text("{}", encoding="utf-8")


def _run_audit(repo_root: Path, *extra_args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(AUDIT_SCRIPT), "--repo-root", str(repo_root), *extra_args],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        shell=False,
        check=False,
    )


def test_lessons_md_under_budget_and_archive_exists() -> None:
    """Active lessons.md stays <= 200 lines and <= 25 KB with Phase 1A-2 archived."""
    lessons_path = REPO_ROOT / "lessons.md"
    archive_path = REPO_ROOT / "docs" / "lessons_archive.md"

    assert lessons_path.is_file()
    assert archive_path.is_file()

    lessons_bytes = lessons_path.read_bytes()
    lessons_text = lessons_bytes.decode("utf-8")
    assert len(lessons_text.splitlines()) <= 200
    assert len(lessons_bytes) <= 25 * 1024
    assert "sushi-v1-archive" in lessons_text
    assert "lessons_archive.md" in lessons_text

    archive_text = archive_path.read_text(encoding="utf-8")
    assert "Phase 1A" in archive_text
    assert "Phase 2" in archive_text


def test_audit_harness_budget_enforces_lessons_lines_and_bytes(tmp_path: Path) -> None:
    """audit_harness_budget.py fails when lessons.md > 200 lines or > 25 KB."""
    _seed_minimal_repo(tmp_path, agents_lines=10, lessons_lines=10)
    ok_res = _run_audit(tmp_path)
    assert ok_res.returncode == 0, ok_res.stderr

    # Exceed 200 lines
    (tmp_path / "lessons.md").write_text(
        "\n".join(f"- line {i}" for i in range(201)) + "\n",
        encoding="utf-8",
    )
    over_lines = _run_audit(tmp_path)
    assert over_lines.returncode != 0
    assert "lessons.md" in over_lines.stderr

    # Under 200 lines, but > 25 KB (25,600 bytes)
    (tmp_path / "lessons.md").write_text(
        "\n".join(("X" * 300) for _ in range(90)) + "\n",
        encoding="utf-8",
    )
    over_bytes = _run_audit(tmp_path)
    assert over_bytes.returncode != 0
    assert "lessons.md" in over_bytes.stderr


def test_audit_harness_budget_enforces_agents_parity_and_20k_token_cap(tmp_path: Path) -> None:
    """audit_harness_budget.py fails on AGENTS.md >= 60 lines, parity drift, or >= 20k tokens."""
    # >= 60 lines AGENTS.md
    _seed_minimal_repo(tmp_path, agents_lines=60)
    res_60 = _run_audit(tmp_path)
    assert res_60.returncode != 0
    assert "AGENTS.md" in res_60.stderr

    # Parity drift between AGENTS.md and CLAUDE.md
    _seed_minimal_repo(tmp_path, agents_lines=10)
    (tmp_path / "CLAUDE.md").write_text("drifted\n", encoding="utf-8")
    res_parity = _run_audit(tmp_path)
    assert res_parity.returncode != 0
    assert "CLAUDE.md" in res_parity.stderr

    # >= 20,000 tokens in .claude/rules
    _seed_minimal_repo(tmp_path, agents_lines=10)
    (tmp_path / ".claude" / "rules" / "bloat.md").write_text("A" * 80_000, encoding="utf-8")
    res_tok = _run_audit(tmp_path)
    assert res_tok.returncode != 0
    assert "20000" in res_tok.stderr or "20,000" in res_tok.stderr


def test_audit_harness_budget_detects_stale_sushi_worktrees(tmp_path: Path) -> None:
    """audit_harness_budget.py inspects and reports stale .sushi/worktrees/ entries."""
    _seed_minimal_repo(tmp_path, agents_lines=10, lessons_lines=10)
    stale_dir = tmp_path / ".sushi" / "worktrees" / "batch-old" / "target-1"
    stale_dir.mkdir(parents=True)

    res_warn = _run_audit(tmp_path)
    assert res_warn.returncode == 0
    assert ".sushi/worktrees/" in res_warn.stdout
    assert "batch-old/target-1" in res_warn.stdout

    res_strict = _run_audit(tmp_path, "--fail-on-stale-worktrees")
    assert res_strict.returncode != 0
    assert "stale" in res_strict.stderr.lower()


@pytest.mark.parametrize("filename", HYGIENE_FILES)
def test_hygiene_templates_exist_concise_and_pr_only(filename: str) -> None:
    """All 5 hygiene templates exist, stay concise/tool-agnostic, and forbid pushes to main."""
    path = HYGIENE_DIR / filename
    assert path.is_file(), f"Missing hygiene template: {path}"
    text = path.read_text(encoding="utf-8").strip()
    lines = [line for line in text.splitlines() if line.strip()]
    assert 1 <= len(lines) <= 3, f"{filename} must remain concise (got {len(lines)} lines)"
    lower = text.lower()
    assert "hygiene/" in text
    assert "main" in lower and ("never" in lower or "do not" in lower or "forbid" in lower)
    assert "--dangerously-skip-permissions" not in lower
    assert "--mode auto" not in lower
    if filename == "daily_stale_worktrees.md":
        assert ".sushi/worktrees/" in text
        assert "only" in lower or "strictly" in lower


def test_headless_batch_skill_docs_valid_paths_and_forbid_auto_and_main_push() -> None:
    """F-13: Mirrored headless-batch-loop skills avoid stale paths, --mode auto, and main push."""
    claude_path = REPO_ROOT / ".claude" / "skills" / "headless-batch-loop" / "SKILL.md"
    agent_path = REPO_ROOT / ".agents" / "skills" / "headless-batch-loop" / "SKILL.md"
    claude_skill = claude_path.read_text(encoding="utf-8")
    agent_skill = agent_path.read_text(encoding="utf-8")
    assert claude_skill == agent_skill
    assert "batch_contract.md" not in claude_skill
    assert "outside an ephemeral" not in claude_skill.lower()
    assert "never" in claude_skill.lower() and "main" in claude_skill.lower()
    assert "prompts/batch/default_target.md" in claude_skill or "sushi batch" in claude_skill

