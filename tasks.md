# Phase 4 Tasks — Security Hardening, 72-Hour Soak & Post-Core Polish

**Rule:** Strict Red-first TDD (`tests/` written and verified failing before implementation in every slice). Zero `except: pass`, zero `shell=True`, `ruff check .` + `mypy src` (`--strict`) clean, `>= 85%` coverage, `NO_PROXY=127.0.0.1,localhost` + `trust_env=False` for loopback tests, and zero regression on the `295` Phase 1A–3 tests.

---

# Part A — Security Hardening, Stability & 72-Hour Soak Harness (Gate 4A / Chat 2: Slices 1–3)

## Slice 1 — End-to-End Security Hardening, Open Delta Closure & Adversarial Red-Team Suite
**Dependencies:** Phase 3 + Waves 1–3 baseline (`295 passed`).
**Exact Files Touched:**
- Create: `src/sushi/core/redaction.py`, `src/sushi/body/path_jail.py`, `deploy/byo-linux/sushi.service`, `deploy/byo-linux/README.md`, `tests/test_phase4_security.py`
- Modify: `src/sushi/body/{safety,os_primitives,browser_harness,cua_mcp}.py`, `src/sushi/bridge/{safety_guard,antigravity}.py`, `src/sushi/core/{router,memory}.py`, `src/sushi/channels/urgent_alerts.py`, `src/sushi/server/{auth,app}.py`
**Simplicity Check:** Zero new PyPI/Node dependencies; stdlib-only redaction + path normalization + raw ASGI header wrapper; minimal `systemd` unit + README only (zero Docker/Ansible).

- [ ] **T1.1 (Red-First Adversarial Tests):** Create `tests/test_phase4_security.py` and confirm failure (`NO_PROXY=127.0.0.1,localhost uv run pytest tests/test_phase4_security.py`) covering:
  - **Secret Redaction:** `redact_secrets()` + `SecretRedactionFilter` scrub configured secrets (`len >= 8`), `ntfy` topic URL segments, `Bearer` / `key=` tokens, and `AIza`/`gsk_`/`sk-or-v1-`/`nvapi-` patterns across logs, `RouterExhaustedError`, `app.py` HTTP/WS error payloads (including Groq STT upstream errors), and `MemoryStore` (`add_message` / FTS5 / `log_audit` / `record_verification_run`) without corrupting short normal prose.
  - **Canonical Windows Path-Jail:** `create_workspace_item()` and `delete_workspace_item()` + `safety.py` + `safety_guard.py` reject `..` traversal, UNC/`\\?\`/`\??\` namespaces, NTFS ADS `:`, trailing dots/spaces, Win32 reserved devices (`CON`, `NUL`, `COM1`, `LPT1`), symlinks, NTFS junctions, `8.3` short-name protected aliases, and `PROTECTED_PATH_PREFIXES` (`skills`, `config`, `data`, `.git`, `.ssh`, `.env*`).
  - **Child-Env Scrubbing & `shell=False` AST Audit:** Subprocesses in `os_primitives.py` (`run_shell_command`, `launch_app`), `browser_harness.py`, `cua_mcp.py`, and `antigravity.py` scrub `SUSHI_*` secrets, API keys, and `PYTHONPATH`/`NODE_OPTIONS`; static AST scan verifies zero `shell=True` or `create_subprocess_shell`/`os.system` in `src/` and `scripts/`.
  - **Auth, CSWSH, POST CSRF & Headers:** ASGI responses include `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, strict local `Content-Security-Policy` (no `'unsafe-inline'`), and `Cache-Control: no-store` on `/api/*`; `/ws` rejects cookie-auth upgrades missing `Origin` (allowing empty `Origin` only for first-frame `{"type":"auth"}`); `POST /api/*` rejects mismatched `Origin`/`Referer`; `SafetyGate` 120s fail-closed + `SUSHI_AGY_AUTH_MODE=api_key` + `BRIDGE_SOFT_DENIAL` regression checks pass.
- [ ] **T1.2 (Secret Scrubber & Child-Env Scrubbing):**
  - Implement `src/sushi/core/redaction.py` (`redact_secrets()`, `SecretRedactionFilter`, `scrub_child_env()`).
  - Wire into `core/router.py`, `core/memory.py`, `channels/urgent_alerts.py`, `server/app.py`, `bridge/antigravity.py` (removing duplicated local `_redact_secret`), `body/os_primitives.py`, `body/browser_harness.py`, and `body/cua_mcp.py`.
