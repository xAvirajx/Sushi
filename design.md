# Project Sushi (`sushi`) — System Architecture & Design

## 1. Portable Deployment Modes (`SUSHI_MODE`)

Project Sushi separates **dev workbench** (`azure-eastasia` 1 GiB VM, strictly temporary Git-synced workstation) from **runtime**, which has zero dependency on Azure or expiring trials.

```mermaid
flowchart TD
    User["User (Mobile PWA / Voice / Desktop HUD)"] --> Mode{"SUSHI_MODE"}
    Mode -- "local (default)" --> Tunnel["Tailscale Serve / cloudflared HTTPS Tunnel"]
    Tunnel --> WinBody["Windows 11 Session 1: FastAPI PWA (127.0.0.1:8090) + Core (<=384 MB)"]
    Mode -- "hybrid (24/7 free)" --> Worker["Cloudflare Worker (relay/) + D1 Queue"]
    Worker -- "Laptop Online (HMAC Origin)" --> Funnel["Tailscale Funnel (*.ts.net)"]
    Funnel --> WinBody
    Worker -- "Laptop Asleep" --> FreeLLM["Free Gemini/Groq + Whisper STT + D1 Queue"]
    Mode -- "split (BYO Linux)" --> LinuxHost["Always-Free Linux systemd (deploy/byo-linux)"]
    LinuxHost -- "Tailscale / Tunnel" --> WinBody
```

### Memory Budget (`local` Mode on HP EliteBook 840 G2)

| Component | Steady-State Target | Hard Cap / Lifecycle | Notes |
| --- | --- | --- | --- |
| FastAPI + Uvicorn + LLM Router + `sushi-os-mcp` | ~110 MiB | Resident in Session 1 | Python `>=3.12` async core + `FastMCP` |
| SQLite + FTS5 Memory (`cache_size=-8000`, `mmap_size=0`) | ~20 MiB | 25 MiB cap | Replaces ChromaDB |
| Audio Wake (`sounddevice` + `onnxruntime` + `silero_vad.onnx`) | ~45 MiB | 1 ORT thread | Audio-only; zero PyTorch / webcam MediaPipe |
| Tunnel (`cloudflared` / Tailscale client) | ~35 MiB | 50 MiB | External/managed |
| Tier 1 (`browser-use --cli-mcp`) & Tier 2 (`windows-mcp` / `cua-driver`) | **0 MiB idle** | Lazy-spawned, `60s` idle reap | Attach-only CDP (`BROWSER_CDP_URL`) |
| **Total Steady-State Footprint** | **~210 MiB (`<= 384 MB` target)** | **`WATCHDOG_HARD_MB=500` cap** | 2-sample trigger → tree kill + `ntfy` P5 |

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

---

## 8. Phase 1B Cloudflare Hybrid Relay Contracts (`SUSHI_MODE=hybrid`)

### `relay/` TypeScript Cloudflare Worker Structure (Free Tier Only)
Supersedes the empty Phase 0 `workers/whatsapp-relay/` placeholder per [ADR 005](docs/adr/005-cloudflare-hybrid-relay.md). Zero secrets are stored in `wrangler.toml` (`SUSHI_APP_SECRET`, `SUSHI_RELAY_SECRET`, `GEMINI_API_KEY`, `GROQ_API_KEY` are provisioned via `wrangler secret put`).

```text
relay/
├── package.json         # wrangler, vitest, typescript (dev-only)
├── tsconfig.json
├── vitest.config.ts
├── wrangler.toml        # D1 binding (SUSHI_DB) + non-secret TAILSCALE_ORIGIN var
├── schema.sql           # D1 offline_queue + edge_rate_limits tables
├── src/
│   ├── index.ts         # Fetch + WebSocket upgrade router
│   ├── auth.ts          # SUSHI_APP_SECRET cookie/HMAC check, edge IP rate limiter, Origin Auth signing
│   ├── proxy.ts         # Laptop liveness probe + HTTP/WS/SSE proxy to Tailscale Funnel
│   ├── queue.ts         # D1 offline_queue (max 100 pending, 24h TTL, FIFO id ASC, idempotency)
│   └── llm.ts           # Sleep fallback: Gemini 3.8 Flash / Groq + Groq Whisper STT
└── tests/
    └── relay.test.ts    # Vitest unit/integration tests with D1/fetch mocks
```

### Worker D1 Schema (`relay/schema.sql`)
```sql
CREATE TABLE IF NOT EXISTS offline_queue (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    idempotency_key TEXT NOT NULL UNIQUE,
    session_id TEXT NOT NULL DEFAULT 'default',
    kind TEXT NOT NULL CHECK (kind IN ('chat', 'voice_transcript', 'approval_decision', 'action')),
    payload_json TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'acked')),
    created_at INTEGER NOT NULL,
    expires_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_offline_queue_status_id ON offline_queue(status, id);
CREATE INDEX IF NOT EXISTS idx_offline_queue_expires ON offline_queue(expires_at);

CREATE TABLE IF NOT EXISTS edge_rate_limits (
    ip TEXT PRIMARY KEY,
    failures INTEGER NOT NULL DEFAULT 0,
    locked_until INTEGER NOT NULL DEFAULT 0,
    updated_at INTEGER NOT NULL
);
```

### Worker Endpoints & Request/Response Contracts
- **`POST /api/auth/login` / `POST /api/auth/logout`:**
  - Enforces edge per-IP lockout (`5` failures → `5m` lockout, `HTTP 429` with `Retry-After`) in D1 `edge_rate_limits`.
  - Validates `SUSHI_APP_SECRET` in constant time and issues the same `HttpOnly; SameSite=Lax; Secure` 7-day HMAC-SHA256 cookie used by local FastAPI.
- **`GET /api/health`:**
  - Worker probes laptop Funnel `GET https://<TAILSCALE_HOSTNAME>/api/health` (`1.5s` timeout) and returns `{"status": "ok", "relay": true, "laptop_online": true|false, "queued_count": <int>}`.
- **`GET /ws` (WebSocket Proxy vs. Sleep Mode):**
  - Validates session cookie (or first-frame auth).
  - When laptop Funnel is reachable: upgrades and relays bidirectional WebSocket frames (`user_message`, `assistant_chunk`, `assistant_done`, `approval_request`, `approval_response`, `approval_resolved`, `ping`/`pong`) with Origin Auth Headers on the upstream upgrade request.
  - When laptop is unreachable: closes cleanly or emits `{"type": "relay_status", "laptop_online": false, "message": "Laptop Sleeping (Queued)"}` so the PWA switches seamlessly to HTTP/SSE sleep mode.
- **`POST /api/chat` (HTTP / SSE Sleep Fallback & Proxy):**
  - Request: `{"session_id": "default", "text": "...", "profile": "fast"|"reasoning", "idempotency_key": "<uuid>"}`.
  - Laptop online: proxies to laptop with Origin Auth Headers.
  - Laptop asleep: streams `text/event-stream` SSE (`event: chunk`, `event: queued`, `event: done`) using `gemini-3.8-flash` / Groq `openai/gpt-oss-120b` (strictly adhering to the Banned Model Registry) and inserts actionable/user turns into `offline_queue` (`max 100` pending; returns `HTTP 429 {"error": "queue_full"}` if full).
- **`POST /api/voice`:**
  - Auth checked **before** reading multipart body (`<= 10 MB`).
  - Laptop online: proxies multipart stream to laptop with Origin Auth Headers.
  - Laptop asleep: forwards audio directly to Groq `whisper-large-v3` (zero audio persisted in D1), enqueues the resulting `voice_transcript` JSON in `offline_queue`, and returns `{"text": "...", "queued": true, "laptop_online": false}`.
- **Wake-Drain Endpoints (Authenticated strictly by `SUSHI_RELAY_SECRET` Origin Auth Headers):**
  - `GET /api/relay/queue?limit=50`: Prunes expired rows (`expires_at <= now`), returns `{"items": [{"id", "idempotency_key", "session_id", "kind", "payload", "created_at", "expires_at"}]}` ordered by `id ASC`.
  - `POST /api/relay/ack`: Request `{"ids": [1, 2, ...]}` → marks/deletes acknowledged items and returns `{"acked": <count>}`.

### Origin Auth Header Signing (`SUSHI_RELAY_SECRET`)
Every Worker → Laptop Funnel request and Laptop → Worker `/api/relay/*` request carries:
- `X-Sushi-Origin-Timestamp`: Unix epoch seconds (string)
- `X-Sushi-Origin-Signature`: hex `HMAC-SHA256(SUSHI_RELAY_SECRET, "${timestamp}.${METHOD}.${pathname_and_query}.${sha256_hex(body)}")`

Verification rejects missing headers, `|now - timestamp| > 60` seconds, or constant-time signature mismatch with `HTTP 401`.

### Local FastAPI Hybrid Additions (`src/sushi/relay/`)
Instantiated **only** when `SUSHI_MODE=hybrid` (zero overhead in `SUSHI_MODE=local`):
- **`src/sushi/relay/middleware.py`:** `OriginAuthMiddleware` verifying `X-Sushi-Origin-Timestamp` and `X-Sushi-Origin-Signature` on all non-`/api/health` requests when `SUSHI_MODE=hybrid` (fail-closed if `SUSHI_RELAY_SECRET` is empty in hybrid mode).
- **`src/sushi/relay/client.py`:** Async `httpx` client signing outbound `GET /api/relay/queue` and `POST /api/relay/ack` requests against `SUSHI_RELAY_URL`.
- **`src/sushi/relay/wake_drain.py`:** Background asyncio task running on FastAPI startup and every `30s` (`SUSHI_RELAY_DRAIN_INTERVAL_S=30`), processing queued items in strict `id ASC` order into `MemoryStore` (with `idempotency_key` deduplication in SQLite `audit_log`/`messages`) and sending `POST /api/relay/ack` only after local commit.
- **`GET /api/health` Heartbeat:** Extends Phase 1A `/api/health` with `"laptop_online": true` (and optional `"hybrid_relay": true` when `SUSHI_MODE=hybrid`) without leaking secrets.

