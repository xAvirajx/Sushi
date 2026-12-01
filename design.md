# Project Sushi (`sushi`) — System Architecture & Design

## 1. Portable Deployment Modes (`SUSHI_MODE`)

Project Sushi separates **dev workbench** (`azure-eastasia` 1 GiB VM, strictly temporary Git-synced workstation) from **runtime**, which has zero dependency on Azure or expiring trials.

```mermaid
flowchart TD
    User["User (Mobile PWA / Voice / Desktop HUD)"] --> Mode{"SUSHI_MODE"}
    Mode -- "local (default)" --> Tunnel["Tailscale Serve / cloudflared HTTPS Tunnel"]
    Tunnel --> WinBody["Windows 11 Session 1: FastAPI PWA (127.0.0.1:8090) + Core (<=384 MB)"]
    Mode -- "hybrid (24/7 free)" --> Worker["Cloudflare Worker (workers/whatsapp-relay)"]
    Worker -- "Laptop Online" --> Tunnel
    Worker -- "Laptop Asleep" --> FreeLLM["Free Gemini/Groq Reply + Action Queue"]
    Mode -- "split (BYO Linux)" --> LinuxHost["Always-Free Linux systemd (deploy/byo-linux)"]
    LinuxHost -- "Tailscale / Tunnel" --> WinBody
```

### Memory Budget (`local` Mode on HP EliteBook 840 G2)

| Component | Target RSS | Hard Cap | Notes |
| --- | --- | --- | --- |
| Hermes Agent Orchestrator | ~216 MiB | 260 MiB | Python 3.12 async core |
| `sushi-os-mcp` + Fast-Path + Watchdog | ~45 MiB | 70 MiB | FastMCP + regex + `psutil` |
| SQLite + FTS5 Memory | ~20 MiB | 35 MiB | Replaces ChromaDB |
| Wake Listener (`wakewordlab` Silero VAD ONNX) | ~48 MiB | 70 MiB | Audio-only; zero webcam MediaPipe |
| `cloudflared` Tunnel Client | ~35 MiB | 50 MiB | Single static binary |
| **Total System Footprint** | **~364 MiB (<= 384 MB target)** | **500 MB hard cap** | Watchdog recycles/alerts at 500 MB |

---

## 2. 4-Tier Execution Pyramid (Windows Interactive Session 1)

1. **Tier 0 — Deterministic API / MCP / CLI (`< 50 ms` fast-path):**
   - `sushi-os-mcp` (FastMCP) handles file ops, clipboard, app launch, window focus, process stats, and regex fast-path intents before touching any LLM.
   - `sushi_watchdog.py` enforces the `500 MB` hard RSS ceiling.
2. **Tier 1 — Live Browser CDP:**
   - `browser-use --cli-mcp` (pinned version) attaches to the user's visible logged-in Chrome via `chrome://inspect/#remote-debugging`. Never spawns heavy headless browsers unless requested.
3. **Tier 2 — Native Desktop UIA:**
   - Cua Driver (synthetic cursor) + Windows-MCP (UI Automation tree + amber consent countdown overlay).
4. **Tier 3 — Cloud Vision Fallback:**
   - Cloud Gemini Vision (`gemini-3.8-flash`) on cropped/scaled screenshots when UIA/CDP cannot resolve a control. Local OmniParser and local LLMs (Ollama) are banned.

---

## 3. Hands-Free Wake & Voice Input

- **Wake Pipeline:** Low-CPU double-clap DSP trigger + `wakewordlab` Silero VAD ONNX confirmation (no continuous webcam MediaPipe).
- **Primary Dictation (Account-Independent):** Focuses the Sushi pill HUD and synthesizes the local Wispr Flow desktop hotkey (`Ctrl+Win+Space` or double-tap `Ctrl+Win`), capturing transcribed text into the input buffer.
- **1-Line Config Fallbacks (`SUSHI_VOICE_BACKEND`):**
  - `groq`: Streams VAD-segmented WAV to Groq `whisper-large-v3` (8 hrs/day free).
  - `handy`: Invokes offline `cjpais/Handy` local dictation binary.

---

## 4. Verified Late-2026 Free LLM Fallback Router (`src/sushi/core/router.py`)

```mermaid
flowchart LR
    Req["Task Request (fast | reasoning | critic)"] --> P1["Google AI Studio: gemini-3.8-flash / gemini-2.5-pro"]
    P1 -- "429 (60s cooldown) / 5xx (1 retry)" --> P2["Groq: openai/gpt-oss-120b / qwen/qwen3.8-27b"]
    P2 -- "429 / 5xx" --> P3["OpenRouter (:free)"]
    P3 -- "429 / 5xx" --> P4["NVIDIA NIM"]
    P4 -- "429 / 5xx" --> P5["Cloudflare Workers AI (optional)"]
    P5 -- "Exhausted" --> Fail["Raise RouterExhaustedError"]
```

