# Phase 8 Implementation Plan — Native Desktop Presence, Realtime Voice & Chrome/Edge MV3 Side-Panel

**Spec & Contract Sources:** [ADR 012](docs/adr/012-native-desktop-presence-realtime-voice-and-sidepanel.md) *(numbered `012` because `011` is occupied by Phase 7)* · [spec.md](spec.md) · [design.md](design.md) · [GLOSSARY.md](GLOSSARY.md) · [constitution.md](.specify/memory/constitution.md)
**Baseline:** Phase 7 Complete (`519 passed` + `3` pre-existing `lessons.md` budget failures resolved in Gate 3, `ruff` + `mypy --strict` clean, `92.52 MiB` live RSS `<= 384 MB`, `6.25 ms` fast-path p99 `< 50 ms`, HEAD `e9a296d`)
**Execution Split:** **Part A (Gate 4A / Chat 2: Slices 1–2 — Native Windows Presence & Offline Voice Stack)** and **Part B (Gate 4B / Chat 3: Slices 3–4 — Gemini `3.8-live` Realtime Voice, Chrome/Edge MV3 Side-Panel & `verify_phase8.py`)**, strict Red-first TDD.
**Slice 1 & Slice 2 File-Surface Disjointness:** **YES — 100% strictly disjoint (`0` shared files).** Slice 1 owns `src/sushi/presence/`, `src/sushi/core/config.py`, `src/sushi/__init__.py`, `src/sushi/server/app.py` (presence pairing/status/lifespan hooks), `pyproject.toml`, and `.env.example`. Slice 2 owns `src/sushi/voice/` (excluding `live_session.py`), `src/sushi/body/watchdog.py`, `scripts/download_voice_models.py`, `docs/hey_sushi_wakeword_training.md`, and `tests/fixtures/`.

---

## Architecture & Dependency DAG (Zero Cycles)

```mermaid
flowchart TD
    Core["Existing Core: config.py + router.py + memory.py + privacy_guard.py + safety.py + desktop_tools.py + vision_grounding.py + watchdog.py + server/app.py"]
    S1["Slice 1 (Gate 4A): presence/{dpi_and_dll,tray,pill,red_modal}.py + config.py + __init__.py + server/app.py (pairing/presence) + pyproject.toml + .env.example"]
    S2["Slice 2 (Gate 4A): voice/{audio_bus,wakeword,reaper,stt_engine,stt_worker,tts_engine,tts_worker,clap_vad,wispr_bridge}.py + body/watchdog.py + download_voice_models.py + docs/hey_sushi_wakeword_training.md"]
    S3["Slice 3 (Gate 4B): voice/live_session.py + server/app.py (live_voice_control / transcripts / barge_in)"]
    S4["Slice 4 (Gate 4B): extensions/sushi-sidepanel/* + server/auth.py + server/app.py (sidepanel + Anti-ThisBash 403) + scripts/verify_phase8.py + Graphify"]

    Core --> S1
    Core --> S2
    S1 --> S2
    S2 --> S3
    S1 --> S4
    S3 --> S4
```

---

## `speckit-analyze` & `gstack-plan-eng-review` Audit Findings (Baked Into Slices)

1. **Zero Spec-vs-Plan-vs-Tasks Drift (`ADR-012` Numbering):**
   - `docs/adr/011-mcp-hub-personal-cron-urgent-calls-self-learning-and-privacy.md` already exists from Phase 7, so Phase 8 is consistently anchored to [ADR 012](docs/adr/012-native-desktop-presence-realtime-voice-and-sidepanel.md) across `spec.md`, `design.md`, `plan.md`, `tasks.md`, and `implementationprogress.md`.
