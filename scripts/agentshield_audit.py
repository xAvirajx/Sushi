"""Deterministic stdlib-only AgentShield security, hygiene & v1.0.0 release audit."""

from __future__ import annotations

import argparse
import ast
import json
import re
import subprocess
import sys
import tomllib
from collections.abc import Sequence
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.audit_harness_budget import (  # noqa: E402
    AGENTS_MAX_LINES,
    ANTIGRAVITY_TOKEN_GUARDRAIL,
    LESSONS_MAX_BYTES,
    LESSONS_MAX_LINES,
    _estimate_tokens,
    _find_stale_worktrees,
    _parse_frontmatter,
)

_SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("Google API key", re.compile(r"\bAIza[0-9A-Za-z_-]{20,}\b")),
    ("Groq API key", re.compile(r"\bgsk_[0-9A-Za-z_]{16,}\b")),
    ("OpenRouter API key", re.compile(r"\bsk-or-v1-[0-9A-Za-z]{20,}\b")),
    ("NVIDIA NIM API key", re.compile(r"\bnvapi-[0-9A-Za-z_-]{20,}\b")),
    ("Generic sk- token", re.compile(r"\bsk-[0-9A-Za-z]{32,}\b")),
    ("Bedrock bearer token", re.compile(r"\bABSK[A-Za-z0-9+/=]{20,}\b")),
    (
        "Private key block",
        re.compile(r"-----BEGIN (?:RSA |EC |DSA |OPENSSH )?PRIVATE KEY-----"),
    ),
)
_TEXT_EXTS = frozenset(
    {".py", ".ts", ".js", ".json", ".md", ".toml", ".ps1", ".sh", ".yml", ".yaml", ".sql"}
)
_SKIP_DIRS = frozenset(
    {".git", ".venv", "node_modules", "__pycache__", ".mypy_cache", ".pytest_cache", ".sushi"}
)
_REQUIRED_CLI_CMDS = (
    "sushi start",
    "sushi status",
    "sushi watchdog",
    "sushi mic-test",
    "sushi batch",
)
_KNOWN_TEST_FIXTURE_TOKENS = frozenset(
    {"AIzaSyPhase4VerifySecretKey", "gsk_phase4VerifyGroqKey123"}
)


