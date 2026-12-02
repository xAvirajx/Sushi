# ADR 007: Generalized 4-Stage Cross-Model Verification Loop & Antigravity Bridge

- **Status:** Accepted (Phase 3 Architectural Lock-In; extends ADR 003, ADR 004, & ADR 006)
- **Date:** 2026-12-02
- **Context:** Phases 1A, 1B, and 2 established the free-tier LLM router (`TaskProfile.FAST`, `REASONING`, `CRITIC`), SQLite WAL+FTS5 memory, Installable Sushi PWA, Cloudflare 24/7 hybrid relay, and Windows Interactive Session 1 Local Body (`FastPathRouter`, `SafetyGate`, `WatchdogSupervisor`, `CuaMcpBridge`, `BrowserHarness`, audio wake). Phase 3 hardens multi-step execution against hallucinated success and enables safe delegation of local coding tasks to Antigravity while preserving `<= 384 MB` steady-state RSS, `500 MB` hard watchdog ceiling, `₹0` portability, `< 50 ms` fast-path latency, and `skills.write_approval: true`.

---

## Decision

### Part A — Generalized 4-Stage Cross-Model Verification Loop (`src/sushi/verification/`)

1. **Selective Trigger Boundary (`< 50 ms` Fast-Path & Casual Chat Exemption):**
   - The verification loop wraps **only** multi-step plans, tool/body/browser/Antigravity executions, and explicit verification or critical workflows (`verify=True` / `critical=True`).
   - `< 50 ms` pre-LLM `FastPathRouter` regex commands and casual conversational `FAST`/`REASONING` chat turns bypass the 4-stage pipeline completely so end-to-end fast-path p99 remains `< 50 ms` and free-tier RPM quotas are not burned on simple Q&A.

2. **4-Stage Verification Pipeline:**
   - **Stage 1 — Ground-Truth Evidence Capture:** Collects deterministic post-action proof (`exit_code`, stdout/stderr excerpts, HTTP status, DOM text/URL, UIA state, `git diff --stat` / file checksums, or scaled screenshot for Tier 3) bounded by strict byte/char limits.
   - **Stage 2 — Deterministic Checks:** Evaluates schema validity, non-empty output, expected file/path state delta, exit-code zero, and safety/banned-model invariants before invoking any LLM critic.
   - **Stage 3 — Independent Cross-Model ACR Critic:** Invokes `LLMRouter.complete(..., profile=TaskProfile.CRITIC)` (strictly non-Gemini: Groq `qwen/qwen3.8-27b` → `openai/gpt-oss-120b` → OpenRouter `:free` → NVIDIA NIM → Cloudflare Workers AI) against the captured evidence.
     - **Strict Cross-Provider Independence & Fail-Closed Outage:** The Critic MUST belong to a different provider/model family than the Generator. If `RouterExhaustedError` exhausts all non-Gemini free-tier critic candidates (e.g., simultaneous 429s), Stage 3 **fails closed** (`CRITIC_UNAVAILABLE`) and counts toward the circuit breaker—Gemini NEVER self-grades its own output and Stage 3 never soft-passes.
     - **Prompt-Injection Sandbox & Strict Schema:** Untrusted DOM, terminal stdout/stderr, and Antigravity logs are encapsulated in per-run nonce-tagged XML delimiters (`<untrusted_evidence nonce="...">...</untrusted_evidence>`) with truncated excerpts. The Critic MUST return strict JSON matching `CriticVerdict` (`verdict: "pass" | "fail"`, `confidence: float`, `discrepancies: list[str]`, `retry_hint: str`); malformed/non-JSON responses fail closed as `"fail"`.
   - **Stage 4 — Bounded Repair & Hard 3-Attempt Circuit Breaker:**
     - Total attempts per verification ticket are capped at `SUSHI_MAX_VERIFICATION_ATTEMPTS` (`3` hard ceiling).
     - On Stage 2 or Stage 3 failure during Attempts 1–2 for `GREEN` or `YELLOW` tasks, the runner feeds `discrepancies` and `retry_hint` back into a bounded repair attempt.
     - **Zero Auto-Retry on `RED` Side Effects:** If the verified step is `SafetyTier.RED` (e.g., external send, delete, payment, shell, skills/Tier-3 write), any failure on Attempt 1 halts immediately without automatic retry so side-effecting mutations cannot repeat unexpectedly.
     - On Attempt 3 failure (or `RED` Attempt 1 failure / `CIRCUIT_OPEN`), the circuit breaker trips deterministically, persists an audit row in SQLite `verification_runs`, emits a structured WebSocket/PWA `verification_failed` card, and fires `send_urgent_alert` (`ntfy` Priority 5) **when `critical=True` or `tier == SafetyTier.RED`**.

