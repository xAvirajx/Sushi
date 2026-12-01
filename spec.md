# Project Sushi (`sushi`) — Phased Functional Specification

## Overview

Project Sushi is a forever-free, open-source portable personal AI agent combining Hermes Agent orchestration, a lean Windows 11 Interactive Session 1 Local Body (`<= 384 MB` target / `500 MB` hard cap), official Meta WhatsApp Business Cloud API messaging, hands-free wake/voice input, and a 4-stage verification loop.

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

## Phase 1A — All-Local Core + WhatsApp Cloud API via `cloudflared` (`NEXT`)

### Functional Requirements
1. **Typed Configuration & Mode Loader (`src/sushi/core/config.py`):**
   - Parse `SUSHI_MODE` (`local` default, `hybrid`, `split`), RAM caps (`384`/`500`), LLM keys, Meta Cloud API credentials, and locked Hermes security flags (`skills.write_approval=True`, `memory.write_approval=True`).
2. **Verified Late-2026 Free LLM Router (`src/sushi/core/llm_router.py`):**
   - Route across Primary (`gemini-3.8-flash`, `gemini-2.5-pro`) → Groq (`openai/gpt-oss-120b`, `qwen/qwen3.8-27b`) → OpenRouter `:free` → NVIDIA NIM → Cloudflare Workers AI.
   - Startup/config validator rejects any retired endpoint (`GitHub Models`, `llama-3.3-70b-versatile`, `gemini-2.0-flash`, `cerebras`, `mistral` free API).
3. **3-Tier SQLite + Markdown Memory (`src/sushi/core/memory.py`):**
   - Tier 1: bounded in-RAM session window.
   - Tier 2: SQLite + FTS5 episodic & structured state (`<= 25 MB` RAM overhead, zero ChromaDB).
   - Tier 3: Durable Markdown notes/lessons with `memory.write_approval=True` enforcement.
4. **Meta WhatsApp Business Cloud API Channel (`src/sushi/core/channels/whatsapp_cloud.py`):**
   - Webhook verification (`GET /webhook`), HMAC-SHA256 `X-Hub-Signature-256` validation, strict `WHATSAPP_ALLOWED_NUMBERS` E.164 allowlist, interactive approval button payloads (`Red` tier), and `cloudflared` local tunnel launch helper.
5. **Urgent Alerts (`src/sushi/core/alerts.py`):**
   - CallMeBot Telegram Voice Call + `ntfy` Priority 5 Android DND override (+ optional Twilio plugin).

### Acceptance Gate
- Unit & mocked integration tests pass with `>= 85%` coverage on `sushi.core`.
- End-to-end WhatsApp Cloud API round-trip via `cloudflared` on Windows Interactive Session 1 with total RSS `<= 384 MB`.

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