### PWA Offline/Sleep & Queued-Message Indicators (`src/sushi/server/static/`)
- Zero-build HTML/CSS/JS (`index.html`, `app.js`, `styles.css`) adds:
  - Status pill state `"Laptop Sleeping (Queued)"` and banner when `/api/health` or `/ws` reports `laptop_online: false`.
  - Automatic HTTP/SSE fallback via `POST /api/chat` when `/ws` cannot reach the laptop, rendering a subtle `Queued for laptop wake` badge on queued turns.
  - Zero changes to `sw.js` caching exclusions (`/api/*` and `/ws` remain never cached).

---

## 9. Phase 2 Local Windows Body, Safety Gate, Watchdog & Voice Contracts

Per [ADR 006](docs/adr/006-local-windows-body-and-voice.md), all Phase 2 desktop execution runs inside **Windows Interactive Session 1** (`scripts/install_session1_task.ps1`), strictly typed (`mypy --strict`, `ruff`), with **zero silent `except: pass`** blocks.

### Module Boundaries (`src/sushi/body/` & `src/sushi/voice/`)
```text
src/sushi/body/
├── __init__.py
├── safety.py           # Green / Yellow (Amber) / Red classifier + 120s fail-closed PWA approval gate
├── os_primitives.py    # Win32 EnumWindows, LockWorkStation, pycaw volume, clipboard, workspace FS (shell=False)
├── fast_path.py        # <50 ms pre-LLM fullmatch regex router + asyncio timers
├── watchdog.py         # 5s outer process-tree RSS monitor, 384 MB soft reap, 500 MB kill + ntfy + backoff
├── cua_mcp.py          # Unified Cua Driver + Windows-MCP adapter routed through SafetyGate (60s idle reap)
└── browser_harness.py  # Lightweight attach-only CDP connector (+ opt-in bounded headless with strict cleanup)

src/sushi/voice/
├── __init__.py
├── clap_vad.py         # sounddevice 16 kHz Double-Clap DSP + Silero VAD ONNX (1 ORT thread, zero PyTorch)
└── wispr_bridge.py     # Ephemeral dictation pill + Ctrl+Win+Space SendInput + VOICE_BACKEND=groq fallback
```

### Typed Interfaces & Error Codes
- **`FastPathResult` (`fast_path.py`):**
  `dataclass(frozen=True, slots=True)`: `matched: bool`, `intent: str`, `tier: SafetyTier`, `reply: str`, `data: dict[str, Any]`, `latency_ms: float`.
- **`SafetyTier` (`safety.py`):** `StrEnum("green" | "yellow" | "red")` (`"amber"` alias normalized to `SafetyTier.YELLOW`).
- **`ExecutionRequest` / `ExecutionResult` (`safety.py` / `cua_mcp.py`):**
  - `ExecutionRequest(tool_name: str, tier_level: int, args: dict[str, Any], session_id: str = "default", source: str = "local")`
  - `ExecutionResult(ok: bool, tier_level: int, safety_tier: SafetyTier, output: Any, error_code: str | None = None, evidence: dict[str, Any] = ...)`
- **Structured Exceptions (Zero Silent Catches):**
  - `FastPathError` (`FASTPATH_EXECUTION_ERROR`)
  - `BridgeUnavailableError` (`BRIDGE_UNAVAILABLE`)
  - `BrowserCdpUnreachableError` (`BROWSER_CDP_UNREACHABLE` — attach-only guard; never spawns Chromium unless explicit RAM-checked headless opt-in)
  - `ApprovalRequiredError` / `ApprovalDeniedError` (`APPROVAL_DENIED`)
  - `ApprovalTimeoutError` (`APPROVAL_TIMEOUT_FAIL_CLOSED` — raised after `120s` desktop Red TTL)
  - `WatchdogCapExceededError` (`WATCHDOG_HARD_CAP_EXCEEDED`)
  - `AudioDeviceUnavailableError` (`AUDIO_DEVICE_UNAVAILABLE`)
  - `VoiceBackendError` (`VOICE_BACKEND_ERROR`)

### Complete Execution Safety Tier Matrix

| Safety Tier | Enforcement Behavior | Tier 0 (`os_primitives.py` / `fast_path.py`) | Tier 1 (`browser_harness.py` CDP) | Tier 2 (`cua_mcp.py` UIA/Cua) | Tier 3 (Vision) |
| --- | --- | --- | --- | --- | --- |
| **Green** | Auto-execute | `time`, `date`, `battery`, `system_status`, math, `timer_set/cancel`, `list_windows`, `list_processes`, `get_volume`, `read_clipboard`, read-only `data/`/`workspace/` | `list_tabs`, `page_info`, `browser_screenshot`, DOM text read | `list_apps`, `get_desktop_state`, UIA tree read, screenshot | Gemini Vision read-only screenshot inference |
| **Yellow (Amber)** | Log to `audit_log` + non-blocking toast (fast-path) or `3s` abortable countdown (Tier 1/2 GUI) | Allowlisted `launch_app`, `focus_window`, `set_volume`/`mute`/`unmute`, `lock_screen`, `write_clipboard`, workspace-only non-overwrite `create_folder`/`create_new_file` | `new_tab`, `goto_url`, `scroll`, non-submit/non-auth `click_at_xy`/`type_text` | Safe UI `click`, `type`, `scroll`, `hotkey` on non-destructive controls | — |
| **Red** | Pause → `pending_approvals` (`120s` TTL) + PWA `/ws` `[Approve]`/`[Deny]` + toast; **fail-closed** on timeout | `run_shell`/PowerShell/`cmd`, non-allowlisted binary launch, `delete_file`/`move_file`/overwrite, `.env`/cred/registry/Task Scheduler edits, Tier-3 Markdown edits | Form `submit`/`checkout`/`pay`/`send`/`post`/`delete`, password/2FA/payment inputs, mutating `js()`, file upload/download exec | Elevated UAC, OS Settings/Security, terminal input, or buttons matching `send|submit|delete|remove|pay|buy|confirm|install|uninstall` | — |

### Watchdog State Machine (`src/sushi/body/watchdog.py`)

```mermaid
stateDiagram-v2
    [*] --> HEALTHY
    HEALTHY --> SOFT_REAP: "tree_rss_mb >= WATCHDOG_SOFT_MB (384)"
    SOFT_REAP --> HEALTHY: "reap idle bridges + gc.collect() -> rss < 384"
    SOFT_REAP --> HARD_KILL_BACKOFF: "tree_rss_mb >= WATCHDOG_HARD_MB (500) x 2 polls (10s)"
    HEALTHY --> HARD_KILL_BACKOFF: "tree_rss_mb >= WATCHDOG_HARD_MB (500) x 2 polls (10s)"
    HARD_KILL_BACKOFF --> RESTARTING: "terminate -> 2s -> kill tree + ntfy Priority 5 (restarts < 5 in 10m)"
    HARD_KILL_BACKOFF --> CIRCUIT_OPEN: "restarts >= 5 in 10m (halt + ntfy Priority 5)"
    RESTARTING --> HEALTHY: "backoff (2s/4s/8s) elapsed + child healthy"
```

### Double-Clap DSP, Silero VAD & Voice Handoff (`src/sushi/voice/`)
1. **Capture & Clap DSP (`clap_vad.py`):** `sounddevice` streams `int16` `16 kHz` mono (or resamples native `default_samplerate` / `48 kHz` / `44.1 kHz` via `np.interp` into `512`-sample / `32 ms` chunks). Double-clap fires only when two transients each satisfy `SUSHI_CLAP_PEAK_MIN` (`0.08` default), `SUSHI_CLAP_RMS_RATIO` (`5.0 *` median noise floor), impulse duration `<= SUSHI_CLAP_MAX_DURATION_MS` (`140 ms`), inter-clap spacing `150 ms <= delta <= 750 ms`, and `>= 2.0s` since last trigger.
2. **Silero VAD ONNX (`clap_vad.py`):** `silero_vad.onnx` (`~1.8 MB`, `onnxruntime.InferenceSession` with `intra_op_num_threads=1`, `inter_op_num_threads=1`, `state` shape `(2, 1, 128)`, `64` context samples) confirms speech (`prob >= 0.5`, end silence `700 ms`, max `20s`).
3. **Wispr / Groq Handoff (`wispr_bridge.py`, `VOICE_BACKEND=wispr|groq|handy`):**
   - `wispr` (default): If Wispr Flow is running, creates an **ephemeral on-demand capture pill** (`0 MB` idle RAM), focuses it, synthesizes `WISPR_HOTKEY` (`ctrl+win+space`) via Win32 `SendInput`, captures dictated text on Enter/silence, destroys the pill, and dispatches to `fast_path.try_fast_path()` → Agent.
   - `groq` (1-line env switch or automatic fallback when Wispr process is absent): encodes VAD-segmented PCM to in-memory WAV (`io.BytesIO`, zero `ffmpeg`/disk) and posts to Groq `whisper-large-v3`.

### Phase 2 Environment Variables (`.env.example`)
- `VOICE_BACKEND=wispr` (canonical Phase 2 alias for `SUSHI_VOICE_BACKEND`, values: `wispr` | `groq` | `handy`)
- `WATCHDOG_SOFT_MB=384` (soft reap threshold, aliased with `SUSHI_TARGET_RAM_MB`)
- `WATCHDOG_HARD_MB=500` (hard tree-kill threshold, aliased with `SUSHI_MAX_RAM_MB`)
- `BROWSER_CDP_URL=http://127.0.0.1:9222` (attach-only Chrome/Edge CDP endpoint)
- `WISPR_HOTKEY=ctrl+win+space` (canonical Phase 2 alias for `SUSHI_WISPR_HOTKEY`)
- `SUSHI_BRIDGE_IDLE_TTL_S=60` (idle reap TTL for lazy Tier 1/2 child bridges)

---

## 10. Phase 3 Verification Pipeline & Antigravity Bridge Contracts

Per [ADR 007](docs/adr/007-verification-loop-and-antigravity-bridge.md), Phase 3 adds the generalized 4-stage cross-model verification loop and the `agy` CLI Antigravity bridge, strictly typed (`mypy --strict`, `ruff` clean), with **zero silent `except: pass`** blocks and **zero impact** on `< 50 ms` `FastPathRouter` latency.

