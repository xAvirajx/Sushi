# Project Sushi (`Sushi`) — Session Summary & Execution Roadmap

> **Purpose:** Complete, self-contained summary of all architectural decisions, repository setup, credential configuration, and the mobile PWA strategy established in this chat. Save this in `docs/session_summary_phase0_to_1a.md` inside `D:\Sushi V2` for permanent cross-chat reference.

---

## 1. Core Architectural Decisions

| Area | Final Decision | Rationale |
| :--- | :--- | :--- |
| **Repository Strategy** | **Brand-new greenfield repo (`Sushi`)** at `D:\Sushi V2` (GitHub: `xAvirajx/Sushi`). Old repo archived read-only at `D:\sushi-v1-archive`. | Eliminates 2–3 GB of legacy bloat, broken Baileys state, ChromaDB/Ollama RAM spikes, and silent error handling while preserving clean logic to port later. |
| **Dev vs. Runtime Separation** | **Strict separation.** Azure Student VM (`azure-eastasia`, 1 GiB RAM) is used *only* as a remote phone-coding workstation synced via GitHub. | Prevents any 1-year student credit expiration from breaking Sushi, avoids OOMing the 1 GiB VM, and keeps `Sushi` 100% open-source and portable (`₹0` forever). |
| **Deployment Modes (`SUSHI_MODE`)** | `local` **(Default)** · `hybrid` *(optional Cloudflare Worker 24/7 relay)* · `split` *(optional BYO Linux/Pi/Termux)* | Runs within the `<= 384 MB` live RAM target (`500 MB` hard watchdog cap) on an HP EliteBook 840 G2 (~800 MB free RAM) in **Windows Interactive Session 1**—no Docker Desktop or mandatory VPS. |
| **Primary Mobile Channel** | **Installable Sushi PWA Phone App** (served by Sushi's FastAPI backend on port `8090`, secured by `SUSHI_APP_SECRET`, exposed via free Tailscale Serve or `cloudflared`). | Replaces Meta WhatsApp Business Cloud API to avoid Meta Business Suite token friction, webhook chaos, and 24-hour proactive messaging limits. Installs onto Android/iOS Home Screen as a standalone `🍣 Sushi` app. |
| **Voice Input & Wake** | **Mobile PWA Mic** → Groq `whisper-large-v3` (free). **Desktop Wake** → Double-clap DSP + `wakewordlab` Silero VAD → local **Wispr Flow** hotkey (`Ctrl+Win+Space` on your second account), with 1-line fallback to Groq Whisper. | Completely account-independent on desktop and zero-cost on mobile. |
| **Late-2026 Free LLM Router** | **Primary:** Google AI Studio (`gemini-3.8-flash`, `gemini-2.5-pro`)<br>**Fast/Critic/STT:** Groq (`openai/gpt-oss-120b`, `qwen/qwen3.8-27b`, `whisper-large-v3`)<br>**Fallbacks:** OpenRouter `:free` → NVIDIA NIM | Hard-blocks retired/deprecated models (GitHub Models, Groq `llama-3.3-70b-versatile`, Gemini `2.0-flash`, Cerebras free, Mistral free). |
| **Cross-Chat Context Engine** | **7-File Persistent Environment + Graphify** (`docs/codebase-map/`) + GSD Core + Spec Kit + Matt Pocock skills. | Ensures every fresh chat on laptop or phone boots with complete context and minimal token burn. |

---

## 2. Completed vs. Current State

- [x] **Phase 0 (Repo & Persistent Environment):** Executed in `D:\Sushi V2` and synced to `github.com/xAvirajx/Sushi`. Created `AGENTS.md`, `.specify/memory/constitution.md`, `spec.md`, `design.md`, `GLOSSARY.md`, ADRs, `implementationprogress.md`, `lessons.md`, `uv` scaffold, and Graphify helper.
- [ ] **Current Step (Manual `.env` Setup):** Fill 4 keys in `D:\Sushi V2\.env` (instructions below).
- [ ] **Next Step (Phase 1A Build):** Run the updated Phase 1A Antigravity prompt to build the LLM fallback router, SQLite WAL+FTS5 memory, Installable Sushi PWA mobile app, `ntfy` alerts, and `start_tunnel.py` QR launcher.

---

## 3. `.env` Setup Checklist (`D:\Sushi V2\.env`)

Create `.env` from `.env.example` (gitignored—never paste secrets into AI chats) and fill these active lines:

```env
SUSHI_MODE=local
GEMINI_API_KEY=AIzaSy...       # Free from aistudio.google.com
GROQ_API_KEY=gsk_...           # Free from console.groq.com
SUSHI_APP_SECRET=your_pin_here # Any secret password/PIN you invent for the phone app
NTFY_TOPIC=sushi_alert_k9x72   # Optional: random channel name subscribed in the free ntfy mobile app
```

*(Any `WHATSAPP_CLOUD_*` variables can be left blank or removed during Phase 1A.)*

---

## 4. Next Steps Execution Sequence

### Step 1: Build Phase 1A in a Fresh Antigravity Chat
Open a **new chat** in Antigravity (`D:\Sushi V2` on Windows, or `azure-eastasia` on phone) and paste the **Phase 1A PWA Prompt** to generate:
1. `docs/adr/004-sushi-pwa-mobile-app.md` (superseding WhatsApp Cloud API as primary channel) + updated project docs.
2. `src/sushi/core/router.py` (Gemini 3.8 Flash / 2.5 Pro → Groq OSS-120B / Qwen 3.8 → OpenRouter/NIM fallback + banned-model tests).
3. `src/sushi/core/memory.py` (lightweight SQLite WAL + FTS5 store + `SOUL.md` & TELOS `USER.md.template`).
4. `src/sushi/server/` (FastAPI + WebSocket streaming backend + zero-build dark-mode mobile PWA with voice mic & Red-tier `[Approve]`/`[Deny]` cards).
5. `src/sushi/channels/urgent_alerts.py` (`ntfy` Priority 5 DND-override alerts).
6. `scripts/start_tunnel.py` (Tailscale Serve / `cloudflared` HTTPS tunnel + terminal QR code) & `scripts/verify_phase1a.py`.

### Step 2: Launch & Install Sushi on Your Phone
```powershell
# Terminal 1: Start Sushi server on port 8090
uv run sushi start

# Terminal 2: Start free HTTPS tunnel + print phone QR code
uv run python scripts/start_tunnel.py
```
1. Scan the QR code (or open the `https://` URL) in **Chrome (Android)** or **Safari (iOS)**.
2. Log in once with your `SUSHI_APP_SECRET`.
3. Tap **Add to Home screen → Install** to pin **`🍣 Sushi`** as a full-screen mobile app.

### Step 3: Upcoming Phases (After Phase 1A Verification)
- **Phase 1B (Optional 24/7 Relay):** Lightweight Cloudflare Worker (`100k req/day` free forever) + Tailscale permanent HTTPS URL.
- **Phase 2 (Local Windows Body):** Port clean OS primitives, `<50 ms` regex fast-path, and `500 MB`-capped watchdog from `D:\sushi-v1-archive`; wire **Cua Driver + Windows-MCP + Browser Harness** and **Double-Clap + Wispr Flow hotkey** in Windows Session 1.
- **Phase 3–4 (Verification & Soak):** Generalized 4-Stage Cross-Model Verification Loop, Antigravity SDK bridge, security audit, and 72-hour RAM/stability soak test.

---

## 5. Standard Cross-Chat Handoff Snippets

**Start of Any New Chat:**
```text
Start of new session for `Sushi`.
Read `AGENTS.md`, `.specify/memory/constitution.md`, `implementationprogress.md`, and `lessons.md` (and consult `docs/codebase-map/` via Graphify) first before doing anything else.
Summarize where we left off in 3 bullet points, confirm the exact next task on the checklist, and ask if I'm ready to execute it using TDD and atomic commits.
```

**End of Any Chat:**
```text
Before we end this chat:
1. Update `implementationprogress.md` with completed items, modified files, test status, and the exact next step.
2. Append any bugs, quirks, or architectural discoveries to `lessons.md` (and `docs/adr/` if a decision changed).
3. Refresh Graphify (`scripts/update_graph.py`), verify `git status` has zero secrets, commit cleanly, and push to `origin main`.
```