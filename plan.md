# Phase 3 Implementation Plan — Generalized 4-Stage Cross-Model Verification Loop & Antigravity Bridge

**Spec & Contract Sources:** [ADR 007](docs/adr/007-verification-loop-and-antigravity-bridge.md) · [spec.md](spec.md) · [design.md](design.md) · [constitution.md](.specify/memory/constitution.md)
**Baseline:** Phase 2 Complete (`138 passed`, `ruff` + `mypy --strict` clean, `0.312 ms` fast-path p99, `118.55 MB` live RSS `<= 384 MB`)
**Execution Split:** **Gate 4A (Chat 2: Slices 1–3 — Verification Loop)** and **Gate 4B (Chat 3: Slices 4–6 — Antigravity Bridge & E2E Gate)**, strict Red-first TDD. Splitting prevents context bloat while keeping every slice independently testable and commit-ready.

---

## Architecture & Dependency DAG (Zero Cycles)

```mermaid
flowchart TD
    Core["Existing Core: config.py + router.py + memory.py + safety.py + watchdog.py + urgent_alerts.py + server/app.py"]
    S1["Slice 1: config.py Phase 3 fields + memory.py verification_runs + verification/{models,evidence}.py"]
    S2["Slice 2: verification/checks.py + verification/critic.py (strict non-Gemini TaskProfile.CRITIC)"]
    S3["Slice 3: verification/pipeline.py + server/app.py verification_failed WS & selective hook"]
    S4["Slice 4: bridge/models.py + bridge/safety_guard.py (workspace jail, protected paths, git dirty-tree)"]
    S5["Slice 5: bridge/antigravity.py (AgyCliBackend shell=False, RSS preflight, kill_proc_tree) + integration"]
    S6["Slice 6: scripts/verify_phase3.py + fast-path <50ms benchmark + Graphify refresh"]

    Core --> S1
    S1 --> S2
    S2 --> S3
    Core --> S4
    S4 --> S5
    S3 --> S5
    S3 --> S6
    S5 --> S6
```

---

## `speckit-analyze` & `gstack-plan-eng-review` Audit Findings (Baked Into Slices)

1. **Zero Spec-vs-Tasks Drift:**
   - All module paths (`src/sushi/verification/{__init__,models,evidence,checks,critic,pipeline}.py` and `src/sushi/bridge/{__init__,models,safety_guard,antigravity}.py`), SQLite `verification_runs` table, WS `verification_failed` event, env keys (`SUSHI_AGY_BIN`, `SUSHI_AGY_TIMEOUT_S`, `SUSHI_AGY_MIN_FREE_MB`), and Phase 4 exclusions align 1:1 across `ADR 007`, `spec.md`, `design.md`, `plan.md`, and `tasks.md`.
2. **Cross-Provider Self-Grading Guard (Stage 3):**
   - `critic.py` validates that the selected Critic `(provider, model)` never matches the Generator's `(provider, model)` (and enforces `TaskProfile.CRITIC` strictly non-Gemini + `validate_model_allowed()`). If `RouterExhaustedError` exhausts all non-Gemini free-tier candidates, Stage 3 fails closed (`VerificationStatus.CRITIC_UNAVAILABLE`) without Gemini self-grading.
3. **Nonce-Hardened Prompt-Injection Sandbox (Stage 1 → Stage 3):**
   - `evidence.py` generates a per-run `secrets.token_hex(8)` nonce, neutralizes any literal `</untrusted_evidence` tags inside captured stdout/stderr/DOM/UIA/diff strings, truncates excerpts to deterministic byte/char caps, and wraps them in `<untrusted_evidence nonce="...">...</untrusted_evidence>`. `critic.py` rejects non-JSON or schema-invalid outputs as `verdict="fail"`.
4. **Cancellation-Safe Subprocess Tree Hygiene (Antigravity Bridge):**
   - `AgyCliBackend` holds a single-flight `asyncio.Lock`, checks `process_tree_rss_mb(os.getpid())` against `max_ram_mb - agy_min_free_mb` (`>= 150 MB` headroom) before spawning `agy -p --output-format stream-json --sandbox` (`shell=False`), and cleans up the entire child process tree via `kill_proc_tree()` inside `try/finally` even on `asyncio.CancelledError` or timeout (`--print-timeout`).
5. **`< 50 ms` Fast-Path Non-Regression & Red-Tier Zero-Retry:**
   - `_stream_chat_turn()` runs `fast_path_router.handle()` first and **never** invokes `VerificationPipeline` on fast-path hits or casual chat turns.
   - `VerificationPipeline` forces `max_attempts = 1` whenever `spec.safety_tier == SafetyTier.RED` so side-effecting actions never auto-retry on failure.
6. **Cross-Platform Linux/Windows Testability:**
   - All Phase 3 tests mock `AntigravityBackend` / `asyncio.subprocess` and `LLMRouter`, avoiding Windows-only runtime assumptions so the entire suite runs identically on `azure-eastasia` (Linux) and Windows Session 1.

---

## Vertical Slices & RAM Impact Summary

| Chat | Slice | Scope & Modules | New Deps | RAM Impact (Steady / Peak) |
| --- | --- | --- | --- | --- |
| **Gate 4A (Chat 2)** | **1** | `config.py` Phase 3 fields + `memory.py` `verification_runs` + `verification/{models,evidence}.py` | *(none)* | `+1 MiB` steady |
| **Gate 4A (Chat 2)** | **2** | `verification/checks.py` + `verification/critic.py` (`TaskProfile.CRITIC`, fail-closed) | *(none)* | `0 MiB` (reuses `LLMRouter` `httpx` client) |
| **Gate 4A (Chat 2)** | **3** | `verification/pipeline.py` + `server/app.py` (`verification_failed` WS + selective hook) + `ntfy` P5 | *(none)* | `+1 MiB` steady |
| **Gate 4B (Chat 3)** | **4** | `bridge/models.py` + `bridge/safety_guard.py` (jail, protected paths, git dirty-tree/diff) | *(none)* | `0 MiB` |
| **Gate 4B (Chat 3)** | **5** | `bridge/antigravity.py` (`AgyCliBackend` `shell=False`, RSS guard, `kill_proc_tree`) + wiring | *(none)* | `0 MiB` idle; bounded `<= 500 MB` active |
| **Gate 4B (Chat 3)** | **6** | `scripts/verify_phase3.py` (adversarial, `<50 ms` fast-path & RSS gates) + Graphify refresh | *(none)* | Total steady-state verified `<= 384 MB` |
