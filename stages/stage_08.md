# STAGE 8: FULL UN-HANDCUFFED UI & FLUID MOTION OVERHAUL (DESKTOP + PILL + MOBILE /m)

**Workspace:** `D:\Sushi V2`
**Skills to load via `manage_skills.ps1` (UNLOAD `sushi-ui-system` and `security-auditor` during this stage; load ONLY these):**
`frontend-design`, `impeccable`, `motion-design`, `motionmaxxing`, `collectui-redesign`, `browser-automation`, `verification-before-completion`.

## CRITICAL STEP 1: REMOVE ALL AESTHETIC HANDCUFFS (KEEP REAL SECURITY & HARDWARE SAFETY)
Before writing any UI code, inspect `AGENTS.md`, `.agents/hooks.json`, `ui_guard.py` (or any UI lint hook script), and `.claude/rules/*`:
1. **REMOVE / RELAX every rule or hook that blocks modern aesthetics:**
   - Remove the `border-radius: 0px` / `<= 2px` sharp-edge ban.
   - Remove bans on soft rounded surfaces (`12px–24px` radii), subtle layered static shadows, pill-shaped controls, clean floating composers, and expressive spring transitions.
   - Remove any rule forcing cramped wireframe borders, `[B|L|C|R]` button rails on every block, or cluttered multi-pane cockpits.
2. **KEEP ONLY real security & Broadwell-U hardware invariants:**
   - Keep strict CSP / XSS sanitization (`textContent` / safe DOM rendering, zero inline `eval`, zero untrusted HTML injection, Red-tier Quarantine anti-RCE rules).
   - Keep Broadwell-U GPU protection: **no animated full-screen `backdrop-filter: blur()`** and **no WebGL/Three.js** (static subtle elevation, soft `border-radius`, and compositor-only `transform`/`opacity` springs are 100% ALLOWED and encouraged).
   - Keep `<= 384 MiB` server RSS and `<= 25 MiB` Zone 1 Pill RAM.

## DESIGN DIRECTION (KEEP THE COLORS — REINVENT EVERYTHING ELSE)
- **Preserve the User's Favorite Color DNA:**
  - **Dark Mode (Default — Espresso):** Deep Espresso (`#15120F`), Roasted Umber (`#1F1B17`), Elevated Charcoal (`#2A251F`), Warm Bone ink (`#F0E9DD`), Warm Parchment secondary (`#DCD3C4`), Amber Ochre (`#EAB143`), Signal Vermilion (`#FFA38C`), Sage Oxide (`#7AC98E`), Steel Slate (`#8BC2EA`).
  - **Light Mode (Warm Bone):** `#F4EFE6` / `#EBE4D7` / `#DFD6C5` with `#1D1915` carbon ink and calibrated accents.
- **Anti-Slop Mandate:** NO generic purple/blue neon AI gradients, NO cheap SaaS bootstrap cards, NO cluttered 6-panel cockpit noise. Aim for **minimalist luxury hardware + modern OS craft**—cleaner, calmer, and more refined than `@vovy.ai` and `@infinaai`, with generous breathing room, soft squircle/pill geometry (`14px–24px` radii), and crisp typography (`IBM Plex Sans` + `IBM Plex Mono`).
- **Optical Polish & Live Telemetry:**
  - Apply **Optical Icon Alignment** offsets (e.g., `+1px`–`+2px` X-offset on play/triangle and chevron SVGs) in `static/` CSS so icons look visually centered.
  - Add a compact **Context / Token / Cost / Latency Meter** pill in the chat header (updated via SSE events, `0 Hz` idle redraws, `STRICT_LOCAL_CSP`-compliant).
