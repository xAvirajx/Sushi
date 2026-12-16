# Stage 14: Rust Windows UIA Tree, Set-of-Marks & 1:1 Crop-Zoom

## Updated Stage 14+ Runtime & Memory Invariants

- **RAM Budget (`src/sushi/core/config.py`, `src/sushi/body/watchdog.py`, `.env.example`):**
  - Relaxed from the legacy `384 MiB / 500 MiB` ceiling to **`<= 1024 MiB` (`1.0 GiB`) idle / `1536 MiB` (`1.5 GiB`) peak** during active Windows UIA traversal and high-resolution frame capture.
  - `DEFAULT_TARGET_RAM_MB = 1024`, `DEFAULT_MAX_RAM_MB = 1536`, `HARD_MAX_RAM_MB = 1536`.
  - `/api/health` exposes `rss_mb`, `target_ram_mb`, `max_ram_mb`, and `ram_budget_status` (`ok`, `soft_warn`, `hard_exceeded`).
  - `/api/presence/status` exposes `tree_rss_mb`, `target_ram_mb`, and `max_ram_mb`.
  - Systemd service units (`deploy/byo-linux/sushi.service`, `deploy/split/sushi-brain.service`) enforce `MemoryHigh=1024M` and `MemoryMax=1536M`.
- **Preserved Constitutional Invariants:**
  - Zero `torch` / `torchaudio`, zero Electron / WebView2 / WebGL / full-screen `backdrop-filter: blur()`.
  - Fail-closed `SafetyGate` with `shell=False` and `120s` Red TTL.
  - Pure LF line endings on `.agents/skills/*/SKILL.md`.

## Vision & UIA Components

1. **Rust Windows UIA Extractor (`sushi_native::uia_tree`):**
   - Runs COM `IUIAutomation` queries on a dedicated MTA worker thread (`CoInitializeEx(COINIT_MULTITHREADED)`) with `DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2`.
   - Enforces a `150ms` default per-query timeout and bounded traversal (`max_controls=250`).
   - Performs hard password and credential redaction (`"[REDACTED]"`) inside Rust prior to crossing the PyO3 boundary.
2. **In-Memory Set-of-Marks Compositor & High-Res Capture (`sushi_native::screen_streamer`):**
   - `capture_with_som` renders crisp 1-2px bounding boxes and collision-aware `[1]`, `[2]`, ... badges purely in memory without touching the user's screen.
   - Supports lossless native-sharp PNG and high-quality JPEG (`quality=90`) up to full native monitor resolution (`1920x1080` / `1366x768` / `3840x2160`) plus 64-bit `frame_hash`.
   - `zoom_region(x, y, w, h, include_som=True)` crops at 1:1 pixel fidelity with exact local-to-screen and normalized-to-screen coordinate transforms.
3. **Python Observation Layer (`src/sushi/vision/observer.py`):**
   - `DesktopObserver` produces `DesktopObservation` combining active window metadata, raw/SoM frames, `frame_hash`, DPI scale, and numbered UIA controls.
   - `diff_observations(prev, curr)` computes visual frame-diff percentage and UIA structural/focus/value deltas.
