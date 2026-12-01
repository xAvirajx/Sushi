# Phase 2 Tasks — Local Windows Body, Wake/Wispr & 4-Tier GUI Pyramid

**Rule:** Strict Red-first TDD (`tests/` written and verified failing before implementation in every slice). Zero `except: pass`, zero `shell=True`, `ruff check` + `mypy --strict` clean, and zero regression on the existing `88` Phase 1A/1B tests.

---

# Part A — Core Local Body (Chat 2: Slices 1–3)

## Slice 1 — Config Aliases, Execution Safety Gate & OS Primitives
**Dependencies:** Phase 1B baseline (`src/sushi/core/{config.py,memory.py}`, `src/sushi/server/app.py`).
**Minimal `uv add`:** `uv add "pycaw; sys_platform == 'win32'" "comtypes; sys_platform == 'win32'"`
**RAM Impact:** `+4 MiB` steady-state RSS.

- [ ] **T1.1 (TDD Tests):** Create `tests/test_safety_and_os_primitives.py` covering:
  - `SushiConfig` loads Phase 2 aliases (`VOICE_BACKEND`, `WATCHDOG_SOFT_MB`, `WATCHDOG_HARD_MB`, `BROWSER_CDP_URL`, `WISPR_HOTKEY`) alongside `SUSHI_*` defaults and rejects `WATCHDOG_HARD_MB > 500`.
  - `SafetyGate` classifies every Tier 0–3 tool into `SafetyTier.GREEN`, `SafetyTier.YELLOW`, or `SafetyTier.RED` (normalizing `"amber"` → `YELLOW`, forcing `RED` on `shell`, non-allowlisted binary launch, delete/overwrite, `.env`/registry/Task Scheduler, browser submit/pay/password, or destructive UIA labels).
  - `Green` executes immediately; `Yellow` logs `audit_log` + non-blocking toast (or `3s` abortable countdown callback when `countdown_s > 0`); `Red` creates `pending_approvals` (`120s` TTL), emits `approval_request` event, resumes on `approve`, raises `ApprovalDeniedError` on `deny`, and **fails closed** with `ApprovalTimeoutError` + `status='expired'` on timeout (cleaning up the `asyncio.Event` entry).
  - `os_primitives.py` cleanly implements allowlisted app launch (`shell=False`), `EnumWindows` focus, `LockWorkStation`, `pycaw`/shell volume get/set/mute (mocked COM/ctypes), clipboard read/write, and workspace-jailed `create_folder`/`create_new_file` (rejecting `..` traversal, non-workspace paths, and overwriting existing non-empty files), raising structured `OSPrimitiveError` with zero silent `except: pass`.
- [ ] **T1.2 (Config & Memory Extensions):**
  - Update `src/sushi/core/config.py` with `voice_backend`, `wispr_hotkey`, `browser_cdp_url`, `bridge_idle_ttl_s`, and `WATCHDOG_SOFT_MB`/`WATCHDOG_HARD_MB` alias fallback.
  - Add `expire_approval(request_id)` / `log_audit(event_type, actor, payload)` helper on `MemoryStore` in `src/sushi/core/memory.py` + resolution callback hook for instant `asyncio.Event` wake on `resolve_approval()`.
- [ ] **T1.3 (Safety Gate & OS Primitives):**
  - Create `src/sushi/body/__init__.py`.
  - Implement `src/sushi/body/safety.py` (`SafetyTier`, `ExecutionRequest`, `ExecutionResult`, `SafetyGate`, `ApprovalRequiredError`, `ApprovalDeniedError`, `ApprovalTimeoutError`).
  - Implement `src/sushi/body/os_primitives.py` (`OSPrimitiveError`, `APP_ALLOWLIST`, `launch_allowlisted_app`, `focus_window_by_title`, `lock_workstation`, `get_master_volume`, `set_master_volume`, `read_clipboard`, `write_clipboard`, `list_windows`, `create_workspace_item`).
- [ ] **T1.4 (Slice 1 Gate):** Run `uv run pytest tests/test_safety_and_os_primitives.py`, `uv run ruff check`, `uv run mypy src`.

---

