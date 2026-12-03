# ADR 012: Native Windows Desktop Presence, Offline/Realtime Voice Stack & Chrome/Edge MV3 Side-Panel

- **Status:** Accepted (Phase 8 Architectural Lock-In; extends ADR 002, ADR 003, ADR 004, ADR 006, ADR 010, & ADR 011; numbered `012` because `011` is occupied by Phase 7)
- **Date:** 2026-12-04
- **Context:** Phases 0–7 delivered the portable ₹0 core (`<= 384 MB` live RSS, `500 MB` hard watchdog cap, `< 50 ms` regex fast-path, zero `torch`/`torchaudio`), Installable PWA (`127.0.0.1:8090`), Windows Session 1 Local Body, 4-Stage Verification v2, Tier 3 Cloud Vision, MCP Hub, Personal Cron, Urgent Calls, Self-Learning, and `PrivacyRouterGuard`. Phase 8 completes Sushi's daily desktop experience with an always-on native Windows Session 1 System Tray + Floating Status Pill (`<= 25 MB` incremental RSS), an offline zero-`torch` voice stack (custom `"Hey Sushi"` ONNX wake word, `faster-whisper` `tiny.en` INT8 STT, `piper-tts` / optional `kokoro-onnx` TTS), bidirectional Gemini `3.8-live` realtime voice + opt-in `<= 1 FPS` screen share, and a hardened Chrome/Edge MV3 Side-Panel extension—without breaching the `<= 384 MB` integrated RAM ceiling or introducing browser-DOM RCE vectors.

---

## Decision

### 1. Process Topology & Mutually Exclusive Speech Workers (`<= 384 MB` Integrated Ceiling)
1. **Core `sushi start` Resident Process (`~110–135 MB` RSS):**
   - Hosts FastAPI/Uvicorn (`127.0.0.1:8090`), SQLite WAL+FTS5 memory, `LLMRouter`, `SafetyGate`, `VoiceWakeWorker`/`AudioBus` (single mic stream + `SileroVadGate` + pure-ONNX `"Hey Sushi"` wake runner), and the in-process pure Win32 `ctypes` `TrayController` + `PresencePill` UI thread (`~5–12 MB` incremental RSS).
2. **Mutually Exclusive Ephemeral Offline Speech Subprocesses (`IdleModelReaper`):**
   - Offline STT (`stt_worker.py`: `faster-whisper>=1.2.1` + `ctranslate2>=4.9.1`, `tiny.en` `int8`, `cpu_threads=2`, `num_workers=1`, `~250 MB` RSS) and offline TTS (`tts_worker.py`: `piper-tts>=1.8.0` primary with `en_US-lessac-low` 16 kHz default via `SUSHI_PIPER_VOICE`, or optional `[kokoro]` `kokoro-onnx>=0.6.1` via `SUSHI_TTS_BACKEND=piper|kokoro`, `~150–295 MB` peak RSS) MUST execute in **mutually exclusive ephemeral stdin/stdout child subprocesses** (`shell=False`, `scrub_child_env()`).
   - **Mutual Exclusion & Reclamation:** Windows UCRT and `onnxruntime` CPU memory arenas retain freed heap pages in-process after `del model; gc.collect()`. Terminating child workers via `IdleModelReaper` after `SUSHI_SPEECH_IDLE_TTL_S` (`60–90s` default) or **immediately before spawning the opposite speech worker** (STT ↔ TTS) forces Windows to reclaim 100% of working set pages, isolates GPL-3.0 `piper-tts`, and ensures neither worker runs during active Gemini Live sessions.
   - **Watchdog Integration (`src/sushi/body/watchdog.py`):** `WatchdogSupervisor.process_tree_rss_mb()` accounts for the full `sushi start` + ephemeral speech worker process tree against `384 MB` soft / `500 MB` hard caps; `_run_soft_reap()` invokes `IdleModelReaper` to terminate idle speech workers before any hard kill.

