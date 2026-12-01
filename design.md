# Project Sushi (`sushi`) — System Architecture & Design

## 1. Portable Deployment Modes (`SUSHI_MODE`)

Project Sushi separates **dev workbench** (`azure-eastasia` 1 GiB VM, strictly temporary Git-synced workstation) from **runtime**, which has zero dependency on Azure or expiring trials.

```mermaid
flowchart TD
    User["User (Voice / HUD / WhatsApp)"] --> Mode{"SUSHI_MODE"}
    Mode -- "local (default)" --> CF["cloudflared HTTPS Tunnel"]
    CF --> WinBody["Windows 11 Session 1: Hermes + Local Body (<=384 MB)"]
    Mode -- "hybrid (24/7 free)" --> Worker["Cloudflare Worker (workers/whatsapp-relay)"]
    Worker -- "Laptop Online" --> CF
    Worker -- "Laptop Asleep" --> FreeLLM["Free Gemini/Groq Reply + Action Queue"]
    Mode -- "split (BYO Linux)" --> LinuxHost["Always-Free Linux systemd (deploy/byo-linux)"]
    LinuxHost -- "Tailscale / Tunnel" --> WinBody
```

### Memory Budget (`local` Mode on HP EliteBook 840 G2)

| Component | Target RSS | Hard Cap | Notes |
| --- | --- | --- | --- |
| Hermes Agent Orchestrator | ~216 MiB | 260 MiB | Python 3.12 async core |
| `sushi-os-mcp` + Fast-Path + Watchdog | ~45 MiB | 70 MiB | FastMCP + regex + `psutil` |
| SQLite + FTS5 Memory | ~20 MiB | 35 MiB | Replaces ChromaDB |
| Wake Listener (`wakewordlab` Silero VAD ONNX) | ~48 MiB | 70 MiB | Audio-only; zero webcam MediaPipe |
| `cloudflared` Tunnel Client | ~35 MiB | 50 MiB | Single static binary |
| **Total System Footprint** | **~364 MiB (<= 384 MB target)** | **500 MB hard cap** | Watchdog recycles/alerts at 500 MB |

---

## 2. 4-Tier Execution Pyramid (Windows Interactive Session 1)

1. **Tier 0 — Deterministic API / MCP / CLI (`< 50 ms` fast-path):**
   - `sushi-os-mcp` (FastMCP) handles file ops, clipboard, app launch, window focus, process stats, and regex fast-path intents before touching any LLM.
   - `sushi_watchdog.py` enforces the `500 MB` hard RSS ceiling.
2. **Tier 1 — Live Browser CDP:**
   - `browser-use --cli-mcp` (pinned version) attaches to the user's visible logged-in Chrome via `chrome://inspect/#remote-debugging`. Never spawns heavy headless browsers unless requested.
3. **Tier 2 — Native Desktop UIA:**
   - Cua Driver (synthetic cursor) + Windows-MCP (UI Automation tree + amber consent countdown overlay).
4. **Tier 3 — Cloud Vision Fallback:**
   - Cloud Gemini Vision (`gemini-3.8-flash`) on cropped/scaled screenshots when UIA/CDP cannot resolve a control. Local OmniParser and local LLMs (Ollama) are banned.

---

## 3. Hands-Free Wake & Voice Input

- **Wake Pipeline:** Low-CPU double-clap DSP trigger + `wakewordlab` Silero VAD ONNX confirmation (no continuous webcam MediaPipe).
- **Primary Dictation (Account-Independent):** Focuses the Sushi pill HUD and synthesizes the local Wispr Flow desktop hotkey (`Ctrl+Win+Space` or double-tap `Ctrl+Win`), capturing transcribed text into the input buffer.
- **1-Line Config Fallbacks (`SUSHI_VOICE_BACKEND`):**
  - `groq`: Streams VAD-segmented WAV to Groq `whisper-large-v3` (8 hrs/day free).
  - `handy`: Invokes offline `cjpais/Handy` local dictation binary.

---

## 4. Verified Late-2026 Free LLM Fallback Router

```mermaid
flowchart LR
    Req["Task Request"] --> P1["Google AI Studio: gemini-3.8-flash / gemini-2.5-pro"]
    P1 -- "429 / 5xx" --> P2["Groq: openai/gpt-oss-120b / qwen/qwen3.8-27b"]
    P2 -- "429 / 5xx" --> P3["OpenRouter (:free)"]
    P3 -- "429 / 5xx" --> P4["NVIDIA NIM"]
    P4 -- "429 / 5xx" --> P5["Cloudflare Workers AI"]
    P5 -- "Exhausted" --> Fail["Fail Loud + Urgent Alert"]
```

- **Strict Startup/Runtime Banlist:** `github_models`, `llama-3.3-70b-versatile`, `gemini-2.0-flash`, `cerebras`, and `mistral_free` raise a configuration error immediately if referenced.

---

## 5. 3-Tier SQLite + Markdown Memory (Zero ChromaDB)

1. **Tier 1 (Working Context):** Bounded ring buffer of active conversation turns and current task state in RAM.
2. **Tier 2 (Episodic & Structured Store):** Single SQLite database (`WAL` mode) with `FTS5` full-text index for fast keyword/BM25 retrieval across messages, tool runs, and queued relay tasks.
3. **Tier 3 (Durable Knowledge):** Human-readable Markdown files (`lessons.md`, user preferences, approved skills) guarded by `memory.write_approval: true` and `skills.write_approval: true`.

---

## 6. Safety Gates & Generalized 4-Stage Verification Loop

### Permission Tiers
- **Green (Auto):** Read-only queries, local status, non-destructive navigation.
- **Amber (Logged + Visual Countdown):** Reversible local edits, app launch, UI clicks (short visual countdown allows instant abort).
- **Red (Hard Human Approval):** External send (WhatsApp/email/social), file/record deletion, payments, package/system installs, credential access. Blocks until explicit confirmation via HUD button or WhatsApp interactive reply.

### 4-Stage Verification Pipeline
1. **Evidence Capture:** Collect deterministic post-action proof (exit code, HTTP status, DOM text/URL, UIA state, file checksum).
2. **Deterministic Checks:** Validate schema, non-empty output, expected state delta, and safety invariants.
3. **Independent Cross-Model ACR Critic:** Secondary model family (e.g., Groq `qwen/qwen3.8-27b` or `openai/gpt-oss-120b` auditing Gemini output) verifies claims against captured evidence—never self-grading on the same model call.
4. **3-Attempt Circuit Breaker:** On 3 consecutive verification failures, halt execution immediately, record failure trace, and escalate to the user (plus CallMeBot/`ntfy` Priority 5 for critical workflows).
