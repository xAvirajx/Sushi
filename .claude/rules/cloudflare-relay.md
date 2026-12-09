---
paths:
  - "relay/**"
  - "workers/**"
  - "src/sushi/relay/**"
  - "docs/deploy_phase1b_relay.md"
---

# Cloudflare Hybrid Relay & Messaging Channel Rules

- **Raw ASGI Auth (`src/sushi/relay/middleware.py`):** `OriginAuthMiddleware` MUST be raw ASGI (`scope["type"] in ("http", "websocket")`) verifying `SUSHI_RELAY_SECRET` HMAC headers—never `BaseHTTPMiddleware`—so WebSocket upgrades and SSE streams cannot bypass origin checks.
- **Idempotent Wake Drain (`src/sushi/relay/wake_drain.py`):** Drain queued Worker events in strict FIFO order and commit `processed_relay_events(idempotency_key PRIMARY KEY)` in SQLite **before** calling `POST /api/relay/ack`.
- **Cloudflare Worker (`relay/`):**
  - Pass LLM/STT API keys via request headers (never URL query strings); sanitize upstream error payloads returned to clients.
  - Enforce catch-all auth on non-public routes and guard login lockouts against concurrent brute-force races and D1 chunking limits.
  - Vitest D1 mocks must implement both `@cloudflare/workers-types` v5 `D1PreparedStatement.raw()` overloads (`columnNames?: boolean`).
- **Official Messaging Channels:** Use official Meta WhatsApp Business Cloud API (`X-Hub-Signature-256` + `WHATSAPP_ALLOWED_NUMBERS`) or strictly opt-in `whatsapp-agent-platform` Route 1 (per ADR-012, disabled by default) — never Baileys self-chat.
