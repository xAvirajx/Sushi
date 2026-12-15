# STAGE 3: SIMPLIFIED, SAFE & SECURE MOBILE PWA (/m) OVER TAILNET

**Workspace:** `D:\Sushi V2`
**Skills to load via `manage_skills.ps1`:** `vertical-slice-build`, `fastapi-pro`, `sushi-ui-system`, `security-auditor`, `a11y-debugging`, `browser-automation`.

## Objectives

### 1. Dedicated Featherweight Mobile Route (`/m`) — Completely Decoupled from Desktop DOM
- Add a clean FastAPI router (`src/sushi/server/mobile_routes.py`) mounted in `src/sushi/server/app.py` serving:
  - `GET /m` -> `src/sushi/server/static/mobile.html`
  - `GET /m/manifest.json` -> dedicated installable PWA manifest (`start_url: "/m"`, `display: "standalone"`, Espresso Cockpit theme color `#15120F`, app name `"Sushi Mobile"`).
  - Auto-redirect hint or banner when a mobile viewport (`max-width: 767px`) hits `/` offering instant switch to `/m` (plus a small `"Desktop View"` escape link if ever needed).
- Build `mobile.html`, `mobile.css`, and `mobile.js` (**zero frameworks, zero external CDNs, local IBM Plex fonts, Espresso Dark / Warm Bone Light toggle, strict CSP**).
- **Ruthlessly Simplistic 4-Element Layout (NO Orchestra DAGs, NO Roster tables, NO System Audit drawers, NO Warp `[B|L|C|R]` chrome):**
  1. **Compact Top Header (48 px):** Online/Tailnet badge, live active stage pill (`IDLE` / `THINKING` / `ACTING`), Theme toggle, and red emergency `STOP` button when an action is running.
  2. **Clean Conversation Stream:** Minimalist user & Sushi message blocks with the same collapsible 1-line **Thinking & Action Trace** drawer from Stage 2.
  3. **Quick Action Chips (horizontal scrollable row, `>= 44 px` touch targets):** `Pause/Play`, `Morning Brief`, `Battery/Status`, `Mute TTS`, `Cancel`.
  4. **Bottom Input & Voice Dock (`>= 48 px` touch targets):** Text input + explicit **One-Shot Mic** button + **Live Jarvis** toggle button (wired to Stage 4 dual voice modes).
- **SafetyGate Mobile Policy (Strict Anti-RCE):**
  - If a Red-tier approval fires while using `/m`, display a clear hazard card showing the canonical action summary + SHA-256 prefix that is **DENY-ONLY** on mobile (forces Red approval physically on the laptop’s isolated Win32 Quarantine HWND, preserving your I-HITL security invariant).

### 2. Mobile & Tailnet Security Hardening (`src/sushi/server/auth.py` & `middleware.py`)
- Audit `src/sushi/server/auth.py` and `scripts/start_tunnel.py`:
  - Support **Tailscale Serve identity header authentication** (`Tailscale-User-Login` accepted ONLY when the TCP peer is loopback `127.0.0.1`/`::1` from the local `tailscaled` proxy AND matches an explicit allowlist `SUSHI_TAILSCALE_ALLOWED_USERS` in `.env`, issuing a short-lived `HttpOnly; SameSite=Strict; Secure` signed session cookie).
  - Keep `SUSHI_APP_SECRET` login as fallback with existing `IPRateLimiter` (5 attempts -> 5 min lockout), and enforce strict `Origin` + WebSocket CSWSH validation for `[https://desktop-6cj1f44.tail5469ba.ts.net](https://desktop-6cj1f44.tail5469ba.ts.net)` and `127.0.0.1:8090`.
  - Update `scripts/start_tunnel.py` so its default mode generates a QR code pointing directly to **`[https://desktop-6cj1f44.tail5469ba.ts.net/m](https://desktop-6cj1f44.tail5469ba.ts.net/m)`** (private Tailnet Serve) and explicitly warns against enabling public Funnel.

## Verification Gate
1. Add pytest security & routing tests verifying: `/m` returns lightweight HTML (`< 25 KB` uncompressed total payload for HTML+JS+CSS), spoofed `Tailscale-User-Login` headers from non-loopback peers are **rejected (401/403)**, unauthorized WS origins are blocked, and Red-tier mobile approval endpoints reject approval attempts from `/m`.
2. Run `browser-automation` + `a11y-debugging` on a `390×844` mobile viewport for `/m`: verify `0` console/CSP errors, `0 px` horizontal overflow, and `100%` of interactive buttons `>= 44×44 px`.
3. Run `uv run pytest`, `uv run ruff check src tests`, and `uv run mypy src`.
