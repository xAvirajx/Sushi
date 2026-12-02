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
   - **Never** default to `--dangerously-skip-permissions` or `--mode auto` outside an ephemeral disposable container.
   - Always pin explicit flags: `--model <pinned-model>`, `--sandbox`, `--print-timeout 15m`, and `--output-format json`.
3. **Closed Self-Correction Loop (Max 3 Attempts):**
   - Run the deterministic verification oracle after each attempt and inspect `stderr` for soft-denials, missing permissions, or proxy errors.
   - On failure (attempts 1–2), resume with `--conversation <id>` feeding the exact verification failure output.
   - **Strike 3 Escalation:** Reset the dirty worktree (`git reset --hard && git clean -fd`), append a structured failure record (`target`, `conversation_id`, `exit_code`, `stderr_tail`) to `failures.jsonl`, and advance to the next target.

## Mandatory 1-Target Dry-Run First

Before launching any batch loop, always output and run a **1-target dry-run** command first so the user can inspect JSON output, `stderr`, and verification behavior:

```powershell
# 1-target dry-run (inspect JSON + stderr before looping)
agy -p "$(Get-Content -Raw prompts/batch_contract.md)`nTarget: <single-target>" `
  --model gemini-3.8-flash `
  --sandbox `
  --print-timeout 15m `
  --output-format json
```
