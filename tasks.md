# Phase 7 Tasks — Daily Jarvis Brain (`MCP Hub`, `Personal Cron`, `₹0 Urgent Calls`, `Self-Learning` & `Privacy Guard`)

**Rule:** Strict Red-first TDD (`tests/` written and verified failing before implementation in every slice). Zero `except: pass`, zero `shell=True`, `ruff check .` + `mypy src` (`--strict`) clean, `>= 85%` coverage, `NO_PROXY=127.0.0.1,localhost` + `trust_env=False` for loopback tests, `0.00 MB` idle RSS delta when unconfigured, `<= 384 MB` live RSS (`500 MB` hard cap), `< 50 ms` fast-path p99, and zero regressions on Phase 1A–6 tests.

---

# Part A — External Tool Hub & Native ₹0 Automation Engine (Gate 4A / Chat 2: Slices 1–2)

> **Parallel Execution Declaration:** Slice 1 and Slice 2 file surfaces are **100% strictly disjoint (`0` shared files)**. Chat 2 may execute Slice 1 and Slice 2 concurrently in isolated worktrees (`share` mode) and merge cleanly.

## Slice 1 — `McpHub`, `sushi-os-mcp` & Personal App Connectors
**Dependencies:** Phase 6 baseline (`440+ passed`).
**Exact Files Touched:**
- Create: `src/sushi/mcp/{__init__,hub,registry,os_mcp_server}.py`, `src/sushi/connectors/{__init__,google_oauth,gmail,calendar,github_cli,canva}.py`, `tests/test_phase7_mcp_and_connectors.py`
- Modify: `src/sushi/core/config.py`, `src/sushi/__init__.py`, `pyproject.toml`
**Simplicity Check:** Thin `FastMCP` wrapper over `os_primitives.py` (`0` duplicated OS logic); `httpx` REST + `gh` CLI (`shell=False`) instead of Node MCP bloat; Windows Credential Manager (DPAPI) via lazy `keyring`.

- [ ] **T1.1 (Red-First MCP Hub, `sushi-os-mcp` & Connectors Tests):** Create `tests/test_phase7_mcp_and_connectors.py` and confirm Red-first failure covering:
  - `SushiConfig` parses Phase 7 config defaults/overrides (`SUSHI_MCP_SERVERS_PATH`, `GOOGLE_OAUTH_CLIENT_ID`, `CANVA_MCP_URL`, `SUSHI_CRON_ENABLED`, `SUSHI_MORNING_BRIEF_CRON`, `SUSHI_TRIGGER_POLL_INTERVAL_S`, `SUSHI_REPLY_BUFFER_MINUTES`, `SUSHI_LOCAL_TRIGGER_SECRET`, `SUSHI_ALERT_ESCALATION_S`, `SUSHI_TWILIO_MAX_PER_HOUR`, `SUSHI_TWILIO_MAX_PER_DAY`, `SUSHI_PUBLIC_BASE_URL`, `SUSHI_PRIVACY_GUARD_ENABLED`, `SUSHI_PRIVACY_ALLOW_CF`, `AZURE_FOUNDRY_*`) and fails closed on `+91` `TWILIO_FROM_NUMBER`.
  - `McpHub` + `registry.py` do NOT spawn servers on init (`0` idle processes), spawn lazily on first `call_tool()`, reap after `idle_ttl_s`, enforce `discover_mcp_tools(query, top_k=5, max_schema_tokens=2000)` token budget cap, default external tools to `SafetyTier.GREEN` read-only, wrap external outputs in `<untrusted_evidence nonce="...">`, and reap all child trees on `aclose()`.
  - `os_mcp_server.py` (`sushi mcp-os`) registers `os_primitives.py` actions behind `SafetyGate` without duplicating OS logic.
  - `google_oauth.py` stores/reads tokens via Credential Manager / `TokenStoreProtocol` (never disk plaintext `token.json`); `gmail.py` creates drafts (`SafetyTier.YELLOW`) and forces send/delete through `SafetyTier.RED` (`120s` fail-closed); `calendar.py` reads/lists upcoming events; `github_cli.py` executes `gh` with `shell=False` + `scrub_child_env()`; `canva.py` stays disabled (`0 MB`) when `CANVA_MCP_URL` is unset.
- [ ] **T1.2 (Config, CLI & Dependencies):** Add Phase 7 fields + `+91` Twilio From validation to `src/sushi/core/config.py`, `sushi mcp-os` subcommand to `src/sushi/__init__.py`, and `keyring` (strictly lazy-imported) to `pyproject.toml`.
- [ ] **T1.3 (Implement `src/sushi/mcp/` & `src/sushi/connectors/`):** Implement `hub.py`, `registry.py`, `os_mcp_server.py`, `google_oauth.py`, `gmail.py`, `calendar.py`, `github_cli.py`, and `canva.py`.
- [ ] **T1.4 (Slice 1 Gate & Atomic Commit):** Run `NO_PROXY=127.0.0.1,localhost uv run pytest tests/test_phase7_mcp_and_connectors.py tests/test_config.py`, `uv run ruff check .`, `uv run mypy src`; commit `feat(mcp): add lazy McpHub, sushi-os-mcp, and personal app connectors`.