### Module Boundaries (`src/sushi/verification/` & `src/sushi/bridge/`)
```text
src/sushi/verification/
├── __init__.py       # Public exports (VerificationPipeline, VerificationSpec, VerificationResult, ...)
├── models.py         # Typed dataclasses/enums (VerificationSpec, EvidenceBundle, CriticVerdict, VerificationResult)
├── evidence.py       # Stage 1: bounded evidence capture + nonce-delimited untrusted XML sandbox
├── checks.py         # Stage 2: deterministic exit-code, schema, path-delta, and safety/ban checks
├── critic.py         # Stage 3: strict non-Gemini TaskProfile.CRITIC caller + strict JSON CriticVerdict parser
└── pipeline.py       # Stage 4: bounded repair (GREEN/YELLOW <= 3, RED = 1), SQLite audit, WS & ntfy escalation

src/sushi/bridge/
├── __init__.py       # Public exports (AntigravityBridge, AgyCliBackend, AntigravityBackend, ...)
├── models.py         # DelegationMode, DelegationRequest, DelegationResult, BridgeEvent, structured errors
├── safety_guard.py   # Workspace jail, protected-path denylist, git status dirty-tree & diff baseline checks
└── antigravity.py    # AntigravityBackend Protocol, AgyCliBackend (agy -p stream-json, shell=False), RSS headroom & tree kill
```

### Typed Data Models & Error Contracts
- **Verification Models (`src/sushi/verification/models.py`):**
  - `VerificationStatus(StrEnum)`: `"passed" | "failed" | "circuit_open" | "critic_unavailable"`
  - `VerificationSpec`: `task_id: str`, `session_id: str`, `goal: str`, `safety_tier: SafetyTier`, `critical: bool = False`, `max_attempts: int = 3` (clamped `1..3`), `expected_paths: tuple[Path, ...] = ()`, `required_exit_code: int | None = 0`, `output_schema: dict[str, Any] | None = None`, `generator_provider: str = "gemini"`
  - `EvidenceBundle`: `attempt: int`, `exit_code: int | None`, `stdout_excerpt: str`, `stderr_excerpt: str`, `http_status: int | None`, `dom_excerpt: str`, `uia_excerpt: str`, `git_diff_stat: str`, `file_hashes: dict[str, str]`, `screenshot_ref: str | None`, `captured_at: str` (all excerpts deterministically truncated to bounded chars).
  - `DeterministicCheckResult`: `ok: bool`, `failed_checks: tuple[str, ...]`, `details: dict[str, Any]`
  - `CriticVerdict`: `verdict: Literal["pass", "fail"]`, `confidence: float` (`0.0..1.0`), `discrepancies: tuple[str, ...]`, `retry_hint: str`, `critic_provider: str`, `critic_model: str`
  - `VerificationResult`: `ok: bool`, `status: VerificationStatus`, `attempts_used: int`, `evidence: EvidenceBundle`, `deterministic: DeterministicCheckResult`, `critic: CriticVerdict | None`, `escalated: bool`, `audit_id: int | None`
- **Antigravity Bridge Models (`src/sushi/bridge/models.py`):**
  - `DelegationMode(StrEnum)`: `"plan" | "accept_edits"` (maps to `--mode plan` | `--mode accept-edits`; `--mode auto` / `--dangerously-skip-permissions` never emitted autonomously)
  - `DelegationRequest`: `prompt: str`, `workspace_root: Path`, `mode: DelegationMode = DelegationMode.PLAN`, `target_paths: tuple[Path, ...] = ()`, `timeout_s: float = 120.0`, `session_id: str = "default"`, `critical: bool = False`
  - `DelegationResult`: `ok: bool`, `exit_code: int`, `mode: DelegationMode`, `safety_tier: SafetyTier`, `summary: str`, `events: tuple[dict[str, Any], ...]`, `pre_git_status: str`, `post_git_diff_stat: str`, `latency_ms: float`, `error_code: str | None = None`
- **Structured Exceptions (Zero Silent Catches):**
  - `VerificationCircuitOpenError` (`VERIFICATION_CIRCUIT_OPEN`)
  - `CriticUnavailableError` (`CRITIC_UNAVAILABLE` — raised/recorded when `TaskProfile.CRITIC` hits `RouterExhaustedError` or violates cross-provider independence)
  - `BridgeUnavailableError` (`BRIDGE_UNAVAILABLE` — `agy` binary missing or unexecutable)
  - `BridgeBusyError` (`BRIDGE_BUSY` — single-flight lock contention timeout)
  - `BridgeMemoryBudgetError` (`BRIDGE_MEMORY_BUDGET_EXCEEDED` — free headroom under `WATCHDOG_HARD_MB=500` `< SUSHI_AGY_MIN_FREE_MB`)
  - `BridgeSafetyError` (`BRIDGE_SAFETY_VIOLATION` — workspace escape or denied `RED` approval)
  - `BridgeTimeoutError` (`BRIDGE_TIMEOUT` — `--print-timeout` exceeded; triggers recursive `kill_proc_tree()`)

### 4-Stage Pipeline & Antigravity Bridge Sequence
```mermaid
sequenceDiagram
    participant Caller as Agent / Bridge Caller
    participant SG as SafetyGate
    participant VP as VerificationPipeline
    participant CR as LLMRouter (CRITIC)
    participant DB as MemoryStore + PWA/ntfy

    Caller->>SG: classify & approve (RED=120s human gate)
    loop Attempt 1..max (RED max=1, GREEN/YELLOW max=3)
        Caller->>VP: execute step + capture EvidenceBundle (Stage 1)
        VP->>VP: run DeterministicChecks (Stage 2)
        alt Stage 2 fails
            VP->>VP: record discrepancies & retry_hint
        else Stage 2 passes
            VP->>CR: complete(nonce-fenced evidence, TaskProfile.CRITIC) (Stage 3)
            alt RouterExhaustedError or malformed JSON
                VP-->>VP: fail closed (CRITIC_UNAVAILABLE / fail)
            else CriticVerdict == pass
                VP->>DB: insert verification_runs (status=passed)
                VP-->>Caller: VerificationResult(ok=True)
            end
        end
    end
    Note over VP,DB: Stage 4 Circuit Breaker trips (Attempt 3 or RED Attempt 1)
    VP->>DB: insert verification_runs + emit WS verification_failed
    opt critical=True or safety_tier == RED
        VP->>DB: send_urgent_alert (ntfy Priority 5)
    end
```

### SQLite Audit Table, WebSocket Event & `.env.example` Additions
- **`MemoryStore` (`src/sushi/core/memory.py`):** Adds `verification_runs` table (`id`, `task_id`, `session_id`, `safety_tier`, `attempts_used`, `status`, `critic_provider`, `critic_model`, `discrepancies_json`, `evidence_hash`, `created_at`) — written automatically without touching Tier-3 Markdown files (`memory.write_approval=True` preserved).
- **WebSocket Envelope (`src/sushi/server/app.py`):** Adds Server → Client event:
  - `{"type": "verification_failed", "task_id": "...", "session_id": "...", "status": "circuit_open"|"critic_unavailable", "attempts_used": 3, "safety_tier": "green"|"yellow"|"red", "discrepancies": [...], "escalated_ntfy": true|false}`
- **Phase 3 Environment Variables (`.env.example`):**
  - `SUSHI_MAX_VERIFICATION_ATTEMPTS=3` (already present; hard-capped `<= 3`)
  - `SUSHI_AGY_BIN=agy` (Antigravity CLI executable name/path; resolved via safe `PATH` lookup)
  - `SUSHI_AGY_TIMEOUT_S=120` (default per-task subprocess timeout)
  - `SUSHI_AGY_MIN_FREE_MB=150` (minimum RSS headroom required under `WATCHDOG_HARD_MB=500` before spawning `agy`)

---

## 11. Phase 4 Security Hardening, 72h Soak & Post-Core Polish Contracts

Per [ADR 008](docs/adr/008-phase4-security-soak-and-polish.md), Phase 4 hardens all runtime security boundaries, validates 72-hour RAM/stability resilience, ships the zero-build PWA Red-tier card and EliteBook mic calibration polish, and provides the minimal `deploy/byo-linux/` split bundle (`AgySdkBackend` benchmarking and unattended `/schedule` batch loops remain deferred to Phase 5).

### Security Hardening Boundaries
- **Central Secret Scrubber (`redact_secrets()` + Root `logging.Filter`):** Stdlib pattern + configured-secret (`len >= 8`) scrubber guarding logs, HTTP/WS errors, `urgent_alerts.py` topic URLs, `RouterExhaustedError`, and `MemoryStore` SQLite inserts/audit rows.
- **Canonical Windows Path-Jail & Child-Env Scrubbing:** Shared helper enforcing `PROTECTED_PATH_PREFIXES`, `..` normalization, UNC/`\\?\`/`\??\`, ADS `:`, trailing dots/spaces, Win32 reserved device names, symlinks, NTFS junctions, and `8.3` short-name handling across `body/safety.py`, `body/os_primitives.py` (`create_workspace_item` + `delete_workspace_item`), and `bridge/safety_guard.py`. Child processes spawned by `os_primitives.py`, `browser_harness.py`, and `cua_mcp.py` scrub `SUSHI_*` secrets and API keys while keeping `shell=False`.
- **ASGI Security Headers, CSWSH & POST CSRF:** Lightweight ASGI wrapper adds `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, strict local-only `Content-Security-Policy` (zero `'unsafe-inline'`), and `Cache-Control: no-store` on `/api/*`. Cookie-authenticated `/ws` upgrades require a matching `Origin` header (empty `Origin` permitted only for first-frame `{"type":"auth"}`), and state-changing `POST /api/*` routes validate `Origin`/`Referer` when present.

### Dual-Mode 72-Hour Soak & WAL Checkpointing
- **`MemoryStore` WAL Truncation:** Periodic bounded `PRAGMA wal_checkpoint(TRUNCATE)` when `-wal` exceeds `4 MB`.
- **Out-of-Process Soak (`scripts/soak_runner.py`):** Exercises zero-quota local paths (`/api/health`, `/ws` ping/reconnect churn, `< 50 ms` `FastPathRouter`, WAL churn, isolated temp Red-card deny/expire) with `60s` rotating JSONL telemetry (`rss_mb`, `vms_mb`, `db_mb`, `wal_mb`, `open_handles`, `asyncio_tasks`, `loop_lag_ms`) plus `--chaos-drill` (`500 MB` watchdog kill/recovery + `ntfy` Priority 5 + `PRAGMA integrity_check`).
- **Locked Pass Thresholds:** Steady RSS `<= 384 MB` (`< 500 MB` peak), linear slope `<= 0.5 MB/hr` (`<= 2.0 MB` accelerated), WAL `<= 8 MB` post-checkpoint, handles/tasks delta `<= +2`, event-loop lag `< 250 ms`, `100%` chaos recovery.

