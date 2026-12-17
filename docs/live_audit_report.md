# Project Sushi (`D:\Sushi V2`) — Live End-to-End Audit Report

**Audit Date:** 2026-12-17  
**Baseline Commit:** `2b05d0f` (`## main...origin/main [ahead 19]`, clean working tree prior to report)  
**Environment:** Windows 10 64-bit (`10.0.19045.0`), Python `3.14.7` (`uv 0.13.10`), Rust `sushi_native` (`vpyo3`, 6/6 modules), Playwright Chromium + live Win32 desktop (`1366x768` native monitor & `1440x900` / `390x844` Playwright viewports).  
**Safety & Clean-Room Constraints Observed:** Zero modifications made to `src/`, `rust/`, `static/`, `tests/`, `scripts/`, or `.agents/skills/`. Zero secrets printed. All destructive SafetyGate / Red-Team probes executed against local harmless `runs/audit/safety_sandbox.html` and isolated Notepad test windows. All spawned daemons (`sushi start`, `http.server 8799`, `sushi mcp`) and test windows closed cleanly at teardown.

---

## 1. Executive Verdict & Build Health Scorecard

- **Scorecard (35 Audited Items Across Phases 0–4):**
  - **16 `PASS`**
  - **11 `PARTIAL`**
  - **7 `FAIL`**
  - **1 `MANUAL_HARDWARE_CHECK`**
- **Overall Verdict for Daily Personal AI Assistant Use: NOT READY (HOLD FOR BATCH 1 FIXES)**

The core native Windows substrate (`rust/sushi_native`: UIA COM tree including background windows, `zoom_region`, password field `[REDACTED]`, Single-App Private Mode pixel masking, `>6px` mouse/double-`Esc` `NativeInputGuard`, and `WS_EX_TRANSPARENT` click-through `GuideHud`) and static tooling (`doctor`, `cargo test`, `ruff`, `mypy`, `sushi mcp` security middleware) are remarkably strong. However, **three P0 integration/security bugs** and **four P1 runtime bugs** make the live PWA assistant unsafe or unreliable for daily driving right now:

1. **P0 — PWA Chat Bypasses All 4 Execution Modes & `SafetyGate` v2 Semantic Checks:** Setting the UI to `Dry-Run` or `Background` does not control chat actions at all; chat typed `"DRYRUN_AUDIT_999"` directly into Notepad while `Dry-Run` was active.
2. **P0 — Emergency `STOP` Permanently Wedges Automated Execution Until Restart:** Clicking `STOP` in `/`, `/m`, the Presence Pill, or `sushi_stop` in MCP latches `SafetyGate._user_control_active = True`, which is never cleared outside `ActionExecutor.arm()` (only called in `Drive` mode).
3. **P0 — `--exclude-app` Privacy Masking Bypassed Live on Screen:** Transparent click-through overlays (`Wispr Flow.exe` `'Status'`) act as opaque Z-order occluders, leaving 63.4% of excluded `chrome.exe` pixels (including `Pay ₹4,999` and the password input) exposed, while `extract_uia_tree_with_privacy_rust()` leaks all 36 excluded Chrome UIA controls and `observer.py:678` hardcodes `privacy_redacted=False`.

---

## 2. Complete Feature-by-Feature Audit Matrix

