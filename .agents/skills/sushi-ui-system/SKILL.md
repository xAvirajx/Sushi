---
name: sushi-ui-system
description: Project Sushi Warm Tactile Earthy Industrial UI design tokens, dual-polarity WCAG+APCA palette, Broadwell-U GPU guardrails, STRICT_LOCAL_CSP rules, 15 legacy PWA DOM IDs, and Phase 0-9 slot-to-endpoint contract. Use during UI overhaul gates 1-7. Do not use for non-UI backend refactors.
disable-model-invocation: true
---

# Project Sushi UI Design System (`sushi-ui-system`)

Warm Tactile Earthy Industrial cockpit specification for Project Sushi's port `8090` PWA, Chrome Side-Panel (`extensions/sushi-sidepanel/`), and Zone 1 Win32 Presence (`src/sushi/presence/`).

## 1. Layout & Polarity Architecture

- **Default Polarity:** Espresso Cockpit (Dark) with 1-click/hotkey/voice instant flip to Warm Bone (Light), plus `Ctrl+Shift+H` Lean-Back HUD mode.
- **Desktop Layout (Concept 2 — Espresso Cockpit / Lucid Air 2-Tier Split):**
  - Top ~22% permanent 3 ft Glance Strip (`S04` Mission Header + `S02` 2-Line Hinglish Transcript + `S05` Execution/Orchestra Stage Tracker).
  - Bottom ~78% 2-Column non-overlapping tiled Pilot Panel:
    - Left ~62%: Warp Action Blocks / Critic Multibuffer (`S01`, `S03`, `S06`).
    - Right ~38%: tabbed Orchestra / Voice DSP / Memory / Roster / Inbox / System drawers (`S05`, `S07`–`S11`, `S13`, `S14`).
  - Bottom 28 px `S12` Watchdog/RSS/Relay Telemetry Strip + `S15` `Ctrl+K` Command Palette & 36 px Action Footer.
  - Highest resilience on `1366x768`, `1600x900`, and `1920x1080` matte displays.
- **Mobile Standalone PWA:** Preserves `safe-area-inset-top`/`bottom`, `>= 44px` tap targets, sticky `#approvals-tray`, responsive single-column stack + bottom nav.

## 2. Calibrated Dual-Polarity Palette (100% WCAG 2.1 + APCA 0.0.98G-4g Verified Across All 3 Elevation Tiers)

### Espresso Cockpit (Dark — Default, body font-weight `500` to prevent matte-LCD halation)
- **Surfaces:** D0 Canvas (Deep Espresso): `#15120F` | D1 Deck (Roasted Umber): `#1F1B17` | D2 Elevated Panel (Warm Charcoal): `#2A251F`
- **Ink & Borders:** Ink Primary (Warm Bone): `#F0E9DD` | Ink Secondary (Warm Parchment): `#DCD3C4` | Ink Meta (Stone Ash): `#C2B9AC` | Border Structural (Warm Taupe): `#887E72`
- **Signals:** Signal Alert (Signal Vermilion): `#FFA38C` | Signal Caution (Amber Ochre): `#EAB143` | Signal Nominal (Sage Oxide): `#7AC98E` | Signal Focus (Steel Slate): `#8BC2EA`

### Warm Bone (Light — Instant Flip, body font-weight `400`)
- **Surfaces:** L0 Canvas (Warm Bone): `#F4EFE6` | L1 Deck (Warm Vellum): `#EBE4D7` | L2 Recessed Well (Warm Stone): `#DFD6C5`
- **Ink & Borders:** Ink Primary (Carbon Espresso): `#1D1915` | Ink Secondary (Deep Umber): `#38322B` | Ink Meta (Bark): `#574F45` | Border Structural (Raw Umber): `#766D61`
- **Signals:** Signal Alert (Oxide Crimson): `#9E2A16` | Signal Caution (Burnt Ochre): `#7A4800` | Signal Nominal (Forest Oxide): `#1D5935` | Signal Focus (Blueprint Slate): `#1C4B73`

## 3. Typography & Dual Viewing Registers (Local WOFF2 Only — Zero CDNs)

- Pure IBM Plex Superfamily: `IBM Plex Sans`, `IBM Plex Mono`, `IBM Plex Sans Devanagari` served locally from `/static/fonts/` (default tabular digits, zero ligatures).
- **Register A (2 ft Desk Inspection):** `12px` micro-meta, `14px` blocks/logs/tables, `16px` section headers.
- **Register B (3–4 ft Lean-Back Voice HUD):** `28–32px` status/voice indices, `36–44px` live transcript & Tier-3 HITL canonical verbs.

## 4. Scoped 3-Tier Physical-Pixel Stroke System (`1/dpr`)

- **Tier 1 (`1 phys px` / `0.80 CSS px @ 125%`):** 2 ft desk micro-graticules & inner table dividers only.
- **Tier 2 (`2 phys px` / `1.60 CSS px @ 125%`):** Structural pane borders, Warp Block dividers, Zone 1 Pill bezel.
- **Tier 3 (`3 phys px` / `2.40 CSS px @ 125%`):** Focus rings, Amber desktop-control frames, Tier-3 HITL hazard frames.

## 5. Hard Anti-Pattern Wall & Broadwell-U GPU Safety

