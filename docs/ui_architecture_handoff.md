# Project Sushi (`sushi`) — UI Architecture & Codebase Handoff (Phases 0–9)

> **Purpose:** Ground-truth technical reference for designing and executing the UI overhaul of Project Sushi (`D:\Sushi V2`) from an external chat with zero repo visibility.  
> **Scope:** Covers all implemented backend modules, UI surfaces, HTTP REST routes, WebSocket/SSE contracts, auth/CORS rules, and test/verification gates across **Phases 0–9**.  
> **Status:** Phases 0–9 complete (`v1.0.0` pre-tag polish; `605 passed`, `ruff` + `mypy --strict` clean, `110.39 MiB` live integrated server RSS).

---

## 1. System Overview & Non-Negotiable UI/Runtime Invariants

### Hardware, OS & RAM Ceilings
- **Target Hardware:** HP EliteBook 840 G2 (~800 MB free RAM).
- **OS Execution Context:** **Windows 11 Interactive Session 1** (`"Run only when user is logged on"` via Task Scheduler). Running as a Session 0 Windows Service is strictly prohibited because it breaks UIA, Win32 hotkeys, Chrome CDP, and audio capture.
- **Memory Budgets (`src/sushi/core/config.py`, `src/sushi/body/watchdog.py`):**
  - Target live integrated server RSS: **`<= 384 MB`** (`SUSHI_TARGET_RAM_MB=384`).
  - Hard watchdog cap: **`500 MB`** (`HARD_MAX_RAM_MB=500`, `SUSHI_MAX_RAM_MB=500`).
  - Native Windows Tray + Floating Pill delta: **`<= 25 MB`** RSS (verified at `5.98 MiB` in `verify_phase8.py`).
  - Idle add-on overhead: **`0.00 MB`** (optional modules like `mss`, `pillow`, `openpyxl`, `pypdf`, `keyring`, `google-antigravity`, `mediapipe` are strictly lazy-imported or subprocess-isolated).

### Hard Architectural Bans
- **Zero Electron, zero WebView2, zero Qt/Tkinter/pystray:** Native desktop presence uses pure Win32 `ctypes` (`user32.dll`, `gdi32.dll`, `shell32.dll`).
- **Zero `torch` / `torchaudio` / ChromaDB / Ollama / local OmniParser / Docker Desktop on Windows / continuous webcam MediaPipe:** Audio wake uses `silero-vad` ONNX + `onnxruntime` + DSP double-clap; memory uses SQLite WAL + FTS5 + Markdown.
- **Zero paid APIs by default (`₹0/month`):** Default `local` and `hybrid` modes use verified late-2026 free tiers (`gemini-3.8-flash`, `gemini-2.5-pro`, `gemini-3.8-live`, Groq `openai/gpt-oss-120b`, `qwen/qwen3.8-27b`, `whisper-large-v3`, OpenRouter `:free`, NVIDIA NIM, Cloudflare Workers AI). Retired models (`gemini-2.0-flash`, `llama-3.3-70b-versatile`, GitHub Models, Cerebras, Mistral free) are hard-rejected by `validate_model_allowed()`.
- **Process Safety:** Strictly `shell=False` everywhere; zero silent `except: pass`; `skills.write_approval: true` and `memory.write_approval: true` permanently locked in `SushiConfig.validate()`.

### Frontend Build & Security Philosophy
- **Zero-Build Vanilla Stack:** Plain HTML5, CSS3, and ES modules / vanilla JS. **No Node/Vite/Webpack/React build step**, no external CDNs, and no external `http://`/`https://` URLs inside static assets.
- **Strict Content Security Policy (`STRICT_LOCAL_CSP` in `src/sushi/server/app.py`):**
  ```text
  default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self' ws: wss:; worker-src 'self'; manifest-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'self'
  ```
  - **No inline `<script>`, no `<style>` tags, no `style="..."` attributes, no `.style.*` mutations in JS, no `eval()` / `new Function()`.**
- **XSS & Untrusted-DOM Isolation:**
  - All dynamic text in PWA (`app.js`) and Side-Panel (`sidepanel.js`) MUST use `document.createElement()` + `.textContent` (never `innerHTML`, `outerHTML`, `insertAdjacentHTML`, or `document.write`).
  - Browser DOM excerpts sent from the Side-Panel are wrapped server-side in `<untrusted_dom nonce="...">...</untrusted_dom>` with existing tags escaped, capped at `16,384` bytes, and scanned by `PrivacyRouterGuard`.

---

## 2. All Existing UI Surfaces (Exact File Map & Current Capabilities)

### Surface A: Web / Mobile Installable PWA (Port `8090`)
Served directly by FastAPI (`src/sushi/server/app.py`) from `src/sushi/server/static/`:

| File | Lines | Purpose |
|---|---|---|
| `src/sushi/server/static/index.html` | 97 | Two-view shell (`#login-view` + `#app-view`), top bar, `#offline-banner`, `#sleep-banner`, sticky `#approvals-tray`, `#chat-feed`, `#composer-form` |
| `src/sushi/server/static/styles.css` | 637 | Dark-mode CSS variables (`#0b0f17` bg, `#131a29` surface, `#ff6b6b` accent), iOS `safe-area-inset-top`/`bottom`, `>= 44px` tap targets, `@media (min-width: 768px)` desktop column (`max-width: 860px`), card styles (`.approval-card`, `.escalation-card`, `.privacy-card`) |
| `src/sushi/server/static/app.js` | 1,064 | Cookie auth boot (`/api/auth/me`), WebSocket client (`/ws` with exponential backoff `1s -> 15s`), SSE fallback (`POST /api/chat`), `MediaRecorder` voice capture (`POST /api/voice`), Red-tier approval countdowns + HTTP fallback, Verification Escalation cards, Privacy Guard cards |
| `src/sushi/server/static/manifest.json` | 36 | `display: "standalone"`, `start_url: "/"`, `theme_color: "#0b0f17"`, `192x192` + `512x512` PNG (`any` + `maskable` separate entries) + SVG icon |
| `src/sushi/server/static/sw.js` | 49 | Cache `sushi-pwa-shell-v5`; network-first with cache fallback; explicitly skips `/api/` and `/ws` |
| `src/sushi/server/static/icon.svg`, `icon-192.png`, `icon-512.png` | — | App icons |

