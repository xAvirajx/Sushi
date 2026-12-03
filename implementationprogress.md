# Project Sushi (`sushi`) — Implementation Progress

**Current Active Phase:** Phase 6 — Universal GUI, Tier 3 Cloud Vision, Verification v2 & Night Watch (`[x]` Gate 4A Slices 1–2 Complete — Ready for Gate 4B Chat 3)
**Next Action (`NEXT`):** `Open Chat 3 for Phase 6 Gate 4B (Slices 3–4: Verification v2, Night Watch, Proactive Monitor & verify_phase6.py)`

---

## Phase 0 — Greenfield Setup & Persistent Environment (`[x]` Complete)
- [x] Git repository initialized on `main` and wired to `https://github.com/xAvirajx/Sushi.git`
- [x] `uv` Python `>=3.12` project scaffolded (`pyproject.toml`, `src/sushi/{core,local_body,verification}/`, `workers/whatsapp-relay/`, `deploy/byo-linux/`, `scripts/`, `docs/adr/`, `tests/`)
- [x] Strict `.gitignore` & secret-free `.env.example` created
- [x] CLI tooling verified (`uv`, `specify`, `graphify`, `mattpocock/skills`, `@opengsd/gsd-core` global CLI) without duplicate skill triggers
- [x] `sushi-core` Antigravity workspace profile configured (`.agents/skills.json`, `.agents/plugins.json`, `.agents/sushi-core.profile.json`, `.planning/config.json`)
- [x] 7-file persistent environment + 3 ADRs authored (`AGENTS.md`, `.specify/memory/constitution.md`, `spec.md`, `design.md`, `GLOSSARY.md` + ADRs, `implementationprogress.md`, `lessons.md`)
- [x] Cross-platform Graphify helper (`scripts/update_graph.py`) added & initial map generated in `docs/codebase-map/`
- [x] **Wave 1 Harness Retrofit (`[x]` Complete):** Ablated `AGENTS.md` to 22 lines (`< 60`) with `CLAUDE.md` parity + path-scoped `.claude/rules/` (`windows-body.md`, `antigravity-bridge.md`, `cloudflare-relay.md`, `core-router-and-memory.md`), deterministic hooks (`.agents/hooks.json` + `scripts/hooks/{block_secrets,fast_lint,verify_before_stop}.py`), 3 cross-harness skills (`.claude/skills/` + `.agents/skills/`: `harness-ablation-audit`, `vertical-slice-build`, `headless-batch-loop`), `scripts/audit_harness_budget.py`, evidence-gated `lessons.md` contract (`<= 200` lines), and `tests/test_harness_hooks.py` (backup branch `backup/pre-wave1-ablation`).

---

## Phase 1A — All-Local Core + Installable Sushi PWA (`[x]` Complete)
- [x] Gate 0 — Context Boot, `.env` key check, research index (`docs/research/deep_research_index.md`), Graphify refresh
- [x] Gate 1 — Design Grill completed across Router, WAL+FTS5 Memory, PWA Auth/Voice/Red-Cards, `ntfy` Alerts, Tunnel & Verification
- [x] Gate 2 — Locked `docs/adr/004-sushi-pwa-mobile-app.md`, `spec.md`, `design.md`, and `GLOSSARY.md`
- [x] Gate 3 Step 1 — Typed config loader, banned-model constants & `sushi start` CLI (`src/sushi/core/config.py`, `src/sushi/__init__.py`, `src/sushi/__main__.py`)
- [x] Gate 3 Step 2 — Verified Late-2026 Free LLM Router (`src/sushi/core/router.py`: `fast`/`reasoning`/`critic`, `60s` 429 cooldown, `RouterExhaustedError`, `BannedModelError`)
- [x] Gate 3 Step 3 — 3-Tier SQLite WAL+FTS5 + Markdown Memory (`src/sushi/core/memory.py`, `config/SOUL.md`, `config/USER.md.template`, locked `memory.write_approval=True`)
- [x] Gate 3 Step 4 — Installable Sushi PWA & FastAPI/WS server (`src/sushi/server/`, `127.0.0.1:8090`, cookie auth + IP lockout, `POST /api/voice` Groq STT, Red-tier Action Cards)
- [x] Gate 3 Step 5 — Urgent Alerts (`src/sushi/channels/urgent_alerts.py`: `ntfy` Priority 5, `AlertSkipped` vs `AlertDeliveryError`)
- [x] Gate 3 Step 6 — Tunnel launcher & Phase 1A verification gate (`scripts/start_tunnel.py`, `scripts/verify_phase1a.py`, `64.87 MB` RSS `<= 384 MB`, `87.18%` coverage `>= 85%`)
- [x] Gate 5 (ACR) & Gate 6 (Closure) — Hardened `X-Forwarded-For` / `IPRateLimiter`, WS `Origin` CSWSH + auth timeout, pre-auth multipart DoS on `/api/voice`, banned-model/null-JSON guards, and PNG PWA icons + iOS `safe-area-inset-top` (`73 passed`, `86.76%` coverage, `65.29 MB` RSS `<= 384 MB`, live phone PWA smoke test passed)

