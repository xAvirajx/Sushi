# Project Sushi (`sushi`) — Canonical Glossary

| Term | Definition |
| --- | --- |
| **SUSHI_MODE** | Runtime topology switch in `.env`: `local` (default all-local Windows + `cloudflared`), `hybrid` (+ 24/7 Cloudflare Worker relay), or `split` (BYO always-free Linux `systemd` host + Windows Local Body). |
| **Local Body** | Windows 11 Interactive Session 1 runtime (`src/sushi/local_body/`) hosting `sushi-os-mcp`, regex fast-path, `sushi_watchdog.py`, wake/voice listener, and Tier 0–3 execution adapters. |
| **Session 1 Rule** | Requirement that all Windows UI, audio, hotkey, and browser tasks run in the logged-in user's Interactive Session 1 via Task Scheduler (*"Run only when user is logged on"*), never as a Session 0 Windows Service. |
| **4-Tier Execution Pyramid** | Escalating execution stack: Tier 0 (`sushi-os-mcp` + `<50 ms` regex fast-path) → Tier 1 (`browser-use --cli-mcp` CDP) → Tier 2 (Cua Driver + Windows-MCP UIA) → Tier 3 (Cloud Gemini Vision fallback). |
| **Green / Amber / Red Tiers** | Action permission levels: **Green** (auto-execute), **Amber** (logged + visual countdown), **Red** (hard human approval via HUD or WhatsApp buttons for external send, delete, payment, install, or credentials). |
| **4-Stage Verification** | Post-action validation loop: (1) Ground-truth evidence capture → (2) Deterministic checks → (3) Independent Cross-Model ACR Critic → (4) Hard 3-attempt circuit breaker. |
| **ACR Critic** | Adversarial Cross-Model Reviewer (`qwen/qwen3.8-27b` or `openai/gpt-oss-120b` on Groq) that independently audits primary Gemini outputs against captured evidence. |
| **Wispr Flow Hotkey Trigger** | Account-independent local dictation integration: double-clap DSP + Silero VAD focuses the Sushi pill and synthesizes `Ctrl+Win+Space` (or double-tap `Ctrl+Win`) to trigger Wispr Flow desktop dictation. |
| **Graphify-First Navigation** | Mandatory rule requiring agents to consult `docs/codebase-map/GRAPH_REPORT.md` or `docs/codebase-map/graph.json` before broad `grep`/file reads. |
| **Dev Workbench vs. Runtime Separation** | Strict boundary keeping the temporary `azure-eastasia` (1 GiB RAM) phone-coding VM out of `Sushi`'s runtime dependency graph; GitHub `main` is the only sync bridge. |
| **Legacy Archive (`D:\sushi-v1-archive`)** | Strictly read-only reference folder from v1; never modified, never copied wholesale, and only inspected in Phase 2 to port clean OS/fast-path/watchdog logic. |
| **Installable Sushi PWA** | Primary Phase 1A mobile interface (`src/sushi/server/`, port `8090` on `127.0.0.1`) replacing WhatsApp Cloud API per ADR 004; installable on Android Chrome & iOS Safari via `manifest.json`. |
| **Zero-Build PWA Shell** | Pure HTML/CSS/JS frontend + Service Worker (`sw.js`) requiring zero Node/npm build pipeline; caches static shell assets only (never `/api/*` or `/ws`) and shows an offline banner when disconnected. |
| **Red-Tier Action Card** | Persistent SQLite-backed interactive `[Approve]`/`[Deny]` WebSocket card (`approval_request` → `approval_response` → `approval_resolved`, `10m` TTL) gating Red-tier mutations and Tier-3 Markdown edits, replayed on reconnect. |
| **Banned Model Registry** | Startup and runtime allow/ban validator in `src/sushi/core/router.py` that raises `BannedModelError` on any reference to `github_models`, `llama-3.3-70b-versatile`, `gemini-2.0-flash`, `cerebras`, or `mistral_free`. |
| **WAL+FTS5 Memory Store** | Single SQLite database (`data/sushi.db`) with `WAL` mode, `cache_size=-8000`, `mmap_size=0`, and `FTS5` BM25 full-text triggers (`<= 25 MB` RAM), paired with a `20`-turn / `~6k`-char Tier-1 RAM window. |
| **TELOS Profile (`SOUL.md` / `USER.md`)** | Tracked `config/SOUL.md` persona + `config/USER.md.template` (auto-copied to gitignored `data/USER.md` on boot), injected with top-K FTS5 recall under a `12k`-char budget; agent edits gated by `memory.write_approval=True`. |
| **Tailscale Serve / Quick Tunnel** | Remote HTTPS exposure priority in `scripts/start_tunnel.py`: prefers Tailscale Serve (`*.ts.net` persistent origin for PWA/cookies) and falls back to `cloudflared` Quick Tunnel with terminal QR output. |
