# Deep Research & Blueprint Index

## `docs/Sushi Autonomous AI Agent Blueprint.pdf`
- **Type:** 4-page PDF export of the Phase 0 -> Phase 1A Session Summary & Execution Roadmap (mirrors `docs/project_sushi_setup_architecture_summary.md`).
- **Key Architectural Decisions:**
  - **Greenfield Repo:** `D:\Sushi V2` (`xAvirajx/Sushi`), `D:\sushi-v1-archive` strictly read-only.
  - **Dev vs. Runtime Separation:** `azure-eastasia` (1 GiB RAM) is a temporary dev workbench only; runtime is 100% portable (`SUSHI_MODE`: `local` | `hybrid` | `split`) with `<= 384 MB` target / `500 MB` hard cap.
  - **Primary Mobile Channel (PWA Pivot):** Installable Sushi PWA Phone App on FastAPI port `8090`, secured by `SUSHI_APP_SECRET`, exposed via Tailscale Serve or `cloudflared` (supersedes Meta WhatsApp Cloud API as primary channel; requires `docs/adr/004-sushi-pwa-mobile-app.md`).
  - **Voice & Wake:** Mobile PWA Mic -> Groq `whisper-large-v3`; Desktop -> double-clap DSP + `wakewordlab` Silero VAD -> Wispr Flow hotkey (`Ctrl+Win+Space`) with Groq fallback.
  - **LLM Router:** Google AI Studio (`gemini-3.8-flash`, `gemini-2.5-pro`) -> Groq (`openai/gpt-oss-120b`, `qwen/qwen3.8-27b`) -> OpenRouter `:free` -> NVIDIA NIM (hard-blocking retired endpoints).
- **Phase 1A Deliverables:**
  1. `docs/adr/004-sushi-pwa-mobile-app.md` + updated project docs.
  2. `src/sushi/core/router.py` (LLM fallback router + banned-model tests).
  3. `src/sushi/core/memory.py` (SQLite WAL + FTS5 + `SOUL.md` & `TELOS USER.md.template`).
  4. `src/sushi/server/` (FastAPI + WebSocket streaming backend + zero-build dark-mode mobile PWA with voice mic & Red-tier `[Approve]`/`[Deny]` cards).
  5. `src/sushi/channels/urgent_alerts.py` (`ntfy` Priority 5 DND-override alerts).
  6. `scripts/start_tunnel.py` (Tailscale Serve / `cloudflared` HTTPS tunnel + terminal QR) & `scripts/verify_phase1a.py`.