---

## Phase 1B — Cloudflare Worker 24/7 Hybrid Relay (`SUSHI_MODE=hybrid`) (`[x]` Complete)
- [x] Gate 0–2 — Context boot, Design Grill, locked `docs/adr/005-cloudflare-hybrid-relay.md`, `spec.md`, `design.md`, `GLOSSARY.md`, `.env.example`
- [x] Gate 3 — Vertical-slice `plan.md` & `tasks.md` (`speckit-analyze` + `gstack-plan-eng-review` passed)
- [x] Gate 4 (Slices 1–5 TDD) — Implemented `relay/` (TypeScript Cloudflare Worker + D1 free queue + Vitest), `src/sushi/relay/` (ASGI `OriginAuthMiddleware`, `RelayClient`, `WakeDrainWorker`, SQLite `processed_relay_events` idempotency), `POST /api/chat` SSE, PWA sleep/queued UX, `scripts/start_tunnel.py` Funnel mode, `docs/deploy_phase1b_relay.md`, and `scripts/verify_phase1b.py`
- [x] Gate 5 (ACR) & Gate 6 (Closure) — Hardened `relay/src/{auth,index,llm,proxy,queue}.ts`, `relay/wrangler.toml`, `src/sushi/relay/middleware.py`, `src/sushi/server/{app,auth}.py`; live Cloudflare Worker + Tailscale Funnel permanent HTTPS + laptop sleep/wake smoke test passed (`88 passed`, `86.22%` Python coverage `>= 85%`, `5 passed` Worker Vitest, `local` RSS `65.47 MB` / `hybrid` RSS `67.43 MB` `<= 384 MB`)
- [x] **NEXT:** Transition to **Phase 2 (Local Windows Body, Wake/Wispr & 4-Tier GUI Pyramid)**

---

