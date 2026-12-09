# Project Sushi (`sushi`) — Phased Functional Specification

## Overview

Project Sushi is a forever-free, open-source portable personal AI agent combining Hermes Agent orchestration, a lean Windows 11 Interactive Session 1 Local Body (`<= 384 MB` target / `500 MB` hard cap), an Installable Sushi PWA mobile app (superseding Meta WhatsApp Cloud API for Phase 1A per [ADR 004](docs/adr/004-sushi-pwa-mobile-app.md)), hands-free wake/voice input, and a 4-stage verification loop.

---

## Phase 0 — Greenfield Setup & Persistent Environment (`COMPLETE`)

### Scope
- Git wiring to `https://github.com/xAvirajx/Sushi.git` (`main`).
- `uv` Python `>=3.12` scaffold (`src/sushi/{core,local_body,verification}`, `workers/whatsapp-relay`, `deploy/byo-linux`, `scripts`, `docs/adr`, `tests`).
- Strict `.gitignore`, `.env.example`, and `sushi-core` Antigravity workspace profile.
- 7-file persistent environment (`AGENTS.md`, `.specify/memory/constitution.md`, `spec.md`, `design.md`, `GLOSSARY.md` + ADRs, `implementationprogress.md`, `lessons.md`) + `scripts/update_graph.py`.

### Acceptance Gate
- `uv run pytest` passes; `python scripts/update_graph.py` emits `docs/codebase-map/GRAPH_REPORT.md`; clean commit pushed to `origin main`.

---

## Phase 1A — All-Local Core + Installable Sushi PWA (`COMPLETE`)

### Functional Requirements
1. **Typed Configuration, Mode Loader & CLI (`src/sushi/core/config.py`, `src/sushi/__init__.py`):**
   - Parse `SUSHI_MODE` (`local` default, `hybrid`, `split`), RAM caps (`384`/`500`), LLM keys, `SUSHI_APP_SECRET`, `NTFY_SERVER`/`NTFY_TOPIC`, and locked Hermes security flags (`skills.write_approval=True`, `memory.write_approval=True`).
   - Provide `uv run sushi start` CLI entrypoint binding FastAPI/Uvicorn strictly to `127.0.0.1:8090` (loopback-only behind tunnel).
2. **Verified Late-2026 Free LLM Router (`src/sushi/core/router.py`):**
   - Task profiles:
     - `fast`: `gemini-3.8-flash` → Groq `openai/gpt-oss-120b` → Groq `qwen/qwen3.8-27b` → OpenRouter `:free` → NVIDIA NIM → (optional) Cloudflare Workers AI.
     - `reasoning`: `gemini-2.5-pro` → `gemini-3.8-flash` → Groq `openai/gpt-oss-120b` → OpenRouter `:free` → NVIDIA NIM → (optional) Cloudflare Workers AI.
     - `critic`: Groq `qwen/qwen3.8-27b` → Groq `openai/gpt-oss-120b` → OpenRouter `:free` → NVIDIA NIM (preserving cross-model independence).
   - Failover & backoff: `429` triggers immediate failover + `60s` in-memory cooldown for that model/provider; transient `5xx`/network timeouts (`20s` fast / `45s` reasoning cap) perform `1` short jittered retry (`~1s`) before failover; streaming retries/fallbacks occur only before the first emitted token.
   - Total exhaustion raises `RouterExhaustedError` containing structured per-provider failure reasons (zero silent `except: pass` or empty fallback strings).
   - **Banned Model Registry:** Hard-rejects `github_models`, `llama-3.3-70b-versatile`, `gemini-2.0-flash`, `cerebras`, and `mistral` free API at both startup config load and every runtime request (`BannedModelError`).
3. **3-Tier SQLite WAL+FTS5 + Markdown Memory (`src/sushi/core/memory.py`):**
   - Tier 1: Bounded RAM sliding window (`20` turns / `~6,000` chars per active session).
   - Tier 2: Single WAL-mode SQLite database (`data/sushi.db`, `PRAGMA cache_size=-8000`, `mmap_size=0`, `synchronous=NORMAL`) with `sessions`, `messages`, `messages_fts` (`FTS5` synced via triggers), `pending_approvals`, and `audit_log` (`<= 25 MB` RAM overhead, zero ChromaDB).
   - Tier 3: Tracked `config/SOUL.md` & `config/USER.md.template`; auto-bootstraps gitignored `data/USER.md` from `USER.md.template` if missing; assembles `[SOUL.md + data/USER.md + top-K FTS5 recalled memories + Tier-1 turns]` capped to `12,000` chars.
   - Locked `memory.write_approval=True`: Tier-2 SQLite episodic logging runs automatically; any agent-initiated Tier-3 Markdown mutation (`SOUL.md`, `USER.md`, `lessons.md`) is blocked behind a Red-tier `[Approve]`/`[Deny]` Action Card.
4. **Installable Sushi PWA & FastAPI/WebSocket Server (`src/sushi/server/`):**
   - **Auth & Brute-Force Guard:** `POST /api/auth/login` verifies `SUSHI_APP_SECRET` via `hmac.compare_digest` and sets an `HttpOnly; SameSite=Lax` HMAC-SHA256 signed session cookie (`7-day` TTL; `Secure=True` when `https` or `X-Forwarded-Proto=https`, `Secure=False` only on plain loopback `127.0.0.1`/`localhost`). Enforces `5` failed attempts → `5-minute` per-IP lockout. WebSocket `GET /ws` validates the signed cookie on handshake (plus explicit WS first-frame `{"type": "auth", "secret": "..."}` fallback for non-browser CLI/test clients; query-string secrets forbidden).
   - **Zero-Build Dark-Mode PWA Shell:** Pure HTML/CSS/JS + `manifest.json` + `sw.js` + app icon. Service Worker caches static shell assets only (network-first + offline banner) and never caches `/api/*` or `/ws`.
   - **Cross-Browser Mobile Voice (`POST /api/voice`):** PWA probes `MediaRecorder.isTypeSupported` (`audio/webm;codecs=opus` → `audio/mp4` → `audio/ogg;codecs=opus`), uploads up to `10 MB` with real MIME/extension, and forwards directly to Groq `whisper-large-v3` (zero local `ffmpeg`).
   - **Red-Tier Action Cards:** Persisted in SQLite `pending_approvals` (`10m` default TTL); server pushes `approval_request`, client submits idempotent `approval_response` (`approve` | `deny`), server broadcasts `approval_resolved` and automatically replays unresolved cards on `/ws` reconnect.
5. **Urgent Alerts (`src/sushi/channels/urgent_alerts.py`):**
   - Sends `POST ${NTFY_SERVER}/${NTFY_TOPIC}` with `Priority: 5` (Android DND override), `Title`, `Tags`, and optional PWA `Click` URL.
   - When `NTFY_TOPIC` is unset: logs a structured `WARNING` and returns `AlertSkipped` (non-fatal). When configured and HTTP delivery fails: raises/returns structured `AlertDeliveryError`.
6. **Tunnel & Phase 1A Verification (`scripts/start_tunnel.py`, `scripts/verify_phase1a.py`):**
   - `scripts/start_tunnel.py`: auto-detects Tailscale Serve first (`https://<machine>.<tailnet>.ts.net`), falls back to `cloudflared` Quick Tunnel, prints an ASCII/Unicode terminal QR code + URL, and supports `--provider auto|tailscale|cloudflared` and `--port 8090`.
   - `scripts/verify_phase1a.py`: offline gate checks `pytest` (`>= 85%` coverage), `ruff`, `mypy --strict`, banned-model test, local `127.0.0.1:8090` auth/WS/Red-card/memory round-trip, and `psutil` RSS (`<= 384 MB` pass / `> 500 MB` hard FAIL); `--live` flag adds real Gemini/Groq/`ntfy` smoke checks.

### Acceptance Gate
- `uv run python scripts/verify_phase1a.py` exits `0` with `>= 85%` coverage across `sushi.core`, `sushi.server`, and `sushi.channels`, zero `ruff`/`mypy` errors, and live server RSS `<= 384 MB` (hard fail `> 500 MB`).
- Optional `uv run python scripts/verify_phase1a.py --live` verifies end-to-end LLM routing, Groq Whisper STT, and `ntfy` Priority 5 delivery.

---

## Phase 1B — Forever-Free 24/7 Cloudflare Hybrid Relay (`COMPLETE`)

