# STAGE 10 (ADD-ON): CLICK-THROUGH ANNOTATION OVERLAY, COACH MODE, MOUSE SPEED & DOUBLE-ESC KILL

**Workspace:** `D:\Sushi V2`
**Skills to load via `manage_skills.ps1`:** `vertical-slice-build`, `systematic-debugging`, `test-driven-development`, `verification-before-completion`.

## Architectural Goal
Give Sushi Skydive's visual superpower on Windows: a razor-thin, **click-through native Win32 vector overlay** (`<= 10 MiB` RAM, `0 Hz` idle, zero D3D11/WebView2) that can circle buttons, draw arrows/boxes, and show customizable on-screen text over *any* Windows app—paired with **Coach Mode**, customizable **Action/Mouse Speed**, and a global **Double-`Esc` emergency stop**.

## Objectives

### 1. Native Win32 Click-Through Annotation Overlay (`src/sushi/presence/annotation_overlay.py`)
- Create a dedicated borderless, full-monitor, click-through layered Win32 window:
  - Window styles: `WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE`.
  - **Mandatory Anti-Self-Loop Flag:** Immediately call `SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE)` (`0x00000011`) so Sushi's own Skydive `1 FPS` screen capture NEVER sees its own drawn circles/text (preventing recursive hallucination).
  - Render crisp anti-aliased Direct2D-SW / GDI+ vector primitives on a premultiplied BGRA bitmap via `UpdateLayeredWindow` (`0 Hz` redraw when static; auto-hides cleanly when cleared):
    - `draw_circle(x, y, radius, label?, color?)` — normalized `0..1000` coordinate support mapped cleanly across 100%/125%/150% Windows DPI!
    - `draw_box(x1, y1, x2, y2, label?, color?)`
    - `draw_arrow(x1, y1, x2, y2, color?)`
    - `show_overlay_text(text, position="top-center"|"bottom-center"|"near-cursor", bg_color?, text_color?, ttl_ms?)` — lets Sushi answer fast via sleek on-screen floating text cards, and lets the user dynamically customize colors by voice/text (*"change overlay background to warm bone"*).
    - `clear_overlay()` — instant teardown to 0 visible pixels.
- **Coach / Teach Me Mode:**
  - Expose these primitives as first-class Skydive tools (`coach_highlight`, `coach_text`, `coach_clear`). When the user asks *"Show me where to..."* or *"Point to X, don't click it"*, Sushi draws circles/arrows + concise step callouts directly over the target app without moving the mouse.

### 2. Customizable Cursor & Action Speed (`src/sushi/body/os_primitives.py` & `config.py`)
- Add `SUSHI_ACTION_SPEED` setting (`deliberate` | `normal` | `instant`, live-switchable via UI, Pill, or voice command *"slow down your mouse"* / *"move mouse faster"*):
  - `deliberate`: smooth ease-out interpolated cursor glide (`280 ms` across 18 steps) + `25 ms` inter-keystroke cadence so the user can visually track every click and type.
  - `normal`: crisp `90 ms` glide + `8 ms` typing cadence.
  - `instant`: `0 ms` direct jump + bulk `SendInput` typing for maximum execution speed.
- Ensure every synthetic move/click remains tagged so `USER_CONTROL` (`LLKHF_INJECTED` / `LLMHF_INJECTED`) never self-aborts, while physical mouse movement still yields immediately.

### 3. Global Double-Tap `Esc` Instant Kill Switch (`src/sushi/body/user_control.py` + `rust/sushi_native`)
- Add a global **Double-`Esc` (< `800 ms` between two physical `VK_ESCAPE` presses)** detector inside the low-level physical keyboard hook:
  - Immediately halts any active Skydive session, cancels queued actions, flushes TTS audio, clears all Win32 screen annotations, and restores `IDLE` in `< 30 ms`.
  - Respect safety nuance: a single `Esc` still behaves normally inside apps/text drafts; only two rapid physical `Esc` taps trigger full Skydive session exit.

## Verification Gate
1. Write pytest tests for: DPI coordinate normalization (`100%/125%/150%` across `1366×768` & `1920×1080`), `WDA_EXCLUDEFROMCAPTURE` assertion on overlay creation, overlay color customization validation (rejecting malformed hex), `deliberate`/`normal`/`instant` timing profiles, and Double-`Esc` timing window (`< 800 ms` triggers kill; `> 1000 ms` single taps do not).
2. Run a live local smoke test drawing a circle + arrow + custom text overlay over Notepad/Desktop, verifying clicks pass cleanly *through* the overlay to the app underneath, and verifying Double-`Esc` clears it instantly.
3. Run `uv run pytest`, `uv run ruff check src tests`, and `uv run mypy src`.
