# Phase 5 Implementation Plan — Headless Batch Pipeline, Hygiene Cadence, `AgySdkBackend` Gate & `v1.0.0` Polish

**Spec & Contract Sources:** [ADR 009](docs/adr/009-headless-batch-pipeline-and-hygiene.md) · [ADR 007 (Phase 5 Addendum)](docs/adr/007-verification-loop-and-antigravity-bridge.md) · [spec.md](spec.md) · [design.md](design.md) · [GLOSSARY.md](GLOSSARY.md) · [constitution.md](.specify/memory/constitution.md)
**Baseline:** Phase 4 Complete (`324 passed in 68.25s`, `88.19%` coverage `>= 85%`, `ruff` + `mypy --strict` + `audit_harness_budget.py` clean, `1.046 ms` fast-path p99 `< 50 ms`, `65.88 MB` live RSS `<= 384 MB`, accelerated soak `steady_rss=69.72 MB`)
**Execution Split:** **Gate 4A (Chat 2: Slices 1–2 — Headless Batch Pipeline & `/schedule` Hygiene/Budget Enforcement)** and **Gate 4B (Chat 3: Slices 3–4 — Opt-In `AgySdkBackend` Benchmark Gate, `AgentShield` Audit & `verify_phase5.py`)**, strict Red-first TDD.
**Slice 1 & Slice 2 File-Surface Disjointness:** **YES — 100% strictly disjoint (`0` shared files).** Gate 4A (Chat 2) may run Slice 1 and Slice 2 in parallel Git worktrees (`share`/`branch`) and merge cleanly without conflicts.

---

## Architecture & Dependency DAG (Zero Cycles)

```mermaid
flowchart TD
    Core["Existing Core: config.py + redaction.py + safety.py + bridge/{antigravity,models,safety_guard}.py + verification/"]
    S1["Slice 1 (Gate 4A): bridge/batch.py + models/config/__init__ + prompts/batch* + .gitignore"]
    S2["Slice 2 (Gate 4A): prompts/hygiene/*.md + docs/lessons_archive.md + lessons.md + audit_harness_budget.py"]
    S3["Slice 3 (Gate 4B): bridge/sdk_backend.py + antigravity.py + config/models + pyproject [agy-sdk] + benchmark_agy_sdk.py"]
    S4["Slice 4 (Gate 4B): scripts/agentshield_audit.py + scripts/verify_phase5.py + LICENSE + README.md + pyproject v1.0.0 + Graphify"]

    Core --> S1
    Core --> S2
    Core --> S3
    S1 --> S4
    S2 --> S4
    S3 --> S4
```

---

## `speckit-analyze` & `gstack-plan-eng-review` Audit Findings (Baked Into Slices)

1. **Zero Spec-vs-Plan-vs-Tasks Drift:**
   - Every requirement in ADR 009, the ADR-007 Phase 5 addendum, `spec.md`, and `design.md` maps 1:1 to Slices 1–4 (`BATCH_SOFT_DENIAL`, `BATCH_MAX_RETRIES_EXCEEDED`, `SDK_RSS_GATE_FAILED`, `prompts/batch_manifest.schema.json`, `prompts/hygiene/*.md`, `audit_harness_budget.py`, `AgySdkBackend`, `benchmark_agy_sdk.py`, `agentshield_audit.py`, `verify_phase5.py`).
   - All Gate 1 deferrals (`agy remote-control`, live Ergo 3-way eval, extra `SUSHI_MODE=split` cross-host bridge, separate `ClaudeCliBackend`) are excluded from every slice.
2. **Accidental Data-Loss & Worktree Isolation (`Slice 1`):**
   - Batch runs never mutate the main working tree (`git reset --hard` on main is forbidden). Each target runs inside `.sushi/worktrees/<batch-id>/<target-slug>`, passing targets land sequentially onto `batch/<batch-id>` (never `main`), and Strike 3 removes only that jailed temp worktree while writing redacted telemetry to `.sushi/batch_logs/<batch-id>/failures.jsonl`.
   - Protected paths (`.env*`, `.git/`, `config/`, `skills/`, `.agents/`, `.claude/`, manifest path) are blocked; `verify_cmd` is restricted to allowlisted test/lint prefixes with `shell=False` and `scrub_child_env()`; unattended `RED`-tier targets fail closed.