---

### Part B — Antigravity Bridge (`src/sushi/bridge/`)

1. **Transport & Zero-Idle-RAM Adapter (`AgyCliBackend` behind `AntigravityBackend` Protocol):**
   - Dispatches local coding and repo-inspection tasks via the natively installed Antigravity CLI (`agy -p <prompt> --output-format stream-json --sandbox`, `shell=False`) wrapped behind an async `AntigravityBackend` protocol.
   - **Rejected Alternative (`google-antigravity` PyPI SDK in `pyproject.toml`):** Pulls a compiled native runtime binary into `sushi`'s dependency graph and adds packaging/RAM risk on low-RAM Windows laptops and the `1 GiB` Linux dev workbench.
   - **Rejected Alternative (Persistent `agy acp` stdio daemon):** Holds a live Antigravity runtime process in memory continuously, threatening the `<= 384 MB` steady-state RSS target.
   - **Graceful Degradation:** If `agy` is missing from `PATH` (e.g., Linux server or minimal portable install), `AntigravityBridge` fails cleanly with structured `BridgeUnavailableError` (`BRIDGE_UNAVAILABLE`) without crashing Sushi startup.

2. **RSS Headroom Preflight, Single-Flight Lock & Process-Tree Hygiene:**
   - Because `WatchdogSupervisor` sums recursive child RSS against `WATCHDOG_HARD_MB=500`, `AntigravityBridge` enforces:
     1. **Single-flight `asyncio.Lock`:** At most one active `agy` subprocess runs at a time (`BridgeBusyError` or bounded queue wait).
     2. **RSS Headroom Check (`SUSHI_AGY_MIN_FREE_MB=150`):** Before spawning `agy`, checks current `process_tree_rss_mb(os.getpid())`; refuses launch with `BridgeMemoryBudgetError` if remaining headroom under `max_ram_mb` (`500 MB`) is `< 150 MB`.
     3. **Bounded Timeout & Tree Cleanup:** Passes `--print-timeout` (default `120s`, `SUSHI_AGY_TIMEOUT_S`) and guarantees recursive `kill_proc_tree(pid)` inside `try/finally` on timeout, cancellation, or error.

3. **Safety Tiers, Workspace Jail & Accidental-Data-Loss Prevention:**
   - **Never** passes `--dangerously-skip-permissions`.
   - **Tier Mapping via `SafetyGate`:**
     - `GREEN`: Read-only inspection / planning (`--mode plan --sandbox`) strictly inside workspace jail.
     - `YELLOW` (`AMBER`): Reversible workspace code edits (`--mode accept-edits --sandbox`) when git working tree is clean on non-protected paths.
     - `RED` (`120s` fail-closed PWA/HUD human approval): Any task requesting shell execution (`--mode auto` or terminal commands), writes to protected paths (`.env*`, `.git/`, `skills/`, `config/`, `data/` — enforcing `skills.write_approval: true` and `memory.write_approval: true`), writes outside the workspace root, or edits when `git status --porcelain` shows uncommitted/untracked user files in target paths.
   - Every Antigravity edit execution captures pre- and post-execution `git status` + `git diff` evidence for Stage 1–3 verification.

---

## Considered Alternatives