**Current PWA Capabilities & Gaps:**
- **Implemented:** Login/Lock screen, Fast/Deep (`fast`/`reasoning`) profile selector, WS status pill (`Connecting`/`Online`/`Disconnected`/`Laptop Sleeping (Queued)`), Chat streaming, Mic button (Groq Whisper STT -> fills `#message-input`), Red-tier Approval Cards (`[Approve]`/`[Deny]` + 120s countdown + expired fail-closed state), Verification Escalation Cards (`Retry with Hint` / `Take Over` / `Abort`), Privacy Blocked Cards (`Retry Redacted` / `Cancel`), and plain text bubbles for `user_control_changed`, `skill_draft_proposed`, `urgent_call_status`, and `morning_brief`.
- **Missing from PWA UI:** No navigation/tabs/drawers for Orchestra runs, Multi-Bot Roster, Agent Inbox drafts/triage, Personal Cron / Triggers, Memory/Knowledge search, MCP Hub tools, Night Watch toggle, Voice/Live Voice controls, or Add-On status (`split`, WhatsApp, gestures).

### Surface B: Native Windows Desktop Presence (`src/sushi/presence/`)
Pure Win32 `ctypes` UI running in Interactive Session 1 (`<= 25 MB` RSS delta):

| File | Lines | Purpose |
|---|---|---|
| `src/sushi/presence/__init__.py` | 35 | Lazy exports for `TrayController`, `PresencePill`, `NativeRedModal`, `LoopbackIpcClient`, `PresenceState`, `init_dpi_and_ort_dll_guard` |
| `src/sushi/presence/tray.py` | 753 | Pure Win32 `Shell_NotifyIconW` System Tray icon + context menu (`DEFAULT_TRAY_MENU`), taskbar recreation (`TaskbarCreated`), balloon notifications |
| `src/sushi/presence/pill.py` | 968 | Pure Win32 layered floating status pill (`UpdateLayeredWindow`, `WS_EX_NOACTIVATE` idle discipline, global `pill_hotkey` `ctrl+alt+s`, expandable native `EDIT` box for dictation/typing) |
| `src/sushi/presence/red_modal.py` | 229 | Pure Win32 topmost `MessageBoxW` (`MB_SYSTEMMODAL \| MB_TOPMOST \| MB_DEFBUTTON2`) for hardware-confirmed `SafetyTier.RED` approvals (unreachable from browser DOM) |
| `src/sushi/presence/ipc_client.py` | 90 | `LoopbackIpcClient` (`httpx.AsyncClient(trust_env=False)`) calling `127.0.0.1:8090` with `Bearer SUSHI_APP_SECRET` |
| `src/sushi/presence/dpi_and_dll.py` | 168 | Per-Monitor v2 DPI awareness + Win11 25H2 `onnxruntime.dll` shadowing preflight |

**Canonical `PresenceState` Enum & Colors:**
- `idle` `(16, 185, 129)` Emerald
- `listening` `(6, 182, 212)` Cyan
- `thinking` `(245, 158, 11)` Amber
- `speaking` `(59, 130, 246)` Blue
- `approval_needed` `(239, 68, 68)` Red
- `offline_error` `(107, 114, 128)` Gray

**Default Tray Menu Actions (`DEFAULT_TRAY_MENU`):** `open_pwa`, `type_ask`, `toggle_wake`, `toggle_live`, `toggle_screen_share`, `mute_tts`, `show_pairing_code`, `quit`.  
**Styling Boundary:** Tray/Pill/Red-Modal are native Win32 GDI/layered windows (not HTML/CSS). You can change GDI/PIL-rendered Pill visuals, tooltips, or menu labels in Python, **but must preserve** `WS_EX_NOACTIVATE` focus discipline, `ctypes.c_void_p` `RegisterClassExW` argtypes (to avoid singleton collision across `tray.py`/`pill.py`/`consent_overlay.py`), and `<= 25 MB` RSS.

### Surface C: Chrome / Microsoft Edge MV3 Side-Panel Extension (`extensions/sushi-sidepanel/`)
| File | Lines | Purpose |
|---|---|---|
| `extensions/sushi-sidepanel/manifest.json` | 26 | MV3 manifest (`permissions`: `sidePanel`, `activeTab`, `scripting`, `storage`; `host_permissions`: `[]`; `side_panel.default_path: "sidepanel.html"`; pinned `key`; strict CSP allowing `127.0.0.1:8090` and `localhost:8090`) |
| `extensions/sushi-sidepanel/sidepanel.html` | 100 | Pairing view (`#pair-view`), Main view (`#panel-main`) with 3 permission tier pills (`Green: Read Tab`, `Amber: 4s Assist`, `Red: Native Only`), `Attach Active Tab Context` button, `#amber-countdown-tray`, `#approvals-tray`, `#chat-feed`, `#amber-actions`, `#chat-form` |
| `extensions/sushi-sidepanel/sidepanel.js` | 605 | `chrome.storage.local` credential storage, 6-digit pairing (`/api/presence/pair/claim`) or Bearer probe (`/api/presence/status`), `/ws` auth (`{type: "auth", secret}`), `isTrusted` gesture checks, read-only Red cards (`Deny` only, `Approve` forbidden in browser extension), 4s Amber countdown + tab-navigation auto-abort |
| `extensions/sushi-sidepanel/sidepanel.css` | 372 | Dark-mode compact 320–400px side-panel styling |
| `extensions/sushi-sidepanel/background.js` | 127 | MV3 service worker: `openPanelOnActionClick`, `TAB_CONTEXT_CHANGED` listener, `READ_ACTIVE_TAB` `ISOLATED`-world script injection (blocks `chrome://`, `edge://`, `about:`, and `127.0.0.1:8090`/`localhost:8090`) |
| `extensions/sushi-sidepanel/content_reader.js` | 172 | `ISOLATED`-world DOM scrubber (`MAX_CHARS = 16384`): skips hidden/zero-opacity/offscreen/`<=1px` elements and password/CC fields, sets `has_sensitive_form` if password/CC/cross-origin iframe detected |

