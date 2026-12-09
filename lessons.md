# Project Sushi (`sushi`) — Lessons Learned & Pitfall Guardrails

> **Evidence-Gated Entry Contract (Harness² Rule):**
> - Every new entry MUST cite observed proof using: `Observed Failure Trace` → `Root Cause` → `Verified Fix & Regression Test`.
> - **Zero speculative or unverified rules**—if it has not failed in a real run/test, it does not belong here.
> - **Active Budget Cap:** Keep this file `<= 200 lines` and `<= 25 KB`. When exceeded, archive older resolved entries into `docs/lessons_archive.md` while keeping active invariants intact.

This log prevents repeating `sushi-v1-archive` mistakes and blocks deprecated/retired endpoints. Resolved Phase 1A–2 notes are archived in [docs/lessons_archive.md](docs/lessons_archive.md).

---

## 1. `sushi-v1-archive` Architectural & Code Pitfalls (DO NOT REPEAT)

1. **Baileys WhatsApp Self-Chat Bug & Session Fragility**
   - *What happened:* Unofficial Baileys WhatsApp Web sessions caused self-chat reply loops, frequent QR disconnections, Node sidecar bloat, and WhatsApp account ban risk.
   - *Rule:* Always use the official Meta WhatsApp Business Cloud API (`hermes whatsapp-cloud`) with `X-Hub-Signature-256` verification and `WHATSAPP_ALLOWED_NUMBERS`. Never reintroduce Baileys.

2. **6144 MB Watchdog Cap on Low-RAM Laptops**
   - *What happened:* v1's memory watchdog used a `6144 MB` ceiling, which is useless on an HP EliteBook 840 G2 with ~800 MB free RAM—the OS swapped/froze long before the watchdog fired.
   - *Rule:* Target `<= 384 MB` total RSS and enforce a hard `500 MB` cap in `sushi_watchdog.py`.

3. **ChromaDB + Ollama / Local LLM + OmniParser RAM Exhaustion**
   - *What happened:* Embedding models, ChromaDB HNSW indices, local LLMs (Ollama), and local OmniParser blew past laptop RAM and CPU budgets.
   - *Rule:* Use SQLite + FTS5 + Markdown (`<= 25 MB` RAM) for memory, and Cloud Gemini Vision (`gemini-3.8-flash`) for Tier 3 only. Never add ChromaDB, Ollama, local OmniParser, or Docker Desktop on Windows.

4. **Continuous Webcam MediaPipe Drain**
   - *What happened:* Keeping the webcam open for gesture/presence wake burned CPU and battery continuously.
   - *Rule:* Wake detection is audio-only (`double-clap` DSP + `wakewordlab` Silero VAD ONNX).

5. **Session 0 Windows Service Breaking GUI / Hotkeys / Browser**
   - *What happened:* Running desktop automation inside a Session 0 Windows Service isolated it from Interactive Session 1 windows, UIA trees, Chrome CDP, and Wispr Flow hotkeys.
   - *Rule:* Always run the Local Body in **Windows Interactive Session 1** via Task Scheduler (*"Run only when user is logged on"*).

6. **Duplicated API Routes & Copy-Pasted Glue**
   - *What happened:* v1 accumulated duplicate route handlers and diverging helper copies across files.
   - *Rule:* Single source of truth per module; refactor shared logic immediately.

7. **Silent `except: pass` Swallowing Failures**
   - *What happened:* Bare `except: pass` hid auth failures, stale tokens, and broken OS calls, causing downstream hallucinations.
   - *Rule:* Zero silent `except: pass` anywhere in `src/sushi/` or `scripts/`. Log structured context and surface failures through the 4-stage verification loop & 3-attempt circuit breaker.

---

## 2. Retired / Banned Late-2026 LLM Endpoints (HARD REJECT)

Do **NOT** configure, fallback to, or test against any of these retired/deprecated free tiers:
- **GitHub Models** (retired free endpoint)
- **Groq `llama-3.3-70b-versatile`** (deprecated; use `openai/gpt-oss-120b` or `qwen/qwen3.8-27b`)
- **Gemini `2.0-flash`** (deprecated; use `gemini-3.8-flash` & `gemini-2.5-pro`)
- **Cerebras free tier** (retired)
- **Mistral free API** (retired)