### Functional Requirements
1. **Cloudflare Worker Hybrid Relay (`relay/`, TypeScript, ₹0 Free Tier):**
   - Serves as the single permanent PWA HTTPS origin (`https://sushi-relay.<subaccount>.workers.dev`) per [ADR 005](docs/adr/005-cloudflare-hybrid-relay.md), superseding the empty `workers/whatsapp-relay/` placeholder.
   - **Free-Tier Storage (D1 Only):** Uses Cloudflare D1 Free (`100k` writes/day, `5M` reads/day) for `offline_queue` and `edge_rate_limits`; paid Workers features (Workers Paid, paid Durable Objects, Queues, R2, Hyperdrive) and KV queueing (`1k` writes/day cap) are banned.
   - **Live Proxy Mode (Laptop Awake):** Probes/proxies HTTP, `/api/*`, and WebSocket `/ws` traffic to the laptop's persistent Tailscale Funnel origin (`https://<TAILSCALE_HOSTNAME>`), injecting Origin Auth Headers (`X-Sushi-Origin-Timestamp` + `X-Sushi-Origin-Signature` HMAC-SHA256 using `SUSHI_RELAY_SECRET`).
   - **Sleep Fallback Mode (Laptop Unreachable):** Serves static PWA shell, authenticates `SUSHI_APP_SECRET` (`5` fail → `5m` edge IP lockout), transcribes `POST /api/voice` directly via Groq `whisper-large-v3` (never storing raw audio in D1), responds to chat/Q&A via `gemini-3.8-flash` / Groq `openai/gpt-oss-120b` (HTTP/SSE), and enqueues text/action tasks into D1 `offline_queue` (`max 100` pending items, `24h` TTL, unique `idempotency_key`).
   - **Zero Secrets in `wrangler.toml`:** `SUSHI_APP_SECRET`, `SUSHI_RELAY_SECRET`, `GEMINI_API_KEY`, and `GROQ_API_KEY` are provisioned strictly via `wrangler secret put`.
2. **Local FastAPI Hybrid Additions (`src/sushi/relay/`):**
   - **Origin Verification Middleware (`src/sushi/relay/middleware.py`):** Active **only** when `SUSHI_MODE=hybrid`; verifies `X-Sushi-Origin-Timestamp` (`±60s` replay window) and `X-Sushi-Origin-Signature` on Funnel-forwarded requests before reaching app handlers (allowing unauthenticated `/api/health` liveness heartbeat).
   - **Wake-Drain Client & Loop (`src/sushi/relay/client.py`, `src/sushi/relay/wake_drain.py`):** Active **only** when `SUSHI_MODE=hybrid` and `SUSHI_RELAY_URL` + `SUSHI_RELAY_SECRET` are configured. On startup and every `30s`, fetches pending D1 items (`GET /api/relay/queue`), executes/persists them in strict `id ASC` order, and acknowledges (`POST /api/relay/ack`) **only after** local SQLite commit succeeds.
   - **Zero Regression in `local` Mode:** When `SUSHI_MODE=local`, `src/sushi/relay/` middleware and background tasks are not registered and add `0 MB` RAM overhead.
3. **PWA Offline/Sleep & Queued Indicators (`src/sushi/server/static/`):**
   - Zero-build HTML/CSS/JS displays an explicit `"Laptop Sleeping (Queued)"` status banner and per-message queued badge when responses come from the Worker sleep fallback or are queued in D1, preserving WebSocket `/ws` when awake and HTTP/SSE fallback when asleep.
4. **Configuration (`src/sushi/core/config.py`, `.env.example`):**
   - Adds optional `SUSHI_RELAY_URL`, `SUSHI_RELAY_SECRET`, and `TAILSCALE_HOSTNAME` (required only when `SUSHI_MODE=hybrid`; optional/unused when `SUSHI_MODE=local`).

### Acceptance Gate
- Worker Vitest suite in `relay/` passes locally (D1 queue FIFO/cap/TTL, HMAC signing, edge rate limiter, WS/SSE proxy, Groq STT & Gemini/Groq sleep fallback mocks).
- `uv run pytest` passes with zero regression in `SUSHI_MODE=local`, origin-HMAC anti-replay tests, and end-to-end simulated sleep → queue → wake-drain tests without duplicate execution (`ruff` + `mypy --strict` clean, RSS `<= 384 MB`).

---

## Phase 2 — Local Windows Body, Wake/Wispr & 4-Tier GUI Pyramid (`COMPLETE`)

### Functional Requirements
1. **Archive Port Policy & Module Boundaries (`src/sushi/body/`, `src/sushi/voice/`):**
   - Strictly read-only reference against `"D:\sushi-v1-archive"`; zero wholesale copies, zero Baileys/ChromaDB/Ollama/MediaPipe, zero silent `except: pass`, and zero permanent background `tkinter` HUD thread.
   - Modules (superseding Phase 0 `src/sushi/local_body/` placeholder):
     - `src/sushi/body/`: `safety.py`, `os_primitives.py`, `fast_path.py`, `watchdog.py`, `cua_mcp.py`, `browser_harness.py`
     - `src/sushi/voice/`: `clap_vad.py`, `wispr_bridge.py`
2. **`< 50 ms` Regex Fast-Path (`src/sushi/body/fast_path.py`):**
   - Evaluates **before** LLM routing (wired into `_stream_chat_turn()` and voice dictation) using pre-compiled `fullmatch` regexes on normalized commands (compound/ambiguous queries fall through to planner).
   - Supports quick status (`time`, `date`, `battery`, `system_status`, binary arithmetic), in-process `asyncio` timers, volume/mute/unmute/lock screen, static-allowlisted app launch (`open <alias>` without WMI/Start-Menu scans), and Win32 `EnumWindows` window focus.
   - Returns structured `FastPathResult(matched, intent, tier, reply, data, latency_ms)`; mutating fast-path calls log synchronously to SQLite `audit_log` and emit a non-blocking Windows toast so end-to-end **p99 latency stays `< 50 ms`**.
3. **Watchdog & Hard `500 MB` RAM Enforcement (`src/sushi/body/watchdog.py`):**
   - Outer supervisor polls full `sushi` process-tree RSS (including lazy Tier 1/2 child bridges and tunnel) every `5s`:
     - `< WATCHDOG_SOFT_MB` (`384 MB`): `HEALTHY`.
     - `>= WATCHDOG_SOFT_MB` (`384 MB`): `SOFT_REAP` — logs `WARNING`, terminates idle Tier 1/2 bridges, triggers cache/GC prune.
     - `>= WATCHDOG_HARD_MB` (`500 MB`) across `2` consecutive polls (`10s` hysteresis): `HARD_KILL_BACKOFF` — `terminate()` → `2s` wait → `kill()` process tree, fires automatic `ntfy` Priority 5 alert (`AlertDeliveryError` logged, never fatal), and restarts with bounded exponential backoff (`2s`, `4s`, `8s`, max `5` restarts in `10 min` → `CIRCUIT_OPEN` halt).
4. **Cua/Windows-MCP Adapter, Browser Harness & Safety Gate (`src/sushi/body/safety.py`, `os_primitives.py`, `cua_mcp.py`, `browser_harness.py`):**
   - **Tier 0 (`os_primitives.py`):** Deterministic Windows OS/file/clipboard/volume/window tools (`shell=False`, zero silent catches).
   - **Tier 1 (`browser_harness.py`):** Lightweight CDP connector attaching strictly to an existing Edge/Chrome debug port (`BROWSER_CDP_URL`, failing fast with `BrowserCdpUnreachableError` if unavailable) or explicit RAM-checked bounded headless session with strict `try/finally` cleanup (`60s` idle reap) so browser RAM never leaks into Sushi.
   - **Tier 2 (`cua_mcp.py`):** Unified Cua Driver + Windows-MCP adapter routing all GUI/OS actions through `SafetyGate`, lazy-spawned in Session 1 and reaped after `60s` idle.
   - **Tier 3:** Cloud Gemini Vision (`gemini-3.8-flash`) fallback only on scaled screenshots.
   - **Safety Gate:**
     - **Green:** Read-only OS/DOM/UIA/screenshot/status/timer queries → auto-execute.
     - **Yellow / Amber:** Reversible local edits, volume, lock screen, allowlisted app launch, window focus, workspace-only non-overwrite file/folder create, safe UI click/type → logged to `audit_log` + non-blocking toast (fast-path) or `3s` abortable countdown (Tier 1/2 GUI).
     - **Red:** Shell/PowerShell/`cmd`, non-allowlisted launch, file delete/move/overwrite, credential/registry/Task Scheduler/settings edits, browser form submit/purchase/external send/password inputs, and Tier-3 Markdown edits → persists `pending_approvals` row (`120s` TTL for live desktop), pushes Phase 1A PWA `/ws` `[Approve]`/`[Deny]` card + Windows toast, and **fails closed (`ApprovalTimeoutError`)** on timeout.
5. **Hands-Free Audio Wake & Wispr/Groq Dictation (`src/sushi/voice/clap_vad.py`, `wispr_bridge.py`):**
   - `sounddevice` (`int16`, `16 kHz` mono or resampled from native `44.1/48 kHz`, `512`-sample / `32 ms` blocks) double-clap DSP trigger (default calibrated for HP EliteBook AGC: `peak >= 0.08`, `>= 5.0x` rolling RMS, `<= 140 ms` impulse duration, `150–750 ms` inter-clap window, `2.0s` cooldown; configurable via `SUSHI_CLAP_*`) + Silero VAD ONNX (`silero_vad.onnx`, `1` ORT thread, zero `torch`).
   - `VOICE_BACKEND=wispr|groq|handy` (`wispr` default): spawns an **ephemeral on-demand capture pill** (`0 MB` idle RAM), focuses it, and injects `WISPR_HOTKEY` (`ctrl+win+space` via Win32 `SendInput`); auto-falls back to `groq` (`whisper-large-v3`, in-memory WAV `BytesIO`, zero `ffmpeg`) if Wispr is not running or `VOICE_BACKEND=groq` is set.
