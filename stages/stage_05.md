# STAGE 5: MAXIMUM SPEED HYBRID RUST + PYTHON MIGRATION (USING RUST-ANYTHING + PYO3)

**Workspace:** `D:\Sushi V2`
**Skills to load via `manage_skills.ps1`:** `python-performance-optimization`, `test-driven-development`, `vertical-slice-build`, `verification-before-completion`.

## MAXIMUM SPEED-OPTIMIZATION DIRECTIVE (RUST VS PYTHON SPLIT)
Follow the verified Discovery Report boundary strictly—do NOT waste time porting network-bound Python (`core/router.py`, `server/app.py`, `connectors/*`, `orchestra/*`). Port ONLY the verified CPU/polling/DSP hot paths into a clean native Rust crate (`rust/sushi_native/`, built via `maturin` + PyO3) using **`erkamyaman/rust-anything`** (`record` -> `bridge` -> `port.rs` -> `gate`) so every ported module has 100% behavioral parity with Python tests and **zero `unsafe` leaks or FFI overhead traps**:

1. **Hot Path 1 — Win32 Physical Input Guard (`body/user_control.py` -> `sushi_native.input_guard`):**
   - Native Rust Win32 `WH_KEYBOARD_LL` + `WH_MOUSE_LL` hook using the `windows` crate, filtering `LLKHF_INJECTED` (`0x10`) and `LLMHF_INJECTED` (`0x01`) directly in native code with **0.0% idle polling CPU** (replacing Python's 40 ms loop) and `< 5 ms` physical takeover latency.
2. **Hot Path 2 — Continuous 16 kHz Double-Clap DSP & Frame Preprocessor (`voice/clap_vad.py` -> `sushi_native.audio_dsp`):**
   - Port the 32 ms frame resampling, short-time energy, spectral flatness (SFM/FFT), and adaptive noise-floor Double-Clap transient detector to native Rust (processing whole audio chunks in one FFI call—NEVER per-sample FFI—to avoid crossing Python/Rust boundaries in tight loops).
   - Optionally port the `wakeword.py` ONNX ring-buffer / frame batching hot loop (`ort` crate) if profiling shows Python ONNX glue using `> 3%` CPU.
3. **Hot Path 3 — Fast-Path Command Tokenizer & Fuzzy Matcher (`body/fast_path.py` hot regex/matching core, ONLY if benchmarked faster across FFI):**
   - Run `rust-anything` profiling first; ONLY port if batch/command matching beats Python including FFI overhead. Otherwise keep `fast_path.py` in pure Python (already `p99 = 4.25 ms`).
4. **Hot Path 4 — Pre-Inference Honeytoken Scanner (Security Guard in `rust/sushi_native`):**
   - Add a **Pre-Inference Honeytoken Scanner** in the Rust hot-path crate (`< 5 MB` RSS, `< 1 ms` per scan): plant rotatable decoy honeytokens beside sensitive paths/env templates and fail closed (`SafetyGate` `deny`) if any decoy token appears in model context or tool output.
5. **(Optional Spike) Deterministic Offline Tool Router:**
   - Evaluate **Needle 3** (`<= 30 MB` ONNX / `llama.cpp` zero-PyTorch runtime) as a deterministic `< 50 ms` offline intent-to-JSON tool router; ship only if RSS delta stays `<= 40 MB` and latency `< 50 ms`.

## Exact `rust-anything` Workflow
1. **Baseline Benchmark First:** Run a repeatable Python micro-benchmark script (`scripts/bench_hotpaths.py`) measuring:
   - `clap_vad` CPU % and ms per 1,000 audio frames (32s of simulated 16 kHz audio)
   - `user_control` idle CPU % and synthetic vs physical event reaction time
   - Combined live server RSS (MiB)
2. **Record & Bridge with `rust-anything`:**
   - Run `rust-anything record --from-tests -- uv run pytest tests/test_clap_vad.py tests/test_user_control.py` (adapt exact test file names from `tests/`) to capture golden input/output/exception fixtures.
   - Scaffold the PyO3/maturin extension crate under `rust/sushi_native/` with drop-in Python fallback wrappers (if the compiled `.pyd` is ever absent, Python falls back seamlessly so dev setups never break).
3. **Implement & Gate:**
   - Implement clean, idiomatic Rust in `rust/sushi_native/src/`, compile with `uv run maturin develop --release`, and pass `rust-anything gate` (100% fixture parity, zero stubs).
4. **Before/After Benchmark Proof:**
   - Re-run `scripts/bench_hotpaths.py` and print exact Before vs After latency, CPU %, and RSS deltas. If any individual function regressed due to FFI overhead, revert that single wrapper to Python immediately.

## Verification Gate
1. `cargo test` and `cargo clippy -- -D warnings` pass in `rust/sushi_native/`.
2. `uv run pytest`, `uv run ruff check src tests`, and `uv run mypy src` pass 100% (including honeytoken scanner fail-closed tests).
3. Report exact Before/After benchmark table (CPU %, frame latency in µs/ms, and live RSS MiB).