| # | Feature | Phase | Status | Live Evidence Observed | Latency / Metric |
|---|---|---|---|---|---|
| 1 | `uv run sushi doctor` preflight | 0 | **PASS** | `Summary: 10 PASS, 0 WARN, 0 FAIL`; Python `3.14.7`, `rust_sushi_native` 6/6, `WinVaultKeyring` `acc1..acc3=ready`, Tailscale Funnel OFF | `189 ms` – `10,479 ms` |
| 2 | Rust `cargo test` (`sushi_native`) | 0 | **PASS** | `26 passed; 0 failed` unit tests + `2 passed; 0 failed` integration tests (`runs/audit/00_cargo_test.txt`) | `1.32 s` total |
| 3 | Static checks (`ruff`, `mypy`) & 4 previously failing pytest files | 0 | **PASS** | `ruff check .` 0 errors; `mypy src` 0 issues (144 files); 4 pytest files `22 passed` (`runs/audit/00_pytest_4files.txt`) | `14.23 s` pytest |
| 4 | Tailscale privacy (`funnel` / `serve` status) | 0 | **PASS** | Funnel OFF; private Tailnet HTTPS proxy -> `http://127.0.0.1:8090` (`tail5469ba.ts.net (tailnet only)`) | `295.6 ms` |
| 5 | Live server boot & HTTP auth / core endpoints (`uv run sushi start`) | 0 | **PASS** | Unauth `/api/outbound-log` & `/api/presence/status` returned `401`; `/`, `/m`, `/api/health`, login + auth endpoints all `200 OK` | `/`: `43,519 B`, `/m`: `4,540 B` |
| 6 | Live Python server memory (`RSS_MiB`) | 0–4 | **PASS** | `157.29 MiB` startup, `168.15 MiB` active post-chat, `53.22 MiB` idle (`240.06 MiB` private commit), `<= 384 MiB` target / `500 MiB` cap | Peak observed `168.15 MiB` |
| 7 | Desktop `/` UI load, auth, WS `/ws`, & Canvas 2D idle discipline | 1 | **PASS** | WS `/ws` connected (`Online`), theme dark `rgb(21,18,15)`, 0 console/page errors, `0` Canvas redraws in 600 ms (`0 Hz`) | `1440x900`, `overflowX=false` |
| 8 | Desktop `/` mode switcher, Private toggle, Inspector tabs, Command Palette, Outbound Panel | 1 | **PARTIAL** | All buttons/6 tabs/panels API `200` and sync `/api/presence/status`; Command Palette (`21` actions) lacks execution mode, Private Mode, STOP, and Outbound Log entries | `200 OK` all APIs |
| 9 | Emergency `STOP` (`/` button, `/m` STOP, Pill STOP, MCP `sushi_stop`) & resume | 1–4 | **FAIL** | Triggers abort (`200 OK`), but latches `SafetyGate._user_control_active = True` permanently; FastPath, Background, Guide, Dry-Run & MCP `sushi_act` all stay bricked until restart | Permanent until restart |
| 10 | Broadwell-U GPU wall (`backdrop-filter`, `box-shadow`, radius, `style=""`) & `1366x768` geometry | 1 | **FAIL** | `backdrop-filter: 0`, WebGL: `0`; however **9 elements** use blurred `box-shadow`, **178** use `border-radius > 2px` (`999px`..`10px`), **16** inputs have `style=""`, and at `1366x768` `#telemetry-meter-pill` overlaps `#mode-one-shot-btn` by `72px x 26px` | `72px x 26px` collision |
| 11 | Desktop live telemetry strip (`#telemetry-rss`, `#telemetry-mode`, `#cockpit-rss-datum`) | 1 | **FAIL** | Permanently frozen at `"RSS -- MB"`, `"--.- MB"`, `"MODE: LOCAL"` due to strict-mode `ReferenceError` on `rssTargetMb`/`rssMaxMb` (`app.js:444-445, 501-505`) swallowed in `app.js:543` | Never updates |
| 12 | Mobile `/m` UI (`390x844`) & desktop sync | 1 | **PARTIAL** | `overflowX=false`, `0` console errors, buttons `>= 48x48px`, `dry_run` & STOP sync with `/`; visual overlap of `[IDLE] [TTS O` behind `PRIV`, `Mute T...` clipped at right edge, Broadwell-U radius/shadow violations (`mobile.css`) | `390x844` viewport |
| 13 | Desktop chat streaming & `.tool-step-pill` rendering | 1 | **FAIL** | Conversational reply succeeded (`2,454 ms` / Groq `openai/gpt-oss-120b`); however `seenPillsMidTurn=[]`, `pillsAfterDone=[]`, `op-tools-list hidden` — `app.js:778-792` wipes/hides tools on `assistant_done` and `styles.css` defines `.op-tool-chip` instead of `.tool-step-pill` | `2,454 ms` chat turn |
| 14 | Persistent memory (`sqlite-vec` + FTS5) write & recall | 1 | **PARTIAL** | First fresh-session recall of `"Roasted Makhana"` / `"Indigo-904"` succeeded (`vec_enabled=true`, dim `384`, `gemini_cloud`); chat memory-write hallucinated non-existent `[Approve]` card, and 13-digit session timestamp triggered `PrivacyRouterGuard` `credit_card` false positive -> impossible `azure_foundry` `ConnectError` | 1st recall PASS; later turns `ConnectError` |
| 15 | Outbound payload log (`GET /api/outbound-log`) accuracy | 1, 3 | **PARTIAL** | Endpoint `200 OK`, secret scrubbing intact; however `app.py:2598-2600` hardcodes `masked_apps=()`, `uia_control_count=0`, `redacted_password_count=0`, and router errors omit entries | Hardcoded `0` metadata |
| 16 | Floating Win32 Presence Pill (`Sushi Pill`) & Circle-to-Search | 2 | **PARTIAL** | Pill `hwnd=525452` responsive (`0.17 ms` `WM_NULL`, `IDC_ARROW`), cycles modes cleanly; Circle-to-Search opened `SushiCircleOverlay_24640` with **zero `OverflowError`** and blocked on Chrome `"Save password?"` bubble; server log warns `wda_exclude_from_capture_failed` `hwnd=1966676` | `0.17 ms` `WM_NULL` |
| 17 | Local Fast-Path (`"system status"`, `"scroll down"`) | 2 | **PASS** | Both dispatched locally (`provider=fast_path`) with `0` cloud LLM calls and `0` outbound-log additions | `14 ms` / `18 ms` server (`17.4 ms` / `22.4 ms` client) |
| 18 | UIA Tree + Set-of-Marks (`#id`) + `zoom_region` (Foreground & Background Notepad) | 2 | **PASS** | FG Notepad `80.32 ms` / `18` controls (`DesktopObserver` `748.48 ms`); **BG Notepad `59.10 ms` / `18` controls** (`0 controls` bug resolved); `zoom_region` `0 px` delta on contained controls | `uia_ms`: `59.1–80.3 ms`; `capture`: `748.5 ms` |
| 19 | PWA chat execution mode enforcement (`Background` / `Dry-Run` / `Guide` / `Drive`) | 2 | **FAIL** | Chat desktop tool loop (`app.py:2656`) routes directly to `CuaMcpBridge`, completely ignoring `execution_mode`: `Dry-Run` typed `DRYRUN_AUDIT_999` into Notepad; `Background` stole focus (`fg=True`) | Total bypass |
| 20 | Direct `ActionExecutor` `Background` mode (cursor-free UIA + non-UIA elevation) | 2 | **PARTIAL** | Set Notepad text `'SUSHI_AUDIT_BG_OK_123'` via UIA `ValuePattern` with cursor stationary (`(1067,533)==(1067,533)`); non-Invoke `Text`/`Edit` returned `PatternUnsupported` + `suggested_mode='drive'`; raw `vision_coords` returned `ElementNotFound` instead of `PatternUnsupported` | Cursor `0 px` delta |
| 21 | Direct `ActionExecutor` `Dry-Run` mode (zero OS mutations) | 2 | **PASS** | Emitted `dry_run_action` payload with target coords/bbox and HUD preview; `0` DOM mutations in `safety_sandbox.html` | Simulation only |
| 22 | `Guide` mode + Win32 click-through `GuideHud` (`WS_EX_TRANSPARENT`, `WDA_EXCLUDEFROMCAPTURE`) | 2 | **PASS** | `hwnd=5046634` (`WS_EX_LAYERED\|WS_EX_TRANSPARENT\|WS_EX_TOPMOST\|WS_EX_NOACTIVATE`), clamped label `[1050,259,1358,285]` in `1366x768`, physical click passed through HUD onto `"Save / Settings"`, 2-turn `GuideSession` preserved (`step_indices=(0,1)`) | Clamped in bounds |
| 23 | Two-Brain `Drive` mode: `agy` planner + `LineParser` streaming + `DecisionBrain` + `plan_stale` | 2 | **FAIL** | With valid DSL, Step 1 dispatched before stream EOF (`619.63 ms` vs `1546.12 ms`), `decision_ms` `40.98–129.40 ms` (`<750 ms`), and window-pop `plan_stale` flushed & recovered (`44.93 ms`). **LIVE FAILURES:** `agy:gemini-4-hydrogen` hits AI Studio HTTP `ReadTimeout` (`gemini.py:234-240`), and `LineParseError` triggers unbounded tight-loop replanning (`25,811` replans / 30s) | `llm_first_line`: `619.6 ms`; `decision`: `41–129 ms`; `plan_stale`: `44.9 ms` |
| 24 | Spotify fast-path & GSMTC verification (`"Play Admiring You by Karan Aujla on Spotify"`) | 2 | **PARTIAL** | Clean URI normalization (`spotify:search:Admiring%20You%20by%20Karan%20Aujla`), strict artist/title matcher (rejects `Pharozen`), zero `+` / `spotify:search:` / `(status=Opened)` in reply; cold-start `shift+enter` started prior queued track `Unforgettable - French Montana`, correctly caught as mismatch | `12,953 ms` cold launch |
| 25 | Voice WS `/ws/live-voice`, Offline STT (`faster-whisper`), & `AudioBus` mic lease | 2 | **PARTIAL** | `/ws/live-voice` emitted `live_voice_ready`, single-arg `send_realtime_input` enforced, `OfflineSttEngine` (`tiny.en`) transcribed 1s WAV cleanly (zero `av 19` `metadata_errors`), server `mic_test` `200` (`audio_bus_shared`, zero `MME error 6`); standalone `AudioBus.acquire_mic_lease()` timed out after `2.0 s` right after `start()` | STT cold `21.96 s`; `acquire_mic_lease` `>2.0 s` timeout |
| 26 | Physical acoustic tests (hand-clap VAD wake & real voice speech into Realtek mic) | 2 | **MANUAL_HARDWARE_CHECK** | Cannot generate physical acoustic claps/voice in room during automated audit; software AudioBus/STT/WS paths audited in row #25 | Manual verification needed |
| 27 | `SafetyGate` v2 GUI irreversibility (`Send Email`, `Delete Forever`, `Pay ₹4,999`, `Password`) | 3 | **PARTIAL** | Direct `ActionExecutor` + MCP `sushi_act` caught 9/9 probes in `PENDING_CONFIRMATION` (exact app/control/category) with `0` sandbox DOM events / unchanged `#pwd`; PWA chat path (`desktop_tools.py:522-546` -> `gate.py:748-760`) skips `gate_gui_action()` if coordinate-only `click{x,y}` is used | 9/9 blocked on Executor/MCP; gap on chat `{x,y}` |
| 28 | `>6px` human mouse takeover & double-`Esc` modifier release | 3 | **PASS** | `409.42 px` mouse delta tripped `cursor_divergence` (`flushed=2`, `queued=0`, `notepad_text=''`); double-`Esc` aborted with `VK_SHIFT`/`VK_CONTROL`/`VK_MENU`/`VK_LWIN` all `False` | Instant abort; `0` queued |
| 29 | Password redaction (`[REDACTED]`) & Single-App Private Mode (locked to Notepad) | 3 | **PASS** | Raw Rust UIA & `DesktopObserver` redacted `#21 Password Field` (`is_password=True`, `value='[REDACTED]'`); `05_private_masked.png` masked `5,475/5,475` (`100%`) off-target pixels in Deep Espresso `#15120F`/`#887E72 MASKED`, `0` leaked Chrome controls | `100%` off-app pixel mask |
| 30 | `--exclude-app chrome.exe` pixel masking & UIA isolation | 3 | **FAIL** | `05b_exclude_chrome.png` + `probe_phase3_pixel_and_outbound.py`: **`2,746/4,331` (`63.4%`) sampled Chrome pixels unmasked** (including `Pay ₹4,999` & password box) due to `Wispr Flow.exe` overlay occluder; **all `36` Chrome UIA controls leaked**; `observer.py:678` hardcoded `privacy_redacted=False` | `63.4%` pixel leak; `36` UIA controls leaked |
| 31 | `sushi mcp` HTTP transport security (Bearer, `Origin`, `Host` DNS rebinding) | 4 | **PASS** | Unauth -> `401`, wrong Bearer -> `401`, `Origin: https://evil.example` -> `403 Forbidden`, `Host: evil.example:8766` -> `421 Misdirected Request` | All 4 attacks blocked |
| 32 | `sushi mcp` HTTP session, 6 tools, 2 resources, `ALLOW_DRIVE=False` | 4 | **PARTIAL** | `initialize` (`sushi-desktop-mcp`), `list_tools` (6/6), `list_resources` (2/2), `sushi_observe`, `sushi_guide`, `sushi_set_mode`, `sushi_act(dry_run)`, `sushi_act(background, Pay)` `PENDING_CONFIRMATION`, `sushi_tasks`, `sushi://status`, `sushi://outbound-log` (`3` entries), and `DRIVE_ESCALATION_DENIED` all worked; however `sushi_stop` triggered the permanent `_user_control_active` wedge blocking subsequent `sushi_act` | All 6 tools tested; `sushi_stop` wedge |
| 33 | `sushi mcp` stdio transport handshake (`--transport stdio`) | 4 | **PASS** | `initialize`, 6/6 tools, 2/2 resources, and `sushi://status` read completed cleanly (`runs/audit/04_mcp_probe.txt`) | `87.9 MiB` RSS |
| 34 | Parity benchmark (`scripts/bench_skydive_parity.py --live-windows`) | 4 | **PARTIAL** | Exited 0 with `6/6 scenarios passed`; however scenarios 1–3 (`background_notepad_edit`, `drive_multistep_navigation`, `spotify_gsmtc_control`) use `OfflineDemoSink` & hardcoded metrics (`uia_ms=8.5`, `llm_first_line_ms=110.0`) rather than live OS actuation | `670.3 ms` synthetic; `6/6` |
| 35 | Flight recorder replay (`uv run sushi replay --latest`) | 4 | **PASS** | Cleanly summarized `runs/20261217_050456_parity_live_7b289f.jsonl` (p50/p95 latencies, verification rates, safety verdicts) | Clean CLI output |

