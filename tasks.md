# Phase 1B Tasks — Forever-Free 24/7 Cloudflare Hybrid Relay (`SUSHI_MODE=hybrid`)

**Rule:** Follow strict TDD (`tests/` written and verified failing before implementation in each slice). Preserve zero regression on `SUSHI_MODE=local` (`73` Phase 1A tests must stay green throughout).

---

## Slice 1 — Config, `SUSHI_MODE=hybrid` Validation & ASGI Origin Auth Middleware

- [ ] **T1.1 (TDD Tests):** Create `tests/test_hybrid_config_and_auth.py` covering:
  - `SUSHI_MODE=local` loads cleanly with empty `SUSHI_RELAY_URL`, `SUSHI_RELAY_SECRET`, and `TAILSCALE_HOSTNAME`.
  - `SUSHI_MODE=hybrid` raises `ConfigError` when `SUSHI_RELAY_SECRET` is empty; rejects non-HTTPS `SUSHI_RELAY_URL` (except loopback `http://127.0.0.1` / `http://localhost` for tests).
  - `OriginAuthMiddleware` is **inactive** in `SUSHI_MODE=local` (normal cookie/WS requests succeed without `X-Sushi-Origin-*`).
  - `OriginAuthMiddleware` is **active** in `SUSHI_MODE=hybrid`:
    - `GET /api/health` succeeds without Origin Auth headers and returns `{"status": "ok", "mode": "hybrid", "laptop_online": true, "rss_mb": ...}`.
    - Protected HTTP (`POST /api/auth/login`, `POST /api/chat`, `POST /api/voice`) and WebSocket (`GET /ws`) requests missing/invalid/expired (`> 60s` skew) `X-Sushi-Origin-Timestamp` / `X-Sushi-Origin-Signature` return `401`.
    - Valid HMAC-signed HTTP & WebSocket requests pass through, including WS `Origin` matching `SUSHI_RELAY_URL` host.
    - `POST /api/chat` streams SSE `chunk` and `done` events and persists turns in `MemoryStore`.
- [ ] **T1.2 (Config):** Update `src/sushi/core/config.py` (`SushiConfig` + `load_config` + `validate`) with optional `relay_url: str = ""`, `relay_secret: str = ""`, `tailscale_hostname: str = ""`, and `relay_drain_interval_s: int = 30`.
- [ ] **T1.3 (Origin Middleware):** Create `src/sushi/relay/__init__.py` and `src/sushi/relay/middleware.py` implementing pure ASGI `OriginAuthMiddleware` (HTTP + WebSocket, `±60s` timestamp window, SHA-256 body hash with `11 MB` cap, constant-time `hmac.compare_digest`).
- [ ] **T1.4 (Server Wiring & SSE `/api/chat`):** Update `src/sushi/server/auth.py` (`is_allowed_ws_origin` `extra_allowed_hosts`) and `src/sushi/server/app.py` (shared `_stream_chat_turn`, `POST /api/chat` SSE endpoint, conditional `OriginAuthMiddleware` registration only when `config.mode == SushiMode.HYBRID`, and `"laptop_online": True` in `/api/health`).
- [ ] **T1.5 (Slice 1 Gate):** Run `uv run pytest`, `ruff check`, `mypy src`.

---

## Slice 2 — Cloudflare Worker TypeScript Scaffold (`relay/`) & Vitest Suite

- [ ] **T2.1 (Project & Schema):** Create `relay/package.json`, `relay/tsconfig.json`, `relay/vitest.config.ts`, `relay/wrangler.toml` (D1 `SUSHI_DB` binding + non-secret `TAILSCALE_ORIGIN` var only; **zero secrets**), and `relay/schema.sql` (`offline_queue` + `edge_rate_limits`). Update root `.gitignore` for `relay/dist/`.
- [ ] **T2.2 (TDD Tests):** Create `relay/tests/relay.test.ts` covering:
  - Constant-time `SUSHI_APP_SECRET` verification + 7-day HMAC cookie issuance/validation.
  - D1 `edge_rate_limits` lockout (`5` failures → `5m` `HTTP 429` with `Retry-After`).
  - `OriginAuth` header generation (`X-Sushi-Origin-Timestamp` + `X-Sushi-Origin-Signature`).
  - Awake proxy path for HTTP, `GET /ws` upgrade, `POST /api/chat`, and `POST /api/voice`.
  - Asleep fallback path: `GET /api/health` (`laptop_online: false`, `queued_count`), Groq `whisper-large-v3` STT (no audio stored in D1), Gemini `gemini-3.8-flash` / Groq `openai/gpt-oss-120b` SSE reply (banned models rejected), D1 `offline_queue` `100`-item cap (`429 queue_full`), `24h` TTL pruning, and `idempotency_key` deduplication.
  - `GET /api/relay/queue` (`id ASC`) & `POST /api/relay/ack` gated strictly by `SUSHI_RELAY_SECRET` Origin Auth.
