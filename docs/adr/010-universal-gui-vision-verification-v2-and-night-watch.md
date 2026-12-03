# ADR 010: Universal GUI, Tier 3 Cloud Vision, Verification Loop v2 & Night Watch

- **Status:** Accepted (Phase 6 Architectural Lock-In; extends ADR 003, ADR 006, ADR 007, & ADR 008; follows ADR 009)
- **Date:** 2026-12-03
- **Context:** Phases 0–5 (`v1.0.0`) delivered the portable core, free LLM router, WAL+FTS5 memory, Installable Sushi PWA, Cloudflare 24/7 hybrid relay, Windows Session 1 Local Body (`FastPathRouter`, `SafetyGate`, `WatchdogSupervisor`, `CuaMcpBridge`, `BrowserHarness`, `VoiceWakeWorker`), 4-Stage Verification Loop, `AgyCliBackend`, and bounded headless batch automation. Phase 6 closes the remaining desktop-automation, non-code verification, and overnight monitoring gaps while honoring HP EliteBook 840 G2 constraints (`<= 384 MB` live RSS, `500 MB` hard watchdog ceiling, zero `torch`/OmniParser/Electron/Docker, zero Admin privileges, and strictly ₹0 forever).

---

## Decision

### 1. 4-Tier Execution Pyramid & Tier 3 Cloud Vision Grounding (`src/sushi/body/vision_grounding.py`, `src/sushi/core/router.py`)
1. **Capture & DPI Coordinate Grounding:**
   - Capture target HWND pixels via Win32 `ctypes` `PrintWindow(..., PW_RENDERFULLCONTENT=2)` when occluded/window-bound, and multi-monitor/screen regions via pure-Python `mss` (MIT).
   - Enable Per-Monitor v2 DPI awareness (`SetProcessDpiAwarenessContext(-4)`) and map normalized `[0..1000]` Vision box coordinates through target window/monitor `(left, top, width, height)` physical offsets so 100%/125%/150% DPI scaling and secondary monitors click accurately.
   - Lazy-import `Pillow` (MIT/HPND) inside Tier 3 capture paths only (`0.00 MB` idle RSS delta; `~8 MB` transient) to resize images to `<= 1280px` max edge (`<= 512 KB`) before encoding `ImagePart` payloads into `LLMRouter` (Gemini `inlineData` / OpenRouter `image_url`).
2. **Verify-After-Click, Privacy Gate & Rate Guard:**
   - Default capture scope is the **target HWND crop** (falling back to active monitor only for desktop-wide navigation).
   - **Sensitive-Window Blocklist (`VISION_PRIVACY_BLOCKED`):** Refuse Cloud Vision upload (fail closed or require `RED` approval) if the target/foreground window title matches credential/secret patterns (`1Password`, `Bitwarden`, `KeePass`, `Credential Manager`, `Windows Security`, `.env`, `Registry Editor`, password/incognito prompts).
   - Cap Tier 3 Vision loops at `max_vision_steps=5` per task (`SUSHI_VISION_MAX_STEPS=5`), executing clicks via Tier 2 (`CuaMcpBridge`) or Win32 `SendInput` (`os_primitives.py`) and re-capturing `after.png` to verify state transition.

### 2. `Windows-MCP` Secondary Actuator, Cua Cursor Probe, Amber Consent & `USER_CONTROL`
1. **`Windows-MCP` Integration (`src/sushi/body/cua_mcp.py`):**
   - Launch `cursortouch/windows-mcp` lazily via `windows-mcp serve --transport stdio --exclude-tools PowerShell,Registry` (`shell=False`, `scrub_child_env()`, `0 MB` idle, `60s` idle reap) so all shell/registry mutations remain gated by Sushi's `SafetyGate`.
2. **Cua Synthetic Cursor Probe (`trycua/cua#8031` Guard):**
   - Immediately after spawning `cua-driver`, execute a fast non-destructive cursor capability probe (`GetCursorPos` delta check on a 1 px reversible nudge or explicit tool self-test). If Cua silently no-ops, mark `cua-driver` degraded and automatically fall back to Win32 `SendInput` (`os_primitives.py`).
3. **Amber Consent Overlay (`src/sushi/body/consent_overlay.py`):**
   - Render an amber `~4 px` screen-edge frame + compact countdown pill using pure `ctypes` Win32 layered click-through window styles (`WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST | WS_EX_TOOLWINDOW`), `< 1 MB` RAM, zero Tkinter/Electron, destroyed deterministically in `try/finally` on completion, abort, or takeover.
