# Phase 6 Tasks — Universal GUI, Tier 3 Cloud Vision, Verification Loop v2 & Night Watch

**Rule:** Strict Red-first TDD (`tests/` written and verified failing before implementation in every slice). Zero `except: pass`, zero `shell=True`, `ruff check .` + `mypy src` (`--strict`) clean, `>= 85%` coverage, `NO_PROXY=127.0.0.1,localhost` + `trust_env=False` for loopback tests, `0.00 MB` idle lazy-import RSS delta, and zero regression on the `389` Phase 1A–5 tests.

---

# Part A — Visual Eyes & Safe Interactive Hands (Gate 4A / Chat 2: Slices 1–2)

> **Parallel Execution Declaration:** Slice 1 and Slice 2 file surfaces are **100% strictly disjoint (`0` shared files)**. Chat 2 may execute Slice 1 and Slice 2 concurrently in isolated worktrees (`share` mode) and merge cleanly.

## Slice 1 — Tier 3 Cloud Vision Grounding, DPI Mapping & Multimodal Router
**Dependencies:** Phase 5 baseline (`389 passed`).
**Exact Files Touched:**
- Create: `src/sushi/body/vision_grounding.py`, `tests/test_vision_grounding.py`
- Modify: `src/sushi/core/router.py`, `src/sushi/core/config.py`, `pyproject.toml`, `uv.lock`
**Simplicity Check:** Pure-Python `mss` + Win32 `ctypes` `PrintWindow(PW_RENDERFULLCONTENT=2)` + lazy-imported `Pillow` resize (`0.00 MB` idle); zero `torch`, zero local OmniParser v2, zero WGC Rust wheels.

- [x] **T1.1 (Red-First Vision & Multimodal Router Tests):** Created `tests/test_vision_grounding.py` and confirmed Red-first failure (`18 failed`) covering:
  - `SushiConfig` parses Phase 6 defaults/overrides (`SUSHI_VISION_MAX_STEPS=5`, `SUSHI_AMBER_COUNTDOWN_S=3.0`, `SUSHI_NIGHT_WATCH_LOCK_ON_EXIT=true`, `SUSHI_CLIPBOARD_WATCH_ENABLED=false`, `SUSHI_DISK_LOW_MB=1024`) and rejects out-of-range bounds.
  - `LLMRouter` encodes `ChatMessage.images` (`ImagePart`) into Gemini `inlineData` and OpenRouter `image_url` payloads while rejecting image payloads on non-vision providers (`groq`, `nvidia_nim`, `cloudflare`, `bedrock`).
  - `VisionGroundingEngine` enables Per-Monitor v2 DPI awareness (`SetProcessDpiAwarenessContext(-4)`), maps `[0..1000]` normalized coords accurately across `100%/125%/150%` DPI and negative/offset multi-monitor coordinates, prefers `PrintWindow` for target HWND with `mss` monitor fallback, enforces `VISION_PRIVACY_BLOCKED` on sensitive window titles (`1Password`, `Bitwarden`, `KeePass`, `.env`, `Windows Security`, etc.), enforces `VISION_STEP_LIMIT_EXCEEDED`, executes verify-after-click (`before_b64` vs `after_b64`), and verifies `mss`/`PIL` are NOT imported at module import time.
- [x] **T1.2 (Config, Multimodal Router & Dependencies):**
  - Added `mss>=10.0.0` and `pillow>=11.0.0` to `[project.dependencies]` in `pyproject.toml` (strictly lazy-imported).
  - Added Phase 6 validated config fields to `src/sushi/core/config.py`.
  - Added `ImagePart` and `ChatMessage.images` serialization (`_build_gemini_body()` `inlineData`, OpenRouter `image_url`) to `src/sushi/core/router.py`.
- [x] **T1.3 (Implement `src/sushi/body/vision_grounding.py`):**
  - Implemented `VisionTarget`, `VisionGroundingResult`, `VisionPrivacyBlockedError`, `VisionStepLimitError`, `VisionGroundingError`, `VisionGroundingEngine` (`capture()`, `ground_target()`, `ground_and_act()`, `pyramid_escalate_tier3()`), `try/finally` GDI handle cleanup, and sensitive-window blocklist.
