# Changelog

All notable changes to **Project Sushi (`sushi`)** are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [2.0.0] - 2026-12-22

Finalized **Project Sushi v2.0.0** release featuring the Windows-native Rust substrate and launcher, UIA + Set-of-Marks 4-mode execution, Two-Brain streaming router, Liquid Glass desktop/mobile UI, full OWASP `AST01–AST10` AgentShield parity, and complete audit clearance (`AUD-01`–`AUD-12`).

### Added & Changed
- **Windows-Native Architecture (`sushi_native` + `sushi_launcher`):**
  - Pure Win32 + Rust launcher (`rust/sushi_launcher/`, zero WebView2, `shell=False`, Job Object lifecycle, single-instance mutex, staged SHA-256 update manifest verification).
  - Native Rust substrate (`rust/sushi_native/`): UIA tree extraction & background actions, Set-of-Marks compositor, click-through Guide HUD, hardened 6px `input_guard` (`WH_MOUSE_LL` + `WH_KEYBOARD_LL`), `WDA_EXCLUDEFROMCAPTURE` display affinity, and full Win32 Pill UIA accessibility provider (`pill_uia.rs`).
  - Measured `~175 MiB` idle working-set RAM (`<= 1024 MiB` soft target / `1536 MiB` hard cap from `SushiConfig`).
- **UIA + Set-of-Marks + 4-Mode Execution & Two-Brain Streaming:**
  - 4-mode executor (`Background`, `Guide`, `Dry-Run`, `Drive`) with editable plans, undo journal, focus guard, and `BackgroundUnsupported` elevation offers.
  - Multi-provider Two-Brain router with `LineParser` streaming, local/private LLM hard lock (`CloudFallbackBlockedError`), and speculative voice dictation.
  - Phases 1–7 & Wave 4: local onboarding, Day Journal, local file index, Task Inbox, playbooks/watch recorder, NL scheduling, speaker profile verification, mobile `/m` remote, and Inno Setup packaging (`packaging/windows/`).
- **Security, Privacy & Diagnostics Hardening:**
  - `SafetyGate` v2 fail-closed unnamed/unscoped coordinate click gating (`UNKNOWN_TARGET`, `AUD-01`) with scoped session+process opt-out.
  - Hardened `path_jail` & dangerous-command floor protecting `D:\sushi-v1-archive` (`AUD-02`), immutable password-manager floor (`AppTrustManager`), Private Mode masking, and `STRICT_LOCAL_CSP` (zero inline scripts/styles, zero `innerHTML`/`eval`/`.style.*`, zero external CDNs).
  - `sushi mcp` loopback desktop control server, `sushi doctor` 10-check diagnostics, `sushi replay`, `AudioBus` silent-capture log dedup (`AUD-09`), and unified `/api/health` RAM config reporting (`AUD-12`).
- **UI & Accessibility Polish (`AUD-03`–`AUD-08`, `AUD-11`):**
  - Skydive Liquid Glass redesign across `/`, `/m`, and native Pill/HUD with `reduce-transparency` low-power toggle, GPU blur scoping on hidden drawers, drawer-open layout clearance, cold-start auth guard on `/api/settings/language`, and password inputs inside `<form>`.
  - Full `AST01–AST10` parity: `CLAUDE.md` synced to `AGENTS.md`, mirrored `.agents/skills/` harness skills restored in pure LF and re-pinned in `skills-lock.json`.
  - Release alignment: `pyproject.toml`, `rust/sushi_native/Cargo.toml`, `rust/sushi_launcher/Cargo.toml`, `SushiSetup.iss`, `app.py`, and AgentShield release gates aligned to `2.0.0`.

## [1.0.0] - 2026-12-09

First production-ready release of **Project Sushi** — a forever-free (`₹0` local default), open-source portable personal AI agent with a Windows 11 Interactive Session 1 local body, 24/7 hybrid Cloudflare relay, and strict `<= 384 MB` live RSS budget.

### Highlights Across Phases 0–9

- **Core & Memory (Phase 0–1A):**
  - Typed `SushiConfig` (`src/sushi/core/config.py`) and `sushi` CLI (`src/sushi/__init__.py`).
  - Late-2026 Free LLM Router (`src/sushi/core/router.py`) with `fast` / `reasoning` / `critic` profiles, `60s` 429 cooldown, and banned-model guards.
  - 3-tier SQLite WAL + FTS5 + Markdown memory (`src/sushi/core/memory.py`) with progressive recall (`search` -> `timeline` -> `get_observations`), `MEMORY.md` / `USER.md` character caps, and `memory.write_approval=true`.
  - Installable dark-mode Sushi PWA (`src/sushi/server/`) with cookie auth, IP rate limiting, Red-tier Action Cards, and `ntfy` Priority 5 urgent alerts.
