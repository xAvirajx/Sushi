# Project Sushi (`sushi`)

Forever-free, open-source portable personal AI agent with a lean Windows 11 Interactive Session 1 local body (`<= 384 MB` target, `500 MB` hard watchdog cap) and official Meta WhatsApp Business Cloud API messaging.

## Key Documents

- [AGENTS.md](AGENTS.md) — Master agent rules, path laws, Graphify-first navigation, and chat handoff protocol
- [.specify/memory/constitution.md](.specify/memory/constitution.md) — Immutable engineering principles & constraints
- [spec.md](spec.md) — Phased functional specification & acceptance gates
- [design.md](design.md) — Portable architecture, 4-Tier GUI Pyramid, Verification Loop, and Late-2026 Free LLM router
- [GLOSSARY.md](GLOSSARY.md) — Canonical project terminology
- [implementationprogress.md](implementationprogress.md) — Live phase & step handoff tracker
- [lessons.md](lessons.md) — Archive pitfalls and retired endpoint guards

## Quick Start

```powershell
uv sync --extra dev
uv run pytest
python scripts/update_graph.py
```