## Phase 2 — Local Windows Body, Wake/Wispr & 4-Tier GUI Pyramid (`[x]` Complete)
- [x] Gate 0 — Context boot & strictly read-only archive recon (`D:\sushi-v1-archive` whitelist + Windows Session 6/mic/CDP check)
- [x] Gate 1 — Design Grill Rounds 1–2 (`find-docs` verified for `cua-driver`, `windows-mcp`, `browser-use --cli-mcp`, `silero-vad` ONNX)
- [x] Gate 2 — Locked `docs/adr/006-local-windows-body-and-voice.md`, `spec.md`, `design.md`, `GLOSSARY.md`, `.env.example` (`36a5dce`)
- [x] Gate 3 — Two-part vertical-slice `plan.md` & `tasks.md` (`speckit-analyze` + `gstack-plan-eng-review` passed; Part A Slices 1–3, Part B Slices 4–7)
- [x] Gate 4 Part A (Slices 1–3) — `safety.py` + `os_primitives.py`, `<50 ms` `fast_path.py` (`0.548 ms` p99), `500 MB` `watchdog.py` (`104 passed`, `ruff` + `mypy --strict` clean)
- [x] Gate 4 Part B (Slices 4–7) — `cua_mcp.py`, `browser_harness.py`, `clap_vad.py` + `wispr_bridge.py`, `scripts/download_silero_vad.py`, `scripts/verify_phase2.py`, `scripts/install_session1_task.ps1` (`120 passed`, `85.51%` coverage, `0.312 ms` p99, `118.55 MB` integrated live RSS `<= 384 MB`)
- [x] Gate 5 (ACR) — Hardened `safety.py` (camelCase/snake_case, `goto_url` URI scheme allowlist, `win+r`/LOLBin Red gates, waiter wake on `close()`/`_emit` failure), `wispr_bridge.py` (`40B` Win64 `_INPUT`, extended VK flags, `SUSHI_HANDY_PATH` + timeout), `cua_mcp.py` (owner-task `_StdioMcpSession` lifecycle + transport eviction), `browser_harness.py` (CDP timeout + dead WS recovery + loopback check), `os_primitives.py` (safe `PATH` lookup + COM release before `CoUninitialize`), `watchdog.py` (lazy `sushi.body` `< 25 MiB` + orphan child cleanup + `env_file` forwarding), `clap_vad.py` (`float32` VAD + mic reconnect), and `app.py` (expired Red broadcast + timer shutdown cleanup) (`130 passed`)
- [x] Gate 6 Hotfix (Live Session 1 Smoke Fixes) — Wired workspace-jailed `delete_workspace_item` + `run_shell_command` through `FastPathRouter` + `SafetyGate` (`SafetyTier.RED`), made `/ws` `user_message` non-blocking so `approval_response` can resolve live `asyncio.Event` cards without deadlocking, added PWA HTTP approval fallback in `app.js`, parsed `SUSHI_WAKE_ENABLED` and wired `VoiceWakeWorker` into `create_app()` lifespan, tuned real-mic double-clap DSP (`peak_min=0.08`, `rms_ratio=5.0`, `max_duration_ms=140`, median noise floor, sample-rate fallback/resampling), and added `sushi mic-test` diagnostic CLI.
- [x] Gate 6 (Closure) — Live Windows Interactive Session 1 hardware smoke test passed (`138 passed in 26.21s`, `ruff` + `mypy --strict` clean, `0.312 ms` regex fast-path p99, `118.55 MB` integrated live RSS `<= 384 MB`); key commits `b37842c`, `d02bd59` (Gate 4B), `2837e92` (Gate 5 ACR), `88e861c` (Gate 6 hotfix), `51f2673` (handoff); Graphify map refreshed.
- [x] **NEXT:** `Phase 3 — Gate 0 (Context Boot & Recon) → Gate 3 (Plan & Eng Review): 4-Stage Cross-Model Verification Loop & Antigravity SDK Bridge`

---

## Post-Core Polish Backlog (Deferred Until After Core Agent Phases)
1. **PWA Red-Tier Approval Card Rendering & UI Overhaul:** Interactive `[Approve]` / `[Deny]` card did not visibly render in the PWA during initial live chat test, plus general mobile/desktop PWA UI polish deferred until core agent phases complete.
2. **Real Laptop Mic Double-Clap Tuning:** Fine-tune real HP EliteBook mic AGC/noise-suppression thresholds on Windows Session 1 during final hardware polish.

---