- [ ] **T1.3 (Canonical Windows Path-Jail & Auth/Header Guards):**
  - Implement `src/sushi/body/path_jail.py` (`normalize_win_segment()`, `is_protected_relative_path()`, `check_windows_path_hygiene()`, `is_symlink_or_junction()`) and wire cleanly into `body/safety.py`, `body/os_primitives.py` (`create_workspace_item` + `delete_workspace_item`), and `bridge/safety_guard.py`.
  - Add ASGI security headers + `POST /api/*` Origin/Referer check + strict cookie-WS `Origin` enforcement in `src/sushi/server/{auth,app}.py`.
- [ ] **T1.4 (Minimal BYO Linux Split Bundle):**
  - Author `deploy/byo-linux/sushi.service` (`MemoryMax=500M`, `Restart=on-failure`, `127.0.0.1:8090`, `EnvironmentFile`) and `deploy/byo-linux/README.md` (`SUSHI_MODE=split` over Tailscale Serve / Cloudflare Tunnel).
- [ ] **T1.5 (Slice 1 Gate & Atomic Commit):** Run `NO_PROXY=127.0.0.1,localhost uv run pytest`, `uv run ruff check .`, `uv run mypy src`; commit `feat(security): harden path-jail, secret redaction, CSWSH/headers, and split bundle`.

---

## Slice 2 — Resource Stability & Bounded-Growth Hardening
**Dependencies:** Slice 1 complete.
**Exact Files Touched:**
- Create: `tests/test_phase4_stability.py`
- Modify: `src/sushi/core/memory.py`, `src/sushi/server/app.py`, `src/sushi/body/watchdog.py`
**Simplicity Check:** Direct SQLite `PRAGMA wal_checkpoint(TRUNCATE)` & startup SQL sweep; no background scheduler libraries or custom connection pools.

- [ ] **T2.1 (Red-First Stability Tests):** Create `tests/test_phase4_stability.py` and confirm failure (`NO_PROXY=127.0.0.1,localhost uv run pytest tests/test_phase4_stability.py`) covering:
  - `MemoryStore` triggers `PRAGMA wal_checkpoint(TRUNCATE)` when `-wal` exceeds threshold (`4 MB` / explicit `maybe_checkpoint_wal()`), bounding `-wal` `<= 8 MB`, and passes `integrity_check()`.
  - `create_app()` startup auto-expires orphaned non-`tier3_markdown_write` `pending_approvals` rows while keeping `tier3_markdown_write` reconnect replay intact.
  - Clean `lifespan` shutdown leaves zero leaked `ws_tasks`, `socket_locks`, `SafetyGate` waiters, or child processes; `WatchdogSupervisor` `500 MB` x2 hard kill triggers `ntfy` Priority 5 + bounded backoff recovery and `CIRCUIT_OPEN` at 5 restarts in 10m.
- [ ] **T2.2 (Implement Bounded WAL, Startup Sweep & Shutdown Hygiene):**
  - Add `wal_size_bytes()`, `maybe_checkpoint_wal()`, `expire_orphaned_approvals()`, and `integrity_check()` in `src/sushi/core/memory.py`.
  - Call `expire_orphaned_approvals()` in `create_app()` startup and verify clean shutdown / `socket_locks` / `ws_tasks` / `SafetyGate` teardown in `src/sushi/server/app.py` and `src/sushi/body/watchdog.py`.
- [ ] **T2.3 (Slice 2 Gate & Atomic Commit):** Run `NO_PROXY=127.0.0.1,localhost uv run pytest`, `uv run ruff check .`, `uv run mypy src`; commit `feat(stability): bound SQLite WAL growth, orphan approvals, and shutdown cleanup`.

---

## Slice 3 — Deterministic Accelerated Soak Suite & 72-Hour Windows Session 1 Soak Runner
**Dependencies:** Slices 1–2 complete.
**Exact Files Touched:**
- Create: `scripts/soak_runner.py`, `tests/test_phase4_soak.py`
**Simplicity Check:** Pure `psutil` + `httpx` + `websockets` + stdlib JSONL rotating logger; zero Prometheus/Grafana/OpenTelemetry dependencies and zero live LLM quota calls during soak ticks.