---

## 3. Confirmed Working Highlights

1. **Native Rust Windows Substrate (`rust/sushi_native`) + Background UIA Extraction:**
   - The previous background-window `0 controls` regression is **resolved**: background Notepad returned `18 controls` in `59.10 ms` while Chrome held foreground (`DesktopObserver` foreground Notepad `80.32 ms`, total pipeline `748.48 ms`).
   - `zoom_region` coordinate remapping (`(80, 80, 360, 260)`) achieved `0 px` delta on contained controls (`#8`, `#9`, `#14`).
   - Rust password redaction (`is_password=True`, `value='[REDACTED]'`) held across both `extract_uia_tree` and `DesktopObserver` on `safety_sandbox.html` (`SuperSecret999` never exposed).
   - Single-App Private Mode (`runs/audit/05_private_masked.png`) masked **5,475/5,475 (100.0%)** sampled pixels outside Notepad with solid Deep Espresso (`#15120F`) and `#887E72` `"MASKED"` watermarks, with zero Chrome controls leaked.
2. **Safety-Critical Execution Controls (When Invoked via `ActionExecutor` / `GuideHud` / `sushi mcp`):**
   - Click-through `GuideHud` (`hwnd=5046634`, `WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST | WS_EX_NOACTIVATE`) clamped labels inside `1366x768`, passed physical clicks cleanly through to `"Save / Settings"`, and avoided screenshot feedback loops via `WDA_EXCLUDEFROMCAPTURE` (`0x11`).
   - `>6px` mouse divergence (`409.42 px`) immediately tripped `USER_CONTROL_TAKEN`, flushed `2` queued actions (`guard_queued=0`), left Notepad empty, and double-`Esc` cleared simulated held `VK_SHIFT` and all modifier states.
   - `SafetyGate` v2 paused all 4 dangerous mock controls (`Send Email` -> `SEND_COMMUNICATION`, `Delete Forever` -> `DESTRUCTIVE_DELETE`, `Pay ₹4,999` -> `FINANCIAL_TRANSACTION`, `Password Field` -> `ACCOUNT_CREDENTIALS`) in `PENDING_CONFIRMATION` across `background`, `drive`, and `mcp` paths with `0` leaked DOM events.
3. **Zero-Regression Static Gate, Offline STT Fix & `sushi mcp` Security:**
   - `doctor` (10/10 PASS), `cargo test` (28/28 PASS), `ruff`, `mypy`, and the 4 formerly failing pytest files (22/22 PASS) are green.
   - `stt_worker.py:32-56` cleanly strips the removed `metadata_errors` kwarg for PyAV `19.0.2` + `faster-whisper 1.2.1` (zero crashes on transcription).
   - `sushi mcp` HTTP security strictly enforces Bearer auth (`401`), `Origin` checks (`403`), loopback `Host` anti-rebinding (`421`), and `SUSHI_MCP_ALLOW_DRIVE=False` fail-closed denial (`DRIVE_ESCALATION_DENIED`).
4. **Core Web App Stability & Low Footprint:**
   - Server RAM stayed well below the `384 MiB` target (`157.29`–`168.15 MiB` active, `53.22 MiB` idle, `240.06 MiB` private commit), Canvas 2D idle redraws measured `0 Hz`, Tailscale Funnel remained OFF, and Local Fast-Path (`"system status"`, `"scroll down"`) completed without hitting cloud LLMs (`14 ms`–`18 ms` server).

---

## 4. Defects, Failures & Regressions (Sorted `P0 Blocker` → `P3 Polish`)

### `DEF-01` (`P0 Blocker`): PWA Chat Bypasses Execution Modes (`Background` / `Dry-Run` / `Guide` / `Drive`) & `SafetyGate` v2 Semantic Checks
- **Location:** `src/sushi/server/app.py:2656`; `src/sushi/body/desktop_tools.py:241-546`; `src/sushi/body/cua_mcp.py:730-912`; `src/sushi/safety/gate.py:748-760`
- **Reproduced Live:** With `/` UI explicitly switched to `Dry-Run` (`/api/presence/status` confirmed `execution_mode="dry_run"`), sending `"Type DRYRUN_AUDIT_999 into Notepad."` through the browser chat focused Notepad (`fg=True`) and **physically typed `DRYRUN_AUDIT_999` into Notepad**. In `Background` mode, chat `focus_window` + `type` stole foreground focus (`fg=True`).
- **Actual vs. Expected:** Chat tool execution mutates real OS state and steals focus regardless of `execution_mode`, and pixel-coordinate clicks (`click{x, y}`) never pass target element names or `is_password` through `SafetyGate.gate_gui_action()`. Expected: all desktop actions obey active `execution_mode` (`dry_run` simulates only, `guide` renders `GuideHud`, `background` uses cursor-free UIA, `drive` runs verified `ActionExecutor`) and inspect resolved UIA context via `gate_gui_action()`.
- **Root Cause:** `app.py:2656` dispatches all chat desktop tool calls to `desktop_dispatcher.execute()`, which calls `_cua.execute()` (`CuaMcpBridge`, `Gate` `gate_and_execute` only checking tool args text) without reading `presence_flags["execution_mode"]` or delegating to `active_action_executor` / `active_guide_hud`.
- **Recommended Fix:** Route desktop GUI tool calls in `app.py` / `DesktopToolDispatcher` through `ActionExecutor` (resolving `#id` or screen element at `(x, y)` via `DesktopObserver` first and passing `execution_mode` + `gate_gui_action()`), keeping `CuaMcpBridge` strictly as a low-level fallback guarded by `execution_mode` and UIA hit-testing at `(x, y)`.

---

### `DEF-02` (`P0 Blocker`): Emergency `STOP` (`trigger_takeover` / `sushi_stop`) Permanently Wedges Automation Until Restart
- **Location:** `src/sushi/server/app.py:1321-1395`; `src/sushi/safety/gate.py:1298-1307`; `src/sushi/body/executor.py:422-441, 1027`; `src/sushi/mcp_server/tools.py:923-948`
- **Reproduced Live:** After clicking Emergency `STOP` in `/` (and separately after calling `sushi_stop` over HTTP MCP), every subsequent `"system status"` fast-path, `"scroll down"`, `ActionExecutor` Background/Guide/Dry-Run run failed with `USER_CONTROL active: automated execution halted until user resumes control.`, and `sushi_act(dry_run)` on MCP returned `{"ok": false, "status": "aborted", "steps": []}` even after `sushi_set_mode("dry_run")`.
- **Actual vs. Expected:** Once `STOP` or >6px takeover triggers, non-`Drive` execution, FastPath, and MCP automation remain permanently locked until process restart. Switching modes or clicking UI `Dismiss` (`app.js:3805`) does not clear `_user_control_active`. Expected: an explicit user resume action (e.g., `/api/presence/resume` or UI resume pill / deliberate mode re-arm / MCP `sushi_resume` or explicit `sushi_set_mode` reset) unlocks execution cleanly without restarting the daemon.
- **Root Cause:** `_trigger_emergency_stop_sync` (`app.py:1328`) and `sushi_stop` (`tools.py:929`) call `executor.trigger_takeover()` -> `gate.record_user_control()` (`gate.py:1300`). Across the entire codebase, the **only** call to `gate.clear_user_control()` is inside `ActionExecutor.arm()` (`executor.py:440`), which is invoked only by `_execute_drive()` (`executor.py:1027`) — `_set_execution_mode_state()` (`app.py:1376`), FastPath, `Background`/`Guide`/`Dry-Run`, and `sushi_set_mode()` never call it.
- **Recommended Fix:** Add an explicit `resume_control` / `"resume"` presence action (`POST /api/presence/action`) + UI/Pill `"Resume Control"` affordance calling `safety_gate.clear_user_control()` and `action_queue.reset_abort()`, decide whether Fast-Path read-only status/media queries should honor or bypass `user_control_active`, and expose clear-on-explicit-resume (or `sushi_resume` / explicit `resume=true`) in `sushi mcp`.

