"""Deterministic stdlib-only audit for Project Sushi's harness context & skill budget."""

from __future__ import annotations

import math
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
AGENTS_MAX_LINES = 60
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
    for line in fm_lines:
        if ":" in line:
            key, val = line.split(":", 1)
            fields[key.strip()] = val.strip().strip('"').strip("'")
    return fields, "\n".join(fm_lines), body


def main() -> int:
    """Audit AGENTS.md, CLAUDE.md, .claude/rules/, and repo skills against budget guardrails."""
    errors: list[str] = []

    agents_path = REPO_ROOT / "AGENTS.md"
    claude_path = REPO_ROOT / "CLAUDE.md"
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

    rules_dir = REPO_ROOT / ".claude" / "rules"
    rules_chars = 0
    rule_files = sorted(rules_dir.glob("*.md")) if rules_dir.is_dir() else []
    for rf in rule_files:
        rules_chars += len(rf.read_text(encoding="utf-8"))

    skill_roots = (REPO_ROOT / ".claude" / "skills", REPO_ROOT / ".agents" / "skills")
    total_fm_chars = 0
    skill_reports: list[str] = []

    for root in skill_roots:
        if not root.is_dir():
            continue
        for skill_md in sorted(root.glob("*/SKILL.md")):
            rel = skill_md.relative_to(REPO_ROOT).as_posix()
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

    hooks_json = REPO_ROOT / ".agents" / "hooks.json"
    hooks_chars = len(hooks_json.read_text(encoding="utf-8")) if hooks_json.is_file() else 0

    always_loaded_chars = len(agents_text) + total_fm_chars + hooks_chars
    total_repo_chars = always_loaded_chars + rules_chars
    always_loaded_tok = _estimate_tokens(always_loaded_chars)
    total_repo_tok = _estimate_tokens(total_repo_chars)

    if total_repo_tok >= ANTIGRAVITY_TOKEN_GUARDRAIL:
        errors.append(
            f"Total repo harness tokens ({total_repo_tok}) >= {ANTIGRAVITY_TOKEN_GUARDRAIL}."
        )

    print(f"AGENTS.md lines: {agents_lines} (< {AGENTS_MAX_LINES})")
    print(f"AGENTS.md chars: {len(agents_text)} (~{_estimate_tokens(len(agents_text))} tok)")
    print(
        f".claude/rules/ ({len(rule_files)} files): "
        f"{rules_chars} chars (~{_estimate_tokens(rules_chars)} tok)"
    )
    print(f"Repo skills scanned ({len(skill_reports)} files):")
    for line in skill_reports:
        print(line)
    print(
        f"Skill frontmatter total: {total_fm_chars} chars (~{_estimate_tokens(total_fm_chars)} tok)"
    )
    print(f"Always-loaded estimate: {always_loaded_tok} tok")
    print(
        f"Total repo customization budget: {total_repo_tok:,} / {ANTIGRAVITY_TOKEN_GUARDRAIL:,} "
        f"tok ({ANTIGRAVITY_TOKEN_GUARDRAIL - total_repo_tok:,} tok headroom)"
    )

    if errors:
        for err in errors:
            print(f"ERROR: {err}", file=sys.stderr)
        return 1

    print("Harness budget audit PASSED.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
