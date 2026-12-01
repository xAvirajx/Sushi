# Handoff

> Generated: 2026-12-01T14:20:00+05:30  
> Project: Project Sushi (`D:\Sushi V2`)  
> Session summary: Completed Phase 1A Gate 5 (ACR security, banned-model, null-JSON, and mobile PWA hardening) and Gate 6 closure.

## Goal

Build **Project Sushi (`sushi`)**, a forever-free, portable personal AI agent (`<= 384 MB` RSS target / `500 MB` hard cap) running in Windows Interactive Session 1 with an Installable Sushi PWA mobile app, verified late-2026 free LLM fallback router, 3-tier SQLite WAL+FTS5 + Markdown memory, and a 4-stage verification loop.

## Current State

**Working:**
- Phase 0 & Phase 1A (Gates 0–6) complete and pushed to `origin main`.
- `uv run pytest`: `73 passed` (`86.76%` coverage across `sushi.core`, `sushi.server`, `sushi.channels`).
- `uv run python scripts/verify_phase1a.py`: `ruff`, `mypy --strict`, banned-model registry, WAL+FTS5/Red-tier round-trip, and live `127.0.0.1:8090` RSS (`65.29 MB <= 384 MB`) all pass; live phone PWA smoke test passed.

**Pending / Remaining:**
- Optional Medium/Low ACR items (`F08`–`F16`) deferred unless needed before Phase 1B/2.
- Phase 1B (`workers/whatsapp-relay/` + `src/sushi/core/relay_client.py`) and Phase 2 (Local Windows Body) not started yet.

## Files in Play

| File | Why It Matters |
| --- | --- |
| `src/sushi/server/auth.py` | Bounded `IPRateLimiter`, rightmost `X-Forwarded-For` / `CF-Connecting-IP` extraction, WS `Origin` CSWSH guard. |
| `src/sushi/server/app.py` | Pre-auth `POST /api/voice` guard, WS `Origin` + `10s` auth timeout + clean disconnect handling. |
| `src/sushi/core/config.py` | Expanded `BANNED_PROVIDERS` / `BANNED_MODEL_PATTERNS` (`mistral`, `codestral`, `ministral`, `pixtral`, `github/`, `llama-3.3-70b`). |
| `src/sushi/core/router.py` | `config.validate()` at init, `provider_override` defaults, `nvidia_nim` inference, null-safe JSON/SSE extractors. |
| `src/sushi/server/static/*` | `icon-192.png`, `icon-512.png`, `manifest.json`, `index.html`, `styles.css` (`safe-area-inset-top`), `app.js` (`4429`, `MediaRecorder`), `sw.js`. |
| `implementationprogress.md` / `lessons.md` | Updated Phase 1A closure status and Gate 5 ACR guardrails. |

## Next Steps

1. Start **Phase 1B Step 1**: Scaffold & implement `workers/whatsapp-relay/` (24/7 Meta WhatsApp webhook, Gemini/Groq sleep replies, KV action queue) with TDD unit tests, **or** proceed directly to **Phase 2** (Local Windows Body in `src/sushi/local_body/`).
2. Read `AGENTS.md`, `implementationprogress.md`, `lessons.md`, and `docs/codebase-map/GRAPH_REPORT.md` at session start.

## Key Constraints

- Always quote `"D:\Sushi V2"` in shell commands; `"D:\sushi-v1-archive"` is strictly read-only.
- Never configure banned models (`github_models`, `llama-3.3-70b-versatile`, `gemini-2.0-flash`, `cerebras`, `mistral`).
- Target `<= 384 MB` RSS (`500 MB` hard cap); zero silent `except: pass`.