### 2. Native Windows Session 1 Desktop Presence (`src/sushi/presence/`, `<= 25 MB` RSS)
1. **Pure Win32 `ctypes` Tray + Layered Floating Pill (`TrayController`, `PresencePill`):**
   - Uses `user32` / `shell32` / `gdi32` via pure `ctypes` on a single dedicated `GetMessageW` UI thread inside `sushi start` (`SUSHI_TRAY_ENABLED=true`, headless no-op on CI/non-Win32), bridged to `asyncio` via `loop.call_soon_threadsafe()` and `PostMessageW()`.
   - Calls `SetProcessDpiAwarenessContext(-4)` (Per-Monitor v2 DPI) on startup and handles `WM_DPICHANGED` for crisp rendering with `Pillow>=13.0.0` pre-multiplied BGRA bitmaps via `UpdateLayeredWindow` (`WS_EX_LAYERED | WS_EX_NOACTIVATE | WS_EX_TOPMOST | WS_EX_TOOLWINDOW`).
   - Registers `RegisterWindowMessageW("TaskbarCreated")` to restore the tray icon if `explorer.exe` restarts, and invokes `Shell_NotifyIconW(NIM_DELETE, ...)` deterministically across `WM_CLOSE`, `WM_DESTROY`, `WM_ENDSESSION`, `atexit`, and FastAPI lifespan `finally`.
2. **Focus Discipline & Native `EDIT` Replacement for Tkinter:**
   - Displays live state (`Idle`, `Listening`, `Thinking`, `Speaking`, `Approval Needed`, `Offline/Error`) and quick actions (`Open PWA`, `Toggle Wake`, `Toggle Live Voice`, `Screen Share (1 FPS)` off-by-default, `Mute TTS`, `Show 6-Digit Pairing Code`, `Pause/Exit`) without stealing focus (`WS_EX_NOACTIVATE` + `MA_NOACTIVATE`).
   - Replaces `_EphemeralTkCapturePill` (`tkinter`) in `src/sushi/voice/wispr_bridge.py` with the native Win32 `EDIT` expansion bar inside `PresencePill`, temporarily clearing `WS_EX_NOACTIVATE` and running `AttachThreadInput` → `SetForegroundWindow` → `SetFocus` **only** during `wispr` dictation or explicit `Type / Ask` / `SUSHI_PILL_HOTKEY` (`ctrl+alt+s` via `RegisterHotKey`), restoring `WS_EX_NOACTIVATE` immediately on submit/`Esc`/collapse.
   - Pill text input routes through `FastPathRouter` first (`< 50 ms` p99 preserved).

### 3. Unified `AudioBus`, Pure-ONNX `"Hey Sushi"` Wake Word & Win11 25H2 Guard (`src/sushi/voice/`)
1. **Single-Mic `AudioBus` Ownership:**
   - `VoiceWakeWorker` owns the sole calibrated `sounddevice` input stream (`select_input_stream_params_ex`), operating a deterministic state machine (`PASSIVE_WAKE` → `ACTIVE_STT` | `GEMINI_LIVE`).
   - **Upstream Gating (`~0%` Silence CPU):** Runs `DoubleClapDetector` + cheap NumPy RMS check + standalone `SileroVadGate` (`512`-sample / `32 ms`, `1` ORT thread) **upstream** of `WakeWordEngine` while maintaining a `1.5s` pre-roll ring buffer. Only when `SileroVadGate` detects speech onset does `AudioBus` flush the pre-roll and push `1280`-sample (`80 ms`) frames into `WakeWordEngine`, keeping idle wake inference CPU near `0%`.
2. **Zero-`sklearn` / Zero-`tflite-runtime` 3-Stage ONNX Wake Runner (`src/sushi/voice/wakeword.py`):**
   - Implements a pure-NumPy + `onnxruntime` 3-stage `openWakeWord`-compatible pipeline (`melspectrogram.onnx` → `embedding_model.onnx` → custom `hey_sushi.onnx` trained via ₹0 Google Colab / `livekit-wakeword`) directly on Sushi's existing `onnxruntime>=1.32.0`, avoiding `openwakeword`'s PyPI `tflite-runtime` (broken on Windows Python 3.12+) and `scikit-learn` (`+33 MB` RAM) dependencies.
   - Degrades gracefully to double-clap-only if `data/models/hey_sushi.onnx` is not yet installed; `scripts/download_voice_models.py` provisions SHA-256-verified base ONNX feature models.
