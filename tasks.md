# Phase 5 Tasks — Headless Batch Pipeline, Hygiene Cadence, `AgySdkBackend` Gate & `v1.0.0` Polish

**Rule:** Strict Red-first TDD (`tests/` written and verified failing before implementation in every slice). Zero `except: pass`, zero `shell=True`, `ruff check .` + `mypy src` (`--strict`) clean, `>= 85%` coverage, `NO_PROXY=127.0.0.1,localhost` + `trust_env=False` for loopback tests, and zero regression on the `324` Phase 1A–4 tests.

---

# Part A — Headless Batch Pipeline & Hygiene Cadence (Gate 4A / Chat 2: Slices 1–2)

> **Parallel Execution Declaration:** Slice 1 and Slice 2 file surfaces are **100% strictly disjoint (`0` shared files)**. Chat 2 may execute Slice 1 and Slice 2 concurrently in isolated Git worktrees (`share` mode) and merge cleanly.

## Slice 1 — Bounded Headless Batch Pipeline Runner (`uv run sushi batch`)
**Dependencies:** Phase 4 baseline (`324 passed`).
**Exact Files Touched:**
- Create: `src/sushi/bridge/batch.py`, `prompts/batch_manifest.schema.json`, `prompts/batch/default_target.md`, `tests/test_phase5_batch.py`
- Modify: `src/sushi/bridge/models.py`, `src/sushi/bridge/__init__.py`, `src/sushi/core/config.py`, `src/sushi/__init__.py`, `.gitignore`
**Simplicity Check:** Reuses `AgyCliBackend`, `validate_workspace_paths()`, `scrub_child_env()`, and `redact_secrets()`; zero new dependencies, zero `ClaudeCliBackend`, zero main-workspace `reset --hard`.

- [ ] **T1.1 (Red-First Batch Tests):** Create `tests/test_phase5_batch.py` and confirm failure (`NO_PROXY=127.0.0.1,localhost uv run pytest tests/test_phase5_batch.py`) covering:
  - Manifest validation against `prompts/batch_manifest.schema.json`: rejects `--mode auto`, non-allowlisted `verify_cmd` prefixes, shell operators, and protected `target_paths` (`.env*`, `config/`, `skills/`, `.agents/`, `.claude/`, `.git/`, manifest path).
  - `SUSHI_AGY_AUTH_MODE=api_key` mandatory `GEMINI_API_KEY` check (refuses consumer OAuth fallback) and `SUSHI_BATCH_TIMEOUT_S=900` (`15m`) `--print-timeout` pinning.
  - Mandatory 1-target `--dry-run` default: runs Target 0 only and stops unless `--confirm-batch` is passed.
  - Concurrent `stderr` soft-denial detection (`BATCH_SOFT_DENIAL` even on exit `0`) and 64 KiB `StreamReader` / 4 MiB OOM protection via `AgyCliBackend`.
  - Isolated `.sushi/worktrees/<batch-id>/<slug>` execution, sequential landing onto `batch/<batch-id>` (never `main`), `--conversation <id>` 3-attempt retry loop, Strike-3 (`BATCH_MAX_RETRIES_EXCEEDED`) `git worktree remove --force` + redacted `.sushi/batch_logs/<batch-id>/failures.jsonl` append + advance (and early halt on 3 consecutive infra/auth failures), plus fail-closed `RED`-tier rejection.
- [ ] **T1.2 (Batch Contracts & CLI Wiring):**
  - Add `BatchSoftDenialError` (`BATCH_SOFT_DENIAL`), `BatchMaxRetriesError` (`BATCH_MAX_RETRIES_EXCEEDED`), `BatchTarget`, `BatchManifest`, `BatchTargetOutcome`, and `BatchRunReport` to `src/sushi/bridge/models.py` and export in `src/sushi/bridge/__init__.py`.
  - Add `batch_timeout_s: float = 900.0` (`SUSHI_BATCH_TIMEOUT_S`) to `src/sushi/core/config.py`.
  - Author `prompts/batch_manifest.schema.json`, tool-agnostic `prompts/batch/default_target.md`, and add `.sushi/` to `.gitignore`.
- [ ] **T1.3 (Implement `src/sushi/bridge/batch.py` & `sushi batch` CLI):**
  - Implement manifest validation, `verify_cmd` allowlist (`uv run pytest|ruff|mypy`, `uv run python scripts/verify_*`, `npx vitest run`, `shell=False`, `scrub_child_env()`), isolated worktree runner (`batch/<batch-id>`), 3-attempt `--conversation <id>` loop, Strike-3 cleanup + redacted `failures.jsonl`, and 1-target dry-run default.
  - Wire `sushi batch --manifest <path> [--confirm-batch] [--env-file .env]` into `src/sushi/__init__.py`.
