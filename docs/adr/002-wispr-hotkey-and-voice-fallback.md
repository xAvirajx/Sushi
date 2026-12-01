# ADR 002: Hands-Free Wake & Account-Independent Wispr Flow Hotkey with Groq/Handy Fallback

- **Status:** Accepted
- **Date:** 2026-12-01
- **Context:** Continuous webcam-based wake (MediaPipe) consumes excessive CPU/RAM on low-spec Windows 11 laptops (e.g., HP EliteBook 840 G2 with ~800 MB free RAM). Additionally, cloud-coupled Wispr APIs require account tokens and lock in a single provider.
- **Decision:**
  1. **Audio-Only Wake:** Combine lightweight double-clap DSP detection with `wakewordlab` Silero VAD ONNX (~48 MiB RAM, zero webcam MediaPipe).
  2. **Primary Dictation via Desktop Hotkey:** Upon wake, Sushi focuses its floating pill HUD in Interactive Session 1 and fires the local **Wispr Flow** desktop hotkey (`Ctrl+Win+Space` or double-tap `Ctrl+Win`). Because this operates purely via OS hotkey synthesis and focused input capture, it is completely account-independent.
  3. **1-Line Config Fallbacks (`SUSHI_VOICE_BACKEND`):**
     - `groq`: Sends VAD-trimmed speech directly to Groq `whisper-large-v3` (8 hrs/day free).
     - `handy`: Invokes offline `cjpais/Handy` for zero-network dictation.
- **Consequences:**
  - Keeps idle wake footprint well inside the `<= 384 MB` total budget.
  - Zero vendor/account lock-in for voice input; switching backends requires changing one `.env` variable.
  - Requires Windows Interactive Session 1 (enforced via Task Scheduler *"Run only when user is logged on"*).
