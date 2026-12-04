# Phase 8 Tasks — Native Desktop Presence, Realtime Voice & Chrome/Edge MV3 Side-Panel

**Rule:** Strict Red-first TDD (`tests/` written and verified failing before implementation in every slice). Zero `except: pass`, zero `shell=True`, zero `torch`/`torchaudio`, `ruff check .` + `mypy src` (`--strict`) clean, `>= 85%` coverage, `NO_PROXY=127.0.0.1,localhost` + `trust_env=False` for loopback tests, Tray/Pill delta `<= 25 MB`, `<= 384 MB` live RSS (`500 MB` hard cap), `< 50 ms` fast-path p99, and zero regressions on Phase 1A–7 tests.

---

# Part A — Native Windows Presence & Offline Voice Stack (Gate 4A / Chat 2: Slices 1–2)

> **Parallel / Sequential Execution Declaration:** Slice 1 and Slice 2 file surfaces are **100% strictly disjoint (`0` shared files)**. Slice 1 freezes Phase 8 `SushiConfig`, `pyproject.toml`, `.env.example`, and `PresencePillProtocol` / `TrayControllerProtocol`; Slice 2 consumes those frozen interfaces across `src/sushi/voice/` and `src/sushi/body/watchdog.py`.

## Slice 1 — Native Windows Tray, `PresencePill`, `NativeRedModal` & Phase 8 Config/Deps
**Dependencies:** Phase 7 baseline (`522 passed`, `lessons.md <= 25 KB` clean).
**Exact Files Touched:**
- Create: `src/sushi/presence/{__init__,dpi_and_dll,tray,pill,red_modal}.py`, `tests/test_phase8_presence.py`
- Modify: `src/sushi/core/config.py`, `src/sushi/__init__.py`, `src/sushi/server/app.py`, `pyproject.toml`, `.env.example`
**Simplicity Check:** Pure Win32 `ctypes` (`user32`/`shell32`/`gdi32`) + `Pillow>=13.0.0` BGRA bitmap on one dedicated `GetMessageW` UI thread (`~5–12 MB` RSS `<= 25 MB` cap), replacing Tkinter `_EphemeralTkCapturePill` without Electron, WebView2, Qt, or `pystray`.

- [x] **T1.1 (Red-First Presence, Win11 25H2 DLL & Config Tests):** Create `tests/test_phase8_presence.py` and confirm Red-first failure covering:
  - `SushiConfig` parses and validates all Phase 8 keys (`tray_enabled`, `pill_hotkey`, `extension_id`, `wakeword_model`, `speech_idle_ttl_s`, `tts_backend`, `piper_voice`, `live_model`, `live_duplex`, `live_screen_fps`) with `.env.example` parity.
  - `dpi_and_dll.py` calls `SetProcessDpiAwarenessContext(-4)` on Win32, registers `<venv>\Scripts` + `onnxruntime\capi` via `os.add_dll_directory()`, and raises `OrtShadowingError` (`WIN11_ORT_DLL_SHADOWED`) if `onnxruntime` resolves to `System32`.
  - `TrayController` & `PresencePill` run in headless mode cleanly on CI/non-Win32 (`SUSHI_TRAY_ENABLED=false` or headless backend), maintain `WS_EX_NOACTIVATE` across `IDLE`/`LISTENING`/`THINKING`/`SPEAKING`, only clear `NOACTIVATE` + `AttachThreadInput` during explicit `EDIT` dictation, emit `Shell_NotifyIconW(NIM_DELETE)` deterministically on `stop()`, recover on `TaskbarCreated`, and stay `<= 25 MB` RSS delta in an isolated process probe.
  - `NativeRedModal` resolves `SafetyTier.RED` hardware `Approve`/`Deny` with `120s` fail-closed timeout; `POST /api/presence/pair/claim` enforces `IPRateLimiter` + single-use 6-digit code invalidation; `GET /api/presence/status` and `POST /api/presence/action` require auth and route Pill inputs through `FastPathRouter` (`< 50 ms`).
