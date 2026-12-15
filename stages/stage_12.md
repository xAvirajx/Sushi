# STAGE 12 (ADD-ON): ZERO-COST CONTEXT PACKING, FREE-API OVERFLOW ROUTER & BOUNDED OVERNIGHT DIGEST

**Workspace:** `D:\Sushi V2`
**Skills to load via `manage_skills.ps1` (max 6):** `async-python-patterns`, `fastapi-pro`, `investigate-first`, `test-driven-development`, `verification-before-completion`, `wshobson-python-anti-patterns`.

## Objectives

1. **Lightweight Repo & Adaptive Web Digest Packer (`<= 15 MB` RAM):**
   - Implement a pure-Python (`httpx` + `lxml`/stdlib `html.parser`, zero headless Chromium) web-page extractor with adaptive fallback selectors and a local repo tree/content digest packer (inspired by Gitingest) for fast, low-token context injection.
   - Support `icm-architect`-style plain-markdown numbered state folders (`01_...`, `02_...`) for transparent, resumable multi-step research tasks.
2. **₹0 Free-Tier API Overflow Router:**
   - Add a configurable OpenAI-compatible free-tier fallback provider registry (e.g., no-card free endpoints) triggered **only** when the primary Gemini free-tier quota returns `429`/rate-limit, keeping default runtime cost at `₹0` and zero external runtime dependencies when unused.
3. **Bounded Overnight TODO & Morning Digest Runner:**
   - Add an opt-in scheduled idle/overnight runner that processes queued read/research/draft TODOs under strict `SafetyGate` (`shell=False`, no destructive writes) and writes a structured morning digest to SQLite/UI.

## Verification Gate
1. Run `uv run pytest` with `NO_PROXY=127.0.0.1,localhost` set in the environment — all existing + new Stage 12 unit/integration tests pass.
2. Run `uv run ruff check src tests` (and verify zero lint errors across touched files).
3. Run `uv run mypy src` — zero type errors.
4. RSS check: live server RSS remains `<= 384 MiB` (`500 MiB` hard cap) with Stage 12 modules loaded.
