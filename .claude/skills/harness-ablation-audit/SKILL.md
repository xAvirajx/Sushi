---
name: harness-ablation-audit
description: Audit repo instructions, path-scoped rules, skill frontmatter budgets, and MCP configs for bloat, derivable prose, or overlaps, and propose a safe ablation plan. Don't use for routine feature coding.
disable-model-invocation: true
argument-hint: "[optional-target-path]"
---

# Harness Ablation Audit

Audit the active harness (`AGENTS.md`, `CLAUDE.md`, `.claude/rules/`, `.claude/skills/`, `.agents/skills/`, and MCP configs) to keep always-loaded context minimal and deterministic.

## Workflow

1. **Inventory Budget & Counts:**
   - Run `uv run python scripts/audit_harness_budget.py` (or inspect `$ARGUMENTS` if a target path is given).
   - Record line, character, and estimated token counts for `AGENTS.md`, `CLAUDE.md`, `.claude/rules/*`, every `SKILL.md` frontmatter block, and active MCP definitions.

2. **Classify Every Rule Line-by-Line:**
   - **CUT Derivable:** Inferable from `pyproject.toml`, directory layout, or surrounding source code.
   - **CUT Legacy/Dangerous:** Explicit step-by-step CoT extraction demands or broad anxiety-driven prohibitions without concrete triggers.
   - **MOVE Progressive Disclosure:** Domain-specific rules → `.claude/rules/<domain>.md` with YAML `paths:` frontmatter, or task-specific `SKILL.md`.
   - **MOVE Deterministic Hook:** 100%-enforced safety/lint checks → `.agents/hooks.json` + `scripts/hooks/`.
   - **KEEP Invariant:** Non-derivable repo invariants, exact verification commands, and hard runtime ceilings.

3. **Flag Overlaps & No-Op Noise:**
   - Flag duplicate or overlapping MCP servers/skills across `.agents/skills.json`, `.agents/plugins.json`, `.claude/skills/`, and `.agents/skills/`.
   - Flag `SKILL.md` descriptions `>= 1,024` chars or workflow skills missing `disable-model-invocation: true`.

4. **Output Ablation Plan & Safe Backup Command:**
   - Present a concrete table of `CUT` / `MOVE` / `KEEP` actions with expected line/token savings.
   - Include a safe backup branch command before any edits:
     ```bash
     git branch backup/pre-harness-ablation
     ```
   - **Never delete or overwrite files without explicit user confirmation.**