- [x] **T1.2 (Packaging, `.env.example` & `SushiConfig` / CLI):**
  - Update `pyproject.toml`: bump `pillow>=13.0.0`, add `google-genai>=3.7.0`, `websockets>=17.4`, `miniaudio>=1.73`, `faster-whisper>=1.2.1`, `ctranslate2>=4.9.1`, `piper-tts>=1.8.0` to `dependencies`, add optional `kokoro = ["kokoro-onnx>=0.6.1"]`, add `mypy` overrides (`miniaudio`, `faster_whisper`, `ctranslate2`, `piper`, `kokoro_onnx`), and verify `uv lock` pulls **zero** `torch`/`torchaudio`/`tflite-runtime`/`scikit-learn`.
  - Add Phase 8 keys to `.env.example` and `src/sushi/core/config.py`; add `sushi pair` / presence flags if needed in `src/sushi/__init__.py`.
- [x] **T1.3 (Implement `src/sushi/presence/` & Server Presence Endpoints):**
  - Implement `dpi_and_dll.py`, `tray.py`, `pill.py`, `red_modal.py`, and lazy `__init__.py` exports.
  - Wire `TrayController`, `PresencePill`, `NativeRedModal`, `POST /api/presence/pair/claim`, `GET /api/presence/status`, `POST /api/presence/action`, and clean `lifespan` `finally` shutdown into `src/sushi/server/app.py`.
- [x] **T1.4 (Slice 1 Gate & Atomic Commit):** Pass `NO_PROXY=127.0.0.1,localhost uv run pytest tests/test_phase8_presence.py tests/test_config.py`, `uv run ruff check .`, `uv run mypy src`, confirm zero `torch`, confirm `<= 25 MB` tray/pill delta, and commit atomically (`feat(presence): add pure-ctypes Tray, PresencePill, NativeRedModal, and Phase 8 config/deps`).

---

## Slice 2 — Shared `AudioBus`, Pure-ONNX `"Hey Sushi"` Wake Word & Ephemeral Offline STT/TTS
**Dependencies:** Slice 1 complete (or frozen `config.py` + `PresencePillProtocol`). *(Disjoint from Slice 1.)*
**Exact Files Touched:**
- Create: `src/sushi/voice/{audio_bus,wakeword,reaper,stt_engine,stt_worker,tts_engine,tts_worker}.py`, `scripts/download_voice_models.py`, `docs/hey_sushi_wakeword_training.md`, `tests/fixtures/hey_sushi_sample.wav`, `tests/test_phase8_offline_voice.py`
- Modify: `src/sushi/voice/clap_vad.py`, `src/sushi/voice/wispr_bridge.py`, `src/sushi/body/watchdog.py`
**Simplicity Check:** Pure-NumPy + `onnxruntime` 3-stage wake runner (zero `openwakeword` `tflite-runtime`/`sklearn` bloat), mutually exclusive stdin/stdout `stt_worker.py`/`tts_worker.py` (`100%` OS RSS reclamation + GPL isolation), and `miniaudio` push-generator playback.

- [x] **T2.1 (Red-First `AudioBus`, Wake Word & Offline STT/TTS Tests):** Create `tests/test_phase8_offline_voice.py` + `tests/fixtures/hey_sushi_sample.wav` and confirm Red-first failure covering:
  - `AudioBus` owns a single `sounddevice` input stream, gates `WakeWordEngine` *upstream* with `DoubleClapDetector` + RMS + `SileroVadGate` (`~0` wake ONNX calls on silent frames, `1.5s` pre-roll flush on speech onset), and degrades gracefully to double-clap-only when `hey_sushi.onnx` is missing.
  - `IdleModelReaper` spawns `stt_worker.py` (`faster-whisper tiny.en` INT8, `cpu_threads=2`, `num_workers=1`) and `tts_worker.py` (`piper-tts` `en_US-lessac-low` primary / `kokoro` opt-in) lazily (`0 MB` idle), kills `tts` before spawning `stt` and vice versa (strict mutual exclusion), terminates idle workers after `SUSHI_SPEECH_IDLE_TTL_S`, and hooks into `WatchdogSupervisor._run_soft_reap()`.
  - `miniaudio` output generator drains immediately (`< 30 ms`) on `BargeInEvent`, cancelling active `tts_worker.py` synthesis.
  - `WisprBridge` uses `PresencePill` native `EDIT` instead of `_EphemeralTkCapturePill` and falls back `wispr` → `groq` → `local_whisper` cleanly on Wispr absence / Groq error.
