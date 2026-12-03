# Phase 7 Implementation Plan — Daily Jarvis Brain (`MCP Hub`, `Personal Cron`, `₹0 Urgent Calls`, `Self-Learning` & `Privacy Guard`)

**Spec & Contract Sources:** [ADR 011](docs/adr/011-mcp-hub-personal-cron-urgent-calls-self-learning-and-privacy.md) *(numbered `011` because `010` is occupied by Phase 6)* · [spec.md](spec.md) · [design.md](design.md) · [GLOSSARY.md](GLOSSARY.md) · [constitution.md](.specify/memory/constitution.md)
**Baseline:** Phase 6 Complete (`440+ passed`, `ruff` + `mypy --strict` + `audit_harness_budget.py` clean, `122.18 MiB` live RSS `<= 384 MB`, `6.544 ms` fast-path p99 `< 50 ms`, HEAD `468cd05`)
**Execution Split:** **Part A (Gate 4A / Chat 2: Slices 1–2 — External Tool Hub & Native ₹0 Automation Engine)** and **Part B (Gate 4B / Chat 3: Slices 3–4 — Urgent Calls, Privacy Router, Self-Learning, Runtime Skills & Live Gate)**, strict Red-first TDD.
**Slice 1 & Slice 2 File-Surface Disjointness:** **YES — 100% strictly disjoint (`0` shared files).** Slice 1 owns `src/sushi/mcp/`, `src/sushi/connectors/`, `src/sushi/core/config.py`, `src/sushi/__init__.py`, and `pyproject.toml`. Slice 2 owns `src/sushi/scheduler/`, `src/sushi/core/memory.py` (cron/trigger migrations), and `src/sushi/server/app.py` (local-trigger webhook + lifespan wiring).

---

## Architecture & Dependency DAG (Zero Cycles)

```mermaid
flowchart TD
    Core["Existing Core: config.py + router.py + memory.py + safety.py + os_primitives.py + urgent_alerts.py + verification/ + server/app.py"]
    S1["Slice 1 (Gate 4A): mcp/{hub,registry,os_mcp_server}.py + connectors/{google_oauth,gmail,calendar,github_cli,canva}.py + config.py + __init__.py"]
    S2["Slice 2 (Gate 4A): scheduler/{personal_cron,local_triggers,morning_brief}.py + memory.py (cron/triggers) + server/app.py (webhook/lifespan)"]
    S3["Slice 3 (Gate 4B): channels/urgent_alerts.py + core/privacy_guard.py + core/router.py + memory.py (urgent_call_log) + server/app.py (Twilio/ack/privacy)"]
    S4["Slice 4 (Gate 4B): learning/{skill_distiller,skill_scanner}.py + core/memory.py v2 (3-layer/caps) + verification/pipeline.py + skills/runtime/ + verify_phase7.py + Graphify"]

    Core --> S1
    Core --> S2
    S1 --> S2
    S2 --> S3
    S3 --> S4
```

---

## `speckit-analyze` & `gstack-plan-eng-review` Audit Findings (Baked Into Slices)

1. **Zero Spec-vs-Plan-vs-Tasks Drift (ADR `011` Numbering):**
   - `docs/adr/010-universal-gui-vision-verification-v2-and-night-watch.md` already exists from Phase 6, so Phase 7 is locked in [ADR 011](docs/adr/011-mcp-hub-personal-cron-urgent-calls-self-learning-and-privacy.md) (`spec.md`, `design.md`, `plan.md`, and `tasks.md` share identical module paths and contracts).
2. **Token-Budget Blowout Guard (`Slice 1`):**
   - `McpHub` + `registry.py` MUST NEVER inject all configured MCP tool schemas into an LLM prompt. `discover_mcp_tools(query, top_k=5, max_schema_tokens=2000)` uses BM25/keyword ranking over cached descriptors and enforces a hard `2,000`-token schema ceiling per turn, keeping idle MCP server RSS at `0.00 MB` via lazy spawn + `60s` idle reap (`kill_proc_tree()`).
3. **OAuth / Credential Leak Prevention (`Slices 1, 3`):**
   - `google_oauth.py` MUST store refresh tokens in Windows Credential Manager (DPAPI) via lazy-imported `keyring` (or DPAPI helper) — never plaintext `token.json`.
   - `urgent_alerts.py` MUST URL-encode CallMeBot TTS messages (`<= 256` chars), apply `redact_secrets()` before dispatch, and scrub `?user=` / `?text=` query params from all logs/exceptions.
   - `TWILIO_FROM_NUMBER` starting with `+91` MUST fail closed before any HTTP call; `POST /api/twilio/{twiml,gather}` MUST verify `X-Twilio-Signature` HMAC-SHA1 in constant time.
