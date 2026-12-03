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

- [x] **T1.1 (Red-First MCP Hub, `sushi-os-mcp` & Connectors Tests):** Created `tests/test_mcp_hub.py` and `tests/test_personal_connectors.py` and confirmed Red-first failure covering:
  - `SushiConfig` parses Phase 7 config defaults/overrides (`SUSHI_MCP_SERVERS_PATH`, `GOOGLE_OAUTH_CLIENT_ID`, `CANVA_MCP_URL`, `SUSHI_CRON_ENABLED`, `SUSHI_MORNING_BRIEF_CRON`, `SUSHI_TRIGGER_POLL_INTERVAL_S`, `SUSHI_REPLY_BUFFER_MINUTES`, `SUSHI_LOCAL_TRIGGER_SECRET`/`SUSHI_LOCAL_WEBHOOK_SECRET`, `SUSHI_ALERT_ESCALATION_S`, `SUSHI_TWILIO_MAX_PER_HOUR`, `SUSHI_TWILIO_MAX_PER_DAY`, `SUSHI_PUBLIC_BASE_URL`, `SUSHI_PRIVACY_GUARD_ENABLED`, `SUSHI_PRIVACY_ALLOW_CF`, `AZURE_FOUNDRY_*`) and fails closed on `+91` `TWILIO_FROM_NUMBER`.
  - `McpHub` + `registry.py` do NOT spawn servers on init (`0` idle processes), spawn lazily on first `call_tool()`, reap after `idle_ttl_s`, enforce `search_tools`/`discover_mcp_tools(query, limit=5, max_schema_tokens=2000)` token budget cap, default external tools to `SafetyTier.GREEN` read-only, wrap external outputs in `<untrusted_evidence nonce="...">`, and reap all child trees on `aclose()`.
  - `os_mcp_server.py` (`sushi mcp-os`) registers `os_primitives.py` actions behind `SafetyGate` without duplicating OS logic.
  - `google_oauth.py` stores/reads tokens via Credential Manager / `TokenStoreProtocol` (never disk plaintext `token.json`); `gmail.py` creates drafts (`SafetyTier.YELLOW`) and forces send/delete through `SafetyTier.RED` (`120s` fail-closed); `calendar.py` reads/lists upcoming events; `github_cli.py` executes `gh` with `shell=False` + `scrub_child_env()`; `canva.py` stays disabled (`0 MB`) when `CANVA_MCP_URL` is unset.
- [x] **T1.2 (Config, CLI & Dependencies):** Added Phase 7 fields + `+91` Twilio From validation to `src/sushi/core/config.py`, `sushi mcp-os` subcommand to `src/sushi/__init__.py`, and `keyring` (strictly lazy-imported) to `pyproject.toml`.
- [x] **T1.3 (Implement `src/sushi/mcp/` & `src/sushi/connectors/`):** Implemented `hub.py`, `registry.py`, `os_mcp_server.py`, `google_oauth.py`, `gmail.py`, `calendar.py`, `github_cli.py`, and `canva.py`.
- [x] **T1.4 (Slice 1 Gate & Atomic Commit):** Passed `NO_PROXY=127.0.0.1,localhost uv run pytest tests/test_mcp_hub.py tests/test_personal_connectors.py tests/test_config.py tests/test_safety_and_os_primitives.py` (`65 passed`), `uv run ruff check .`, `uv run mypy src`; committed `79ba174` (`feat(mcp): add lazy MCP hub, sushi-os-mcp, and personal app connectors`).

---

## Slice 2 — `PersonalCronEngine`, `LocalTriggerEngine`, `MorningBrief` & Local `npx n8n` Webhook
**Dependencies:** Phase 6 baseline (`440+ passed`). *(Disjoint from Slice 1.)*
**Exact Files Touched:**
- Create: `src/sushi/scheduler/{__init__,personal_cron,local_triggers,morning_brief}.py`, `tests/test_phase7_scheduler_and_triggers.py`
- Modify: `src/sushi/core/memory.py`, `src/sushi/server/app.py`
**Simplicity Check:** Pure-Python `asyncio` scheduler + SQLite `cron_jobs`/`trigger_rules`/`trigger_queue` inside `sushi.db`; zero Docker Desktop, zero paid Cloud n8n, strictly separate from Phase 5 `prompts/hygiene/`.