### Other HTML Surfaces in Repo
- `graphify-out/graph.html`: Auto-generated Graphify knowledge graph visualization (not part of the Sushi runtime UI).

---

## 3. Complete Feature Inventory (Phases 0–9) Mapped to UI Needs

| Phase | Feature Name | Backend Module(s) | Current UI Support | Interactive Controls & Live States Needed in New UI |
|---|---|---|---|---|
| **1A** | Chat & Streaming (`fast` / `reasoning`) | `src/sushi/core/router.py`, `src/sushi/server/app.py` | **Full** (PWA + Side-Panel) | Profile switcher (`fast`/`reasoning`), streaming token bubbles, provider badge, error/retry states |
| **1A** | `<50 ms` Fast-Path Bypass | `src/sushi/body/fast_path.py` | **Full** (transparent in chat) | Fast-path badge (`provider: "fast_path"`), optional quick-command chips (time, volume, lock, open app, delete workspace file) |
| **1A / 7** | 3-Tier Memory (`SOUL.md`, `USER.md`, `MEMORY.md`, SQLite WAL+FTS5) | `src/sushi/core/memory.py` | **Missing** (CLI / internal only) | Memory/knowledge search panel, `SOUL.md`/`USER.md`/`MEMORY.md` viewer, write-approval cards (`memory.write_approval: true`) |
| **1A / 4** | `SafetyGate` (Green/Amber/Red + `120s` TTL) | `src/sushi/body/safety.py` | **Full** (PWA Red card; Side-Panel read-only Deny + Amber 4s) | Sticky priority tray for Red cards with live `120s` countdown, structured JSON details, `[Approve]`/`[Deny]`, expired fail-closed state |
| **1A / 1B** | Voice Note STT (Groq `whisper-large-v3`) | `src/sushi/server/app.py` (`POST /api/voice`), `app.js` | **Full** (PWA mic button) | Recording indicator, audio level/duration feedback, transcript insertion into composer |
| **1B** | 24/7 Hybrid Relay & Sleep/Wake Queue | `relay/src/*.ts`, `src/sushi/relay/{client,middleware,wake_drain}.py` | **Full** (PWA `#sleep-banner` + SSE fallback + `Queued` badge) | Persistent `Laptop Sleeping (Queued)` banner with `queued_count`, per-message `Queued for laptop wake` badge |
| **2 / 6** | Local Desktop & Browser Automation (`os_primitives`, `CuaMcpBridge`, `WindowsMcpAdapter`, `BrowserHarness`, `VisionGroundingEngine`) | `src/sushi/body/` | **Partial** (inline `• Running <tool>...` text + `user_control_changed` bubble) | Live tool execution timeline/status pills, `USER_CONTROL` takeover indicator + resume/abort, Amber consent countdown |
| **3 / 6** | 4-Stage Verification Loop v2 & Attempt-3 Escalation | `src/sushi/verification/{pipeline,critic,collectors,escalation}.py` | **Full** (PWA + Side-Panel Escalation Card) | Verification status badge, Escalation Card (`Retry with Hint` + hint input, `Take Over`, `Abort`, `120s` countdown, unmet criteria) |
| **3 / 5** | Antigravity Bridge (`AgyCliBackend`) & Headless Batch Loops | `src/sushi/bridge/{antigravity,batch,safety_guard}.py` | **CLI-only** (`sushi batch`) | Optional read-only status/log viewer for active `agy` delegation or batch runs |
| **6** | Night Watch & Proactive Monitor (Disk + Clipboard Traceback) | `src/sushi/body/{night_watch,proactive_monitor}.py` | **Missing** (WS events `proactive_disk_warning` & `proactive_debug_offer` emitted, **not rendered** in `app.js`) | Night Watch status/summary card, Proactive Disk Warning banner, Proactive Debug Offer card (`Debug This` -> pre-fill chat) |
| **7** | MCP Hub (`McpHub`, Google OAuth, Gmail/Calendar/GitHub/Canva) | `src/sushi/mcp/{hub,registry}.py`, `src/sushi/connectors/` | **Missing** (CLI `sushi mcp-os` / tool-loop only) | Connected MCP servers & tools drawer, OAuth/DPAPI status indicator |
| **7** | Personal Cron, Morning Brief & Local Triggers (`n8n`) | `src/sushi/scheduler/{personal_cron,morning_brief,local_triggers}.py` | **Partial** (`morning_brief` rendered as plain chat bubble) | Dedicated Morning Brief card, Cron jobs list + next-run/catch-up status, 7-min reply buffer queue with instant `[Cancel]` |
| **7** | Urgent Call Cascade (`ntfy` P5 + CallMeBot + Twilio) | `src/sushi/channels/urgent_alerts.py` | **Partial** (`urgent_call_status` rendered as plain chat bubble; `/api/alerts/{id}/ack` exists) | Urgent Alert banner with `[Acknowledge]` button calling `POST /api/alerts/{id}/ack` |
| **7** | Self-Learning (`SkillDistiller`, `SkillScanner`, `RuntimeSkillLoader`) | `src/sushi/learning/` | **Partial** (`skill_draft_proposed` rendered as plain chat bubble + Red approval card) | Skill Draft review card (skill name, description, scan status, Red-tier `[Approve]`/`[Deny]`) |
| **7** | `PrivacyRouterGuard` | `src/sushi/core/privacy_guard.py` | **Full** (PWA `privacy-card`) | `PRIVACY GUARD BLOCKED` card showing detected categories, redacted preview, `[Retry Redacted]` and `[Cancel]` |
| **8** | Native Tray + Floating Pill + 6-Digit Pairing | `src/sushi/presence/{tray,pill,red_modal}.py` | **Full** (Win32 native + Side-Panel pairing) | Pair-code display in Tray/Pill, live state sync (`presence_state`), PWA/Side-Panel pairing & status sync |
| **8** | Offline Voice Stack (`AudioBus`, Silero VAD, `Hey Sushi`, `faster-whisper`, `Piper`/`Kokoro`) + Gemini `3.8-live` + 1 FPS Screen Share | `src/sushi/voice/{audio_bus,clap_vad,wakeword,stt_engine,tts_engine,live_session,reaper}.py` | **Partial** (Side-Panel has `Live Voice` + `Stop Audio` buttons; **PWA has NO Live Voice UI**) | Live Voice toggle, Barge-In (`Stop Audio`) button, 1 FPS Screen Share toggle (blocked if `[private]`), live transcripts (`live_voice_transcript`), offline fallback indicator (`live_voice_fallback`) |
| **9** | Cross-App Orchestra (`Research -> Grill -> Scaffold -> Build -> Visual QA`) | `src/sushi/orchestra/{engine,research,scaffold,visual_qa}.py` | **Missing** (HTTP routes + WS events exist, **no UI**) | Orchestra Run launcher (`goal`, `workspace_root`), stage stepper (`research` -> `awaiting_grill` -> `scaffold` -> `build` -> `visual_qa` -> `completed`/`circuit_open`), interactive Grill Q&A form (`/resume`), before/after visual diff view |
| **9** | Multi-Bot Teammate Roster (`researcher`, `architect`, `coder`, `reviewer`, `ops`) | `src/sushi/roster/{profiles,locks,runner}.py` | **CLI-only** (`sushi roster`) | Roster run launcher / profile selector + active directory lock indicator (needs backend HTTP/WS route if exposed to PWA) |
| **9** | Dedicated Agent Inbox (Gmail/IMAP/Mailgun + Red-tier Send) | `src/sushi/inbox/{service,transports}.py` | **CLI-only** (`sushi inbox` + `POST /api/webhooks/mailgun`) | Inbox triage list (`classification`, sender, subject), draft preview, Red-tier `[Approve Send]`/`[Deny]` (needs `GET/POST /api/inbox/*` routes if exposed to PWA) |
| **9** | Opt-In Add-Ons (`split` Tailscale RPC, WhatsApp Cloud/Agent Platform, Webcam Gestures) | `src/sushi/addons/{split_rpc,whatsapp,webcam_gestures}.py` | **Missing** (config-gated backend/webhooks only) | Read-only status badges (Split RPC online/outbox count, WhatsApp enabled, Webcam Gestures `180s` active timer) |
| **9** | `AgentShield` / OWASP `AST01–AST10` & `skills-lock.json` | `scripts/audit_agentshield.py`, `src/sushi/learning/skill_scanner.py` | **CLI-only** | Optional Security Posture badge in settings/health drawer |