- **Task Profiles:**
  - `fast`: `gemini-3.8-flash` → Groq `openai/gpt-oss-120b` → Groq `qwen/qwen3.8-27b` → OpenRouter `:free` → NVIDIA NIM → optional Cloudflare Workers AI.
  - `reasoning`: `gemini-2.5-pro` → `gemini-3.8-flash` → Groq `openai/gpt-oss-120b` → OpenRouter `:free` → NVIDIA NIM → optional Cloudflare Workers AI.
  - `critic`: Groq `qwen/qwen3.8-27b` → Groq `openai/gpt-oss-120b` → OpenRouter `:free` → NVIDIA NIM (never shares the primary Gemini family).
- **Backoff, Cooldown & Streaming Guarantees:**
  - Request timeouts: `20s` (`fast`/`critic`), `45s` (`reasoning`).
  - HTTP `429` triggers immediate failover and marks that provider/model in an in-memory `60s` cooldown window.
  - Transient `5xx` or network timeout performs `1` short jittered retry (`~1s`) before failing over.
  - Streaming (`stream(...)`) switches providers only **before** the first token is emitted; mid-stream failures raise/emit a structured error frame rather than splicing outputs from two models.
  - Exhausting all configured providers raises `RouterExhaustedError` carrying per-provider status codes and error messages.
- **Strict Startup/Runtime Banlist (`BannedModelError`):** `github_models`, `llama-3.3-70b-versatile`, `gemini-2.0-flash`, `cerebras`, and `mistral_free` (plus substring/canonical variants) are rejected both at config load and on every runtime request override.

---

## 5. 3-Tier SQLite WAL+FTS5 + Markdown Memory (`src/sushi/core/memory.py`)

1. **Tier 1 (Working Context):** Bounded in-RAM sliding window of `<= 20` turns / `~6,000` chars per active session; older turns are pruned from RAM while remaining searchable in Tier 2.
2. **Tier 2 (Episodic & Structured Store):** Single WAL-mode SQLite database (`data/sushi.db`) configured with `PRAGMA journal_mode=WAL`, `PRAGMA synchronous=NORMAL`, `PRAGMA cache_size=-8000` (`8 MB` cap), `PRAGMA mmap_size=0`, and `PRAGMA foreign_keys=ON` (`<= 25 MB` RAM overhead, zero ChromaDB). Core schema:
   - `sessions(id TEXT PRIMARY KEY, title TEXT, created_at TEXT, updated_at TEXT)`
   - `messages(id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, role TEXT, content TEXT, created_at TEXT, FOREIGN KEY(session_id) REFERENCES sessions(id))` + index `idx_messages_session_created(session_id, created_at)`
   - `messages_fts` (`VIRTUAL TABLE USING fts5(content, content='messages', content_rowid='id')` kept synchronized via `AFTER INSERT`/`DELETE`/`UPDATE` triggers for BM25 recall)
   - `pending_approvals(request_id TEXT PRIMARY KEY, session_id TEXT, tier TEXT, action TEXT, summary TEXT, details_json TEXT, status TEXT, created_at TEXT, expires_at TEXT, resolved_at TEXT)` + index `idx_pending_status_expires(status, expires_at)`
   - `audit_log(id INTEGER PRIMARY KEY AUTOINCREMENT, event_type TEXT, actor TEXT, payload_json TEXT, created_at TEXT)` + index `idx_audit_created(created_at)`
3. **Tier 3 (Durable Knowledge & Context Boot):**
   - `config/SOUL.md` (persona) and `config/USER.md.template` (TELOS user template) are tracked in Git. On boot, if `data/USER.md` (gitignored) is missing, `USER.md.template` is copied to `data/USER.md`.
   - Prompt builder assembles `[SOUL.md] + [data/USER.md] + [top-K FTS5 recalled memories] + [Tier-1 recent turns]` capped to `<= 12,000` chars.
   - **Locked `memory.write_approval=True`:** Tier-2 SQLite episodic turns log automatically, whereas any agent-proposed mutation to Tier-3 Markdown files (`SOUL.md`, `USER.md`, `lessons.md`) emits a Red-tier Action Card and blocks until approved.

---

## 6. Safety Gates & Generalized 4-Stage Verification Loop

### Permission Tiers
- **Green (Auto):** Read-only queries, local status, non-destructive navigation.
- **Amber (Logged + Visual Countdown):** Reversible local edits, app launch, UI clicks (short visual countdown allows instant abort).
- **Red (Hard Human Approval):** External send (WhatsApp/email/social), file/record deletion, payments, package/system installs, credential access. Blocks until explicit confirmation via HUD button or WhatsApp interactive reply.