- **Strictly BANNED:** `backdrop-filter: blur()`, blurred `box-shadow`, `border-radius > 2px` on structural containers (`0px` panes; `50%` allowed ONLY on circular status indicator dots), `#000000` canvas backgrounds, neon/purple/violet gradients, glowing voice orbs, emojis, rounded SaaS chat bubbles (use Warp-style structured engineering Blocks), WebGL/Three.js, external `http://`/`https://` URLs.
- **Motion:** `0 Hz` idle redraws; CSS/WAAPI animates `transform` and `opacity` ONLY (`150–300ms`, `prefers-reduced-motion` instant snap); scoped Canvas 2D capped at `<= 30 Hz` active (`<= 10 Hz` / `960x540` mirror), `0 Hz` when hidden/idle.
- **Voice UI Discipline:** Bare integer `1–25` badges ONLY (zero E-set letters `B/C/D/E/G/P/T/V/Z`), 8s inactivity fade; fixed-height 2-line Committed vs. Provisional Hinglish strip (`0.00 CLS`), `550–700ms` Hinglish hold tick + `250ms` fast-exit; NASA diagonal hazard-tape framing on irreversible Red gates; `****` overflow sentinel on memory cap meters.

## 6. Non-Negotiable Codebase & Test Contracts (Port `8090`)

### Zero-Build Vanilla Stack + `STRICT_LOCAL_CSP`
- Zero Node/Vite/React/Tailwind; zero inline `<script>` or `<style>`; zero `style="..."` attributes; zero `.style.*` mutations in JS.
- `document.createElement()` + `.textContent` ONLY (zero `innerHTML`, `outerHTML`, `insertAdjacentHTML`, `document.write`, `eval(`, `new Function` — even inside comments in `extensions/sushi-sidepanel/`).
- No external URLs (`http://` or `https://` except localhost loopback tests/Chrome `--app`); all fonts, icons, manifests, and scripts served locally from `/static/`.

### 15 Preserved Legacy PWA DOM IDs
`login-view`, `app-view`, `login-form`, `secret-input`, `login-error`, `logout-btn`, `ws-status`, `offline-banner`, `sleep-banner`, `chat-feed`, `approvals-tray`, `composer-form`, `message-input`, `profile-select`, `mic-btn`.

### Required E2E Test Strings & Classes
- `sw.js`: `"sushi-pwa-shell-v5"`, `"/api/"`, `"/ws"`
- `index.html`: `id="approvals-tray"`, `tabindex="-1"`, `sleep-banner`, `Laptop Sleeping (Queued)`, `apple-touch-icon`
- `styles.css`: `position: sticky`, `min-height: 44px`, `@media`, `.escalation-card`, `.sleep-banner`, `.status-pill.sleeping`, `.msg-badge.queued`, `safe-area-inset-top`
- `app.js`: `/api/approvals`, `expires_at`, `Expires in`, `EXPIRED — FAIL-CLOSED (Not Executed)`, `approval-details`, `verification_escalated`, `escalation_response`, `/api/verifications/`, `Retry with Hint`, `Take Over`, `Abort`, `escalation-hint`, `sleep-banner`, `Laptop Sleeping (Queued)`, `/api/chat`, `/api/health`, `Queued for laptop wake`, `relay_status`, `4429`, `new MediaRecorder(stream)`

### Slot-to-Endpoint Contract (Port `8090`)
- Auth & Health (`S04`/`S12`): `GET /api/health`, `GET /api/auth/me`, `POST /api/auth/login`, `POST /api/auth/logout`
- Chat, Voice & Live WS (`S01`–`S03`): `POST /api/chat` (SSE), `POST /api/voice`, `WS /ws`, `WS /ws/live-voice`
- Safety & Escalation (`S03`/`S06`): `GET /api/approvals`, `POST /api/approvals/{request_id}`, `GET /api/verifications/pending`, `POST /api/verifications/{ticket_id}/respond`
- Orchestra (`S05`): `POST /api/orchestra/runs`, `GET /api/orchestra/runs/{run_id}`, `POST /api/orchestra/runs/{run_id}/resume`
- Presence & Side-Panel (`S12`/`S14`): `GET /api/presence/status`, `POST /api/presence/action`, `POST /api/presence/pair/create`, `POST /api/presence/pair/claim`, `POST /api/sidepanel/context`, `POST /api/sidepanel/amber`, `POST /api/sidepanel/amber/{action_id}/cancel`
- Triggers, Alerts & Split (`S07`–`S11`/`S13`): `POST /api/webhooks/local-trigger`, `POST /api/webhooks/mailgun`, `GET|POST /api/webhooks/whatsapp`, `POST /api/alerts/{alert_id}/ack`, `POST /api/split/rpc`

### Zone 1 Native Presence (`src/sushi/presence/`)
- Pure Win32 `ctypes`, `<= 25 MB` RSS delta, zero `D3D11`/`DirectComposition`.
- Preserve `WS_EX_NOACTIVATE` and `ctypes.c_void_p` `RegisterClassExW`, `WDA_EXCLUDEFROMCAPTURE` (`0x00000011`), custom non-modal drag, `LLKHF_INJECTED`/`LLMHF_INJECTED` rejection.
- Conditional Hybrid Chrome `--app=http://127.0.0.1:8090` Win32 Job Object (`>= 600 MB` free RAM -> isolated `--user-data-dir` + `--disable-renderer-accessibility`, never `--disable-gpu`).
