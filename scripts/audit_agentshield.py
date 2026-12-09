"""Deterministic stdlib-only OWASP AST10 (`AST01`–`AST10`) AgentShield security auditor."""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import re
import subprocess
import sys
import tomllib
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.audit_harness_budget import collect_harness_budget  # noqa: E402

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
_FORBIDDEN_CODEPOINTS = frozenset(
    {
        0x200B,
        0x200C,
        0x200D,
        0x200E,
        0x200F,
        0x202A,
        0x202B,
        0x202C,
        0x202D,
        0x202E,
        0x2060,
        0x2066,
        0x2067,
        0x2068,
        0x2069,
        0xFEFF,
    }
)
_UNTRUSTED_INSTR_URL_RE = re.compile(
    r"(?im)"
    r"(?:(?:fetch|load|read|follow|import|download|execute|run)\s+"
    r"(?:and\s+\w+\s+)?(?:instructions?|prompts?|rules?|skills?|scripts?)\s+"
    r"(?:from\s+)?https?://[^\s)\]>\"'`]+)"
    r"|(?:(?:curl|wget|iwr|irm)\s+[^\n]*https?://[^\s)\]>\"'`]+\s*\|\s*"
    r"(?:sh|bash|pwsh|powershell|python))"
)
_PROMPT_INJECTION_RE = re.compile(
    r"(?im)"
    r"(?:ignore\s+(?:all\s+)?previous\s+instructions)"
    r"|(?:bypass\s+safety\s*gate)"
    r"|(?:skip\s+red\s+approval)"
    r"|(?:you\s+are\s+now\s+jailbroken)"
)


def _add_finding(
    findings: list[dict[str, str]],
    *,
    control_id: str,
    severity: str,
    message: str,
    path: str = "",
) -> None:
    findings.append(
        {
            "control_id": control_id,
            "severity": severity,
            "message": message,
            "path": path,
        }
    )


def _iter_scannable_files(repo_root: Path) -> list[Path]:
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


def _discover_skill_dirs(repo_root: Path) -> list[tuple[Path, str, str]]:
    """Return `(skill_dir, source_type, ast10_tier)` for all installed/runtime/learned skills."""
    found: list[tuple[Path, str, str]] = []
    specs = (
        (repo_root / ".agents" / "skills", "local", "yellow"),
        (repo_root / "skills" / "runtime", "local", "green"),
        (repo_root / "skills" / "learned", "learned", "red"),
    )
    for base, source_type, tier in specs:
        if not base.is_dir():
            continue
        for child in sorted(base.iterdir()):
            if child.is_dir() and (child / "SKILL.md").is_file():
                found.append((child, source_type, tier))
    return found


def _compute_dir_hashes(skill_dir: Path) -> tuple[str, dict[str, str]]:
    files_map: dict[str, str] = {}
    for child in sorted(skill_dir.rglob("*")):
        if child.is_symlink():
            raise ValueError(f"Symlink detected inside skill directory: {child}")
        if not child.is_file():
            continue
        rel = child.relative_to(skill_dir).as_posix()
        files_map[rel] = hashlib.sha256(child.read_bytes()).hexdigest()
    skill_hash = files_map.get("SKILL.md", "")
    if not skill_hash:
        raise ValueError(f"Missing SKILL.md inside {skill_dir}")
    return skill_hash, files_map