- **Verify every LLM turn:** Rejected; doubles latency and exhausts free-tier Groq/OpenRouter RPM limits on simple chat.
- **Same-provider fallback Critic (`gemini-2.5-pro` grading `gemini-3.8-flash`):** Rejected; violates independent cross-model verification when both share Google model biases.
- **Trigger `ntfy` Priority 5 on every failure:** Rejected; causes alert fatigue for non-critical retry failures; reserved for `critical=True` or `RED`-tier trips while always emitting PWA `verification_failed` events + SQLite audit records.

## Consequences & Hard Invariants

- Zero new heavy Python dependencies in `pyproject.toml`; `<= 384 MB` steady-state RSS and `500 MB` hard watchdog cap remain intact.
- Zero silent `except: pass` blocks; every verification failure, critic outage, or bridge refusal surfaces typed errors and SQLite audit telemetry.
- Optional `.env.example` keys (`SUSHI_AGY_BIN`, `SUSHI_AGY_TIMEOUT_S`, `SUSHI_AGY_MIN_FREE_MB`, `SUSHI_AGY_AUTH_MODE`, `SUSHI_AGY_MODEL`, `SUSHI_AGY_SANDBOX`) default safely (`agy`, `120`, `150`, `api_key`, `""`, `true`) with zero breaking changes to existing `SUSHI_MODE=local|hybrid` configs.

---

## Addendum (Gate 5B — Late-2026 Antigravity Hardening & Security Audit)

Following the Gate 5A adversarial review, the following invariants are locked into `src/sushi/bridge/` and `src/sushi/verification/`:

1. **Consumer ToS Guardrail (`SUSHI_AGY_AUTH_MODE=api_key`) & Scrubbed Child Env:**
   - `AgyCliBackend` defaults to `SUSHI_AGY_AUTH_MODE=api_key` (`SushiConfig.agy_auth_mode`), failing closed with `BridgeAuthError` (`BRIDGE_AUTH_REQUIRED`) before spawn if `GEMINI_API_KEY` is missing, unless explicitly overridden by user config (`SUSHI_AGY_AUTH_MODE=consumer_override`).
   - Child `agy` processes run with a minimal allowlisted environment containing `GEMINI_API_KEY` and safe OS runtime paths only—stripping all Sushi secrets (`SUSHI_APP_SECRET`, `SUSHI_RELAY_SECRET`, `GROQ_API_KEY`, WhatsApp/Twilio tokens) and loader injection variables (`NODE_OPTIONS`, `PYTHONPATH`), with API-key values redacted from logs, excerpts, and repair prompts.

2. **Headless Soft-Denial Trap (`BRIDGE_SOFT_DENIAL` on `stderr` + Exit Code `0`):**
   - `AgyCliBackend` scans full `stderr` streams (beyond the 2000-byte excerpt cap) and structured JSON event fields (`permission_denials`, `denied_tools`, `permission_denied`, denial `is_error` messages) concurrently via `asyncio.TaskGroup`.
   - Any headless soft-denial maps to `ok=False`, `error_code="BRIDGE_SOFT_DENIAL"`, and `EvidenceBundle.soft_denials`, failing Stage 2 deterministic checks (`soft_denial_detected`) so `VerificationPipeline` can never report a blocked run as `PASSED`.

3. **Explicit Pinning, Cached Preflight, `--conversation <id>` Resume & 3-Strike Stop:**
   - Every invocation explicitly pins `--model` (validated via `validate_model_allowed`), `--mode`, `--sandbox` (when `SUSHI_AGY_SANDBOX=true`), and `--print-timeout <N>s`, optionally supporting `--output-format json --json-schema <jailed_path>` alongside `stream-json`, and runs a cached `agy --version` preflight check.
   - `AgyCliBackend` extracts `conversation_id` and `TokenUsage` (`input_tokens`, `output_tokens`, `thinking_tokens`, `cache_read_tokens`). On Stage 2/3 failure, `VerificationPipeline` feeds sanitized tail 40–60 failure log lines back into `--conversation <id>` up to the hard **3-Strike Stop**, which isolates newly dirtied git edits (`git stash push -u`) and audits/escalates root-cause evidence (`verification_runs`, WS `verification_failed`, `ntfy` P5 on `critical=True` or `RED`).