- [x] **T2.1 (Red-First Scheduler & Trigger Engine Tests):** Created `tests/test_personal_cron.py` and `tests/test_local_triggers.py` and confirmed Red-first failure covering:
  - Idempotent SQLite migrations in `MemoryStore` (`cron_jobs`, `trigger_rules`, `trigger_queue`, `trigger_dedup`) survive existing `sushi.db` upgrade with zero data loss.
  - `PersonalCronEngine` parses natural-language schedules (e.g., `"daily 8:30 AM IST"`, `"every weekday at 8:30am"`, `"weekly Sunday"`, `"monthly 1st"`), runs `8:30 AM` Morning Brief (`morning_brief.py`) and monthly **TELOS Drift Audit** against `SOUL.md`/`USER.md`, fires `catch_up_missed=True` jobs once on simulated sleep/wake within `4h`, and skips standard missed jobs.
  - `LocalTriggerEngine` applies deterministic spam quarantine, newsletter whitelist, and lead rules, creates draft-only Gmail replies (never auto-sends), stages the **7-minute reply buffer** in `trigger_queue` with instant cancel, deduplicates in SQLite, and skips polling cleanly when OAuth is unconfigured (`0 MB`).
  - `POST /api/webhooks/local-trigger` enforces true loopback (rejects remote IPs & proxy headers) + constant-time `X-Sushi-Trigger-Secret`/`X-Sushi-Trigger-Signature` validation (`401`/`403`), wraps accepted `npx n8n` payloads in `<untrusted_evidence nonce="...">`, and lifespan shutdown cancels all scheduler/trigger tasks (`0` leaked tasks).
- [x] **T2.2 (Implement Migrations, `src/sushi/scheduler/` & Webhook/Lifespan):** Added SQLite tables/CRUD to `src/sushi/core/memory.py`, implemented `personal_cron.py`, `morning_brief.py`, and `local_triggers.py`, and wired `POST /api/webhooks/local-trigger` + `lifespan` start/stop in `src/sushi/server/app.py`.
- [x] **T2.3 (Slice 2 Gate & Atomic Commit):** Passed `NO_PROXY=127.0.0.1,localhost uv run pytest` (`460 passed`), `uv run ruff check .`, `uv run mypy src` (`63 source files`), `audit_harness_budget.py`, `agentshield_audit.py`, `85.93 MB` RSS `<= 384 MB`, `1.631 ms` fast-path `< 50 ms`; committed `feat(scheduler): add native personal cron, morning brief, local trigger engine, and loopback webhook`.

---

# Part B — Urgent Calls, Privacy Router, Self-Learning, Runtime Skills & Live Gate (Gate 4B / Chat 3: Slices 3–4)

## Slice 3 — 3-Tier Urgent Calling Cascade (`+91` Compliant) & `PrivacyRouterGuard`
**Dependencies:** Slices 1–2 complete.
**Exact Files Touched:**
- Create: `src/sushi/core/privacy_guard.py`, `tests/test_phase7_urgent_calls_and_privacy.py`
- Modify: `src/sushi/channels/urgent_alerts.py`, `src/sushi/core/router.py`, `src/sushi/core/memory.py`, `src/sushi/server/app.py`
**Simplicity Check:** Pure `httpx` CallMeBot + Twilio REST/TwiML (zero heavy `twilio` SDK bloat), stdlib `hmac` `X-Twilio-Signature` check, deterministic regex + Shannon-entropy PII classifier (`< 1 ms`).

- [x] **T3.1 (Red-First Urgent Cascade & Privacy Guard Tests):** Created `tests/test_urgent_call_cascade.py` & `tests/test_privacy_router_guard.py` and confirmed Red-first failure covering:
  - `UrgentCallCascade` fires Tier 1A (`ntfy` P5) + Tier 1B (CallMeBot Telegram Voice Call, `<= 256` chars, URL-encoded, `?user=`/`?text=` redacted in logs/errors) in parallel.
  - Escalation timer fires Tier 2 Twilio (`<Say>` + `<Gather numDigits="1">`) after `60s` ONLY when unacknowledged and configured; cancels cleanly when `POST /api/alerts/{id}/ack` or TwiML digit `1` arrives; rejects `+91` `TWILIO_FROM_NUMBER` fail-closed; validates `X-Twilio-Signature`; enforces `3/hr` & `10/day` rate limits in `urgent_call_log`.
  - `PrivacyRouterGuard` detects `[private]`, PAN, Aadhaar, card/bank numbers, passwords, and high-entropy/prefix API keys before `LLMRouter` dispatch; blocks Google AI Studio (`gemini`) free keys; routes to opt-in Azure AI Foundry (or opted-in Cloudflare Workers AI); fails closed (`PrivacyBlockedError` + WS `privacy_blocked` redacted-retry prompt) when unconfigured.