- [x] **T1.4 (Slice 1 Gate & Atomic Commit):** `NO_PROXY=127.0.0.1,localhost uv run pytest tests/test_vision_grounding.py tests/test_router.py tests/test_config.py` (`78 passed`), `uv run ruff check .`, `uv run mypy src` clean; committed `d2b7d7b` (`feat(body): add Tier 3 cloud vision grounding fallback and DPI mapping`).

---

## Slice 2 — `WindowsMcpAdapter`, Cua Cursor Probe, `ConsentOverlay` & `USER_CONTROL` Takeover
**Dependencies:** Phase 5 baseline (`389 passed`). *(Disjoint from Slice 1.)*
**Exact Files Touched:**
- Create: `src/sushi/body/windows_mcp.py`, `src/sushi/body/consent_overlay.py`, `src/sushi/body/user_control.py`, `tests/test_windows_mcp_and_takeover.py`
- Modify: `src/sushi/body/cua_mcp.py`, `src/sushi/body/safety.py`, `src/sushi/body/__init__.py`
**Simplicity Check:** Pure `ctypes` Win32 click-through layered border (`< 1 MB`), active-only `40 ms` polling with `state & 0x8000` (zero global hooks, zero Admin), lazy `windows-mcp --exclude-tools PowerShell,Registry` + `60s` idle reap.

- [x] **T2.1 (Red-First Tier 2 & Live UX Tests):** Created `tests/test_windows_mcp_and_takeover.py` and confirmed Red-first failure (`4 failed`) covering:
  - `WindowsMcpAdapter` builds `windows-mcp serve --transport stdio --exclude-tools PowerShell,Registry` (`shell=False`, `scrub_child_env()`, `60s` idle reap) and blocks shell/registry tool invocations.
  - `CuaMcpBridge` runs post-spawn synthetic cursor probe (`GetCursorPos` delta check for `trycua/cua#8031` silent no-op): on no-op, marks `cua-driver` degraded and falls back cleanly to Win32 `SendInput`.
  - `ConsentOverlay` creates/destroys pure Win32 layered click-through border (`WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST | WS_EX_TOOLWINDOW`) deterministically in `try/finally` without blocking the asyncio loop or leaking handles.
  - `UserControlMonitor` triggers `UserControlInterruptError` (`USER_CONTROL_TAKEN`) on `VK_ESCAPE` (`state & 0x8000`, ignoring sticky `0x0001` bit) or physical `GetCursorPos` divergence (`> 15 px`) / `GetLastInputInfo()` delta, cancels cleanly in `finally` (`0` leaked tasks), and wires into `CuaMcpBridge` + `SafetyGate` (`USER_CONTROL` state hook).
- [x] **T2.2 (Implement `windows_mcp.py`, `consent_overlay.py`, `user_control.py` & Wire `cua_mcp.py` / `safety.py`):**
  - Implemented `WindowsMcpAdapter` in `src/sushi/body/windows_mcp.py`.
  - Implemented `ConsentOverlayProtocol` and `Win32ConsentOverlay` (`ConsentOverlay`) in `src/sushi/body/consent_overlay.py`.
  - Implemented `UserControlEvent`, `UserControlInterruptError`, and `UserControlMonitor` in `src/sushi/body/user_control.py`.
  - Wired Cua synthetic cursor probe + `WindowsMcpAdapter` + `ConsentOverlay` + `UserControlMonitor` into `src/sushi/body/cua_mcp.py`, `USER_CONTROL` cancellation/state into `src/sushi/body/safety.py`, and lazy exports in `src/sushi/body/__init__.py`.
- [x] **T2.3 (Slice 2 Gate & Atomic Commit):** `NO_PROXY=127.0.0.1,localhost uv run pytest` (`413 passed in 133.06s`), `uv run ruff check .`, `uv run mypy src` clean, zero `torch`/`torchaudio`; committed `09f3dab` (`feat(body): add Windows-MCP adapter, amber consent overlay, and USER_CONTROL takeover`).