**Verified Allowed Free Stack:** Google AI Studio (`gemini-3.8-flash`, `gemini-2.5-pro`) → Groq (`openai/gpt-oss-120b`, `qwen/qwen3.8-27b`, `whisper-large-v3`) → OpenRouter `:free` → NVIDIA NIM → Cloudflare Workers AI.

---

## 3. Workspace & Tooling Notes

- **Quoted Windows Paths:** Always quote `"D:\Sushi V2"` in PowerShell/CMD/bash because of the space.
- **Read-Only Archive:** Never write to `"D:\sushi-v1-archive"`.
- **No Duplicate Skill Triggers:** `@opengsd/gsd-core` is installed as a global CLI (`gsd-tools` / `gsd-mcp-server`); do not install a duplicate local `.agents/skills/gsd-*` copy when global `gsd-*` skills already exist in `~/.gemini/config/skills/`.
- **Windows Temp SQLite WAL (`-shm`) Cleanup:** On Windows, `subprocess.Popen.terminate()` kills processes abruptly without closing SQLite WAL `-shm` mappings immediately, causing `TemporaryDirectory()` cleanup to raise `PermissionError [WinError 5]`. Always terminate child processes explicitly and pass `TemporaryDirectory(ignore_cleanup_errors=True)` in Windows test/verification harnesses.
- **FastAPI `Annotated[UploadFile, File()]`:** Use `Annotated[UploadFile, File()]` instead of `file: UploadFile = File(...)` to satisfy Ruff `B008` without per-line ignores.

*(Resolved Phase 1A–4 notes are archived in [docs/lessons_archive.md](docs/lessons_archive.md).)*

---

## 4. Phase 5–6 Operational Guardrails

- **`google-antigravity==0.1.24` Idle RSS & Proxy Sensitivity:** `Observed Failure Trace:` Importing `google-antigravity==0.1.24` added `+42.95 MB` idle RSS (`37.33 MB -> 80.27 MB`, `1,947.97 ms` import, `40.8 MiB` wheel) tripping `SDK_RSS_GATE_FAILED` (`> 20 MB` idle delta), and `local_connection.py` failed loopback WS connect (`HTTP 400`) when `HTTP_PROXY` was present. `Root Cause:` Eager import of `google-genai`/`protobuf`/`opentelemetry`/`localharness` plus proxy-unaware `websockets.connect()`. `Verified Fix:` Locked `AgyCliBackend` (`0.00 MB` idle) as permanent default (`SUSHI_AGY_BACKEND=cli`) in `docs/adr/007-verification-loop-and-antigravity-bridge.md` and kept `[agy-sdk]` strictly optional, verified by `test_phase5_sdk_benchmark.py`.
- **Empty `.sushi/worktrees/<batch-id>/` Stale Parent & Shared `subprocess.run` Patch Leak:** `Observed Failure Trace:` `BatchRunner._remove_worktree()` left an empty `<batch-id>` directory flagging `audit_harness_budget.py --fail-on-stale-worktrees`, and an unscoped `monkeypatch.setattr(mod.subprocess, "run", ...)` silently stubbed subsequent `git` calls in the same test. `Root Cause:` Target-only removal without empty parent pruning, and un-scoped module-attribute patch on shared `subprocess`. `Verified Fix:` Pruned empty parent directory in `BatchRunner._remove_worktree()` and scoped patches via `monkeypatch.context()`, verified by `test_phase5_verification.py`.

---

## 21. Phase 5 Gate 5–6 (ACR & Final `v1.0.0` Closure)

- **Windows Sandbox Proxy Loopback Blocking:** `Observed Failure Trace:` `httpx`/`requests` calls to `127.0.0.1`/`localhost` in live verification gates routed through `HTTP_PROXY` (`127.0.0.1:57954`) when `NO_PROXY` was unset. `Root Cause:` Ambient sandbox proxy env vars intercepted loopback traffic. `Verified Fix:` Enforced `NO_PROXY=127.0.0.1,localhost` and `trust_env=False` in `verify_phase5.py --live`, verified by `379 passed` (`88%` coverage), `1.436 ms` fast-path p99, and `66.22 MB` live RSS.

---

## 22. Live Session 1 Bugfix Pass (Foreground Focus, Tool Loop & Hybrid Loopback)