6. **Configuration & Session 1 Installer:**
   - `.env.example` & `SushiConfig` support `VOICE_BACKEND` / `SUSHI_VOICE_BACKEND`, `WATCHDOG_SOFT_MB=384` / `SUSHI_TARGET_RAM_MB=384`, `WATCHDOG_HARD_MB=500` / `SUSHI_MAX_RAM_MB=500`, `BROWSER_CDP_URL=http://127.0.0.1:9222`, and `WISPR_HOTKEY=ctrl+win+space` / `SUSHI_WISPR_HOTKEY`.
   - `scripts/install_session1_task.ps1` registers Task Scheduler with *"Run only when user is logged on"* (Interactive Session 1).

### Acceptance Gate
- `uv run pytest` passes offline with deterministic mocks (zero silent `except: pass`, `ruff` + `mypy --strict` clean).
- Fast-path benchmark achieves **p99 `< 50 ms`**.
- Simulated `>= 500 MB` child triggers tree termination, bounded backoff, and `ntfy` Priority 5 alert (`<= 384 MB` steady-state target verified by `scripts/verify_phase2.py`).
- Tier 0→1→2→3 routing, attach-only CDP guard, and `120s` fail-closed Red-tier approval cards pass all unit/integration assertions.

---

## Phase 3 — Generalized 4-Stage Verification Loop & Antigravity Bridge (`COMPLETE`)

### Functional Requirements
1. **Selective Verification Trigger & `< 50 ms` Fast-Path Exemption:**
   - The 4-stage pipeline (`src/sushi/verification/`) wraps multi-step plans, Tier 0–3 tool/browser/desktop actions, Antigravity Bridge dispatches, and explicit verification or critical workflows (`verify=True` / `critical=True`).
   - `< 50 ms` pre-LLM `FastPathRouter` regex commands and casual conversational `FAST`/`REASONING` turns bypass verification completely so fast-path p99 remains `< 50 ms` and free-tier quotas are preserved.
2. **Generalized 4-Stage Verification Pipeline (`src/sushi/verification/`):**
   - **Stage 1 (Evidence Capture):** Collects bounded deterministic proof (`exit_code`, truncated stdout/stderr, HTTP status, DOM text/URL, UIA snapshot, `git status`/`git diff --stat`, SHA-256 checksums, or scaled screenshot for Tier 3).
   - **Stage 2 (Deterministic Checks):** Validates expected exit code, non-empty output, JSON/Pydantic schema, workspace path existence/bounds, and banned-model/safety invariants before calling any Critic LLM.
   - **Stage 3 (Independent Cross-Model ACR Critic):** Calls `LLMRouter.complete(..., profile=TaskProfile.CRITIC)` (strictly non-Gemini: Groq `qwen/qwen3.8-27b` → `openai/gpt-oss-120b` → OpenRouter `:free` → NVIDIA NIM → Cloudflare Workers AI) with evidence fenced inside per-run nonce-delimited `<untrusted_evidence nonce="...">` XML tags. Enforces strict JSON `CriticVerdict` (`verdict`, `confidence`, `discrepancies`, `retry_hint`). Malformed JSON or `RouterExhaustedError` **fails closed** (Gemini never self-grades; Stage 3 never soft-passes).
   - **Stage 4 (Bounded Repair & Hard 3-Attempt Circuit Breaker):** Caps total attempts at `SUSHI_MAX_VERIFICATION_ATTEMPTS` (`3`). Allows bounded repair retries (Attempts 1–2) using critic feedback for `SafetyTier.GREEN` and `SafetyTier.YELLOW` tasks **only**; `SafetyTier.RED` side-effecting tasks **never auto-retry** (halt immediately on Attempt 1 failure). On circuit-breaker trip: persists audit record to SQLite `verification_runs` (leaving Tier-3 Markdown `memory.write_approval=true` untouched), emits WebSocket/PWA `verification_failed`, and triggers `send_urgent_alert` (`ntfy` Priority 5) **when `critical=True` or `tier == SafetyTier.RED`**.
3. **Antigravity Bridge (`src/sushi/bridge/`):**
   - **CLI Subprocess Adapter:** Dispatches headless tasks via `agy -p <prompt> --output-format stream-json --sandbox` (`shell=False`, zero new PyPI runtime binary in `pyproject.toml`, zero idle RSS overhead) behind an async `AntigravityBackend` protocol. Never passes `--dangerously-skip-permissions`. Missing `agy` binary raises structured `BridgeUnavailableError`.
   - **RAM, Single-Flight & Process-Tree Guardrails:** Enforces an `asyncio.Lock` (single active `agy` child), pre-spawn RSS headroom check (`>= SUSHI_AGY_MIN_FREE_MB=150` free under `WATCHDOG_HARD_MB=500` via `process_tree_rss_mb()`), bounded `--print-timeout` (`SUSHI_AGY_TIMEOUT_S=120`), and recursive `kill_proc_tree()` cleanup in `try/finally` on timeout/cancellation.
   - **SafetyGate Tiers & Accidental-Data-Loss Prevention:**
     - `GREEN`: Read-only inspection / planning (`--mode plan --sandbox`) jailed to workspace root.
     - `YELLOW`: Reversible workspace code edits (`--mode accept-edits --sandbox`) on clean git paths outside protected directories.
     - `RED` (`120s` fail-closed approval): Shell execution (`--mode auto` / terminal), writes to protected paths (`.env*`, `.git/`, `skills/`, `config/`, `data/` — preserving `skills.write_approval=True` & `memory.write_approval=True`), writes outside workspace root, or edits when `git status --porcelain` shows dirty/untracked user files in target paths. Captures pre/post `git diff` evidence for Stage 1–3 verification.

### Non-Functional Requirements & Acceptance Gate
- **RSS & Latency:** Steady-state Sushi RSS remains `<= 384 MB` (`< 500 MB` hard cap; zero `torch`, zero idle bridge RAM); `FastPathRouter` p99 remains `< 50 ms` with verification enabled.
- **Test & Static Gates:** `uv run pytest` (`>= 85%` coverage across `src/sushi/verification/` and `src/sushi/bridge/`), `uv run ruff check .`, and `uv run mypy src` (`--strict`) pass offline with deterministic mocks and zero silent `except: pass`.
- **Adversarial & Circuit-Breaker Proof:** Circuit breaker trips deterministically on Attempt 3 (`GREEN`/`YELLOW`) and Attempt 1 (`RED`); Cross-Model Critic rejects fabricated success, malformed Critic JSON, prompt-injected evidence strings, and `RouterExhaustedError` fail-closed; Antigravity Bridge rejects protected-path / dirty-tree edits without `RED` approval and cleans up timed-out child trees.

### Explicit Phase 4 Exclusions (Out of Scope for Phase 3)
- `deploy/byo-linux/` `systemd` units & Tailscale/Cloudflare `SUSHI_MODE=split` deployment guide.
- Continuous 72-hour Windows 11 RAM/stability soak & chaos verification suite.
- Post-Core Polish Backlog: PWA Red-tier approval card UI redesign and live HP EliteBook mic double-clap AGC tuning.

---

## Phase 4 — Security Hardening Audit, BYO Linux Split Bundle, 72h Soak & Post-Core Polish (`COMPLETE`)

### Functional Requirements
1. **End-to-End Security Hardening (`docs/adr/008-phase4-security-soak-and-polish.md`):**
   - **Central Secret Scrubber (`redact_secrets()` + root `logging.Filter`):** Scrub configured runtime secrets (`len >= 8`), `ntfy` topic URL paths, Bearer/`key=`/`token=`/`secret=` parameters, and known provider token prefixes (`AIza`, `gsk_`, `sk-or-v1-`, `nvapi-`) across logs, HTTP/WS error responses, `RouterExhaustedError`, and `MemoryStore` SQLite inserts/audits.
   - **Canonical Windows Path-Jail & Child-Env Scrubbing:** Unify `PROTECTED_PATH_PREFIXES`, `..` normalization, UNC/`\??\`/`\\?\` device namespaces, NTFS ADS `:`, trailing dots/spaces, reserved Win32 devices, symlinks, NTFS junctions, and Windows `8.3` short-name handling across `body/safety.py`, `body/os_primitives.py` (`create_workspace_item` + `delete_workspace_item`), and `bridge/safety_guard.py`. Scrub `SUSHI_*` secrets and API keys from child environments in `os_primitives.py`, `browser_harness.py`, and `cua_mcp.py`, preserving `shell=False` everywhere.
   - **HTTP Headers, CSWSH & POST CSRF:** Add ASGI security headers (`X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, strict local-only `Content-Security-Policy` with zero `'unsafe-inline'`, `Cache-Control: no-store` on `/api/*`), require matching `Origin` on cookie-auth `/ws` upgrades (empty `Origin` allowed only for first-frame `{"type":"auth"}`), and validate `Origin`/`Referer` when present on state-changing `POST /api/*` routes.
2. **Minimal BYO Linux Split Bundle (`deploy/byo-linux/`):**
   - Provide 1 hardened `systemd` unit (`sushi.service` with `MemoryMax=500M`, `Restart=on-failure`) and 1 concise `README.md` documenting `SUSHI_MODE=split` over Tailscale Serve / Cloudflare Tunnel (zero Docker/Ansible).