- [ ] **T3.1 (Red-First Accelerated Soak Tests):** Create `tests/test_phase4_soak.py` and confirm failure (`NO_PROXY=127.0.0.1,localhost uv run pytest tests/test_phase4_soak.py`) covering:
  - Accelerated multi-cycle soak against `create_app()` (`trust_env=False`): `/api/health`, `/ws` ping + reconnect storms, `< 50 ms` `FastPathRouter` bursts, SQLite WAL churn + `TRUNCATE`, isolated temp Red-card create/deny/expire cycles.
  - Asserts ADR-008 thresholds: RSS growth `<= 2.0 MB`, `WAL <= 8 MB` post-checkpoint, active `asyncio` task & open handle delta `<= +2`, max event-loop lag `< 250 ms`.
  - Tests `scripts/soak_runner.py` telemetry analyzer (`--analyze`) for pass vs. slope/RSS/WAL/lag failure detection and `--chaos-drill` watchdog kill-recovery + `PRAGMA integrity_check`.
- [ ] **T3.2 (Implement `scripts/soak_runner.py`):**
  - Out-of-process Windows Session 1 soak runner (`--duration-hours 72`, `--interval-s 60`, `--telemetry-path data/soak_telemetry.jsonl`, `--chaos-drill`, `--analyze`) exercising zero-quota local paths, writing bounded rotating JSONL telemetry, and evaluating ADR-008 pass/fail gates (`<= 384 MB` steady, `< 500 MB` peak, slope `<= 0.5 MB/hr`, `WAL <= 8 MB`, handles/tasks delta `<= +2`, loop lag `< 250 ms`, `100%` chaos recovery).
- [ ] **T3.3 (Slice 3 & Gate 4A Handover):** Run `NO_PROXY=127.0.0.1,localhost uv run pytest`, `uv run ruff check .`, `uv run mypy src`; commit `feat(soak): add accelerated soak suite and 72h Windows soak runner`; update `implementationprogress.md` and refresh Graphify for Gate 4A closure.

---

# Part B — Post-Core Polish & Phase 4 Verification Gate (Gate 4B / Chat 3: Slices 4–6)

## Slice 4 — PWA Red-Tier `[Approve]`/`[Deny]` Card Protocol & UI Overhaul
**Dependencies:** Slices 1–2 complete.
**Exact Files Touched:**
- Create: `tests/test_pwa_approvals_e2e.py`
- Modify: `src/sushi/core/config.py`, `src/sushi/server/app.py`, `src/sushi/server/static/{index.html,styles.css,app.js,sw.js}`
**Simplicity Check:** Zero-build pure HTML/CSS/JS + `sw.js` (`v3`); zero React/Tailwind/npm pipeline and zero inline script/style CSP violations.

- [ ] **T4.1 (Red-First PWA & E2E Tests):** Create `tests/test_pwa_approvals_e2e.py` and confirm failure (`NO_PROXY=127.0.0.1,localhost uv run pytest tests/test_pwa_approvals_e2e.py`) covering:
  - Configurable desktop approval TTL (`SUSHI_APPROVAL_TTL_S`, default `120.0`) wired from `SushiConfig` → `SafetyGate`.
  - WS + HTTP `GET /api/approvals` hydration, duplicate-click idempotency, `Deny` → workspace file untouched, `Approve` → workspace-jailed file deleted, and short-TTL `Expire` → fail-closed (`status="expired"`, file untouched).
  - Static shell parity checks (`sw.js` `v3`, zero inline `<script>`/`style=` in `index.html`/`app.js`, sticky `#approvals-tray`, countdown & `EXPIRED — FAIL-CLOSED` markup hooks).
- [ ] **T4.2 (Implement PWA Card & UI Overhaul):**
  - Wire `approval_ttl_s` in `src/sushi/core/config.py` and `src/sushi/server/app.py`.
  - Update `src/sushi/server/static/{index.html,styles.css,app.js,sw.js}` (`sushi-pwa-shell-v3`): `GET /api/approvals` boot/SSE hydration, sticky auto-focused `#approvals-tray`, live `expires_at` countdown (`Expires in Ns`), structured target/args `details` block, duplicate-click lock, visible `EXPIRED — FAIL-CLOSED (Not Executed)` state, and responsive mobile/desktop dark-mode polish (`>= 44px` tap targets).
- [ ] **T4.3 (Native `/browser` E2E Verification & Atomic Commit):** Run `NO_PROXY=127.0.0.1,localhost uv run pytest`, `uv run ruff check .`, `uv run mypy src`, verify `Deny` / `Approve` / `Expire` flows in `/browser` against an isolated temp workspace, and commit `feat(pwa): overhaul Red-tier approval cards, countdown UX, and mobile/desktop UI`.