- [ ] **T2.3 (Worker Modules):** Implement `relay/src/{auth,queue,llm,proxy,index}.ts` cleanly with zero `except`/silent error swallowing and zero paid Cloudflare features.
- [ ] **T2.4 (Slice 2 Gate):** Run `npm test` and `npm run typecheck` inside `relay/`.

---

## Slice 3 — Laptop Wake-Drain Client & Idempotent Sync Loop (`src/sushi/relay/`)

- [ ] **T3.1 (TDD Tests):** Create `tests/test_wake_drain.py` covering:
  - `MemoryStore.mark_relay_event_processed` / `is_relay_event_processed` SQLite idempotency (`INSERT OR IGNORE`).
  - `RelayClient` signs `GET /api/relay/queue` and `POST /api/relay/ack` with `X-Sushi-Origin-Timestamp` & `X-Sushi-Origin-Signature`.
  - `WakeDrainWorker.drain_once()` processes items in strict `id ASC` order (`chat`, `voice_transcript`, `approval_decision`, `action`), commits locally **before** calling `ack`, and skips duplicate `idempotency_key` when `ack` failed on an earlier attempt.
  - Exponential backoff (`5s` → `10s` → `20s` → `60s` cap) on Worker network/5xx errors without crashing FastAPI lifespan.
  - `SUSHI_MODE=local` never creates `RelayClient` or `WakeDrainWorker`.
- [ ] **T3.2 (Idempotency Store):** Add `processed_relay_events` table and helpers to `src/sushi/core/memory.py`.
- [ ] **T3.3 (Client & Worker):** Implement `src/sushi/relay/client.py` and `src/sushi/relay/wake_drain.py`, and wire `WakeDrainWorker` startup/shutdown into `create_app` lifespan in `src/sushi/server/app.py` (only when `config.mode == SushiMode.HYBRID` and `config.relay_url` is set).
- [ ] **T3.4 (Slice 3 Gate):** Run `uv run pytest`, `ruff check`, `mypy src`.

---

## Slice 4 — Zero-Build PWA Sleep/Queued UX & Permanent Tunnel Funnel Support

- [ ] **T4.1 (TDD Tests):** Create/extend `tests/test_tunnel.py` and `tests/test_pwa_hybrid.py` covering:
  - `scripts/start_tunnel.py` supports `--mode local|hybrid` / `--funnel` flag, invokes `tailscale funnel --bg <port>` in hybrid mode, and prints `SUSHI_RELAY_URL` (when configured) alongside the Tailscale Funnel URL and ASCII QR code.
  - PWA HTML/JS serves `"Laptop Sleeping (Queued)"` status badge, queued turn indicator, and HTTP/SSE `POST /api/chat` fallback when `/api/health` or `/ws` signals `laptop_online: false`, while keeping `sw.js` exclusions untouched.
- [ ] **T4.2 (Tunnel & PWA Implementation):** Update `scripts/start_tunnel.py` and `src/sushi/server/static/{index.html,app.js,styles.css}`.
- [ ] **T4.3 (Slice 4 Gate):** Run `uv run pytest`, `ruff check`, `mypy src`.

---

## Slice 5 — End-to-End Phase 1B Verification, Deployment Guide & Graphify Refresh

- [ ] **T5.1 (Verification Script):** Create `scripts/verify_phase1b.py` verifying:
  - Full `uv run pytest`, `ruff check`, `mypy src`, and `relay/` Vitest suite (`npm test` if Node available).
  - `SUSHI_MODE=local` unaffected (no Origin Auth block, RSS `<= 384 MB`).
  - `SUSHI_MODE=hybrid` live loopback FastAPI rejects unauthenticated Tailscale Funnel hits (`401`) and accepts valid `SUSHI_RELAY_SECRET` HMAC requests.
  - Simulated laptop-offline → D1/mock Worker queue (`3` ordered items + duplicate retry) → laptop-wake drain executes strictly in `id ASC` order with zero duplicates, and measured RSS `<= 384 MB` (`> 500 MB` hard FAIL).
- [ ] **T5.2 (Deployment Guide):** Write `docs/deploy_phase1b_relay.md` with step-by-step ₹0 setup (`wrangler d1 create`, `wrangler secret put` for all 4 secrets, `tailscale funnel`, `.env` configuration).
- [ ] **T5.3 (End-of-Phase Protocol):** Refresh Graphify (`python scripts/update_graph.py`), update `implementationprogress.md` and `lessons.md`, run `uv run python scripts/verify_phase1b.py`, verify clean `git status`, and commit atomically on `main`.