3. **Dual-Mode 72-Hour Soak & Chaos Verification (`MemoryStore`, `scripts/soak_runner.py`):**
   - Add bounded periodic `PRAGMA wal_checkpoint(TRUNCATE)` in `MemoryStore` when `-wal` exceeds `4 MB`.
   - Provide deterministic accelerated soak tests (`pytest` / `scripts/verify_phase4.py`) plus out-of-process `scripts/soak_runner.py` (60s rotating JSONL telemetry, zero-quota local workload across `/api/health`, `/ws` churn, `< 50 ms` fast-path, WAL churn, isolated temp Red-card deny/expire, plus `--chaos-drill` `500 MB` watchdog kill-recovery + `ntfy` P5 + `PRAGMA integrity_check`).
4. **Post-Core Polish — PWA Red-Tier Approval Cards & UI Overhaul (`src/sushi/server/`):**
   - Auto-expire orphaned non-`tier3_markdown_write` `pending_approvals` rows on `create_app()` startup while preserving `tier3_markdown_write` reconnect replay.
   - Upgrade zero-build `index.html`/`styles.css`/`app.js`/`sw.js` (`sushi-pwa-shell-v3`) with `GET /api/approvals` boot/SSE hydration, sticky auto-focused `#approvals-tray`, live `120s` countdown, structured `details` preview, duplicate-click lock, visible `EXPIRED — FAIL-CLOSED` UI state, and mobile/desktop dark-mode layout polish.
   - Verify `Deny`, `Approve`, and `Expire` (short configurable test TTL) end-to-end via `/browser` (Playwright) on an isolated temp workspace.
5. **Post-Core Polish — HP EliteBook 840 G2 Mic & Double-Clap Calibration (`config.py`, `clap_vad.py`):**
   - Move `SUSHI_MIC_DEVICE` and `SUSHI_CLAP_*` thresholds into `SushiConfig`/`.env.example`, probe native `default_samplerate` cleanly with `resolved_device` before fallback rates (`np.interp`, zero `torch`), keep `VoiceWakeWorker` alive with bounded backoff re-probing on mic absence/disconnect, and output copy-pasteable `.env` threshold recommendations from `uv run sushi mic-test`.

### Explicit Phase 5 Deferrals (Out of Scope for Phase 4)
- `AgySdkBackend` benchmarking (`google-antigravity` Apache 2.0 SDK) and unattended `/schedule` batch loops remain deferred to **Phase 5 (Wave 5)**.

### Acceptance Gate (`scripts/verify_phase4.py`)
- Default offline gate passes with `NO_PROXY=127.0.0.1,localhost`, `trust_env=False`, `uv run pytest` (`>= 85%` coverage), `uv run ruff check .`, `uv run mypy src` (`--strict`), zero `torch`/`torchaudio`, `< 50 ms` fast-path p99, live RSS `<= 384 MB`, adversarial security suite, and accelerated soak thresholds (`RSS <= 384 MB` steady / `< 500 MB` peak, slope `<= 0.5 MB/hr` or `<= 2.0 MB` accelerated, `WAL <= 8 MB` post-checkpoint, tasks/handles delta `<= +2`, event-loop lag `< 250 ms`, `100%` watchdog chaos recovery).
- Optional `--live-soak <minutes>` and `--browser-e2e` flags execute live telemetry and Playwright Red-card E2E flows.

---

## Phase 5 — Headless Batch Pipeline, Hygiene Cadence, `AgySdkBackend` Gate & `v1.0.0` Polish (`SPEC LOCKED`)

### Functional Requirements
1. **Bounded Headless Batch Pipeline (`uv run sushi batch`, [ADR 009](docs/adr/009-headless-batch-pipeline-and-hygiene.md)):**
   - **Manifest & Target Schema (`prompts/batch_manifest.schema.json`):** Pure JSON manifest with `batch_id`, optional `base_ref`, `max_targets`, and `targets[]` where each target defines `{id, prompt_template, target_paths, verify_cmd, json_schema_path, mode}` (`mode` restricted to `"plan" | "accept-edits"`, never `"auto"`).
   - **Mandatory 1-Target Dry-Run Gate:** Running `uv run sushi batch --manifest <path>` runs Target 0 only inside an isolated worktree, prints redacted JSON summary + `stderr` + verification output + diff, and exits unless `--confirm-batch` is passed.
   - **Security, Timeout & Soft-Denial Guardrails:** Reuses `AgyCliBackend` (`SUSHI_AGY_AUTH_MODE=api_key` mandatory `GEMINI_API_KEY`, `shell=False`, `scrub_child_env()`, `--sandbox`, pinned `--model`, `--print-timeout 15m` / `SUSHI_BATCH_TIMEOUT_S=900`, `--output-format json|stream-json --json-schema`, never `--dangerously-skip-permissions`), 64 KiB `StreamReader` + 4 MiB OOM cap, concurrent `stderr` soft-denial detection (`BATCH_SOFT_DENIAL` even on exit `0`), allowlisted `verify_cmd` prefixes (`uv run pytest|ruff|mypy`, `uv run python scripts/verify_*`, `npx vitest run`, `shell=False`), protected-path & manifest self-edit block, and fail-closed rejection of `RED`-tier targets.
   - **Worktree Isolation & Strike-3 Escalation:** Isolates each target in `.sushi/worktrees/<batch-id>/<target-slug>`; passing targets land sequentially onto `batch/<batch-id>` (never `main`) and remove the temp worktree. Failures retry up to 3 attempts via `--conversation <id>`; Strike 3 (`BATCH_MAX_RETRIES_EXCEEDED`) removes the worktree (`git worktree remove --force`), logs a redacted JSONL record (`{batch_id, target_id, conversation_id, attempt, exit_code, error_code, soft_denials, stderr_tail, discrepancies, timestamp}`) to `.sushi/batch_logs/<batch-id>/failures.jsonl`, and advances (halting early on 3 consecutive infra/auth failures).
2. **Daily `/schedule` Hygiene, Weekly `/retro` & Budget Enforcement:**
   - Tool-agnostic single-sentence templates in `prompts/hygiene/*.md` & `prompts/batch/*.md` target `hygiene/<date>-<task>` PR-only branches (never `main`, never removing non-`.sushi/worktrees/` directories).
   - `scripts/audit_harness_budget.py` enforces `<60`-line `AGENTS.md` + `CLAUDE.md` parity, `<20,000`-token customization budget, stale `.sushi/worktrees/` checks, and `lessons.md` `<= 200` lines / `<= 25 KB` (with older resolved entries archived to `docs/lessons_archive.md`).
3. **Optional `AgySdkBackend` (`google-antigravity>=0.1.24`) Benchmark Gate:**
   - Declared strictly under `[project.optional-dependencies] agy-sdk`; selected via `SUSHI_AGY_BACKEND=cli|sdk` (default `cli`; `sdk` raises `BridgeUnavailableError` if uninstalled).
   - Enforces `SUSHI_AGY_AUTH_MODE=api_key`, `save_dir`, and Sushi's `validate_workspace_paths()` + `SafetyGate` inside `@hooks.pre_tool_call_decide`.
   - `scripts/benchmark_agy_sdk.py` enforces `<= 384 MB` live RSS (`500 MB` watchdog cap) and justified idle delta vs `AgyCliBackend` (`0 MB` idle); failure raises `SDK_RSS_GATE_FAILED` and locks `AgyCliBackend` as default.
4. **`v1.0.0` Open-Source Polish & `AgentShield` Audit (`scripts/agentshield_audit.py`):**
   - Pure stdlib audit verifying zero leaked secrets in tracked files, `shell=False` AST compliance, hook/permission/budget parity, MIT `LICENSE`, `README.md` v1.0.0 alignment, and `pyproject.toml` `version = "1.0.0"` on Gate 6 closure.

### Explicit Non-Goals (Deferred Post-v1.0)
- `agy remote-control` mobile steering wrapper, live Amazon Ergo 3-way eval script, extra `SUSHI_MODE=split` cross-host body bridge beyond `deploy/byo-linux/`, and a separate `ClaudeCliBackend` adapter.

### Acceptance Gate (`scripts/verify_phase5.py`)
- Preserves all core invariants (`<= 384 MB` live RSS / `500 MB` hard cap, `< 50 ms` fast-path p99, zero `torch`/`torchaudio`, `shell=False`, fail-closed `SafetyGate`, `₹0` local default).
- Passes `NO_PROXY=127.0.0.1,localhost uv run pytest` (`>= 85%` coverage), `uv run ruff check .`, `uv run mypy src` (`--strict`), `uv run python scripts/audit_harness_budget.py`, `uv run python scripts/agentshield_audit.py`, and offline `AgySdkBackend` unit/gate checks (plus optional `--live-sdk-bench`).

---

## Phase 6 — Universal GUI, Tier 3 Cloud Vision, Verification Loop v2 & Night Watch (`SPEC LOCKED`)

### Functional Requirements
1. **`VisionGroundingEngine` (`src/sushi/body/vision_grounding.py`, [ADR 010](docs/adr/010-universal-gui-vision-verification-v2-and-night-watch.md)):**
   - **Capture & DPI Grounding:** Captures target HWND via `PrintWindow(..., PW_RENDERFULLCONTENT=2)` or multi-monitor regions via lazy-imported `mss`, enables `SetProcessDpiAwarenessContext(-4)` (Per-Monitor v2), resizes via lazy-imported `Pillow` (`<= 1280px` max edge, `<= 512 KB`), and maps Vision `[0..1000]` box coordinates to physical desktop coordinates across 100%/125%/150% DPI scaling and monitor offsets.
   - **Privacy Gate, Step Cap & Verify-After-Click:** Defaults to target-HWND crop; blocks Vision upload (`VISION_PRIVACY_BLOCKED`) when target/foreground window titles match sensitive credential/secret apps (`1Password`, `Bitwarden`, `KeePass`, `Credential Manager`, `Windows Security`, `.env`, `Registry Editor`, password prompts); enforces `SUSHI_VISION_MAX_STEPS=5` per task; executes click and captures `after.png` to verify UI delta.