2. **Win11 25H2 `onnxruntime.dll` Shadowing & Zero-`torch` Packaging Guard (`Slices 1, 2`):**
   - `pyproject.toml` bumps `pillow>=13.0.0` (Oct 2026 CVEs) and adds `google-genai>=3.7.0`, `websockets>=17.4`, `miniaudio>=1.73`, `faster-whisper>=1.2.1`, `ctranslate2>=4.9.1`, and `piper-tts>=1.8.0` (zero `torch`/`torchaudio` verified via `uv lock`/tree); `kokoro-onnx>=0.6.1` stays isolated in optional `[project.optional-dependencies] kokoro`.
   - `openwakeword` is **never** added to `pyproject.toml` (avoids `tflite-runtime` broken Windows py3.12 wheels and `~33 MB` `scikit-learn` bloat); `src/sushi/voice/wakeword.py` implements the 3-stage ONNX pipeline (`melspectrogram.onnx` → `embedding_model.onnx` → `hey_sushi.onnx`) directly on `onnxruntime>=1.32.0`.
   - `dpi_and_dll.py` registers `<venv>\Scripts` and `onnxruntime\capi` via `os.add_dll_directory()` before `import onnxruntime` and fails loud (`OrtShadowingError` + Tray alert) if `C:\Windows\System32\onnxruntime.dll` shadows PyPI ORT.
3. **Hard `<= 384 MB` RAM Mutual Exclusion & `<= 25 MB` Tray/Pill Ceiling (`Slices 1, 2, 3`):**
   - `PresencePill` + `TrayController` run in-process on a single `GetMessageW` Win32 `ctypes` UI thread (`~5–12 MB` RSS `<= 25 MB` cap), keeping `WS_EX_NOACTIVATE` active except when `wispr` or `Type/Ask` (`SUSHI_PILL_HOTKEY`) explicitly requests `AttachThreadInput` `EDIT` focus, and freeing `NIM_DELETE` across `WM_CLOSE`/`WM_DESTROY`/`WM_ENDSESSION`/`atexit`/`lifespan`.
   - `IdleModelReaper` runs `stt_worker.py` (`~250 MB`) and `tts_worker.py` (`~140–240 MB`) strictly as **mutually exclusive ephemeral subprocesses** (`kill(opposite)` before spawn, `SUSHI_SPEECH_IDLE_TTL_S=75.0`, `kill_all()` on Gemini Live start, and hook inside `WatchdogSupervisor._run_soft_reap()`), ensuring `0 MB` idle speech RAM and `<= 384 MB` peak.
4. **Anti-Echo Gemini `3.8-live` & Tool/Privacy Safety (`Slice 3`):**
   - `LiveVoiceSession` targets `SUSHI_LIVE_MODEL=gemini-3.8-live`, defaults to `SUSHI_LIVE_DUPLEX=false` (local `SileroVadGate` manual `activity_start`/`activity_end` + mic upload suppression during playback), enables `SlidingWindow(8000)` + `session_resumption` + rolling summary re-seed on `GoAway`/`1011`/`1007`, routes all `function_call`s strictly through `DesktopToolDispatcher` + `SafetyGate`, keeps `<= 1 FPS` JPEG screen share **OFF by default** per session (`_SENSITIVE_WINDOW_RE` auto-pause), and blocks Live streaming under `[private]` / `PrivacyRouterGuard`.