4. **Non-Admin Physical `USER_CONTROL` Takeover (`src/sushi/body/user_control.py`):**
   - Poll `GetLastInputInfo()`, `GetCursorPos()`, and `GetAsyncKeyState(VK_ESCAPE)` every `40 ms` **strictly while Tier 2/3 GUI actuation is running** (`0%` CPU / `0 MB` idle, zero global `SetWindowsHookEx` hooks, zero Admin rights, zero Defender AV flags).
   - Any physical `Esc` press or cursor divergence (`> 15 px` outside Sushi's commanded move) immediately halts GUI actuation, tears down the amber overlay, transitions the ticket to `USER_CONTROL`, logs to SQLite `audit_log`, and notifies the PWA.

### 3. Generalized Verification Loop v2 (`src/sushi/verification/`)
1. **Non-Code Evidence Collectors (`src/sushi/verification/collectors.py`):**
   - Lazy-imported pure-Python collectors (`0.00 MB` idle):
     - `.xlsx` via `openpyxl` (`data_only=True` + formula scan for `#REF!`, `#VALUE!`, `#NAME?`, `#DIV/0!`, `#N/A`).
     - `.pdf` via `pypdf` (non-empty page/text verification).
     - Directory diffs (`before`/`after` `pathlib` + `sha256` manifest) and HTTP `200` external receipt verification (`httpx`).
   - All scraped DOM, PDF, spreadsheet, clipboard, and screen-OCR text is wrapped inside per-run nonce-delimited `<untrusted_evidence nonce="...">` **Untrusted Data Envelopes** (`evidence.py`) to defeat indirect prompt injection.
2. **Stage 3 Visual VLM Critic (`src/sushi/verification/critic.py`, `LLMRouter`):**
   - Extend `LLMRouter` (`ChatMessage.images`) to dispatch `before.png` + `after.png` to an **independent cross-provider VLM** (`generator_provider != critic_provider` always: `openrouter` `:free` vision when `gemini` drove Tier 3; `gemini` or `openrouter` vision when non-Gemini/deterministic Tier 1–2 drove the action).
   - Emits strict JSON `VisualCriticVerdict` (`verdict: "PASS" | "PATCH" | "ESCALATE"`, `confidence`, `unmet_criteria`, `weakest_assumptions`, `retry_hint`). On `RouterExhaustedError` or same-provider conflict, fails closed (`CRITIC_UNAVAILABLE`) into human escalation—never self-grades or soft-passes.
3. **Stage 4 Attempt-3 Pyramid Tier-Shift & Interactive PWA Escalation Card (`pipeline.py`, `escalation.py`, `app.py`, `app.js`):**
   - For `GREEN`/`YELLOW` tasks, Attempts 1–2 retry in-tier; Attempt 3 automatically shifts up one Execution Pyramid tier (Tier 1 DOM → Tier 2 UIA → Tier 3 Cloud Vision). `RED` tasks halt immediately on Attempt 1 failure.
   - On Attempt 3 failure, `ESCALATE`, `CRITIC_UNAVAILABLE`, or `USER_CONTROL`, emits `verification_escalated` via WebSocket and suspends an `EscalationWaiter` (`SUSHI_APPROVAL_TTL_S=120.0` fail-closed timeout). The PWA renders an interactive Escalation Card with `[Retry with Hint]`, `[Take Over]`, and `[Abort]` (WS `escalation_response` + `POST /api/verifications/{ticket_id}/respond` HTTP fallback).

### 4. Overnight `"Night Watch"` & Proactive Monitors (`src/sushi/body/night_watch.py`, `proactive_monitor.py`)
1. **`NightWatchController`:**
   - Explicit opt-in runtime profile (`OFF` by default; `sushi night-watch` CLI or `SafetyTier.YELLOW` toggle).
   - Acquires `ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)` (keeps CPU awake while allowing LCD display off; auto-reverts if process crashes; zero `powercfg` admin plan edits).
   - Never relaxes `SafetyGate`: `RED` actions still block fail-closed (`120s` TTL + `ntfy` P5).
   - On exit/abort/shutdown (`try/finally`), resets `SetThreadExecutionState(ES_CONTINUOUS)` and executes `LockWorkStation()` (`shell=False`, `SUSHI_NIGHT_WATCH_LOCK_ON_EXIT=true`).
2. **`ProactiveMonitor` (Clipboard Traceback & Disk-Space Watchdog):**
   - **Clipboard Traceback Watcher:** Opt-in (`SUSHI_CLIPBOARD_WATCH_ENABLED=false` default), polls `GetClipboardSequenceNumber()` every `2s` (`0%` CPU idle), checks Windows clipboard privacy formats (`ExcludeClipboardContentFromMonitorProcessing` / `CanIncludeInClipboardHistory`) and skips immediately if present, bounds reads to `8 KB`, runs `redact_secrets()` *before* traceback regex matching, and never persists raw secrets.
   - **Disk-Space Watchdog:** `shutil.disk_usage()` check inside `WatchdogSupervisor` every `60s`, logging `WARNING` + `ntfy` alert below `SUSHI_DISK_LOW_MB=1024`.

---

## Alternatives Considered
- **Local OmniParser v2 / `torch` / `pypdfium2` / `windows-capture`:** Rejected for violating the `<= 384 MB` RSS budget, zero-`torch` rule, and low-RAM Windows 11 footprint.
- **Global `SetWindowsHookEx` (`WH_KEYBOARD_LL`/`WH_MOUSE_LL`) & `powercfg` edits:** Rejected because global low-level hooks trigger Defender AV heuristics and `powercfg` mutates persistent OS power schemes across crashes.
- **Same-provider Gemini fallback on Visual VLM Critic:** Rejected per ADR 007 cross-provider independence invariant; outages fail closed to interactive escalation instead.

## Consequences & Budgets
- **Dependency Additions (`pyproject.toml`):** `mss`, `pillow`, `openpyxl`, `pypdf` (all MIT/BSD-3, zero `torch`) strictly lazy-imported (`0.00 MB` steady-state idle RSS delta on `sushi start`, keeping live RSS near `~66–120 MB` `<= 384 MB` and `< 50 ms` fast-path p99 untouched).
- **Zero Silent Catches & Fail-Closed Lifecycle:** Every overlay window, `SetThreadExecutionState` handle, `UserControlMonitor` poll task, and `EscalationWaiter` cleans up deterministically in `try/finally` and app lifespan shutdown.