2. **`WindowsMcpAdapter`, Cua Cursor Probe, `ConsentOverlay` & `UserControlMonitor` (`src/sushi/body/`):**
   - **Windows-MCP Secondary UIA Actuator (`cua_mcp.py`):** Launches `windows-mcp serve --transport stdio --exclude-tools PowerShell,Registry` lazily (`shell=False`, `scrub_child_env()`, `0 MB` idle, `60s` idle reap).
   - **Cua Synthetic Cursor Probe (`cua_mcp.py`):** On `cua-driver` spawn, verifies synthetic cursor movement via `GetCursorPos` delta (`trycua/cua#8031` guard); if silent no-op is detected, marks Cua degraded and falls back to Win32 `SendInput` (`os_primitives.py`).
   - **Amber `ConsentOverlay` (`consent_overlay.py`):** Pure `ctypes` Win32 layered click-through amber screen-edge border + countdown (`< 1 MB` RAM, zero Tkinter/Electron), destroyed immediately on finish, abort, or takeover.
   - **Non-Admin `UserControlMonitor` (`user_control.py`):** Active-only `40 ms` polling of `GetLastInputInfo()`, `GetCursorPos()`, and `GetAsyncKeyState(VK_ESCAPE)` during Tier 2/3 execution (`0%` idle CPU, zero global hooks, zero Admin rights). Any `Esc` press or physical cursor divergence (`> 15 px`) immediately halts GUI actuation, destroys the overlay, transitions to `USER_CONTROL`, logs to SQLite `audit_log`, and notifies the PWA.
3. **`VerificationPipeline` v2 (`src/sushi/verification/`, `src/sushi/core/router.py`, `src/sushi/server/`):**
   - **Non-Code Evidence Collectors (`collectors.py`):** Lazy-imported `openpyxl` (`data_only=True` + formula scan rejecting `#REF!`, `#VALUE!`, `#NAME?`, `#DIV/0!`, `#N/A`), lazy-imported `pypdf` non-empty text check, `httpx` HTTP `200` receipt check, and `pathlib`/`sha256` directory diff.
   - **Untrusted Data Envelope (`evidence.py`):** Wraps all scraped DOM, PDF, spreadsheet, clipboard, and screen-OCR text inside per-run nonce-delimited `<untrusted_evidence nonce="...">` fences.
   - **Stage 3 Visual VLM Critic (`critic.py`, `router.py`):** Extends `LLMRouter` (`ChatMessage.images` -> Gemini `inlineData` / OpenRouter `image_url`) to send `before.png` + `after.png` to an independent cross-provider VLM (`generator_provider != critic_provider` always). Emits strict JSON `VisualCriticVerdict` (`PASS | PATCH | ESCALATE`, `confidence`, `unmet_criteria`, `weakest_assumptions`, `retry_hint`). Outages (`RouterExhaustedError`) or same-provider conflicts fail closed (`CRITIC_UNAVAILABLE`).
   - **Stage 4 Attempt-3 Tier-Shift & Interactive PWA Escalation Card:** Attempts 1–2 retry in-tier for `GREEN`/`YELLOW`; Attempt 3 automatically shifts up one Execution Pyramid tier (Tier 1 → Tier 2 → Tier 3). `RED` tasks halt on Attempt 1 failure. On failure, `ESCALATE`, `CRITIC_UNAVAILABLE`, or `USER_CONTROL`, emits `verification_escalated` and opens a `120s` fail-closed `EscalationWaiter` driving PWA `[Retry with Hint]` / `[Take Over]` / `[Abort]` buttons (WS `escalation_response` + `POST /api/verifications/{ticket_id}/respond`).
4. **`NightWatchController` & `ProactiveMonitor` (`src/sushi/body/{night_watch,proactive_monitor}.py`):**
   - **`NightWatchController`:** Opt-in (`OFF` by default; `sushi night-watch` CLI / `SafetyTier.YELLOW` toggle). Calls `SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)` (CPU awake, display off allowed), keeps `SafetyGate` `RED` approvals fail-closed at `120s` TTL + `ntfy` P5, and resets `ES_CONTINUOUS` + calls `LockWorkStation()` (`shell=False`) in `try/finally`.
   - **`ProactiveMonitor`:** Opt-in clipboard traceback watcher (`SUSHI_CLIPBOARD_WATCH_ENABLED=false` default) polling `GetClipboardSequenceNumber()` every `2s`, skipping Windows clipboard privacy/exclusion formats (`ExcludeClipboardContentFromMonitorProcessing` / `CanIncludeInClipboardHistory`), bounding to `8 KB`, and calling `redact_secrets()` before matching tracebacks; plus `shutil.disk_usage()` check every `60s` inside `WatchdogSupervisor` alerting below `SUSHI_DISK_LOW_MB=1024`.

### Non-Functional Requirements & Acceptance Gate (`scripts/verify_phase6.py`)
- **Memory & Latency:** Core dependencies (`mss`, `pillow`, `openpyxl`, `pypdf`) lazy-imported with `0.00 MB` idle RSS delta on `sushi start`; live RSS `<= 384 MB` (`500 MB` hard cap); `< 50 ms` fast-path p99 preserved; zero `torch`/OmniParser/Electron/Docker; strictly `shell=False` and `₹0` default.
- **Red-Capable Acceptance Criteria:**
  - `VisionGroundingEngine` maps `[0..1000]` boxes accurately across `125%`/`150%` DPI & negative/offset secondary monitors, blocks sensitive window titles, and enforces `max_vision_steps`.
  - `CuaMcpBridge` launches `windows-mcp` with `--exclude-tools PowerShell,Registry`, detects synthetic cursor no-op (`cua#8031`) -> Win32 `SendInput` fallback, tears down `ConsentOverlay` in `< 1 MB` RAM, and triggers `USER_CONTROL` on physical mouse/Esc interrupt.
  - Verification v2 catches `#REF!`/`#DIV/0!` XLSX errors and empty PDFs, rejects untrusted injection payloads in `<untrusted_evidence nonce="...">`, enforces strict cross-provider `VisualCriticVerdict` (`PASS`/`PATCH`/`ESCALATE`), triggers Attempt-3 tier-shift, and executes PWA `[Retry with Hint]` / `[Take Over]` / `[Abort]` + `120s` fail-closed expiry cleanly with zero leaked tasks.
  - `NightWatchController` always resets `SetThreadExecutionState` and locks the workstation on normal exit and simulated exceptions; `ProactiveMonitor` skips excluded/password clipboard formats, redacts secrets before traceback inspection, and alerts on disk `< SUSHI_DISK_LOW_MB`.
  - `NO_PROXY=127.0.0.1,localhost uv run pytest` (`>= 85%` coverage), `uv run ruff check .`, `uv run mypy src` (`--strict`), `audit_harness_budget.py`, and `agentshield_audit.py` all pass.

---

## Phase 7 — Daily Jarvis Brain: MCP Hub, Personal Cron, ₹0 Urgent Calls, Self-Learning & Privacy Guard (`SPEC LOCKED`)

### Functional Requirements
1. **General MCP Hub, `sushi-os-mcp` & Personal Connectors (`src/sushi/mcp/`, `src/sushi/connectors/`, [ADR 011](docs/adr/011-mcp-hub-personal-cron-urgent-calls-self-learning-and-privacy.md)):**
   - **`McpHub` (`hub.py`, `registry.py`):** Manages stdio and HTTP MCP servers lazily (`0.00 MB` idle RSS, `60s` idle reap via `SUSHI_BRIDGE_IDLE_TTL_S`, `shell=False`, `scrub_child_env()`, `kill_proc_tree()`). Exposes keyword/BM25 `discover_mcp_tools(query, top_k=5)` + schema token cap so only top-K schemas enter prompt context (preventing eager schema token bloat), defaults external tools to read-only `SafetyTier.GREEN` unless gated by `SafetyGate`, and wraps all external MCP outputs in `<untrusted_evidence nonce="...">`.
   - **`sushi-os-mcp` (`os_mcp_server.py`):** Thin `FastMCP` stdio wrapper (`uv run sushi mcp-os`) delegating 100% to `os_primitives.py` + `SafetyGate` with zero duplicated logic and `0 MB` idle RAM.
   - **Personal App Connectors (`src/sushi/connectors/`):**
     - **Gmail & Google Calendar (`gmail.py`, `calendar.py`, `google_oauth.py`):** Lightweight `httpx` REST adapters + Google OAuth2 PKCE storing refresh tokens in Windows Credential Manager (DPAPI) via `keyring`. Gmail replies are strictly **draft-only** (`SafetyTier.YELLOW`); sending external emails or permanently deleting emails requires `SafetyTier.RED` (`120s` fail-closed approval).
     - **GitHub (`github_cli.py`):** `gh` CLI wrapper (`shell=False`, `scrub_child_env()`) defaulting to read-only queries and PR/issue drafts.
     - **Canva (`canva.py`):** Lazy HTTP/OAuth MCP adapter disabled (`0 MB` RAM) when unconfigured.

