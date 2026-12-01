# Project Sushi (`sushi`) — Implementation Progress

**Current Active Phase:** Phase 0 Complete → Ready for **Phase 1A**
**Next Action (`NEXT`):** `Phase 1A Step 1 — Implement typed config & mode loader (src/sushi/core/config.py) with TDD tests (tests/test_config.py)`

---

## Phase 0 — Greenfield Setup & Persistent Environment (`[x]` Complete)
- [x] Git repository initialized on `main` and wired to `https://github.com/xAvirajx/Sushi.git`
- [x] `uv` Python `>=3.12` project scaffolded (`pyproject.toml`, `src/sushi/{core,local_body,verification}/`, `workers/whatsapp-relay/`, `deploy/byo-linux/`, `scripts/`, `docs/adr/`, `tests/`)
- [x] Strict `.gitignore` & secret-free `.env.example` created
- [x] CLI tooling verified (`uv`, `specify`, `graphify`, `mattpocock/skills`, `@opengsd/gsd-core` global CLI) without duplicate skill triggers
- [x] `sushi-core` Antigravity workspace profile configured (`.agents/skills.json`, `.agents/plugins.json`, `.agents/sushi-core.profile.json`, `.planning/config.json`)
- [x] 7-file persistent environment + 3 ADRs authored (`AGENTS.md`, `.specify/memory/constitution.md`, `spec.md`, `design.md`, `GLOSSARY.md` + ADRs, `implementationprogress.md`, `lessons.md`)
- [x] Cross-platform Graphify helper (`scripts/update_graph.py`) added & initial map generated in `docs/codebase-map/`

---

## Phase 1A — All-Local Core + WhatsApp Cloud API via `cloudflared` (`[ ]` Queued)
- [ ] **NEXT:** Step 1 — Typed config loader & banned-endpoint validator (`src/sushi/core/config.py`)
- [ ] Step 2 — Verified Late-2026 Free LLM Fallback Router (`src/sushi/core/llm_router.py`)
- [ ] Step 3 — 3-Tier SQLite + FTS5 + Markdown Memory (`src/sushi/core/memory.py`) with locked `memory.write_approval=True`
- [ ] Step 4 — Meta WhatsApp Business Cloud API channel (`src/sushi/core/channels/whatsapp_cloud.py`) + `cloudflared` runner
- [ ] Step 5 — Urgent Alerts (`src/sushi/core/alerts.py`: CallMeBot Telegram Voice + `ntfy` Priority 5 + optional Twilio)
- [ ] Step 6 — Phase 1A integration test & RAM check (`<= 384 MB`)

---

## Phase 1B — Cloudflare Worker 24/7 Relay (`SUSHI_MODE=hybrid`) (`[ ]` Pending)
- [ ] Scaffold & implement `workers/whatsapp-relay/` (24/7 Meta webhook, Gemini/Groq sleep replies, action queue)
- [ ] Implement HMAC-signed `src/sushi/core/relay_client.py` queue drain on laptop wake
- [ ] End-to-end sleep/queue/wake simulation tests

---

## Phase 2 — Local Windows Body, Wake/Wispr & 4-Tier GUI Pyramid (`[ ]` Pending)
- [ ] Inspect `"D:\sushi-v1-archive"` (READ-ONLY) to cleanly port `<50 ms` regex fast-path & `sushi_watchdog.py` (capped at `500 MB`)
- [ ] Build `sushi-os-mcp` FastMCP server + Green/Amber/Red permission gate
- [ ] Build audio-only wake (`double-clap` + `wakewordlab` Silero VAD ONNX) & Wispr Flow hotkey + `groq`/`handy` fallback
- [ ] Wire Tier 1 (`browser-use --cli-mcp` CDP), Tier 2 (Cua Driver + Windows-MCP UIA), Tier 3 (Cloud Gemini Vision)
- [ ] Add Windows Interactive Session 1 Task Scheduler installer (`scripts/install_session1_task.ps1`)

---

## Phase 3 — Generalized 4-Stage Verification Loop & Antigravity Bridge (`[ ]` Pending)
- [ ] Ground-truth evidence collector + deterministic assertion engine (`src/sushi/verification/`)
- [ ] Cross-Model ACR Critic (`qwen/qwen3.8-27b` / `openai/gpt-oss-120b`) + hard 3-attempt circuit breaker
- [ ] Antigravity task bridge respecting `skills.write_approval: true`

---

## Phase 4 — Hardening, BYO Linux Split Bundle & 72h Soak Test (`[ ]` Pending)
- [ ] Author `deploy/byo-linux/` `systemd` units + Tailscale/Cloudflare split-mode guide
- [ ] Execute 72-hour Windows 11 soak & chaos test (`<= 384 MB` steady / `< 500 MB` peak)