---

## 4. Exact Backend HTTP REST API Contract

All routes in `src/sushi/server/app.py` (port `8090` default):

| Method | Path | Auth Required | Request JSON / Body Schema | Response JSON / Content Schema | Purpose |
|---|---|---|---|---|---|
| `GET` | `/` | None | — | `text/html` (`index.html`) | Serve PWA shell |
| `GET` | `/manifest.json` | None | — | `application/manifest+json` | Serve PWA manifest |
| `GET` | `/sw.js` | None | — | `application/javascript` (`Service-Worker-Allowed: /`) | Serve PWA Service Worker |
| `GET` | `/static/*` | None | — | Static files | Serve CSS/JS/icons |
| `GET` | `/api/health` | None | — | `{"status":"ok","mode":str,"laptop_online":true,"rss_mb":float,"asyncio_tasks":int,"hybrid_relay"?:true}` | Health & RSS check |
| `GET` | `/api/auth/me` | Cookie (`sushi_session`) | — | `{"authenticated":true}` (or `401`) | Check PWA cookie session |
| `POST` | `/api/auth/login` | None (Extension origin `403`; IP rate-limited `429`) | `{"secret": str}` | `{"authenticated":true}` + `Set-Cookie: sushi_session=...` | Login to PWA |
| `POST` | `/api/auth/logout` | None | — | `{"authenticated":false}` + deletes cookie | Lock PWA session |
| `GET` | `/api/approvals` | Cookie | — | `{"approvals": [ApprovalEvent...]}` | Hydrate pending Red-tier approvals |
| `POST` | `/api/approvals/{request_id}` | Cookie OR Bearer (Extension `approve` -> `403`) | `{"decision": "approve" \| "deny"}` | `{"type":"approval_resolved","request_id":str,"decision":str,"status":str,"resolved_at":str}` | Resolve Red-tier approval |
| `GET` | `/api/verifications/pending` | Cookie | — | `{"escalations": [EscalationEvent...]}` | Hydrate pending Attempt-3 escalations |
| `POST` | `/api/verifications/{ticket_id}/respond` | Cookie | `{"decision": "retry_hint"\|"take_over"\|"abort", "hint"?: str}` | Resolved escalation dict | Respond to Verification Escalation |
| `POST` | `/api/orchestra/runs` | Cookie OR Bearer (`Idempotency-Key` header optional) | `{"goal":str,"workspace_root":str,"session_id"?:str,"critical"?:bool,"allow_cdp_fallback"?:bool,"overwrite_existing"?:bool}` | `201` `OrchestraRunState` JSON (`409` if busy) | Start Cross-App Orchestra run |
| `GET` | `/api/orchestra/runs/{run_id}` | Cookie OR Bearer | — | `OrchestraRunState` JSON (or `404`) | Fetch Orchestra run state |
| `POST` | `/api/orchestra/runs/{run_id}/resume` | Cookie OR Bearer | `{"answers":{str:str},"overwrite_existing"?:bool,"critical"?:bool}` | `OrchestraRunState` JSON (`409`/`400`/`503`) | Submit Grill answers & resume Orchestra |
| `POST` | `/api/alerts/{alert_id}/ack` | Cookie | — | `{"alert_id":str,"acknowledged":true,"escalation_cancelled":bool}` | Acknowledge urgent alert cascade |
| `POST` | `/api/presence/pair/create` | Direct Loopback + Bearer (no `Origin`/`Referer`) | — | `{"code":str,"expires_at":str,"ttl_s":120.0}` | Mint 6-digit Side-Panel pairing code |
| `POST` | `/api/presence/pair/claim` | Direct Loopback (IP rate-limited) | `{"code": str}` | `{"secret":str,"extension_id":str}` | Claim pairing code for extension |
| `GET` | `/api/presence/status` | Cookie OR Bearer | — | `{"state":str,"wake_enabled":bool,"hey_sushi_loaded":bool,"live_voice_active":bool,"screen_share_active":bool,"tts_muted":bool,"active_speech_worker":str,"tree_rss_mb":float}` | Fetch Tray/Pill/Voice live status |
| `POST` | `/api/presence/action` | Cookie OR Bearer | `{"action":"toggle_wake"\|"toggle_live"\|"toggle_screen_share"\|"mute_tts"\|"stop_speaking"\|"show_pairing_code"\|"pill_command","text"?:str}` | Presence status JSON (or `pill_command` reply + status) | Control native presence & voice |
| `POST` | `/api/sidepanel/context` | Cookie OR Bearer | `{"tab_id":int,"origin":str,"url":str,"title":str,"text_excerpt":str,"truncated":bool,"has_sensitive_form":bool,"session_id"?:str}` | `{"context_id":str,"nonce":str,"bytes":int,"privacy_redacted":bool,"envelope":str}` | Attach sanitized DOM context (`<=16 KB`) |
| `POST` | `/api/sidepanel/amber` | Cookie OR Bearer | `{"tab_id":int,"origin":str,"url":str,"action":str,"args":dict,"user_trusted":bool,"has_sensitive_form":bool,"session_id"?:str}` | `{"ok":true,"action_id":str,"status":"scheduled","countdown_s":float}` | Schedule 4s Amber browser action |
| `POST` | `/api/sidepanel/amber/{action_id}/cancel` | Cookie OR Bearer | — | `{"action_id":str,"cancelled":bool}` | Abort active Amber countdown |
| `POST` | `/api/voice` | Cookie | `multipart/form-data` (`file`, max `10 MB`) | `{"text": str}` | Transcribe voice note via Groq Whisper |
| `POST` | `/api/chat` | Cookie | `{"session_id"?:str,"text":str,"profile"?:"fast"\|"reasoning","idempotency_key"?:str,"verify"?:bool,"critical"?:bool}` | `text/event-stream` SSE (`chunk`, `done`, `privacy_blocked`, `error`, or `queued` via relay) | Stream chat turn (SSE fallback) |
| `POST` | `/api/webhooks/local-trigger` | Direct Loopback + `X-Sushi-Trigger-Secret` or HMAC | `{"source":str,"event_type":str,"event_id"?:str,"payload":dict}` | `{"accepted":bool,"deduplicated":bool,"event_id":str,"wrapped_payload":str}` | Local `n8n`/cron webhook |
| `POST` | `/api/webhooks/mailgun` | Mailgun HMAC-SHA256 | JSON or form-urlencoded Mailgun payload | `{"accepted":true,"deduplicated":bool,"message_id":str,"classification":str,"privacy_blocked":bool}` | Inbound Mailgun email triage |
| `GET` | `/api/webhooks/whatsapp` | `hub.verify_token` | Query: `hub.mode`, `hub.verify_token`, `hub.challenge` | `text/plain` challenge | Meta WhatsApp webhook verification |
| `POST` | `/api/webhooks/whatsapp` | `X-Hub-Signature-256` | Meta WhatsApp Cloud API JSON | Service result JSON | Inbound WhatsApp message/button |
| `POST` | `/api/split/rpc` | `SUSHI_MODE=split` + Split HMAC | `SplitRpcRequest` JSON | `SplitRpcResponse` JSON | Split-mode remote execution RPC |
| `POST` | `/api/twilio/twiml` | `X-Twilio-Signature` | Form params (`alert_id`) | `application/xml` TwiML | Twilio urgent call `<Say>`/`<Gather>` |
| `POST` | `/api/twilio/gather` | `X-Twilio-Signature` | Form params (`alert_id`, `CallSid`, `Digits`) | `application/xml` TwiML | Twilio DTMF approval/abort handler |

