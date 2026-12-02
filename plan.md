# Phase 4 Implementation Plan — Security Hardening, 72-Hour Soak & Post-Core Polish

**Spec & Contract Sources:** [ADR 008](docs/adr/008-phase4-security-soak-and-polish.md) · [spec.md](spec.md) · [design.md](design.md) · [constitution.md](.specify/memory/constitution.md)
**Baseline:** Phase 3 + Waves 1–3 Complete (`295 passed in 61.63s`, `ruff` + `mypy --strict` + `audit_harness_budget.py` clean, `1.402 ms` fast-path p99 `< 50 ms`, `65.70 MB` live RSS `<= 384 MB`)
**Execution Split:** **Gate 4A (Chat 2: Slices 1–3 — Security Hardening, Stability & 72h Soak Harness)** and **Gate 4B (Chat 3: Slices 4–6 — PWA Polish, Mic Calibration & `verify_phase4.py`)**, strict Red-first TDD.
**Phase 5 Deferral:** `AgySdkBackend` benchmarking and unattended `/schedule` batch loops remain explicitly deferred to Phase 5 (Wave 5).

---

## Architecture & Dependency DAG (Zero Cycles)

```mermaid
flowchart TD
    Core["Existing Core: config.py + router.py + memory.py + safety.py + os_primitives.py + server/{app,auth}.py + bridge/* + voice/*"]
    S1["Slice 1: core/redaction.py + body/path_jail.py + child-env scrub + ASGI headers/CSWSH/CSRF + deploy/byo-linux/"]
    S2["Slice 2: memory.py WAL TRUNCATE cap + startup orphan approval sweep + watchdog/shutdown leak hardening"]
    S3["Slice 3: scripts/soak_runner.py (72h telemetry + --chaos-drill + --analyze) + tests/test_phase4_soak.py"]
    S4["Slice 4: PWA Red-tier cards & UI overhaul (static/*, sw.js v3, configurable TTL) + Playwright /browser E2E"]
    S5["Slice 5: config.py SUSHI_CLAP_* + clap_vad.py native rate probe, hot-plug re-probe & mic-test calibration"]
    S6["Slice 6: scripts/verify_phase4.py (--live / --live-soak / --browser-e2e) + Graphify refresh & closure"]

    Core --> S1
    S1 --> S2
    S2 --> S3
    S1 --> S4
    S2 --> S4
    Core --> S5
    S3 --> S6
    S4 --> S6
    S5 --> S6
```

---

## `speckit-analyze` & `gstack-plan-eng-review` Audit Findings (Baked Into Slices)

1. **Zero Spec-vs-Plan-vs-Tasks Drift:**
   - Every ADR-008 requirement maps 1:1 to an implementation slice and checklist task across `spec.md`, `design.md`, `GLOSSARY.md`, `plan.md`, and `tasks.md` (`redact_secrets()`, `path_jail.py`, `deploy/byo-linux/`, `wal_checkpoint(TRUNCATE)`, `scripts/soak_runner.py`, PWA `v3` Red cards, `SUSHI_CLAP_*` calibration, and `scripts/verify_phase4.py`).
2. **Circular-Import Prevention (`body/path_jail.py`):**
   - Because `body/safety.py` imports `APP_ALLOWLIST` from `body/os_primitives.py`, placing the canonical Windows path-jail validator inside a leaf zero-sibling-import module (`src/sushi/body/path_jail.py`) lets `safety.py`, `os_primitives.py`, and `bridge/safety_guard.py` share one implementation with zero circular imports and zero duplicated logic.
3. **Child-Process Secret Isolation (`core/redaction.py`):**
   - `AgyCliBackend` already scrubs `os.environ`, whereas `os_primitives.py`, `browser_harness.py`, and `cua_mcp.py` currently inherit parent secrets (`GEMINI_API_KEY`, `GROQ_API_KEY`, `SUSHI_APP_SECRET`, `SUSHI_RELAY_SECRET`). Slice 1 centralizes `scrub_child_env()` alongside `redact_secrets()` and `SecretRedactionFilter` (`len >= 8` guard + `ntfy` topic URL scrubbing) so zero secrets leak into child processes, logs, HTTP/WS errors, or SQLite FTS5.