### PWA Red-Tier Cards, Mic Calibration & Split Bundle
- **Startup Orphan Sweep & PWA Card Contract (`src/sushi/server/`):** `create_app()` startup auto-expires stale non-`tier3_markdown_write` `pending_approvals` rows (whose in-memory `SafetyGate` waiter died on restart) while preserving `tier3_markdown_write` replay. Zero-build `index.html`/`styles.css`/`app.js`/`sw.js` (`sushi-pwa-shell-v3`) adds `GET /api/approvals` boot/SSE hydration, sticky `#approvals-tray`, live `120s` countdown, structured `details`, duplicate-click lock, and explicit `EXPIRED — FAIL-CLOSED` UI state, verified E2E via `/browser` (`Deny` / `Approve` / short-TTL `Expire`).
- **Config-Driven Mic Calibration (`config.py`, `clap_vad.py`):** Exposes `SUSHI_MIC_DEVICE` and `SUSHI_CLAP_*` (`PEAK_MIN=0.08`, `RMS_RATIO=5.0`, `MAX_DURATION_MS=140.0`, `MIN_GAP_MS=150.0`, `MAX_GAP_MS=750.0`, `COOLDOWN_S=2.0`), probes native `default_samplerate` cleanly with `resolved_device` before fallbacks (`np.interp`), keeps `VoiceWakeWorker` alive with backoff re-probing on mic loss, and emits `.env` recommendations in `sushi mic-test`.
- **Minimal BYO Linux Split Bundle (`deploy/byo-linux/`):** `sushi.service` (`MemoryMax=500M`, `Restart=on-failure`) + concise `README.md` for `SUSHI_MODE=split`.
- **Phase 4 Gate (`scripts/verify_phase4.py`):** Offline default checks (`NO_PROXY=127.0.0.1,localhost`, `trust_env=False`, `>= 85%` coverage, `ruff`, `mypy --strict`, zero `torch`, `< 50 ms` p99, live RSS `<= 384 MB`, adversarial security suite, accelerated soak) + optional `--live-soak` / `--browser-e2e`.

---

## 12. Phase 5 Headless Batch Pipeline, Hygiene, `AgySdkBackend` Gate & `AgentShield` Contracts

Per [ADR 009](docs/adr/009-headless-batch-pipeline-and-hygiene.md) and the Phase 5 addendum in [ADR 007](docs/adr/007-verification-loop-and-antigravity-bridge.md), Phase 5 closes the final milestone with bounded batch automation, automated harness/lessons budget hygiene, an empirically gated optional SDK benchmark, and `v1.0.0` release verification.

### Bounded Headless Batch Pipeline (`src/sushi/bridge/batch.py`, `uv run sushi batch`)
- **Target Contract (`prompts/batch_manifest.schema.json`):**
  - Manifest JSON: `{"batch_id": str, "base_ref": str, "max_targets": int, "targets": [{"id": str, "prompt_template": str, "target_paths": list[str], "verify_cmd": list[str], "json_schema_path": str, "mode": "plan"|"accept-edits"}]}`.
  - `verify_cmd` is validated against an allowlisted test/lint runner prefix (`uv run pytest`, `uv run ruff`, `uv run mypy`, `uv run python scripts/verify_*`, `npx vitest run`), executed with `shell=False` and `scrub_child_env()`.
  - Protected paths (`.env*`, `.git/`, `config/`, `skills/`, `.agents/`, `.claude/`, manifest path) are hard-blocked inside batch worktrees; unattended `RED`-tier targets fail closed.
- **Execution & 3-Strike Worktree Loop:**
  - Defaults to **1-target dry-run** (`--dry-run`) on Target 0; full execution requires `--confirm-batch`.
  - Runs each target inside `.sushi/worktrees/<batch-id>/<target-slug>` via `AgyCliBackend` (`SUSHI_AGY_AUTH_MODE=api_key`, `--sandbox`, pinned `--model`, `--print-timeout 15m` / `SUSHI_BATCH_TIMEOUT_S=900`, `--output-format json|stream-json --json-schema`).
  - Passing targets land sequentially on `batch/<batch-id>` (never `main`) and remove the temporary worktree. Failures retry up to 3 attempts via `--conversation <id>`; Strike 3 removes the worktree, appends a secret-redacted record to `.sushi/batch_logs/<batch-id>/failures.jsonl` (`batch_id`, `target_id`, `conversation_id`, `attempt`, `exit_code`, `error_code`, `soft_denials`, `stderr_tail`, `discrepancies`, `timestamp`), and advances (halting early on 3 consecutive infra/auth failures).
- **Phase 5 Typed Error Codes:**
  - `BatchSoftDenialError` (`BATCH_SOFT_DENIAL` — exit-code-`0` or structured soft-denial caught in `stderr`/stream events during batch execution)
  - `BatchMaxRetriesError` (`BATCH_MAX_RETRIES_EXCEEDED` — Strike-3 circuit breaker reached after `--conversation <id>` retries; triggers worktree removal + `failures.jsonl` append)
  - `SdkRssGateError` (`SDK_RSS_GATE_FAILED` — `AgySdkBackend` exceeded `<= 384 MB` live RSS or failed idle-delta justification; locks `AgyCliBackend` as default)

### Hygiene Cadence, `AgySdkBackend` Gate & `v1.0.0` `AgentShield` Audit
- **Hygiene & Budget (`prompts/hygiene/*.md`, `scripts/audit_harness_budget.py`):** Daily `/schedule` cleanup and weekly `/retro` ablation prompts strictly use `hygiene/<date>-<task>` PR branches (never `main`). `audit_harness_budget.py` enforces `<60`-line `AGENTS.md` + `CLAUDE.md` parity, `<20,000`-token budget, stale `.sushi/worktrees/` detection, and `lessons.md` `<= 200` lines / `<= 25 KB` (with older resolved entries archived to `docs/lessons_archive.md`).
- **`AgySdkBackend` (`src/sushi/bridge/sdk_backend.py`, `scripts/benchmark_agy_sdk.py`):** Optional `[project.optional-dependencies] agy-sdk` (`google-antigravity>=0.1.24`), selected by `SUSHI_AGY_BACKEND=cli|sdk` (default `cli`). Wraps `LocalAgentConfig(api_key=..., save_dir=...)` with Sushi's `validate_workspace_paths()` + `SafetyGate` inside `@hooks.pre_tool_call_decide`. Locked out automatically on `SDK_RSS_GATE_FAILED`.
- **`AgentShield` & `v1.0.0` Gate (`scripts/agentshield_audit.py`, `scripts/verify_phase5.py`):** Zero-dependency AST/secret/tracked-file/hook/budget check + MIT `LICENSE` + `README.md` v1.0.0 alignment + `pyproject.toml` `version = "1.0.0"` on Gate 6 closure.
- **Phase 5 Environment Variables (`.env.example`):** `SUSHI_AGY_BACKEND=cli`, `SUSHI_BATCH_TIMEOUT_S=900`.

---

## 13. Phase 6 Universal GUI, Tier 3 Cloud Vision, Verification Loop v2 & Night Watch Contracts

Per [ADR 010](docs/adr/010-universal-gui-vision-verification-v2-and-night-watch.md), Phase 6 extends `src/sushi/body/`, `src/sushi/core/router.py`, `src/sushi/verification/`, and `src/sushi/server/` while keeping `0.00 MB` idle RSS delta via lazy imports and lazy subprocess spawning.

### Module Layouts (`src/sushi/body/`, `src/sushi/verification/`, `src/sushi/core/`, `src/sushi/server/`)
```text
src/sushi/body/
├── vision_grounding.py   # VisionGroundingEngine: PrintWindow/mss capture, Per-Monitor v2 DPI mapping, privacy blocklist, verify-after-click
├── consent_overlay.py    # ConsentOverlay: pure ctypes Win32 WS_EX_LAYERED|TRANSPARENT|TOPMOST amber edge countdown (< 1 MB)
├── user_control.py       # UserControlMonitor: active-only 40 ms GetLastInputInfo/GetCursorPos/VK_ESCAPE takeover poll
├── night_watch.py        # NightWatchController: SetThreadExecutionState + try/finally ES_CONTINUOUS reset & LockWorkStation
├── proactive_monitor.py  # ProactiveMonitor: opt-in privacy-filtered clipboard traceback watcher + disk low-water check
├── cua_mcp.py            # Updated: windows-mcp --exclude-tools PowerShell,Registry + Cua synthetic cursor probe + Win32 SendInput fallback
└── watchdog.py           # Updated: 60s shutil.disk_usage() low-water alert hook

src/sushi/verification/
├── collectors.py         # Lazy openpyxl (.xlsx formula/error), pypdf (.pdf text), httpx (HTTP 200), sha256 directory diff collectors
├── critic.py             # Updated: Visual VLM Critic (before.png vs after.png, cross-provider guard, PASS|PATCH|ESCALATE)
├── escalation.py         # EscalationWaiter: 120s fail-closed asyncio.Event waiter for [Retry with Hint] / [Take Over] / [Abort]
├── models.py             # Updated: ImagePart, VisualCriticVerdict, EscalationTicket, CollectorEvidence
└── pipeline.py           # Updated: Attempt-3 Execution Pyramid tier-shift + EscalationWaiter + WS verification_escalated
```

### Typed Dataclasses, Protocols & Error Codes
- **Multimodal Router (`src/sushi/core/router.py`):**
  - `ImagePart(mime_type: Literal["image/png", "image/jpeg"], data_b64: str, detail: Literal["low", "high"] = "high")`
  - `ChatMessage(..., images: tuple[ImagePart, ...] = ())` — `_build_gemini_body()` emits `inlineData`; OpenRouter builder emits `image_url` (`data:...;base64,...`); `get_provider_capabilities()` enforces `supports_vision=True` (`gemini`, `openrouter` only).
