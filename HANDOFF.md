# Project Sushi (`sushi`) — Combined Delta Pass → Wave 4 Session Handoff

> **Branch:** `main` (`https://github.com/xAvirajx/Sushi.git`)  
> **Completed:** Wave 1 (Phase-0 Harness) + Wave 2 (Phase-3 Bridge Hardening) + Wave 3 (Router/Memory/Browser/Delete Delta) + ACR 5A/5B (`57c02de`, `b0f6822`, `f0123b7`, `67f7a9e`)  
> **Next Milestone:** **Wave 4: Phase 4 Security Hardening Audit, 72-Hour RAM/Stability Soak Test & Post-Core Polish**

---

## Verified Current Baseline

- **Test Suite:** `NO_PROXY=127.0.0.1,localhost uv run pytest` → `295 passed in 73.19s` (`87.50%` coverage across `6,153` statements, `>= 85%`)
- **Static Checks:** `uv run ruff check .` clean; `uv run mypy src` clean (`36 source files`); `uv run python scripts/audit_harness_budget.py` PASSED (`2,744 / 20,000 tok`, `AGENTS.md` 22 lines with `CLAUDE.md` parity)
- **Phase 3 Live Gate (`uv run python scripts/verify_phase3.py --live`):**
  - Fast-path 1000-query latency: `p50=0.055 ms`, `p99=1.402 ms` (`< 50 ms`)
  - Integrated live server RSS: `65.70 MB` (`<= 384 MB` steady target, `500 MB` hard watchdog cap; `< 25 MiB` outer watchdog)
  - Zero `torch` / `torchaudio` / `boto3`; live `agy` resolved at `C:\Users\hp\AppData\Local\agy\bin\agy.EXE` (`version=1.5.20`)

## Delta Commits & Hardened Areas

- **`57c02de` (Wave 1 Harness):** Hardened `scripts/hooks/block_secrets.py`, resolved `.agents/` CWD in `fast_lint.py`, wired mutating-tool + `Stop` (`verify_before_stop.py`) hooks in `.agents/hooks.json`, enforced `"Don't use..."` negative triggers in `audit_harness_budget.py`.
- **`b0f6822` (Wave 2 Bridge):** Hardened `safety_guard.py` (`\??\` paths, symlink/junction root checks), invalid `SUSHI_AGY_AUTH_MODE` fail-closed rejection, recursive `events` secret redaction, bounded plain-stdout soft-denials, Gemini `usageMetadata` merging, and `stdin.drain()` timeout in `antigravity.py`.
- **`f0123b7` (Wave 3 Delta):** Enforced `8192 <= SUSHI_ERGO_MAX_TOKENS <= 32768` (`config.py`), defensive `reasoning.effort` guard (`router.py`), XML-safe `<dynamic_context>` truncation + assistant retry compaction (`memory.py`), and polite/file-suffix workspace delete routing (`fast_path.py`).
- **`67f7a9e` (ACR 5A/5B Fixes):** Fixed `..` relative traversal + `sushi-v1-archive` shell redirection + bracketed pattern boundaries in `block_secrets.py`, Windows early-exit `stdin` pipe `OSError` isolation + `stream-json` fallback on `>20KB` repair retries in `antigravity.py`, trailing assistant retry compaction after `tool` turns in `memory.py`, and vague non-target delete rejection (`"delete this file please"`) in `fast_path.py`.

## Next Session Boot Checklist

1. Run `git push origin main` from normal Windows PowerShell if sandbox commits are still local-only.
2. Read `AGENTS.md`, `.specify/memory/constitution.md`, `implementationprogress.md`, `lessons.md`, and `docs/codebase-map/GRAPH_REPORT.md`.
3. Verify clean baseline: `NO_PROXY=127.0.0.1,localhost uv run pytest -q` and `uv run ruff check .`.
4. Begin **Wave 4: Phase 4 Security Hardening Audit, 72-Hour RAM/Stability Soak Test & Post-Core Polish**:
   - Comprehensive security hardening audit across server/relay/bridge/body surfaces
   - Author `deploy/byo-linux/` `systemd` units + Tailscale/Cloudflare split-mode guide
   - Run 72-hour Windows 11 Interactive Session 1 RAM & stability soak test (`<= 384 MB` steady, `< 500 MB` hard cap)
   - Address Post-Core Polish Backlog (PWA Red-Tier approval card rendering & UI overhaul + HP EliteBook real-mic double-clap AGC tuning)