---

## 5. Exact WebSocket / SSE Real-Time Event Contract

### Endpoints & Auth Flow
1. **`GET /ws`** (Main Control & Chat WebSocket)
2. **`GET /ws/live-voice`** (Gemini `3.8-live` Realtime Audio + Control WebSocket)
3. **`POST /api/chat`** (SSE fallback, used when WS is closed or `laptop_online === false`)

**WebSocket Auth Rules (`_authenticate_websocket` in `src/sushi/server/app.py`):**
- Query-string secrets (`?secret=` or `?token=`) are **strictly forbidden** (closed with `4401`).
- Host header must pass `is_allowed_host_header` (anti-DNS-rebinding, else `4403`).
- **PWA Cookie Auth:** Requires valid `sushi_session` cookie **AND** a matching `Origin` header (`4403` if missing/cross-origin).
- **Extension / Non-Cookie Auth:** Accepts connection, then waits up to `10.0s` (`WS_AUTH_TIMEOUT_SECONDS`) for first frame:
  ```json
  { "type": "auth", "secret": "<SUSHI_APP_SECRET>" }
  ```
  Failure triggers IP rate-limiter (`5` failures -> `5 min` lockout, close code `4429`; invalid auth -> `4401`).
- **Reconnect / Heartbeat:** PWA (`app.js`) uses exponential backoff `1000 ms -> 15000 ms`, stops on `4401`/`4429`, and re-hydrates `/api/approvals` + `/api/verifications/pending` on `open`. Side-Panel sends `{"type":"ping"}` on `open` and receives `{"type":"pong"}`.