3. **`AgyCliBackend` Reuse & >20 KB Prompt Parity (`Slice 1`):**
   - `AgyCliBackend` already enforces `SUSHI_AGY_AUTH_MODE=api_key`, scrubbed env, `64 KiB` `StreamReader` + `4 MiB` OOM bounds, concurrent `stderr` soft-denial detection, `--json-schema`, and `--conversation <id>` resume. `batch.py` reuses `AgyCliBackend` + `VerificationPipeline` directly (`timeout_s=config.batch_timeout_s` = `900s` / `15m`) and switches >20 KB prompts to `stream-json` + `--json-schema`.
4. **SDK Go-Harness Path-Jail Gap (`Slice 3`):**
   - Context7 inspection of `google-antigravity` (`v0.1.24`) proved `policy.workspace_only()` discards `workspaces` in Python (`del workspaces`) and delegates containment to a compiled Go binary. `AgySdkBackend` MUST stay an optional extra (`[project.optional-dependencies] agy-sdk`), enforce `validate_workspace_paths()` + `SafetyGate` inside `@hooks.pre_tool_call_decide`, and auto-lock `AgyCliBackend` (`SUSHI_AGY_BACKEND=cli`) if `benchmark_agy_sdk.py` exceeds `<= 384 MB` live RSS or cannot justify its idle RAM delta.
5. **100% Disjoint Gate 4A File Surfaces (`Slice 1` vs `Slice 2`):**
   - Slice 1 owns `src/sushi/`, `prompts/batch*`, `.gitignore`, and `tests/test_phase5_batch.py`.
   - Slice 2 owns `prompts/hygiene/`, `docs/lessons_archive.md`, `lessons.md`, `scripts/audit_harness_budget.py`, and `tests/test_phase5_hygiene.py`.
   - **Zero overlapping files** enable safe parallel execution in Chat 2.

---

## Vertical Slices, Exact File Surfaces & Red-First Oracles

| Chat | Slice | Exact Files Touched (Create / Modify) | Red-Capable Verification Oracle | Commit Boundary |
| --- | --- | --- | --- | --- |
| **Gate 4A (Chat 2)** | **1** | **Create:** `src/sushi/bridge/batch.py`, `prompts/batch_manifest.schema.json`, `prompts/batch/default_target.md`, `tests/test_phase5_batch.py`<br>**Modify:** `src/sushi/bridge/models.py`, `src/sushi/bridge/__init__.py`, `src/sushi/core/config.py`, `src/sushi/__init__.py`, `.gitignore` | `NO_PROXY=127.0.0.1,localhost uv run pytest tests/test_phase5_batch.py` | `feat(batch): add bounded headless batch runner, worktree isolation, and dry-run gate` |
| **Gate 4A (Chat 2)** | **2** | **Create:** `prompts/hygiene/{daily_dead_code,daily_expired_flags,daily_missing_tests,daily_stale_worktrees,weekly_retro_ablation}.md`, `docs/lessons_archive.md`, `tests/test_phase5_hygiene.py`<br>**Modify:** `scripts/audit_harness_budget.py`, `lessons.md` | `NO_PROXY=127.0.0.1,localhost uv run pytest tests/test_phase5_hygiene.py` | `feat(hygiene): add /schedule PR-only templates, lessons archival, and budget enforcement` |
| **Gate 4B (Chat 3)** | **3** | **Create:** `src/sushi/bridge/sdk_backend.py`, `scripts/benchmark_agy_sdk.py`, `tests/test_phase5_sdk_benchmark.py`<br>**Modify:** `pyproject.toml`, `src/sushi/core/config.py`, `src/sushi/bridge/models.py`, `src/sushi/bridge/antigravity.py`, `src/sushi/bridge/__init__.py`, `.env.example` | `NO_PROXY=127.0.0.1,localhost uv run pytest tests/test_phase5_sdk_benchmark.py` | `feat(bridge): add opt-in AgySdkBackend and <=384MB RSS benchmark gate` |
| **Gate 4B (Chat 3)** | **4** | **Create:** `scripts/agentshield_audit.py`, `scripts/verify_phase5.py`, `tests/test_phase5_verification.py`, `LICENSE`<br>**Modify:** `pyproject.toml` (`version = "1.0.0"`), `README.md`, `implementationprogress.md`, `lessons.md`, `docs/codebase-map/{GRAPH_REPORT.md,graph.json}` | `NO_PROXY=127.0.0.1,localhost uv run pytest tests/test_phase5_verification.py` | `feat(phase5): add AgentShield audit, verify_phase5 gate, and v1.0.0 release closure` |
