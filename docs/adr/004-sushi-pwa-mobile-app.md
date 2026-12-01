# ADR 004: Installable Sushi PWA Mobile App (Superseding ADR 001 for Phase 1A)

- **Status:** Accepted (Supersedes ADR 001 as primary mobile channel for Phase 1A; `WHATSAPP_CLOUD_*` kept dormant/optional for Phase 1B+)
- **Date:** 2026-12-01
- **Context:** ADR 001 selected the Meta WhatsApp Business Cloud API (`hermes whatsapp-cloud`) to replace legacy Baileys self-chat. In practice, Meta Business Suite verification, token lifecycle friction, webhook setup overhead, and 24-hour customer-service messaging window limits add unnecessary friction for a personal, single-user Phase 1A runtime. Meanwhile, the laptop runtime already hosts a lean Python `>=3.12` async core within the `<= 384 MB` RSS target (`500 MB` hard cap).
- **Decision:** Replace WhatsApp Cloud API with an **Installable Sushi PWA (Progressive Web App)** served directly by a local FastAPI + WebSocket backend (`src/sushi/server/`) as the sole active Phase 1A mobile channel:
  1. **Local Bind & Entrypoint:** `uv run sushi start` launches FastAPI/Uvicorn bound strictly to `127.0.0.1:8090` (loopback-only; never exposed raw to LAN by default).
  2. **Zero-Build Dark-Mode PWA Shell:** Pure HTML/CSS/JS + `manifest.json` + Service Worker (`sw.js`) with zero Node/npm/bundler runtime overhead. Service Worker caches static shell assets only (network-first + offline banner) and **never** caches `/api/*` or `/ws`.
  3. **Authentication & Brute-Force Protection (`SUSHI_APP_SECRET`):**
     - `POST /api/auth/login` compares the submitted secret against `SUSHI_APP_SECRET` using constant-time `hmac.compare_digest`.
     - On success, issues an `HttpOnly; SameSite=Lax` HMAC-SHA256 signed session cookie with a **7-day TTL** so the installed Home Screen app remains authenticated across restarts. `Secure=True` is enforced whenever `request.url.scheme == "https"` or `X-Forwarded-Proto == "https"`, permitting `Secure=False` solely on plain loopback `http://127.0.0.1`/`localhost` for local verification.
     - WebSocket `/ws` validates the signed session cookie during handshake (with an explicit WS first-frame auth fallback for non-browser CLI/test clients; query-string tokens are forbidden to prevent URL logging leaks).
     - Per-IP rate limiter enforces a **5-failed-attempts -> 5-minute lockout** window on login and WS auth failures.
  4. **Cross-Browser Mobile Voice Mic (`POST /api/voice`):** The client probes `MediaRecorder.isTypeSupported` in order (`audio/webm;codecs=opus` for Android Chrome -> `audio/mp4` for iOS Safari -> `audio/ogg;codecs=opus`), uploads the recorded audio (`<= 10 MB` guard) with its true MIME type/extension to `POST /api/voice`, and forwards directly to Groq `whisper-large-v3` with zero local `ffmpeg` transcoding.
  5. **Red-Tier Action Cards (`[Approve]` / `[Deny]`):** All Red-tier mutations (including agent-proposed Tier-3 Markdown edits to `SOUL.md`, `USER.md`, or `lessons.md`) persist to SQLite `pending_approvals` (`10-minute` default TTL), stream to connected clients as `approval_request` events, accept idempotent `approval_response` (`approve` | `deny`) decisions, broadcast `approval_resolved`, and replay unresolved pending cards automatically on `/ws` reconnect.
  6. **Remote HTTPS Exposure (`scripts/start_tunnel.py`):** Auto-detects **Tailscale Serve** first (providing a stable `https://<machine>.<tailnet>.ts.net` origin so PWA installation and the 7-day cookie survive restarts) and falls back automatically to **`cloudflared` Quick Tunnel**, printing an ASCII/Unicode QR code in the terminal.
  7. **Urgent Alerts (`src/sushi/channels/urgent_alerts.py`):** Uses `ntfy` Priority 5 DND-override notifications when `NTFY_TOPIC` is configured.
- **Security Model:**
  - Loopback-only server bind (`127.0.0.1:8090`) behind TLS-terminating Tailscale Serve or `cloudflared`.
  - Constant-time secret check, HMAC-signed `HttpOnly` cookie, no secret in URLs/WS query strings, 5-fail/5-min IP lockout, and strict `10 MB` upload cap.
  - Persistent SQLite-backed Red-tier confirmation prevents silent execution or dropped approvals during mobile sleep/reconnect.
- **Consequences:**
  - Zero Meta Business Suite setup, zero 24-hour messaging window restrictions, native-like dark-mode iOS/Android Home Screen install (`🍣 Sushi`), real-time token streaming, and voice input via Groq `whisper-large-v3`.
  - Requires `SUSHI_APP_SECRET` in `.env` and an active Tailscale or `cloudflared` tunnel for remote access outside localhost.
  - Meta WhatsApp Cloud API (`WHATSAPP_CLOUD_*` and `workers/whatsapp-relay/`) remains unconfigured/dormant in Phase 1A and may be optionally re-enabled in Phase 1B+ if 24/7 WhatsApp fallback is desired.