- **Tier 3 Vision & Live UX (`src/sushi/body/`):**
  - `VisionTarget(x: int, y: int, width: int, height: int, confidence: float, label: str, monitor_id: int = 1, dpi_scale: float = 1.0)`
  - `VisionGroundingResult(ok: bool, target: VisionTarget | None, before_b64: str, after_b64: str | None, steps_used: int, verified_delta: bool)`
  - `ConsentOverlayProtocol` (`show(label: str, countdown_s: float) -> None`, `close() -> None`)
  - `UserControlEvent(reason: Literal["escape_key", "cursor_divergence", "keyboard_input", "pwa_takeover"], delta_px: float, timestamp: str)`
  - `NightWatchState(active: bool, started_at: str | None, lock_on_exit: bool, execution_state_set: bool)`
  - `ClipboardTracebackEvent(signature: str, excerpt: str, captured_at: str)` (always post-`redact_secrets()`, max 8 KB)
  - `DiskUsageStatus(path: str, free_mb: float, total_mb: float, low_water: bool)`
- **Verification Loop v2 (`src/sushi/verification/`):**
  - `VisualVerdictAction = Literal["PASS", "PATCH", "ESCALATE"]`
  - `VisualCriticVerdict(action: VisualVerdictAction, confidence: float, unmet_criteria: tuple[str, ...], weakest_assumptions: tuple[str, ...], retry_hint: str, critic_provider: str, critic_model: str)`
  - `EscalationTicket(ticket_id: str, task_id: str, session_id: str, reason: str, attempt: int, tier_level: int, unmet_criteria: tuple[str, ...], weakest_assumptions: tuple[str, ...], expires_at: str)`
- **Phase 6 Typed Errors:**
  - `VisionPrivacyBlockedError` (`VISION_PRIVACY_BLOCKED`)
  - `VisionStepLimitError` (`VISION_STEP_LIMIT_EXCEEDED`)
  - `VisionGroundingError` (`VISION_GROUNDING_FAILED`)
  - `UserControlInterruptError` (`USER_CONTROL_TAKEN`)
  - `EscalationTimeoutError` (`ESCALATION_TIMEOUT_FAIL_CLOSED`)
  - `NightWatchError` (`NIGHT_WATCH_FAILED`)

### WebSocket & HTTP Escalation Schemas (`src/sushi/server/app.py`, `app.js`)
- **Server → Client WS Events:**
  - `{"type": "verification_escalated", "ticket_id": str, "task_id": str, "session_id": str, "reason": str, "attempt": int, "tier_level": int, "unmet_criteria": list[str], "weakest_assumptions": list[str], "confidence": float, "ttl_s": float, "expires_at": str, "actions": ["retry_hint", "take_over", "abort"]}`
  - `{"type": "escalation_resolved", "ticket_id": str, "decision": "retry_hint" | "take_over" | "abort" | "expired"}`
  - `{"type": "user_control_changed", "state": "USER_CONTROL" | "AUTOMATED", "reason": str, "task_id": str}`
- **Client → Server WS + HTTP Fallback:**
  - WS: `{"type": "escalation_response", "ticket_id": str, "decision": "retry_hint" | "take_over" | "abort", "hint": str}`
  - HTTP: `POST /api/verifications/{ticket_id}/respond` (same cookie auth + CSRF `Origin`/`Referer` enforcement as `/api/approvals/{request_id}`).

### Async Lifecycle & Cleanup Guarantees
- **Zero-Leak Cleanup:** `EscalationWaiter.close()` wakes all pending `asyncio.Event` waiters fail-closed (`abort`) on `create_app()` lifespan shutdown; `ConsentOverlay` and `UserControlMonitor` run in bounded `try/finally` blocks guaranteeing Win32 HWND destruction and task cancellation on error/takeover.
- **Crash-Safe Power & Privacy Invariants:** `NightWatchController` sets `ES_CONTINUOUS | ES_SYSTEM_REQUIRED` (auto-cleared by Windows kernel on process death) and explicitly clears `ES_CONTINUOUS` + invokes `LockWorkStation()` (`shell=False`) in `finally`; `ProactiveMonitor` checks Windows clipboard privacy formats before reading and scrubs via `redact_secrets()` before pattern matching.
- **Phase 6 Environment Variables (`.env.example`):** `SUSHI_VISION_MAX_STEPS=5`, `SUSHI_AMBER_COUNTDOWN_S=3.0`, `SUSHI_NIGHT_WATCH_LOCK_ON_EXIT=true`, `SUSHI_CLIPBOARD_WATCH_ENABLED=false`, `SUSHI_DISK_LOW_MB=1024`.

---

## 14. Phase 7 Daily Jarvis Brain Contracts (`MCP Hub`, `Cron`, `Urgent Calls`, `Self-Learning`, `Privacy Guard`)

Per [ADR 011](docs/adr/011-mcp-hub-personal-cron-urgent-calls-self-learning-and-privacy.md), Phase 7 adds modular runtime subsystems under `src/sushi/mcp/`, `src/sushi/connectors/`, `src/sushi/scheduler/`, `src/sushi/learning/`, `src/sushi/core/privacy_guard.py`, and extensions to `channels/urgent_alerts.py`, `core/memory.py`, `core/router.py`, and `server/app.py` with `0.00 MB` idle RSS overhead when unconfigured.

### Module Structure (`src/sushi/`)
```text
src/sushi/mcp/
├── __init__.py           # Public exports (McpHub, McpServerSpec, McpToolDescriptor, ...)
├── hub.py                # Lazy stdio/HTTP McpHub, 60s idle reap, untrusted envelope wrapping
├── registry.py           # Deferred keyword/BM25 discover_mcp_tools() + schema token budget cap
└── os_mcp_server.py      # Thin FastMCP stdio server (sushi mcp-os) delegating to os_primitives.py + SafetyGate

src/sushi/connectors/
├── __init__.py
├── google_oauth.py       # Google OAuth2 Desktop PKCE + Windows Credential Manager (keyring/DPAPI) token store
├── gmail.py              # httpx Gmail adapter (strictly draft-only YELLOW default; send/delete RED)
├── calendar.py           # httpx Google Calendar read/event adapter
├── github_cli.py         # gh CLI wrapper (shell=False, scrub_child_env(), read-only/PR-draft default)
└── canva.py              # Lazy Canva HTTP/OAuth MCP adapter (disabled when unconfigured)

src/sushi/scheduler/
├── __init__.py
├── personal_cron.py      # PersonalCronEngine: SQLite cron_jobs, NL schedules, TELOS Drift Audit, 4h catch-up policy
├── morning_brief.py      # 8:30 AM Daily Morning Brief assembler (Calendar + Gmail + pending tasks)
└── local_triggers.py     # LocalTriggerEngine: 1–5 min Gmail/Calendar polling, spam/newsletter rules, 7-min reply buffer

src/sushi/learning/
├── __init__.py
├── skill_scanner.py      # Static skill security scanner (shell/network/secret/injection checks + <1024 desc + negative triggers)
└── skill_distiller.py    # SkillDistiller: Stage-3 PASS hook (>=2 steps/repeats) -> skill_drafts -> Red SafetyGate -> skills/ + git

src/sushi/core/
├── privacy_guard.py      # PrivacyRouterGuard: regex + Shannon entropy + [private] classifier -> Azure Foundry / fail-closed
├── router.py             # Updated: Azure AI Foundry + Cloudflare Workers AI privacy adapters + PrivacyRouterGuard pre-dispatch check
└── memory.py             # Updated: 3-layer search/timeline/get_observations + MEMORY.md (2,200) & USER.md (1,375) char caps
```

### SQLite Schema Migrations (`src/sushi/core/memory.py`)
1. **`cron_jobs`:** `job_id TEXT PRIMARY KEY`, `name TEXT NOT NULL`, `cron_expr TEXT NOT NULL`, `prompt TEXT NOT NULL`, `catch_up_missed INTEGER NOT NULL DEFAULT 0`, `enabled INTEGER NOT NULL DEFAULT 1`, `last_run_at TEXT`, `next_run_at TEXT NOT NULL`, `last_status TEXT`, `created_at TEXT NOT NULL`.
2. **`trigger_rules` & `trigger_queue`:**
   - `trigger_rules`: `rule_id TEXT PRIMARY KEY`, `source TEXT NOT NULL` (`gmail` | `calendar` | `webhook`), `match_json TEXT NOT NULL`, `action TEXT NOT NULL` (`quarantine_spam` | `label_newsletter` | `draft_reply`), `buffer_minutes INTEGER NOT NULL DEFAULT 0`, `enabled INTEGER NOT NULL DEFAULT 1`.
   - `trigger_queue`: `item_id TEXT PRIMARY KEY`, `source_msg_id TEXT UNIQUE NOT NULL`, `rule_id TEXT NOT NULL`, `draft_payload_json TEXT NOT NULL`, `ready_at TEXT NOT NULL`, `status TEXT NOT NULL` (`buffered` | `ready` | `dispatched` | `cancelled`), `created_at TEXT NOT NULL`.
3. **`skill_drafts` (paired with `pending_approvals`):** `draft_id TEXT PRIMARY KEY`, `skill_name TEXT NOT NULL`, `skill_path TEXT NOT NULL`, `description TEXT NOT NULL`, `content_md TEXT NOT NULL`, `scan_passed INTEGER NOT NULL`, `scan_findings_json TEXT NOT NULL`, `approval_request_id TEXT`, `status TEXT NOT NULL` (`pending` | `approved` | `denied` | `rejected_scan`), `created_at TEXT NOT NULL`.
4. **`urgent_call_log`:** `call_id TEXT PRIMARY KEY`, `alert_id TEXT NOT NULL`, `tier TEXT NOT NULL` (`ntfy` | `callmebot` | `twilio`), `status TEXT NOT NULL` (`sent` | `acknowledged` | `escalated` | `blocked_cap` | `failed`), `provider_sid TEXT`, `created_at TEXT NOT NULL`.
5. **`memory_observations` + `memory_observations_fts`:** `obs_id INTEGER PRIMARY KEY AUTOINCREMENT`, `session_id TEXT NOT NULL`, `kind TEXT NOT NULL` (`tool` | `verification` | `fact` | `decision`), `title TEXT NOT NULL`, `summary TEXT NOT NULL`, `full_text TEXT NOT NULL`, `token_est INTEGER NOT NULL`, `created_at TEXT NOT NULL` (with FTS5 virtual table + insert/delete triggers for 3-layer `search` → `timeline` → `get_observations`).