3. **Windows 11 25H2 `onnxruntime.dll` Shadowing Preflight:**
   - Registers `<venv>\Scripts` and `<site-packages>\onnxruntime\capi` via `os.add_dll_directory()` before importing `onnxruntime` and verifies the loaded DLL path is not shadowed by inbox `C:\Windows\System32\onnxruntime.dll` (`WinError 1114` / `0xc0000005` guard), surfacing a visible `PresencePill` / Tray alert on failure.
4. **WASAPI Output & Barge-In (`miniaudio>=1.73`):**
   - Uses `miniaudio.PlaybackDevice` with a push-driven PCM generator for both `LocalTtsEngine` and Gemini Live `24 kHz` output, flushing the ring buffer and firing `BargeInEvent` in `< 30 ms` on interruption.
5. **STT Fallback Chain:**
   - `wispr` (when Wispr Flow active) → `groq` (`whisper-large-v3`) → `local_whisper` (`OfflineSttEngine` `faster-whisper tiny.en` INT8 worker on Groq error/offline/missing key, or selectable via `VOICE_BACKEND=local_whisper`).

### 4. Gemini `3.8-live` Realtime Voice & Tool/Privacy Gates (`src/sushi/voice/live_session.py`)
1. **Protocol & Resilience (`google-genai>=3.7.0`, `websockets>=17.4`):**
   - Connects via `client.aio.live.connect(model=config.live_model, config=LiveConnectConfig(...))` defaulting to `SUSHI_LIVE_MODEL=gemini-3.8-live` (avoiding `gemini-4-live` day-one `SILENT` tool-response loop and `1007` thinking disconnects while remaining 1-env-var configurable).
   - Streams `16 kHz` 16-bit mono PCM in (`audio/pcm;rate=16000`) and plays `24 kHz` mono PCM out with `response_modalities=["AUDIO"]` and `output_audio_transcription={}` (iterating every part in `model_turn.parts`).
   - Enables `context_window_compression=SlidingWindow(trigger_tokens=8000)` and `session_resumption` (persisting handles and maintaining a rolling client summary to re-seed fresh sessions on `GoAway`, `1011`, or `1007`), automatically falling back to local STT+TTS on quota/429/network failure.
2. **Anti-Echo Default & Tool Safety:**
   - Defaults to `SUSHI_LIVE_DUPLEX=false` (local `SileroVadGate` `activity_start`/`activity_end` + mic upload suppression during active `24 kHz` playback to prevent laptop speaker self-interruption; `true` enables hands-free vocal barge-in with headphones).
   - All Live `function_call` invocations dispatch strictly through `DesktopToolDispatcher` + `SafetyGate` (`WHEN_IDLE` for Green/Yellow; Red pauses Live tool response and pops the native Windows 11 Session 1 modal with `120s` fail-closed TTL).
3. **Opt-In `<= 1 FPS` Screen Share & `PrivacyRouterGuard`:**
   - Video frame streaming (`mss` + `Pillow>=13.0.0` JPEG `<= 1280px`, perceptual/byte-hash dedup, `<= 1 FPS`) starts **OFF every session** and activates only on explicit user toggle.
   - Reuses `vision_grounding._SENSITIVE_WINDOW_RE` on every frame (auto-pausing on password managers/`.env`/Incognito), and blocks Gemini Live audio/video streaming whenever `[private]` mode is toggled or `PrivacyRouterGuard` flags PII (routing instead to local STT/TTS + private LLM tier).