## Phase 3 — Generalized 4-Stage Verification Loop & Antigravity Bridge (`[x]` Complete)
- [x] Gate 0 — Context Boot & Recon (baseline `138 passed`, `ruff`/`mypy --strict` clean, `agy.exe` CLI discovered on PATH)
- [x] Gate 1 — Relentless Design Grill (Rounds 1–3 resolved 10 architectural forks across transport, selective verification, strict non-Gemini critic, `SafetyGate` tiers, RSS headroom, nonce evidence sandbox, git dirty-tree guard, and Phase 4 exclusions)
- [x] Gate 2 — Locked `docs/adr/007-verification-loop-and-antigravity-bridge.md`, `spec.md`, `design.md`, `GLOSSARY.md`, `.env.example`
- [x] Gate 3 — Vertical-slice `plan.md` & `tasks.md` (`speckit-analyze` + `gstack-plan-eng-review` passed; Gate 4A Slices 1–3, Gate 4B Slices 4–6)
- [x] Gate 4A (Chat 2: Slices 1–3) — Generalized 4-Stage Cross-Model Verification Loop complete (`153 passed`, `89%` coverage on `sushi.verification`, `ruff` + `mypy --strict` clean):
  - Slice 1 (`821daac`): `config.py` Phase 3 fields (`agy_bin`, `agy_timeout_s`, `agy_min_free_mb`, `max_verification_attempts` `1..3`), `memory.py` SQLite `verification_runs` audit table (`record_verification_run()`, `list_verification_runs()`), `verification/models.py`, `verification/evidence.py` (bounded truncation, SHA-256 hashes, nonce-delimited `<untrusted_evidence>` XML sandbox)
  - Slice 2 (`6425936`): `verification/checks.py` (Stage 2 deterministic exit-code, non-empty, path, JSON schema, and banned-model checks), `verification/critic.py` (Stage 3 strict non-Gemini `TaskProfile.CRITIC`, cross-provider self-grading guard, fail-closed `CriticVerdict` JSON parser & `RouterExhaustedError` handling)
  - Slice 3 (`8c654db`): `verification/pipeline.py` (Stage 4 bounded repair for `GREEN`/`YELLOW`, `RED` Attempt 1 zero-retry halt, 3-attempt circuit breaker, SQLite audit + WS `verification_failed` + selective `ntfy` Priority 5 escalation) and selective `server/app.py` integration preserving `< 50 ms` fast-path bypass
- [x] Gate 4B (Chat 3: Slices 4–6) — Antigravity Bridge & Phase 3 E2E Verification complete (`167 passed`, `86.81%` total coverage across `verification`/`bridge`/`core`/`server`/`body`/`voice`, `ruff` + `mypy --strict` clean, `0.825 ms` fast-path p99 `< 50 ms`, `65.35 MB` live RSS `<= 384 MB`):
  - Slice 4 (`2577ec4`): `src/sushi/bridge/{__init__,models,safety_guard}.py` + `tests/test_antigravity_safety_guard.py` (`DelegationMode`, `DelegationRequest`/`DelegationResult`, structured errors, workspace jail & symlink escape check, protected-path denylist, `git status --porcelain` dirty-tree guard, forbidden `--mode auto`/`--dangerously-skip-permissions` block)
  - Slice 5 (`673580a`): `src/sushi/bridge/antigravity.py` + `tests/test_antigravity_bridge.py` (`AntigravityBackend`/`Transport` Protocol, `AgyCliBackend` `shell=False`, `ANTIGRAVITY_CLI_PATH`/`SUSHI_AGY_BIN` resolution, RSS headroom preflight, single-flight `asyncio.Lock`, timeout/`CancelledError` `kill_proc_tree` cleanup, `SafetyGate` `min_tier` enforcement, `VerificationPipeline` & `server/app.py` `app.state.antigravity_bridge` wiring, `.env.example` doc)
  - Slice 6 (`9a64548`): `scripts/verify_phase3.py` + `tests/test_phase3_verification.py` (offline + `--live` Phase 3 verification gate covering coverage, `ruff`, `mypy --strict`, zero `torch`, `< 50 ms` fast-path p99, adversarial critic/circuit-breaker checks, bridge safety/cleanup, and live server RSS)
- [x] Gate 5 (ACR) — Hardened `bridge/antigravity.py` & `safety_guard.py` (`a94df9a`: `agy` resolution, flag hygiene, path jail, OOM bounds), `verification/` (`cc0c583`: strict cross-provider critic, nonce evidence fence, verify flow), and `verify_phase2.py`/tests (`2270f0c`: loopback `trust_env=False` proxy bypass, test race & client cleanup); Graphify map refreshed (`6c6036d`).
- [x] Gate 6 (Closure) — Final baseline verified (`222 passed in 39.60s`, `87.02%` coverage, `0.063 ms` p50 / `0.614 ms` p99 fast-path `< 50 ms`, `65.52 MB` live RSS `<= 384 MB`, `ruff` + `mypy --strict` + `audit_harness_budget.py` clean), `implementationprogress.md` & `lessons.md` updated, Graphify map refreshed, and atomic handoff committed on `main`.