---

## Slice 2 — `PersonalCronEngine`, `LocalTriggerEngine`, `MorningBrief` & Local `npx n8n` Webhook
**Dependencies:** Phase 6 baseline (`440+ passed`). *(Disjoint from Slice 1.)*
**Exact Files Touched:**
- Create: `src/sushi/scheduler/{__init__,personal_cron,local_triggers,morning_brief}.py`, `tests/test_phase7_scheduler_and_triggers.py`
- Modify: `src/sushi/core/memory.py`, `src/sushi/server/app.py`
**Simplicity Check:** Pure-Python `asyncio` scheduler + SQLite `cron_jobs`/`trigger_rules`/`trigger_queue` inside `sushi.db`; zero Docker Desktop, zero paid Cloud n8n, strictly separate from Phase 5 `prompts/hygiene/`.

- [ ] **T2.1 (Red-First Scheduler & Trigger Engine Tests):** Create `tests/test_phase7_scheduler_and_triggers.py` and confirm Red-first failure covering:
  - Idempotent SQLite migrations in `MemoryStore` (`cron_jobs`, `trigger_rules`, `trigger_queue`) survive existing `sushi.db` upgrade with zero data loss.
  - `PersonalCronEngine` parses natural-language schedules (e.g., `"every weekday at 8:30am"`, `"monthly on the 1st"`), runs `8:30 AM` Morning Brief (`morning_brief.py`) and monthly **TELOS Drift Audit** against `SOUL.md`/`USER.md`, fires `catch_up_missed=True` jobs once on simulated sleep/wake within `4h`, and skips standard missed jobs.
  - `LocalTriggerEngine` applies deterministic spam quarantine & newsletter whitelist rules, creates draft-only Gmail replies (never auto-sends), stages the **7-minute reply buffer** in `trigger_queue`, and skips polling cleanly when OAuth is unconfigured (`0 MB`).
  - `POST /api/webhooks/local-trigger` rejects missing/invalid `X-Sushi-Trigger-Secret` (`401`/`403`), wraps accepted `npx n8n` payloads in `<untrusted_evidence nonce="...">`, and lifespan shutdown cancels all scheduler/trigger tasks (`0` leaked tasks).
- [ ] **T2.2 (Implement Migrations, `src/sushi/scheduler/` & Webhook/Lifespan):** Add SQLite tables/CRUD to `src/sushi/core/memory.py`, implement `personal_cron.py`, `morning_brief.py`, and `local_triggers.py`, and wire `POST /api/webhooks/local-trigger` + `lifespan` start/stop in `src/sushi/server/app.py`.
- [ ] **T2.3 (Slice 2 Gate & Atomic Commit):** Run `NO_PROXY=127.0.0.1,localhost uv run pytest tests/test_phase7_scheduler_and_triggers.py tests/test_memory.py tests/test_server.py`, `uv run ruff check .`, `uv run mypy src`; commit `feat(scheduler): add native PersonalCronEngine, LocalTriggerEngine, and local webhook bridge`.

---

# Part B — Urgent Calls, Privacy Router, Self-Learning, Runtime Skills & Live Gate (Gate 4B / Chat 3: Slices 3–4)

## Slice 3 — 3-Tier Urgent Calling Cascade (`+91` Compliant) & `PrivacyRouterGuard`
**Dependencies:** Slices 1–2 complete.
**Exact Files Touched:**
- Create: `src/sushi/core/privacy_guard.py`, `tests/test_phase7_urgent_calls_and_privacy.py`
- Modify: `src/sushi/channels/urgent_alerts.py`, `src/sushi/core/router.py`, `src/sushi/core/memory.py`, `src/sushi/server/app.py`
**Simplicity Check:** Pure `httpx` CallMeBot + Twilio REST/TwiML (zero heavy `twilio` SDK bloat), stdlib `hmac` `X-Twilio-Signature` check, deterministic regex + Shannon-entropy PII classifier (`< 1 ms`).

- [ ] **T3.1 (Red-First Urgent Cascade & Privacy Guard Tests):** Create `tests/test_phase7_urgent_calls_and_privacy.py` and confirm Red-first failure covering:
  - `UrgentCallCascade` fires Tier 1A (`ntfy` P5) + Tier 1B (CallMeBot Telegram Voice Call, `<= 256` chars, URL-encoded, `?user=`/`?text=` redacted in logs/errors) in parallel.
  - Escalation timer fires Tier 2 Twilio (`<Say>` + `<Gather numDigits="1">`) after `60s` ONLY when unacknowledged and configured; cancels cleanly when `POST /api/alerts/{id}/ack` or TwiML digit `1` arrives; rejects `+91` `TWILIO_FROM_NUMBER` fail-closed; validates `X-Twilio-Signature`; enforces `3/hr` & `10/day` rate limits in `urgent_call_log`.
  - `PrivacyRouterGuard` detects `[private]`, PAN, Aadhaar, card/bank numbers, passwords, and high-entropy/prefix API keys before `LLMRouter` dispatch; blocks Google AI Studio (`gemini`) free keys; routes to opt-in Azure AI Foundry (or opted-in Cloudflare Workers AI); fails closed (`PrivacyBlockedError` + WS `privacy_blocked` redacted-retry prompt) when unconfigured.
