# ADR 008: Phase 4 Security Hardening, 72-Hour Soak & Post-Core Polish

- **Status:** Accepted (Phase 4 Architectural Lock-In; extends ADR 003–007)
- **Date:** 2026-12-02
- **Context:** Phases 1A–3 delivered the free-tier LLM router, WAL+FTS5 memory, Installable Sushi PWA, Cloudflare hybrid relay, Session 1 Local Body (`FastPathRouter`, `SafetyGate`, `WatchdogSupervisor`, `CuaMcpBridge`, `BrowserHarness`, `VoiceWakeWorker`), 4-stage cross-model verification loop, and `AgyCliBackend`. Before declaring production readiness on low-RAM Windows 11 hardware (HP EliteBook 840 G2, ~800 MB free RAM), Phase 4 audits and unifies security boundaries, proves 72-hour continuous memory/stability resilience, polishes the PWA Red-tier approval UX and laptop mic calibration, and adds the minimal `SUSHI_MODE=split` systemd slice.

---

## Decision

### 1. End-to-End Security Hardening Audit & Threat Model

1. **Central Stdlib Secret Scrubber (`redact_secrets()` + Root `logging.Filter`):**
   - Extract one zero-dependency stdlib secret scrubber + `logging.Filter` applied across Python logs, `app.py` HTTP/WS error payloads (including upstream Groq STT errors), `urgent_alerts.py` (`ntfy` topic URL paths), `LLMRouter` (`RouterExhaustedError` / transport traces), and `MemoryStore` (`add_message`, `log_audit`, `record_verification_run`) so secrets never persist into SQLite FTS5 or audit trails.
   - Scrubs configured runtime secrets (`len >= 8` to prevent false collisions in normal prose), `ntfy` `/<topic>` URL segments, `Authorization: Bearer ...`, query `key=`/`token=`/`secret=` parameters, and known token prefixes (`AIza...`, `gsk_...`, `sk-or-v1-...`, `nvapi-...`).
   - **Rejected Alternative:** Heavy DLP classifiers or SQLCipher database encryption (rejected for complexity, native binary deps, and RAM overhead).

