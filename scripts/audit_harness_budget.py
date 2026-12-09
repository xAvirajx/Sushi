"""Deterministic stdlib-only audit for Project Sushi's harness context & skill budget."""

from __future__ import annotations

import argparse
import math
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
AGENTS_MAX_LINES = 60
LESSONS_MAX_LINES = 200
LESSONS_MAX_BYTES = 25 * 1024
DESCRIPTION_MAX_CHARS = 1024
ANTIGRAVITY_TOKEN_GUARDRAIL = 20_000
WORKFLOW_SKILLS = frozenset(
    {"harness-ablation-audit", "vertical-slice-build", "headless-batch-loop"}
)


def _estimate_tokens(chars: int) -> int:
    return math.ceil(chars / 4) if chars > 0 else 0


def _parse_frontmatter(text: str) -> tuple[dict[str, str], str, str]:
    """Return (frontmatter_fields, raw_frontmatter, body) from a SKILL.md string."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}, "", text

    end_idx: int | None = None
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            end_idx = idx
            break
    if end_idx is None:
        return {}, "", text

    fm_lines = lines[1:end_idx]
    body = "\n".join(lines[end_idx + 1 :]).lstrip()
    fields: dict[str, str] = {}
    i = 0
    while i < len(fm_lines):
        line = fm_lines[i]
        if ":" in line and not line[0].isspace():
            key, val = line.split(":", 1)
            k = key.strip()
            v = val.strip()
            if v in {">", ">-", "|", "|-"} or not v:
                cont: list[str] = []
                j = i + 1
                while j < len(fm_lines):
                    nxt = fm_lines[j]
                    if nxt and not nxt[0].isspace() and ":" in nxt:
                        break
                    cont.append(nxt.strip())
                    j += 1
                if cont and any(cont):
                    sep = "\n" if v.startswith("|") else " "
                    fields[k] = sep.join(part for part in cont if part).strip()
                    i = j
                    continue
            fields[k] = v.strip('"').strip("'")
        i += 1
    return fields, "\n".join(fm_lines), body


def _find_stale_worktrees(repo_root: Path) -> list[str]:
    worktrees_dir = repo_root / ".sushi" / "worktrees"
    if not worktrees_dir.is_dir():
        return []
    stale: list[str] = []
    for batch_dir in sorted(worktrees_dir.iterdir()):
        if not batch_dir.is_dir():
            stale.append(batch_dir.relative_to(worktrees_dir).as_posix())
            continue
        children = sorted(batch_dir.iterdir())
        if not children:
            stale.append(batch_dir.relative_to(worktrees_dir).as_posix())
            continue
        for child in children:
            stale.append(child.relative_to(worktrees_dir).as_posix())
    return stale


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Audit AGENTS.md, CLAUDE.md, lessons.md, skills, and stale batch worktrees."
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=REPO_ROOT,
        help="Target repository root to audit (defaults to repo root).",
    )
    parser.add_argument(
        "--fail-on-stale-worktrees",
        action="store_true",
        help="Return non-zero if stale directories exist inside .sushi/worktrees/.",
    )
    return parser


def collect_harness_budget(
    repo_root: Path,
    *,
    fail_on_stale_worktrees: bool = False,
) -> tuple[list[str], dict[str, Any]]:
    """Evaluate harness size/parity/token caps and return `(errors, metrics)`."""
    errors: list[str] = []

    agents_path = repo_root / "AGENTS.md"
    claude_path = repo_root / "CLAUDE.md"
    if not agents_path.is_file():
        errors.append("Missing AGENTS.md")
        agents_text = ""
    else:
        agents_text = agents_path.read_text(encoding="utf-8")
    agents_lines = len(agents_text.splitlines())
    if agents_lines >= AGENTS_MAX_LINES:
        errors.append(f"AGENTS.md has {agents_lines} lines (must be < {AGENTS_MAX_LINES}).")

    if not claude_path.is_file() or claude_path.read_text(encoding="utf-8") != agents_text:
        errors.append("CLAUDE.md is missing or out of parity with AGENTS.md.")

    lessons_path = repo_root / "lessons.md"
    lessons_lines = 0
    lessons_bytes = 0
    if not lessons_path.is_file():
        errors.append("Missing lessons.md")
    else:
        raw_lessons = lessons_path.read_bytes()
        lessons_bytes = len(raw_lessons)
        lessons_lines = len(raw_lessons.decode("utf-8").splitlines())
        if lessons_lines > LESSONS_MAX_LINES:
            errors.append(
                f"lessons.md has {lessons_lines} lines (must be <= {LESSONS_MAX_LINES})."
            )
        if lessons_bytes > LESSONS_MAX_BYTES:
            errors.append(
                f"lessons.md is {lessons_bytes} bytes (must be <= {LESSONS_MAX_BYTES} / 25 KB)."
            )

    rules_dir = repo_root / ".claude" / "rules"
    rules_chars = 0
    rule_files = sorted(rules_dir.glob("*.md")) if rules_dir.is_dir() else []
    for rf in rule_files:
        rules_chars += len(rf.read_text(encoding="utf-8"))

    skill_roots = (repo_root / ".claude" / "skills", repo_root / ".agents" / "skills")
    total_fm_chars = 0
    skill_reports: list[str] = []

    for root in skill_roots:
        if not root.is_dir():
            continue
        for skill_md in sorted(root.glob("*/SKILL.md")):
            rel = skill_md.relative_to(repo_root).as_posix()
            text = skill_md.read_text(encoding="utf-8")
            fields, raw_fm, body = _parse_frontmatter(text)
            if not raw_fm:
                errors.append(f"{rel}: missing YAML frontmatter.")
                continue

            name = fields.get("name", skill_md.parent.name)
            desc = fields.get("description", "")
            if not desc:
                errors.append(f"{rel}: missing description.")
            elif len(desc) >= DESCRIPTION_MAX_CHARS:
                errors.append(
                    f"{rel}: description is {len(desc)} chars (must be < {DESCRIPTION_MAX_CHARS})."
                )

            if name in WORKFLOW_SKILLS:
                if fields.get("disable-model-invocation") != "true":
                    errors.append(f"{rel}: workflow skill must set disable-model-invocation: true.")
                if "don't use" not in desc.lower():
                    errors.append(
                        f'{rel}: workflow skill description needs a "Don\'t use..." trigger.'
                    )

            if name == "vertical-slice-build" and not body.lower().startswith("vertical slice"):
                errors.append(f"{rel}: body must lead with 'vertical slice'.")

            fm_chars = len(raw_fm)
            total_fm_chars += fm_chars
            skill_reports.append(
                f"  - {rel}: fm={fm_chars} chars (~{_estimate_tokens(fm_chars)} tok), "
                f"desc={len(desc)} chars"
            )

    hooks_json = repo_root / ".agents" / "hooks.json"
    hooks_chars = len(hooks_json.read_text(encoding="utf-8")) if hooks_json.is_file() else 0

    always_loaded_chars = len(agents_text) + total_fm_chars + hooks_chars
    total_repo_chars = always_loaded_chars + rules_chars
    always_loaded_tok = _estimate_tokens(always_loaded_chars)
    total_repo_tok = _estimate_tokens(total_repo_chars)

    if total_repo_tok >= ANTIGRAVITY_TOKEN_GUARDRAIL:
        errors.append(
            f"Total repo harness tokens ({total_repo_tok}) >= {ANTIGRAVITY_TOKEN_GUARDRAIL}."
        )

    stale_worktrees = _find_stale_worktrees(repo_root)
    if stale_worktrees and fail_on_stale_worktrees:
        errors.append(
            f"Stale .sushi/worktrees/ entries detected ({len(stale_worktrees)}): "
            + ", ".join(stale_worktrees)
        )

    metrics = {
        "agents_lines": agents_lines,
        "agents_chars": len(agents_text),
        "lessons_lines": lessons_lines,
        "lessons_bytes": lessons_bytes,
        "rule_files_count": len(rule_files),
        "rules_chars": rules_chars,
        "skill_reports": skill_reports,
        "total_fm_chars": total_fm_chars,
        "always_loaded_tok": always_loaded_tok,
        "total_repo_tok": total_repo_tok,
        "stale_worktrees": stale_worktrees,
    }
    return errors, metrics


def main(argv: Sequence[str] | None = None) -> int:
    """Audit AGENTS.md, CLAUDE.md, lessons.md, .claude/rules/, skills, and .sushi/worktrees/."""
    args = _build_parser().parse_args(list(argv) if argv is not None else None)
    repo_root: Path = args.repo_root.expanduser().resolve()
    errors, m = collect_harness_budget(
        repo_root, fail_on_stale_worktrees=bool(args.fail_on_stale_worktrees)
    )
    stale_worktrees = m["stale_worktrees"]
    total_repo_tok = m["total_repo_tok"]

    print(f"AGENTS.md lines: {m['agents_lines']} (< {AGENTS_MAX_LINES})")
    print(f"AGENTS.md chars: {m['agents_chars']} (~{_estimate_tokens(m['agents_chars'])} tok)")
    print(
        f"lessons.md: {m['lessons_lines']} lines (<= {LESSONS_MAX_LINES}), "
        f"{m['lessons_bytes']} bytes (<= {LESSONS_MAX_BYTES})"
    )
    print(
        f".claude/rules/ ({m['rule_files_count']} files): "
        f"{m['rules_chars']} chars (~{_estimate_tokens(m['rules_chars'])} tok)"
    )
    print(f"Repo skills scanned ({len(m['skill_reports'])} files):")
    for line in m["skill_reports"]:
        print(line)
    print(
        f"Skill frontmatter total: {m['total_fm_chars']} chars "
        f"(~{_estimate_tokens(m['total_fm_chars'])} tok)"
    )
    print(f"Always-loaded estimate: {m['always_loaded_tok']} tok")
    print(
        f"Total repo customization budget: {total_repo_tok:,} / {ANTIGRAVITY_TOKEN_GUARDRAIL:,} "
        f"tok ({ANTIGRAVITY_TOKEN_GUARDRAIL - total_repo_tok:,} tok headroom)"
    )
    if stale_worktrees:
        print(
            f"WARNING: Stale .sushi/worktrees/ entries ({len(stale_worktrees)}): "
            + ", ".join(stale_worktrees)
        )
    else:
        print(".sushi/worktrees/: clean (0 stale entries)")

    if errors:
        for err in errors:
            print(f"ERROR: {err}", file=sys.stderr)
        return 1

    print("Harness budget audit PASSED.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