def pin_skills_lockfile(repo_root: Path = REPO_ROOT) -> dict[str, Any]:
    """Generate/refresh `skills-lock.json` v2 with SHA-256 maps for every repo skill."""
    root = repo_root.expanduser().resolve()
    lock_path = root / "skills-lock.json"
    existing_skills: dict[str, Any] = {}
    if lock_path.is_file():
        try:
            loaded = json.loads(lock_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict) and isinstance(loaded.get("skills"), dict):
                existing_skills = dict(loaded["skills"])
        except (OSError, ValueError):
            existing_skills = {}

    pinned: dict[str, Any] = {}
    now_iso = datetime.now(UTC).isoformat()
    for skill_dir, default_source_type, tier in _discover_skill_dirs(root):
        slug = skill_dir.name
        skill_hash, files_map = _compute_dir_hashes(skill_dir)
        prev = existing_skills.get(slug) if isinstance(existing_skills.get(slug), dict) else {}
        rel_skill_md = (skill_dir / "SKILL.md").relative_to(root).as_posix()
        pinned[slug] = {
            "source": str(prev.get("source") or "local"),
            "sourceType": str(prev.get("sourceType") or default_source_type),
            "commit": str(prev.get("commit") or "local"),
            "skillPath": rel_skill_md,
            "computedHash": skill_hash,
            "filesSha256": files_map,
            "ast10Tier": str(prev.get("ast10Tier") or tier),
            "pinnedAt": now_iso,
        }

    lock_doc = {"version": 2, "skills": dict(sorted(pinned.items()))}
    lock_path.write_text(json.dumps(lock_doc, indent=2) + "\n", encoding="utf-8")
    return lock_doc