---

## Wave 3 — Phase 1A/1B & Phase 2 Retrofit (`[x]` Complete)
- [x] Slice 1 (`6b5d47c`) — Byte-identical prompt-cache static prefix (`MemoryStore.build_static_prefix()` + trailing `<dynamic_context>`) and `SOUL.md` / `_CRITIC_SYSTEM_PROMPT` ablation without CoT bloat.
- [x] Slice 2 (`8b653e0`) — Opt-in credit-guarded Amazon Ergo (`global.amazon.ergo-1.0`) tier in `config.py`, `router.py`, and `.env.example` (disabled by default for ₹0 mode, configurable Bedrock region, `reasoning.effort="low"`, `<= 32768` token cap, `supports_vision=False` / `supports_audio=False`, and `SUSHI_BEDROCK_DAILY_USD_CAP` fallback).
- [x] Slice 3 (`b9497da`) — Bounded context compaction (`compact_tool_output()`, `compact_retry_traces()`) and evidence-gated, deduplicated SQLite WAL+FTS5 compiled knowledge tier (`knowledge_notes` / `knowledge_notes_fts`, capped at `500` notes).
- [x] Slice 4 (`d5f68b0`) — File-backed bounded browser DOM snapshots (`BrowserHarness.dom_snapshot()` with temp artifact cleanup) and keyword-searchable deferred tool discovery (`get_baseline_tools()`, `discover_tools()`, `CuaMcpBridge.discover_tools()` favoring read-only tools).
- [x] Slice 5 (`a8f476a`) — `SafetyGate` reversibility audit (`is_reversible_action()`), `PROTECTED_PATH_PREFIXES` pre-mutation guard, and natural workspace file-delete phrasing routed through `FastPathRouter` + `SafetyGate(SafetyTier.RED)` in `/ws` & `app.py`.
- [x] Slice 6 — Verified (`235 passed in 33.62s`, `87.03%` coverage `>= 85%`, `ruff` + `mypy --strict` clean, `verify_phase2.py --skip-suite` `p99=0.309 ms` / `118.18 MB` RSS, `verify_phase3.py --live` `p99=0.343 ms` / `65.86 MB` RSS `<= 384 MB`); Graphify map refreshed and committed on `main`.
- [x] ACR 5A/5B Hardening — Resolved all 12 findings (`F1–F12`) across `memory.py`, `router.py`, `config.py`, `browser_harness.py`, `safety.py`, `os_primitives.py`, `fast_path.py`, and `app.py`: non-prefix `system`/`tool` isolation & deterministic `dynamic_state`/FTS5 tie-breaking; embedded multimodal & pre-flight/concurrent/streaming Ergo quota guards; UTF-8-safe snapshot bounds, `O_EXCL`/symlink/junction checks & `reap_idle()` temp cleanup; collapsed relative `..` protected-path checks, Windows NTFS junction blocks, fail-closed Tier-0 reversibility, ambiguous/extensionless workspace delete routing, and scoped WS `RuntimeError` + redacted error frames (`245 passed in 34.99s`, `87.06%` coverage `>= 85%`, `ruff` + `mypy --strict` + `audit_harness_budget.py` clean, `verify_phase3.py --live` `p99=0.401 ms` / `65.79 MB` RSS `<= 384 MB`).
- [x] Combined Delta Pass & ACR (`57c02de`, `b0f6822`, `f0123b7`, `67f7a9e`) — Completed Wave 1 harness/hook/budget hardening (`.agents/hooks.json` write-guard + `Stop` hook, `..`-collapsed `block_secrets.py`, `"Don't use..."` negative-trigger enforcement), Wave 2 `AgyCliBackend`/`VerificationPipeline` hardening (`\??\` & junction root checks, concurrent bounded stderr/stdout + plain stdout soft-denials, `usageMetadata` merging, `stdin` timeout & Windows pipe `OSError` isolation, oversized `repair_prompt` `stream-json` retry switch), and Wave 3 deltas (`ERGO_MIN_OUTPUT_TOKENS=8192`, `effort` defensive guard, XML-safe `<dynamic_context>` truncation + trailing assistant retry compaction, polite/vague delete routing) (`295 passed in 73.19s`, `87.50%` coverage `>= 85%`, `ruff` + `mypy --strict` + `audit_harness_budget.py` clean, `verify_phase3.py --live` `p99=1.402 ms < 50 ms` / `65.70 MB` RSS `<= 384 MB`, `agy` `1.5.20`).
- [x] **NEXT:** `Wave 4: Phase 4 Security Hardening Audit, 72-Hour RAM/Stability Soak Test & Post-Core Polish`

---

## Phase 4 — Security Hardening Audit, BYO Linux Split Bundle, 72h Soak & Post-Core Polish (`[x]` Complete)
- [x] Gate 0 — Context Boot & Recon (`295 passed in 61.63s`, `ruff` + `mypy --strict` + `audit_harness_budget.py` clean, Delta Gap Check all YES)
- [x] Gate 1 — Relentless Design Grill (Rounds 1–2, `Q1–Q14` resolved across security boundaries, dual-mode 72h soak, PWA Red cards, HP EliteBook mic calibration, and `verify_phase4.py`)
- [x] Gate 2 — Locked `docs/adr/008-phase4-security-soak-and-polish.md`, `spec.md`, `design.md`, and `GLOSSARY.md` (`AgySdkBackend` & unattended `/schedule` batch loops deferred to Phase 5)
- [x] Gate 3 — Vertical-slice `plan.md` & `tasks.md` (`speckit-analyze` + `gstack-plan-eng-review` passed; Gate 4A Slices 1–3, Gate 4B Slices 4–6)
- [x] Gate 4A (Slices 1–3, merged `52c0fb0` & `47509eb`) — Security hardening (`core/redaction.py`, `body/path_jail.py`, child-env scrub, ASGI security headers/CSWSH/CSRF, `deploy/byo-linux/{sushi.service,README.md}`), bounded SQLite WAL `TRUNCATE` + startup orphan approval sweep + shutdown hygiene, and `scripts/soak_runner.py` (`--chaos-drill` + `--analyze`) + accelerated soak suite (`313 passed`).
- [x] Gate 4B (Slices 4–6) —
  - Slice 4 (`7affd46`): Configurable `SUSHI_APPROVAL_TTL_S` (`120.0s` default) wired to `SafetyGate`, PWA `sw.js` `sushi-pwa-shell-v3`, `GET /api/approvals` boot/WS-open hydration, sticky auto-focused `#approvals-tray`, live countdown, structured details, duplicate-click lock, `EXPIRED — FAIL-CLOSED (Not Executed)` UI, mobile/desktop responsive polish (`>= 44px` tap targets), and native `/browser` E2E verification (`Deny`, `Approve`, `Expire` with `0` console errors).
  - Slice 5 (`744d795`): `SUSHI_MIC_DEVICE` & `SUSHI_CLAP_*` config validation and wiring into `VoiceWakeWorker`, native `default_samplerate` probing with `resolved_device`, bounded-backoff no-mic/hot-plug re-probing, and `uv run sushi mic-test` `.env` threshold recommendations.
  - Slice 6 (`343376a`): `scripts/verify_phase4.py` (`--live`, `--live-soak`, `--browser-e2e`, `--skip-suite`) + `tests/test_phase4_verification.py`; final gate passed (`324 passed in 68.25s`, `88.19%` coverage `>= 85%`, `ruff` + `mypy --strict` + `audit_harness_budget.py` clean, `1.046 ms` fast-path p99 `< 50 ms`, accelerated soak `steady_rss=69.72 MB` / `max_wal=3.95 MB` / `max_lag=14.14 ms`, `65.88 MB` live RSS `<= 384 MB`, `agy` `1.5.20`, Realtek mic `44100 Hz`), Graphify map refreshed.
- [x] Gate 5A/5B (ACR & Hardening, `7c1ef99`, `764b65e`, `2d06c55`) — Enforced WS `Origin`/scheme and POST CSRF checks in `relay/`, remediated Gate 5A security/soak/voice/test findings, and preserved `uvicorn.access` `record.args` tuple in `SecretRedactionFilter`.
- [x] Gate 6 (Live Verification Handoff & Closure) — Live HP EliteBook 840 G2 hardware verification passed: PWA Red-tier `[Approve]`/`[Deny]` card lifecycle verified, `uv run sushi mic-test` calibrated Realtek mic thresholds (`44100 Hz`), and 72-hour Session 1 soak telemetry tracking ready (`uv run python scripts/soak_runner.py` + `--analyze`); **NEXT:** `Phase 5 (Wave 5: Headless Batch Loops, /schedule Hygiene & Optional AgySdkBackend RSS Benchmark)`.

---

## Phase 5 — Headless Batch Pipeline, Hygiene Cadence, `AgySdkBackend` Gate & `v1.0.0` Polish (`[x]` Complete — Gates 0–6)
- [x] Gate 0–3 (`d5d2627`) — Context Boot, Design Grill, locked `docs/adr/009-headless-batch-pipeline-and-hygiene.md` & ADR-007 Phase 5 addendum, vertical-slice `plan.md` & `tasks.md`.
- [x] Gate 4A (Slices 1–2, `e889ead`, `b1867b1`, `2ffdc3b`) — Bounded headless batch runner (`src/sushi/bridge/batch.py`, `prompts/batch_manifest.schema.json`, `prompts/batch/default_target.md`, `sushi batch` CLI with 1-target dry-run default), `/schedule` PR-only hygiene templates (`prompts/hygiene/*.md`), `docs/lessons_archive.md`, and `scripts/audit_harness_budget.py` `<= 200`-line `lessons.md` + stale-worktree enforcement.
- [x] Gate 4B Slice 3 (`11b0209`) — Opt-in `AgySdkBackend` (`src/sushi/bridge/sdk_backend.py`) behind `AntigravityBackend` (`SUSHI_AGY_BACKEND=cli|sdk`, `[project.optional-dependencies] agy-sdk = ["google-antigravity>=0.1.24"]`) with canonical pre-tool path-jail + `SafetyGate` hook and `scripts/benchmark_agy_sdk.py`. Live isolated benchmark of `google-antigravity==0.1.24` measured `+42.95 MB` idle RSS delta on import (`37.33 MB -> 80.27 MB`, `1.95 s` import, `40.8 MiB` wheel) vs. `AgyCliBackend` (`0.00 MB` idle, `37.62 MB` peak), tripping `SDK_RSS_GATE_FAILED` (`> 20 MB` idle delta) and permanently locking `AgyCliBackend` (`SUSHI_AGY_BACKEND=cli`) as default in `docs/adr/007-verification-loop-and-antigravity-bridge.md`.
- [x] Gate 4B Slice 4 — Stdlib `scripts/agentshield_audit.py`, `scripts/verify_phase5.py` (`--live`, `--live-sdk-bench`, `--skip-suite`, `NO_PROXY`, `trust_env=False`, `>= 85%` cov, `< 50 ms` fast-path, `<= 384 MB` live RSS, 1-target batch dry-run with zero soft-denials), MIT `LICENSE`, `README.md` v1.0.0 alignment, `pyproject.toml` `version = "1.0.0"`, and refreshed Graphify map.
- [x] Gate 5 (ACR) — Hardened `BatchRunner` worktree parent-directory pruning and `monkeypatch.context()` scoping in `test_phase5_verification.py` (`audit_harness_budget.py` clean).
- [x] Gate 6 (Live Verification & Final Handoff) — Final baseline verified (`379 passed in 136.35s`, `88%` coverage `>= 85%`, `ruff` + `mypy --strict` + `audit_harness_budget.py` + `agentshield_audit.py` clean, `0.041 ms` p50 / `1.436 ms` p99 fast-path `< 50 ms`, `66.22 MB` live RSS `<= 384 MB`, 1-target batch dry-run PASSED with 0 soft-denials & clean worktree, `AgyCliBackend` locked as `SUSHI_AGY_BACKEND=cli` default); **Project Sushi `v1.0.0` (Phases 0–5) COMPLETE.**

---

## Phase 6 — Universal GUI, Tier 3 Cloud Vision, Verification Loop v2 & Night Watch (`[ ]` In Progress — Gate 4A Complete)
- [x] Gate 0 — Context Boot & Read-Only Recon (`389 passed in 127.80s`, `ruff` + `mypy --strict` clean, HEAD `7a1c03a`)
- [x] Gate 1 — Relentless Design Grill (Rounds 1–2, `Q1–Q10` resolved across Tier 3 DPI/privacy capture, `Windows-MCP` + Cua cursor probe, Win32 Amber overlay + non-Admin `USER_CONTROL`, Verification v2 collectors/Visual VLM Critic/Attempt-3 tier-shift/PWA Escalation Card, `Night Watch`, and lazy-import packaging)
- [x] Gate 2 — Locked [ADR 010](docs/adr/010-universal-gui-vision-verification-v2-and-night-watch.md), `spec.md`, `design.md`, `GLOSSARY.md`, `.env.example` (`009` retained for Phase 5)
- [x] Gate 3 — Vertical-slice `plan.md` & `tasks.md` (`speckit-analyze` + `gstack-plan-eng-review` passed; Part A Gate 4A Slices 1–2 strictly file-disjoint, Part B Gate 4B Slices 3–4)
- [x] Gate 4A (Chat 2: Slices 1–2) — Visual Eyes & Safe Interactive Hands complete (`413 passed in 133.06s`, `ruff` + `mypy --strict` clean, zero `torch`/`torchaudio`, `0.00 MB` lazy-import idle delta):
  - Slice 1 (`d2b7d7b`): Added `mss`/`pillow` (strictly lazy-imported), Phase 6 `SushiConfig` bounds (`vision_max_steps`, `amber_countdown_s`, `night_watch_lock_on_exit`, `clipboard_watch_enabled`, `disk_low_mb`), multimodal `ImagePart`/`ChatMessage.images` in `router.py` (Gemini `inlineData`, OpenRouter `image_url`, non-vision provider blocks), and `src/sushi/body/vision_grounding.py` (`VisionGroundingEngine` with Win32 `PrintWindow` GDI cleanup + `mss` fallback, Per-Monitor v2 DPI mapping, strict JSON validation, sensitive-window `VISION_PRIVACY_BLOCKED`, step cap, click-and-reverify, and `pyramid_escalate_tier3()`), verified by `tests/test_vision_grounding.py`.
  - Slice 2 (`09f3dab`): Added `src/sushi/body/windows_mcp.py` (`WindowsMcpAdapter` with `--exclude-tools PowerShell,Registry`, owner-task reap, `kill_proc_tree`), `src/sushi/body/consent_overlay.py` (Win32 `WS_EX_LAYERED|TRANSPARENT|TOPMOST|TOOLWINDOW` Amber overlay), `src/sushi/body/user_control.py` (`UserControlMonitor` active-only `40 ms` `GetLastInputInfo`/`GetCursorPos`/`VK_ESCAPE & 0x8000` takeover + `USER_CONTROL_TAKEOVER` audit), Cua synthetic cursor probe (`trycua/cua#8031` -> Win32 `SendInput` fallback) in `cua_mcp.py`, `SafetyGate` `USER_CONTROL` integration preserving `< 50 ms` Tier-0 fast-path, and lazy `body/__init__.py` exports, verified by `tests/test_windows_mcp_and_takeover.py`.
- [ ] **NEXT:** `Gate 4B (Chat 3): Implement Slices 3–4 (Verification v2 collectors, Visual VLM Critic, Attempt-3 tier-shift, PWA Escalation Card, NightWatchController, ProactiveMonitor & verify_phase6.py)`
