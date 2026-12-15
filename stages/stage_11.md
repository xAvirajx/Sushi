# STAGE 11 (ADD-ON): RUST SMART-DIFF SCREEN CAPTURE ACCELERATOR & SKYDIVE LIVE SOAK GATE

**Workspace:** `D:\Sushi V2`
**Skills to load via `manage_skills.ps1`:** `python-performance-optimization`, `test-driven-development`, `verification-before-completion`.

## MAXIMUM SPEED-OPTIMIZATION DIRECTIVE
Continuous `1 FPS` screen capture + resize + JPEG encoding + pixel diffing in Python (`Pillow`/`mss`) allocates large buffers every second on a dual-core Broadwell-U CPU. Move this single hot loop into your existing native Rust crate (`rust/sushi_native/`) using **`rust-anything`** (`record` -> `bridge` -> `port.rs` -> `gate`) so Skydive Mode stays whisper-quiet (`< 5%` CPU, zero CPython RSS retention leaks).

## Objectives

### 1. Port Skydive `1 FPS` Capture + Dirty-Diff + JPEG Encoder to `rust/sushi_native`
- Benchmark the Stage 9 Python capture/diff/encode pipeline first (`scripts/bench_skydive_capture.py`: 60 frames of `1366×768` / `1920×1080` -> `960×540` JPEG + diff check, measuring CPU %, ms/frame, and RSS delta).
- Implement `sushi_native.screen_streamer` in Rust (using Windows GDI `BitBlt` / DXGI-free capture to avoid EOL Broadwell D3D11 driver issues, fast SIMD/integer downscale to `960×540`, `64-bit` tile-block diff hash, and fast Rust JPEG encoding):
  - Returns `None` in `< 2 ms` when the desktop hasn't visually changed (zero Python bytes allocated!).
  - Returns compact raw JPEG `bytes` (`<= 60 KB`, zero Base64) only when visual pixels changed beyond threshold.
  - Keep a clean Python fallback if the compiled `.pyd` is missing.
- Verify with `rust-anything gate`, `cargo test`, `cargo clippy -- -D warnings`, and `uv run maturin develop --release`.

### 2. End-to-End Skydive Hardware Verification Scorecard (HP EliteBook 840 G2)
Run and record real measured results for:
1. **Capture Benchmark (Before vs. After Rust):** ms/frame, CPU %, idle skip rate, and RSS growth over 300 frames (must show `0` CPython RSS leak).
2. **Coach Mode E2E:** Ask Sushi *"Point to the search bar, don't click it"* -> verify click-through circle renders accurately, disappears on Double-`Esc`, and never appears in Sushi's own captured frames.
3. **Act-While-Speaking & Mid-Task Redirect E2E:** Start a multi-step desktop action, interrupt mid-flight by voice/text -> verify old queue cancels and new direction executes without `USER_CONTROL` false-positive aborts.
4. **2-Minute+ Session Resumption Test:** Run Skydive Mode past 130 seconds with `1 FPS` streaming + context compression enabled -> confirm zero disconnect/crash and live server RSS remains `<= 384 MiB` (Zone 1 Pill + Overlay `<= 25 MiB`).
5. Run final `uv run pytest`, `uv run ruff check src tests`, `uv run mypy src`, and `uv run python scripts/audit_agentshield.py --strict`.

## Output Required
Print the Before/After Rust capture benchmark table and the final **Sushi Skydive Verification Scorecard** confirming every metric clears its Broadwell-U ceiling.
