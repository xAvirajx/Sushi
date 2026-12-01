# Project Sushi (`sushi`) — Phase 1B → Phase 2 Handoff

**Date:** 2026-12-01  
**Branch:** `main`  
**Status:** Phase 1B Complete (Gates 0–6 Passed) → Ready for **Phase 2 (Local Windows Body, Wake/Wispr & 4-Tier GUI Pyramid)**

## 1. Phase 1B Closure Summary
- **Deliverables:**
  - `relay/` — Cloudflare Worker + D1 free-tier offline queue (`sushi-relay-db`), HMAC origin auth, catch-all route protection, header-only API keys, sanitized error responses, and Vitest suite (`5 passed`).
  - `src/sushi/relay/` — ASGI `OriginAuthMiddleware` (HTTP + `/ws`), `RelayClient`, `WakeDrainWorker` (strict FIFO, SQLite `processed_relay_events` commit-before-ack idempotency).
  - `src/sushi/server/` & `scripts/start_tunnel.py` — `POST /api/chat` SSE, PWA sleep/queued UX, and Tailscale Funnel permanent HTTPS mode.
- **Verification:**
  - `uv run python scripts/verify_phase1b.py`: **ALL CHECKS PASSED**
  - Python `pytest`: **88 passed**, **86.22% coverage** (`>= 85%`)
  - `ruff check` & `mypy --strict`: **0 issues** (17 source files)
  - Worker `tsc --noEmit` & `vitest run`: **5 passed**
  - Measured RSS RAM: `local` = **65.53 MB**, `hybrid` = **67.73 MB** (`<= 384 MB` target, `< 500 MB` hard cap)
  - Live Cloudflare Worker + Tailscale Funnel permanent HTTPS + laptop sleep/wake smoke test: **PASSED**

## 2. Next Session Boot (`Phase 2`)
1. Read `AGENTS.md`, `implementationprogress.md`, `lessons.md`, and `docs/codebase-map/GRAPH_REPORT.md`.
2. Run `git status` and `uv run pytest -q` to confirm clean baseline.
3. **First Phase 2 Action:** Inspect `"D:\sushi-v1-archive"` (**READ-ONLY**) to cleanly port `<50 ms` regex fast-path & `sushi_watchdog.py` (capped at `500 MB`), then build `sushi-os-mcp` FastMCP server + Green/Amber/Red permission gate.
