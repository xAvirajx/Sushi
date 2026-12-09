# Project Sushi Constitution

Immutable engineering laws governing Project Sushi (`sushi`). All specs, designs, plans, and pull requests MUST comply with these principles.

## Core Principles

### I. Forever-Free, Open-Source Portability (NON-NEGOTIABLE)
Project Sushi MUST cost ₹0/month to run in default `local` and `hybrid` modes and MUST have ZERO runtime dependency on Azure, student credits, or any expiring cloud trial. The `azure-eastasia` VM is strictly a temporary 1-year phone-coding dev workbench synced via GitHub. All runtime paths are selected explicitly via `SUSHI_MODE` (`local` | `hybrid` | `split`).

### II. Low-RAM Discipline (`<= 384 MB` Target / `500 MB` Hard Cap)
The entire local runtime MUST target `<= 384 MB` RSS and enforce a hard `500 MB` ceiling via `sushi_watchdog.py` so low-RAM Windows 11 laptops (e.g., HP EliteBook 840 G2 with ~800 MB free RAM) remain responsive. Heavy local runtimes—Docker Desktop on Windows, ChromaDB, Ollama / local LLMs, local OmniParser, and continuous webcam MediaPipe—are permanently forbidden.

### III. Windows Interactive Session 1 Execution
All Windows desktop automation, UIA inspection, CDP browser attachment, audio wake detection, and Wispr Flow hotkey synthesis MUST execute inside **Windows Interactive Session 1** (registered via Task Scheduler *"Run only when user is logged on"*). Running the Local Body as a Session 0 Windows Service is strictly prohibited.

### IV. Tiered Permission Gates & Locked Security Defaults
Every tool action MUST be classified into **Green** (auto-execute), **Amber** (logged + visual countdown), or **Red** (hard human approval via HUD or WhatsApp buttons: external send, delete, payment, install, credentials). Hermes security defaults are permanently locked: `skills.write_approval: true` and `memory.write_approval: true`. Secrets MUST live strictly in `.env` (never committed).

### V. Generalized 4-Stage Verification & Fail-Loud Discipline
Every non-trivial task outcome MUST pass the 4-stage verification pipeline: (1) ground-truth evidence capture, (2) deterministic checks, (3) independent Cross-Model ACR Critic, and (4) a hard 3-attempt circuit breaker that halts and escalates to the user on repeated failure. Silent `except: pass` blocks are strictly forbidden—every error MUST be logged with structured context and surfaced.

### VI. Official Channels & Verified Late-2026 Free Endpoints
WhatsApp integration MUST use either the official Meta WhatsApp Business Cloud API (`X-Hub-Signature-256` + `WHATSAPP_ALLOWED_NUMBERS`) or the strictly opt-in, disabled-by-default WhatsApp Agent Platform outbound long-polling transport per [ADR 012 (Phase 9)](../../docs/adr/012-cross-app-orchestra-roster-addons-and-v1-release.md)—never unofficial Baileys self-chat. Urgent alerts MUST use forever-free CallMeBot Telegram Voice Call + `ntfy` Priority 5 (with optional Twilio). LLM routing MUST use verified late-2026 free tiers (`gemini-3.8-flash`, `gemini-2.5-pro`, Groq `openai/gpt-oss-120b`, `qwen/qwen3.8-27b`, `whisper-large-v3`, OpenRouter `:free`, NVIDIA NIM, Cloudflare Workers AI) and MUST hard-reject retired endpoints (GitHub Models, Groq `llama-3.3-70b-versatile`, Gemini `2.0-flash`, Cerebras free tier, Mistral free API).

### VII. Test-Driven Development, Modularity & Atomic Commits
All code in `src/sushi/` MUST follow strict Python `>=3.12` typing (`mypy --strict`, `ruff`), be covered by deterministic unit/integration tests written before or alongside implementation (`uv run pytest`), avoid duplicated logic, and be committed atomically to `main` after verifying `git status` and updating `docs/codebase-map/`.

## Technology & Workspace Constraints

- Package management via `uv` (`pyproject.toml`, `src/sushi/` layout, Python `>=3.12`).
- Workspace root on Windows is `"D:\Sushi V2"` (always quoted); `"D:\sushi-v1-archive"` is strictly read-only.
- Codebase navigation follows the Graphify-first rule via `docs/codebase-map/` and `scripts/update_graph.py`.

## Development Workflow & Quality Gates

- Every session begins by reading `AGENTS.md`, `implementationprogress.md`, `lessons.md`, and `docs/codebase-map/GRAPH_REPORT.md`.
- Every PR / phase completion requires passing `uv run pytest`, `ruff check`, `mypy src`, and an updated Graphify map.
- Any architectural deviation requires a new ADR under `docs/adr/` before implementation.

## Governance

This Constitution supersedes all ad-hoc decisions and earlier `sushi-v1-archive` habits. Amendments require an explicit ADR, a semantic version bump below, and updates to `AGENTS.md` / `design.md` if affected.

**Version**: 1.1.0 | **Ratified**: 2026-12-01 | **Last Amended**: 2026-12-09
