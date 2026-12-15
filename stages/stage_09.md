# STAGE 9 (ADD-ON): SUSHI SKYDIVE MODE — CONTINUOUS LIVE VISION+AUDIO STREAM & MID-TASK STEERING

**Workspace:** `D:\Sushi V2`
**Skills to load via `manage_skills.ps1`:** `vertical-slice-build`, `gemini-live-api-dev`, `async-python-patterns`, `test-driven-development`, `verification-before-completion`.

## Architectural Goal (Replicating OpenAI Skydive on Windows for ₹0)
Replace slow screenshot-per-turn desktop automation with a persistent **Skydive Live Session** powered by **Gemini 3.8 Live API** (`gemini-3.8-live` over stateful WSS) that continuously sees the desktop (`<= 1 FPS` smart-diff JPEG), continuously hears the user (`16 kHz` PCM), executes desktop/Tier-0 tools via **`NON_BLOCKING` function calling** while continuing to listen, and supports instant mid-task voice/text redirection.

## Objectives

### 1. Skydive Live Session Controller (`src/sushi/voice/skydive_session.py`)
- Build `SkydiveSession` extending/reusing `src/sushi/voice/live_session.py`:
  - **Continuous Audio + Smart-Diff Screen Stream:**
    - Stream `16 kHz` little-endian 16-bit PCM audio chunks (`20–40 ms` frames) from `AudioBus`.
    - Stream `960×540` JPEG desktop frames at **max `1 FPS`** ONLY when Skydive Mode is active AND the frame differs from the previous frame (compute a fast perceptual/block hash; skip sending identical frames to save CPU and bandwidth).
    - Respect sensitive-window privacy blocklists (black out or pause frame transmission whenever a password manager or `.env` window is foregrounded).
    - **Zero retention:** Never write raw Skydive frames or audio to disk.
  - **Bypass the 2-Minute Video Session Limit Automatically:**
    - Enable Gemini Live **sliding-window context compression** and handle `GoAway` / connection-resumption events using **2-hour session resumption tokens** so a Skydive session stays alive continuously past 2 minutes without dropping context.
  - **Non-Blocking Tool Execution & Mid-Task Steering:**
    - Register Sushi's Tier-0 fast-path tools, desktop action tools (`click`, `type`, `hotkey`, `scroll`, `launch_app`), and Stage 10 overlay tools (`annotate_screen`, `show_overlay_text`, `clear_overlay`) with `NON_BLOCKING` behavior.
    - When the user speaks or types a correction mid-task (*"No, click the second one"*, *"Actually make it dark mode"*, *"Wait, stop"*):
      1. Immediately cancel any pending/queued non-started actions in the local action queue.
      2. Flush TTS playback in `< 50 ms` (barge-in).
      3. Feed the new instruction straight into the active Live session so the model redirects without restarting the task.
  - **SafetyGate Unchanged:** Red-tier destructive actions (delete files, send external messages, payments) MUST still pause and route to the isolated Win32 Quarantine HWND.

### 2. Seamless Voice <-> Text Switching in the Same Session
- Wire a toggle shortcut (`Alt+D` + UI toggle in Desktop Workbench & Pill) that switches between Voice input and Typed input **inside the exact same `SkydiveSession`**:
  - Typing a message while Skydive is active sends a client text turn directly over the open Live WebSocket (never spawning a separate chat turn).
  - Support optional `"Silent Text-Overlay Reply"` mode (replies via fast on-screen text instead of spoken audio when the user wants rapid silent iteration).

### 3. Activation & Lifecycle Integration (`src/sushi/server/app.py` + UI)
- Add a clean **`Skydive`** toggle button in the top bar of the Desktop Workbench, the expanding Ambient Pill, and a global hotkey (`Ctrl+Alt+V`) to start/stop Skydive Mode.
- Stream live Skydive state (`SKYDIVE_WATCHING`, `SKYDIVE_ACTING`, `SKYDIVE_COACHING`, `SKYDIVE_RESUMING`) to the Stage 8 Thinking pill and Ambient Pill.

## Verification Gate
1. Write pytest unit & async integration tests (mocked Gemini Live WSS) verifying:
   - Identical frames are skipped (0 redundant JPEG sends); changed frames send at `<= 1 FPS`.
   - `GoAway` / reconnect seamlessly resumes using the resumption token with zero crash.
   - Mid-task voice/text redirect cancels queued pending actions and flushes audio.
   - Sensitive-window blocklist pauses screen frame streaming.
   - Red-tier tool calls are still blocked by `SafetyGate` even inside `NON_BLOCKING` Skydive mode.
2. Run `uv run pytest`, `uv run ruff check src tests`, and `uv run mypy src`.