- [ ] **T3.2 (Implement `privacy_guard.py`, Urgent Cascade & Router/Server Wiring):** Add `urgent_call_log` migration to `memory.py`, implement `UrgentCallCascade` in `urgent_alerts.py`, implement `privacy_guard.py` + Azure Foundry / CF privacy routing in `router.py`, and add `/api/alerts/{id}/ack`, `/api/twilio/{twiml,gather}`, and `privacy_blocked`/`urgent_call_status` WS handlers in `app.py`.
- [ ] **T3.3 (Slice 3 Gate & Atomic Commit):** Run `NO_PROXY=127.0.0.1,localhost uv run pytest tests/test_phase7_urgent_calls_and_privacy.py tests/test_router.py`, `uv run ruff check .`, `uv run mypy src`; commit `feat(alerts,privacy): add 3-tier CallMeBot/Twilio cascade and PrivacyRouterGuard`.

---

## Slice 4 — `SkillDistiller`, 3-Layer Progressive Memory, Runtime Skill Pack & `verify_phase7.py`
**Dependencies:** Slices 1–3 complete.
**Exact Files Touched:**
- Create: `src/sushi/learning/{__init__,skill_distiller,skill_scanner}.py`, `skills/runtime/{outskill-analyst,outskill-acr,fabric-extract-wisdom,fabric-analyze-claims,fabric-secure-by-design,fabric-rate-content,fabric-youtube-transcript}/SKILL.md`, `scripts/verify_phase7.py`, `tests/test_phase7_learning_memory_and_gate.py`
- Modify: `src/sushi/core/memory.py`, `src/sushi/verification/pipeline.py`, `src/sushi/server/app.py`, `src/sushi/server/static/{app.js,styles.css,sw.js}`, `implementationprogress.md`, `lessons.md`, `docs/codebase-map/{GRAPH_REPORT.md,graph.json}`
**Simplicity Check:** Deterministic stdlib static security scanner + SQLite FTS5 `memory_observations` (zero ChromaDB/embeddings), `SKILL.md` markdown modules (`0 MB` idle).

- [ ] **T4.1 (Red-First Self-Learning, 3-Layer Memory, Skills & Phase 7 Gate Tests):** Create `tests/test_phase7_learning_memory_and_gate.py` and confirm Red-first failure covering:
  - `SkillDistiller` ignores single-step trivial Stage 3 `PASS` tasks, drafts `SKILL.md` only on `>= 2` tool calls or repeated workflows, passes/fails `skill_scanner.py` (blocks `shell=True`/subprocess, unexpected HTTP exfil, secret reads, prompt injection, `>= 1,024` char descriptions, missing `"Don't use for..."` negative triggers), and gates disk write + Git commit behind `SafetyTier.RED` (`skills.write_approval: true`).
  - `MemoryStore` v2 implements `search(query, limit)` → `timeline(anchor_id, before, after)` → `get_observations(ids)`, enforces `MEMORY.md <= 2,200` chars and `USER.md <= 1,375` chars while preserving byte-identical `build_static_prefix()` prompt caching, and blocks unapproved Tier-3 writes (`memory.write_approval: true`).
  - All 7 `skills/runtime/*/SKILL.md` files pass frontmatter, `< 1,024`-char description, negative-trigger, and static security scan validation.
- [ ] **T4.2 (Implement `src/sushi/learning/`, `MemoryStore` v2, Runtime Skills, PWA Card & `verify_phase7.py`):**
  - Implement `skill_scanner.py` and `skill_distiller.py`; wire Stage 3 `PASS` hook in `verification/pipeline.py`.
  - Add `skill_drafts` + `memory_observations` FTS5 3-layer API and `2,200`/`1,375` char caps to `memory.py`; wire `skill_draft_proposed` + `privacy_blocked` PWA cards (`sw.js` `sushi-pwa-shell-v5`) in `app.py` / `static/`.
  - Author the 7 curated `skills/runtime/*/SKILL.md` modules and `scripts/verify_phase7.py` (`--live`, `NO_PROXY`, `trust_env=False`, `>= 85%` cov, `< 50 ms` fast-path p99, `<= 384 MB` live RSS, `0.00 MB` unconfigured idle delta, Phase 7 adversarial checks).
- [ ] **T4.3 (Full Gate Verification & Phase 7 Closure):** Run `NO_PROXY=127.0.0.1,localhost uv run python scripts/verify_phase7.py --live`, `audit_harness_budget.py`, `agentshield_audit.py`, and `update_graph.py`; update `tasks.md`, `implementationprogress.md`, and `lessons.md` (`<= 200` lines), and commit atomically.
