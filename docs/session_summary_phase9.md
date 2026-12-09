# Phase 9 Session Summary & Pre-`v1.0.0` Handoff

**Phase:** Phase 9 (`ADR-012`) — Cross-App Orchestra, Multi-Bot Roster, Agent Inbox, Opt-In Add-Ons & AST10 `v1.0.0` Release  
**Status:** Gates 0–6 **COMPLETE**  
**Date:** 2026-12-09  

---

## 1. Final Verified Metrics (Gate 6)

| Check | Result |
|---|---|
| `NO_PROXY=127.0.0.1,localhost uv run pytest` | **605 passed** in `542.72s` |
| `uv run ruff check .` | **All checks passed!** |
| `uv run mypy src` | **Success: no issues found in 101 source files** |
| `uv run python scripts/audit_agentshield.py --strict` | **ALL OWASP AST01-AST10 CHECKS PASSED (0 Critical/High)** |
| `uv run python scripts/verify_phase9.py --live` | **PASS** (`85.28%` total cov, `86.55%` Phase 9 cov `>= 85%`) |
| Fast-path 1,000-query p99 | **`9.433 ms`** (`< 50 ms`) |
| Live integrated server RSS | **`110.39 MiB`** (`<= 384 MiB`, hard cap `<= 500 MiB`) |
| Harness budget (`audit_harness_budget.py`) | `AGENTS.md` 22 lines, `lessons.md` 140 lines (`<= 200`), `5,329 / 20,000 tok`, `.sushi/worktrees/` clean |
| Forbidden runtime deps | Zero `torch`, `torchaudio`, `mediapipe`, `Electron`, `Baileys`; `0.00 MB` idle add-on overhead |

---

## 2. What Was Built in Phase 9

1. **Cross-App Orchestra (`src/sushi/orchestra/`):** Resumable `OrchestraEngine` with single-flight lock, `SUSHI_AGY_MIN_FREE_MB` guard, 3-attempt circuit breaker, `CompositeResearchBackend`, `WorkspaceScaffolder` (`YELLOW` create / `RED` overwrite), `CrossModelVisualQa`, SQLite `orchestra_runs`/`orchestra_steps`, `/api/orchestra/runs*`, and `sushi orchestra`.
2. **Single-Harness Multi-Bot Roster (`src/sushi/roster/`):** 5-profile roster (`researcher`, `architect`, `coder`, `reviewer`, `ops`) with `max_steps <= 10`, `DirectoryWriteLockManager`, clean-context cross-provider `reviewer`, and `sushi roster`.
3. **Agent Inbox (`src/sushi/inbox/`):** `GmailApiInboxBackend`, `ImapSmtpInboxBackend` (DPAPI keyring + post-commit `\Seen`), opt-in `MailgunInboxBackend` (HMAC-SHA256), `<untrusted_email nonce="...">` fencing, pre-LLM `PrivacyRouterGuard`, `SUSHI_INBOX_ALLOWED_SENDERS`, `SafetyTier.RED` send gate, `inbox_triage` (`200`-row cap), and `sushi inbox`.
4. **Opt-In Add-Ons (`src/sushi/addons/`):** `SUSHI_MODE=split` Tailscale RPC + `split_outbox`, WhatsApp Route 1/2 with `X-Hub-Signature-256` & `SafetyGate`, `180s` auto-shutoff webcam gestures (`[gestures]` extra), and `scripts/eval_3way_race.py`.
5. **OWASP AST10 & Supply-Chain Hardening:** `SkillScanner` Unicode tag/bidi/remote-instruction checks, `skills-lock.json` v2 SHA-256 pinning, `scripts/audit_agentshield.py` (`AST01–AST10`), and Derivability Test Ablation.

---

## 3. Next: Post-Phase-9 Master Full-System Verification & Polish Sweep (Before `v1.0.0` Tag)

1. **Empty Wispr Dictation Fallback:** Diagnose and fix `voice_wake.dispatch_failed err=[VOICE_BACKEND_ERROR] Captured dictation text was empty.` on Realtek mic (HP EliteBook 840 G2 Session 1).
2. **Chrome MV3 Side-Panel `SUSHI_EXTENSION_ORIGINS` CORS Preflight:** Fix `OPTIONS /api/presence/status` `403 Forbidden` / `"Failed to fetch"` for sideloaded `chrome-extension://gnpgmfhdlkepjppdkkjiieabkoibnhdb` in `server/{auth,app}.py`.
3. **`hey_sushi.onnx` Model Provisioning:** Provision `data/models/hey_sushi.onnx` (or run `scripts/download_voice_models.py`) to clear `wakeword.model_missing_degraded`.
4. **Live Hardware & Realtime Voice Sign-off:** Verify Tray/Pill RSS (`<= 25 MB`), Integrated Sushi RSS (`<= 384 MB`), Gemini `3.8-live` realtime voice/barge-in/Red-tier modal, and tag `v1.0.0`.
