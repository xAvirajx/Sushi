---
paths:
  - "src/sushi/body/**"
  - "src/sushi/voice/**"
  - "scripts/install_session1_task.ps1"
  - "scripts/download_silero_vad.py"
---

# Windows Interactive Session 1 Body & Voice Rules

- **Session 1 Only:** Run all desktop UIA, CDP, audio wake, and hotkey automation inside **Windows Interactive Session 1** via Task Scheduler (*"Run only when user is logged on"*). Never run as a Session 0 Windows Service.
- **4-Tier Execution Pyramid:**
  - **Tier 0 (`os_primitives.py`, `fast_path.py`, `watchdog.py`):** `< 50 ms` regex fast-path bypasses LLM & verification; `WatchdogSupervisor` runs as a `< 25 MiB` outer process (`384 MB` soft reap, `500 MB` x2 hard kill + `ntfy` P5). Keep `sushi/body/__init__.py` lazy via PEP 562 `__getattr__`.
  - **Tier 1 (`browser_harness.py`):** Attach-only Chrome/Edge CDP (`BROWSER_CDP_URL=http://127.0.0.1:9222`). Never silently spawn Chromium without explicit opt-in and RSS headroom check.
  - **Tier 2 (`cua_mcp.py`):** Unified Cua Driver + Windows-MCP via `SafetyGate`. Host AnyIO `stdio_client` inside a single dedicated owner `asyncio.Task`.
  - **Tier 3:** Cloud Gemini Vision (`gemini-3.8-flash`) only. Local OmniParser, Ollama, and ChromaDB are banned.
- **Voice & Wake (`src/sushi/voice/`):** Audio-only (`sounddevice` double-clap DSP + standalone `silero_vad.onnx` via `onnxruntime` with `intra_op_num_threads=1`, `inter_op_num_threads=1`; zero `torch`, zero continuous webcam MediaPipe). Real laptop mic calibration: `CLAP_PEAK_MIN=0.08`, `CLAP_RMS_RATIO=5.0`, `CLAP_MAX_DURATION_MS=140.0`, automatic `44100/48000 -> 16000 Hz` resampling.
- **Wispr & Win64 ABI:** `SendInput` `_INPUT` union MUST include `MOUSEINPUT` + `HARDWAREINPUT` (`40` bytes on Win64) with `KEYEVENTF_EXTENDEDKEY` on `VK_LWIN`/`VK_RWIN`. Resolve executables via sanitized `PATH` (never CWD hijack) and release COM pointers before `CoUninitialize()`.