- [x] **T2.2 (Implement `src/sushi/voice/` Offline Stack, `watchdog.py` Hook & Model Downloader):**
  - Implement `audio_bus.py`, `wakeword.py`, `reaper.py`, `stt_engine.py`, `stt_worker.py`, `tts_engine.py`, `tts_worker.py`.
  - Update `clap_vad.py` (`VoiceWakeWorker` → `AudioBus` delegation), `wispr_bridge.py` (`PresencePill` + `local_whisper` fallback), and `body/watchdog.py` (`_run_soft_reap` speech worker reap).
  - Create `scripts/download_voice_models.py` (SHA-256 verified Silero/openWakeWord base ONNX + Piper `en_US-lessac-low` downloader) and `docs/hey_sushi_wakeword_training.md` (free ₹0 Colab `hey_sushi.onnx` synthesis/export guide).
- [x] **T2.3 (Slice 2 Gate & Atomic Commit):** Pass `NO_PROXY=127.0.0.1,localhost uv run pytest tests/test_phase8_offline_voice.py tests/test_voice_wake.py tests/test_watchdog.py`, `uv run ruff check .`, `uv run mypy src`, confirm `<= 384 MB` process-tree peak & `0 MB` idle worker RSS, and commit atomically (`feat(voice): add AudioBus, ONNX WakeWordEngine, ephemeral STT/TTS workers, and miniaudio barge-in`).

---

# Part B — Gemini `3.8-live` Realtime Voice, Chrome/Edge MV3 Side-Panel & Verification Gate (Gate 4B / Chat 3: Slices 3–4)

## Slice 3 — Gemini `3.8-live` Bidirectional Realtime Voice (`src/sushi/voice/live_session.py`)
**Dependencies:** Slices 1–2 complete.
**Exact Files Touched:**
- Create: `src/sushi/voice/live_session.py`, `tests/test_phase8_live_voice.py`
- Modify: `src/sushi/server/app.py`
**Simplicity Check:** Direct `google-genai>=3.7.0` `client.aio.live.connect()` adapter reusing existing `AudioBus`, `DesktopToolDispatcher`, `SafetyGate`, `vision_grounding._SENSITIVE_WINDOW_RE`, and `PrivacyRouterGuard`.

- [x] **T3.1 (Red-First Gemini `3.8-live` Tests):** Create `tests/test_phase8_live_voice.py` and confirm Red-first failure covering:
  - `LiveVoiceSession` connects with `gemini-3.8-live`, `response_modalities=["AUDIO"]`, `output_audio_transcription={}`, `SlidingWindow(8000)`, `session_resumption`, and streams `16 kHz` PCM in / `24 kHz` PCM out (killing offline STT/TTS workers via `IdleModelReaper.kill_all()` on start).
  - Anti-echo default (`SUSHI_LIVE_DUPLEX=false`) gates outgoing mic audio via `SileroVadGate` (`activity_start`/`activity_end`) and suppresses mic forwarding during `24 kHz` playback; `BargeInEvent` flushes playback buffer and sends interrupt immediately.
  - Live `function_call` dispatches strictly through `DesktopToolDispatcher` + `SafetyGate` (Red tools pause `FunctionResponse` behind `NativeRedModal` `120s` fail-closed TTL).
  - Opt-in `<= 1 FPS` JPEG screen share defaults `OFF`, deduplicates unchanged frames, pauses on `_SENSITIVE_WINDOW_RE` (`VISION_PRIVACY_BLOCKED`), blocks Live streaming under `[private]` / `PrivacyRouterGuard`, re-seeds on `GoAway`/`1011`/`1007`, and falls back to `OfflineSttEngine` + `LocalTtsEngine` on 429/disconnect.
- [x] **T3.2 (Implement `live_session.py` & Server WS Control):**
  - Implement `src/sushi/voice/live_session.py` and wire `live_voice_control` WS + `live_voice_transcript`/`barge_in`/`presence_state` broadcasts and clean `lifespan` stop in `src/sushi/server/app.py`.
- [x] **T3.3 (Slice 3 Gate & Atomic Commit):** Pass `NO_PROXY=127.0.0.1,localhost uv run pytest tests/test_phase8_live_voice.py`, `uv run ruff check .`, `uv run mypy src`, and commit atomically (`feat(live-voice): add Gemini 3.8 Live WSS session, anti-echo VAD, SafetyGate tools, and 1 FPS privacy share`).