- **24/7 Hybrid Relay (Phase 1B):**
  - Cloudflare Worker + D1 free queue (`relay/`) with `OriginAuthMiddleware`, `WakeDrainWorker`, and Tailscale Funnel support (`SUSHI_MODE=hybrid`).
- **Windows 11 Local Body & 4-Tier GUI Pyramid (Phase 2 & Phase 6):**
  - `shell=False` OS primitives (`src/sushi/body/os_primitives.py`), `< 50 ms` regex `FastPathRouter`, `500 MB` `WatchdogSupervisor`, `CuaMcpBridge`, `BrowserHarness` (CDP), `WindowsMcpAdapter`, and `VisionGroundingEngine` (Tier 3 Cloud Vision with Per-Monitor v2 DPI + `PrintWindow` GDI cleanup).
  - Fail-closed `SafetyGate` (`120s` TTL), Win32 `USER_CONTROL` takeover monitor, `NightWatchController`, and `ProactiveMonitor`.
- **4-Stage Cross-Model Verification & Antigravity Bridge (Phase 3 & Phase 5):**
  - Generalized 4-Stage Verification Loop (`src/sushi/verification/`) with nonce-delimited `<untrusted_evidence>` sandboxing, strict non-Gemini `CriticVerdict` / `VisualVlmCritic`, and 3-attempt circuit breaker.
  - `AgyCliBackend` (`SUSHI_AGY_BACKEND=cli`, `0.00 MB` idle) and bounded `BatchRunner` (`sushi batch`).
- **Security Hardening & 72h Stability (Phase 4):**
  - `SecretRedactionFilter`, `path_jail.py`, ASGI security headers/CSWSH/CSRF, BYO Linux split bundle (`deploy/byo-linux/`), and `scripts/soak_runner.py`.
- **Daily Jarvis Brain (Phase 7):**
  - Lazy `McpHub` with BM25 token-capped discovery, DPAPI `keyring` OAuth connectors (draft-only Gmail, Calendar, GitHub CLI, Canva), `PersonalCronEngine` (`Asia/Kolkata`), `LocalTriggerEngine`, `UrgentCallCascade` (ntfy + CallMeBot + opt-in Twilio), `PrivacyRouterGuard`, and `SkillDistiller` / `SkillScanner`.
- **Native Desktop Presence, Realtime Voice & Chrome MV3 Side-Panel (Phase 8):**
  - Pure Win32 `ctypes` `TrayController`, `PresencePill`, and `NativeRedModal` (`<= 25 MB` RSS delta).
  - Single-mic `AudioBus` with `SileroVadGate`, pure-ONNX `WakeWordEngine` (`"Hey Sushi"` + double-clap fallback), ephemeral `faster-whisper` / `piper-tts` workers, and `LiveVoiceSession` (`gemini-3.8-live`).
  - Zero-build Chrome/Edge MV3 side-panel (`extensions/sushi-sidepanel/`) with 6-digit pairing and Anti-ThisBash Red-tier isolation.
- **Cross-App Orchestra, Multi-Bot Roster, Agent Inbox, Opt-In Add-Ons & AST10 (Phase 9):**
  - Resumable `OrchestraEngine`, 5-profile `RosterRunner` with `DirectoryWriteLockManager`, and `AgentInboxService` (Gmail API / IMAP+SMTP / Mailgun).
  - Opt-in `SUSHI_MODE=split` Tailscale RPC, WhatsApp Business Cloud API (`X-Hub-Signature-256`), and `180s` auto-shutoff webcam gestures.
  - OWASP `AST01–AST10` `AgentShield` (`scripts/audit_agentshield.py --strict --frozen-lockfile`) with `skills-lock.json` v2 SHA-256 pinning.

### Post-Phase-9 Global Release Sweep Fixes
- **Supply Chain (`SWEEP-01`):** Re-pinned `skills-lock.json` to active repo-local skills; `audit_agentshield.py --strict --frozen-lockfile` passes with `0` Critical/High findings.
- **Double-Clap DSP (`SWEEP-02`):** Tuned Realtek High Definition Audio clap-detection thresholds/windowing in `src/sushi/voice/clap_vad.py`.
- **Voice Dictation Fallback (`SWEEP-03`):** Added `AudioBus` -> Groq `whisper-large-v3` -> offline `faster-whisper` fallback on empty Wispr Flow dictation, treating genuine silence as a benign no-op.
- **MV3 Side-Panel CORS (`SWEEP-04`):** Fixed `SUSHI_EXTENSION_ORIGINS` `OPTIONS` preflight handling in `src/sushi/server/{app,auth}.py` for sideloaded Chrome/Edge MV3 extensions.
