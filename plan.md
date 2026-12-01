# Phase 1B Implementation Plan — Forever-Free 24/7 Cloudflare Hybrid Relay (`SUSHI_MODE=hybrid`)

**Spec & Contract Sources:** [ADR 005](docs/adr/005-cloudflare-hybrid-relay.md) · [spec.md](spec.md) · [design.md](design.md) · [constitution.md](.specify/memory/constitution.md)
**Baseline:** Phase 1A Complete (`73 passed`, `<= 66 MB` RSS, `SUSHI_MODE=local` default)
**Target Execution:** 5 thin vertical slices (TDD-first) executed in Gate 4.

---

## Architecture & Request Flow Summary

```mermaid
flowchart LR
    Phone["Phone PWA (Installable)"] -- "1. SUSHI_APP_SECRET cookie / WS / SSE" --> Worker["Cloudflare Worker (relay/) + D1 Free"]
    Worker -- "2a. Awake: Origin Auth HMAC -> Tailscale Funnel" --> Laptop["FastAPI 127.0.0.1:8090 (OriginAuthMiddleware)"]
    Worker -- "2b. Asleep: Groq STT + Gemini/Groq SSE + D1 queue" --> D1[("D1 offline_queue (<=100, 24h TTL)")]
    Laptop -- "3. Wake-Drain Sync (30s + startup, id ASC)" --> Worker
```

---

## Engineering Review Findings & Edge-Case Guards (Baked Into Slices)

1. **Raw ASGI `OriginAuthMiddleware` (Not HTTP-only `BaseHTTPMiddleware`):**
   - Starlette's `BaseHTTPMiddleware` misses WebSocket handshakes and buffers poorly on SSE streams. `OriginAuthMiddleware` MUST be a pure ASGI middleware inspecting both `scope["type"] == "http"` (bypassing only `GET /api/health`) and `scope["type"] == "websocket"` when `config.mode == SushiMode.HYBRID`.
   - For HTTP requests with bodies (`<= 11 MB` cap matching `/api/voice` + multipart overhead), it buffers the body once, computes `sha256_hex(body)`, verifies `X-Sushi-Origin-Timestamp` (`±60s`) and `X-Sushi-Origin-Signature`, and replays the buffered body chunks to FastAPI.
2. **WebSocket CSWSH Through Worker + Tailscale Funnel:**
   - When the browser opens `wss://<worker>/ws`, `Origin` is `https://<worker>`, while Tailscale Funnel sets `Host` to `<TAILSCALE_HOSTNAME>`.
   - After `OriginAuthMiddleware` verifies the Worker HMAC signature, `is_allowed_ws_origin(...)` additionally permits `urlparse(config.relay_url).netloc` so CSWSH protection remains airtight without breaking Worker-proxied WebSockets.
3. **Shared `_stream_chat_turn()` Helper (`POST /api/chat` + `/ws`):**
   - Extract the LLM streaming + `MemoryStore` persistence logic from `websocket_endpoint` into one shared helper so `POST /api/chat` (SSE `text/event-stream`) and `/ws` behave identically with zero duplicated logic.
4. **Atomic Idempotency on Flaky Wi-Fi Wake-Drain:**
   - Add a `processed_relay_events(idempotency_key TEXT PRIMARY KEY, processed_at TEXT)` table in `MemoryStore` (`data/sushi.db`) so even if `POST /api/relay/ack` fails after local commit, the next 30s drain cycle safely skips already-committed `idempotency_key`s without duplicate execution.
5. **100% `SUSHI_MODE=local` Isolation:**
   - `OriginAuthMiddleware`, `RelayClient`, and `WakeDrainWorker` are instantiated **only** when `config.mode == SushiMode.HYBRID`. Default `local` mode boots with zero Cloudflare/Tailscale dependencies and zero extra RAM.

---

## Vertical Slices Overview

| Slice | Scope | Primary Files | Gate / Verification |
| --- | --- | --- | --- |
| **1** | Config (`SUSHI_MODE=hybrid`, `SUSHI_RELAY_*`, `TAILSCALE_HOSTNAME`) + ASGI `OriginAuthMiddleware` + `POST /api/chat` SSE + `/api/health` heartbeat | `src/sushi/core/config.py`, `src/sushi/relay/__init__.py`, `src/sushi/relay/middleware.py`, `src/sushi/server/auth.py`, `src/sushi/server/app.py` | `tests/test_hybrid_auth.py`, existing 73 `local` tests pass unchanged |
| **2** | Cloudflare Worker TypeScript scaffold (`relay/`): D1 `schema.sql`, constant-time `SUSHI_APP_SECRET` auth, D1 edge rate limiter, Origin HMAC signer, WS/SSE/HTTP proxy, Groq STT & Gemini/Groq sleep fallback | `relay/package.json`, `relay/wrangler.toml`, `relay/schema.sql`, `relay/src/{index,auth,proxy,queue,llm}.ts` | `npm test` (Vitest + D1/fetch mocks) passes locally with zero secrets in `wrangler.toml` |
| **3** | Laptop Wake-Drain Client & Sync Loop + SQLite `processed_relay_events` idempotency | `src/sushi/core/memory.py`, `src/sushi/relay/client.py`, `src/sushi/relay/wake_drain.py`, `src/sushi/server/app.py` | `tests/test_wake_drain.py` (strict `id ASC` FIFO, flaky-ack idempotency, exponential backoff, RAM bounds) |
| **4** | Zero-build PWA `"Laptop Sleeping (Queued)"` banner + HTTP/SSE fallback + `scripts/start_tunnel.py` Tailscale Funnel & permanent URL QR support | `src/sushi/server/static/{index.html,app.js,styles.css}`, `scripts/start_tunnel.py` | `tests/test_pwa_hybrid.py`, `tests/test_tunnel.py` |
| **5** | End-to-end Phase 1B verification script + deployment guide + Graphify refresh | `scripts/verify_phase1b.py`, `docs/deploy_phase1b_relay.md`, `docs/codebase-map/` | `uv run python scripts/verify_phase1b.py` exits `0` (`<= 384 MB` RSS, `ruff` + `mypy --strict` clean) |