- [ ] **T1.4 (Slice 1 Gate & Atomic Commit):** Run `NO_PROXY=127.0.0.1,localhost uv run pytest`, `uv run ruff check .`, `uv run mypy src`; commit `feat(batch): add bounded headless batch runner, worktree isolation, and dry-run gate`.

---

## Slice 2 — Daily `/schedule` Hygiene, Weekly `/retro`, `lessons.md` Archival & Budget Enforcement
**Dependencies:** Phase 4 baseline (`324 passed`). *(Disjoint from Slice 1.)*
**Exact Files Touched:**
- Create: `prompts/hygiene/daily_dead_code.md`, `prompts/hygiene/daily_expired_flags.md`, `prompts/hygiene/daily_missing_tests.md`, `prompts/hygiene/daily_stale_worktrees.md`, `prompts/hygiene/weekly_retro_ablation.md`, `docs/lessons_archive.md`, `tests/test_phase5_hygiene.py`
- Modify: `scripts/audit_harness_budget.py`, `lessons.md`
**Simplicity Check:** Stdlib-only `audit_harness_budget.py` extension + concise single-sentence Markdown templates; zero Windows Task Scheduler auto-daemons and zero `AGENTS.md` expansion.

- [ ] **T2.1 (Red-First Hygiene & Budget Tests):** Create `tests/test_phase5_hygiene.py` and confirm failure (`NO_PROXY=127.0.0.1,localhost uv run pytest tests/test_phase5_hygiene.py`) covering:
  - `audit_harness_budget.py` fails when `lessons.md` exceeds `200` lines or `25 KB`, fails when `AGENTS.md` `>= 60` lines or out of parity with `CLAUDE.md`, fails when total customization tokens `>= 20,000`, and detects stale `.sushi/worktrees/` entries when present.
  - All 5 `prompts/hygiene/*.md` templates exist, remain concise/tool-agnostic (`agy -p` / `/schedule` / `claude -p`), enforce `hygiene/<date>-<task>` PR-only branching (explicitly forbidding pushes to `main`), and restrict stale-worktree cleanup strictly to `.sushi/worktrees/`.
- [ ] **T2.2 (Archive Resolved Lessons & Extend `audit_harness_budget.py`):**
  - Archive resolved Phase 1A–2 notes from `lessons.md` into `docs/lessons_archive.md`, keeping active `sushi-v1-archive` pitfalls, banned models, and Phase 3–4 guardrails in `lessons.md` comfortably under `200` lines / `25 KB`.
  - Extend `scripts/audit_harness_budget.py` with `lessons.md` line/byte cap enforcement and stale `.sushi/worktrees/` inspection while keeping existing `test_harness_hooks.py` stdout expectations green.
  - Create the 5 single-sentence PR-only templates under `prompts/hygiene/`.
- [ ] **T2.3 (Slice 2 Gate & Atomic Commit):** Run `NO_PROXY=127.0.0.1,localhost uv run pytest`, `uv run ruff check .`, `uv run mypy src`, `uv run python scripts/audit_harness_budget.py`; commit `feat(hygiene): add /schedule PR-only templates, lessons archival, and budget enforcement`.

---

# Part B — `AgySdkBackend` Benchmark Gate, `AgentShield` Audit & `v1.0.0` Closure (Gate 4B / Chat 3: Slices 3–4)

## Slice 3 — Opt-In `AgySdkBackend` & Automated CLI vs. SDK RSS Benchmark Gate
**Dependencies:** Slices 1–2 complete.
**Exact Files Touched:**
- Create: `src/sushi/bridge/sdk_backend.py`, `scripts/benchmark_agy_sdk.py`, `tests/test_phase5_sdk_benchmark.py`
- Modify: `pyproject.toml`, `src/sushi/core/config.py`, `src/sushi/bridge/models.py`, `src/sushi/bridge/antigravity.py`, `src/sushi/bridge/__init__.py`, `.env.example`
**Simplicity Check:** `google-antigravity>=0.1.24` stays strictly optional under `[project.optional-dependencies] agy-sdk`; `AgyCliBackend` (`SUSHI_AGY_BACKEND=cli`) remains zero-idle-RAM default unless SDK proves `<= 384 MB` live RSS and justified idle delta.

