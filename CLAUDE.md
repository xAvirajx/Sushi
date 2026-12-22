# Project Sushi (`sushi`) — Master Agent Rules

## Exact Commands
- Test suite: `NO_PROXY=127.0.0.1,localhost uv run pytest`
- UI verification gate: `NO_PROXY=127.0.0.1,localhost uv run pytest tests/test_pwa_approvals_e2e.py tests/test_pwa_escalation_card.py tests/test_pwa_hybrid.py tests/test_server.py tests/test_phase8_sidepanel_and_gate.py`
- Lint: `uv run ruff check .`
- Type check: `uv run mypy src`
- Live Phase 3 gate: `uv run python scripts/verify_phase3.py --live`
- Git push: Antigravity's sandbox proxy (`127.0.0.1:57954`) blocks `git push`; run `git push origin main` from normal Windows PowerShell.

## Locked Non-Negotiable Invariants
- **Budget & Runtime:** Live RSS `<= 1024 MiB` soft (`1536 MiB` hard watchdog cap, matching `src/sushi/core/config.py`); Zone 1 pure Win32 + Rust (`no WebView2`, zero `D3D11`/`DirectComposition`) delta `<= 150 MB`; unsigned builds; zero `torch`/`torchaudio`; `< 50 ms` fast-path bypass; `₹0` free router default (zero Azure runtime dependency), with opt-in user-selected local LLM endpoints (Ollama / LM Studio / custom OpenAI-compatible server) and paid/OAuth backends (never silently falling back from local/private mode to cloud without explicit user approval); Windows Interactive Session 1 runtime (never Session 0).
- **Execution & Safety:** Strictly `shell=False`; fail-closed `SafetyGate` (`120s` Red TTL; extensions `Deny`-only); `skills.write_approval: true` & `memory.write_approval: true`; zero silent `except: pass`.
- **Secrets & Protection:** Never read or print `.env*` (except `.env.example`), secrets, or credentials; redact tokens in logs. Never push directly to `main` from untrusted automation or modify/delete `"D:\sushi-v1-archive"`.
- **Path-Scoped & Progressive Rules:** Consult `.claude/rules/` for domain rules and `docs/codebase-map/GRAPH_REPORT.md` before broad searches.

## UI, CSP & Liquid Glass Rules (Overrides Global Web Guidance)
- **Design System Gate:** Follow `/liquid-glass` and `/frontend-design` across `src/sushi/server/static/`, `src/sushi/presence/`, and HUD overlays (`reduce-transparency` toggle for low-power mode).
- **Zero-Build Vanilla Stack (Port `8090`):** Vanilla HTML5/CSS3/ES JS only — zero Node/Vite/React/Tailwind. Preserve SSE `POST /api/chat` hybrid fallback and all 15 legacy PWA DOM IDs.
- **`STRICT_LOCAL_CSP`:** Zero inline `<script>`/`<style>`, zero `style="..."` or `.style.*` mutations, zero `innerHTML`/`outerHTML`/`insertAdjacentHTML`/`document.write`/`eval`/`new Function`, zero CDNs or external URLs.
- **Performance Discipline:** `backdrop-filter` glass allowed on `/`, `/m`, and Win10 DWM Acrylic on native bar; zero WebGL/Three.js, `0 Hz` idle redraws, GPU-composited `transform`/`opacity` transitions only.

## Engineering Principles
1. **Think Before Coding:** State assumptions; push back if ambiguous or if a simpler design exists.
2. **Simplicity First:** Minimum code that solves the problem; zero speculative abstractions.
3. **Surgical Changes:** Touch only files required by the task; remove orphans you create.
4. **Verifiable Goals:** Establish a failing test or red-capable command before editing production code; never weaken tests to pass.
5. **Three-Strike Architectural Stop:** After 3 failed fixes on the same bug, STOP patching, summarize root-cause evidence, and ask the user.
6. **30-Second Scope Gate:** If a change fits cleanly in one session's context window, skip heavy Gate 1–3 specs and go straight to a failing test + thin vertical slice.