### Server -> Client Events (`/ws` and `/ws/live-voice`)

| Event `type` | Exact JSON Payload Schema | Notes |
|---|---|---|
| `pong` | `{"type": "pong"}` | Heartbeat reply |
| `assistant_chunk` | `{"type": "assistant_chunk", "message_id": str, "delta": str, "provider": str}` | Streaming token or `• Running <tool>...\n` (`provider: "body"`) |
| `assistant_done` | `{"type": "assistant_done", "message_id": str, "full_text": str, "provider": str}` | Final message (`provider: "fast_path"` when bypassed) |
| `approval_request` | `{"type": "approval_request", "request_id": str, "session_id": str, "tier": "red", "action": str, "summary": str, "details": dict, "expires_at": ISO8601, "browser_approve_allowed": bool}` | Replayed on `/ws` connect; `browser_approve_allowed: false` for extensions |
| `approval_resolved` | `{"type": "approval_resolved", "request_id": str, "decision": "approve"\|"deny"\|"expired", "status": str, "resolved_at": ISO8601}` | Removes or marks card expired |
| `verification_failed` | `{"type": "verification_failed", "task_id": str, "session_id": str, "status": str, "attempts_used": int, "safety_tier": str, "discrepancies": [str], "escalated_ntfy": bool}` | Stage 4 terminal failure |
| `verification_escalated` | `{"type": "verification_escalated", "ticket_id": str, "task_id": str, "session_id": str, "reason": str, "attempt": int, "tier_level": int, "unmet_criteria": [str], "weakest_assumptions": [str], "confidence": float, "ttl_s": float, "expires_at": ISO8601, "actions": ["retry_hint","take_over","abort"]}` | Replayed on `/ws` connect |
| `escalation_resolved` | `{"type": "escalation_resolved", "ticket_id": str, "decision": str, ...}` | Resolves Escalation Card |
| `user_control_changed` | `{"type": "user_control_changed", "state": "USER_CONTROL", "reason": str, "delta_px"?: float, "timestamp"?: str, "task_id"?: str}` | Mouse/Esc physical takeover |
| `privacy_blocked` | `{"type": "privacy_blocked", "session_id"?: str, "categories": [str], "redacted_preview": str, "actions"?: ["retry_redacted","cancel"]}` | Pre-LLM PII/secret block |
| `skill_draft_proposed` | `{"type": "skill_draft_proposed", "draft_id": str, "request_id": str, "skill_name": str, "description": str, "scan_passed": bool}` | Followed by `approval_request` |
| `urgent_call_status` | `{"type": "urgent_call_status", "alert_id": str, "tier": str, "status": str}` | `ntfy`/`callmebot`/`twilio` state |
| `morning_brief` | `{"type": "morning_brief", "text": str, "event_count": int, "email_count": int, "pending_approvals_count": int, "buffered_replies_count": int, "rss_mb": float, "generated_at": ISO8601}` | Daily brief push |
| `relay_status` | `{"type": "relay_status", "laptop_online": bool, "queued_count": int}` | Emitted by CF Relay when sleeping |
| `presence_state` | `{"type": "presence_state", "state": PresenceState, "detail": str, "live_voice": bool, "screen_share": bool}` | Syncs Tray/Pill/Side-Panel |
| `live_voice_ready` | `{"type": "live_voice_ready", "model": str, "duplex": bool, "screen_share": bool}` | Initial frame on `/ws/live-voice` |
| `live_voice_transcript` | `{"type": "live_voice_transcript", "role": "user"\|"assistant", "text": str, "final": bool, "offline"?: bool}` | Realtime or offline-fallback transcript |
| `live_voice_fallback` | `{"type": "live_voice_fallback", "reason": str, "mode": "local_whisper_piper"}` | Switched to offline STT/TTS |
| `barge_in` | `{"type": "barge_in", "reason": str, "flushed_ms": float}` | Audio interrupted |
| `sidepanel_amber_countdown` | `{"type": "sidepanel_amber_countdown", "action_id": str, "tab_id": int, "origin": str, "url": str, "summary": str, "countdown_s": float}` | Starts 4s countdown card |
| `sidepanel_amber_executed` | `{"type": "sidepanel_amber_executed", "action_id": str, "tab_id": int, "origin": str, "url": str, "action": str, "args": dict, "ok": bool}` | Amber action finished |
| `sidepanel_amber_aborted` | `{"type": "sidepanel_amber_aborted", "action_id": str, "reason": str}` | Amber action cancelled |
| `proactive_disk_warning` | `{"type": "proactive_disk_warning", "path": str, "free_mb": float, "free_pct": float, "message": str}` | Low disk alert (`< SUSHI_DISK_LOW_MB`) |
| `proactive_debug_offer` | `{"type": "proactive_debug_offer", "event_id": str, "language": str, "excerpt": str, "timestamp": str}` | Clipboard traceback detected |
| `orchestra_stage_changed` | `{"type": "orchestra_stage_changed", "run_id": str, "session_id": str, "stage": str, "attempt": int}` | `research` / `awaiting_grill` / `visual_qa` etc. |
| `orchestra_grill_prompt` | `{"type": "orchestra_grill_prompt", "run_id": str, "session_id": str, "questions": [dict], "research_summary": str}` | Pauses for user answers |
| `orchestra_completed` | `{"type": "orchestra_completed", "run_id": str, "session_id": str, "attempt": int, "before_png_path": str, "after_png_path": str}` | Orchestra succeeded |
| `orchestra_failed` | `{"type": "orchestra_failed", "run_id": str, "session_id": str, "attempt": int, "error_code": str}` | Orchestra build failed |
| `orchestra_circuit_open` | `{"type": "orchestra_circuit_open", "run_id": str, "session_id": str, "attempt": int, "discrepancies": [str]}` | 3-attempt circuit breaker |
| `error` | `{"type": "error", "code": str, "message": str, "details": dict}` | Redacted error frame |

