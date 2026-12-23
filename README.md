<div align="center">

# 🍣 Project Sushi

### *Control your Windows PC by voice or chat — open-source, local-first, 100% free with your own API keys.*

[![Windows 11](https://img.shields.io/badge/Windows-11%20(Session%201)-0078D4?style=for-the-badge&logo=windows11&logoColor=white)](#-quick-start)
[![License: MIT](https://img.shields.io/badge/Open%20Source-MIT-2DD4BF?style=for-the-badge)](LICENSE)
[![100% Free BYOK](https://img.shields.io/badge/Cost-100%25%20Free%20BYOK-10B981?style=for-the-badge)](#-byok-setup--token-optimization)
[![Local-First Privacy](https://img.shields.io/badge/Privacy-Local--First%20%7C%20Zero%20Telemetry-0F172A?style=for-the-badge)](#-safety--privacy-architecture)

<br />

**[Download Windows Installer (`SushiSetup.exe`)](#-option-a--1-click-windows-installer)** · **[Run From Source](#-option-b--run-from-source)** · **[BYOK Free Keys](#-byok-setup--token-optimization)** · **[Phone Access](#-phone-access-via-tailscale-4-steps)** · **[Contributing](CONTRIBUTING.md)**

</div>

---

## Visual Showcase

> **Privacy note:** Public screenshots contain synthetic UI states only — never personal chats, contacts, or phone numbers.

<table>
  <tr>
    <td align="center" width="50%">
      <strong>Floating Orb (Idle &amp; Active)</strong><br /><br />
      <img src="docs/assets/floating-orb-idle.png" alt="Sushi Floating Orb Idle" width="220" /><br /><br />
      <img src="docs/assets/floating-orb-active.png" alt="Sushi Floating Orb Active" width="320" /><br />
      <sub>Pure Win32 + Rust always-on-top capsule with live status, Mic, Open &amp; Stop.</sub>
    </td>
    <td align="center" width="50%">
      <strong>Active Control Cursor</strong><br /><br />
      <em><code>docs/assets/active-control-cursor.png</code> — sanitized screenshot placeholder</em><br /><br />
      <sub>Live glowing pointer, target highlight box, ripple animation, and instant mouse/Esc takeover.</sub>
    </td>
  </tr>
  <tr>
    <td align="center" width="50%">
      <strong>Plain-English Confirmation Card</strong><br /><br />
      <em><code>docs/assets/confirmation-card.png</code> — sanitized screenshot placeholder</em><br /><br />
      <sub>Clear <em>"Send WhatsApp message?"</em> / <em>"Delete file?"</em> card with expandable technical details.</sub>
    </td>
    <td align="center" width="50%">
      <strong>BYOK Setup Modal</strong><br /><br />
      <em><code>docs/assets/byok-setup-modal.png</code> — sanitized screenshot placeholder</em><br /><br />
      <sub>Paste a free Google AI Studio key on first launch — saved straight to Windows Credential Manager.</sub>
    </td>
  </tr>
  <tr>
    <td align="center" width="50%">
      <strong>Desktop Workbench (<code>/</code>)</strong><br /><br />
      <img src="docs/assets/desktop-workbench.png" alt="Sushi Desktop Workbench" width="420" /><br />
      <sub>Zero-build Liquid Glass PWA with <code>STRICT_LOCAL_CSP</code> and low-power toggle.</sub>
    </td>
    <td align="center" width="50%">
      <strong>Mobile Phone Access (<code>/m</code>)</strong><br /><br />
      <img src="docs/assets/mobile-companion.png" alt="Sushi Mobile Companion" width="210" /><br />
      <sub>Control your PC and approve actions from your phone over private Tailscale HTTPS.</sub>
    </td>
  </tr>
</table>

---

## What Sushi Can Do (Real Examples)

- **📺 YouTube Short → Summary → WhatsApp Desktop**
  > *"Find a quick YouTube Short on Rust ownership, read the real transcript, close the temporary tab, and send a 3-bullet summary to Alex on WhatsApp."*
  Searches real videos/Shorts, extracts real captions (timedtext XML → `yt-dlp`+`ffmpeg` → Groq/Whisper fallback), closes any temporary browser tab it opened, and shows a plain-English confirmation card before pressing Send.

- **🎙️ Hands-Free Live Voice Control**
  Talk naturally using **Gemini Live** duplex audio — or stay completely offline with **Silero VAD + Faster-Whisper STT + Piper TTS**. Trigger from the floating orb, global hotkey (`Ctrl+Alt+S`), or double-clap wake.

- **🛠️ Multi-Step Developer Workflows**
  > *"Research FastAPI SSE best practices, hand the task to Antigravity to patch the repo, open the PR on GitHub, and check the Render deploy."*
  Resumable Cross-App Orchestra (`RESEARCH → AWAITING_GRILL → SCAFFOLD → BUILD → VISUAL_QA`), Antigravity CLI bridge, GitHub checks, and Render API connector — zero bloated Electron runtime.

- **📱 Phone Companion via Private Tailscale Link**
  Message your home PC from your phone, switch between **Quiet** and **Active Control**, trigger **Stop** immediately, and approve or reject sensitive actions while away from your desk.

---

## Quick Start

### Option A — 1-Click Windows Installer (`SushiSetup.exe`)

*Best for everyday Windows 11 users — zero terminal, zero Python, zero admin rights required.*

1. Download **`SushiSetup.exe`** (or the full **`Sushi-2.0.0-win64-portable.zip`** archive) from [**GitHub Releases**](https://github.com/xAvirajx/Sushi/releases/latest) and verify its digest against `SHA256SUMS.txt`.
   > *Heads up: release binaries are **unsigned** per-user builds (`%LOCALAPPDATA%\Programs\Sushi`, no WebView2, no admin prompt). If Windows SmartScreen appears, click **More info → Run anyway** after checking `SHA256SUMS.txt`.*
2. Run **`SushiSetup.exe`** (if using the portable `.zip`, extract the full archive first, then run `SushiSetup.exe`).
   - Creates a **Start Menu** shortcut + optional **Desktop** shortcut.
   - Offers an optional **"Start Sushi with Windows"** checkbox (unchecked by default).
   - Registers a clean uninstaller in **Add or Remove Programs**.
   - Bundles the native Rust launcher, isolated Python runtime, `sushi_native` (`_native.pyd`), `config/SOUL.md`, `config/USER.md.template`, and offline ONNX voice models (`silero_vad.onnx`, `en_US-lessac-low.onnx`).
3. On first launch, Sushi automatically starts in the system tray, spawns the top-center **floating orb**, and opens the **BYOK Setup Modal**.
4. Paste a free **Google AI Studio (Gemini)** API key, click **Test & Save**, and start talking.

> **Optional media tools:** For YouTube audio transcription when captions are missing, install `ffmpeg` (`winget install Gyan.FFmpeg`) and `yt-dlp` (`winget install yt-dlp.yt-dlp`). Without them, Sushi falls back cleanly to direct transcript extraction.

---

### Option B — Run From Source

*Best for friends, tinkerers, and contributors.*

```powershell
# 1. Clone the repository
git clone https://github.com/xAvirajx/Sushi.git
cd Sushi

# 2. Install Python dependencies with uv (no heavy torch/Electron bloat)
uv sync

# 3. Start Sushi (launches local server on 127.0.0.1:8090 + floating orb)
uv run sushi start
```

Optional extras (omitted by default for lean RAM):

```powershell
uv sync --extra dev        # pytest, ruff, mypy, maturin
uv sync --extra gestures   # optional webcam gestures (opencv-python-headless)
uv sync --extra agy-sdk    # optional Antigravity Python SDK
```

Useful CLI commands:

```powershell
uv run sushi doctor     # 10-check Windows preflight diagnostics
uv run sushi status     # Validate config & RAM ceilings (1024 MiB soft / 1536 MiB hard)
uv run sushi mic-test   # Calibrate microphone & double-clap wake
uv run sushi watchdog   # Supervise Sushi with outer memory watchdog
```

---

## BYOK Setup & Token Optimization

Sushi ships with **₹0 / \$0 mandatory cloud cost**. Bring your own free API key — paste it right inside the **BYOK Setup Modal** (stored locally in **Windows Credential Manager**, never committed to disk) and Sushi automatically falls back if one provider hits a rate limit.

| Role | Provider | Free Key Portal | Default Model |
| --- | --- | --- | --- |
| **Primary (Recommended)** | Google Gemini | [Google AI Studio](https://aistudio.google.com/apikey) | `gemini-3.8-flash` |
| **Fast Fallback / Critic** | Groq | [Groq Console](https://console.groq.com/keys) | `openai/gpt-oss-120b` / `qwen/qwen3.8-27b` |
| **Overflow Fallback** | OpenRouter (`:free`) | [OpenRouter Keys](https://openrouter.ai/keys) | `openrouter/free` |
| **Backup Fallback** | NVIDIA NIM | [NVIDIA Build](https://build.nvidia.com/) | `qwen/qwen2.5-72b-instruct` |

You can also connect local endpoints (**Ollama**, **LM Studio**, or any custom OpenAI-compatible server). Local/private mode **never** silently falls back to cloud APIs.

### Tips to Keep Token Usage Tiny

1. **Use fast-path commands:** Simple actions like opening apps, volume, media controls, and theme switches bypass the LLM entirely (`< 50 ms`, `0` tokens).
2. **Add 1–2 backup free keys:** Pairing Gemini with Groq + OpenRouter keeps you running smoothly when free-tier RPM/RPD limits kick in.
3. **Prefer transcripts over raw video/audio:** YouTube caption extraction keeps context compact instead of sending long transcripts.
4. **Stay on `Balanced` or `Fast`:** Reserve heavier reasoning models only for complex multi-step coding tasks.
5. **Keep chats focused:** Start a fresh session for unrelated tasks so old tool outputs don't bloat every turn.

---

## Phone Access via Tailscale (4 Steps)

Access your Sushi desktop safely from your phone **without opening router ports or exposing Sushi to the public internet**.

1. **Install Tailscale** on both your Windows PC and your phone ([tailscale.com/download](https://tailscale.com/download)), and sign in with the same account.
2. **Start Sushi** on your PC (`SushiSetup.exe` or `uv run sushi start`). Sushi listens strictly on loopback `127.0.0.1:8090`.
3. **Publish privately over your tailnet:**
   ```powershell
   tailscale serve --bg 8090
   ```
   *(Or run `uv run python scripts/start_tunnel.py`.)*
4. **Open your private HTTPS URL on your phone** (e.g. `https://<your-pc>.<tailnet>.ts.net/m`), tap **Add to Home Screen**, and enjoy full chat, voice, mode switching, and one-tap approval cards.

---

## Safety & Privacy Architecture

Sushi is built so you always stay in control — explained in plain English:

- **Quiet vs. Active Control**
  - **Quiet (`Background`)**: Works behind the scenes using safe APIs and UI automation without hijacking your mouse or keyboard.
  - **Guide Me (`Guide`)**: Highlights buttons on screen so *you* click them.
  - **Preview Only (`Dry-Run`)**: Shows the planned steps without making changes.
  - **Active Control (`Drive`)**: Moves the visible Sushi cursor on screen — only when you ask for it.
- **Instant Mouse / `Esc` Takeover**
  Move your physical mouse or press `Esc` at any time and a low-level Windows input guard immediately hands control straight back to you. Hit **Stop** on the floating orb, desktop UI, or phone to halt everything.
- **Plain-English Confirmation Popups Before Sending or Deleting**
  Sending WhatsApp messages, deleting files, editing memory/skills, or running risky external actions **always** fail closed behind a 120-second confirmation card showing *exactly* who receives the message or what gets changed. Technical JSON details stay tucked behind a toggle unless you turn on Developer Mode (OFF by default).
- **Zero Telemetry & Local Credential Storage**
  No analytics SDKs, no phone-home servers, no hidden cloud relays. API keys live in **Windows Credential Manager**, runtime memory lives locally in `data/sushi.db` (SQLite WAL + FTS5), secrets are redacted from logs, and password managers are excluded from screen capture by default.
- **Hard Execution Guardrails**
  Strictly `shell=False`, canonical Windows path jailing, `STRICT_LOCAL_CSP` across the local web UI (zero inline scripts, zero CDNs, zero `innerHTML`/`eval`), and a hard RAM watchdog (`1024 MiB` soft target / `1536 MiB` ceiling).

---

## Roadmap & Contributing

### What's Next
- [ ] Code-signed Windows installer once open-source signing is approved
- [ ] Bundled one-click optional `ffmpeg` / `yt-dlp` downloader inside first-run setup
- [ ] Expanded multi-app recipes and community skills pack
- [ ] Public sanitized demo GIFs & walkthrough videos in `docs/assets/`

### Contributing
We welcome PRs from friends and open-source contributors! Check out **[CONTRIBUTING.md](CONTRIBUTING.md)** for:
- Branching & PR workflow
- Setting up `uv sync --extra dev`
- Running tests, `ruff`, and `mypy`
- Rebuilding `rust/sushi_native` (`maturin develop`) and `rust/sushi_launcher` (`cargo build --release`)
- Security & secret-hygiene checklist

---

## Packaging Release Artifacts Locally

```powershell
# Build unsigned launcher, SushiSetup.exe, portable zip, and SHA256SUMS.txt
.\packaging\windows\build-exe.ps1

# Optional: also bundle local ffmpeg.exe (and standalone yt-dlp.exe) into stage\bin\
.\packaging\windows\build-exe.ps1 -BundleMediaTools

# Dry-run build plan (no compilation or writes)
.\packaging\windows\build-exe.ps1 -DryRun
```

> **License:** Released under the [MIT License](LICENSE).  
> **Docs:** [AGENTS.md](AGENTS.md) · [CHANGELOG.md](CHANGELOG.md) · [CONTRIBUTING.md](CONTRIBUTING.md) · [design.md](design.md) · [spec.md](spec.md)