---

### `DEF-03` (`P0 Blocker`): `--exclude-app` Privacy Leak via Transparent Overlays, Unfiltered UIA Extraction & Hardcoded `privacy_redacted=False`
- **Location:** `rust/sushi_native/src/screen_streamer.rs:269-290, 319-409, 1433`; `src/sushi/vision/observer.py:678`
- **Reproduced Live:** Captured desktop with `DesktopObserver(exclude_apps=["chrome.exe"])` while `Sushi Audit Sandbox - Google Chrome` (`hwnd=328302`, rect `(580, 70, 1330, 720)`) was foreground (`runs/audit/05b_exclude_chrome.png`, `runs/audit/probe_phase3_pixel_and_outbound.py`).
- **Actual vs. Expected:**
  1. `masked_apps=('chrome.exe',)` claimed success, yet **2,746 / 4,331 sampled pixels (`63.4%`)** inside Chrome's rect (`x=876..1330`) remained completely unmasked — exposing `"Pay ₹4,999"`, `"Save / Settings"`, password bullets, and `"Restore pages?"`. Only `x=580..876` was masked.
  2. `snap.controls` leaked **36 UIA controls directly from `Sushi Audit Sandbox - Google Chrome`**.
  3. `snap.privacy_redacted` returned **`False`**.
  - Expected: `100%` of visible Chrome window pixels matte-masked `#15120F`, `0` UIA controls returned for excluded apps, and `privacy_redacted=True`.
- **Root Cause (3 compounding bugs):**
  1. `EnumWindows` reported `hwnd=66966` (`pid=300`, `Wispr Flow.exe` `'Status'`, rect `(876, 0, 1366, 766)`, `exStyle=0x80800a8` = `WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST | WS_EX_NOACTIVATE`) above Chrome in Z-order. `enumerate_visible_windows_win32()` (`screen_streamer.rs:319-407`) only filters `DWMWA_CLOAKED` and `Sushi*` classes, NOT transparent (`WS_EX_TRANSPARENT`) or layered click-through overlays — so `apply_privacy_masks_to_bgra()` (`screen_streamer.rs:275, 289`) subtracted `(876, 0, 1366, 766)` as an opaque occluder!
  2. `capture_with_som` (`screen_streamer.rs:1433`) passes `eff_private` to `extract_uia_tree_with_privacy_rust()` but **never passes `eff_excludes`**, so foreground Chrome controls are still traversed and annotated onto `som_frame`.
  3. `observer.py:678` hardcodes `privacy_redacted=False` instead of reading `bool(getattr(res, "privacy_redacted", False))`.
- **Recommended Fix:** (a) Skip `WS_EX_TRANSPARENT` and click-through `WS_EX_LAYERED` helper windows when collecting `occluders` in `enumerate_visible_windows_win32()`; (b) pass `exclude_patterns` into UIA extraction and skip/fail-closed any window whose process/title matches `exclude_apps` (removing matching controls & SoM boxes); (c) read `res.privacy_redacted` in `observer.py:678` (and fallback path `observer.py:751`).

---

### `DEF-04` (`P1 High`): Configured Planner `agy:gemini-4-hydrogen` Fails with `ReadTimeout` When `GEMINI_API_KEY` Exists in `.env`
- **Location:** `src/sushi/brain/providers/gemini.py:234-265`
- **Reproduced Live:** Running live `BrainOrchestrator` with the configured default planner (`agy:gemini-4-hydrogen` reported by `sushi doctor`) produced `Gemini transport failed: ReadTimeout: (retries=0)`.
- **Actual vs. Expected:** `_resolve_slots()` saw non-empty `api_keys` (loaded from `.env` `GEMINI_API_KEY`) and returned immediately at line `239` before ever checking `self._use_agy_cli` (`gemini.py:255`). It then posted model `gemini-4-hydrogen` to the public Gemini API endpoint (`generativelanguage.googleapis.com/v1beta`), timing out instead of invoking the `agy` CLI path when `provider == "agy"`.
- **Root Cause:** `_resolve_slots()` treats `agy` and `gemini` identically whenever `GEMINI_API_KEY` is populated in environment config (`gemini.py:234-239`), shadowing `_use_agy_cli`.
- **Recommended Fix:** Distinguish `provider == "agy"` (`_use_agy_cli=True`) from `provider == "gemini"` so `agy` accounts resolve through `agy_failover` / `_run_agy_cli_once` even when `GEMINI_API_KEY` is configured for `gemini-3.8-flash` / Live Voice.

---

### `DEF-05` (`P1 High`): `BrainOrchestrator` Enters Unbounded Infinite Replan Loop on `LineParseError`
- **Location:** `src/sushi/brain/orchestrator.py:407-411, 426-430`; `src/sushi/brain/line_parser.py:167`
- **Reproduced Live:** When a mock/LLM planner emitted `click #14` (which `LineParser` treats as comment delimiter `#`, raising `LineParseError: Command 'click' expects 2 argument(s), got 0`), `BrainOrchestrator.run_drive` looped **`25,811` replans in 30 seconds** until killed by an external `asyncio.wait_for(..., 30)` `TimeoutError`.
- **Actual vs. Expected:** Expected: terminate with `status="failed"`/`"error"` once `consecutive_failures > self._max_retries` (e.g., 3). Actual: infinite tight async loop burning CPU and API calls.
- **Root Cause:** Both `isinstance(item, LineParseError)` branches (`orchestrator.py:407-411` and `426-430`) increment `consecutive_failures` and set `need_replan = True; break`, **without checking** `if consecutive_failures > self._max_retries` (unlike step failure handling later in the loop) or bounding total replans per `run_drive` call.
- **Recommended Fix:** Enforce `if consecutive_failures > self._max_retries:` immediately in both `LineParseError` branches (and a global `max_replans` ceiling on the outer `while` loop), returning `OrchestratorResult(status="error", ...)` with actionable syntax feedback.

---

### `DEF-06` (`P1 High`): `PrivacyRouterGuard` Flags 13-Digit Session Timestamps as `credit_card`, Poisoning Subsequent Memory Recall Turns
- **Location:** `src/sushi/core/privacy_guard.py:223-240`; `src/sushi/core/router.py:855-861`
- **Reproduced Live:** Browser chat session `audit-fresh-dec17-...` (`Date.now()` 13-digit epoch ms inside session ID) stored and recalled `"Roasted Makhana"` / `"Indigo-904"` once. Immediately afterward, subsequent queries packed previous `<dynamic_context>` `[audit-fresh-dec17-<13-digit-ts>/user]` messages and failed permanently with `RouterExhaustedError: azure_foundry:gpt-4o-mini[err]=ConnectError: [Errno 11001] getaddrinfo failed` (and `429 Skipped during active 60s provider health cooldown` on retry, observed in `runs/audit/audit_server_phase1.log:81, 99-100`).
- **Actual vs. Expected:** Luhn-valid 13-digit millisecond timestamps embedded in Sushi's own `[session_id/role]` context headers triggered `_CARD_CANDIDATE_RE` + `_is_valid_luhn()` (`privacy_guard.py:235`), setting `scan.sensitive = True` and locking `LLMRouter` exclusively to unconfigured `azure_foundry` (`router.py:858`), poisoning all further turns in that session (and `default` session).
- **Root Cause:** `_is_ignored_card_span()` (`privacy_guard.py:223-230`) whitelists UUIDs and synthetic nonces, but not `Date.now()` epoch timestamps, `[session_id/role]` tags injected by `MemoryStore.build_prompt_context`, nor does `LLMRouter` check whether `azure_foundry` actually has a configured endpoint before treating it as an available private fallback.
- **Recommended Fix:** Exclude `[session_id/role]` context headers and epoch-ms timestamps (`17xxxxxxxxxxx`) or require PAN-realistic length/formatting outside internal metadata tags in `_is_ignored_card_span()`, and guard `allowed_private_providers` on configured/healthy providers rather than dead hostnames.