- [x] **T3.2 (Implement `privacy_guard.py`, Urgent Cascade & Router/Server Wiring):** Added `urgent_call_log` migration to `memory.py`, implemented `UrgentCallCascade` in `urgent_alerts.py`, implemented `privacy_guard.py` + Azure Foundry / CF privacy routing in `router.py`, and added `/api/alerts/{id}/ack`, `/api/twilio/{twiml,gather}`, and `privacy_blocked`/`urgent_call_status` WS handlers in `app.py`.
- [x] **T3.3 (Slice 3 Gate & Atomic Commit):** Committed Slice 3 (`4e5f7f6`, `feat(alerts,router): add urgent call cascade, PII privacy guard, and Azure Foundry tier`) with `40 passed`, `ruff`, and `mypy` clean.

---

## Slice 4 — `SkillDistiller`, 3-Layer Progressive Memory, Runtime Skill Pack & `verify_phase7.py`
**Dependencies:** Slices 1–3 complete.
**Exact Files Touched:**
- Create: `src/sushi/learning/{__init__,skill_distiller,skill_scanner,skill_loader,youtube_transcript}.py`, `skills/runtime/{outskill-analyst,outskill-acr,fabric-extract-wisdom,fabric-analyze-claims,fabric-secure-by-design,fabric-rate-content,fabric-youtube-transcript}/SKILL.md`, `scripts/verify_phase7.py`, `tests/test_{skill_distiller_and_scanner,memory_progressive_v2,runtime_skills,phase7_verification}.py`
- Modify: `src/sushi/core/memory.py`, `src/sushi/scheduler/personal_cron.py`, `src/sushi/verification/{models,pipeline}.py`, `src/sushi/server/app.py`, `src/sushi/server/static/{app.js,styles.css,sw.js}`, `tasks.md`, `implementationprogress.md`, `lessons.md`, `docs/codebase-map/{GRAPH_REPORT.md,graph.json}`
**Simplicity Check:** Deterministic stdlib static security scanner + SQLite FTS5 `memory_observations` (zero ChromaDB/embeddings), `SKILL.md` markdown modules (`0 MB` idle).

- [x] **T4.1 (Red-First Self-Learning, 3-Layer Memory, Skills & Phase 7 Gate Tests):** Created `tests/test_skill_distiller_and_scanner.py`, `tests/test_memory_progressive_v2.py`, `tests/test_runtime_skills.py`, and `tests/test_phase7_verification.py` and confirmed Red-first failure covering:
  - `SkillDistiller` ignores single-step trivial Stage 3 `PASS` tasks, drafts `SKILL.md` only on `>= 2` tool calls or repeated workflows, passes/fails `skill_scanner.py` (blocks `shell=True`/subprocess, unexpected HTTP exfil, secret reads, prompt injection, `>= 1,024` char descriptions, missing `"Don't use for..."` negative triggers), and gates disk write + Git commit behind `SafetyTier.RED` (`skills.write_approval: true`).
  - `MemoryStore` v2 implements `search(query, limit)` → `timeline(anchor_id, before, after)` → `get_observations(ids)`, enforces `MEMORY.md <= 2,200` chars and `USER.md <= 1,375` chars while preserving byte-identical `build_static_prefix()` prompt caching, and blocks unapproved Tier-3 writes (`memory.write_approval: true`).
  - All 7 `skills/runtime/*/SKILL.md` files pass frontmatter, `< 1,024`-char description, negative-trigger, and static security scan validation.
- [x] **T4.2 (Implement `src/sushi/learning/`, `MemoryStore` v2, Runtime Skills, PWA Card & `verify_phase7.py`):**
  - Implemented `skill_scanner.py`, `skill_distiller.py`, `skill_loader.py`, and `youtube_transcript.py`; wired Stage 3 `PASS` hook in `verification/{models,pipeline}.py`.
  - Added `skill_drafts` + `memory_observations` FTS5 3-layer API and `2,200`/`1,375` char caps to `memory.py` + `TelosDriftReport` enhancements in `personal_cron.py`; wired `skill_draft_proposed` + `privacy_blocked` + `urgent_call_status` PWA cards (`sw.js` `sushi-pwa-shell-v5`) in `app.py` / `static/`.
  - Authored the 7 curated `skills/runtime/*/SKILL.md` modules and `scripts/verify_phase7.py` (`--live`, `NO_PROXY`, `trust_env=False`, `>= 85%` cov, `< 50 ms` fast-path p99, `<= 384 MB` live RSS, 7-vector Phase 7 adversarial suite).
- [x] **T4.3 (Full Gate Verification & Phase 7 Closure):** Verified `scripts/verify_phase7.py --live` (`489 passed`, `85.05%` cov, `6.25 ms` fast-path p99, `1.465 ms` FTS5 recall, `92.52 MiB` live RSS), `audit_harness_budget.py`, `agentshield_audit.py`, and `update_graph.py`; updated docs/lessons and committed atomically.
