# Project Sushi (`sushi` v1.0.0)

Forever-free, open-source portable personal AI agent with a lean Windows 11 Interactive Session 1 local body (`<= 384 MB` live RSS target, `500 MB` hard watchdog cap), Installable PWA, 24/7 Cloudflare Hybrid Relay, 4-stage cross-model verification loop, and bounded Antigravity batch automation.

## Core Architecture & Guarantees

- **Zero Mandatory Cloud Cost (`₹0` Default):** Runs locally via free-tier LLM routing (`gemini-3.8-flash`, `gemini-2.5-pro`, Groq `openai/gpt-oss-120b` / `qwen/qwen3.8-27b`, OpenRouter `:free`, NVIDIA NIM, Cloudflare Workers AI) and SQLite WAL+FTS5 + Markdown memory.
- **Low-RAM Discipline:** `<= 384 MB` steady-state RSS target (`500 MB` hard watchdog ceiling in `sushi watchdog`), zero `torch`/`torchaudio`, and `< 50 ms` fast-path local intent bypass.
- **Safety & Execution Tiers:** Strictly `shell=False`, canonical Windows path jail, fail-closed `SafetyGate` (`Green` / `Yellow` / `Red` 120s human approval cards), locked `skills.write_approval=true` and `memory.write_approval=true`, and 4-stage cross-model verification with a 3-attempt circuit breaker.
- **Bounded Antigravity Bridge & Headless Batch:** Zero-idle-RAM `AgyCliBackend` (`SUSHI_AGY_BACKEND=cli` locked default) with isolated `.sushi/worktrees/` batch execution, mandatory 1-target `--dry-run` gate, and opt-in `[agy-sdk]` (`AgySdkBackend`) benchmarked behind an automated `<= 384 MB` RSS gate.

## CLI Commands

```powershell
# Install core + dev tools (zero heavy optional extras)
uv sync --extra dev

# Optional opt-in Antigravity Python SDK extra (disabled by default)
# uv sync --extra agy-sdk

# Launch local FastAPI + Installable PWA server (127.0.0.1:8090)
uv run sushi start

# Validate configuration, mode, and RAM bounds
uv run sushi status

# Launch outer <25 MiB process-tree watchdog supervising `sushi start`
uv run sushi watchdog

# Calibrate microphone thresholds and test double-clap voice wake
uv run sushi mic-test

# Run bounded headless Antigravity batch (defaults to 1-target dry-run)
uv run sushi batch --manifest prompts/batch/example_manifest.json
# Add --confirm-batch only after inspecting dry-run output
```

## Verification & Release Gates

```powershell
$env:NO_PROXY = "127.0.0.1,localhost"
uv run ruff check .
uv run mypy src
uv run pytest
uv run python scripts/audit_harness_budget.py
uv run python scripts/agentshield_audit.py
uv run python scripts/verify_phase5.py --live
uv run python scripts/update_graph.py
```

## Key Documents

- [AGENTS.md](AGENTS.md) — Master agent rules and exact verification commands
- [.specify/memory/constitution.md](.specify/memory/constitution.md) — Immutable engineering laws
- [spec.md](spec.md) — Phased functional specification & acceptance gates
- [design.md](design.md) — Portable architecture, 4-Tier GUI Pyramid, Verification Loop, and LLM router
- [GLOSSARY.md](GLOSSARY.md) — Canonical project terminology
- [implementationprogress.md](implementationprogress.md) — Live phase & step handoff tracker
- [lessons.md](lessons.md) — Active evidence-gated guardrails (`docs/lessons_archive.md` for Phases 1A–2)
- [LICENSE](LICENSE) — MIT License
