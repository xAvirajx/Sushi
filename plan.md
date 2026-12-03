# Phase 6 Implementation Plan — Universal GUI, Tier 3 Cloud Vision, Verification Loop v2 & Night Watch

**Spec & Contract Sources:** [ADR 010](docs/adr/010-universal-gui-vision-verification-v2-and-night-watch.md) *(Phase 6 ADR; follows Phase 5 ADR 009)* · [spec.md](spec.md) · [design.md](design.md) · [GLOSSARY.md](GLOSSARY.md) · [constitution.md](.specify/memory/constitution.md)
**Baseline:** Phase 5 `v1.0.0` Complete (`389 passed in 127.80s`, `ruff` + `mypy --strict` + `audit_harness_budget.py` clean, HEAD `7a1c03a`)
**Execution Split:** **Part A (Gate 4A / Chat 2: Slices 1–2 — Visual Eyes & Safe Interactive Hands)** and **Part B (Gate 4B / Chat 3: Slices 3–4 — Verification v2, Night Watch, Proactive Monitor & Live Gate)**, strict Red-first TDD.
**Slice 1 & Slice 2 File-Surface Disjointness:** **YES — 100% strictly disjoint (`0` shared files).** Gate 4A (Chat 2) may run Slice 1 and Slice 2 concurrently in isolated worktrees (`share` mode) and merge cleanly without conflicts.

---

## Architecture & Dependency DAG (Zero Cycles)

```mermaid
flowchart TD
    Core["Existing Core: config.py + router.py + redaction.py + safety.py + cua_mcp.py + verification/ + server/app.py"]
    S1["Slice 1 (Gate 4A): body/vision_grounding.py + router.py (ImagePart) + config.py + pyproject (mss, pillow)"]
    S2["Slice 2 (Gate 4A): body/{windows_mcp,consent_overlay,user_control}.py + cua_mcp.py + safety.py + body/__init__.py"]
    S3["Slice 3 (Gate 4B): verification/{collectors,escalation,critic,pipeline,models,evidence}.py + server/{app.py,static/} + pyproject (openpyxl, pypdf)"]
    S4["Slice 4 (Gate 4B): body/{night_watch,proactive_monitor}.py + watchdog.py + server/app.py + __init__.py + scripts/verify_phase6.py + Graphify"]

    Core --> S1
    Core --> S2
    S1 --> S3
    S2 --> S3
    S3 --> S4
```

---

## `speckit-analyze` & `gstack-plan-eng-review` Audit Findings (Baked Into Slices)

1. **Zero Spec-vs-Plan-vs-Tasks Drift (ADR 010 Note):**
   - `docs/adr/009-headless-batch-pipeline-and-hygiene.md` already exists from Phase 5, so Phase 6 is locked in [ADR 010](docs/adr/010-universal-gui-vision-verification-v2-and-night-watch.md). Every requirement in ADR 010, `spec.md`, and `design.md` maps 1:1 to Slices 1–4 (`VisionGroundingEngine`, `WindowsMcpAdapter`, Cua cursor probe, `ConsentOverlay`, `UserControlMonitor`, `collectors.py`, `VisualCriticVerdict`, Attempt-3 pyramid tier-shift, `EscalationWaiter` + PWA `[Retry with Hint]`/`[Take Over]`/`[Abort]`, `NightWatchController`, `ProactiveMonitor`, and `verify_phase6.py`).