### Client -> Server Events
- **On `/ws`:**
  - `{"type": "auth", "secret": str}` (first frame when not cookie-authenticated)
  - `{"type": "ping"}`
  - `{"type": "user_message", "session_id": str, "text": str, "profile"?: "fast"|"reasoning", "verify"?: bool, "critical"?: bool}`
  - `{"type": "approval_response", "request_id": str, "decision": "approve"|"deny"}` (`approve` returns `RED_APPROVAL_BROWSER_FORBIDDEN` if sent from an extension origin)
  - `{"type": "escalation_response", "ticket_id": str, "decision": "retry_hint"|"take_over"|"abort", "hint"?: str}` (`hint <= 1000 chars`)
  - `{"type": "live_voice_control", "action": "start"|"stop"|"barge_in"|"screen_share_on"|"screen_share_off"}`
  - `{"type": "sidepanel_amber_cancel", "action_id": str}`
- **On `/ws/live-voice`:**
  - Binary frames: raw 16 kHz mono `int16` PCM audio bytes (`feed_audio_pcm`)
  - Text JSON frames: `ping`, `live_voice_control`, `{"type": "text", "text": str}`

### SSE Events (`POST /api/chat`)
`event: chunk`, `event: done`, `event: privacy_blocked`, `event: error`, and `event: queued` (emitted by Cloudflare Worker when laptop is sleeping).

---

## 6. Authentication, Deployment Modes & CORS/Origin Rules

- **`SUSHI_MODE` (`local` | `hybrid` | `split`):**
  - `local` (default): Binds `127.0.0.1:8090`, direct loopback + optional Tailscale/extension origins.
  - `hybrid`: Adds `OriginAuthMiddleware` (`X-Sushi-Origin-Timestamp` + `X-Sushi-Origin-Signature` HMAC-SHA256 with `±60s` replay window) for proxied Cloudflare Worker / Tailscale Funnel traffic, while **bypassing** HMAC for direct true-loopback (`127.0.0.1`/`::1` with zero proxy/origin headers) and signed webhook paths (`/api/twilio/*`, `/api/webhooks/mailgun`, `/api/webhooks/whatsapp`).
  - `split`: Enables `POST /api/split/rpc` and allows Tailscale `100.64.0.0/10` / `fd7a:115c:a1e0::/48` `Host` headers.
- **`SUSHI_APP_SECRET`:** Required for PWA login (`sushi_session` HMAC-SHA256 `HttpOnly; SameSite=Lax` cookie, 7-day TTL), Bearer auth (`Authorization: Bearer ...`), and WS auth.
- **`SUSHI_EXTENSION_ID` & `SUSHI_EXTENSION_ORIGINS`:** Pins `chrome-extension://<id>` / `extension://<id>` for CORS and WS `Origin` validation.
- **Known Open Issues (Post-Phase-9 Polish Sweep, documented in `lessons.md` §28 & `docs/session_summary_phase9.md`):**
  1. **Chrome MV3 Side-Panel `OPTIONS /api/presence/status` `403` / CORS Preflight:** Sideloaded `chrome-extension://gnpgmfhdlkepjppdkkjiieabkoibnhdb` encountered `403 Forbidden` / `"Failed to fetch"` on `OPTIONS /api/presence/status` due to `SUSHI_EXTENSION_ORIGINS` / preflight handling in `server/{auth,app}.py`.
  2. **Empty Wispr Dictation Fallback:** Realtek mic in Session 1 logged `voice_wake.dispatch_failed err=[VOICE_BACKEND_ERROR] Captured dictation text was empty.`
  3. **`hey_sushi.onnx` Missing-Model Degradation:** Needs `data/models/hey_sushi.onnx` provisioned via `scripts/download_voice_models.py`.

---

## 7. Safe Modification Boundaries & Test/Verification Gates That Guard the UI

### Tests & Scripts That Directly Assert UI Assets
Any UI overhaul MUST keep these tests green (or update them in lockstep with backend/UI changes):
- **`tests/test_pwa_approvals_e2e.py`:**
  - Asserts `sw.js` contains `"sushi-pwa-shell-v5"`, `"/api/"`, `"/ws"`.
  - Asserts **zero** `https?://` URLs in `index.html`, `styles.css`, `app.js`.
  - Asserts **zero** `style="` or `<style` in `index.html`, and **zero** `.style.` in `app.js`.
  - Asserts `index.html` has `id="approvals-tray"` and `tabindex="-1"`.
  - Asserts `styles.css` has `position: sticky`, `min-height: 44px`, `@media`.
  - Asserts `app.js` contains `/api/approvals`, `expires_at`, `Expires in`, `EXPIRED — FAIL-CLOSED (Not Executed)`, `approval-details`.
  - Runs **Node.js DOM harness** against `app.js` requiring exact element IDs: `login-view`, `app-view`, `login-form`, `secret-input`, `login-error`, `logout-btn`, `ws-status`, `offline-banner`, `sleep-banner`, `chat-feed`, `approvals-tray`, `composer-form`, `message-input`, `profile-select`, `mic-btn`.
- **`tests/test_pwa_escalation_card.py`:**
  - Asserts `<script>` (inline) is absent in `index.html`, `sushi-pwa-shell-v5` in `sw.js`, `.escalation-card` in `styles.css`, and `verification_escalated`, `escalation_response`, `/api/verifications/`, `Retry with Hint`, `Take Over`, `Abort`, `escalation-hint` in `app.js`.
