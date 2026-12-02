---
paths:
  - "src/sushi/bridge/**"
  - "src/sushi/verification/**"
  - "tests/test_antigravity_*.py"
  - "tests/test_verification_*.py"
---

# Antigravity Bridge & 4-Stage Verification Rules

- **Agy CLI Bridge (`src/sushi/bridge/`):**
  - Execute strictly with `shell=False` via sanitized `PATH` (`resolve_agy_executable`).
  - Hard-reject `--mode auto` and `--dangerously-skip-permissions`.
  - Enforce workspace jail + symlink escape check (`validate_workspace_paths`), protected-path denylist, and dirty-tree `git status --porcelain` escalation to `SafetyTier.RED` (always call `.splitlines()` without `.strip()` so line 1's leading space is preserved).
  - Preflight RSS headroom (`WATCHDOG_HARD_MB - current_rss >= SUSHI_AGY_MIN_FREE_MB=150`) before spawning `agy`; kill entire process tree via `kill_proc_tree` in `try/finally` on timeout or `CancelledError`.
- **4-Stage Verification Pipeline (`src/sushi/verification/`):**
  1. **Evidence Capture:** Bounded excerpts + SHA-256 hashes wrapped in per-run nonce-delimited `<untrusted_evidence>` XML tags.
  2. **Deterministic Checks:** Validate exit code, non-empty evidence, expected paths, JSON schema, and banned-model compliance.
  3. **Cross-Model ACR Critic:** Must use non-Gemini `TaskProfile.CRITIC` (`qwen/qwen3.8-27b`, `openai/gpt-oss-120b`, OpenRouter `:free`, NVIDIA NIM); never allow same-provider self-grading and fail closed (`CRITIC_UNAVAILABLE`) on `RouterExhaustedError` or malformed JSON.
  4. **Circuit Breaker:** Max `3` attempts (`GREEN`/`YELLOW`), `1` attempt zero-retry halt on `RED`; log to SQLite `verification_runs`, emit WS `verification_failed`, and send `ntfy` Priority 5 on `critical=True` or `RED`.
