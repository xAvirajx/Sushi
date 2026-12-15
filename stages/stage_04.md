# STAGE 4: DUAL VOICE MODES, WAKE/CLAP CALIBRATION & FAST 9-SECOND CLONED STREAMING TTS

**Workspace:** `D:\Sushi V2`
**Skills to load via `manage_skills.ps1`:** `vertical-slice-build`, `gemini-live-api-dev`, `gemini-api-dev`, `async-python-patterns`, `systematic-debugging`, `verification-before-completion`.
**User Voice Clip Input:**
- Clip Path: `C:\Users\hp\Downloads\`
- Clip Language / Primary Speech Language: `[Both English and Hinglish ]`

## SPEED-OPTIMIZATION DIRECTIVE (LOW-LATENCY VOICE & STREAMING TTS)
- Never wait for an entire LLM paragraph before speaking. Implement **sentence-boundary streaming TTS** so Sentence 1 begins playing audio while Sentence 2 is still generating.
- Keep `AGENTS.md`'s **zero-`torch` / zero-`torchaudio`** rule strictly enforced (`pocket-tts` is banned).
- Enforce idle TTL unloading (`60–120s`) on local TTS/STT workers so idle server RSS always returns under `<= 180 MiB` (hard cap `<= 384 MiB`).

## Objectives

### 1. Fix Double-Clap & "Hey Sushi" Wake-Up Configuration
- Synchronize calibrated laptop defaults from `.claude/rules/windows-body.md` (`CLAP_PEAK_MIN = 0.08`, `CLAP_RMS_RATIO = 5.0`) across `src/sushi/voice/clap_vad.py:52-53`, `src/sushi/core/config.py:212-213`, and `.env.example:78-79`.
- Verify `data/models/silero_vad.onnx` (configured in `cut-at-pauses` mode so whispered speech isn't hard-dropped) and `data/models/hey_sushi.onnx` load cleanly at startup (`shared_vad_gate` non-None, `WakeWordEngine.is_model_loaded == True` when model exists; graceful fallback + clear diagnostic badge in UI if `hey_sushi.onnx` still needs training/download).
- Add a clear in-UI **Voice Setup & Wake Status** indicator showing live Mic device, Double-Clap Armed (`ON/OFF`), Wake Word (`LOADED/MISSING`), and one-click `Mic Test`.

### 2. Cleanly Separate the Two Required Voice Modes (`@infinaai` Split Pattern)
Refactor the voice controller & UI (Desktop, Pill, and `/m` Mobile) into two **mutually exclusive, unmistakably labeled modes**:
1. **Mode A — Toggle / On-Demand Voice Chat (`ONE_SHOT`):**
   - Triggered by clicking the Mic toggle button, Double-Clap, `"Hey Sushi"`, or global hotkey.
   - Opens mic (`LISTENING`), captures utterance with adaptive Hinglish endpointing hold (`550–700 ms` on open speech, `250 ms` fast-exit on short commands like `"stop"`/`"pause"`), sends to FastPath/LLM, **speaks the reply via TTS**, and **automatically closes the mic (`IDLE`)** when finished.
2. **Mode B — Live Companion / Jarvis Mode (`LIVE_DUPLEX`):**
   - Triggered by the explicit `"Live Jarvis"` toggle button (or saying `"enter live mode"`).
   - Starts a persistent bidirectional session (Gemini Live API WebSocket over `/ws/live-voice` when online, with automatic local VAD -> Groq Whisper -> streaming LLM -> streaming TTS duplex fallback if Live API quota/key is unavailable).
   - Continuously listens and responds conversationally with `< 100 ms` local barge-in (speaking or double-clapping immediately flushes playback audio) until the user clicks Stop or says `"exit live mode"`.
- Display distinct Pill & UI mode badges: `[ONE-SHOT]` vs `[LIVE JARVIS]` + `[TTS ON / MUTED]`.

### 3. Enable Voice Replies for ALL Turns + 9-Second Custom Voice Cloning
- **Fix Silent Text/Voice Replies (`src/sushi/server/app.py`):**
  - Instantiate and wire Sushi's TTS engine into `_stream_chat_turn` (and Tier-0 fast-path responses) whenever `presence_flags["tts_muted"]` is `False` (default `False` for voice-initiated turns, toggleable `"Speak Text Replies"` for typed turns—default ON per user request).
  - Split streamed LLM tokens into clean sentences (stripping markdown/code blocks/URLs before speaking) and queue them asynchronously to the TTS playback worker without blocking WebSocket text streaming.
  - Ensure clicking `STOP` or triggering barge-in flushes the TTS playback queue in `< 50 ms`.
- **9-Second Custom Voice Cloning Pipeline (`src/sushi/voice/tts_engine.py` + `scripts/setup_cloned_voice.py`):**
  - Build a clean TTS backend selector (`SUSHI_TTS_BACKEND = phonon | piper | cloud_clone`):
    1. **Primary On-Device Local Clone (`phonon` via `gradium-ai/xn-ptts` / `ptts`):**
       - Verify installation of `ptts` (`xn-ptts` Rust engine, zero PyTorch, ~64.5 MB `q8` GGUF).
       - Create `scripts/setup_cloned_voice.py` that validates the user's 9-second clip (converts to clean 24 kHz / 16 kHz mono WAV via ffmpeg/soundfile if needed, trims silence, checks clipping), guides/runs the one-time voice-conditioning embedding creation for Phonon, saves the voice asset into `data/models/sushi_custom_voice.*`, and benchmarks **Time-To-First-Audio (TTFA)** and **peak RSS** on this Broadwell-U CPU.
    2. **Zero-RAM Cloud Clone Option (`cloud_clone` — recommended automatically if Hinglish cloned speech is needed OR if local Phonon exceeds RAM/RTF budget):**
       - Support pluggable streaming HTTP voice-clone adapter (Fish Audio / Cartesia / ElevenLabs via `.env` API key + `SUSHI_VOICE_ID`) streaming PCM/MP3 directly to audio output with **0 MB local RAM**.
    3. **Instant Offline Fallback (`piper`):**
       - Keep local `en_US-lessac-low.onnx` Piper TTS wired as zero-fail fallback so Sushi ALWAYS speaks even offline or when cloud/clone assets are absent.

### 4. Voice Style Profile & Long-Ramble Structuring
- Add **`style_profile.md`** support: load an optional user-editable voice/style document (tone, banned words/phrases, punctuation rules) into drafting and TTS responses at `0 MB` extra RSS.
- Add **`ramble_to_brief`** post-processing for long `ONE_SHOT` voice recordings: structure multi-minute voice rambles into a concise action brief / TODO list.

## Verification Gate
1. Write pytest tests for: `ONE_SHOT` auto-close FSM vs `LIVE_DUPLEX` continuous FSM, sentence-chunked TTS streaming + markdown stripping, barge-in queue flush, `tts_muted` flag enforcement, clap default threshold alignment (`0.08` / `5.0`), `style_profile.md` loading, and `ramble_to_brief` formatting.
2. Benchmark TTS TTFA and peak process RSS on this machine and report real measured numbers.
3. Run `uv run pytest`, `uv run ruff check src tests`, and `uv run mypy src`.