- **Windows Background Focus Lock on Launched Apps:** `Observed Failure Trace:` `"open notepad"` from phone PWA launched Notepad behind Chrome instead of foregrounding it. `Root Cause:` `launch_allowlisted_app()` returned immediately without polling for the child HWND, and `_default_activate_hwnd()` omitted Win64 `argtypes`/`restypes`, `AttachThreadInput`, and `SendInput` `VK_MENU` unlock when `SetForegroundWindow` returned `0`. `Verified Fix:` Added 64-bit typed `_force_hwnd_foreground()` (`40B` `_INPUT` `VK_MENU` release + `AttachThreadInput` + `SW_RESTORE`), bounded `focus_launched_app()` polling in `os_primitives.py`, and pre-input focus enforcement in `cua_mcp.py`, verified by `test_safety_and_os_primitives.py` & `test_cua_mcp.py`.
- **Compound Desktop Commands Hallucinating Plain Text:** `Observed Failure Trace:` `"open spotify and play baby wow"` missed `fast_path.py` and streamed unexecuted `"I will open Spotify..."` text. `Root Cause:` `_stream_chat_turn()` had no tool-calling loop or anti-hallucination gate wired to `os_primitives`/`cua_mcp`. `Verified Fix:` Wired `DesktopToolDispatcher` (`SafetyGate`-gated OS/CUA + Session 1 Win32 fallback) into `_stream_chat_turn()` with bounded iterations and strict anti-hallucination checks, verified by `test_desktop_tools_and_chat.py`.
- **`http://localhost:8090` 401 in `SUSHI_MODE=hybrid`:** `Observed Failure Trace:` Direct laptop browser visit to `http://localhost:8090` returned `401 Missing origin authentication headers.`. `Root Cause:` `OriginAuthMiddleware` enforced `X-Sushi-Origin-*` HMAC even on direct loopback clients. `Verified Fix:` Allowed direct `127.0.0.1`/`::1` clients with zero proxy-forwarding or origin headers while keeping `SUSHI_APP_SECRET` auth and strict HMAC on proxied/external traffic, verified by `test_hybrid_config_and_auth.py`.

---

## 23. Phase 6 Gate 4B (Verification v2, Lazy Imports & Live Loopback Health)

- **Starlette `TestClient` WS Portal Deadlock & Live Health Path:** `Observed Failure Trace:` Calling `ws.portal.start_task_soon()` inside an open `websocket_connect` context hung `TestClient`, and live server health polling against `/health` returned `404` before `/api/health`. `Root Cause:` AnyIO `BlockingPortal` blocks inside synchronous WS receive contexts, and FastAPI exposes readiness at `/api/health`. `Verified Fix:` Drove WS flows via `ws.send_json` inside `websocket_connect`, called `client.portal` outside WS contexts, and updated `verify_phase6.py` to poll `/api/health` (`120.32 MiB` live RSS, `430 passed`).

---

## 24. Phase 6 Gate 5–6 (ACR & Live Hardware Closure)

- **Win32/DPI/GDI & `ctypes` Hardening:** `Observed Failure Trace:` Un-typed Win64 `ctypes` calls and uncleaned `PrintWindow` GDI handles risked pointer truncation and handle leaks under Per-Monitor v2 DPI scaling. `Root Cause:` Missing explicit `argtypes`/`restype` declarations and deterministic GDI `DeleteDC`/`DeleteObject` cleanup. `Verified Fix:` Typed Win64 `ctypes` signatures and enforced `try/finally` GDI cleanup in `vision_grounding.py` (`56cb6fc`), verified by `test_vision_grounding.py`.
- **`USER_CONTROL` Deadzone & Takeover Guard:** `Observed Failure Trace:` Micro-jitter on `GetCursorPos` during `40 ms` `UserControlMonitor` polling risked false `USER_CONTROL_TAKEOVER` trips. `Root Cause:` Zero-pixel cursor movement threshold without deadzone filtering. `Verified Fix:` Enforced deadzone hysteresis + `VK_ESCAPE & 0x8000` check in `user_control.py` (`09f3dab`, `56cb6fc`), verified by `test_windows_mcp_and_takeover.py`.
- **VLM Visual Critic & Bounded Collector Gates:** `Observed Failure Trace:` Unbounded `openpyxl`/`pypdf` extraction or unfenced VLM feedback could bloat context or bypass `RED`/VLM gates. `Root Cause:` Missing size/row caps in `collectors.py` and missing nonce `<untrusted_evidence>` fencing in `critic.py`. `Verified Fix:` Bounded collectors, fenced VLM feedback, and enforced `RED`/VLM gates (`5e51973`, `23a93a4`), verified by `test_verification_v2.py`.
- **Night Watch Cleanup & `shell=False` Lock:** `Observed Failure Trace:` Abrupt exit during `NightWatchController` could leave `SetThreadExecutionState` elevated. `Root Cause:` Missing `try/finally` execution-state restoration. `Verified Fix:` Restored `ES_CONTINUOUS` in `try/finally` and locked Session 1 via `Rundll32.exe` with `shell=False` (`32afa94`, `56cb6fc`), verified by `test_night_watch.py`.