---

## Slice 4 — Chrome/Edge MV3 Side-Panel, Anti-ThisBash Guards & `verify_phase8.py`
**Dependencies:** Slices 1–3 complete.
**Exact Files Touched:**
- Create: `extensions/sushi-sidepanel/{manifest.json,background.js,content_reader.js,sidepanel.html,sidepanel.css,sidepanel.js,README.md}`, `scripts/verify_phase8.py`, `tests/test_phase8_sidepanel_and_gate.py`, `tests/test_phase8_coverage_boost.py`
- Modify: `src/sushi/server/auth.py`, `src/sushi/server/app.py`, `src/sushi/core/config.py`, `src/sushi/presence/{tray,pill}.py`, `src/sushi/body/consent_overlay.py`, `src/sushi/voice/audio_bus.py`, `.env.example`, `implementationprogress.md`, `lessons.md`, `docs/codebase-map/{GRAPH_REPORT.md,graph.json}`
**Simplicity Check:** Zero-build HTML/CSS/JS MV3 extension (`["sidePanel","activeTab","scripting","storage"]`) with pure `textContent` rendering and strict FastAPI `Host`/Origin/Anti-ThisBash `403` enforcement.

- [x] **T4.1 (Red-First Side-Panel Security, DOM Isolation & Phase 8 Gate Tests):** Create `tests/test_phase8_sidepanel_and_gate.py` and confirm Red-first failure covering:
  - `manifest.json` declares strictly `["sidePanel","activeTab","scripting","storage"]`, `host_permissions: ["http://127.0.0.1:8090/*"]`, pinned `"key"`, global `side_panel.default_path`, and strict `CSP` (zero `<all_urls>`, `cookies`, `history`, `debugger`, `nativeMessaging`, `innerHTML`, `eval`, or `chrome.storage.sync`).
  - `auth.py` + `app.py` reject non-`127.0.0.1:8090` `Host` headers (`403`), reject unpinned `chrome-extension://*` or `http://evil` origins (`403`), require Bearer/WS-frame `SUSHI_APP_SECRET` (`401` without cookies), and enforce Anti-ThisBash `403 RED_APPROVAL_BROWSER_FORBIDDEN` when `chrome-extension://` submits `decision="approve"` for `SafetyTier.RED` (while allowing `"deny"` and native modal/PWA `"approve"`).
  - `POST /api/sidepanel/context` strips/bounds payloads (`<= 16 KB`) and wraps in `<untrusted_dom nonce="...">`; `POST /api/sidepanel/amber` requires `user_trusted=True`, rejects password/payment forms, and aborts on origin/URL change during the `4s` countdown.
- [x] **T4.2 (Implement `extensions/sushi-sidepanel/`, Server Side-Panel API & `scripts/verify_phase8.py`):**
  - Build `extensions/sushi-sidepanel/{manifest.json,background.js,content_reader.js,sidepanel.html,sidepanel.css,sidepanel.js,README.md}` (including Edge #142 tab-tracking resilience, `ISOLATED`-world DOM scrubber, 6-digit pairing UI, `4s` Amber countdown, Phase 6 `[Retry with Hint]`/`[Take Over]`/`[Abort]` cards, and Read-Only Red cards).
  - Harden `src/sushi/server/auth.py` + `src/sushi/server/app.py` (`/api/sidepanel/context`, `/api/sidepanel/amber`, `/api/sidepanel/amber/{action_id}/cancel`, `sidepanel_amber_*` WS events, Anti-ThisBash `403` guard).
  - Create `scripts/verify_phase8.py` (`--live`, `NO_PROXY`, `trust_env=False`, zero `torch`, `< 50 ms` fast-path p99, `<= 384 MB` live RSS, `<= 25 MB` tray/pill delta, MV3 manifest/security audit, offline voice round-trip, Live API & Side-Panel contracts, `>= 85%` coverage, `ruff`, `mypy --strict`, `audit_harness_budget.py`, `agentshield_audit.py`).
- [x] **T4.3 (Full Gate Verification & Phase 8 Closure):** Run `uv run python scripts/verify_phase8.py --live`, refresh Graphify (`uv run python scripts/update_graph.py`), update `implementationprogress.md` and `lessons.md`, and commit atomically on `main`.
