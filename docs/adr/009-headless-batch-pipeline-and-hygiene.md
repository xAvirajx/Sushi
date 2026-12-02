# ADR 009: Bounded Headless Batch Pipeline, Hygiene Cadence, `AgySdkBackend` Gate & `v1.0.0` Polish

- **Status:** Accepted (Phase 5 Architectural Lock-In; extends ADR 007 & ADR 008; numbered `009` because `008` is occupied by Phase 4)
- **Date:** 2026-12-03
- **Context:** Phases 1A–4 delivered the free-tier LLM router, WAL+FTS5 memory, Installable Sushi PWA, Cloudflare 24/7 relay, Session 1 Local Body, 4-stage cross-model verification loop, `AgyCliBackend`, end-to-end security hardening, 72-hour soak verification, and live EliteBook hardware polish. Phase 5 adds repeatable bounded headless batch execution, deterministic `/schedule` hygiene and `/retro` cadence, an empirically gated `AgySdkBackend` RSS benchmark, and `v1.0.0` open-source release hygiene without violating `<= 384 MB` live RSS, `500 MB` watchdog hard cap, `< 50 ms` fast-path p99, `shell=False`, `₹0` local default, or zero `torch`/`torchaudio`.

---

## Decision

### 1. Bounded Headless Batch Pipeline (`uv run sushi batch`)
1. **Transport & Auth Lock-In (`AgyCliBackend` Sole Backend):**
   - `uv run sushi batch --manifest <path>` reuses `AgyCliBackend` (`agy -p`, `shell=False`, `scrub_child_env()`, 64 KiB `StreamReader` + 4 MiB output cap, concurrent `stderr` soft-denial scanning) and `VerificationPipeline`. No separate `ClaudeCliBackend` adapter is added to `src/sushi/bridge/`.
   - Enforces `SUSHI_AGY_AUTH_MODE=api_key` (mandatory `GEMINI_API_KEY`; refuses consumer OAuth fallback), explicit `--model`, `--mode` (`plan` or `accept-edits` only — **never** `--mode auto`), `--sandbox`, `--print-timeout 15m` (`SUSHI_BATCH_TIMEOUT_S=900`), and `--output-format json --json-schema <jailed_path>` (automatically switching >20 KB prompts to `stream-json` + `--json-schema`). Never passes `--dangerously-skip-permissions`.
   - Unattended `RED`-tier targets fail closed (`SafetyGate` human approval is never auto-approved in batch mode).
2. **Manifest Contract & Mandatory 1-Target Dry-Run Gate:**
   - Pure JSON manifest conforming to `prompts/batch_manifest.schema.json`. Each target specifies `id`, `prompt_template` (tracked repo file under `prompts/`), `target_paths`, `verify_cmd` (argv list), `json_schema_path`, and `mode` (`"plan" | "accept-edits"`).
   - Running `uv run sushi batch --manifest <path>` defaults to a **1-target dry-run** on Target 0 (printing redacted JSON output, `stderr`, verification result, and diff) and exits before touching targets `1..N` unless `--confirm-batch` is explicitly passed.
3. **Git Worktree Isolation, Verify Oracle Allowlist & Strike-3 Rollback:**
   - Each target runs inside an isolated `.sushi/worktrees/<batch-id>/<target-slug>` worktree branched from a clean base ref; passing targets apply sequentially onto `batch/<batch-id>` (**never** directly to `main`), and the temporary worktree is removed immediately.
   - Batch worktrees hard-block edits to `.env*`, `.git/`, `config/`, `skills/`, `.agents/`, `.claude/`, and the batch manifest itself.
   - `verify_cmd` is restricted to allowlisted test/lint prefixes (`uv run pytest`, `uv run ruff`, `uv run mypy`, `uv run python scripts/verify_*`, `npx vitest run`) executed with `shell=False` and `scrub_child_env()`.
   - Soft-denials (including exit-code-`0` `stderr`/event denials) map to `BATCH_SOFT_DENIAL` and trigger bounded `--conversation <id>` self-correction up to **3 attempts** max. On Strike 3 (`BATCH_MAX_RETRIES_EXCEEDED`), the runner removes the worktree (`git worktree remove --force`), appends a secret-redacted record to `.sushi/batch_logs/<batch-id>/failures.jsonl`, and advances (halting early on 3 consecutive infra/auth failures).

### 2. Daily `/schedule` Hygiene, Weekly `/retro` & Harness Budget Enforcement
- Tool-agnostic single-sentence templates live under `prompts/hygiene/*.md` & `prompts/batch/*.md` (usable with `/schedule`, `agy -p`, or manual `claude -p`) covering daily dead code, expired flags, missing tests, and stale `.sushi/worktrees/` cleanup, plus weekly `/retro` & ablation audits.
- Every hygiene run operates strictly on a `hygiene/<date>-<task>` PR-ready branch (**never** pushing directly to `main`, never deleting non-`.sushi/worktrees/` directories).
- `scripts/audit_harness_budget.py` is extended to enforce `<60`-line `AGENTS.md` + `CLAUDE.md` parity, `<20,000`-token customization budget, stale `.sushi/worktrees/` detection, and `lessons.md` `<= 200` lines / `<= 25 KB` (archiving older resolved Phase 1A–2 notes to `docs/lessons_archive.md`).

### 3. Optional `AgySdkBackend` Benchmark Gate (ADR 007 Addendum)
- `google-antigravity>=0.1.24` is added strictly as an optional extra (`[project.optional-dependencies] agy-sdk`) and selected only via `SUSHI_AGY_BACKEND=cli|sdk` (default `cli`; `sdk` fails loudly with `BridgeUnavailableError` if `[agy-sdk]` is absent).
- Because Context7 inspection confirmed SDK `policy.workspace_only()` discards paths in Python (`del workspaces`) and delegates to its Go harness, `AgySdkBackend` enforces `SUSHI_AGY_AUTH_MODE=api_key`, `save_dir` under `data_dir/agy_sdk_sessions`, and Sushi's own `validate_workspace_paths()` + `SafetyGate` inside `@hooks.pre_tool_call_decide`.
- `scripts/benchmark_agy_sdk.py` enforces a hard go/no-go gate (`SDK_RSS_GATE_FAILED`): MUST pass `<= 384 MB` live RSS (`500 MB` hard cap) and justify any idle RSS delta vs `AgyCliBackend` (`0 MB` idle); otherwise `AgyCliBackend` locks permanently as default (`SUSHI_AGY_BACKEND=cli`).

### 4. `v1.0.0` Open-Source Polish & Explicitly Deferred Add-Ons
- **Included:** Deterministic stdlib `scripts/agentshield_audit.py` (secret/tracked-file scan, `shell=False` AST check, hook/permission/budget parity), MIT `LICENSE`, `README.md` v1.0.0 alignment, and `pyproject.toml` `version = "1.0.0"` on Gate 6 closure.
- **Deferred (Post-v1.0 Non-Goals):** `(a)` `agy remote-control` mobile steering wrapper, `(b)` live Amazon Ergo 3-way eval script, and `(c)` extra `SUSHI_MODE=split` cross-host Windows-body bridge beyond `deploy/byo-linux/`.

---

## Consequences

- Zero new mandatory runtime dependencies (`google-antigravity` stays optional); `<= 384 MB` steady RSS, `500 MB` hard watchdog cap, `< 50 ms` fast-path p99, `shell=False`, fail-closed `SafetyGate`, and `₹0` local default remain intact.
- `lessons.md` stays `<= 200` lines and `AGENTS.md` stays `< 60` lines via automated CI/hook enforcement.