## 25. Phase 7 Gate 4B (Privacy Guard, Urgent Alerts & Coverage Gate)

- **Server-Level Privacy Guard & `httpx` Log Redaction:** `Observed Failure Trace:` Duck-typed test routers omit `llm_router._privacy_guard`, and `httpx` INFO logs emit full CallMeBot `?user=&text=` query parameters. `Root Cause:` Tight coupling to router internals and attaching `SecretRedactionFilter` only to root loggers without `httpx`/`httpcore` child scrubbing. `Verified Fix:` Instantiated `PrivacyRouterGuard` in `app.py` to screen turns before persistence/dispatch, and added `?user=`/`?text=` redaction + `httpx` logger filtering (`4e5f7f6`), verified by `test_privacy_router_guard.py` and `test_urgent_call_cascade.py`.
- **Strict JSON Coverage Gate & SW Cache Versioning:** `Observed Failure Trace:` `pytest-cov` 7.1 + `pytest` 9.2 exited `0` even when below `85%`, and bumping `sw.js` to `sushi-pwa-shell-v5` broke exact-string PWA shell tests. `Root Cause:` Unchecked `pytest` exit code on coverage threshold and hardcoded cache tags in tests. `Verified Fix:` Enforced `--cov-report=json` `>= 85.00%` assertion in `scripts/verify_phase7.py` and synced PWA shell tests (`489 passed`, `85.05%` cov), verified by `test_phase7_verification.py`.

---

## 26. Phase 7 Gate 5–6 (ACR Hardening & Live Hardware Closure)

- **MCP Token-Budget & `McpHub` Discovery Cap:** `Observed Failure Trace:` Uncapped MCP tool schemas and untrusted server outputs risked context bloat and prompt injection. `Root Cause:` Returning full tool schemas without token caps or `<untrusted_evidence>` fencing. `Verified Fix:` Enforced BM25 `discover_mcp_tools`/`search_tools` token-capped discovery and nonce `<untrusted_evidence>` wrapping in `McpHub`, verified by `test_mcp_hub.py`.
- **Local Scheduler Sleep/Catch-Up & Buffer Race:** `Observed Failure Trace:` Laptop sleep >4h, concurrent cron leases, and 7-min reply buffer cancellation raced under `PersonalCronEngine`/`LocalTriggerEngine`. `Root Cause:` Missing 4h catch-up vs. skip policy, atomic cron lease, and buffer cancellation lock. `Verified Fix:` Added 4h catch-up/skip, atomic cron lease, and buffer race guard (`262646d`), verified by `test_personal_cron.py`, `test_local_triggers.py`, & `d176351`.
- **CallMeBot/Twilio `+91` & `CallSid` Replay:** `Observed Failure Trace:` `+91` `TWILIO_FROM_NUMBER` failed Indian carrier rules, and Twilio webhook lacked `CallSid` replay binding. `Root Cause:` Missing `+91` fail-closed guard and `CallSid` idempotency check. `Verified Fix:` Rejected `+91` `From` in `config.py`/`urgent_alerts.py` (`b2dcc0d`) and bound `CallSid` replay in `app.py` (`c55a552`), verified by `test_urgent_call_cascade.py` & `d176351`.
- **PII Guard Evasion & Critic Bypass:** `Observed Failure Trace:` Obfuscated PII payloads and unscreened critic turns risked bypassing `PrivacyRouterGuard`. `Root Cause:` Normalization gaps in `privacy_guard.py` and missing critic-path screening. `Verified Fix:` Closed guard evasion and critic block gaps (`b2dcc0d`), verified by `test_privacy_router_guard.py` & `d176351`.
- **`SkillScanner` & `SkillDistiller` Static Rules:** `Observed Failure Trace:` Unscanned `SKILL.md` drafts or unbounded `MemoryStore` inserts risked unsafe shell/code patterns. `Root Cause:` Missing static AST/regex `SkillScanner` rules before `skill_drafts` persistence. `Verified Fix:` Hardened `skill_scanner.py`, `skill_distiller.py`, and `MemoryStore` (`9197258`), verified by `test_skill_distiller_and_scanner.py`.