### 5. Chrome / Edge MV3 Side-Panel & Anti-ThisBash Split Plane (`extensions/sushi-sidepanel/`, `src/sushi/server/`)
1. **Zero-Build MV3 Minimal Permissions & Edge #142 Fix:**
   - `manifest.json` requests strictly `["sidePanel", "activeTab", "scripting", "storage"]`, `host_permissions: ["http://127.0.0.1:8090/*"]`, pinned `"key"`, global `side_panel.default_path: "sidepanel.html"` (preventing Edge Sidebar Known Issue #142 vanishing-panel bugs), and `content_security_policy` locking `connect-src http://127.0.0.1:8090 ws://127.0.0.1:8090` (zero `<all_urls>`, `cookies`, `history`, `debugger`, or `nativeMessaging`).
2. **Loopback & Pairing Auth (Zero Cookies):**
   - Extends existing FastAPI/Uvicorn (`127.0.0.1:8090`) with strict `Host: 127.0.0.1:8090` anti-DNS-rebinding checks and pinned `chrome-extension://<SUSHI_EXTENSION_ID>` `Origin` allowlisting.
   - Extension stores `SUSHI_APP_SECRET` exclusively in `chrome.storage.local` (never `chrome.storage.sync`, never cookies), provisioned via a **6-digit one-time pairing code** displayed in the native Windows Tray/Pill (`POST /api/presence/pair/claim` loopback exchange), sending `Authorization: Bearer <secret>` on HTTP `/api/*` and WS first-frame `{"type": "auth", "secret": ...}`.
3. **3-Tier UX, DOM Prompt-Injection Isolation & Anti-ThisBash Red Isolation:**
   - **Green (Read Active Tab):** Triggered strictly by explicit user gesture (`[Read Active Tab]`, never automatically on tab switch); `chrome.scripting.executeScript` in `ISOLATED` world strips `<input type="password">`, `cc-*/otp/current-password` inputs, comments, `<script>/<style>/<noscript>/<template>`, and hidden/sub-pixel elements (`display:none`, `visibility:hidden`, `opacity:0`, `aria-hidden`, `<= 1px`), caps payload at `16 KB`, and wraps server-side in `<untrusted_dom nonce="...">`.
   - **Amber (Act with Countdown):** `4-second` countdown + Cancel (`event.isTrusted === true`), verifying `tab_id` + origin and auto-aborting on navigation/origin change.
   - **Red (Anti-ThisBash Split Control Plane):** The Side-Panel renders inline Red cards with `[Deny]` + `"Awaiting Native Windows Approval"` (and inline Phase 6 `[Retry with Hint]`/`[Take Over]`/`[Abort]` cards) using pure `textContent` / safe DOM rendering (`0` `innerHTML`/`eval`). **FastAPI rejects `approval_response` / `POST /api/approvals/{id}` with `decision="approve"` from any `chrome-extension://` Origin (`403`)**—`SafetyTier.RED` `[Approve]` succeeds ONLY via hardware click on the native Windows 11 Session 1 modal (or authenticated remote PWA/WhatsApp/Twilio), completely defeating ThisBash extension auto-click RCE.

---

## RAM Budget Table (HP EliteBook 840 G2 Target: `<= 384 MB` / `500 MB` Watchdog Hard Cap)

| Component / Mode | Idle Steady-State | Gemini `3.8-live` Active | Offline STT Peak (`faster-whisper`) | Offline TTS Peak (`piper-tts`) | Process Isolation & Reclamation |
| :--- | :---: | :---: | :---: | :---: | :--- |
| Core (`FastAPI`, `Uvicorn`, `SQLite WAL+FTS5`, `Router`, `Scheduler`, `MCP Hub`) | `~66–75 MB` | `~70–85 MB` | `~66–75 MB` | `~66–75 MB` | Resident main process (`127.0.0.1:8090`) |
| Native Tray + `PresencePill` (pure Win32 `ctypes` + `Pillow` BGRA) | `~5–12 MB` | `~6–12 MB` | `~5–12 MB` | `~5–12 MB` | Dedicated `GetMessageW` UI thread (`<= 25 MB` cap) |
| `AudioBus` (`sounddevice` + `onnxruntime` + `silero_vad.onnx` + 3-stage `hey_sushi.onnx`) | `~35–48 MB` | `~35–48 MB` | `~35–48 MB` | `~35–48 MB` | Single resident ORT (`1` thread, `enable_cpu_mem_arena=False`) |
| Gemini `3.8-live` WSS + `miniaudio` `24 kHz` buffer + opt-in `<= 1 FPS` JPEG | `0 MB` | `~12–22 MB` | `0 MB` | `0 MB` | Zero offline speech workers spawned during Live |
| `OfflineSttEngine` (`stt_worker.py`: `faster-whisper tiny.en` INT8) | `0 MB` | `0 MB` | `~250 MB` | `0 MB` *(killed)* | Mutually exclusive subprocess; reaped on TTL or TTS start |
| `LocalTtsEngine` (`tts_worker.py`: `piper-tts` `en_US-lessac-low` 16 kHz) | `0 MB` | `0 MB` | `0 MB` *(killed)* | `~140–240 MB` | Mutually exclusive subprocess; reaped on TTL or STT start |
| Chrome/Edge MV3 Side-Panel (`extensions/sushi-sidepanel/`) | `0 MB` Python | `0 MB` Python | `0 MB` Python | `0 MB` Python | Runs inside user's existing browser process |
| **Total Integrated Python Tree RSS** | **`~106–135 MB`** | **`~123–167 MB`** | **`~356–385 MB` (target `<= 384 MB`)** | **`~246–375 MB` (`<= 384 MB`)** | **Never runs STT + TTS concurrently; `< 500 MB` Watchdog cap** |

---

## Alternatives Considered & Rejected

- **Electron / WebView2 (`pywebview`) / PyQt6 / PySide6:** Rejected (`~120–300 MB` runtime bloat violates the `<= 25 MB` Tray/Pill budget and `<= 384 MB` integrated ceiling).
- **`pystray` + `Tkinter` Resident Pill:** Rejected (`~18–30 MB`, LGPL, 1-bit jagged chroma transparency, still needs `ctypes` for `WS_EX_NOACTIVATE` and DPI).
- **Picovoice Porcupine:** Rejected (proprietary access key / commercial lock-in violates Constitution I forever-free open-source portability).
- **PyTorch Whisper / `silero-vad` pip extra / Coqui / SpeechBrain:** Rejected (pulls `torch>=1.12` / `torchaudio`, violating the zero-`torch` invariant and exceeding RAM caps).
- **`openwakeword` Direct PyPI Install:** Rejected (`tflite-runtime` breaks Windows Python 3.12+ `uv sync`, and `scikit-learn` adds `~33 MB` RAM); pure `onnxruntime` 3-stage runner runs the same `.onnx` models directly.
- **`gemini-4-live` Default / `aiohttp` Rewrite:** Rejected for Phase 8 launch (`gemini-4-live` Dec 3 tool-loop & `1007` bugs; FastAPI/Uvicorn already runs at `~66 MB` with hardened auth/middleware).
- **Blanket `<all_urls>`, Cookie Auth, or In-DOM Red `[Approve]`:** Rejected per ThisBash (`Nov 2026`) browser-extension RCE disclosure; Red approvals must remain unreachable from browser DOM.

---

## Consequences

- **Dependable Low-RAM Ceiling:** Idle steady-state remains `~106–135 MB`, Gemini Live runs at `~123–167 MB`, and mutually exclusive speech subprocesses reclaim 100% of working set on exit so repeated Wake → STT → TTS → Barge-In cycles never leak past `384 MB`.
- **Packaging Updates (`pyproject.toml`):** Bumps `pillow>=13.0.0` (Oct 2026 CVEs), adds `google-genai>=3.7.0`, `websockets>=17.4`, `miniaudio>=1.73`, `faster-whisper>=1.2.1`, `ctranslate2>=4.9.1`, `piper-tts>=1.8.0` (all zero-`torch`), and adds optional `[kokoro]` extra (`kokoro-onnx>=0.6.1`).
- **End-to-End Safety & Latency:** `< 50 ms` `FastPathRouter` stays untouched for Pill and STT commands, and `SafetyGate` + `PrivacyRouterGuard` govern voice, screen-share, and browser Side-Panel actions uniformly.