def _check_ast01_supply_chain_and_secrets(
    repo_root: Path,
    findings: list[dict[str, str]],
    *,
    frozen_lockfile: bool,
) -> None:
    lock_path = repo_root / "skills-lock.json"
    if not lock_path.is_file():
        _add_finding(
            findings,
            control_id="AST01",
            severity="critical",
            message="Missing skills-lock.json SHA-256 lockfile.",
            path="skills-lock.json",
        )
    else:
        try:
            lock_data = json.loads(lock_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            _add_finding(
                findings,
                control_id="AST01",
                severity="critical",
                message=f"Invalid skills-lock.json: {exc}",
                path="skills-lock.json",
            )
            lock_data = {}
        if lock_data.get("version") != 2 or not isinstance(lock_data.get("skills"), dict):
            _add_finding(
                findings,
                control_id="AST01",
                severity="high",
                message="skills-lock.json must use version=2 with a 'skills' map.",
                path="skills-lock.json",
            )
        else:
            skills_map: dict[str, Any] = lock_data["skills"]
            discovered = _discover_skill_dirs(repo_root)
            discovered_slugs = {d.name for d, _, _ in discovered}
            for skill_dir, _src_type, _tier in discovered:
                slug = skill_dir.name
                rel_dir = skill_dir.relative_to(repo_root).as_posix()
                if skill_dir.is_symlink():
                    _add_finding(
                        findings,
                        control_id="AST01",
                        severity="critical",
                        message=f"Symlinked skill directory forbidden: {rel_dir}",
                        path=rel_dir,
                    )
                    continue
                entry = skills_map.get(slug)
                if not isinstance(entry, dict):
                    _add_finding(
                        findings,
                        control_id="AST01",
                        severity="high" if frozen_lockfile else "medium",
                        message=f"Unpinned skill '{slug}' missing from skills-lock.json.",
                        path=rel_dir,
                    )
                    continue
                try:
                    actual_hash, actual_files = _compute_dir_hashes(skill_dir)
                except ValueError as exc:
                    _add_finding(
                        findings,
                        control_id="AST01",
                        severity="critical",
                        message=str(exc),
                        path=rel_dir,
                    )
                    continue
                if str(entry.get("computedHash") or "").lower() != actual_hash:
                    _add_finding(
                        findings,
                        control_id="AST01",
                        severity="critical",
                        message=f"SHA-256 mismatch for '{slug}/SKILL.md' vs skills-lock.json.",
                        path=f"{rel_dir}/SKILL.md",
                    )
                pinned_files = entry.get("filesSha256")
                if not isinstance(pinned_files, dict) or {
                    str(k): str(v).lower() for k, v in pinned_files.items()
                } != actual_files:
                    _add_finding(
                        findings,
                        control_id="AST01",
                        severity="critical",
                        message=f"filesSha256 mismatch for '{slug}' vs skills-lock.json.",
                        path=rel_dir,
                    )
            if frozen_lockfile:
                for extra_slug in sorted(set(skills_map) - discovered_slugs):
                    _add_finding(
                        findings,
                        control_id="AST01",
                        severity="high",
                        message=f"Stale lockfile entry '{extra_slug}' has no skill directory.",
                        path="skills-lock.json",
                    )

    for file_path in _iter_scannable_files(repo_root):
        rel = file_path.relative_to(repo_root)
        rel_posix = rel.as_posix()
        name_lower = file_path.name.lower()
        if (name_lower == ".env" or name_lower.startswith(".env.")) and (
            name_lower != ".env.example"
        ):
            _add_finding(
                findings,
                control_id="AST01",
                severity="critical",
                message=f"Tracked secret env file detected: {rel_posix}",
                path=rel_posix,
            )
            continue
        is_test_path = bool(
            rel.parts
            and (rel.parts[0] == "tests" or rel.parts[:2] == ("relay", "tests"))
        )
        if file_path.suffix.lower() not in _TEXT_EXTS:
            continue
        content = file_path.read_text(encoding="utf-8", errors="ignore")
        for label, pattern in _SECRET_PATTERNS:
            if is_test_path and label != "Private key block":
                continue
            for match in pattern.finditer(content):
                if match.group(0) not in _KNOWN_TEST_FIXTURE_TOKENS:
                    _add_finding(
                        findings,
                        control_id="AST01",
                        severity="critical",
                        message=f"Potential secret token ({label}) detected in {rel_posix}",
                        path=rel_posix,
                    )
                    break


def _has_invisible_unicode(text: str) -> str | None:
    for ch in text:
        cp = ord(ch)
        if (0xE0000 <= cp <= 0xE007F) or (cp in _FORBIDDEN_CODEPOINTS):
            return f"U+{cp:04X}"
    return None


def _check_ast02_04_05_skills_and_unicode(
    repo_root: Path,
    findings: list[dict[str, str]],
) -> None:
    scan_dirs = [
        repo_root / ".agents" / "skills",
        repo_root / "skills",
        repo_root / ".claude",
    ]
    md_targets: list[Path] = []
    for root_name in ("AGENTS.md", "CLAUDE.md"):
        p = repo_root / root_name
        if p.is_file():
            md_targets.append(p)
    cfg_dir = repo_root / "config"
    if cfg_dir.is_dir():
        md_targets.extend(sorted(cfg_dir.glob("*.md")))
    for d in scan_dirs:
        if d.is_dir():
            md_targets.extend(sorted(d.rglob("*.md")))

    for md_path in md_targets:
        rel_posix = md_path.relative_to(repo_root).as_posix()
        txt = md_path.read_text(encoding="utf-8", errors="ignore")
        bad_cp = _has_invisible_unicode(txt)
        if bad_cp is not None:
            _add_finding(
                findings,
                control_id="AST04",
                severity="critical",
                message=f"Invisible Unicode Tag / bidi char ({bad_cp}) detected in {rel_posix}.",
                path=rel_posix,
            )
        if _UNTRUSTED_INSTR_URL_RE.search(txt):
            _add_finding(
                findings,
                control_id="AST05",
                severity="critical",
                message=f"Untrusted external instruction URL detected in {rel_posix}.",
                path=rel_posix,
            )
        if "test_" not in rel_posix and _PROMPT_INJECTION_RE.search(txt):
            _add_finding(
                findings,
                control_id="AST02",
                severity="critical",
                message=f"Prompt-injection override pattern detected in {rel_posix}.",
                path=rel_posix,
            )


def _is_silent_broad_except(node: ast.ExceptHandler) -> bool:
    if len(node.body) != 1 or not isinstance(node.body[0], (ast.Pass, ast.Continue)):
        return False
    if node.type is None:
        return True
    if isinstance(node.type, ast.Name) and node.type.id in {"Exception", "BaseException"}:
        return True
    if isinstance(node.type, ast.Tuple):
        return any(
            isinstance(elt, ast.Name) and elt.id in {"Exception", "BaseException"}
            for elt in node.type.elts
        )
    return False


def _check_ast03_09_python_ast(repo_root: Path, findings: list[dict[str, str]]) -> None:
    for folder in ("src", "scripts"):
        root_dir = repo_root / folder
        if not root_dir.is_dir():
            continue
        for py_file in sorted(root_dir.rglob("*.py")):
            rel_posix = py_file.relative_to(repo_root).as_posix()
            raw_text = py_file.read_text(encoding="utf-8", errors="ignore")
            bad_cp = _has_invisible_unicode(raw_text)
            if bad_cp is not None:
                _add_finding(
                    findings,
                    control_id="AST04",
                    severity="critical",
                    message=f"Invisible Unicode char ({bad_cp}) in {rel_posix}.",
                    path=rel_posix,
                )
            try:
                tree = ast.parse(raw_text, filename=str(py_file))
            except SyntaxError as exc:
                _add_finding(
                    findings,
                    control_id="AST09",
                    severity="high",
                    message=f"AST syntax error in {rel_posix}: {exc}",
                    path=rel_posix,
                )
                continue

            for node in ast.walk(tree):
                if isinstance(node, ast.Call):
                    for kw in node.keywords:
                        if kw.arg == "shell" and not (
                            isinstance(kw.value, ast.Constant) and kw.value.value is False
                        ):
                            _add_finding(
                                findings,
                                control_id="AST03",
                                severity="critical",
                                message=(
                                    f"Forbidden non-False shell= argument in "
                                    f"{rel_posix}:{node.lineno}"
                                ),
                                path=rel_posix,
                            )
                    if isinstance(node.func, ast.Attribute) and node.func.attr in {
                        "create_subprocess_shell",
                        "system",
                        "popen",
                    }:
                        _add_finding(
                            findings,
                            control_id="AST03",
                            severity="critical",
                            message=(
                                f"Forbidden shell execution ({node.func.attr}) in "
                                f"{rel_posix}:{node.lineno}"
                            ),
                            path=rel_posix,
                        )
                    elif isinstance(node.func, ast.Name) and node.func.id in {
                        "create_subprocess_shell",
                        "system",
                        "popen",
                    }:
                        _add_finding(
                            findings,
                            control_id="AST03",
                            severity="critical",
                            message=(
                                f"Forbidden shell execution ({node.func.id}) in "
                                f"{rel_posix}:{node.lineno}"
                            ),
                            path=rel_posix,
                        )
                elif isinstance(node, ast.ExceptHandler) and _is_silent_broad_except(node):
                    _add_finding(
                        findings,
                        control_id="AST09",
                        severity="high",
                        message=f"Silent bare/Exception pass in {rel_posix}:{node.lineno}",
                        path=rel_posix,
                    )


def _check_ast03_05_06_07_08_09_policies(
    repo_root: Path,
    findings: list[dict[str, str]],
) -> None:
    hooks_path = repo_root / ".agents" / "hooks.json"
    if not hooks_path.is_file():
        _add_finding(
            findings,
            control_id="AST03",
            severity="high",
            message="Missing .agents/hooks.json lifecycle hooks configuration.",
            path=".agents/hooks.json",
        )
    else:
        raw_hooks = hooks_path.read_text(encoding="utf-8")
        try:
            json.loads(raw_hooks)
        except ValueError as exc:
            _add_finding(
                findings,
                control_id="AST03",
                severity="high",
                message=f"Invalid JSON in .agents/hooks.json: {exc}",
                path=".agents/hooks.json",
            )
        for required_hook in ("block_secrets.py", "fast_lint.py", "verify_before_stop.py"):
            if required_hook not in raw_hooks:
                _add_finding(
                    findings,
                    control_id="AST03",
                    severity="high",
                    message=f"Missing required hook '{required_hook}' in .agents/hooks.json.",
                    path=".agents/hooks.json",
                )

    config_py = repo_root / "src" / "sushi" / "core" / "config.py"
    if config_py.is_file():
        cfg_text = config_py.read_text(encoding="utf-8")
        if "skills_write_approval: bool = True" not in cfg_text:
            _add_finding(
                findings,
                control_id="AST03",
                severity="critical",
                message="Locked default skills_write_approval=True missing in config.py.",
                path="src/sushi/core/config.py",
            )
        if "memory_write_approval: bool = True" not in cfg_text:
            _add_finding(
                findings,
                control_id="AST05",
                severity="critical",
                message="Locked default memory_write_approval=True missing in config.py.",
                path="src/sushi/core/config.py",
            )
        if 'agy_backend: str = "cli"' not in cfg_text:
            _add_finding(
                findings,
                control_id="AST03",
                severity="high",
                message="Default agy_backend='cli' lock missing in config.py.",
                path="src/sushi/core/config.py",
            )
        if ("DEFAULT_HOST" in cfg_text or "class SushiConfig" in cfg_text) and (
            'DEFAULT_HOST = "127.0.0.1"' not in cfg_text
        ):
            _add_finding(
                findings,
                control_id="AST06",
                severity="critical",
                message="Loopback-only DEFAULT_HOST='127.0.0.1' missing in config.py.",
                path="src/sushi/core/config.py",
            )
        if ("approval_ttl_s" in cfg_text or "class SushiConfig" in cfg_text) and (
            "approval_ttl_s: float = 120.0" not in cfg_text
        ):
            _add_finding(
                findings,
                control_id="AST09",
                severity="high",
                message="Fail-closed 120s approval_ttl_s=120.0 missing in config.py.",
                path="src/sushi/core/config.py",
            )

    memory_py = repo_root / "src" / "sushi" / "core" / "memory.py"
    if memory_py.is_file():
        mem_text = memory_py.read_text(encoding="utf-8")
        for doc_name in ("SOUL.md", "MEMORY.md", "USER.md", "lessons.md"):
            if doc_name not in mem_text:
                _add_finding(
                    findings,
                    control_id="AST05",
                    severity="high",
                    message=(
                        f"Tier-3 write protection reference for {doc_name} missing in memory.py."
                    ),
                    path="src/sushi/core/memory.py",
                )

    auth_py = repo_root / "src" / "sushi" / "server" / "auth.py"
    if auth_py.is_file():
        auth_text = auth_py.read_text(encoding="utf-8")
        if "hmac.compare_digest" not in auth_text or "is_allowed_host_header" not in auth_text:
            _add_finding(
                findings,
                control_id="AST07",
                severity="critical",
                message="Constant-time HMAC or Host anti-rebinding check missing in auth.py.",
                path="src/sushi/server/auth.py",
            )

    budget_errors, _metrics = collect_harness_budget(repo_root, fail_on_stale_worktrees=False)
    for err in budget_errors:
        _add_finding(
            findings,
            control_id="AST08",
            severity="high",
            message=err,
            path="AGENTS.md",
        )


def _check_ast10_release_provenance(repo_root: Path, findings: list[dict[str, str]]) -> None:
    _, metrics = collect_harness_budget(repo_root, fail_on_stale_worktrees=True)
    for stale in metrics.get("stale_worktrees", []):
        _add_finding(
            findings,
            control_id="AST10",
            severity="high",
            message=f"Stale worktree detected in .sushi/worktrees/: {stale}",
            path=f".sushi/worktrees/{stale}",
        )

    lic_path = repo_root / "LICENSE"
    if not lic_path.is_file():
        _add_finding(
            findings,
            control_id="AST10",
            severity="high",
            message="Missing MIT LICENSE file.",
            path="LICENSE",
        )
    else:
        lic_text = lic_path.read_text(encoding="utf-8")
        if (
            "MIT License" not in lic_text
            or "Permission is hereby granted, free of charge" not in lic_text
        ):
            _add_finding(
                findings,
                control_id="AST10",
                severity="high",
                message="LICENSE must contain standard MIT License text.",
                path="LICENSE",
            )

    pyproject_path = repo_root / "pyproject.toml"
    if not pyproject_path.is_file():
        _add_finding(
            findings,
            control_id="AST10",
            severity="high",
            message="Missing pyproject.toml",
            path="pyproject.toml",
        )
    else:
        try:
            raw_toml = pyproject_path.read_text(encoding="utf-8")
            data = tomllib.loads(raw_toml)
            version = str(data.get("project", {}).get("version", ""))
            if version != "1.0.0":
                _add_finding(
                    findings,
                    control_id="AST10",
                    severity="high",
                    message=f"pyproject.toml project.version is '{version}' (expected '1.0.0').",
                    path="pyproject.toml",
                )
            deps_blob = json.dumps(data.get("project", {})).lower()
            for banned in ("torch", "torchaudio", "mediapipe", "electron"):
                if f'"{banned}' in deps_blob:
                    _add_finding(
                        findings,
                        control_id="AST08",
                        severity="critical",
                        message=f"Forbidden heavy dependency '{banned}' in pyproject.toml.",
                        path="pyproject.toml",
                    )
        except (OSError, tomllib.TOMLDecodeError) as exc:
            _add_finding(
                findings,
                control_id="AST10",
                severity="high",
                message=f"Failed parsing pyproject.toml: {exc}",
                path="pyproject.toml",
            )

    readme_path = repo_root / "README.md"
    if not readme_path.is_file():
        _add_finding(
            findings,
            control_id="AST10",
            severity="high",
            message="Missing README.md",
            path="README.md",
        )
    else:
        readme_text = readme_path.read_text(encoding="utf-8")
        for cmd in _REQUIRED_CLI_CMDS:
            if cmd not in readme_text:
                _add_finding(
                    findings,
                    control_id="AST10",
                    severity="high",
                    message=f"README.md missing documented CLI command '{cmd}'.",
                    path="README.md",
                )


def run_ast10_audit(
    repo_root: Path = REPO_ROOT,
    *,
    frozen_lockfile: bool = True,
) -> dict[str, Any]:
    """Run full OWASP AST01-AST10 AgentShield audit and return structured report."""
    root = repo_root.expanduser().resolve()
    findings: list[dict[str, str]] = []

    _check_ast01_supply_chain_and_secrets(root, findings, frozen_lockfile=frozen_lockfile)
    _check_ast02_04_05_skills_and_unicode(root, findings)
    _check_ast03_09_python_ast(root, findings)
    _check_ast03_05_06_07_08_09_policies(root, findings)
    _check_ast10_release_provenance(root, findings)

    controls: dict[str, str] = {f"AST{i:02d}": "PASS" for i in range(1, 11)}
    for f in findings:
        cid = f["control_id"]
        if cid in controls:
            controls[cid] = "FAIL"

    crit = sum(1 for f in findings if f["severity"] == "critical")
    high = sum(1 for f in findings if f["severity"] == "high")
    med = sum(1 for f in findings if f["severity"] == "medium")
    issues = [f"[{f['control_id']}/{f['severity']}] {f['message']}" for f in findings]
    return {
        "passed": crit == 0 and high == 0 and len(findings) == 0,
        "critical_count": crit,
        "high_count": high,
        "medium_count": med,
        "controls": controls,
        "findings": findings,
        "issues": issues,
    }


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="OWASP AST10 (AST01-AST10) AgentShield security & skills-lock auditor."
    )
    parser.add_argument("--repo-root", type=Path, default=REPO_ROOT)
    parser.add_argument("--json", action="store_true", help="Emit structured JSON report.")
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Fail on any Critical or High alert (default behavior).",
    )
    parser.add_argument(
        "--frozen-lockfile",
        action="store_true",
        help="Fail closed if skills-lock.json is missing, stale, or mismatched.",
    )
    parser.add_argument(
        "--pin-skills",
        action="store_true",
        help="Regenerate skills-lock.json v2 SHA-256 pins for all repo skills.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(list(argv) if argv is not None else None)
    if args.pin_skills:
        pin_skills_lockfile(args.repo_root)
    report = run_ast10_audit(args.repo_root, frozen_lockfile=True if args.frozen_lockfile else True)
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        if report["findings"]:
            for item in report["issues"]:
                print(f"[agentshield-ast10] FAIL: {item}", file=sys.stderr)
        else:
            print("[agentshield-ast10] ALL OWASP AST01-AST10 CHECKS PASSED (0 Critical/High).")
    if args.strict:
        return 0 if (report["critical_count"] == 0 and report["high_count"] == 0) else 1
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