4. **Windows Path-Jail, Device/UNC Guards & Stage 3 Evidence Sandbox:**
   - `validate_workspace_paths()` rejects UNC/device namespaces (`\\server\share`, `//?/`, `\\.\`), Windows reserved device names (`CON`, `NUL`, `PRN`, `AUX`, `COM1..9`, `LPT1..9`, `CONIN$`, `CONOUT$`), NTFS ADS streams, trailing dots/spaces, and symlink/junction components, while `inspect_git_state()` uses `git status -z` + C-unescaping.
   - Stage 3 `CrossModelCritic` JSON-encodes `<task_context nonce="...">`, escapes XML/chat control tokens, enforces `pre_file_hashes` vs `file_hashes` edit proof (`no_workspace_mutations`), keeps a lean CoT-free prompt anchored on ground-truth artifacts, and forbids identical `generator_model` self-grading even under `generator_provider="antigravity"`.

5. **Phase 5 `AgySdkBackend` Benchmark Gate (`google-antigravity>=0.1.24` Optional Extra):**
   - `AgyCliBackend` remains the zero-idle-RAM default behind `AntigravityBackend` (`create_antigravity_backend()`, `SUSHI_AGY_BACKEND=cli`).
   - `google-antigravity>=0.1.24` may ONLY be declared under `[project.optional-dependencies] agy-sdk` (never core `[project.dependencies]`), selected explicitly via `SUSHI_AGY_BACKEND=sdk` (raising `BridgeUnavailableError` if uninstalled).
   - Because `google.antigravity.hooks.policy.workspace_only()` discards paths in Python (`del workspaces`) and delegates containment to its bundled Go harness, `AgySdkBackend` MUST enforce `SUSHI_AGY_AUTH_MODE=api_key`, `save_dir` under `data_dir/agy_sdk_sessions`, and Sushi's canonical `validate_workspace_paths()` + `SafetyGate` inside `@hooks.pre_tool_call_decide`.
   - **Hard Go/No-Go Gate (`SDK_RSS_GATE_FAILED`):** `scripts/benchmark_agy_sdk.py` MUST prove `<= 384 MB` live RSS (`500 MB` hard watchdog cap) and justify any idle memory delta vs `AgyCliBackend` (`0 MB` idle); if the benchmark fails or is not executed with `[agy-sdk]` installed, `AgyCliBackend` remains locked as default and `AgySdkBackend` stays opt-in/disabled by default (see also [ADR 009](docs/adr/009-headless-batch-pipeline-and-hygiene.md)).
   - **Measured Phase 5 Benchmark Result (`2026-12-03`, `google-antigravity==0.1.24` in isolated temp venv):**
     - `AgyCliBackend` (default): `0.00 MB` idle child RSS (`37.33 MB` base Python process RSS, `37.62 MB` peak during stub subprocess execution, `180.79 ms` latency, `cli_cleanup_ok=True`, `0` extra runtime packages).
     - `AgySdkBackend` (`google-antigravity==0.1.24`): `40.8 MiB` wheel (`50` transitive packages incl. `localharness.exe`), `1,947.97 ms` import time, `+42.95 MB` idle RSS delta on import (`37.33 MB -> 80.27 MB`; `81.41 MB` peak in `benchmark_agy_sdk.py`; `24.05 MB -> 66.96 MB` = `+42.91 MB` standalone), plus Go `localharness.exe` loopback WS proxy failure (`HTTP 400` under `HTTP_PROXY`).
     - **Gate Decision (`SDK_RSS_GATE_FAILED`):** Failed the `<= 20.0 MB` justified idle-delta threshold (`42.95 MB > 20.0 MB`) against `AgyCliBackend`'s `0.00 MB` idle footprint. **`AgyCliBackend` (`SUSHI_AGY_BACKEND=cli`) is permanently locked as the default**, and `AgySdkBackend` remains strictly disabled/opt-in under `[project.optional-dependencies] agy-sdk`.