### Protocols, REST & WebSocket Schemas
- **Protocols:**
  - `McpTransportProtocol` (`call_tool(server, name, args) -> str`, `list_tools(server) -> list[McpToolDescriptor]`, `aclose() -> None`)
  - `TokenStoreProtocol` (`get_token(service, account) -> str | None`, `set_token(service, account, secret) -> None`, `delete_token(service, account) -> None`)
  - `CallChannelProtocol` (`dispatch(alert_id, title, message) -> CallAttemptResult`)
- **New REST Endpoints (`src/sushi/server/app.py`):**
  - `POST /api/webhooks/local-trigger`: Loopback + constant-time `X-Sushi-Trigger-Secret` / `X-Sushi-Trigger-Signature` validation; accepts `{source, event_type, payload}` wrapped in `<untrusted_evidence nonce="...">` and routes to `LocalTriggerEngine`.
  - `POST /api/alerts/{alert_id}/ack`: Cookie/CSRF-authenticated acknowledgment cancelling pending `60s` Tier 2 Twilio escalation.
  - `POST /api/twilio/twiml` & `POST /api/twilio/gather`: Validated strictly via `X-Twilio-Signature` HMAC-SHA1 against `TWILIO_AUTH_TOKEN`; emits TwiML `<Say>`/`<Gather numDigits="1">` and records `acknowledged` in `urgent_call_log`.
- **New WebSocket Events:**
  - `{"type": "privacy_blocked", "session_id": str, "categories": list[str], "redacted_preview": str, "actions": ["retry_redacted", "cancel"]}`
  - `{"type": "skill_draft_proposed", "draft_id": str, "request_id": str, "skill_name": str, "description": str, "scan_passed": bool}`
  - `{"type": "urgent_call_status", "alert_id": str, "tier": "ntfy"|"callmebot"|"twilio", "status": str}`

### Async Lifecycle & Shutdown Cleanup (`server/app.py` `lifespan`)
- On startup: initializes `McpHub` (`0` spawned servers), `PersonalCronEngine`, `LocalTriggerEngine` (inactive if OAuth unconfigured), and `UrgentCallCascade`.
- On shutdown (`try/finally`): cancels cron/trigger background tasks (`await asyncio.gather(..., return_exceptions=True)`), cancels any active `60s` Twilio escalation timers, and calls `await mcp_hub.aclose()` to terminate all lazy child MCP process trees deterministically.

---

## 15. Phase 8 Native Desktop Presence, Realtime Voice & Chrome/Edge MV3 Side-Panel Contracts

Per [ADR 012](docs/adr/012-native-desktop-presence-realtime-voice-and-sidepanel.md), Phase 8 adds `src/sushi/presence/`, extends `src/sushi/voice/` and `src/sushi/server/`, and ships `extensions/sushi-sidepanel/` while enforcing `<= 384 MB` integrated RSS (`500 MB` hard cap), `< 50 ms` fast-path p99, zero `torch`, and Anti-ThisBash Red-tier isolation.

### Module Layout (`src/sushi/presence/`, `src/sushi/voice/`, `extensions/sushi-sidepanel/`)
```text
src/sushi/presence/
├── __init__.py           # Public exports (TrayController, PresencePill, PresenceState, NativeRedModal)
├── dpi_and_dll.py        # Per-Monitor v2 DPI init + Win11 25H2 os.add_dll_directory() & onnxruntime.dll preflight
├── tray.py               # TrayController: Shell_NotifyIconW, TaskbarCreated recovery, menu actions, 6-digit pairing UI
├── pill.py               # PresencePill: pure ctypes UpdateLayeredWindow BGRA pill + WS_EX_NOACTIVATE + native EDIT bar
└── red_modal.py          # Native Windows 11 Session 1 SafetyTier.RED topmost modal (Approve/Deny, unreachable from DOM)

src/sushi/voice/
├── audio_bus.py          # AudioBus & miniaudio PlaybackDevice output + <30 ms BargeInEvent ring-buffer flush
├── wakeword.py           # WakeWordEngine: zero-sklearn 3-stage ONNX runner (melspectrogram -> embedding -> hey_sushi.onnx)
├── reaper.py             # IdleModelReaper: mutual-exclusion STT<->TTS manager + 60-90s idle worker termination
├── stt_engine.py         # OfflineSttEngine client + stt_worker.py ephemeral subprocess (faster-whisper tiny.en INT8)
├── tts_engine.py         # LocalTtsEngine client + tts_worker.py ephemeral subprocess (piper-tts / optional kokoro-onnx)
├── live_session.py       # LiveVoiceSession: google-genai gemini-3.8-live WSS, anti-echo VAD, SafetyGate tools, 1 FPS share
├── clap_vad.py           # Updated: VoiceWakeWorker delegates mic stream & SileroVadGate upstream gating into AudioBus
└── wispr_bridge.py       # Updated: replaces _EphemeralTkCapturePill with PresencePill native EDIT + wispr->groq->local_whisper

extensions/sushi-sidepanel/
├── manifest.json         # MV3 minimal perms ["sidePanel","activeTab","scripting","storage"], pinned key, default_path
├── service-worker.js     # setPanelBehavior({openPanelOnActionClick:true}), isolated-world DOM scrubber, origin tracking
├── sidepanel.html        # Zero-build UI shell (strict CSP script-src 'self', connect-src http/ws://127.0.0.1:8090)
├── sidepanel.css         # Compact Green/Amber/Red status, 4s Amber countdown bar, Phase 6 escalation & Read-Only Red cards
└── sidepanel.js          # chrome.storage.local Bearer/WS-auth client, safe textContent DOM renderer, SidePanelBridge events
```

### Protocols, Dataclasses & Typed Errors
- **Protocols (`typing.Protocol`):**
  - `TrayControllerProtocol`: `start() -> None`, `stop() -> None`, `set_state(state: PresenceState, detail: str = "") -> None`, `show_pairing_code(code: str, ttl_s: float) -> None`, `show_alert(title: str, message: str) -> None`.
  - `PresencePillProtocol`: `show_state(state: PresenceState, label: str = "") -> None`, `request_dictation_focus(timeout_s: float) -> str`, `hide_input() -> None`, `close() -> None`.
  - `AudioBusProtocol`: `subscribe_mic(consumer: str) -> AsyncIterator[bytes]`, `set_mode(mode: AudioBusMode) -> None`, `play_pcm(chunks: AsyncIterator[bytes], *, sample_rate: int, cancel_event: asyncio.Event) -> None`, `trigger_barge_in(reason: str) -> BargeInEvent`.
  - `WakeWordEngineProtocol`: `process_speech_pcm(pcm_int16: bytes) -> WakeDetection | None`, `is_model_loaded: bool`.
  - `OfflineSttEngineProtocol`: `transcribe(wav_bytes: bytes, *, language: str = "en") -> str`, `unload() -> None`.
  - `LocalTtsEngineProtocol`: `synthesize_stream(text: str, *, cancel_event: asyncio.Event) -> AsyncIterator[PcmChunk]`, `unload() -> None`.
  - `LiveVoiceSessionProtocol`: `start(config: LiveSessionConfig) -> None`, `stop() -> None`, `set_screen_share(enabled: bool) -> None`, `interrupt() -> None`.
  - `SidePanelBridgeProtocol`: `dispatch_dom_context(tab_id: int, url: str, envelope: str) -> None`, `execute_amber_action(action: AmberBrowserAction) -> ToolCallOutcome`.
- **Dataclasses & Enums:**
  - `PresenceState(StrEnum)`: `IDLE`, `LISTENING`, `THINKING`, `SPEAKING`, `APPROVAL_NEEDED`, `OFFLINE_ERROR`.
  - `AudioBusMode(StrEnum)`: `PASSIVE_WAKE`, `ACTIVE_STT`, `GEMINI_LIVE`, `MUTED`.
  - `BargeInEvent(reason: Literal["vad_speech", "double_clap", "hotkey", "pill_stop"], timestamp: float, flushed_ms: float)`.
  - `PairingTicket(code: str, expires_at: str, attempts: int)` (6-digit code, `120s` TTL, `5`-attempt lockout via `IPRateLimiter`).
  - `SidePanelDomPayload(tab_id: int, origin: str, url: str, title: str, text_excerpt: str, truncated: bool)` (max `16,384` chars).
- **Phase 8 Typed Errors:**
  - `OrtShadowingError` (`WIN11_ORT_DLL_SHADOWED`)
  - `SpeechWorkerError` (`SPEECH_WORKER_FAILED`)
  - `LiveVoiceError` (`GEMINI_LIVE_UNAVAILABLE`)
  - `SidePanelOriginError` (`SIDEPANEL_ORIGIN_FORBIDDEN`)
  - `ThisBashApprovalRejectedError` (`RED_APPROVAL_BROWSER_FORBIDDEN` — HTTP `403` when `chrome-extension://` attempts Red `[Approve]`)

### REST & WebSocket API Contracts (`src/sushi/server/app.py`, `127.0.0.1:8090`)
- **Transport & Security Invariants:**
  - **Host Check:** Reject any HTTP/WS request where `Host` != `127.0.0.1:8090` (unless `SUSHI_MODE=hybrid` trusted Funnel host) with `403`.
  - **Auth Strategy:** Loopback extension requests authenticate with `Authorization: Bearer <SUSHI_APP_SECRET>` on HTTP and first-frame `{"type": "auth", "secret": "<SUSHI_APP_SECRET>"}` on `/ws` (zero cookies, zero query-string secrets). `Origin` must match `chrome-extension://<SUSHI_EXTENSION_ID>` when `Origin` carries `chrome-extension://`.
  - **Anti-ThisBash Gate:** `POST /api/approvals/{request_id}` and WS `approval_response` with `decision="approve"` check request origin/client-plane: any `chrome-extension://` caller receives `403` / `RED_APPROVAL_BROWSER_FORBIDDEN` (`"deny"` remains allowed).