---

# Part B — Generalized Verification v2, Night Watch, Proactive Monitor & Live Gate (Gate 4B / Chat 3: Slices 3–4)

## Slice 3 — Verification Loop v2 (Collectors, Visual VLM Critic, Pyramid Tier-Shift & PWA Escalation Card)
**Dependencies:** Slices 1–2 complete.
**Exact Files Touched:**
- Create: `src/sushi/verification/collectors.py`, `src/sushi/verification/escalation.py`, `tests/test_phase6_verification_v2.py`
- Modify: `pyproject.toml`, `src/sushi/verification/{models,evidence,critic,pipeline,__init__}.py`, `src/sushi/server/app.py`, `src/sushi/server/static/{app.js,styles.css,sw.js}`
**Simplicity Check:** Lazy-imported `openpyxl` + `pypdf` (`0.00 MB` idle); reuses `SafetyGate`'s `asyncio.Event` waiter pattern and existing `<untrusted_evidence nonce="...">` XML boundary; zero CDN/build pipeline in PWA.

- [ ] **T3.1 (Red-First Verification v2 & Escalation Card Tests):** Create `tests/test_phase6_verification_v2.py` and confirm failure (`NO_PROXY=127.0.0.1,localhost uv run pytest tests/test_phase6_verification_v2.py`) covering:
  - Lazy `.xlsx` collector catches `#REF!`, `#VALUE!`, `#NAME?`, `#DIV/0!`, `#N/A` via `openpyxl`; `.pdf` collector verifies non-empty text via `pypdf`; directory diff detects file additions/checksum changes; HTTP collector verifies `200` status; `openpyxl`/`pypdf` are NOT imported at module import time.
  - Untrusted-data envelope wraps scraped `.xlsx`/`.pdf`/HTTP/DOM/OCR text inside nonce `<untrusted_evidence nonce="...">` tags and blocks prompt injection.
  - Stage 3 Visual VLM Critic (`before.png` vs `after.png`) enforces strict `generator_provider != critic_provider` (never Gemini grading Gemini), parses `VisualCriticVerdict` (`PASS | PATCH | ESCALATE`, `unmet_criteria`, `weakest_assumptions`, `confidence`), and fails closed (`CRITIC_UNAVAILABLE`) on `RouterExhaustedError` or malformed JSON.
  - Stage 4 triggers automatic Execution Pyramid tier-shift on Attempt 3 for `GREEN`/`YELLOW` (`RED` halts Attempt 1), emits WS `verification_escalated`, and tests `[Retry with Hint]`, `[Take Over]` (`USER_CONTROL`), `[Abort]`, and `120s` fail-closed timeout via both WS `escalation_response` and `POST /api/verifications/{ticket_id}/respond` (with CSRF/cookie checks and zero leaked tasks on shutdown).
- [ ] **T3.2 (Implement Collectors, Visual VLM Critic, EscalationWaiter, Tier-Shift & PWA Card):**
  - Add `openpyxl>=3.1.5` and `pypdf>=5.1.0` to `[project.dependencies]` in `pyproject.toml` (strictly lazy-imported).
  - Implement `src/sushi/verification/collectors.py` and `src/sushi/verification/escalation.py`, update `models.py`, `evidence.py`, `critic.py`, `pipeline.py`, and `__init__.py`.
  - Wire `EscalationWaiter`, WS `verification_escalated` / `escalation_response` / `user_control_changed`, `POST /api/verifications/{ticket_id}/respond`, and lifespan `close()` in `src/sushi/server/app.py`.
  - Add interactive Escalation Card UI (`[Retry with Hint]`, `[Take Over]`, `[Abort]`, countdown, duplicate-click lock) to `src/sushi/server/static/{app.js,styles.css}` and bump `sw.js` cache to `sushi-pwa-shell-v4`.