- **Apple Music–Grade Fluid Animations & Transitions (60 FPS Compositor-Only):**
  - Build a dedicated spring-physics motion token layer using modern CSS `linear()` spring curves + WAAPI (`transform`, `scale`, `opacity` ONLY — zero layout thrashing, full `prefers-reduced-motion` support):
    - **Lyrics-Style Live Voice & Thinking Focus:** In Live Jarvis mode and active Thinking streams, the active spoken/thinking line glides smoothly into focus (`scale(1.0) + opacity: 1`), while previous lines gently drift upward, soften in opacity (`0.42`), and scale down (`0.96`) with organic spring deceleration—capturing the exact liquid smoothness of Apple Music lyrics.
    - **Fluid Morphing Containers:** Thinking trace drawers, command palettes (`Ctrl+K`), mode switches (`One-Shot` <-> `Live Jarvis`), and contextual inspectors open/close with interrupted-safe spring scale+translate transitions—never harsh instant snaps.
    - **Tactile Micro-Interactions:** Subtle spring press feedback (`scale(0.97)` on active press), smooth sliding segmented pills for mode/theme toggles, and a calm, organic acoustic waveform / amplitude bar during listening (zero cheesy glowing orbs).
- **Architecture Choice (Evaluate First):**
  - Decide cleanly between **(A) Pure Vanilla HTML5/CSS3/JS + WAAPI/CSS `linear()` Springs** (zero build step, ultra-fast load, lowest RAM) OR **(B) Lightweight Pre-Built Vite + React + curated React Bits motion components** compiled into `src/sushi/server/static/dist/` (only if React Bits delivers noticeably superior fluid motion while keeping renderer RAM low and total bundle `< 250 KB` gzipped). State your choice and why in 3 lines before building.

## SURFACES TO REDESIGN END-TO-END
1. **Standalone Desktop Workbench (`/`):**
   - Replace the boxy split-cockpit with a **calm, centered, distraction-free AI canvas** (like a refined blend of Claude Desktop, Linear, and `@vovy.ai`):
     - Slim, unobtrusive top bar: Sushi status dot, live active stage pill, compact Context/Token/Cost/Latency Meter pill, `One-Shot` / `Live Jarvis` segmented switch, `Circle to Search` button, Theme flip (`Alt+T`), and a single slide-over **Workspace Drawer** button (hiding Orchestra, Memory, Ops, and System Audit cleanly out of sight until you actually want them!).
     - Clean, spacious conversation stream with soft rounded message surfaces, fluid collapsible **Thinking & Action Trace** pills, and zero noisy `[B|L|C|R]` chrome.
     - Floating bottom **Command & Voice Dock** (`20px` pill radius, subtle elevated shadow, quick voice/live toggles, inline `STOP` button when acting).
2. **Zone 1 Native Win32 Ambient Pill (`src/sushi/presence/pill.py`):**
   - Upgrade from a sharp rectangular bar to a sleek **rounded capsule/island** (`CreateRoundRectRgn` / Direct2D rounded rect with crisp anti-aliased edges, Espresso surface + warm hairline rim) that smoothly expands when listening/thinking/acting to show the current step + `[Circle]` + `[STOP]`.
3. **Minimalist Mobile PWA (`/m`):**
   - Sync `/m` to the exact same soft, liquid Espresso/Warm Bone aesthetic and Apple Music–grade spring transitions, keeping it ultra-lightweight with `>= 48 px` thumb-friendly controls.

## VERIFICATION & VISUAL SIGN-OFF GATE
1. Preserve 100% of existing backend WebSocket/REST contracts (all Stage 0–7 features: Spotify fast-path, Thinking stream, Dual Voice modes, 9s Cloned TTS, Circle-to-Search, Unlimited Memory, Red-tier Quarantine).
2. Run `browser-automation` (Playwright) to capture high-resolution screenshots of:
   - Desktop Dark (`1366×768` & `1920×1080`) — idle, active Thinking/Voice focus state, and Slide-Over Drawer open
   - Desktop Light (`Warm Bone`)
   - Mobile `/m` (`390×844`)
   Verify **0 console errors**, **0 CSP violations**, **0 px horizontal overflow**, and smooth 60fps compositor-only transitions (`0` layout-thrashing animations).
3. Run a final security & regression check (`uv run pytest`, `uv run ruff check src tests`, `uv run mypy src`, and `uv run python scripts/audit_agentshield.py --strict` — updating any outdated sharp-corner check in `audit_agentshield.py` / `ui_guard.py` only, never weakening real security rules).
4. Present the captured screenshots and a concise summary of what changed so the user can visually inspect and fine-tune any micro-detail.