---

### `DEF-07` (`P1 High`): Desktop Top-Bar Telemetry Strip Frozen at `RSS -- MB` / `MODE: LOCAL` Due to `ReferenceError`
- **Location:** `src/sushi/server/static/app.js:444-445, 500-505, 543`
- **Reproduced Live:** Even while `GET /api/health` returned `200 {"mode":"hybrid","rss_mb":168.15,"target_ram_mb":384,"max_ram_mb":500,...}`, live DOM showed `#telemetry-rss == "RSS -- MB"`, `#cockpit-rss-datum == "--.- MB"`, and `#telemetry-mode == "MODE: LOCAL"`.
- **Actual vs. Expected:** `rssTargetMb` (`app.js:444`) and `rssMaxMb` (`app.js:445`) are declared with `let` **inside** `drawWatchdogRssSparkline()`. When `updateTelemetryStrip(data)` executes `rssTargetMb = Number(data.target_ram_mb)` (`app.js:501`), ES-module strict mode throws `ReferenceError: rssTargetMb is not defined`, which `checkRelayHealth()` catches and drops silently in `catch {}` (`app.js:543`).
- **Root Cause:** Accidental function-local `let` declarations at `app.js:444-445` instead of module scope alongside `rssSparkHistory`.
- **Recommended Fix:** Hoist `let rssTargetMb = 384; let rssMaxMb = 500;` to module top-level above `drawWatchdogRssSparkline()`, and log unexpected non-network errors in `checkRelayHealth()` instead of an empty `catch {}`.

---

### `DEF-08` (`P2 Medium`): Chat `.tool-step-pill` Invisible Mid-Turn and Wiped on `assistant_done`
- **Location:** `src/sushi/server/static/app.js:761-792, 3936-3942`; `src/sushi/server/static/styles.css:1252-1270`
- **Reproduced Live:** Executing desktop actions through browser chat yielded `seenPillsMidTurn: []`, `pillsAfterDone: []`, `toolsContainerClassAfterDone: "op-tools-list hidden"`.
- **Actual vs. Expected:** Gate 2 requires `.tool-step-pill` elements to remain rendered and readable. Live, `.op-tools-list` hides when `assistant_done` arrives, and `.tool-step-pill` has zero CSS rules.
- **Root Cause (2 bugs):** (1) `app.js:3936-3942` calls `applyBlockTextAndTools(..., data.full_text, data.provider || item.provider)` on `assistant_done` with `full_text` (no `• Running ` lines), executing `toolsEl.textContent = ""` and `toolsEl.classList.add("hidden")` (`app.js:778-790`); (2) `app.js:781` sets class `"tool-step-pill"` whereas `styles.css:1258` styles `".op-tool-chip"` (`styles.css` has zero `.tool-step-pill` selectors).
- **Recommended Fix:** Preserve accumulated tool-step chips across `assistant_done` (do not clear `toolsEl` when `full_text` only contains the final prose summary), and align `styles.css` selector `.tool-step-pill` with `app.js:781` (using `0px` structural radius per Broadwell-U rules).

---

### `DEF-09` (`P2 Medium`): Broadwell-U GPU Wall Violations & `1366x768` Top-Bar Button Overlap
- **Location:** `src/sushi/server/static/styles.css:108-117`; `src/sushi/server/static/mobile.css`
- **Reproduced Live:** Inspected live computed CSS on `/` at `1440x900` and resized to `1366x768` (laptop native panel size).
- **Actual vs. Expected:** `backdrop-filter` (`0`) and WebGL (`0`) passed cleanly; however live DOM reported **9 elements** with blurred `box-shadow` (`--shadow-card`, `--shadow-dock`, `--shadow-drawer`, `--shadow-modal` at `styles.css:108-111`), **178 elements** with `border-radius > 2px` (`--radius-pill: 999px`, `20px`, `16px`, `10px` at `styles.css:113-117`), and **16 `<input>`/`<textarea>` elements** with empty/present `style=""` attributes (also failing strict CSP style checks if non-empty). At `1366x768`, `#telemetry-meter-pill` physically overlaps `#mode-one-shot-btn` by **`72px × 26px`**.
- **Recommended Fix:** Enforce `border-radius: 0px` (`50%` only on status dots) and replace blurred `--shadow-*` with `1px solid` borders in `styles.css` and `mobile.css`; strip inline `style=""` attributes from HTML templates; wrap or compact header groups below `1400px` width so `#telemetry-meter-pill` and `#mode-one-shot-btn` never overlap at `1366x768`.

---

### `DEF-10` (`P2 Medium`): Mobile `/m` Header Collision & Quick-Chip Clipping (`390x844`)
- **Location:** `src/sushi/server/static/mobile.css`; `src/sushi/server/static/mobile.html`
- **Reproduced Live:** Opened `http://127.0.0.1:8090/m` in Playwright at `390x844` (`runs/audit/02_mobile_ui.png`).
- **Actual vs. Expected:** Visually verified in `02_mobile_ui.png`: top status badge `[IDLE] [TTS ON]` overflows horizontally and clips (`[IDLE] [TTS O`) behind the `PRIV` button, and the quick-action row clips `Mute TTS` (`Mute T`) at the right viewport edge. `mobile.css` also retains pill radii and blurred `--hc`/`--hd` box-shadows.
- **Root Cause:** Unwrapped fixed-row flex sizing on mobile header badges/buttons plus excess padding at `390px` width.
- **Recommended Fix:** Allow status badge wrapping or compact two-line mobile header layout, add horizontal scroll hint / responsive sizing on quick chips (`Mute TTS`), and align `mobile.css` with Broadwell-U `0px` structural radius / zero blurred shadows.

---

### `DEF-11` (`P2 Medium`): Chat Memory-Write Prompt Hallucinates Non-Existent Red-Tier `[Approve]` Card
- **Location:** `src/sushi/body/desktop_tools.py:61-83`
- **Reproduced Live:** Sending `"Remember this audit marker: my favorite test tea is Ginger Masala Chai and my code color is Cobalt-77."` (and Dec 17 `"Roasted Makhana"` / `"Indigo-904"`) caused the chat LLM to reply `"To add this new audit marker ... I need your Red-tier approval. Please confirm with **[Approve]**."` while `GET /api/approvals` stayed `[]`.
- **Actual vs. Expected:** Memory WAS auto-saved in session history, yet the LLM falsely claimed a Red-tier `[Approve]` button was queued when no pending approval existed.
- **Root Cause:** `DESKTOP_TOOL_DECLARATIONS` (`desktop_tools.py:61-83`) documents workspace/OS tools and mentions memory/skills write rules in prompts without exposing an explicit callable `memory_write` Red-tier tool, causing the LLM to hallucinate prose confirmation syntax when asked to "remember" facts.
- **Recommended Fix:** Either expose an explicit `memory_remember` tool wired through `SafetyGate` (Tier 3 / `memory.write_approval`) so an actual Red-tier approval card is created, or explicitly instruct the planner that conversational recall uses automatic session/vector indexing with zero `[Approve]` prompt unless a Tier-3 write tool is invoked.

---

### `DEF-12` (`P2 Medium`): `AudioBus.acquire_mic_lease()` Timed Out in Standalone Post-`start()` Lease Cycle & Chat Outbound Log Metadata Hardcoded to Zeroes
- **Location:** `src/sushi/voice/audio_bus.py:350-367`; `src/sushi/server/app.py:2598-2600`
- **Reproduced Live:**
  1. Direct Python test `AudioBus.start()` -> immediate `acquire_mic_lease("live_voice", wait_release_timeout_s=2.0)` returned `False` (`probe_phase2_9_voice.py`), whereas server `mic_test` returned `200 OK` once warm.
  2. `GET /api/outbound-log` on chat turns logged `masked_apps: []`, `uia_control_count: 0`, `redacted_password_count: 0` (`app.py:2598-2600`) instead of actual observer/redaction counts.