---

## Slice 5 — `clap_vad.py` Auto-Start Resilience, Sample-Rate/AGC Tuning & `mic-test`
**Dependencies:** Core baseline (`config.py`, `clap_vad.py`, `app.py`).
**Exact Files Touched:**
- Modify: `src/sushi/core/config.py`, `src/sushi/voice/clap_vad.py`, `src/sushi/server/app.py`, `.env.example`, `tests/test_voice_wake.py`
**Simplicity Check:** Pure `sounddevice` + `numpy` + `onnxruntime` (1 ORT thread, zero `torch`); no new audio libraries.

- [ ] **T5.1 (Red-First Voice & Calibration Tests):** Extend `tests/test_voice_wake.py` and confirm failure (`NO_PROXY=127.0.0.1,localhost uv run pytest tests/test_voice_wake.py`) covering:
  - `SushiConfig` parses `SUSHI_MIC_DEVICE` and `SUSHI_CLAP_{PEAK_MIN,RMS_RATIO,MAX_DURATION_MS,MIN_GAP_MS,MAX_GAP_MS,COOLDOWN_S}` with bounded validation.
  - `select_input_stream_params()` probes device native `default_samplerate` cleanly with `resolved_device` before fallback rates (`48000`, `44100`, `16000`).
  - `VoiceWakeWorker` stays alive with bounded backoff re-probing when mic is absent or disconnects (`AudioDeviceUnavailableError`) rather than exiting permanently.
  - `run_mic_diagnostic()` (`uv run sushi mic-test`) prints copy-pasteable `SUSHI_CLAP_PEAK_MIN` / `SUSHI_CLAP_RMS_RATIO` `.env` recommendations from observed noise floor and peaks.
- [ ] **T5.2 (Implement Config-Driven Calibration & Hot-Plug Resilience):**
  - Add `SUSHI_MIC_DEVICE` and `SUSHI_CLAP_*` fields to `src/sushi/core/config.py` and `.env.example`; wire into `VoiceWakeWorker` in `src/sushi/server/app.py`.
  - Update `select_input_stream_params()`, `VoiceWakeWorker._run_thread()`, and `run_mic_diagnostic()` in `src/sushi/voice/clap_vad.py`.
- [ ] **T5.3 (Slice 5 Gate & Atomic Commit):** Run `NO_PROXY=127.0.0.1,localhost uv run pytest`, `uv run ruff check .`, `uv run mypy src`; commit `feat(voice): add config-driven clap calibration, mic hot-plug resilience, and diagnostics`.

---

## Slice 6 — `scripts/verify_phase4.py` Integrated Gate & Phase 4 Closure
**Dependencies:** Slices 1–5 complete.
**Exact Files Touched:**
- Create: `scripts/verify_phase4.py`, `tests/test_phase4_verification.py`
- Modify: `implementationprogress.md`, `lessons.md`, `docs/codebase-map/{GRAPH_REPORT.md,graph.json}`
**Simplicity Check:** Reuses existing `verify_phase3.py` patterns (`NO_PROXY=127.0.0.1,localhost`, `trust_env=False`, zero `torch` check, `< 50 ms` p99, `<= 384 MB` live RSS) + invokes Phase 4 security/soak suites and optional `--live` / `--live-soak` / `--browser-e2e`.

- [ ] **T6.1 (Red-First Gate Script Tests):** Create `tests/test_phase4_verification.py` and confirm failure (`NO_PROXY=127.0.0.1,localhost uv run pytest tests/test_phase4_verification.py`) verifying CLI flag parsing (`--live`, `--live-soak`, `--browser-e2e`, `--skip-suite`), `NO_PROXY` + `trust_env=False` enforcement, `>= 85%` coverage check, and RSS/fast-path threshold validation.
- [ ] **T6.2 (Implement `scripts/verify_phase4.py` & Close Phase 4):**
  - Implement `scripts/verify_phase4.py`.
  - Run `NO_PROXY=127.0.0.1,localhost uv run python scripts/verify_phase4.py` (and `--browser-e2e` / `--live` as configured), `uv run python scripts/audit_harness_budget.py`, and `uv run python scripts/update_graph.py`.
  - Update `implementationprogress.md` and evidence-gated `lessons.md`, verify clean `git status`, and commit `feat(phase4): add verify_phase4 gate, tests, and phase 4 closure`.
