# ADR 005: Forever-Free Cloudflare Hybrid Relay (`SUSHI_MODE=hybrid`)

- **Status:** Accepted (Phase 1B Architectural Lock-In; extends ADR 003 & ADR 004)
- **Date:** 2026-12-01
- **Context:** Phase 1A (`SUSHI_MODE=local`) delivers the Installable Sushi PWA over Tailscale Serve or a `cloudflared` Quick Tunnel targeting `127.0.0.1:8090`. When the HP EliteBook sleeps or changes networks, `cloudflared` Quick Tunnel URLs expire and the phone PWA cannot reach the laptop at all. Meanwhile, Project Sushi's Constitution enforces a **₹0/month forever-free** budget and **zero regression** on `SUSHI_MODE=local` (`<= 384 MB` RSS target / `500 MB` hard cap).
- **Decision:** Implement `SUSHI_MODE=hybrid` using a lightweight TypeScript Cloudflare Worker (`relay/`) backed by **Cloudflare D1 (Free Tier)** as the single permanent PWA origin, proxying live traffic to **Tailscale Funnel** on the laptop and queueing offline work for deterministic **Wake-Drain Sync**:

  1. **Single Permanent HTTPS Origin & Topology:**
     - The installed phone PWA always connects to `https://sushi-relay.<subaccount>.workers.dev` (stable HTTPS origin preserving PWA installation, Service Worker scope, and 7-day `HttpOnly` cookies).
     - When the laptop is awake, the Worker proxies HTTP, `/api/*`, and `/ws` (WebSocket) directly to the laptop's persistent Tailscale Funnel origin (`https://<TAILSCALE_HOSTNAME>`, forwarding to `127.0.0.1:8090`).
     - When the laptop is asleep/unreachable, the Worker serves the PWA shell, handles auth, responds to chat/Q&A using free Gemini (`gemini-3.8-flash`) / Groq (`openai/gpt-oss-120b`) REST APIs, transcribes voice via Groq `whisper-large-v3` (never storing raw audio in D1), and persists actionable/queued text items in D1 while exposing an explicit `"Laptop Sleeping (Queued)"` status + HTTP/SSE fallback to the PWA.

  2. **₹0 Free-Tier Boundaries (Paid Features Explicitly Banned):**
     - **Cloudflare Workers Free:** `100,000` req/day, `10 ms` CPU time/invocation, `128 MB` memory, `50` subrequests/request.
     - **Cloudflare D1 Free (Chosen over KV):** `5,000,000` rows read/day, `100,000` rows written/day, `5 GB` storage. Workers KV Free is capped at `1,000` writes/day and is rejected for queueing; **paid Cloudflare features (Workers Paid, Durable Objects paid usage, Cloudflare Queues, R2, Hyperdrive) are explicitly banned.**
     - **Tailscale Personal Free Funnel:** Persistent `https://<node>.<tailnet>.ts.net` with automatic Let's Encrypt TLS on ports `443` / `8443` / `10000`.

  3. **Offline Queue Bounds, TTL & Strict Ordering Semantics:**
     - **Capacity Cap:** Maximum `100` pending (`status = 'pending'`) items in D1 `offline_queue`. Additional enqueue attempts return `HTTP 429` (`queue_full`) rather than growing unboundedly.
     - **TTL:** `24 hours` (`expires_at = created_at + 86400s`). Expired rows are pruned lazily on enqueue/drain and skipped by Wake-Drain Sync.
     - **Strict FIFO Ordering & Idempotency:** Rows carry monotonic `id INTEGER PRIMARY KEY AUTOINCREMENT` and a client `idempotency_key` (`UNIQUE`). On laptop wake (and every `30s` tick), `src/sushi/relay/` drains pending rows in strict `id ASC` order and calls the Worker ack endpoint **only after** local SQLite/FastAPI commit succeeds.

  4. **Dual-Layer Security Model & Secrets Hygiene:**
     - **Layer 1 (Phone → Worker):** `SUSHI_APP_SECRET` verified via constant-time `hmac.compare_digest` (WebCrypto subtle/constant-time equivalent in Worker), issuing the 7-day `HttpOnly; SameSite=Lax; Secure` HMAC-SHA256 session cookie, guarded by edge per-IP rate limiting (`5` failed attempts → `5-minute` lockout).
     - **Layer 2 (Worker → Laptop Funnel):** Separate `SUSHI_RELAY_SECRET` required on every proxied/forwarded request from the Worker to the laptop via `X-Sushi-Origin-Timestamp` (Unix seconds, `±60s` anti-replay window) and `X-Sushi-Origin-Signature` (`HMAC-SHA256(SUSHI_RELAY_SECRET, "<timestamp>.<method>.<path>.<sha256(body)>")`). In `SUSHI_MODE=hybrid`, origin-verification middleware rejects direct hits to the laptop Funnel that lack a valid Worker origin signature (except unauthenticated liveness `/api/health` if configured/restricted).
     - **Zero Secrets in `wrangler.toml`:** `SUSHI_APP_SECRET`, `SUSHI_RELAY_SECRET`, `GEMINI_API_KEY`, and `GROQ_API_KEY` MUST be provisioned exclusively via `wrangler secret put` (and `.env` locally); `wrangler.toml` holds only non-secret bindings (D1 database name/ID, `TAILSCALE_ORIGIN` variable or secret).

  5. **`SUSHI_MODE=local` Zero-Regression Guarantee:**
     - `src/sushi/relay/` background wake-drain tasks and origin-signature middleware are instantiated **only** when `SUSHI_MODE=hybrid`.
     - `SUSHI_MODE=local` continues operating with zero Cloudflare/Tailscale Funnel requirements and zero added RAM overhead.

- **Consequences:**
  - `relay/` (TypeScript Cloudflare Worker) supersedes the empty Phase 0 `workers/whatsapp-relay/` `.gitkeep` placeholder, aligning Phase 1B with ADR 004's PWA-first channel while keeping WhatsApp Cloud API deferred/optional.
  - Phone PWA gets a permanent HTTPS URL, 24/7 AI chat & Groq voice responses when the laptop sleeps, and deterministic FIFO action delivery on laptop wake at ₹0/month.
  - Requires setting `SUSHI_RELAY_URL`, `SUSHI_RELAY_SECRET`, and `TAILSCALE_HOSTNAME` in `.env` only when `SUSHI_MODE=hybrid`.