4. **Startup Orphan Approval Sweep Without Breaking Tier-3 Replay:**
   - `create_app()` startup expires stale non-`tier3_markdown_write` `pending_approvals` rows whose in-memory `SafetyGate` `asyncio.Event` died with a prior process, while keeping `tier3_markdown_write` reconnect replay intact (preserving existing `tests/test_server.py` behavior).
5. **Zero-Quota 72h Soak & `< 50 ms` Fast-Path Protection:**
   - `scripts/soak_runner.py` exercises zero-quota local endpoints (`/api/health`, `/ws` ping/reconnect, `< 50 ms` fast-path, SQLite WAL churn + `TRUNCATE`, isolated temp Red-card deny/expire) and explicit `--chaos-drill` without consuming daily free-tier LLM RPD quotas.
   - `MemoryStore` runs bounded `PRAGMA wal_checkpoint(TRUNCATE)` when `-wal` exceeds `4 MB` so 72h runs stay within `<= 8 MB` WAL and `<= 384 MB` RSS.
6. **Zero Speculative Abstractions:**
   - No new PyPI/Node packages, no SQLCipher/DLP engines, no Prometheus/OpenTelemetry collectors, no Ansible/Docker stacks, and no frontend build pipeline (`sw.js` `v3` remains pure static HTML/CSS/JS).

---

## Vertical Slices, Exact File Scope & RAM Impact

| Chat | Slice | Exact Files Touched | Red-First Oracle | Commit Boundary |
| --- | --- | --- | --- | --- |
| **Gate 4A (Chat 2)** | **1** | `src/sushi/core/redaction.py`, `src/sushi/body/path_jail.py`, `src/sushi/body/{safety,os_primitives,browser_harness,cua_mcp}.py`, `src/sushi/bridge/{safety_guard,antigravity}.py`, `src/sushi/core/{router,memory}.py`, `src/sushi/channels/urgent_alerts.py`, `src/sushi/server/{auth,app}.py`, `deploy/byo-linux/{sushi.service,README.md}`, `tests/test_phase4_security.py` | `NO_PROXY=127.0.0.1,localhost uv run pytest tests/test_phase4_security.py` | `feat(security): harden path-jail, secret redaction, CSWSH/headers, and split bundle` |
| **Gate 4A (Chat 2)** | **2** | `src/sushi/core/memory.py`, `src/sushi/server/app.py`, `src/sushi/body/watchdog.py`, `tests/test_phase4_stability.py` | `NO_PROXY=127.0.0.1,localhost uv run pytest tests/test_phase4_stability.py` | `feat(stability): bound SQLite WAL growth, orphan approvals, and shutdown cleanup` |
| **Gate 4A (Chat 2)** | **3** | `scripts/soak_runner.py`, `tests/test_phase4_soak.py` | `NO_PROXY=127.0.0.1,localhost uv run pytest tests/test_phase4_soak.py` | `feat(soak): add accelerated soak suite and 72h Windows soak runner` |
| **Gate 4B (Chat 3)** | **4** | `src/sushi/core/config.py`, `src/sushi/server/app.py`, `src/sushi/server/static/{index.html,styles.css,app.js,sw.js}`, `tests/test_pwa_approvals_e2e.py` | `NO_PROXY=127.0.0.1,localhost uv run pytest tests/test_pwa_approvals_e2e.py` | `feat(pwa): overhaul Red-tier approval cards, countdown UX, and mobile/desktop UI` |
| **Gate 4B (Chat 3)** | **5** | `src/sushi/core/config.py`, `src/sushi/voice/clap_vad.py`, `src/sushi/server/app.py`, `.env.example`, `tests/test_voice_wake.py` | `NO_PROXY=127.0.0.1,localhost uv run pytest tests/test_voice_wake.py` | `feat(voice): add config-driven clap calibration, mic hot-plug resilience, and diagnostics` |
| **Gate 4B (Chat 3)** | **6** | `scripts/verify_phase4.py`, `tests/test_phase4_verification.py`, `implementationprogress.md`, `lessons.md`, `docs/codebase-map/*` | `NO_PROXY=127.0.0.1,localhost uv run pytest tests/test_phase4_verification.py` | `feat(phase4): add verify_phase4 gate, tests, and phase 4 closure` |