- **New/Extended REST Endpoints:**
  - `POST /api/presence/pair/claim`: Unauthenticated loopback-only (`127.0.0.1` + valid `chrome-extension://` Origin + `IPRateLimiter`) endpoint accepting `{"code": "123456"}` → returns `{"secret": str, "extension_id": str}` once, immediately invalidating the pairing code.
  - `GET /api/presence/status` (Bearer/Cookie): Returns `{"state": PresenceState, "wake_enabled": bool, "hey_sushi_loaded": bool, "live_voice_active": bool, "screen_share_active": bool, "tts_muted": bool, "active_speech_worker": "none"|"stt"|"tts", "tree_rss_mb": float}`.
  - `POST /api/presence/action` (Bearer/Cookie): Accepts `{"action": "toggle_wake"|"toggle_live"|"toggle_screen_share"|"mute_tts"|"stop_speaking"}` → returns updated status (`screen_share` requires explicit user gesture; auto-refused if `[private]`).
  - `POST /api/sidepanel/context` (Bearer): Accepts `SidePanelDomPayload`, scrubs/truncates to `16 KB`, wraps in `<untrusted_dom nonce="...">`, checks `PrivacyRouterGuard`, and attaches to session turn context (`200` `{"context_id": str, "nonce": str, "bytes": int}`).
  - `POST /api/sidepanel/amber` (Bearer): Accepts `{"tab_id": int, "origin": str, "url": str, "action": str, "args": dict, "user_trusted": bool}` — rejects if `user_trusted != True` (`400`) or target matches password/payment/auth form (`403`); starts `4s` abortable countdown before Tier 1/extension execution.
- **New WebSocket Events (`Server -> Client` & `Client -> Server`):**
  - Server → Client:
    - `{"type": "presence_state", "state": PresenceState, "detail": str, "live_voice": bool, "screen_share": bool}`
    - `{"type": "live_voice_transcript", "role": "user"|"assistant", "text": str, "final": bool}`
    - `{"type": "barge_in", "reason": str, "flushed_ms": float}`
    - `{"type": "sidepanel_amber_countdown", "action_id": str, "tab_id": int, "origin": str, "summary": str, "countdown_s": 4.0}`
    - `{"type": "approval_request", ..., "browser_approve_allowed": false}` (when originating from/viewed in Side-Panel)
  - Client → Server:
    - `{"type": "live_voice_control", "action": "start"|"stop"|"barge_in"|"screen_share_on"|"screen_share_off"}`
    - `{"type": "sidepanel_amber_cancel", "action_id": str}`

### State Machines

```text
1. Floating PresencePill Focus & Visual State
   [IDLE (WS_EX_NOACTIVATE)]
     ├── wake / hotkey / mic onset ──> [LISTENING (amber/cyan glow, NOACTIVATE)]
     │      ├── wispr mode or "Type/Ask" click ──> [INPUT_ACTIVE (clear NOACTIVATE, AttachThreadInput, Win32 EDIT)]
     │      │      └── Enter / Esc / blur ──> restore WS_EX_NOACTIVATE ──> [THINKING / IDLE]
     │      └── speech captured / Live turn ──> [THINKING (NOACTIVATE)]
     ├── TTS or Gemini Live 24kHz audio ──> [SPEAKING (NOACTIVATE, click = BargeInEvent)]
     ├── SafetyTier.RED triggered ──> [APPROVAL_NEEDED (spawns Native Red Modal)]
     └── ORT/network fatal error ──> [OFFLINE_ERROR]

2. Unified AudioBus & Mutually Exclusive Speech Workers
   [PASSIVE_WAKE: sounddevice 16kHz -> DoubleClap + RMS + SileroVAD (512)]
     │  (SileroVAD prob >= 0.5 -> flush 1.5s pre-roll -> WakeWordEngine 1280)
     ├── "Hey Sushi" / Double-Clap (offline/wispr/groq) ──> [ACTIVE_STT]
     │      ├── IdleModelReaper.kill("tts") if alive
     │      └── spawn stt_worker.py (faster-whisper tiny.en) -> FastPathRouter / LLMRouter
     │            └── reply ready -> IdleModelReaper.kill("stt") -> spawn tts_worker.py (piper) -> miniaudio
     └── User toggles Live Voice ──> [GEMINI_LIVE]
            └── IdleModelReaper.kill_all() (0 MB offline STT/TTS) -> LiveVoiceSession

3. Gemini 3.8 Live Barge-In & SafetyGate Tool Loop
   [LIVE_STREAMING: 16kHz PCM -> Gemini 3.8 Live WSS]
     ├── SUSHI_LIVE_DUPLEX=false: mic muted while miniaudio plays 24kHz; hotkey/Pill Stop/clap -> BargeInEvent
     ├── SUSHI_LIVE_DUPLEX=true: local SileroVadGate speech onset -> BargeInEvent -> flush miniaudio + client turn interrupt
     ├── function_call received -> DesktopToolDispatcher -> SafetyGate:
     │      ├── GREEN / YELLOW -> execute WHEN_IDLE -> send FunctionResponse
     │      └── RED -> pause FunctionResponse -> Native Windows Red Modal (120s TTL) -> Approve/Deny -> FunctionResponse
     └── 429 / 1007 / GoAway -> session_resumption or summary re-seed -> on fatal fail -> fallback to ACTIVE_STT + LocalTTS
```

### Phase 8 Environment Variables (`.env.example` Additions)
- `SUSHI_TRAY_ENABLED=true`, `SUSHI_PILL_HOTKEY=ctrl+alt+s`, `SUSHI_EXTENSION_ID=`
- `SUSHI_WAKEWORD_MODEL=data/models/hey_sushi.onnx`, `SUSHI_SPEECH_IDLE_TTL_S=75.0`
- `SUSHI_TTS_BACKEND=piper`, `SUSHI_PIPER_VOICE=en_US-lessac-low`
- `SUSHI_LIVE_MODEL=gemini-3.8-live`, `SUSHI_LIVE_DUPLEX=false`, `SUSHI_LIVE_SCREEN_FPS=1.0`

---

## 16. Phase 9 Cross-App Orchestra, Roster, Inbox, Opt-In Add-Ons & OWASP AST10 Contracts

Per [ADR 012 (Phase 9)](docs/adr/012-cross-app-orchestra-roster-addons-and-v1-release.md), Phase 9 completes `v1.0.0` GA with `src/sushi/orchestra/`, `src/sushi/roster/`, `src/sushi/inbox/`, `src/sushi/addons/`, `scripts/eval_3way_race.py`, `scripts/audit_agentshield.py`, and `scripts/verify_phase9.py` while keeping `0.00 MB` idle RSS delta for disabled add-ons, `< 50 ms` fast-path latency, `<= 384 MB` live RSS (`500 MB` hard cap), zero `torch`/`mediapipe`/Baileys, and `AGENTS.md` strictly `< 60` lines.

### Module Layout (`src/sushi/`)
```text
src/sushi/orchestra/
├── __init__.py       # Public exports (OrchestraEngine, OrchestraRunState, OrchestraStage, ...)
├── models.py         # Pydantic/dataclass contracts, OrchestraError subclasses
├── research.py       # ResearchBackendProtocol: gemini-api CLI -> google-genai Interactions -> attach-only CDP
├── visual_qa.py      # VisualQaProtocol: before/after screenshot QA with cross-provider critic enforcement
├── scaffold.py       # Path-jailed 7-file workspace generator (YELLOW new / RED overwrite)
└── engine.py         # Resumable SQLite state machine, single-flight lock, RSS guard, 3-attempt breaker

src/sushi/roster/
├── __init__.py       # Public exports (RosterRunner, RosterProfile, DirectoryWriteLockManager, ...)
├── profiles.py       # Immutable 5-profile registry (researcher, architect, coder, reviewer, ops)
├── locks.py          # Sorted canonical directory write locks (asyncio.Lock + advisory lockfile)
└── runner.py         # Single-harness flat non-recursive runner (max_steps <= 10, clean-context reviewer)

src/sushi/inbox/
├── __init__.py       # Public exports (InboxService, InboxTransportProtocol, InboundEmail, ...)
├── transports.py     # GmailApiInboxBackend (account="agent_inbox"), ImapSmtpInboxBackend, opt-in Mailgun
└── service.py        # <untrusted_email nonce="..."> fencing, PrivacyRouterGuard, sender allowlist, 200-row triage

src/sushi/addons/
├── __init__.py       # Strictly lazy exports (0.00 MB idle when unconfigured)
├── split_rpc.py      # SUSHI_MODE=split Tailscale peer + HMAC-SHA256 RPC server/client + split_outbox fallback
├── whatsapp.py       # Route 1 (WhatsApp Agent Platform long-poll) + Route 2 (Meta Cloud API HMAC + Red buttons)
├── webcam_gestures.py# Ephemeral gesture_worker.py supervisor (180s auto-shutoff, BargeInEvent / YELLOW scroll)
└── gesture_worker.py # Isolated opencv-python-headless CAP_DSHOW 8-10 FPS optical-flow worker (zero disk/net)
```

### Typed Pydantic / Protocol Contracts & Error Codes
- **Cross-App Orchestra (`src/sushi/orchestra/models.py`):**
  - `OrchestraStage(StrEnum)`: `"research" | "awaiting_grill" | "scaffold" | "build" | "visual_qa" | "completed" | "circuit_open" | "failed"`
  - `ResearchBackendProtocol`: `async def run_research(self, goal: str, *, workspace_root: Path, timeout_s: float) -> ResearchArtifact`
  - `VisualQaProtocol`: `async def evaluate_visual_diff(self, before_path: Path, after_path: Path, *, goal: str, generator_provider: str, dom_excerpt: str = "") -> VisualCriticVerdict`
  - `OrchestraRequest(BaseModel)`: `goal: str`, `workspace_root: Path`, `session_id: str = "default"`, `critical: bool = False`, `max_attempts: int = 3` (`1..3`), `allow_cdp_fallback: bool = False`
  - `OrchestraRunState(BaseModel)`: `run_id: str`, `session_id: str`, `goal: str`, `workspace_root: str`, `stage: OrchestraStage`, `status: str`, `attempt: int`, `max_attempts: int`, `research_summary: str`, `grill_questions: list[GrillQuestion]`, `grill_answers: dict[str, str]`, `scaffold_paths: list[str]`, `before_png_path: str | None`, `after_png_path: str | None`, `error_code: str | None`
  - **Typed Errors:** `ORCHESTRA_BUSY` (`409`), `ORCHESTRA_RESEARCH_FAILED`, `ORCHESTRA_SCAFFOLD_VIOLATION`, `ORCHESTRA_CIRCUIT_OPEN`, `ORCHESTRA_INVALID_STATE` (`409`).