2. **Native ₹0 Personal Agentic Cron & Local Trigger Engine (`src/sushi/scheduler/`):**
   - **`PersonalCronEngine` (`personal_cron.py`, `morning_brief.py`):** SQLite-backed `cron_jobs` table inside `sushi.db` (strictly separate from Phase 5 `prompts/hygiene/` dev PR branches). Supports `8:30 AM` Daily Morning Brief, custom natural-language schedules, and weekly/monthly **TELOS Drift Audit** against `SOUL.md`/`USER.md`. Sleep/reboot policy skips missed runs by default except `catch_up_missed=True` jobs (e.g., Morning Brief), which fire once on wake within a `4h` window.
   - **`LocalTriggerEngine` (`local_triggers.py`):** Pure-Python `asyncio` poller (`1–5 min` Gmail/Calendar interval when OAuth configured; `0 MB` when unconfigured) executing deterministic spam quarantine, newsletter whitelisting, draft-only reply generation, and an optional **7-minute reply buffer** queued in SQLite `trigger_rules`/`trigger_queue`.
   - **Local `npx n8n` Webhook Bridge (`server/app.py`):** Exposes `POST /api/webhooks/local-trigger` (loopback + constant-time `SUSHI_LOCAL_TRIGGER_SECRET` HMAC/header validation) for optional local `npx n8n` workflows (zero Docker Desktop, zero paid Cloud n8n).

3. **3-Tier Urgent Phone Calling Cascade (`+91` TRAI/Twilio Compliant, `src/sushi/channels/urgent_alerts.py`):**
   - **Tier 1A + Tier 1B Parallel Dispatch:** Fires `ntfy` Priority 5 (Tier 1A) and ₹0 **CallMeBot Telegram Voice Call** (`CALLMEBOT_TELEGRAM_USER`, 256-char URL-encoded TTS, secret-redacted URLs/logs, Tier 1B) simultaneously.
   - **Opt-In Tier 2 Twilio Voice + 60s Escalation:** Disabled when `TWILIO_*` is unset. If unacknowledged after `60s` (`asyncio` timer) AND configured, dispatches Twilio Programmable Voice (`<Say>` + `<Gather numDigits="1">` TwiML). Enforces `+1` US caller ID (fails closed on `+91` `TWILIO_FROM_NUMBER` per Twilio India block), `X-Twilio-Signature` HMAC-SHA1 verification on callback endpoints, and `3/hr` + `10/day` rate limits persisted in `urgent_call_log`.

4. **Approval-Gated Self-Learning (`SKILL.md`) & 3-Layer Progressive Memory (`src/sushi/learning/`, `src/sushi/core/memory.py`):**
   - **`SkillDistiller` (`distiller.py`):** Triggers strictly after Stage 3 Verification `PASS` on multi-step (`>= 2` tool calls) or repeated (`>= 2` runs) tasks. Drafts `agentskills.io` `SKILL.md` (`< 1,024`-char description + `"Don't use for..."` negative triggers), runs a **static security scanner** (blocking shell/subprocess payloads, unexpected network exfiltration, credential reads, prompt injection), stores drafts in `skill_drafts`, and requires `SafetyTier.RED` approval (`SUSHI_SKILLS_WRITE_APPROVAL=true`) before writing to `skills/` and recording in Git.
   - **3-Layer Progressive Memory (`MemoryStore`):** Adds `search(query, limit)` → `timeline(anchor_id, before, after)` → `get_observations(ids)` over SQLite `memory_observations` + FTS5; enforces `MEMORY.md <= 2,200` chars and `USER.md <= 1,375` chars preserving byte-identical `build_static_prefix()` prompt caching, gated by `SUSHI_MEMORY_WRITE_APPROVAL=true`.

5. **Privacy/PII Router Guard, Opt-In Enterprise Tiers & Curated Runtime Skills:**
   - **`PrivacyRouterGuard` (`src/sushi/core/privacy_guard.py`, `router.py`):** Pre-dispatch deterministic regex + Shannon-entropy + `[private]` tag classifier blocking secrets, bank/card/PAN/Aadhaar/financial PII, and `[private]` prompts from Google AI Studio free keys. Routes sensitive turns to opt-in **Azure AI Foundry** (`AZURE_FOUNDRY_*`) or explicitly opted-in **Cloudflare Workers AI** (`SUSHI_PRIVACY_ALLOW_CF=true`); otherwise **fails closed** (`PrivacyBlockedError`) and offers a redacted-retry card in the PWA.
   - **Runtime Skill Pack (`skills/runtime/`):** Ships `outskill-analyst`, `outskill-acr`, `fabric-extract-wisdom`, `fabric-analyze-claims`, `fabric-secure-by-design`, `fabric-rate-content`, and `fabric-youtube-transcript` as zero-RAM `SKILL.md` modules.

### Non-Functional Requirements & Acceptance Gate (`scripts/verify_phase7.py`)
- **Memory & Latency:** Total live RSS `<= 384 MB` (`500 MB` hard watchdog cap); `0.00 MB` idle delta when external MCP/OAuth/Twilio/Azure are unconfigured; `< 50 ms` fast-path p99 preserved; zero `torch`/`torchaudio`; zero Docker Desktop; `₹0` default; strictly `shell=False`.
- **Red-Capable Acceptance Criteria:**
  - `McpHub` rejects eager server loading, returns only top-K tools from `discover_mcp_tools()`, reaps idle processes within `60s`, wraps external payloads in `<untrusted_evidence nonce="...">`, and forces Gmail sends/deletes through `SafetyTier.RED`.
  - `PersonalCronEngine` fires `catch_up_missed=True` jobs once within `4h` after simulated sleep/wake, skips standard missed jobs, stages the 7-min reply buffer, and rejects unauthenticated `POST /api/webhooks/local-trigger` calls (`401`/`403`).
  - `UrgentCallCascade` fires `ntfy` + CallMeBot (never leaking secrets in URLs/logs), escalates to Twilio after `60s` only if unacknowledged, rejects `+91` `TWILIO_FROM_NUMBER` fail-closed, validates `X-Twilio-Signature`, and enforces `3/hr` + `10/day` call caps.
  - `SkillDistiller` ignores single-step trivial tasks, catches unsafe patterns in static scan, requires `SafetyTier.RED` approval (`skills.write_approval=true`), and `MemoryStore` enforces `search` → `timeline` → `get_observations` + `2,200`/`1,375` char caps.
  - `PrivacyRouterGuard` blocks `[private]`/PAN/Aadhaar/API-key prompts from reaching `gemini` free keys (routing to Azure Foundry when configured or failing closed with `PrivacyBlockedError` when unconfigured).
  - `NO_PROXY=127.0.0.1,localhost uv run pytest` (`>= 85%` coverage), `uv run ruff check .`, `uv run mypy src` (`--strict`), `audit_harness_budget.py`, and `agentshield_audit.py` all pass.

---

## Phase 8 — Native Desktop Presence, Realtime Voice & Chrome/Edge MV3 Side-Panel (`FINALIZED`)

### Functional Requirements
1. **Native Windows Session 1 System Tray & Floating Status Pill (`src/sushi/presence/`, [ADR 012](docs/adr/012-native-desktop-presence-realtime-voice-and-sidepanel.md)):**
   - **Pure Win32 `ctypes` Presence (`TrayController`, `PresencePill`):** Runs on a dedicated `GetMessageW` UI thread inside `sushi start` (`SUSHI_TRAY_ENABLED=true`, headless no-op on CI/non-Win32) at `<= 25 MB` incremental RSS (`~5–12 MB` target), zero Electron/WebView2/`Tkinter`/`pystray`. Replaces `_EphemeralTkCapturePill` in `wispr_bridge.py` with the Pill's native Win32 `EDIT` expansion.
   - **DPI, Explorer Recovery & Clean Shutdown:** Calls `SetProcessDpiAwarenessContext(-4)` (Per-Monitor v2) at startup, handles `WM_DPICHANGED` with `Pillow>=13.0.0` `UpdateLayeredWindow` BGRA rendering, re-adds the tray icon on `RegisterWindowMessageW("TaskbarCreated")`, and calls `Shell_NotifyIconW(NIM_DELETE, ...)` across `WM_CLOSE`, `WM_DESTROY`, `WM_ENDSESSION`, `atexit`, and server shutdown `finally`.
   - **Statuses, Focus Discipline & Actions:** Displays `Idle`, `Listening`, `Thinking`, `Speaking`, `Approval Needed`, and `Offline/Error` using `WS_EX_NOACTIVATE | WS_EX_TOPMOST | WS_EX_TOOLWINDOW` (zero idle/voice focus theft); transfers focus via `AttachThreadInput` → `SetForegroundWindow` → `SetFocus` strictly on `wispr` dictation or explicit `Type / Ask` / `SUSHI_PILL_HOTKEY` (`ctrl+alt+s`). Exposes quick actions (`Open PWA`, `Toggle Wake`, `Toggle Live Voice`, `Screen Share (1 FPS)`, `Mute TTS`, `Show 6-Digit Pairing Code`, `Pause/Exit`), native Windows 11 Session 1 `SafetyTier.RED` Topmost Modal (`Approve`/`Deny`, `120s` TTL), and `< 50 ms` `FastPathRouter` routing for Pill text input.