5. **Anti-ThisBash MV3 Isolation (`Slice 4`):**
   - `extensions/sushi-sidepanel/` requests strictly `["sidePanel","activeTab","scripting","storage"]`, pins `"key"` + `SUSHI_EXTENSION_ID`, sets global `default_path` (Edge #142 safe), stores `SUSHI_APP_SECRET` in `chrome.storage.local` via 6-digit Tray pairing (`POST /api/presence/pair/claim`, zero cookies), scrubs `ISOLATED`-world DOM (`<= 16 KB`) into `<untrusted_dom nonce="...">`, and renders exclusively via `textContent`.
   - `server/auth.py` + `app.py` enforce `Host: 127.0.0.1:8090`, pinned `chrome-extension://<ID>` Origin, and `403 RED_APPROVAL_BROWSER_FORBIDDEN` if `chrome-extension://` attempts `SafetyTier.RED` `"approve"` (requiring native Windows 11 Session 1 `NativeRedModal` hardware click).

---

## Vertical Slices, Exact File Surfaces, Deps & Red-First Oracles

| Chat | Slice | Exact Files Touched (Create / Modify) | `.env.example` & `pyproject.toml` Updates | Red-Capable Verification Oracle | Commit Boundary |
| --- | --- | --- | --- | --- | --- |
| **Gate 4A (Chat 2)** | **1** | **Create:** `src/sushi/presence/{__init__,dpi_and_dll,tray,pill,red_modal}.py`, `tests/test_phase8_presence.py`<br>**Modify:** `src/sushi/core/config.py`, `src/sushi/__init__.py`, `src/sushi/server/app.py`, `pyproject.toml`, `.env.example` | **Deps:** bump `pillow>=13.0.0`; add `google-genai>=3.7.0`, `websockets>=17.4`, `miniaudio>=1.73`, `faster-whisper>=1.2.1`, `ctranslate2>=4.9.1`, `piper-tts>=1.8.0`; optional `kokoro = ["kokoro-onnx>=0.6.1"]` (verify 0 `torch`/`torchaudio`)<br>**Env:** `SUSHI_TRAY_ENABLED`, `SUSHI_PILL_HOTKEY`, `SUSHI_EXTENSION_ID`, `SUSHI_WAKEWORD_MODEL`, `SUSHI_SPEECH_IDLE_TTL_S`, `SUSHI_TTS_BACKEND`, `SUSHI_PIPER_VOICE`, `SUSHI_LIVE_MODEL`, `SUSHI_LIVE_DUPLEX`, `SUSHI_LIVE_SCREEN_FPS` | `NO_PROXY=127.0.0.1,localhost uv run pytest tests/test_phase8_presence.py tests/test_config.py` | `feat(presence): add pure-ctypes Tray, PresencePill, NativeRedModal, and Phase 8 config/deps` |
| **Gate 4A (Chat 2)** | **2** | **Create:** `src/sushi/voice/{audio_bus,wakeword,reaper,stt_engine,stt_worker,tts_engine,tts_worker}.py`, `scripts/download_voice_models.py`, `docs/hey_sushi_wakeword_training.md`, `tests/fixtures/hey_sushi_sample.wav`, `tests/test_phase8_offline_voice.py`<br>**Modify:** `src/sushi/voice/clap_vad.py`, `src/sushi/voice/wispr_bridge.py`, `src/sushi/body/watchdog.py` | *(Already added in Slice 1 — zero shared file conflict)* | `NO_PROXY=127.0.0.1,localhost uv run pytest tests/test_phase8_offline_voice.py tests/test_voice_wake.py tests/test_watchdog.py` | `feat(voice): add AudioBus, ONNX WakeWordEngine, ephemeral STT/TTS workers, and miniaudio barge-in` |
| **Gate 4B (Chat 3)** | **3** | **Create:** `src/sushi/voice/live_session.py`, `tests/test_phase8_live_voice.py`<br>**Modify:** `src/sushi/server/app.py` | *(None)* | `NO_PROXY=127.0.0.1,localhost uv run pytest tests/test_phase8_live_voice.py` | `feat(live-voice): add Gemini 3.8 Live WSS session, anti-echo VAD, SafetyGate tools, and 1 FPS privacy share` |
| **Gate 4B (Chat 3)** | **4** | **Create:** `extensions/sushi-sidepanel/{manifest.json,service-worker.js,sidepanel.html,sidepanel.css,sidepanel.js}`, `scripts/verify_phase8.py`, `tests/test_phase8_sidepanel_and_gate.py`<br>**Modify:** `src/sushi/server/auth.py`, `src/sushi/server/app.py`, `implementationprogress.md`, `lessons.md`, `docs/codebase-map/{GRAPH_REPORT.md,graph.json}` | *(None)* | `NO_PROXY=127.0.0.1,localhost uv run pytest tests/test_phase8_sidepanel_and_gate.py` | `feat(sidepanel,phase8): add MV3 Side-Panel, Anti-ThisBash guards, and verify_phase8 gate` |