- [ ] **T3.3 (Slice 3 Gate & Atomic Commit):** Run `NO_PROXY=127.0.0.1,localhost uv run pytest`, `uv run ruff check .`, `uv run mypy src`; commit `feat(verification): add Verification v2 collectors, Visual VLM critic, tier-shift, and PWA escalation card`.

---

## Slice 4 — `NightWatchController`, `ProactiveMonitor`, Lifespan Wiring & `scripts/verify_phase6.py`
**Dependencies:** Slices 1–3 complete.
**Exact Files Touched:**
- Create: `src/sushi/body/night_watch.py`, `src/sushi/body/proactive_monitor.py`, `scripts/verify_phase6.py`, `tests/test_phase6_night_watch_and_gate.py`
- Modify: `src/sushi/body/watchdog.py`, `src/sushi/server/app.py`, `src/sushi/__init__.py`, `implementationprogress.md`, `lessons.md`, `docs/codebase-map/{GRAPH_REPORT.md,graph.json}`
**Simplicity Check:** Pure `ctypes` `SetThreadExecutionState` + `LockWorkStation` (`shell=False`, zero `powercfg`), `shutil.disk_usage()` stdlib check, opt-in privacy-filtered clipboard poll (`SUSHI_CLIPBOARD_WATCH_ENABLED=false`).

- [ ] **T4.1 (Red-First Night Watch, Proactive Monitor & Phase 6 Gate Tests):** Create `tests/test_phase6_night_watch_and_gate.py` and confirm failure (`NO_PROXY=127.0.0.1,localhost uv run pytest tests/test_phase6_night_watch_and_gate.py`) covering:
  - `NightWatchController` acquires `SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)`, keeps `SafetyGate` `RED` gates fail-closed, and always resets `ES_CONTINUOUS` + calls `LockWorkStation()` (`shell=False`) in `try/finally` on normal exit and simulated exceptions.
  - `ProactiveMonitor` stays disabled by default (`SUSHI_CLIPBOARD_WATCH_ENABLED=false`), skips Windows clipboard privacy formats (`ExcludeClipboardContentFromMonitorProcessing` / `CanIncludeInClipboardHistory`) without reading text, bounds reads to `8 KB`, runs `redact_secrets()` before traceback matching, and emits disk low-water alerts below `SUSHI_DISK_LOW_MB` inside `WatchdogSupervisor`.
  - `scripts/verify_phase6.py` enforces `NO_PROXY=127.0.0.1,localhost`, `trust_env=False`, `>= 85%` coverage, `ruff`, `mypy --strict`, zero `torch`, `< 50 ms` fast-path p99, `<= 384 MB` live RSS, `0.00 MB` lazy-import idle check (`mss`/`PIL`/`openpyxl`/`pypdf` absent from `sys.modules` on boot), and `audit_harness_budget.py` + `agentshield_audit.py`.
- [ ] **T4.2 (Implement `night_watch.py`, `proactive_monitor.py`, Watchdog/CLI/Lifespan Wiring & `verify_phase6.py`):**
  - Implement `src/sushi/body/night_watch.py` and `src/sushi/body/proactive_monitor.py`.
  - Wire 60s disk-space check in `src/sushi/body/watchdog.py`, lifespan startup/shutdown cleanup in `src/sushi/server/app.py`, and `sushi night-watch` CLI subcommand in `src/sushi/__init__.py`.
  - Implement `scripts/verify_phase6.py`.
- [ ] **T4.3 (Full Gate Verification & Phase 6 Closure):**
  - Run `NO_PROXY=127.0.0.1,localhost uv run python scripts/verify_phase6.py --live`, `uv run python scripts/audit_harness_budget.py`, `uv run python scripts/agentshield_audit.py`, and `uv run python scripts/update_graph.py`.
  - Update `implementationprogress.md` and evidence-gated `lessons.md` (`<= 200` lines), verify clean `git status`, and commit `feat(phase6): add NightWatchController, ProactiveMonitor, and verify_phase6 live gate`.