2. **Unified `AudioBus`, `"Hey Sushi"` ONNX Wake Word & Win11 25H2 ORT Guard (`src/sushi/voice/`):**
   - **Single-Mic `AudioBus`:** `VoiceWakeWorker` owns the sole calibrated `sounddevice` input stream (`PASSIVE_WAKE` → `ACTIVE_STT` | `GEMINI_LIVE`). Runs `DoubleClapDetector` + RMS energy check + standalone `SileroVadGate` (`512`-sample `32 ms`, `1` ORT thread) **upstream** of `WakeWordEngine` (`1.5s` pre-roll buffer flushed only on speech onset, keeping silence wake CPU `~0%`) and pauses wake triggers during `GEMINI_LIVE`.
   - **Zero-`sklearn` 3-Stage ONNX Wake Runner (`wakeword.py`):** Runs `melspectrogram.onnx` → `embedding_model.onnx` → `hey_sushi.onnx` (`1280`-sample `80 ms` frames) directly on `onnxruntime>=1.32.0` (zero `tflite-runtime`, zero `scikit-learn`, zero `torch`). Degrades gracefully to double-clap-only when `data/models/hey_sushi.onnx` is absent; `scripts/download_voice_models.py` provisions SHA-256-verified base ONNX models.
   - **Win11 25H2 DLL Preflight:** Registers `<venv>\Scripts` and `onnxruntime\capi` via `os.add_dll_directory()` before importing `onnxruntime` and verifies `onnxruntime.dll` is not shadowed by `C:\Windows\System32\onnxruntime.dll`, surfacing a visible Tray/Pill alert if misconfigured.

3. **Mutually Exclusive Offline STT & TTS Subprocesses (`IdleModelReaper`, `src/sushi/voice/`):**
   - **`OfflineSttEngine` (`stt_worker.py`):** Lazy stdin/stdout child subprocess (`shell=False`, `scrub_child_env()`) running `faster-whisper>=1.2.1` + `ctranslate2>=4.9.1` (`tiny.en`, `compute_type="int8"`, `cpu_threads=2`, `num_workers=1`, zero `torch`), integrated into the STT chain `wispr` → `groq` (`whisper-large-v3`) → `local_whisper`.
   - **`LocalTtsEngine` (`tts_worker.py`):** Lazy stdin/stdout child subprocess running `piper-tts>=1.8.0` (`en_US-lessac-low` `16 kHz` default via `SUSHI_PIPER_VOICE`) or optional `[kokoro]` (`kokoro-onnx>=0.6.1` via `SUSHI_TTS_BACKEND=piper|kokoro`), streaming PCM into `miniaudio.PlaybackDevice` (`< 30 ms` `BargeInEvent` ring-buffer flush + worker synthesis abort).
   - **Mutual Exclusion & Idle Reclamation:** `IdleModelReaper` kills idle speech workers after `SUSHI_SPEECH_IDLE_TTL_S` (`60–90s`), immediately terminates `OfflineSttEngine` before launching `LocalTtsEngine` (and vice versa), guarantees `0 MB` speech worker RSS during `GEMINI_LIVE` or idle, and hooks into `WatchdogSupervisor._run_soft_reap()`.

4. **Gemini `3.8-live` Realtime Voice (`src/sushi/voice/live_session.py`):**
   - **Stateful WSS (`google-genai>=3.7.0`, `websockets>=17.4`):** Targets `SUSHI_LIVE_MODEL=gemini-3.8-live` (`16 kHz` PCM in / `24 kHz` PCM out, `response_modalities=["AUDIO"]`, `output_audio_transcription={}`), enables `SlidingWindow(trigger_tokens=8000)` + `session_resumption` with rolling summary re-seeding on `GoAway` / `1011` / `1007`, and falls back automatically to local STT+TTS on quota/429/network error.
   - **Anti-Echo VAD & `SafetyGate` Tool Dispatch:** Defaults to `SUSHI_LIVE_DUPLEX=false` (local `SileroVadGate` manual `activity_start`/`activity_end` + mic upload suppression during playback; `true` enables vocal barge-in for headphones). Dispatches every Live `function_call` through `DesktopToolDispatcher` + `SafetyGate` (`WHEN_IDLE` Green/Yellow, native Windows Red modal with `120s` fail-closed TTL for Red).
   - **Opt-In `<= 1 FPS` Screen Share & `PrivacyRouterGuard`:** Video frame streaming (`mss` + `Pillow>=13.0.0` `<= 1280px` JPEG, perceptual/byte-hash dedup, `<= 1 FPS`) starts **OFF every session**, enforces `vision_grounding._SENSITIVE_WINDOW_RE` auto-pause, and refuses Live streaming when `[private]` mode is active or `PrivacyRouterGuard` flags PII.

