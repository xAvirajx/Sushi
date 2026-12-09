# Project Sushi (`sushi` v1.0.0)

Forever-free, open-source portable personal AI agent with a lean Windows 11 Interactive Session 1 local body (`<= 384 MB` live RSS target, `500 MB` hard watchdog cap), Installable PWA, 24/7 Cloudflare Hybrid Relay, Cross-App Orchestra, Multi-Bot Roster, Isolated Agent Inbox, MV3 Side-Panel, and OWASP AST10 security enforcement.

## Core Architecture & Guarantees

- **Zero Mandatory Cloud Cost (`₹0` Default):** Free-tier LLM routing (`gemini-3.8-flash`, `gemini-2.5-pro`, Groq `openai/gpt-oss-120b` / `qwen/qwen3.8-27b`, OpenRouter `:free`, NVIDIA NIM, Cloudflare Workers AI) and SQLite WAL+FTS5 + Markdown memory.
- **Low-RAM Discipline:** `<= 384 MB` steady-state RSS target (`500 MB` hard watchdog ceiling in `sushi watchdog`), zero `torch`/`torchaudio`/Electron/Docker, and `< 50 ms` Tier-0 fast-path local intent bypass.
- **Cross-App Orchestra & Multi-Bot Roster:** Resumable SQLite-backed `RESEARCH -> AWAITING_GRILL -> SCAFFOLD -> BUILD -> VISUAL_QA` pipeline (`src/sushi/orchestra/`) plus single-harness 5-profile Roster (`researcher`, `architect`, `coder`, `reviewer`, `ops`) with canonical directory write locks and isolated cross-provider review (`src/sushi/roster/`).
- **Isolated Agent Inbox & Opt-In Add-Ons (`0.00 MB` Idle):** Dedicated `agent_inbox` transport (`Gmail` OAuth2 / `IMAP+SMTP` DPAPI / opt-in `Mailgun`) with `<untrusted_email>` fencing (`src/sushi/inbox/`), separate-identity WhatsApp Routes 1–2 (`src/sushi/addons/whatsapp.py`), and voice/command-activated 8–10 FPS webcam gestures with hard `180s` auto-shutoff (`[gestures]` optional extra).
- **Security Model (OWASP AST10):** Strictly `shell=False`, canonical Windows path jail, fail-closed `SafetyGate` (`Green` / `Yellow` / `Red` 120s approvals), locked `skills.write_approval=true` & `memory.write_approval=true`, `PrivacyRouterGuard`, SHA-256 `skills-lock.json` v2 pinning, and `scripts/audit_agentshield.py`.

## Deployment Modes (`SUSHI_MODE`)

- **`local` (Default, `₹0`):** Loopback FastAPI/PWA (`127.0.0.1:8090`) + Windows Interactive Session 1 body behind Tailscale Serve or `cloudflared`.
- **`hybrid` (`₹0` 24/7 Relay):** Cloudflare Worker (`relay/`) + D1 offline queue forwarding to laptop Tailscale Funnel with `X-Sushi-Origin-Signature` HMAC verification.
- **`split` (Cloud Brain <-> Windows Body):** Always-free Linux Cloud Brain (`deploy/split/` `systemd` + `Caddyfile` + pruned `npx n8n`) communicating over Tailscale peer IPs + `SUSHI_SPLIT_SECRET` HMAC (`POST /api/split/rpc`) with bounded `split_outbox` offline queue.

## Quickstart & CLI Commands

```powershell
# Install core + dev tools (zero heavy optional extras)
uv sync --extra dev

# Optional opt-in extras (disabled by default; 0 MB idle when omitted)
# uv sync --extra gestures   # opencv-python-headless (zero torch/mediapipe)
# uv sync --extra agy-sdk    # google-antigravity SDK

# Launch local FastAPI + Installable PWA server (127.0.0.1:8090)
uv run sushi start

# Validate configuration, SUSHI_MODE, and RAM bounds
uv run sushi status

# Launch outer <25 MiB process-tree watchdog supervising `sushi start`
uv run sushi watchdog

# Calibrate microphone thresholds and test double-clap voice wake
uv run sushi mic-test

# Run Cross-App Orchestra, Roster, or bounded Antigravity batch (1-target dry-run default)
uv run sushi orchestra --help
uv run sushi roster --help
uv run sushi batch --manifest prompts/batch/example_manifest.json

# Opt-in 3-way isolated worktree benchmark ($0 dry-run default; --allow-paid-ergo for Bedrock)
uv run python scripts/eval_3way_race.py --manifest prompts/eval/example_race_manifest.json
```

## Verification & Release Gates

```powershell
$env:NO_PROXY = "127.0.0.1,localhost"
uv run ruff check .
uv run mypy src
uv run pytest
uv run python scripts/audit_harness_budget.py --fail-on-stale-worktrees
uv run python scripts/audit_agentshield.py --strict --frozen-lockfile
uv run python scripts/agentshield_audit.py
uv run python scripts/verify_phase9.py --live
uv run python scripts/update_graph.py
```

## Key Documents

- [AGENTS.md](AGENTS.md) — Master agent rules (`< 60` lines) and exact verification commands
- [.specify/memory/constitution.md](.specify/memory/constitution.md) — Immutable engineering laws
- [spec.md](spec.md) — Phased functional specification & acceptance gates
- [design.md](design.md) — Portable architecture, 4-Tier GUI Pyramid, Verification Loop, and LLM router
- [GLOSSARY.md](GLOSSARY.md) — Canonical project terminology
- [implementationprogress.md](implementationprogress.md) — Live phase & step handoff tracker
- [lessons.md](lessons.md) — Active evidence-gated guardrails (`docs/lessons_archive.md` for Phases 1A–2)
- [LICENSE](LICENSE) — MIT License
