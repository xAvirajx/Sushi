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

## Phase 1A — All-Local Core + Installable Sushi PWA (`IN PROGRESS — SPEC LOCKED`)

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

## Phase 1B — Forever-Free 24/7 Cloudflare Worker Relay (`SUSHI_MODE=hybrid`)

### Functional Requirements
1. **Cloudflare Worker (`workers/whatsapp-relay/`):**
   - Handles Meta WhatsApp Cloud API webhook verification & incoming messages 24/7 (free 100k req/day tier).
   - Verifies `X-Hub-Signature-256` at the edge.
   - When the Windows laptop is **online** (heartbeat/tunnel reachable): forwards signed payload to local Sushi webhook.
   - When the Windows laptop is **asleep/offline**: responds immediately via free Gemini/Groq REST APIs for chat/Q&A and queues desktop-only tasks in Worker KV/Durable storage until laptop reconnects (explicitly notifying user if Red approval is pending).
2. **Sync Client (`src/sushi/core/relay_client.py`):**
   - Polls/drains queued desktop actions on wake with idempotency keys and HMAC replay protection.

### Acceptance Gate
- Worker test suite passes locally (`wrangler` / unit tests); simulated sleep→queue→wake drain verified end-to-end without duplicate execution.

---

## Phase 2 — Local Windows Body, Wake/Wispr & 4-Tier GUI Pyramid

### Functional Requirements
1. **Tier 0 Deterministic Engine (`src/sushi/local_body/`):**
   - `sushi-os-mcp` FastMCP server exposing safe deterministic Windows tools.
   - `< 50 ms` regex fast-path router for common OS/app intents (cleanly ported from `"D:\sushi-v1-archive"`).
   - `sushi_watchdog.py` enforcing `<= 384 MB` soft target & `500 MB` hard RSS cap with graceful recycle (cleanly ported from `"D:\sushi-v1-archive"`, replacing the old `6144 MB` cap).
   - Permission classifier: Green / Amber (logged + visual countdown) / Red (blocked until HUD or WhatsApp approval).
2. **Hands-Free Wake & Voice (`src/sushi/local_body/wake_voice.py`):**
   - Double-clap DSP + `wakewordlab` Silero VAD ONNX listener (zero continuous webcam MediaPipe).
   - On wake: focuses Sushi HUD pill and fires local Wispr Flow desktop hotkey (`Ctrl+Win+Space` or double-tap `Ctrl+Win`).
   - 1-line config fallback (`SUSHI_VOICE_BACKEND=groq|handy`) to Groq `whisper-large-v3` or offline `cjpais/Handy`.
3. **Tier 1–3 GUI Automation:**
   - **Tier 1:** `browser-use --cli-mcp` (pinned version) attaching to logged-in Chrome via `chrome://inspect/#remote-debugging`.
   - **Tier 2:** Cua Driver (synthetic cursor) + Windows-MCP (UIA + amber consent countdown).
   - **Tier 3:** Cloud Gemini Vision (`gemini-3.8-flash`) fallback only (no local OmniParser/LLMs).
4. **Session 1 Installer (`scripts/install_session1_task.ps1`):**
   - Registers Task Scheduler task with *"Run only when user is logged on"* (Session 1).

### Acceptance Gate
- Regex fast-path responds `< 50 ms` in benchmark tests.
- Watchdog terminates/recycles simulated `> 500 MB` child cleanly.
- Tier 0→1→2→3 routing tests pass; Red gate blocks unapproved destructive calls.

---

## Phase 3 — Generalized 4-Stage Verification Loop & Antigravity Bridge

### Functional Requirements
1. **4-Stage Verification Pipeline (`src/sushi/verification/`):**
   - Stage 1: Ground-truth evidence capture (exit codes, DOM snapshot, UIA tree, file diff, screenshot if Tier 3).
   - Stage 2: Deterministic checks (schema, path existence, hash/regex assertions).
   - Stage 3: Independent Cross-Model ACR Critic (`qwen/qwen3.8-27b` or `openai/gpt-oss-120b` when primary is Gemini).
   - Stage 4: Hard 3-attempt circuit breaker halting retries and escalating via WhatsApp/HUD + urgent alert if critical.
2. **Antigravity Bridge:**
   - Allows Sushi to dispatch or inspect local coding tasks cleanly while respecting `skills.write_approval: true`.

### Acceptance Gate
- Circuit breaker trips deterministically on attempt 3 with structured failure report; cross-model critic rejects fabricated success in adversarial tests.

---

## Phase 4 — Hardening, BYO Linux Split Bundle & 72h Soak Test

### Functional Requirements
1. **BYO Linux Split Bundle (`deploy/byo-linux/`):**
   - Provider-agnostic `systemd` unit files + Tailscale/Cloudflare tunnel guide for `SUSHI_MODE=split` (Oracle Always Free, Raspberry Pi, spare Termux Android).
2. **72-Hour Soak & Chaos Verification:**
   - Continuous 72-hour run on Windows 11 laptop simulating sleep/wake, webhook bursts, LLM provider 429s, and GUI tasks.

### Acceptance Gate
- Zero unhandled exceptions or silent `except: pass`.
- Steady-state RSS `<= 384 MB`, peak `< 500 MB` across 72 hours.
- 100% Red-tier approval enforcement under chaos tests.