def _iter_scannable_files(repo_root: Path) -> list[Path]:
    """Return tracked/non-test files to scan for secrets without touching .env or tests/."""
    if (repo_root / ".git").exists():
        proc = subprocess.run(
            ["git", "-C", str(repo_root), "ls-files"],
            shell=False,
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode == 0:
            files: list[Path] = []
            for raw in proc.stdout.splitlines():
                rel = raw.strip()
                if not rel:
                    continue
                p = repo_root / rel
                if p.is_file():
                    files.append(p)
            return files

    collected: list[Path] = []
    for path in repo_root.rglob("*"):
        if not path.is_file():
            continue
        rel_parts = path.relative_to(repo_root).parts
        if any(part in _SKIP_DIRS for part in rel_parts):
            continue
        collected.append(path)
    return collected


def _check_secrets(repo_root: Path) -> list[str]:
    issues: list[str] = []
    for file_path in _iter_scannable_files(repo_root):
        rel = file_path.relative_to(repo_root)
        rel_posix = rel.as_posix()
        name_lower = file_path.name.lower()

        if (name_lower == ".env" or name_lower.startswith(".env.")) and (
            name_lower != ".env.example"
        ):
            issues.append(f"Tracked secret env file detected: {rel_posix}")
            continue

        if rel.parts and (
            rel.parts[0] in {"tests", "docs"} or rel.parts[:2] == ("relay", "tests")
        ):
            continue
        if file_path.suffix.lower() not in _TEXT_EXTS:
            continue
        try:
            content = file_path.read_text(encoding="utf-8", errors="ignore")
        except OSError as exc:
            issues.append(f"Unreadable file {rel_posix}: {exc}")
            continue
        for label, pattern in _SECRET_PATTERNS:
            for match in pattern.finditer(content):
                if match.group(0) not in _KNOWN_TEST_FIXTURE_TOKENS:
                    issues.append(f"Potential secret token ({label}) detected in {rel_posix}")
                    break
    return issues


def _check_shell_false_ast(repo_root: Path) -> list[str]:
    issues: list[str] = []
    for folder in ("src", "scripts"):
        root_dir = repo_root / folder
        if not root_dir.is_dir():
            continue
        for py_file in root_dir.rglob("*.py"):
            rel_posix = py_file.relative_to(repo_root).as_posix()
            try:
                tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            except (OSError, SyntaxError) as exc:
                issues.append(f"AST parse failure in {rel_posix}: {exc}")
                continue
            for node in ast.walk(tree):
                if isinstance(node, ast.Call):
                    for kw in node.keywords:
                        if (
                            kw.arg == "shell"
                            and isinstance(kw.value, ast.Constant)
                            and kw.value.value is True
                        ):
                            issues.append(f"Forbidden shell=True call in {rel_posix}:{node.lineno}")
                    if isinstance(node.func, ast.Attribute) and node.func.attr in {
                        "create_subprocess_shell",
                        "system",
                    }:
                        issues.append(
                            f"Forbidden shell execution ({node.func.attr}) in "
                            f"{rel_posix}:{node.lineno}"
                        )
    return issues


def _check_hooks_and_permissions(repo_root: Path) -> list[str]:
    issues: list[str] = []
    hooks_path = repo_root / ".agents" / "hooks.json"
    if not hooks_path.is_file():
        issues.append("Missing .agents/hooks.json lifecycle hooks configuration.")
    else:
        raw_hooks = hooks_path.read_text(encoding="utf-8")
        try:
            json.loads(raw_hooks)
        except ValueError as exc:
            issues.append(f"Invalid JSON in .agents/hooks.json: {exc}")
        for required_hook in ("block_secrets.py", "fast_lint.py", "verify_before_stop.py"):
            if required_hook not in raw_hooks:
                issues.append(f"Missing required hook '{required_hook}' in .agents/hooks.json.")

    config_py = repo_root / "src" / "sushi" / "core" / "config.py"
    if config_py.is_file():
        cfg_text = config_py.read_text(encoding="utf-8")
        if "skills_write_approval: bool = True" not in cfg_text:
            issues.append("Locked default skills_write_approval=True missing in config.py.")
        if "memory_write_approval: bool = True" not in cfg_text:
            issues.append("Locked default memory_write_approval=True missing in config.py.")
        if 'agy_backend: str = "cli"' not in cfg_text:
            issues.append("Default agy_backend='cli' lock missing in config.py.")
    return issues


def _check_harness_budget(repo_root: Path) -> list[str]:
    issues: list[str] = []
    agents_path = repo_root / "AGENTS.md"
    claude_path = repo_root / "CLAUDE.md"
    if not agents_path.is_file():
        issues.append("Missing AGENTS.md")
        agents_text = ""
    else:
        agents_text = agents_path.read_text(encoding="utf-8")
        agents_lines = len(agents_text.splitlines())
        if agents_lines >= AGENTS_MAX_LINES:
            issues.append(
                f"AGENTS.md has {agents_lines} lines (budget requires < {AGENTS_MAX_LINES})."
            )
    if not claude_path.is_file() or claude_path.read_text(encoding="utf-8") != agents_text:
        issues.append("CLAUDE.md is missing or out of parity with AGENTS.md.")

    lessons_path = repo_root / "lessons.md"
    if not lessons_path.is_file():
        issues.append("Missing lessons.md")
    else:
        raw_lessons = lessons_path.read_bytes()
        if len(raw_lessons.decode("utf-8").splitlines()) > LESSONS_MAX_LINES:
            issues.append(f"lessons.md exceeds {LESSONS_MAX_LINES} lines.")
        if len(raw_lessons) > LESSONS_MAX_BYTES:
            issues.append(f"lessons.md exceeds {LESSONS_MAX_BYTES} bytes.")

    rules_chars = 0
    rules_dir = repo_root / ".claude" / "rules"
    if rules_dir.is_dir():
        for rf in rules_dir.glob("*.md"):
            rules_chars += len(rf.read_text(encoding="utf-8"))

    fm_chars = 0
    for skill_root in (repo_root / ".claude" / "skills", repo_root / ".agents" / "skills"):
        if skill_root.is_dir():
            for sm in skill_root.glob("*/SKILL.md"):
                _, raw_fm, _ = _parse_frontmatter(sm.read_text(encoding="utf-8"))
                fm_chars += len(raw_fm)

    hooks_path = repo_root / ".agents" / "hooks.json"
    hooks_chars = len(hooks_path.read_text(encoding="utf-8")) if hooks_path.is_file() else 0
    total_tok = _estimate_tokens(len(agents_text) + fm_chars + hooks_chars + rules_chars)
    if total_tok >= ANTIGRAVITY_TOKEN_GUARDRAIL:
        issues.append(
            f"Harness customization token budget exceeded: {total_tok} >= "
            f"{ANTIGRAVITY_TOKEN_GUARDRAIL}."
        )

    stale = _find_stale_worktrees(repo_root)
    if stale:
        issues.append(f"Stale .sushi/worktrees/ entries present: {', '.join(stale)}")
    return issues


def _check_release_metadata(repo_root: Path) -> list[str]:
    issues: list[str] = []
    lic_path = repo_root / "LICENSE"
    if not lic_path.is_file():
        issues.append("Missing MIT LICENSE file.")
    else:
        lic_text = lic_path.read_text(encoding="utf-8")
        if (
            "MIT License" not in lic_text
            or "Permission is hereby granted, free of charge" not in lic_text
        ):
            issues.append("LICENSE must contain standard MIT License text.")

    pyproject_path = repo_root / "pyproject.toml"
    if not pyproject_path.is_file():
        issues.append("Missing pyproject.toml")
    else:
        try:
            data = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
            version = str(data.get("project", {}).get("version", ""))
        except (OSError, tomllib.TOMLDecodeError) as exc:
            issues.append(f"Failed parsing pyproject.toml: {exc}")
            version = ""
        if version != "1.0.0":
            issues.append(f"pyproject.toml project.version is '{version}' (expected '1.0.0').")

    readme_path = repo_root / "README.md"
    if not readme_path.is_file():
        issues.append("Missing README.md")
    else:
        readme_text = readme_path.read_text(encoding="utf-8")
        for cmd in _REQUIRED_CLI_CMDS:
            if cmd not in readme_text:
                issues.append(f"README.md missing documented CLI command '{cmd}'.")
    return issues


def run_audit(repo_root: Path = REPO_ROOT) -> list[str]:
    """Run all AgentShield release checks and return a list of violation descriptions."""
    root = repo_root.expanduser().resolve()
    issues: list[str] = []
    issues.extend(_check_secrets(root))
    issues.extend(_check_shell_false_ast(root))
    issues.extend(_check_hooks_and_permissions(root))
    issues.extend(_check_harness_budget(root))
    issues.extend(_check_release_metadata(root))
    return issues


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run deterministic AgentShield security, hygiene, and v1.0.0 audit."
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=REPO_ROOT,
        help="Target repository root to audit.",
    )
    parser.add_argument("--json", action="store_true", help="Emit JSON output.")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Execute AgentShield audit and return 0 on pass or 1 on any violation."""
    args = _build_parser().parse_args(list(argv) if argv is not None else None)
    issues = run_audit(args.repo_root)
    if args.json:
        print(json.dumps({"passed": len(issues) == 0, "issues": issues}, indent=2))
    else:
        if issues:
            for item in issues:
                print(f"[agentshield] FAIL: {item}", file=sys.stderr)
        else:
            print("[agentshield] ALL SECURITY, HYGIENE & v1.0.0 CHECKS PASSED.")
    return 0 if not issues else 1


if __name__ == "__main__":
    raise SystemExit(main())