## Slice 2 — `<50 ms` Regex Fast-Path
**Dependencies:** Slice 1 (`SafetyGate`, `os_primitives.py`, `MemoryStore`).
**Minimal `uv add`:** None (stdlib `re`, `time`, `asyncio`, `psutil`).
**RAM Impact:** `+1 MiB` steady-state RSS; **p99 `< 50 ms`**.

- [ ] **T2.1 (TDD Tests & Latency Benchmark):** Create `tests/test_fast_path.py` covering:
  - Deterministic `fullmatch` matching for: time/date/battery/system_status/binary arithmetic (`Green`), `set timer for <N> seconds/minutes` (`Green`), `mute`/`unmute`/`volume up`/`volume down`/`set volume <0-100>`/`lock screen` (`Yellow` audit-logged, non-blocking toast), `open <allowlisted_app>` (`Yellow`), and `focus <window_title>` (`Yellow`).
  - Compound/ambiguous prompts (e.g., `"open notepad and delete secrets"`, `"explain quantum computing"`) return `FastPathResult(matched=False, ...)` and fall through cleanly to `LLMRouter`.
  - Pre-LLM wiring test in `src/sushi/server/app.py`: `_stream_chat_turn()` resolves fast-path hits **without** calling `llm_router.stream()`, and persists the turn to `MemoryStore`.
  - Automated benchmark test running `1,000` mixed fast-path queries (with mocked OS calls) asserting **p99 `< 50.0 ms`** (target `< 5 ms` pure match+dispatch).
- [ ] **T2.2 (Fast-Path Implementation & Server Hook):**
  - Implement `src/sushi/body/fast_path.py` (`FastPathResult`, `FastPathError`, `TimerManager`, `FastPathRouter`, `try_fast_path()`).
  - Wire `FastPathRouter` into `_stream_chat_turn()` in `src/sushi/server/app.py` ahead of `llm_router.stream()`.
- [ ] **T2.3 (Slice 2 Gate):** Run `uv run pytest`, `uv run ruff check`, `uv run mypy src`.

---

## Slice 3 — `500 MB`-Capped Process-Tree Watchdog
**Dependencies:** Slice 1 (`config.py`), Phase 1A `src/sushi/channels/urgent_alerts.py`.
**Minimal `uv add`:** None (`psutil` already in `pyproject.toml`).
**RAM Impact:** `< 25 MiB` outer supervisor RSS; caps child tree at `384 MB` soft / `500 MB` hard.

- [ ] **T3.1 (TDD Tests):** Create `tests/test_watchdog.py` covering:
  - `process_tree_rss_mb(pid)` aggregates root + recursive child RSS accurately using `psutil` (returning `0.0` cleanly on exited processes, zero silent `except: pass`).
  - State machine transitions: `HEALTHY` (`< 384 MB`) → `SOFT_REAP` (`>= 384 MB`: invokes idle-bridge reaper + `gc.collect()` + logs `WARNING`) → `HARD_KILL_BACKOFF` only after `2` consecutive `>= 500 MB` samples (single transient spike does NOT kill).
  - Simulated `> 500 MB` child breach: terminates tree (`terminate()` → `kill()` fallback), calls `send_urgent_alert()` (`ntfy` Priority 5), and schedules bounded exponential backoff (`2s`, `4s`, `8s`).
  - Crash-loop circuit breaker: `>= 5` hard restarts within `10 min` transitions to `CIRCUIT_OPEN`, fires `ntfy` Priority 5 alert, and halts restarts.
- [ ] **T3.2 (Watchdog Implementation & CLI Subcommand):**
  - Implement `src/sushi/body/watchdog.py` (`WatchdogState`, `WatchdogSnapshot`, `WatchdogCapExceededError`, `process_tree_rss_mb`, `kill_proc_tree`, `WatchdogSupervisor`, `python -m sushi.body.watchdog`).
  - Add `sushi watchdog` subcommand in `src/sushi/__init__.py` (reusing `WatchdogSupervisor`).
- [ ] **T3.3 (Part A Handover Check):** Run full `uv run pytest`, `uv run ruff check`, `uv run mypy src`, update `implementationprogress.md`, refresh Graphify (`python scripts/update_graph.py`), and commit Part A cleanly on `main`.

---

# Part B — Hands, Browser & Desktop Voice Wake (Chat 3: Slices 4–7)