- [ ] **T3.1 (Red-First SDK & Benchmark Gate Tests):** Create `tests/test_phase5_sdk_benchmark.py` and confirm failure (`NO_PROXY=127.0.0.1,localhost uv run pytest tests/test_phase5_sdk_benchmark.py`) covering:
  - `SushiConfig` parses `SUSHI_AGY_BACKEND=cli|sdk` (default `"cli"`), and `create_antigravity_backend()` returns `AgyCliBackend` for `"cli"` and raises `BridgeUnavailableError` when `"sdk"` is requested without `[agy-sdk]` installed.
  - `AgySdkBackend` enforces `SUSHI_AGY_AUTH_MODE=api_key`, `save_dir` under `data_dir/agy_sdk_sessions`, and Sushi's `validate_workspace_paths()` + `SafetyGate` inside `@hooks.pre_tool_call_decide` (never relying solely on SDK `policy.workspace_only()`), plus deterministic `aclose()` cleanup.
  - `scripts/benchmark_agy_sdk.py` compares idle + peak RSS against `AgyCliBackend` (`0 MB` idle) and raises/exits non-zero with `SDK_RSS_GATE_FAILED` whenever live RSS `> 384 MB` or idle delta is unjustified, emitting a structured decision locking `AgyCliBackend` as default.
- [ ] **T3.2 (Implement `AgySdkBackend`, Config Selection & `scripts/benchmark_agy_sdk.py`):**
  - Add `[project.optional-dependencies] agy-sdk = ["google-antigravity>=0.1.24"]` to `pyproject.toml`.
  - Add `SdkRssGateError` (`SDK_RSS_GATE_FAILED`) to `src/sushi/bridge/models.py`, `agy_backend` to `src/sushi/core/config.py`, and `.env.example` entries (`SUSHI_AGY_BACKEND=cli`, `SUSHI_BATCH_TIMEOUT_S=900`).
  - Implement `src/sushi/bridge/sdk_backend.py`, wire `create_antigravity_backend()` in `src/sushi/bridge/antigravity.py` + `src/sushi/bridge/__init__.py`, and implement `scripts/benchmark_agy_sdk.py`.
- [ ] **T3.3 (Slice 3 Gate & Atomic Commit):** Run `NO_PROXY=127.0.0.1,localhost uv run pytest`, `uv run ruff check .`, `uv run mypy src`; commit `feat(bridge): add opt-in AgySdkBackend and <=384MB RSS benchmark gate`.

---

## Slice 4 — `scripts/agentshield_audit.py`, `scripts/verify_phase5.py` & `v1.0.0` Release Closure
**Dependencies:** Slices 1–3 complete.
**Exact Files Touched:**
- Create: `scripts/agentshield_audit.py`, `scripts/verify_phase5.py`, `tests/test_phase5_verification.py`, `LICENSE`
- Modify: `pyproject.toml`, `README.md`, `implementationprogress.md`, `lessons.md`, `docs/codebase-map/{GRAPH_REPORT.md,graph.json}`
**Simplicity Check:** Pure stdlib `agentshield_audit.py` + `verify_phase5.py` reusing `verify_phase4.py` patterns (`NO_PROXY=127.0.0.1,localhost`, `trust_env=False`, zero `torch`, `< 50 ms` p99, `<= 384 MB` live RSS); zero Node/npm scanner deps.

- [ ] **T4.1 (Red-First `AgentShield` & Phase 5 Gate Tests):** Create `tests/test_phase5_verification.py` and confirm failure (`NO_PROXY=127.0.0.1,localhost uv run pytest tests/test_phase5_verification.py`) verifying:
  - `scripts/agentshield_audit.py` detects leaked token patterns in tracked files, `shell=True`/`create_subprocess_shell` AST violations, missing MIT `LICENSE`, non-`1.0.0` version, or harness budget violations.
  - `scripts/verify_phase5.py` CLI parsing (`--live`, `--live-sdk-bench`, `--skip-suite`), `NO_PROXY=127.0.0.1,localhost` + `trust_env=False` loopback checks, `>= 85%` coverage gate, `< 50 ms` fast-path p99, and `<= 384 MB` live RSS ceiling.
- [ ] **T4.2 (Implement `AgentShield`, `verify_phase5.py`, MIT `LICENSE`, `README.md` & `1.0.0` Bump):**
  - Implement `scripts/agentshield_audit.py` and `scripts/verify_phase5.py`.
  - Add MIT `LICENSE`, align `README.md` with Phase 1–5 capabilities and CLI commands (`sushi start|status|watchdog|mic-test|batch`), and bump `pyproject.toml` `version = "1.0.0"`.
- [ ] **T4.3 (Full Gate Verification & Phase 5 Closure):**
  - Run `NO_PROXY=127.0.0.1,localhost uv run python scripts/verify_phase5.py --live`, `uv run python scripts/agentshield_audit.py`, `uv run python scripts/audit_harness_budget.py`, and `uv run python scripts/update_graph.py`.
  - Update `implementationprogress.md` and evidence-gated `lessons.md` (`<= 200` lines), verify clean `git status`, and commit `feat(phase5): add AgentShield audit, verify_phase5 gate, and v1.0.0 release closure`.