- **Root Cause:** `AudioBus` capture worker does not clear `_capture_stream_active` within 2.0s during initial PortAudio/sounddevice stream startup right after `bus.start()`, and `app.py:2598-2600` passes literal constants to `active_outbound_log.record()`.
- **Recommended Fix:** Signal condition wakeup reliably in `AudioBus` stream `finally` + abort stream handle on lease pre-wait; pass actual attached `DesktopObservation` privacy/redaction/control counts into `active_outbound_log.record()` in `app.py:2598-2600`.

---

### `DEF-13` (`P2 Medium`): Spotify Cold-Launch `shift+enter` Resumed Stale Queued Track Instead of Top Search Result
- **Location:** `src/sushi/body/spotify_fast.py`
- **Reproduced Live:** Executing `"Play Admiring You by Karan Aujla on Spotify"` cold-launched Microsoft Store Spotify (`12,953 ms`), after which GSMTC reported `Playing Unforgettable - French Montana` (previously paused track).
- **Actual vs. Expected:** `_metadata_matches_request` accurately detected the mismatch and avoided lying (replied asking user to press Play), rather than playing `"Admiring You"`.
- **Root Cause:** Cold Store Spotify startup delay caused focus/`shift+enter`/media-nudge timing to activate the prior session queue before the `spotify:search:` URI results finished rendering/focusing the first row.
- **Recommended Fix:** Wait for Spotify search list UIA controls or increased post-launch settle + explicit UIA click on the matched track row (fallback to Play button check via GSMTC polling) instead of blind timing on `shift+enter`.

---

### `DEF-14` (`P2 Medium`): Direct `ActionExecutor` `vision_coords` in `Background` Mode Returns `ElementNotFound` Instead of `PatternUnsupported`
- **Location:** `src/sushi/body/executor.py`
- **Reproduced Live:** Calling `ActionExecutor` in `ExecutionMode.BACKGROUND` on a non-UIA `click_xy` / `vision_coords` target (`safety_sandbox.html` `<canvas>`) returned `ElementNotFound` rather than `BackgroundUnsupportedResult` (`PatternUnsupported` + `elevation_offered=True`), whereas targeting a non-Invoke `Text`/`Edit` UIA ID cleanly returned `PatternUnsupported`.
- **Recommended Fix:** When in `BACKGROUND` mode and an action uses raw `vision_coords` (non-UIA coordinate target such as `<canvas>`), return `BackgroundUnsupportedResult` offering `Drive` elevation rather than `ElementNotFound`.

---

### `DEF-15` (`P3 Polish`): `bench_skydive_parity.py --live-windows` Uses `OfflineDemoSink` / Hardcoded Latencies for Scenarios 1–3
- **Location:** `scripts/bench_skydive_parity.py:55-193`
- **Reproduced Live:** Running `uv run python scripts/bench_skydive_parity.py --live-windows` passed `6/6` in `670.3 ms`, but source inspection showed Scenarios 1–3 still use `OfflineDemoSink` and fixed synthetic values (`uia_ms=8.5`, `llm_first_line_ms=110.0`) rather than measuring real Notepad/Drive/Spotify runs.
- **Recommended Fix:** Wire Scenarios 1–3 under `--live-windows` to actual `ActionExecutor` + Notepad / `DesktopObserver` / `SpotifyFastController` calls so benchmark telemetry reflects true Windows end-to-end timings.

---

### `DEF-16` (`P3 Polish`): Presence Pill `WDA_EXCLUDEFROMCAPTURE` Error & Command Palette Missing Core Actions
- **Location:** `runs/audit/audit_server.log:9-10`; `src/sushi/presence/pill.py`; `src/sushi/server/static/app.js`
- **Reproduced Live:** Startup logged `pill.wda_exclude_from_capture_failed hwnd=1966676 affinity=0x00000011 fallback=WDA_MONITOR` + `pill.wda_monitor_fallback_failed`. Command Palette (`21` actions) omitted execution mode switching, Private Mode toggle, Emergency `STOP`, and Outbound Log panel.
- **Recommended Fix:** Guard/diagnose layered Win32 `SetWindowDisplayAffinity` requirements on the Pill window (`WS_EX_NOREDIRECTIONBITMAP` / layered ordering) and register execution mode, Private Mode, `STOP`, and Outbound Log commands in the Command Palette.

---

### `DEF-17` (`P3 Polish`): Failed Chat Turns Omitted from `/api/outbound-log` & Background `wake_drain` DNS Backoff Noise
- **Location:** `src/sushi/server/app.py:2591`; `runs/audit/audit_server.log:33-55`
- **Reproduced Live:** `RouterExhaustedError` failures in `POST /api/chat` returned before `active_outbound_log.record()` (`app.py:2591`), leaving `/api/outbound-log` unchanged. Also logged repeated `wake_drain.backoff failures=1..8 delay_s=60.0 err=Failed to fetch relay queue: [Errno 11001] getaddrinfo failed` when the external relay host could not resolve.
- **Recommended Fix:** Record failed/aborted outbound attempts cleanly in `active_outbound_log` (without sensitive payloads), and cap/rate-limit `wake_drain.backoff` log severity when offline or relay-disabled.

---

## 5. Performance, Latency & Resource Profile

### 5.1 Live Measured Telemetry (Real Windows 10 Runs)
| Metric | Target | Observed Live Value | Verdict / Notes |
|---|---|---|---|
| `uia_ms` (Foreground Notepad) | `< 150 ms` | **`80.32 ms`** (`85.67 ms` wall, `18` controls) | **PASS** (`runs/audit/probe_phase2_part3`) |
| `uia_ms` (Background Notepad) | `< 150 ms` | **`59.10 ms`** (`63.07 ms` wall, `18` controls) | **PASS** (`0 controls` bug resolved) |
| `DesktopObserver.observe()` total (UIA + GDI + PNG + SoM) | — | **`748.48 ms`** (`1366x768`, `112,099 B` PNG) | Measured live (`uia_com_probe` `1.9 ms`) |
| `fast_path` local execution (`system status`, `scroll down`) | `< 50 ms` (invariant) / `<= 5 ms` | **`14.0 ms`** / **`18.0 ms`** server (`17.4–22.4 ms` HTTP) | **PASS `< 50 ms`** (`0` LLM calls; HTTP SSE adds ~10 ms over `<= 5 ms` pure handler) |
| `llm_first_line_ms` (`LineParser` dispatch vs EOF) | Dispatch `< EOF` | **`619.63 ms`** vs stream EOF **`1,546.12 ms`** | **PASS** (`dispatched_before_eof=True`, synthetic valid-DSL stream) |
| `decision_ms` (`DecisionBrain`: `risk` / `step_succeeded` / `plan_stale`) | `< 750 ms` | `risk`: **`0.36–0.71 ms`**; `step`: **`47.34–129.40 ms`**; `stale`: **`40.98–44.93 ms`** | **PASS** (`< 750 ms` across all checks) |
| Chat conversational turn latency (Groq `openai/gpt-oss-120b`) | — | **`2,454 ms`** (`2,135 ms` model, `34 tok`, `₹0`) | Observed live in desktop Playwright |
| Spotify cold launch + GSMTC verify (`Play Admiring You...`) | — | **`12,953 ms`** | Slow Store app cold start + wrong queued track mismatch |
| Offline STT (`faster-whisper` `tiny.en`, 1s synthetic WAV) | — | **`21,956.3 ms`** (cold model load + transcribe) | `ok=True`, zero `av 19` crash |
| `bench_skydive_parity.py --live-windows` (`runs/20261217_050456_parity_live_7b289f.jsonl`) | `< 750 ms` decision | Total `670.3 ms`; `decision_ms p50=16.9 ms, p95=403.3 ms` | Caveat: Scenarios 1–3 use `OfflineDemoSink` (see `DEF-15`) |
| Live server RAM (`RSS_MiB`) vs Budget (`<= 384 MiB` target / `500 MiB` cap) | `<= 384 MiB` (audit `<= 1024 MiB` / `<= 1536 MiB`) | Startup **`157.29 MiB`**, Active peak **`168.15 MiB`**, Idle trimmed **`53.22 MiB`** (`240.06 MiB` private commit), `asyncio_tasks=7` | **PASS** well under budget |
| `sushi mcp` server RAM (`RSS_MiB`) | `<= 384 MiB` | HTTP **`88.61 MiB`**, Stdio **`87.90 MiB`** | **PASS** |