2. **Win32 Handle, GDI & Sticky-Key Leak Prevention (`Slices 1–2`):**
   - `PrintWindow` GDI handles (`GetDC`/`ReleaseDC`, `CreateCompatibleDC`/`DeleteDC`, `CreateCompatibleBitmap`/`DeleteObject`) and `ConsentOverlay` layered HWND/brushes MUST clean up inside deterministic `try/finally` blocks; `ConsentOverlay` pumps its lightweight border window on a bounded helper thread stopped via `WM_CLOSE` (never blocking FastAPI's `asyncio` loop, `< 1 MB` RAM).
   - `UserControlMonitor` polls `GetAsyncKeyState(VK_ESCAPE)` using `state & 0x8000` (currently pressed bit, **never** `0x0001` sticky historical-press bit) plus `GetLastInputInfo()` and `GetCursorPos()` divergence (`> 15 px`) **only while Tier 2/3 actuation is active** (`asyncio.Task` cancelled in `finally`; `0%` CPU / `0 MB` idle; zero global `SetWindowsHookEx` hooks).
3. **Lazy-Import RAM Isolation (`0.00 MB` Idle RSS Delta):**
   - `mss`, `PIL` (`pillow`), `openpyxl`, and `pypdf` MUST NEVER be imported at module top level in `src/sushi/`—only inside executing functions/methods so `sushi start` steady-state idle RSS stays ~66–120 MB (`<= 384 MB` target, `500 MB` watchdog hard cap), verified via `sys.modules` + live RSS checks in `verify_phase6.py`.
4. **Cross-Provider Visual Critic, Prompt Injection & Privacy Guards (`Slices 1, 3, 4`):**
   - `VisionGroundingEngine` checks the sensitive-window blocklist (`1Password`, `Bitwarden`, `KeePass`, `Credential Manager`, `.env`, `Windows Security`, `Registry Editor`, password/incognito prompts) BEFORE pixel capture (`VISION_PRIVACY_BLOCKED`).
   - `ProactiveMonitor` checks Windows clipboard privacy formats (`ExcludeClipboardContentFromMonitorProcessing` / `CanIncludeInClipboardHistory`) BEFORE reading clipboard text, bounds reads to `8 KB`, and calls `redact_secrets()` BEFORE traceback matching.
   - `CrossModelCritic` enforces strict `generator_provider != critic_provider` on `before.png`/`after.png` (`CRITIC_UNAVAILABLE` fail-closed on outage) and fences all scraped `.xlsx`/`.pdf`/HTTP/OCR text in `<untrusted_evidence nonce="...">`.
5. **100% Disjoint Gate 4A File Surfaces (`Slice 1` vs `Slice 2`):**
   - Slice 1 owns `vision_grounding.py`, `router.py`, `config.py`, `pyproject.toml` (`mss`, `pillow`), and `tests/test_phase6_vision_grounding.py`.
   - Slice 2 owns `windows_mcp.py`, `consent_overlay.py`, `user_control.py`, `cua_mcp.py`, `safety.py`, `body/__init__.py`, and `tests/test_phase6_gui_hands.py`.
   - **Zero overlapping files** enable safe parallel execution in Chat 2.

---

## Vertical Slices, Exact File Surfaces & Red-First Oracles

| Chat | Slice | Exact Files Touched (Create / Modify) | Red-Capable Verification Oracle | Commit Boundary |
| --- | --- | --- | --- | --- |
| **Gate 4A (Chat 2)** | **1** | **Create:** `src/sushi/body/vision_grounding.py`, `tests/test_phase6_vision_grounding.py`<br>**Modify:** `src/sushi/core/router.py`, `src/sushi/core/config.py`, `pyproject.toml` | `NO_PROXY=127.0.0.1,localhost uv run pytest tests/test_phase6_vision_grounding.py` | `feat(vision): add Tier 3 VisionGroundingEngine, DPI mapping, and router ImagePart` |
| **Gate 4A (Chat 2)** | **2** | **Create:** `src/sushi/body/windows_mcp.py`, `src/sushi/body/consent_overlay.py`, `src/sushi/body/user_control.py`, `tests/test_phase6_gui_hands.py`<br>**Modify:** `src/sushi/body/cua_mcp.py`, `src/sushi/body/safety.py`, `src/sushi/body/__init__.py` | `NO_PROXY=127.0.0.1,localhost uv run pytest tests/test_phase6_gui_hands.py` | `feat(body): add WindowsMcpAdapter, Cua cursor probe, ConsentOverlay, and USER_CONTROL takeover` |
| **Gate 4B (Chat 3)** | **3** | **Create:** `src/sushi/verification/collectors.py`, `src/sushi/verification/escalation.py`, `tests/test_phase6_verification_v2.py`<br>**Modify:** `pyproject.toml`, `src/sushi/verification/{models,evidence,critic,pipeline,__init__}.py`, `src/sushi/server/app.py`, `src/sushi/server/static/{app.js,styles.css,sw.js}` | `NO_PROXY=127.0.0.1,localhost uv run pytest tests/test_phase6_verification_v2.py` | `feat(verification): add Verification v2 collectors, Visual VLM critic, tier-shift, and PWA escalation card` |
| **Gate 4B (Chat 3)** | **4** | **Create:** `src/sushi/body/night_watch.py`, `src/sushi/body/proactive_monitor.py`, `scripts/verify_phase6.py`, `tests/test_phase6_night_watch_and_gate.py`<br>**Modify:** `src/sushi/body/watchdog.py`, `src/sushi/server/app.py`, `src/sushi/__init__.py`, `implementationprogress.md`, `lessons.md`, `docs/codebase-map/{GRAPH_REPORT.md,graph.json}` | `NO_PROXY=127.0.0.1,localhost uv run pytest tests/test_phase6_night_watch_and_gate.py` | `feat(phase6): add NightWatchController, ProactiveMonitor, and verify_phase6 live gate` |