4. **Async Scheduler Races, Shutdown Cleanup & SQLite Migration Safety (`Slices 2, 3, 4`):**
   - All `MemoryStore` schema additions (`cron_jobs`, `trigger_rules`, `trigger_queue`, `urgent_call_log`, `skill_drafts`, `memory_observations` + FTS5) MUST use idempotent `CREATE TABLE IF NOT EXISTS` / `CREATE VIRTUAL TABLE IF NOT EXISTS` + `ALTER TABLE` guards so existing `sushi.db` files migrate cleanly without data loss.
   - `PersonalCronEngine` and `LocalTriggerEngine` run under a single `asyncio.Lock` per tick/write, record `last_run_at`/`next_run_at` atomically inside SQLite, and cancel cleanly in `server/app.py` `lifespan` `finally` alongside `McpHub.aclose()` and any active `60s` Twilio escalation timers (`0` leaked tasks).
5. **RAM & Privacy Guardrails (`Slices 1–4`):**
   - Optional/new dependencies (`keyring` if added) are lazy-imported (`0.00 MB` idle RSS delta); `PrivacyRouterGuard` executes pure-Python compiled regex + Shannon entropy (`< 1 ms`) BEFORE `LLMRouter` dispatch, blocking `[private]`/PAN/Aadhaar/secret payloads from Google AI Studio free keys (`PrivacyBlockedError` fail-closed when Azure Foundry & CF opt-in are absent).

---

## Vertical Slices, Exact File Surfaces & Red-First Oracles

| Chat | Slice | Exact Files Touched (Create / Modify) | Red-Capable Verification Oracle | Commit Boundary |
| --- | --- | --- | --- | --- |
| **Gate 4A (Chat 2)** | **1** | **Create:** `src/sushi/mcp/{__init__,hub,registry,os_mcp_server}.py`, `src/sushi/connectors/{__init__,google_oauth,gmail,calendar,github_cli,canva}.py`, `tests/test_phase7_mcp_and_connectors.py`<br>**Modify:** `src/sushi/core/config.py`, `src/sushi/__init__.py`, `pyproject.toml` | `NO_PROXY=127.0.0.1,localhost uv run pytest tests/test_phase7_mcp_and_connectors.py` | `feat(mcp): add lazy McpHub, sushi-os-mcp, and personal app connectors` |
| **Gate 4A (Chat 2)** | **2** | **Create:** `src/sushi/scheduler/{__init__,personal_cron,local_triggers,morning_brief}.py`, `tests/test_phase7_scheduler_and_triggers.py`<br>**Modify:** `src/sushi/core/memory.py`, `src/sushi/server/app.py` | `NO_PROXY=127.0.0.1,localhost uv run pytest tests/test_phase7_scheduler_and_triggers.py` | `feat(scheduler): add native PersonalCronEngine, LocalTriggerEngine, and local webhook bridge` |
| **Gate 4B (Chat 3)** | **3** | **Create:** `src/sushi/core/privacy_guard.py`, `tests/test_phase7_urgent_calls_and_privacy.py`<br>**Modify:** `src/sushi/channels/urgent_alerts.py`, `src/sushi/core/router.py`, `src/sushi/core/memory.py`, `src/sushi/server/app.py` | `NO_PROXY=127.0.0.1,localhost uv run pytest tests/test_phase7_urgent_calls_and_privacy.py` | `feat(alerts,privacy): add 3-tier CallMeBot/Twilio cascade and PrivacyRouterGuard` |
| **Gate 4B (Chat 3)** | **4** | **Create:** `src/sushi/learning/{__init__,skill_distiller,skill_scanner}.py`, `skills/runtime/{outskill-analyst,outskill-acr,fabric-extract-wisdom,fabric-analyze-claims,fabric-secure-by-design,fabric-rate-content,fabric-youtube-transcript}/SKILL.md`, `scripts/verify_phase7.py`, `tests/test_phase7_learning_memory_and_gate.py`<br>**Modify:** `src/sushi/core/memory.py`, `src/sushi/verification/pipeline.py`, `src/sushi/server/app.py`, `src/sushi/server/static/{app.js,styles.css,sw.js}`, `implementationprogress.md`, `lessons.md`, `docs/codebase-map/{GRAPH_REPORT.md,graph.json}` | `NO_PROXY=127.0.0.1,localhost uv run pytest tests/test_phase7_learning_memory_and_gate.py` | `feat(phase7): add SkillDistiller, 3-layer memory, runtime skills, and verify_phase7 gate` |
