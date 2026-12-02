---
name: headless-batch-loop
description: Run deterministic headless Antigravity/agent batch loops over multiple targets using pinned flags, isolated sandboxes, 3-strike self-correction, and a mandatory 1-target dry-run first. Don't use for interactive exploratory tasks.
disable-model-invocation: true
---

# Headless Batch Loop

Execute repeatable multi-target automation through deterministic, Git-versioned prompt contracts and bounded self-correction.

## Required Architecture

1. **Git-Versioned Target Contract:**
   - Store the prompt template and target schema in a tracked repo file; pass only target identifiers/paths per iteration.
2. **Safe Pinned CLI Flags:**
   - **Never** pass `--dangerously-skip-permissions` or `--mode auto` (strictly forbidden).
   - Always pin explicit flags: `--model <pinned-model>`, `--sandbox`, `--mode plan|accept-edits`, `--print-timeout <Ns>`, and `--output-format json|stream-json`.
   - Land validated edits strictly on `batch/<batch_id>` or `hygiene/<topic>`; never push directly to `main`.
3. **Closed Self-Correction Loop (Max 3 Attempts):**
   - Run the deterministic verification oracle after each attempt and inspect `stderr` for soft-denials, missing permissions, or proxy errors.
   - On failure (attempts 1–2), resume with `--conversation <id>` feeding the exact verification failure output.
   - **Strike 3 Escalation:** Clean only the verified isolated worktree, append a structured redacted failure record (`target_id`, `conversation_id`, `exit_code`, `stderr_tail`) to `.sushi/batch_logs/<batch_id>/failures.jsonl`, and advance to the next target.

## Mandatory 1-Target Dry-Run First

Before launching any batch loop, always output and run a **1-target dry-run** command first so the user can inspect JSON output, `stderr`, and verification behavior:

```powershell
# 1-target dry-run using prompts/batch/default_target.md & prompts/batch_manifest.schema.json
uv run sushi batch prompts/<manifest>.json --json
```