### 4-Stage Verification Pipeline
1. **Evidence Capture:** Collect deterministic post-action proof (exit code, HTTP status, DOM text/URL, UIA state, file checksum).
2. **Deterministic Checks:** Validate schema, non-empty output, expected state delta, and safety invariants.
3. **Independent Cross-Model ACR Critic:** Secondary model family (e.g., Groq `qwen/qwen3.8-27b` or `openai/gpt-oss-120b` auditing Gemini output) verifies claims against captured evidence—never self-grading on the same model call.
4. **3-Attempt Circuit Breaker:** On 3 consecutive verification failures, halt execution immediately, record failure trace, and escalate to the user (plus CallMeBot/`ntfy` Priority 5 for critical workflows).

---

## 7. Phase 1A PWA Server, WebSocket Envelope, Urgent Alerts & Tunnel Contracts

### FastAPI HTTP & Auth Endpoints (`src/sushi/server/`)
- **Server Bind:** `uv run sushi start` binds strictly to `127.0.0.1:8090` (loopback-only behind Tailscale Serve / `cloudflared`).
- **`POST /api/auth/login`:** Accepts `{"secret": "..."}`, compares with `SUSHI_APP_SECRET` via `hmac.compare_digest`, enforces `5` failed attempts → `5-minute` per-IP lockout (`HTTP 429`), and sets an `HttpOnly; SameSite=Lax` HMAC-SHA256 signed session cookie (`7-day` TTL; `Secure=True` when `https` or `X-Forwarded-Proto=https`, `Secure=False` only on plain loopback `127.0.0.1`/`localhost`).
- **`POST /api/auth/logout`:** Clears the session cookie.
- **`GET /api/health`:** Unauthenticated lightweight liveness JSON (`{"status": "ok", "mode": "...", "rss_mb": ...}`) without exposing secrets.
- **`POST /api/voice`:** Authenticated multipart upload (`<= 10 MB` cap). Client probes `MediaRecorder.isTypeSupported` in priority order (`audio/webm;codecs=opus` → `audio/mp4` → `audio/ogg;codecs=opus`) and forwards the audio blob directly with its real MIME/extension to Groq `whisper-large-v3` (zero `ffmpeg`).
- **Zero-Build Static PWA Shell (`/` , `/manifest.json`, `/sw.js`, `/static/*`):** Dark-mode responsive UI; Service Worker caches static shell assets only (network-first + offline banner) and never caches `/api/*` or `/ws`.

### WebSocket Message Envelope (`GET /ws`)
Handshake validates the HMAC session cookie (or first-frame `{"type": "auth", "secret": "..."}` fallback for non-browser CLI/test clients; query-string secrets rejected). On connect, server replays any unresolved `pending_approvals` rows.

- **Client → Server:**
  - `{"type": "user_message", "session_id": "default", "text": "...", "profile": "fast"}`
  - `{"type": "approval_response", "request_id": "<uuid>", "decision": "approve" | "deny"}`
  - `{"type": "ping"}`
- **Server → Client:**
  - `{"type": "assistant_chunk", "message_id": "<uuid>", "delta": "...", "provider": "gemini-3.8-flash"}`
  - `{"type": "assistant_done", "message_id": "<uuid>", "full_text": "...", "provider": "..."}`
  - `{"type": "approval_request", "request_id": "<uuid>", "tier": "red", "action": "...", "summary": "...", "details": {...}, "expires_at": "<iso8601>"}`
  - `{"type": "approval_resolved", "request_id": "<uuid>", "decision": "approve" | "deny", "resolved_at": "<iso8601>"}`
  - `{"type": "error", "code": "...", "message": "...", "details": {...}}`
  - `{"type": "pong"}`

### Urgent Alerts (`src/sushi/channels/urgent_alerts.py`)
- Sends `POST ${NTFY_SERVER}/${NTFY_TOPIC}` with headers `Priority: 5`, `Title`, `Tags` (`rotating_light,sushi`), and optional `Click` (PWA HTTPS URL).
- Unset/empty `NTFY_TOPIC` logs a structured `WARNING` and returns `AlertSkipped(reason="NTFY_TOPIC unset")`.
- Configured `NTFY_TOPIC` with HTTP/network failure raises/returns structured `AlertDeliveryError`.

### Tunnel & Verification Scripts (`scripts/`)
- **`scripts/start_tunnel.py`:** Supports `--provider auto|tailscale|cloudflared` and `--port 8090`. In `auto` mode, checks running Tailscale first (`tailscale serve`) for a stable `*.ts.net` origin, falling back to `cloudflared tunnel --url http://127.0.0.1:8090` Quick Tunnel, and renders an ASCII/Unicode terminal QR code + HTTPS URL.
- **`scripts/verify_phase1a.py`:** Default offline gate requires `pytest` (`>= 85%` coverage on `sushi.core`, `sushi.server`, `sushi.channels`), `ruff check`, `mypy --strict`, banned-model rejection check, `127.0.0.1:8090` auth/WS/Red-card/memory round-trip, and live `psutil` RSS `<= 384 MB` (`> 500 MB` hard FAIL). `--live` flag additionally exercises live Gemini/Groq/`ntfy` endpoints.
