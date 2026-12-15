# STAGE 7: FREEHAND CIRCLE-TO-SEARCH + CORE SECURITY & PERFORMANCE VERIFICATION

**Workspace:** `D:\Sushi V2`
**Skills to load via `manage_skills.ps1`:** `vertical-slice-build`, `security-auditor`, `harness-ablation-audit`, `graphify`, `verification-before-completion`.

## Objectives

### 1. True Freehand "Circle to Search" (`Ctrl+Alt+C` + Pill Trigger — 0 MB Idle)
Build an on-demand Windows native **Circle-to-Search** overlay inspired by Google Circle to Search and `@vovy.ai`'s circle-screen-region workflow (pure Win32 layered window, `0 MB` RAM when closed, zero continuous screen recording):
- **Trigger:** Global hotkey `Ctrl+Alt+C` (or clicking `[Circle]` on the Ambient Pill / Tray).
- **Capture & Freeze:** Instantly grabs a single screenshot of the active monitor (`PrintWindow` / GDI BitBlt, zero GPU shader bloat) and displays a borderless topmost Win32 overlay dimmed slightly (`rgba(21,18,15,0.28)`) so the screen freezes cleanly under the cursor.
- **Freehand Lasso / Circle Drawing:**
  - User clicks and drags freely with the mouse to **circle, underline, or scribble** over anything on screen (text, error logs, UI elements, images, products, code).
  - Render a smooth, high-contrast Warm Bone / Amber Ochre stroke following the pointer in real time (supports `Esc` or right-click to cancel cleanly).
- **Smart Crop & Instant Query:**
  - On mouse-up, compute the tight bounding box of the freehand stroke (+ 16 px padding, clamped to screen bounds), crop the frozen screenshot to PNG/WebP in memory (no Base64 WS leak), and immediately dismiss the overlay.
  - Pop a compact inline prompt pill right near the circled area (or focus Sushi's Pill) with instant quick-actions (`Explain`, `Fix Error`, `Search Web`, `Copy Text`) OR let the user speak/type a custom question (defaulting to smart contextual identification/explanation if the user hits Enter or says nothing within 1.5s if auto-submit is enabled).
  - Respect existing sensitive-window blocklists (refuse capture over password managers or `.env` editor windows).
  - Stream the Vision response (`gemini-3.8-flash` / active vision route) with real-time Thinking stages + TTS voice reply.

### 2. Core Backend, Memory, Voice & Security Gate (Before Stage 8 UI Overhaul)
- Run `uv run pytest`, `uv run ruff check src tests`, and `uv run mypy src` (100% pass).
- Run `uv run python scripts/audit_agentshield.py --strict` (OWASP AST01-AST10 ALL PASS).
- Verify live on this EliteBook 840 G2:
  - `tailscale serve status` -> Funnel OFF, Tailnet-only `/m` active.
  - Live integrated server RSS (`<= 384 MiB`), Zone 1 Pill+Tray RSS (`<= 25 MiB`).
  - Tier-0 `"Play <song> on Spotify"` latency & GSMTC `Playing` verification.
  - Both Voice modes (`ONE_SHOT` vs `LIVE_DUPLEX`) + TTS voice replies working.
  - Circle-to-Search (`Ctrl+Alt+C`) end-to-end freehand circle -> crop -> vision answer verified.
- Refresh `graphify update .`.

## Output Required
Emit the Core System Verification Scorecard (RSS, Spotify latency, Rust benchmark deltas, Voice/TTS TTFA, Circle-to-Search latency, Tailscale status, and test counts) confirming the engine is rock-solid before Stage 8 replaces the UI.