- **`tests/test_pwa_hybrid.py`:**
  - Asserts `sleep-banner` and `Laptop Sleeping (Queued)` in `index.html` and `app.js`, `/api/chat`, `/api/health`, `Queued for laptop wake`, `relay_status` in `app.js`, `.sleep-banner`, `.status-pill.sleeping`, `.msg-badge.queued` in `styles.css`, and API/WS exclusions in `sw.js`.
- **`tests/test_server.py` & `tests/test_phase4_security.py` & `scripts/verify_phase4.py`:**
  - Assert `/manifest.json` (`display: standalone`, separate `192x192`/`512x512` PNGs, no `"any maskable"`), `apple-touch-icon` in `index.html`, `safe-area-inset-top` in `styles.css`, `4429` and `new MediaRecorder(stream)` in `app.js`, and exact `Content-Security-Policy` headers.
- **`tests/test_phase8_sidepanel_and_gate.py`, `tests/test_phase8_gate5b_regressions.py`, `scripts/verify_phase8.py`:**
  - Static MV3 audit: exact `permissions` (`sidePanel`, `activeTab`, `scripting`, `storage`), `host_permissions: []`, no `content_scripts`, `side_panel.default_path`, strict CSP, and **zero** occurrences (even in comments!) of `innerHTML`, `outerHTML`, `insertAdjacentHTML`, `document.write`, `new Function`, `chrome.storage.sync`, `chrome.cookies`, `<all_urls>`, or `eval(` in `extensions/sushi-sidepanel/*.js`.
  - Asserts `8090`, `auth_ok`, `assistantBubbles.clear()` in `sidepanel.js`, and no inline `<script>` in `sidepanel.html`.

### Modification Boundaries
- **Safe to Freely Redesign (Visuals & Layout):**
  - CSS layout, typography, color tokens, animations, responsive breakpoints, sidebar/drawer navigation, card visual hierarchy in `styles.css` and `sidepanel.css` (using classes, never inline styles or `.style.*` in JS).
  - Adding new UI panels/tabs/components in `index.html` + `app.js` (e.g., Orchestra, Proactive Monitor, Voice/Live Voice, Morning Brief, Urgent Alert Ack) **as long as** all 15 existing DOM IDs and required strings/classes listed above remain intact.
- **Must Preserve or Update in Lockstep with Backend & Tests:**
  - All HTTP/WS routes, JSON payload schemas, and auth flows (`sushi_session` cookie, `{"type":"auth","secret"}`, `X-Sushi-Origin-*` HMAC).
  - `SafetyGate` fail-closed flow (`120s` TTL, `EXPIRED — FAIL-CLOSED`, no Red `approve` from browser extensions).
  - Zero-CDN, zero-inline-script/style CSP, and `textContent`-only DOM rendering.
  - Native Tray/Pill `WS_EX_NOACTIVATE`, `ctypes.c_void_p` `RegisterClassExW`, and `<= 25 MB` RSS.

---

## 8. Recommended UI Execution Strategy for the External Gemini Chat

1. **Pre-Flight (Slice 0):** Fix the open Phase 8 Side-Panel `OPTIONS` CORS preflight issue in `src/sushi/server/{app,auth}.py` if the Side-Panel is part of the UI overhaul.
2. **Thin Vertical Slices (TDD + Zero-Regression):**
   - **Slice 1 — Design System & App Shell (`index.html`, `styles.css`, `sw.js`):** Introduce the new responsive layout, navigation rail/tabs (Chat, Orchestra, Brief/Alerts, System/Status), and CSS tokens while preserving all 15 legacy DOM IDs, `min-height: 44px`, `safe-area-inset-*`, and zero inline styles. Bump `CACHE_NAME` in `sw.js` **only** if updating `test_pwa_*.py` in lockstep.
   - **Slice 2 — Unwired Live WS Events (`app.js`):** Render rich interactive cards for already-emitted backend events (`proactive_disk_warning`, `proactive_debug_offer`, `morning_brief`, `urgent_call_status` with `[Acknowledge]` -> `/api/alerts/{id}/ack`, `skill_draft_proposed`, `user_control_changed`).
   - **Slice 3 — Cross-App Orchestra & Live Voice Controls (`app.js`):** Add Orchestra run launcher + 5-stage progress stepper + Grill Q&A modal (`/api/orchestra/runs*`, `orchestra_*` WS events) and Live Voice / 1 FPS Screen Share / Barge-In controls (`/ws/live-voice` + `/api/presence/action`).
   - **Slice 4 — Optional New Backend Read/Action Endpoints (if desired in Blueprint):** Add thin, cookie/Bearer-authed endpoints for Roster (`GET/POST /api/roster/*`), Agent Inbox (`GET/POST /api/inbox/*`), Memory/Knowledge search (`GET /api/memory/search`), and Personal Cron (`GET /api/cron`), each with Pydantic validation and unit tests.
   - **Slice 5 — Side-Panel Visual Alignment (`extensions/sushi-sidepanel/`):** Sync `sidepanel.css`/`sidepanel.html`/`sidepanel.js` with the new design tokens while passing `verify_phase8._check_mv3_sidepanel_security()`.
3. **Verification Gate After Every Slice:**
   - `NO_PROXY=127.0.0.1,localhost uv run pytest tests/test_pwa_approvals_e2e.py tests/test_pwa_escalation_card.py tests/test_pwa_hybrid.py tests/test_server.py tests/test_phase8_sidepanel_and_gate.py`
   - Full suite + lint + types + security + live RSS: `NO_PROXY=127.0.0.1,localhost uv run pytest`, `uv run ruff check .`, `uv run mypy src`, `uv run python scripts/audit_agentshield.py --strict`, and `/browser` visual QA on `http://127.0.0.1:8090` (desktop + mobile viewport, zero console/CSP errors, live RSS `<= 384 MB`).