## Slice 4 — Unified Cua Driver + Windows-MCP Adapter
**Dependencies:** Slice 1 (`SafetyGate`, `os_primitives.py`), Slice 3 (`WatchdogSupervisor` idle reap hook).
**Minimal `uv add`:** `uv add mcp` (official lightweight MCP Python client/stdio SDK, `~12 MiB` when active).
**RAM Impact:** `0 MiB` idle / `~90 MiB` active (`60s` idle reap).

- [ ] **T4.1 (TDD Tests):** Create `tests/test_cua_mcp.py` (100% mocked subprocess/stdio transport — CI never moves the real mouse) covering:
  - Lazy spawn on first Tier 2 action (`windows-mcp` primary UIA vs `cua-driver` synthetic cursor fallback) and automatic process termination after `SUSHI_BRIDGE_IDLE_TTL_S` (`60s`) idle (plus immediate reap when `WatchdogSupervisor` calls `reap_idle()`).
  - Every UIA/Cua action (`get_desktop_state`, `click`, `type`, `scroll`, `hotkey`) routes through `SafetyGate`: `get_desktop_state` is `Green`, non-destructive `click`/`type` runs `Yellow` (`3s` abortable countdown), and elevated/terminal/destructive button labels (`send|submit|delete|remove|pay|buy|confirm|install|uninstall`) escalate to `Red` and block on `[Approve]`/`[Deny]` (`120s` fail-closed).
  - Missing `windows-mcp`/`cua-driver` binary or Session 0 empty window list raises `BridgeUnavailableError` with structured context (never silent `except: pass`).
- [ ] **T4.2 (Cua/Windows-MCP Adapter Implementation):**
  - Implement `src/sushi/body/cua_mcp.py` (`BridgeUnavailableError`, `UiaAction`, `CuaMcpBridge`, `reap_idle()`).
- [ ] **T4.3 (Slice 4 Gate):** Run `uv run pytest tests/test_cua_mcp.py`, `uv run ruff check`, `uv run mypy src`.

---

## Slice 5 — Lightweight CDP Browser Harness
**Dependencies:** Slice 1 (`SafetyGate`), Slice 3 (RSS check & idle reap).
**Minimal `uv add`:** None (uses `httpx` + `websockets` already pulled by `uvicorn[standard]`).
**RAM Impact:** `0 MiB` idle / `~10 MiB` attach-only CDP (`~220 MiB` if explicit opt-in bounded headless).

- [ ] **T5.1 (TDD Tests):** Create `tests/test_browser_harness.py` (mocked `/json/version` HTTP + WebSocket CDP frames) covering:
  - Attach-only default (`BROWSER_CDP_URL=http://127.0.0.1:9222`): discovers existing Chrome/Edge target, runs `list_tabs`, `page_info`, `goto_url`, `click_at_xy`, `type_text`, `browser_screenshot` without launching a child browser.
  - When `BROWSER_CDP_URL` is unreachable and `allow_bounded_headless=False` (default), fails fast with `BrowserCdpUnreachableError` (`0 MB` spawned).
  - When `allow_bounded_headless=True`, checks RSS headroom (`current_rss + 220 < WATCHDOG_HARD_MB`) before launch and guarantees `kill_proc_tree` in `try/finally` + `60s` idle reap even on exceptions.
  - `SafetyGate` integration: `list_tabs`/`page_info`/`browser_screenshot` = `Green`; `goto_url`/safe `click_at_xy` = `Yellow`; form `submit`/`pay`/`checkout`/`send`/password inputs/mutating `js()` = `Red` (fail-closed `120s`).
- [ ] **T5.2 (Browser Harness Implementation):**
  - Implement `src/sushi/body/browser_harness.py` (`BrowserCdpUnreachableError`, `BrowserHarness`, `reap_idle()`).
- [ ] **T5.3 (Slice 5 Gate):** Run `uv run pytest tests/test_browser_harness.py`, `uv run ruff check`, `uv run mypy src`.

---

## Slice 6 — Desktop Voice Wake (Double-Clap DSP + Silero VAD ONNX + Wispr/Groq)
**Dependencies:** Slice 2 (`FastPathRouter`), Phase 1A Groq STT config (`GROQ_API_KEY`, `SUSHI_GROQ_STT_MODEL`).
**Minimal `uv add`:** `uv add numpy onnxruntime sounddevice` (zero `torch`/`torchaudio`, zero `ffmpeg`).
**RAM Impact:** `~45 MiB` steady-state (`1` ORT thread); `0 MiB` idle for ephemeral dictation pill.