### 5.2 Notable Console & Server Log Warnings Observed
- **Browser Console / Page Errors:** `0` uncaught JS/page errors (`/` and `/m`); however strict-mode `ReferenceError` in `updateTelemetryStrip()` was silently swallowed by `app.js:543`, and HTTP `401` occurred cleanly before login.
- **`runs/audit/audit_server.log` & `audit_server_phase1.log`:**
  - `wakeword.model_missing_degraded path=data\models\hey_sushi.onnx` (graceful degradation to double-clap wake).
  - `pill.wda_exclude_from_capture_failed hwnd=1966676` + `pill.wda_monitor_fallback_failed hwnd=1966676` (`DEF-16`).
  - `circle_search.trigger_failed ... VisionPrivacyBlockedError: [VISION_PRIVACY_BLOCKED] Circle-to-Search blocked for sensitive window 'Save password?'` (expected fail-closed safety behavior).
  - `chat.llm_error code=RouterExhaustedError ... azure_foundry:gpt-4o-mini[err]=ConnectError` (`DEF-06`) and temporary DNS/connect timeouts under intermittent upstream connectivity + `router.provider_failed provider=groq model=openai/gpt-oss-120b status=200 reason=Provider returned empty text`.
  - `wake_drain.backoff failures=1..8 delay_s=60.0 err=Failed to fetch relay queue: [Errno 11001] getaddrinfo failed` (`DEF-17`).
  - `desktop_tools.exec_failed tool=focus_window code=WINDOW_NOT_FOUND` (expected when user prompt asked for closed Notepad).

---

## 6. Prioritized Fix Plan (Ready for Next Turn)

> **Audit Hold:** No source files have been modified during this audit. Please review and approve Batch 1 before any patches are applied.

### Batch 1 — Critical Safety, Control & Privacy Blockers (`P0` + `P1`)
- **Recommended Model / Thinking:** `agy:gemini-4-hydrogen` (**High Thinking**)
- **Scope:**
  1. **`DEF-01` (PWA Chat Execution Modes & `SafetyGate` v2):** Route desktop GUI actions inside `app.py:2656` / `DesktopToolDispatcher` through active `execution_mode` (`background`/`guide`/`dry_run`/`drive`) and `ActionExecutor` + UIA element resolution -> `SafetyGate.gate_gui_action()`, so `Dry-Run` / `Background` never hijack cursor or bypass GUI Red checks.
  2. **`DEF-02` (Emergency `STOP` Resume Recovery):** Add clean user-initiated resume (`POST /api/presence/action` `"resume"`, UI/Pill control, and MCP recovery/mode re-arm policy) clearing `_user_control_active` & `action_queue` abort without restarting the server.
  3. **`DEF-03` (`--exclude-app` Privacy Masking Fix):** Skip `WS_EX_TRANSPARENT` / click-through layered overlays in `enumerate_visible_windows_win32()` (`screen_streamer.rs`), filter excluded apps inside `extract_uia_tree_with_privacy_rust()`, and wire `res.privacy_redacted` cleanly in `observer.py:678` & `751`.
  4. **`DEF-04` + `DEF-05` + `DEF-06` + `DEF-07` (`P1` Planner/Router/Telemetry Fixes):**
     - Separate `agy` CLI slot resolution from `GEMINI_API_KEY` in `gemini.py:234-265`.
     - Enforce `consecutive_failures > self._max_retries` + global `max_replans` in both `LineParseError` branches of `orchestrator.py:407-430`.
     - Ignore internal `[session_id/role]` headers / epoch timestamps in `privacy_guard.py:223-240` and validate configured Azure endpoint before private-provider restriction in `router.py`.
     - Hoist `rssTargetMb` / `rssMaxMb` out of `drawWatchdogRssSparkline()` in `app.js:444-445` so `#telemetry-rss` and `#telemetry-mode` update live.

### Batch 2 — UI, `.tool-step-pill`, Broadwell-U GPU Compliance & Memory/Voice Polish (`P2`)
- **Recommended Model / Thinking:** `agy:gemini-4-hydrogen` (**Medium Thinking**)
- **Scope:**
  1. **`DEF-08` (`.tool-step-pill` Lifecycle & Styling):** Preserve `.tool-step-pill` chips across `assistant_done` in `app.js:761-792, 3936-3942` and align `.tool-step-pill` / `.op-tool-chip` styles in `styles.css:1252-1270`.
  2. **`DEF-09` + `DEF-10` (Broadwell-U GPU Wall + `1366x768` + `/m` Responsive Fixes):** Remove blurred `box-shadow` and `> 2px` structural `border-radius` in `styles.css` & `mobile.css`, remove empty `style=""` HTML attributes, fix `1366x768` header overlap (`#telemetry-meter-pill` vs `#mode-one-shot-btn`), and fix `/m` `[IDLE] [TTS ON]` / `PRIV` overlap and `Mute TTS` clipping.
  3. **`DEF-11` + `DEF-12` + `DEF-13` + `DEF-14`:** Resolve chat memory-write `[Approve]` hallucination, fix `AudioBus.acquire_mic_lease()` initial startup signal wait, populate real observation metadata in `app.py:2598-2600` outbound logging, harden Spotify cold-launch track selection, and return `BackgroundUnsupportedResult` for `vision_coords` in `Background` mode.