- **Multi-Bot Teammate Roster (`src/sushi/roster/profiles.py`):**
  - `RosterProfile(BaseModel, frozen=True)`: `name: Literal["researcher", "architect", "coder", "reviewer", "ops"]`, `allowed_tools: tuple[str, ...]`, `model_tier: TaskProfile`, `write_paths: tuple[str, ...]`, `read_only: bool`, `max_tokens: int` (`1..32768`), `clean_context: bool = False`.
  - **Typed Errors:** `ROSTER_TOOL_FORBIDDEN`, `ROSTER_WRITE_FORBIDDEN`, `ROSTER_WRITE_LOCK_TIMEOUT`, `ROSTER_STEP_LIMIT_EXCEEDED`, `ROSTER_ISOLATION_VIOLATION`.
- **Dedicated Agent Inbox (`src/sushi/inbox/`):**
  - `InboxTransportProtocol`: `fetch_unread(limit: int = 20) -> list[InboundEmail]`, `mark_triaged(message_id: str, *, label: str, mark_seen: bool) -> None`, `create_draft(to: str, subject: str, body: str, *, thread_id: str | None = None) -> DraftRef`, `send_email(to: str, subject: str, body: str, *, thread_id: str | None = None) -> SendRef`, `aclose() -> None`.
  - **Typed Errors:** `INBOX_UNCONFIGURED`, `INBOX_AUTH_FAILED`, `INBOX_SENDER_UNTRUSTED`, `INBOX_PRIVACY_BLOCKED`, `INBOX_MAILGUN_SIGNATURE_INVALID` (`401`/`403`).
- **Opt-In Add-Ons (`src/sushi/addons/`):**
  - `SplitRpcMethod(StrEnum)`: `"health" | "fast_path" | "os_exec" | "browser_action" | "cua_action" | "vision_inspect" | "orchestra_run" | "roster_run" | "approval_poll"`
  - `SplitRpcRequest(BaseModel)`: `request_id: str`, `method: SplitRpcMethod`, `params: dict[str, Any]`, `session_id: str = "default"`, `idempotency_key: str`
  - `SplitRpcResponse(BaseModel)`: `ok: bool`, `request_id: str`, `result: Any = None`, `error_code: str | None = None`, `safety_tier: SafetyTier = SafetyTier.GREEN`
  - `WhatsAppTransportProtocol`: `poll_outbound() -> list[WhatsAppInboundEvent]`, `send_text(to_e164: str, body: str) -> str`, `send_approval_buttons(to_e164: str, request_id: str, summary: str) -> str`
  - `GestureType(StrEnum)`: `"stop" | "scroll_up" | "scroll_down"`
  - `GestureProtocol`: `start(timeout_s: float = 180.0) -> None`, `stop() -> None`, `is_active: bool`
  - **Typed Errors:** `SPLIT_AUTH_FAILED` (`401`/`403`), `SPLIT_METHOD_FORBIDDEN` (`403`), `SPLIT_BODY_OFFLINE` (`503`), `SPLIT_OUTBOX_FULL` (`429`), `WHATSAPP_SIGNATURE_INVALID` (`403`), `WHATSAPP_SENDER_FORBIDDEN` (`403`), `WHATSAPP_ROUTE_UNAVAILABLE`, `GESTURE_DEPENDENCY_MISSING`, `GESTURE_CAMERA_UNAVAILABLE`, `GESTURE_TIMEOUT_SHUTOFF`.

### SQLite Migrations (`src/sushi/core/memory.py`)
1. **`orchestra_runs`:** `run_id TEXT PRIMARY KEY`, `session_id TEXT NOT NULL`, `goal TEXT NOT NULL`, `workspace_root TEXT NOT NULL`, `stage TEXT NOT NULL`, `status TEXT NOT NULL`, `attempt INTEGER NOT NULL DEFAULT 1`, `max_attempts INTEGER NOT NULL DEFAULT 3`, `research_summary TEXT NOT NULL DEFAULT ''`, `grill_questions_json TEXT NOT NULL DEFAULT '[]'`, `grill_answers_json TEXT NOT NULL DEFAULT '{}'`, `scaffold_paths_json TEXT NOT NULL DEFAULT '[]'`, `before_png_path TEXT`, `after_png_path TEXT`, `error_code TEXT`, `lease_expires_at TEXT`, `created_at TEXT NOT NULL`, `updated_at TEXT NOT NULL`.
2. **`orchestra_steps`:** `step_id INTEGER PRIMARY KEY AUTOINCREMENT`, `run_id TEXT NOT NULL`, `attempt INTEGER NOT NULL`, `stage TEXT NOT NULL`, `status TEXT NOT NULL`, `summary TEXT NOT NULL`, `artifact_path TEXT`, `created_at TEXT NOT NULL`, `FOREIGN KEY(run_id) REFERENCES orchestra_runs(run_id)`.
3. **`inbox_triage` (capped at `200` latest rows):** `triage_id TEXT PRIMARY KEY`, `message_id TEXT UNIQUE NOT NULL`, `sender TEXT NOT NULL`, `subject_redacted TEXT NOT NULL`, `classification TEXT NOT NULL`, `privacy_blocked INTEGER NOT NULL DEFAULT 0`, `draft_id TEXT`, `created_at TEXT NOT NULL`.
4. **`split_outbox` (capped at `50` pending rows, `24h` TTL):** `item_id TEXT PRIMARY KEY`, `idempotency_key TEXT UNIQUE NOT NULL`, `method TEXT NOT NULL`, `params_json TEXT NOT NULL`, `safety_tier TEXT NOT NULL`, `status TEXT NOT NULL`, `created_at TEXT NOT NULL`, `expires_at TEXT NOT NULL`.

### REST & WebSocket API Contracts (`src/sushi/server/app.py`)
- **Orchestra:**
  - `POST /api/orchestra/runs` (`201`, cookie/Bearer + CSRF Origin, optional `Idempotency-Key`) → starts run, returns `OrchestraRunState`.
  - `GET /api/orchestra/runs/{run_id}` (`200` | `404`) → returns `OrchestraRunState`.
  - `POST /api/orchestra/runs/{run_id}/resume` (`200` | `409`) → supplies `{"answers": {...}}` for `AWAITING_GRILL`.
  - WS events: `orchestra_stage_changed`, `orchestra_grill_prompt`, `orchestra_completed`, `orchestra_circuit_open`.
- **Inbox & Webhooks:**
  - `POST /api/webhooks/mailgun` (`401`/`403` invalid HMAC, `200` accepted) — active only when `MAILGUN_WEBHOOK_SIGNING_KEY` is configured.
  - `GET /api/webhooks/whatsapp` (`hub.verify_token` challenge) & `POST /api/webhooks/whatsapp` (raw-byte `X-Hub-Signature-256` `hmac.compare_digest` before JSON parse, `WHATSAPP_ALLOWED_NUMBERS`, `wamid` dedup, interactive `[Approve]`/`[Deny]` resolution bound to `pending_approvals.request_id`).
- **Split-Mode Tailscale RPC:**
  - `POST /api/split/rpc` (`401`/`403` on non-tailnet/non-loopback peer or invalid/replayed `X-Sushi-Origin-*` `SUSHI_SPLIT_SECRET` signature, `200` `SplitRpcResponse`; local `SafetyGate` invoked for all side effects).

### `skills-lock.json` v2 AST10 Schema & Phase 9 State Machines
```json
{
  "version": 2,
  "skills": {
    "<skill-slug>": {
      "source": "local|anthropics/skills",
      "sourceType": "local|github|learned",
      "commit": "<git-sha-or-local>",
      "skillPath": "<repo-relative-path>/SKILL.md",
      "computedHash": "<sha256-hex-of-SKILL.md>",
      "filesSha256": { "<rel-path>": "<sha256-hex>" },
      "ast10Tier": "green|yellow|red",
      "pinnedAt": "<iso8601-utc>"
    }
  }
}
```

```text
1. Cross-App Orchestra State Machine
   [RESEARCH] --> [AWAITING_GRILL (paused in SQLite; WS/CLI resume)]
                     └── answers submitted --> [SCAFFOLD (YELLOW new / RED overwrite)]
                                                  └── [BUILD (AgyCliBackend single-flight + RSS >= 150MB)]
                                                         └── [VISUAL_QA (cross-provider before/after PNG)]
                                                               ├── PASS --> [COMPLETED]
                                                               └── FAIL (attempt < 3, non-RED) --> [BUILD]
                                                               └── FAIL (attempt == 3 or RED) --> [CIRCUIT_OPEN]

2. Ephemeral On-Demand Webcam Gesture Subprocess
   [IDLE (0 MB, camera closed)]
     └── explicit voice/command trigger --> [ACTIVE_GESTURE_WORKER (CAP_DSHOW, 320x240, 8-10 FPS)]
           ├── stop gesture --> BargeInEvent(reason="gesture_stop") [GREEN]
           ├── vertical optical flow --> 400ms debounced scroll [YELLOW] (paused on USER_CONTROL / sensitive window)
           └── stop command / error / 180s timer --> finally: cap.release() + zero RAM + kill_proc_tree() --> [IDLE (0 MB)]
```

### Phase 9 Environment Variables (`.env.example` Spec)
- Orchestra: `SUSHI_ORCHESTRA_MAX_ATTEMPTS=3`, `SUSHI_ORCHESTRA_RESEARCH_BACKEND=auto`
- Dedicated Inbox: `SUSHI_INBOX_ENABLED=false`, `SUSHI_INBOX_EMAIL=`, `SUSHI_INBOX_TRANSPORT=auto`, `SUSHI_INBOX_ALLOWED_SENDERS=`, `SUSHI_INBOX_POLL_INTERVAL_S=180`, `MAILGUN_API_KEY=`, `MAILGUN_DOMAIN=`, `MAILGUN_WEBHOOK_SIGNING_KEY=`
- Split RPC: `SUSHI_SPLIT_BODY_URL=`, `SUSHI_SPLIT_SECRET=`, `SUSHI_SPLIT_SQLITE_RETENTION_DAYS=30`
- WhatsApp: `SUSHI_WHATSAPP_ENABLED=false`, `SUSHI_WHATSAPP_ROUTE=cloud_api`, `WHATSAPP_AGENT_PLATFORM_URL=`, `WHATSAPP_AGENT_PLATFORM_TOKEN=`
- Webcam Gestures: `SUSHI_GESTURES_ENABLED=false`, `SUSHI_GESTURES_CAMERA_INDEX=0`, `SUSHI_GESTURES_FPS=9.0`, `SUSHI_GESTURES_MAX_DURATION_S=180.0`