2. **Canonical Windows Path-Jail & Child-Env Scrubbing:**
   - Unify Windows path-jail and protected-prefix enforcement (`PROTECTED_PATH_PREFIXES`, `..` normalization, UNC/`\\?\`/`\??\` device paths, NTFS ADS `:`, trailing dots/spaces, reserved Win32 device names, symlinks, NTFS junctions, and Windows `8.3` short-name expansion/blocking) into one canonical helper enforced across `body/safety.py`, `body/os_primitives.py` (both `create_workspace_item` and `delete_workspace_item`), and `bridge/safety_guard.py`.
   - Extend `AgyCliBackend`-style child environment scrubbing (stripping `SUSHI_*` secrets, API keys, and loader injection vars like `PYTHONPATH`/`NODE_OPTIONS`) to subprocesses spawned by `os_primitives.py` (`run_shell_command`, `launch_app`), `browser_harness.py`, and `cua_mcp.py`.
   - Maintain strict `shell=False` across all production `src/` and `scripts/` subprocess calls.

3. **HTTP Security Headers, CSWSH Tightening & POST CSRF Defense:**
   - Wrap FastAPI responses in a lightweight ASGI security-headers middleware setting `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, strict local-only `Content-Security-Policy` (`default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self' ws: wss:; worker-src 'self'; manifest-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'self'` — zero `'unsafe-inline'`), and `Cache-Control: no-store` on `/api/*`.
   - Tighten `/ws` CSWSH protection in `server/auth.py` / `server/app.py`: cookie-authenticated `/ws` upgrades **MUST** present a matching `Origin` header (`Host` / `X-Forwarded-Host` / configured relay origin); empty `Origin` is accepted **only** when authenticating via explicit first-frame `{"type": "auth", "secret": "..."}` (non-browser CLI/test clients).
   - Validate `Origin`/`Referer` when present on state-changing `POST /api/*` routes (`/api/approvals/*`, `/api/chat`, `/api/voice`, `/api/auth/logout`) alongside `SameSite=Lax` cookies.

4. **Minimal `deploy/byo-linux/` Split Bundle (`SUSHI_MODE=split`):**
   - Provide strictly 1 hardened `systemd` unit (`deploy/byo-linux/sushi.service` with `MemoryMax=500M`, `Restart=on-failure`, loopback bind `127.0.0.1:8090`, `EnvironmentFile`) and 1 concise `deploy/byo-linux/README.md` covering Tailscale Serve / Cloudflare Tunnel `SUSHI_MODE=split` wiring.
   - **Rejected Alternative:** Ansible, Terraform, or Docker Compose stacks (violates Simplicity First and zero-Docker constraints).

---

### 2. 72-Hour Continuous RAM & Stability Soak Architecture

1. **Bounded SQLite WAL Checkpointing (`src/sushi/core/memory.py`):**
   - Add periodic bounded `PRAGMA wal_checkpoint(TRUNCATE)` triggered inside `MemoryStore` when `-wal` grows past threshold (`4 MB` or write-count interval) so `-wal` never grows unboundedly over 72 hours.

2. **Dual-Mode Soak & Watchdog Chaos Architecture:**
   - **Mode A — Deterministic Accelerated Soak (`pytest` + `scripts/verify_phase4.py`):** Runs in seconds/minutes inside CI/offline verification with synthetic `/ws` connect/disconnect storms, `< 50 ms` fast-path bursts, SQLite WAL insert/query/truncate churn, Red-card create/deny/expire cycles, and strict RSS/task/handle/WAL assertions.
   - **Mode B — Real 72-Hour Session 1 Soak (`scripts/soak_runner.py`):** Runs out-of-process alongside `WatchdogSupervisor`, exercising **zero-quota local paths only** (`/api/health`, `/ws` ping/reconnect churn, `< 50 ms` `FastPathRouter`, SQLite WAL churn, isolated temp Red-card deny/expire) so ₹0 free-tier LLM daily RPD limits are never burned. Logs bounded rotating JSONL telemetry every `60s` (`rss_mb`, `vms_mb`, `db_mb`, `wal_mb`, `open_handles`, `asyncio_tasks`, `loop_lag_ms`).
   - **Explicit Chaos Drill (`--chaos-drill`):** Intentionally drives a child RSS spike `>= 500 MB` (or forced child failure) under `WatchdogSupervisor`, verifying tree termination, `ntfy` Priority 5 delivery, bounded restart recovery, and `PRAGMA integrity_check` pass.

3. **Locked Soak Pass/Fail Thresholds:**
   - **Steady-state tree RSS:** `<= 384 MB` (`< 500 MB` hard peak).
   - **Linear RSS growth slope:** `<= 0.5 MB/hr` after `15m` warmup (`<= 2.0 MB` total delta in accelerated soak).
   - **SQLite WAL size:** `<= 8 MB` post-checkpoint.
   - **Resource leak bounds:** Open handles and active `asyncio` task count delta `<= +2` at steady state.
   - **Event-loop lag:** `< 250 ms` max tick lag.
   - **Chaos resilience:** `100%` automated recovery across watchdog kill/restart drills with zero database corruption.

---

### 3. Post-Core Polish — PWA Red-Tier Approval Cards & UI Overhaul

1. **Startup Orphan Approval Sweep (`src/sushi/server/app.py` & `memory.py`):**
   - On `create_app()` startup, auto-expire any stale `status='pending'` rows whose action is **not** `tier3_markdown_write` (because their in-memory `SafetyGate` `asyncio.Event` waiter died with the prior server process), preventing un-actionable zombie cards while preserving `tier3_markdown_write` reconnect replay.

2. **Zero-Build PWA Card Contract & UI Overhaul (`src/sushi/server/static/`):**
   - Keep pure zero-build HTML/CSS/JS + bump `sw.js` cache to `sushi-pwa-shell-v3` (never caching `/api/*` or `/ws`).
   - Hydrate unresolved cards via `GET /api/approvals` on login/boot and SSE fallback (in addition to `/ws` connect replay).
   - Render Red-tier cards inside a sticky, auto-focused `#approvals-tray` showing: `RED APPROVAL` badge, action name, summary, structured target/args `details`, live `120s` countdown (`Expires in Ns`), duplicate-click button lock (`WS` + `POST /api/approvals/{request_id}` HTTP fallback), and an explicit **`EXPIRED — FAIL-CLOSED (Not Executed)`** state when `expires_at` passes or `approval_resolved` emits `status="expired"`.
   - Polish responsive dark-mode mobile + desktop layout (`>= 44px` touch targets, `env(safe-area-inset-*)`, accessible contrast).

3. **Automated `/browser` E2E Verification Plan:**
   - Verify all three Red-tier card lifecycles (`Deny` → workspace file untouched; `Approve` → workspace-jailed file deleted; `Expire` → fail-closed with short configurable test TTL, e.g. `3s`, file untouched) using native Playwright / `/browser` against an isolated ephemeral `data_dir/workspace`.

---

### 4. Post-Core Polish — HP EliteBook 840 G2 Mic & Double-Clap Calibration

1. **Config-Driven DSP & Resilient Lifecycle (`src/sushi/core/config.py`, `src/sushi/voice/clap_vad.py`):**
   - Expose `SUSHI_MIC_DEVICE`, `SUSHI_CLAP_PEAK_MIN` (`0.08`), `SUSHI_CLAP_RMS_RATIO` (`5.0`), `SUSHI_CLAP_MAX_DURATION_MS` (`140.0`), `SUSHI_CLAP_MIN_GAP_MS` (`150.0`), `SUSHI_CLAP_MAX_GAP_MS` (`750.0`), and `SUSHI_CLAP_COOLDOWN_S` (`2.0`) in `SushiConfig` and `.env.example`, wired into `VoiceWakeWorker`.
   - Fix `select_input_stream_params()` to probe the device's native `default_samplerate` cleanly with `resolved_device` before fallback rates (`48000`, `44100`, `16000`), resampling via `np.interp` (zero `torch`).
   - Keep `VoiceWakeWorker` alive with bounded backoff re-probing when no microphone is attached or a headset disconnects, instead of terminating permanently after 3 retries.

2. **Calibration Output (`uv run sushi mic-test`):**
   - Emit measured ambient noise floor, peak/SNR telemetry, and ready-to-copy `SUSHI_CLAP_PEAK_MIN` / `SUSHI_CLAP_RMS_RATIO` `.env` recommendations at the end of the 15-second capture window.

---

### 5. Phase 4 Verification Gate (`scripts/verify_phase4.py`) & Phase 5 Deferral

1. **Offline-Default Gate + Optional Live Flags:**
   - Default run enforces `NO_PROXY=127.0.0.1,localhost`, `trust_env=False`, `uv run pytest` (`>= 85%` coverage), `uv run ruff check .`, `uv run mypy src` (`--strict`), zero `torch`/`torchaudio`, `< 50 ms` fast-path p99, live RSS `<= 384 MB`, adversarial security suite (path-jail/ADS/UNC/`8.3`/junctions, CSWSH empty-Origin cookie reject, POST CSRF, secret redaction, AST `shell=False` scan), and accelerated soak pass.
   - Optional flags: `--live-soak <minutes>` and `--browser-e2e`.

2. **Explicit Phase 5 (Wave 5) Deferral:**
   - `AgySdkBackend` benchmarking (`google-antigravity` Apache 2.0 SDK) and unattended `/schedule` batch loops remain explicitly deferred to **Phase 5 (Wave 5)** to keep Phase 4 zero-idle-RAM (`AgyCliBackend`) and strictly scoped.

---

## Consequences

- Zero new heavyweight PyPI or Node dependencies; `<= 384 MB` steady RSS, `500 MB` watchdog hard ceiling, `₹0` local default, and `< 50 ms` fast-path p99 remain preserved.
- `AGENTS.md` remains `< 60` lines (22 lines) with zero derivable fluff.