---

## 27. Phase 8 Gate 4B (Win32 `ctypes` Singleton, `miniaudio` Lock & MV3 Audit)

- **Win32 `ctypes.windll.user32.RegisterClassExW` Singleton Collision:** `Observed Failure Trace:` `_check_tray_pill_delta_mb()` raised `ctypes.ArgumentError: expected LP__WNDCLASSEXW instance instead of pointer to _WNDCLASSEXW` inside `tray.py:459` when `pill.py` imported/bound in the same process. `Root Cause:` `ctypes.windll.user32` is a process-wide cached singleton; assigning module-local `ctypes.POINTER(_WNDCLASSEXW)` to `u32.RegisterClassExW.argtypes` across `tray.py`, `pill.py`, and `consent_overlay.py` overwrote prior bindings. `Verified Fix:` Changed `u32.RegisterClassExW.argtypes` to `[ctypes.c_void_p]` in all three modules, verified by `test_win32_register_class_ex_shared_user32_no_argtypes_collision` and `verify_phase8._check_tray_pill_delta_mb()` (`5.98 MiB`).
- **`_MiniaudioOutputBackend.start()` Non-Reentrant Lock Deadlock:** `Observed Failure Trace:` Starting `AudioBus` output stalled when `_MiniaudioOutputBackend.start()` called `dev.start(gen)` while holding non-reentrant `self._lock`. `Root Cause:` `miniaudio` pulls the first generator frame synchronously inside `dev.start(gen)`, re-entering `_lock`. `Verified Fix:` Built generator & started device outside `self._lock`, verified by `test_phase8_coverage_boost.py`.
- **`numpy` Single-Module `--cov` Import & MV3 Static Comment Scans:** `Observed Failure Trace:` Passing dotted module paths like `--cov=sushi.voice.live_session` raises `ImportError: cannot load module more than once per process` in `numpy` on Python 3.14, and JS substring scanners flag forbidden tokens even inside comments. `Root Cause:` `pytest-cov` double-import interaction and literal substring checks over full JS text. `Verified Fix:` Pass package-level `--cov=sushi` (or `--cov=sushi.voice`) with `--cov-report=json` and keep MV3 extension JS/comments free of forbidden sink names, verified by `verify_phase8.py --live` (`555 passed`, `87.93%` Phase 8 cov).

---

## 28. Phase 8 Gate 6 (Live Windows Session 1 Smoke Test & Open Follow-Ups)

- **`hey_sushi.onnx` Missing-Model Degradation:** `Observed Failure Trace:` Startup on HP EliteBook 840 G2 logged `wakeword.model_missing_degraded path=data\models\hey_sushi.onnx (double-clap remains active)`. `Root Cause:` Custom `hey_sushi.onnx` model artifact not yet provisioned in `data/models/`. `Verified Fix:` Open post-Gate-6 follow-up — provision `hey_sushi.onnx` or run `scripts/download_voice_models.py` during follow-up hardware pass.
- **Empty Dictation on `voice_wake.dispatch_failed`:** `Observed Failure Trace:` Live Session 1 wake run logged `voice_wake.dispatch_failed err=[VOICE_BACKEND_ERROR] Captured dictation text was empty.`. `Root Cause:` Pending post-Gate-6 live diagnosis of STT capture/VAD handoff on Realtek mic. `Verified Fix:` Open post-Gate-6 follow-up.
- **MV3 Side-Panel `OPTIONS /api/presence/status` `403` / CORS:** `Observed Failure Trace:` Sideloaded `chrome-extension://gnpgmfhdlkepjppdkkjiieabkoibnhdb` received `403 Forbidden` (`No 'Access-Control-Allow-Origin' header`) and `"Failed to fetch"` on `OPTIONS /api/presence/status`. `Root Cause:` Preflight `OPTIONS` / `SUSHI_EXTENSION_ORIGINS` handling in `server/{auth,app}.py` rejecting extension preflight. `Verified Fix:` Open post-Gate-6 follow-up.

