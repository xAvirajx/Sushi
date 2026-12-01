# Project Sushi (`sushi`) — Master Agent Rules

This file governs every AI coding session working on **Project Sushi** across Windows and Linux.

## 1. Environment, Paths & Cross-Machine Rules

- **GitHub Origin:** `https://github.com/xAvirajx/Sushi.git` (active branch: `main`).
- **Windows Active Workspace:** `"D:\Sushi V2"` — **ALWAYS** quote this path in shell commands due to the space. Python package name is lowercase `sushi` in `pyproject.toml` (`src/sushi/`).
- **Windows Legacy Read-Only Archive:** `"D:\sushi-v1-archive"` — **STRICTLY READ-ONLY.** Never modify it. Never copy bloat, `sushi_bundle.zip`, Baileys, ChromaDB, or vendored repos from it. Only inspect it during Phase 2 to port clean OS/fast-path/watchdog logic.
- **Linux Dev Workstation (`azure-eastasia`, 1 GiB RAM):** `~/projects/Sushi` synced via GitHub `main`.
- **Dev Workbench vs. Runtime Separation:** The Azure VM (`azure-eastasia`) is **strictly** a temporary 1-year phone-coding dev workstation synced via GitHub. `Sushi` itself MUST have **ZERO** runtime dependency on Azure, student credits, or any expiring cloud trial.

## 2. Graphify-First Codebase Navigation Rule

1. **Always consult the knowledge map first** before running broad `grep`/`rg` searches or opening full source files:
   - Read [docs/codebase-map/GRAPH_REPORT.md](docs/codebase-map/GRAPH_REPORT.md) or query `docs/codebase-map/graph.json` (`graphify query "<question>" --graph docs/codebase-map/graph.json`, `graphify explain "<node>"`, `graphify path "A" "B"`).
2. Read only the targeted line ranges identified by the graph or narrow symbol lookup.
3. After meaningful code changes in `src/` or `workers/`, refresh the map via:
   ```powershell
   python scripts/update_graph.py
   ```

## 3. Permanent Architectural Laws (Summary)

- **Forever-Free Portable Modes (`SUSHI_MODE`):**
  - `local` **(Default):** All-local portable runtime (`<= 384 MB` target, `500 MB` hard watchdog cap for low-RAM Windows 11 laptops like HP EliteBook 840 G2). Runs in **Windows Interactive Session 1** (Task Scheduler *"Run only when user is logged on"* — NEVER a Session 0 Windows Service). Uses free `cloudflared` tunnel. No Docker Desktop, no ChromaDB, no Ollama/local LLMs.
  - `hybrid` **(Optional 24/7):** Adds Cloudflare Worker (`workers/whatsapp-relay/`, free 100k req/day forever) handling Meta WhatsApp webhooks 24/7 and queuing desktop actions when the laptop sleeps.
  - `split` **(Optional Power User):** Provider-agnostic Linux `systemd` bundle (`deploy/byo-linux/`) for BYO always-free hosts + local Windows body.
- **4-Tier Execution Pyramid:**
  - **Tier 0:** `sushi-os-mcp` (FastMCP) + `<50 ms` regex fast-path + `500 MB` `sushi_watchdog.py`.
  - **Tier 1:** Live Browser CDP via `browser-use --cli-mcp` (pinned version) on `chrome://inspect/#remote-debugging`.
  - **Tier 2:** Native Desktop UIA via Cua Driver + Windows-MCP (amber consent countdown).
  - **Tier 3:** Cloud Gemini Vision only (NEVER local OmniParser or local LLMs).
- **Hands-Free Wake & Voice:** Double-clap DSP + `wakewordlab` Silero VAD ONNX (zero continuous webcam MediaPipe) → focuses Sushi pill & fires local Wispr Flow desktop hotkey (`Ctrl+Win+Space` / double-tap `Ctrl+Win`), with 1-line config fallback to Groq `whisper-large-v3` or offline `cjpais/Handy`.
- **Channels & Urgent Alerts:** Official Meta WhatsApp Business Cloud API (`hermes whatsapp-cloud`) — NEVER WhatsApp Agent Platform beta and NEVER Baileys self-chat. Urgent alerts: CallMeBot Telegram Voice Call + `ntfy` Priority 5 (optional Twilio plugin).
- **Verified Late-2026 Free LLM Router:**
  - Primary: Google AI Studio `gemini-3.8-flash` & `gemini-2.5-pro`.
  - Fast / Critic / STT: Groq `openai/gpt-oss-120b`, `qwen/qwen3.8-27b`, `whisper-large-v3`.
  - Fallbacks: OpenRouter `:free` → NVIDIA NIM → Cloudflare Workers AI.
  - **BANNED:** GitHub Models, Groq `llama-3.3-70b-versatile`, Gemini `2.0-flash`, Cerebras free tier, Mistral free API.
- **Safety & Verification:** Green (auto) / Amber (logged + visual countdown) / Red (hard human approval: external send, delete, payment, install, credentials). 4-stage verification: evidence capture → deterministic checks → Cross-Model ACR Critic → 3-attempt circuit breaker. Hermes defaults locked: `skills.write_approval: true`, `memory.write_approval: true`, zero silent `except: pass`.

## 4. Mandatory Start-of-Chat & End-of-Chat Handoff Protocol

### Start of Every Chat
1. Read `AGENTS.md`, `implementationprogress.md`, `lessons.md`, and `docs/codebase-map/GRAPH_REPORT.md` (if present).
   - For Phase 0→1A context and research summaries, see `docs/session_summary_phase0_to_1a.md` (or `docs/project_sushi_setup_architecture_summary.md`) and `docs/research/`.
2. Run `git status` and confirm branch `main` is synced cleanly (`git pull --ff-only` if working across machines).
3. Announce the active `NEXT` step from `implementationprogress.md` and proceed using TDD (`tests/` first).

### End of Every Chat
1. Update `implementationprogress.md` with completed items and set the exact `NEXT` step.
2. Append any newly discovered bugs, API changes, or pitfalls to `lessons.md`.
3. Run `uv run pytest` (and `python scripts/update_graph.py` if source files changed).
4. Verify `git status` contains zero `.env`, secrets, `.db`, `.zip`, or cache bloat, then commit atomically on `main`.