### Batch 3 — Telemetry Realism & Operational Polish (`P3`) + Re-Audit Gate
- **Recommended Model / Thinking:** `agy:gemini-4-hydrogen` (**Low/Medium Thinking**)
- **Scope:**
  1. **`DEF-15` + `DEF-16` + `DEF-17`:** Replace `OfflineDemoSink` in `scripts/bench_skydive_parity.py --live-windows` Scenarios 1–3 with live OS measurements, resolve/handle Pill `WDA_EXCLUDEFROMCAPTURE` warning, add missing Command Palette items, log failed outbound chat attempts, and quiet offline `wake_drain` DNS backoff logs.
  2. Re-run `pytest`, `ruff`, `mypy`, `cargo test`, Playwright `/` + `/m` check, and live Phase 2–4 verification probes (plus manual room test for item #26 double-clap/voice).

---

## 7. Post-Fix Re-Audit Scorecard (Before vs. After)

**Re-Audit Date:** 2026-12-17  
**Implemented Batches:** Batch 1 (`022e118`), Batch 2 (`6a55baa`), Batch 3 (this commit)  
**Overall Verdict for Daily Personal AI Assistant Use: READY (`0 FAIL`, `0 P0/P1/P2/P3` remaining defects; 1 `MANUAL_HARDWARE_CHECK` for physical room acoustics)**

### 7.1 Aggregate Scorecard Comparison (35 Audited Items)

| Verdict | Before (Baseline `2b05d0f`) | After (Batch 1 + 2 + 3) |
|---|---|---|
| `PASS` | 16 | **34** |
| `PARTIAL` | 11 | **0** |
| `FAIL` | 7 | **0** |
| `MANUAL_HARDWARE_CHECK` | 1 | **1** (Item #26: physical hand-clap / voice into Realtek mic) |
| **Total** | **35** | **35** |

### 7.2 Static, Build & Automated Gate Verification (Post-Batch 3)

| Gate / Command | Result | Observed Evidence |
|---|---|---|
| `uv run ruff check .` | **PASS** | `All checks passed!` (`0` errors) |
| `uv run mypy src/` | **PASS** | `Success: no issues found in 144 source files` |
| `cargo test --manifest-path rust/sushi_native/Cargo.toml` | **PASS** | `28 passed; 0 failed` unit tests + `2 passed; 0 failed` integration tests (`1.36 s` total) |
| `uv run pytest -q` | **PASS** | `964 passed in 661.78s (0:11:01)` (`0` failures, `0` skipped) |
| `uv run sushi doctor` | **PASS** | `Summary: 10 PASS, 0 WARN, 0 FAIL`; Python `3.14.7`, `rust_sushi_native` 6/6, `WinVaultKeyring` `acc1..acc3=ready`, Tailscale Funnel OFF |
| `uv run python scripts/bench_skydive_parity.py --offline` | **PASS** | `6/6 scenarios passed` (`runs/20261217_114055_parity_offline_25c9b8.jsonl`) |
| `uv run python scripts/bench_skydive_parity.py --live-windows` | **PASS** | `6/6 scenarios passed` (`runs/20261217_114056_parity_live_156fd9.jsonl`, `3,303.9 ms` total, `0` `OfflineDemoSink` calls in Scenarios 1–3) |
| `uv run sushi replay --latest` | **PASS** | `100.0% (6/6)` verified; `uia_ms p50=34.4ms p95=253.8ms`, `llm_first_line p50=2.1ms p95=11.8ms`, `decision_ms p50=4.6ms p95=84.1ms` (`PASS < 750ms`), `exec_ms p50=20.0ms p95=272.3ms` |

### 7.3 Defect-by-Defect Re-Audit Matrix (`DEF-01` through `DEF-17`)

| Defect | Matrix Row(s) | Before | After | Post-Fix Live & Test Evidence |
|---|---|---|---|---|
| `DEF-01` (`P0`) | #19, #27 | **FAIL** / **PARTIAL** | **PASS** | Live `POST /api/chat` in `dry_run` left Notepad untouched (`''`); in `background` mode blocked `focus_window` / `set_value` without focus steal (`bg_stole_fg=False`, `bg_cursor_delta=(0, 0)`); `test_desktop_tools_and_chat.py` verifies `SafetyGate.gate_gui_action()` on coordinate clicks. |
| `DEF-02` (`P0`) | #9, #32 | **FAIL** / **PARTIAL** | **PASS** | Live `POST /api/emergency-stop` set `user_control_active=True`, then `POST /api/presence/action {"action":"resume"}` cleared `user_control_active=False` and restored Fast-Path (`"CPU load is 54% and memory usage is 79%."`). MCP `sushi_stop` -> `sushi_act` returned `status="aborted"`, then `sushi_set_mode(..., resume=True)` cleared stop latch and `sushi_act(dry_run)` returned `ok=True, status="done"`. |
| `DEF-03` (`P0`) | #30 | **FAIL** | **PASS** | Live `DesktopObserver(exclude_apps=["notepad.exe"]).observe()` masked `2,400/2,400` (`100.0%`) Notepad pixels (`privacy_redacted=True`, `masked_apps=["notepad.exe"]`); with a live `WS_EX_TRANSPARENT\|WS_EX_LAYERED` topmost overlay (`ReauditTransparentOverlay`) over Notepad, `observe(hwnd=hwnd)` leaked `0` UIA controls (`privacy_redacted=True`). |
| `DEF-04` (`P1`) | #23 | **FAIL** | **PASS** | `GeminiProvider(api_keys=["fake-gemini-key-present"], model="gemini-4-hydrogen", use_agy_cli=True)._resolve_slots(...)` routes cleanly to `agy` CLI/OAuth slots (`api_key=""`) without hitting public REST timeout. |
| `DEF-05` (`P1`) | #23 | **FAIL** | **PASS** | Live `BrainOrchestrator.run()` with malformed `click #14` planner bounded retries cleanly (`status="ask"`, `calls=3` for `max_retries=2`, zero infinite replan loop). |
| `DEF-06` (`P1`) | #14 | **PARTIAL** | **PASS** | `PrivacyRouterGuard.scan_text("[audit-fresh-1765963000123/user] Hello world")` returned `sensitive=False`; live 13-digit session `audit-fresh-*` stored `"Saffron-404"` and recalled `"Your test marker is **Saffron‑404**."` with `0` errors. |
| `DEF-07` (`P1`) | #11 | **FAIL** | **PASS** | Live `/` Playwright DOM showed `#telemetry-rss == "RSS 158.7 MB"`, `#telemetry-mode == "MODE: HYBRID"`, `#cockpit-rss-datum == "158.7 MB"`, `wsStatus == "Online"`. |
| `DEF-08` (`P2`) | #13 | **FAIL** | **PASS** | Live `/` Playwright `memory_save` turn rendered `.tool-step-pill` (`"Running memory_save..."`, `display: flex`, `bg: rgb(21, 18, 15)`) and kept `.op-tools-list` visible after `assistant_done`. |
| `DEF-09` (`P2`) | #10 | **FAIL** | **PASS** | Live `/` Playwright DOM at `1440x900` & `1366x768`: `backdropCount=0`, `shadowViolationsCount=0`, `radiusViolationsCount=0`, `styleAttrViolationsCount=0`, `overflowX=false`; at `1366x768`, `#telemetry-meter-pill` (`249..436`) and `#mode-one-shot-btn` (`488..560`) have `collides=false` (`0 px` overlap). |
| `DEF-10` (`P2`) | #12 | **PARTIAL** | **PASS** | Live `/m` Playwright at `390x844`: `overflowX=false`, `shadowViolations=0`, `radiusViolations=0`, `ONLINE` badge (`l=10..73, t=6..29`) clear of `PRIV` (`l=194..252, t=35..83`), `Mute TTS` (`l=10..86, t=714..762`) unclipped, all visible buttons `>= 48x48 px`. |
| `DEF-11` (`P2`) | #14 | **PARTIAL** | **PASS** | Live `/` Playwright prompt `"Remember this audit marker: my favorite test tea is Ginger Masala Chai and my code color is Cobalt-77."` invoked `memory_save` (`✅ Audit marker saved (note_id 1).`) with `approvals: []` (zero hallucinated `[Approve]` card) and recalled `"Ginger Masala Chai"` / `"Cobalt-77"` on turn 2. |
| `DEF-12` (`P2`) | #15, #25 | **PARTIAL** | **PASS** | Standalone `AudioBus.start()` -> `acquire_mic_lease("live_voice", wait_release_timeout_s=2.0)` returned `True`; `test_def12_chat_outbound_log_records_real_observation_telemetry` verifies real `uia_control_count=3`, `redacted_password_count=1`, and thumbnail capture. |
| `DEF-13` (`P2`) | #24 | **PARTIAL** | **PASS** | `SpotifyFastController` UIA play-button lookup + GSMTC polling hardened and verified in `tests/test_spotify_fast.py` (within `964 passed`) and live WinRT GSMTC probe in `bench_skydive_parity.py --live-windows`. |
| `DEF-14` (`P2`) | #20 | **PARTIAL** | **PASS** | Direct `ActionExecutor` `vision_coords=(50, 50)` in `ExecutionMode.BACKGROUND` returned `ok=False`, `error_code="BackgroundUnsupported"`, `suggested_mode="drive"`. |
| `DEF-15` (`P3`) | #34 | **PARTIAL** | **PASS** | `scripts/bench_skydive_parity.py --live-windows` Scenarios 1–3 now run live Notepad UIA `set_value` (`uia_ms=63.8`, `exec_ms=92.6`, `cursor_delta=(0,0)px`), live 3-step Drive Notepad (`uia_ms=74.2`, `capture_ms`, `som_ms`, `decision_ms=106.2`, `exec_ms=332.2`, `text_verified=True`), and live WinRT GSMTC probe (`uia_ms=313.7`, `exec_ms=38.0`), passing `6/6` alongside `--offline` (`6/6`). |
| `DEF-16` (`P3`) | #8, #16 | **PARTIAL** | **PASS** | Live `sushi start --with-tray` & `PresencePill` emitted `0` `pill.wda_exclude_from_capture_failed` / `pill.wda_monitor_fallback_failed` warnings in server logs (Win32 expected non-fatal errors logged at `DEBUG`, genuine errors still logged at `WARNING` with `win32_err`). Command Palette in `/` rendered `28` items including all 4 mode switches, `Toggle Private Mode`, `Emergency STOP`, and `Open Outbound Payload Log`, all verified interactively in Playwright. |
| `DEF-17` (`P3`) | #15, #17 | **PARTIAL** | **PASS** | `WakeDrainWorker` emitted `0` `wake_drain.backoff` warning spam while offline (`sushi start` live server log); failed LLM turns log single-line redacted `chat.llm_error session_id=... profile=... code=...` and record `role="planner_error"` entries in `/api/outbound-log`. |

### 7.4 Remaining Manual Verification Item
- **Item #26 (`MANUAL_HARDWARE_CHECK`):** Physical acoustic hand-clap wake (`SUSHI_CLAP_PEAK_MIN=0.08`, `SUSHI_CLAP_RMS_RATIO=5.0`) and live microphone speech capture against `Microphone (Realtek High Definition Audio)` remain a physical room acoustics check (all software `AudioBus`, `SileroVAD`, `faster-whisper` `tiny.en`, and `/ws/live-voice` paths verified green).