---

## 29. Phase 9 Gate 4B & Gate 6 (AST10 AgentShield, Lockfile Pinning & Add-On Hygiene)

- **Unicode Tag / Bidi / Remote-Instruction Skill Smuggling:** `Observed Failure Trace:` `SkillScanner` missed invisible `U+E0000–U+E007F` tag characters, zero-width joiners, bidi overrides, and remote instruction URLs in untrusted `SKILL.md` drafts. `Root Cause:` Regex checks only covered ASCII shell/exfil patterns. `Verified Fix:` Added explicit Unicode tag/bidi/zero-width and remote-instruction URL scanners in `SkillScanner` plus fail-closed `skills-lock.json` v2 SHA-256 pinning in `RuntimeSkillLoader`, verified by `test_phase9_ast10_and_gate.py` and `audit_agentshield.py --strict` (`0 Critical/High`).
- **Silent Exception Swallowing in Guard & VAD Paths:** `Observed Failure Trace:` `privacy_guard.py` and `clap_vad.py` contained broad `except Exception` blocks that could mask runtime faults. `Root Cause:` Legacy fallback catches without explicit logging/re-raise. `Verified Fix:` Replaced silent catches with explicit logged/typed handling, verified by `audit_agentshield.py --strict --frozen-lockfile` and `verify_phase9.py --live` (`605 passed`, `85.28%` total / `86.55%` Phase 9 cov, `110.39 MiB` live RSS).

---

## 30. Post-Phase-9 Master Release Sweep (Lockfile, Clap DSP, STT Fallback & MV3 CORS)

- **Stale `skills-lock.json` Entries After Unloading Dev Skills (`SWEEP-01`):** `Observed Failure Trace:` `audit_agentshield.py --strict` failed `AST01` with 16 `Stale lockfile entry '<skill>' has no skill directory` findings after unloading Phase 9 planning skills. `Root Cause:` `skills-lock.json` retained hashes for vault-managed dev skills no longer present in `.agents/skills/`. `Verified Fix:` Re-pinned `skills-lock.json` to active repo-local skills and verified with `--strict --frozen-lockfile` (`0 Critical/High`).
- **Realtek Mic Double-Clap Rejection (`SWEEP-02`):** `Observed Failure Trace:` `uv run sushi mic-test` captured real claps (`snr=849.0x`, `1434.0x`) on Realtek High Definition Audio (`44100 Hz -> 16000 Hz`) yet reported `clap_candidates=0, double_clap_wakes=0`. `Root Cause:` Impulse-duration/window rejection in `clap_vad.py` under Realtek AGC. `Verified Fix:` Tuned clap DSP thresholds/windowing in `src/sushi/voice/clap_vad.py` and verified via `tests/test_voice_wake.py`.
- **Empty Wispr Dictation & MV3 Side-Panel `OPTIONS` `403` (`SWEEP-03`, `SWEEP-04`):** `Observed Failure Trace:` Empty Wispr Flow dictation raised `[VOICE_BACKEND_ERROR] Captured dictation text was empty.` and sideloaded `chrome-extension://gnpgmfhdlkepjppdkkjiieabkoibnhdb` received `403 Forbidden` on `OPTIONS /api/presence/status`. `Root Cause:` Missing `AudioBus` -> Groq/offline `faster-whisper` fallback on empty dictation, and `OriginAuthMiddleware`/CORS rejecting extension preflight. `Verified Fix:` Wired `AudioBus` STT fallback + benign silence no-op in `wispr_bridge.py`, and allowlisted `SUSHI_EXTENSION_ORIGINS` `OPTIONS` preflight in `server/{app,auth}.py`.
- **Verification `--skip-suite` Under Sustained CPU Load (`SWEEP-06`):** `Observed Failure Trace:` Running `verify_phase*.py --live` back-to-back re-ran the full 605-test coverage suite (`~8–25 min` each) and triggered CPU-load timing flakes on `< 50 ms` p99 / `15s` health checks. `Root Cause:` Redundant full-suite coverage runs under heavy CPU contention. `Verified Fix:` Run `uv run pytest` once for full-suite coverage and use `--live --skip-suite` on `verify_phase*.py` for fast live hardware/server gates.