- [ ] **T6.1 (TDD Tests with Synthetic WAV Fixtures):** Create `tests/test_voice_wake.py` generating deterministic in-memory PCM/WAV fixtures (stdlib `wave` + `numpy`) covering:
  - **Double-Clap DSP (`clap_vad.py`):**
    - Positive: two sharp `30 ms` impulses (`peak >= 0.35`, `>= 6x` RMS) spaced `300 ms` apart trigger wake (`WakeEvent`).
    - Negative rejects: single clap, rapid mechanical keyboard chatter (`80 ms` gap `< 150 ms`), slow knock (`900 ms` gap `> 700 ms`), sustained `300 ms` speech/hum (`> 90 ms` impulse duration), and post-trigger `2.0s` cooldown suppression.
  - **Silero VAD ONNX (`clap_vad.py`):**
    - Processes `512`-sample (`32 ms`, `16 kHz`) chunks with `64`-sample context and `(2, 1, 128)` recurrent state (`1` ORT thread), emitting speech start (`>= 0.5`) and end (`700 ms` silence / `20s` cap) into an in-memory WAV `io.BytesIO`.
  - **Wispr & Groq Handoff (`wispr_bridge.py`):**
    - `VOICE_BACKEND=wispr` (Wispr running): creates ephemeral capture pill, injects `WISPR_HOTKEY` (`ctrl+win+space`) via mocked `SendInput`, captures dictated text, destroys pill, and routes to `FastPathRouter` → agent fallback.
    - `VOICE_BACKEND=groq` (or automatic fallback when Wispr process is absent): sends VAD-trimmed WAV `BytesIO` to Groq `whisper-large-v3` (banned models rejected) and routes transcript cleanly.
- [ ] **T6.2 (Voice Wake & Bridge Implementation):**
  - Implement `src/sushi/voice/__init__.py` and `src/sushi/voice/clap_vad.py` (`DoubleClapDetector`, `SileroVadGate`, `AudioDeviceUnavailableError`, `WakeEvent`).
  - Implement `src/sushi/voice/wispr_bridge.py` (`WisprBridge`, `VoiceBackendError`, `DictationResult`, `send_hotkey()`, `transcribe_groq_wav()`).
  - Add lightweight `scripts/download_silero_vad.py` (or auto-fetch verified `silero_vad.onnx` into `data/models/silero_vad.onnx` with SHA check; gitignored).
- [ ] **T6.3 (Slice 6 Gate):** Run `uv run pytest tests/test_voice_wake.py`, `uv run ruff check`, `uv run mypy src`.

---

## Slice 7 — End-to-End Phase 2 Verification, Session 1 Installer & Closure
**Dependencies:** Slices 1–6 complete.
**Minimal `uv add`:** None.

- [ ] **T7.1 (Session 1 Task Scheduler Installer):** Create `scripts/install_session1_task.ps1` registering Task Scheduler task (`LogonType Interactive`, *"Run only when user is logged on"*, launching `uv run sushi watchdog` inside Session 1, with `-Uninstall` / `-DryRun` flags).
- [ ] **T7.2 (Automated Verification Gate):** Create `scripts/verify_phase2.py` running:
  - Full `uv run pytest`, `uv run ruff check`, `uv run mypy src` (`>= 85%` coverage across `sushi.body`, `sushi.voice`, `sushi.core`, `sushi.server`).
  - Fast-path `1,000`-query benchmark verifying **p99 `< 50 ms`**.
  - Red-tier fail-closed block + timeout verification.
  - Watchdog simulated `> 500 MB` child breach → tree kill + `ntfy` Priority 5 mock trigger + backoff circuit check.
  - Synthetic double-clap WAV + VAD + `groq` STT mock round-trip.
  - Live local server RSS check (`<= 384 MB` pass / `> 500 MB` hard FAIL), plus optional `--live` flag for real Windows Session 1 mic/volume/CDP checks.
- [ ] **T7.3 (End-of-Phase Protocol):** Run `uv run python scripts/verify_phase2.py`, refresh Graphify (`python scripts/update_graph.py`), update `implementationprogress.md` and `lessons.md`, verify zero secrets/bloat in `git status`, and commit atomically on `main`.