5. **Chrome / Edge MV3 Side-Panel & Anti-ThisBash Boundary (`extensions/sushi-sidepanel/`, `src/sushi/server/`):**
   - **Hardened MV3 Extension:** Zero-build extension using strictly `["sidePanel", "activeTab", "scripting", "storage"]`, `host_permissions: ["http://127.0.0.1:8090/*"]`, pinned `"key"` + `SUSHI_EXTENSION_ID`, global `default_path` (Edge #142 safe), `chrome.storage.local` secret via 6-digit Tray pairing (`POST /api/presence/pair/claim`, zero cookies), and `Authorization: Bearer` + WS first-frame `auth`.
   - **Server Loopback Hardening:** FastAPI `127.0.0.1:8090` rejects non-`127.0.0.1:8090` `Host` headers (anti-DNS-rebinding), pins `chrome-extension://<SUSHI_EXTENSION_ID>` `Origin`, and enforces `403` on any `SafetyTier.RED` `"approve"` arriving from `chrome-extension://` (Anti-ThisBash Split Plane).
   - **3-Tier UX & Untrusted DOM Isolation:** **Green** explicit `[Read Active Tab]` gesture (`ISOLATED` world scrubber stripping passwords/`cc-*/otp`/comments/scripts/hidden/`<=1px` nodes, `16 KB` cap, wrapped in `<untrusted_dom nonce="...">`); **Amber** `4s` countdown + Cancel (`event.isTrusted === true`, auto-abort on URL/origin change); **Red** inline card with `[Deny]` + `"Awaiting Native Windows Approval"` plus inline Phase 6 `[Retry with Hint]`/`[Take Over]`/`[Abort]` cards, rendered exclusively via `textContent` / safe DOM nodes.

### Non-Functional Requirements & Acceptance Gate (`scripts/verify_phase8.py`)
- **Memory & Latency:** Total integrated RSS `<= 384 MB` (`500 MB` Watchdog hard cap) across Idle (`~106–135 MB`), Gemini Live (`~123–167 MB`), Offline STT peak (`<= 384 MB`), and Offline TTS peak (`<= 384 MB`); Tray + Pill incremental RSS `<= 25 MB`; zero `torch`/`torchaudio`; `< 50 ms` fast-path p99 preserved; strictly `shell=False` and `₹0` default.
- **Red-Capable Acceptance Criteria:**
  - `PresencePill` & `TrayController` pass DPI/no-focus/clean-`NIM_DELETE` lifecycle checks (`<= 25 MB` delta) and route Pill commands through `FastPathRouter` in `< 50 ms`.
  - `AudioBus` runs `SileroVadGate` upstream of `WakeWordEngine` (`~0%` idle calls when silent), degrades cleanly to double-clap without `hey_sushi.onnx`, and triggers `< 30 ms` `BargeInEvent` audio flush.
  - `IdleModelReaper` enforces strict STT ↔ TTS mutual exclusion (`pid_stt` terminated before `pid_tts` spawns), reaps idle workers on TTL, and returns process-tree RSS to idle baseline.
  - `LiveVoiceSession` handles PCM 16 kHz/24 kHz streaming, `SlidingWindow` + `session_resumption` + `1007` summary re-seed, anti-echo VAD suppression, `SafetyGate` Red modal blocking, `VISION_PRIVACY_BLOCKED` screen-share pause, and automatic local STT+TTS fallback on 429/disconnect.
  - MV3 Side-Panel & `app.py` reject spoofed `Host`/`Origin` (`403`), reject cookie-less/unauthenticated requests (`401`), reject Red `"approve"` from `chrome-extension://` (`403`), strip hidden/password DOM fields (`<= 16 KB`) into `<untrusted_dom nonce="...">`, and pass `NO_PROXY=127.0.0.1,localhost uv run pytest` (`>= 85%` coverage), `uv run ruff check .`, `uv run mypy src` (`--strict`), `audit_harness_budget.py`, and `agentshield_audit.py`.

---

## Phase 9 — Cross-App Orchestra, Multi-Bot Roster, Agent Inbox, Opt-In Add-Ons & AST10 `v1.0.0` Release (`SPEC LOCKED`)

### Functional Requirements
1. **Cross-App Orchestra (`src/sushi/orchestra/`, [ADR 012 Phase 9](docs/adr/012-cross-app-orchestra-roster-addons-and-v1-release.md)):**
   - **End-to-End Pipeline:** Executes `RESEARCH` → `AWAITING_GRILL` → `SCAFFOLD` → `BUILD` → `VISUAL_QA` → `COMPLETED` (or `CIRCUIT_OPEN` / `FAILED`), persisting stage cursors, bounded text summaries, grill Q&A, scaffold manifest, and screenshot file paths in SQLite (`orchestra_runs`, `orchestra_steps`; zero raw PNG BLOBs in `sushi.db`).
   - **Deep Research & Visual QA Backends:** `ResearchBackendProtocol` attempts `gemini-api` CLI (`shell=False`, `scrub_child_env()`) when present, falls back in-process to `google-genai` Interactions API (`deep-research-preview-04-2026`, `0 MB` idle), and falls back to opt-in attach-only `BrowserHarness` CDP. `VisualQaProtocol` evaluates `before.png` vs `after.png` while enforcing cross-provider independence (`generator_provider != critic_provider`).
   - **7-File Scaffolding & Guardrails:** Generates path-jailed 7-file workspace docs (`SafetyTier.YELLOW` for new files; `SafetyTier.RED` `120s` fail-closed for overwrites), passes scaffold paths cleanly into `AntigravityBridge` / `AgyCliBackend` (`--mode plan` → `--mode accept-edits`), and obeys single-flight locking, `SUSHI_AGY_MIN_FREE_MB=150` RSS headroom preflight, and the 3-attempt circuit breaker (`1` attempt halt for `RED`).

2. **Minimal-Harness Multi-Bot Teammate Roster (`src/sushi/roster/`):**
   - **Single-Harness Anti-Sprawl:** Executes 5 immutable specialist profiles (`researcher`, `architect`, `coder`, `reviewer`, `ops`) in-process via `RosterRunner` (`0 MB` extra resident processes, flat non-recursive bound `max_steps <= 10`).
   - **Isolation & Locking:** Enforces per-profile tool allowlists, `model_tier` routing (`FAST` | `REASONING` | `CRITIC`), `max_tokens` caps, canonical directory write locks (`coder`/`ops` only; `read_only=True` on `researcher`/`architect`/`reviewer`), and strict clean-context isolation for `reviewer` (zero `coder`/`architect` history, non-generator `TaskProfile.CRITIC`, read-only verification collectors only).

3. **Dedicated Agent Inbox (`src/sushi/inbox/`):**
   - **₹0 Transports (`InboxTransportProtocol`):** Supports Gmail REST API OAuth2 (`account="agent_inbox"` in Windows Credential Manager DPAPI `keyring`) and stdlib `imaplib.IMAP4_SSL` + `smtplib.SMTP_SSL` with DPAPI App Password (marking `\Seen` strictly post-commit), plus strictly opt-in Mailgun HMAC-SHA256 webhook/send (`0 MB` idle when unconfigured).
   - **Trust Boundary:** Wraps all inbound email headers/bodies in `<untrusted_email nonce="...">`, screens content through `PrivacyRouterGuard.scan()` pre-LLM, separates `SUSHI_INBOX_ALLOWED_SENDERS` (trusted drafts) from unknown senders (read-only triage only), defaults to draft-only `SafetyTier.YELLOW`, enforces `SafetyTier.RED` `120s` fail-closed `SafetyGate` on sends/deletes, and caps metadata in `inbox_triage` (`max 200` rows, sharing `trigger_dedup`).

4. **Config-Gated ₹0 Opt-In Add-Ons (`src/sushi/addons/`, `0.00 MB` Idle RSS):**
   - **`SUSHI_MODE=split` (`split_rpc.py`):** Authenticates Cloud Linux Brain (`systemd`, `SUSHI_SPLIT_SQLITE_RETENTION_DAYS=30` episodic prune) ↔ Local Windows Body RPC (`POST /api/split/rpc`) via Tailscale peer IP (`100.64.0.0/10`, `fd7a:115c:a1e0::/48`, or loopback behind `tailscale serve`) + `SUSHI_SPLIT_SECRET` HMAC-SHA256 (`±60s` replay window), restricted to allowlisted `SplitRpcMethod` actions gated by Windows `SafetyGate`. Supports offline fallback (`split_outbox` `max 50` non-Red items when Body sleeps; automatic `local` mode fallback when Brain is unreachable).
   - **Separate-Identity WhatsApp (`whatsapp.py`):** Disabled by default (`SUSHI_WHATSAPP_ENABLED=false`). Unifies Route 1 (`WhatsApp Agent Platform` `$0` outbound long-polling) and Route 2 (`Official Meta Cloud API`, `< 1,000` free service msgs/mo, raw-byte `X-Hub-Signature-256` `hmac.compare_digest` before JSON parse, `WHATSAPP_ALLOWED_NUMBERS`, `wamid` dedup, and `request_id`-bound `[Approve]`/`[Deny]` buttons); zero Baileys.
   - **On-Demand Webcam Gestures (`webcam_gestures.py`, `gesture_worker.py`):** Optional `[gestures]` extra (`opencv-python-headless`, zero `torch`, zero `mediapipe`) running in an ephemeral child subprocess via `CAP_DSHOW` (`320x240`, `8–10 FPS`) for `stop` (`BargeInEvent` `GREEN`) and `scroll_up`/`scroll_down` (debounced `YELLOW` scroll auto-paused on `USER_CONTROL` or sensitive windows). Enforces hard `180s` auto-shutoff, full `cap.release()` + process kill, and zero disk/network/LLM frame storage.
   - **3-Way Harness Eval (`scripts/eval_3way_race.py`):** Runs isolated `.sushi/worktrees/race-<id>/<competitor>/` benchmarks (`agy` vs `claude -p` vs opt-in Amazon Ergo `global.amazon.ergo-1.0`, `reasoning.effort="low"`, `max_tokens=32768`, `SUSHI_BEDROCK_DAILY_USD_CAP`) under identical allowlisted `verify_cmd` (`shell=False`), `--dry-run` `$0` default, `--allow-paid-ergo` opt-in gate, guaranteed `try/finally` worktree removal, `.sushi/eval_logs/` trace JSON, and budget-safe `--write-lessons` logging.

5. **OWASP AST10 `AgentShield` Audit, Derivability Ablation & `v1.0.0` Docs:**
   - **`skills-lock.json` v2 & `scripts/audit_agentshield.py`:** Enforces `AST01`–`AST10` deterministically with `--json` reporting (`skills-lock.json` SHA-256 `filesSha256`/`ast10Tier` pinning verified fail-closed in `RuntimeSkillLoader`, `SkillDistiller`, and audit; invisible Unicode Tag `U+E0000–U+E007F` + injection checks; `shell=False` & roster least-privilege; immutable `SOUL.md`/`MEMORY.md`/`AGENTS.md` write-approval guards; domain/sender allowlists; loopback auth; RAM/180s/budget caps; zero bare `except: pass` AST check; `v1.0.0` provenance). Synced with `scripts/agentshield_audit.py`.
   - **Derivability Ablation:** Audits `AGENTS.md` (`< 60` lines, `CLAUDE.md` parity), `.claude/rules/*.md`, and `SOUL.md` on `backup/pre-phase9-ablation` with `scripts/audit_harness_budget.py` parity.

### Non-Functional Requirements & Acceptance Gate (`scripts/verify_phase9.py --live`)
- **Memory, Latency & Safety:** Live RSS `<= 384 MB` (`500 MB` Watchdog hard cap); `0.00 MB` idle RSS when Phase 9 add-ons/inbox are disabled; `< 50 ms` fast-path p99 preserved; zero `torch`/`torchaudio`/`mediapipe`/Baileys/Electron/Docker; strictly `shell=False` and `₹0` default.
- **Red-Capable Acceptance Criteria:**
  - `Orchestra` pauses/resumes `AWAITING_GRILL` from SQLite, blocks scaffold overwrites without Red approval, enforces cross-provider Visual QA, trips the 3-attempt circuit breaker, and respects `SUSHI_AGY_MIN_FREE_MB` & single-flight lock.
  - `RosterRunner` rejects disallowed tools/writes (`ROSTER_TOOL_FORBIDDEN` / `ROSTER_WRITE_FORBIDDEN`), serializes directory writes across concurrent tasks, and strips `coder`/`architect` history from `reviewer`.
  - `InboxConnector` rejects unredacted PII/secrets before free-tier LLM dispatch, isolates `<untrusted_email nonce="...">`, blocks unknown-sender tool triggers, and gates email send/delete behind `SafetyTier.RED`.
  - `SplitRpc`, `WhatsApp`, and `WebcamGestures` reject invalid HMACs (`X-Sushi-Origin-Signature`, `X-Hub-Signature-256`), reject unallowlisted callers/senders, release camera/subprocess cleanly within `180s`, and leave `0` stale worktrees after `eval_3way_race.py`.
  - `NO_PROXY=127.0.0.1,localhost uv run pytest` (`>= 85%` coverage), `uv run ruff check .`, `uv run mypy src` (`--strict`), `audit_harness_budget.py`, `scripts/audit_agentshield.py`, and `scripts/verify_phase9.py --live` all pass.

### Explicit Out-of-Scope Boundaries
- **Phase 8 Gate 6 hardware follow-ups** (`hey_sushi.onnx` local model provisioning, live Realtek mic empty dictation diagnosis, and MV3 side-panel `OPTIONS /api/presence/status` `403`/CORS preflight fix) remain **out of scope for Phase 9** and are tracked for the post-Phase-9 global sweep.
- No `AGENTS.md` prose bloat (`< 60` lines enforced), no modifications to `"D:\sushi-v1-archive"`.
