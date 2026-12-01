# Phase 2 Implementation Plan — Local Windows Body, Wake/Wispr & 4-Tier GUI Pyramid

**Spec & Contract Sources:** [ADR 006](docs/adr/006-local-windows-body-and-voice.md) · [spec.md](spec.md) · [design.md](design.md) · [constitution.md](.specify/memory/constitution.md)
**Baseline:** Phase 1B Complete (`88 passed`, `<= 67.43 MB` RSS, `SUSHI_MODE=local|hybrid` verified)
**Execution Split:** **Part A (Chat 2: Slices 1–3)** and **Part B (Chat 3: Slices 4–7)**, strict Red-first TDD.

---

## Architecture & Dependency DAG (Zero Cycles)

```mermaid
flowchart TD
    Cfg["Phase 1 Core: config.py + memory.py + urgent_alerts.py + server/app.py"]
    S1["Slice 1: body/safety.py + body/os_primitives.py"]
    S2["Slice 2: body/fast_path.py (wired before LLM in _stream_chat_turn)"]
    S3["Slice 3: body/watchdog.py (outer 384/500 MB tree supervisor + ntfy P5)"]
    S4["Slice 4: body/cua_mcp.py (Windows-MCP + Cua Driver lazy adapter)"]
    S5["Slice 5: body/browser_harness.py (attach-only CDP + bounded cleanup)"]
    S6["Slice 6: voice/clap_vad.py + voice/wispr_bridge.py (DSP + ONNX VAD + Wispr/Groq)"]
    S7["Slice 7: scripts/verify_phase2.py + scripts/install_session1_task.ps1"]

    Cfg --> S1
    S1 --> S2
    S1 --> S3
    S1 --> S4
    S1 --> S5
    S2 --> S6
    S3 --> S7
    S4 --> S7
    S5 --> S7
    S6 --> S7
```

---

## `gstack-plan-eng-review` & `speckit-analyze` Findings (Baked Into Slices)

1. **Package Layout Reconciliation (`src/sushi/body/` & `src/sushi/voice/`):**
   - Reconciled `ADR-006`, `spec.md`, and `design.md` onto `src/sushi/body/` (`safety.py`, `os_primitives.py`, `fast_path.py`, `watchdog.py`, `cua_mcp.py`, `browser_harness.py`) and `src/sushi/voice/` (`clap_vad.py`, `wispr_bridge.py`), superseding the empty Phase 0 `src/sushi/local_body/` placeholder. Zero spec-vs-tasks drift.
2. **Non-Blocking Async Red-Tier Gate (`SafetyGate` ↔ `MemoryStore` + PWA `/ws`):**
   - `SafetyGate.gate_and_execute()` persists `pending_approvals` (`ttl_seconds=120`) in `MemoryStore`, broadcasts `approval_request` over `/ws` (plus optional Windows toast), and suspends via an in-memory `asyncio.Event` keyed by `request_id` (cleaned up in `finally:`) rather than busy-polling SQLite. Timeout marks the row `expired` and raises `ApprovalTimeoutError` (fail-closed `deny`).
3. **Single Fast-Path Hook Ahead of LLM (`_stream_chat_turn()` & `wispr_bridge.py`):**
   - `try_fast_path()` runs once before `llm_router.stream()` inside `_stream_chat_turn()` (`src/sushi/server/app.py`, serving both `/ws` and `POST /api/chat`) and inside `wispr_bridge.py` (`handle_dictated_text`). Mutating fast-path intents log synchronously to `audit_log` and trigger a non-blocking toast so p99 latency stays `< 50 ms`.
4. **Outer-Process Watchdog Supervisor (Eliminates Self-OOM Hang):**
   - `src/sushi/body/watchdog.py` runs as a tiny outer supervisor (`< 25 MiB` own RSS) monitoring the `sushi start` child tree every `5s`:
     - `>= WATCHDOG_SOFT_MB` (`384 MB`): calls the idle-bridge reaper / soft-prune hook + logs `WARNING`.
     - `>= WATCHDOG_HARD_MB` (`500 MB`) for `2` consecutive polls (`10s` hysteresis): `terminate()` → `2s` → `kill()` process tree, fires `send_urgent_alert()` (`ntfy` Priority 5), and restarts with `2s`/`4s`/`8s` backoff capped at `5` restarts in `10 min` (`CIRCUIT_OPEN` halt).
5. **No-Leak Browser & Lazy Tier 2 Bridge Lifecycle (`0 MiB` Idle):**
   - `browser_harness.py` defaults strictly to attach-only CDP (`BROWSER_CDP_URL=http://127.0.0.1:9222`, raising `BrowserCdpUnreachableError` if absent). Any explicit `allow_bounded_headless=True` call verifies `(current_rss + 220 MB) < WATCHDOG_HARD_MB` first and wraps execution in `try/finally` tree termination (`60s` idle reap).
   - `cua_mcp.py` spawns `windows-mcp` / `cua-driver` lazily on first Tier 2 call and reaps after `SUSHI_BRIDGE_IDLE_TTL_S` (`60s`) idle.
6. **Zero-PyTorch Audio Wake Stack (`~45 MiB` Total):**
   - `clap_vad.py` uses `sounddevice` (`16 kHz` `int16`, `512`-sample frames) + `onnxruntime` (`intra_op_num_threads=1`, `inter_op_num_threads=1`, `silero_vad.onnx` `~1.8 MB`) + `numpy` — **zero `torch` or `torchaudio`**.
   - Windows-only packages (`pycaw`, `comtypes`) carry `; sys_platform == 'win32'` markers in `pyproject.toml` so Linux `azure-eastasia` dev sync never breaks.

---

## Vertical Slices & RAM Impact Summary

| Chat | Slice | Scope & Modules | Minimal `uv add` Deps | RAM Impact (Steady / Peak) |
| --- | --- | --- | --- | --- |
| **Part A (Chat 2)** | **1** | `config.py` Phase 2 aliases + `src/sushi/body/safety.py` + `src/sushi/body/os_primitives.py` | `pycaw comtypes` (`win32` marker) | `+4 MiB` steady |
| **Part A (Chat 2)** | **2** | `src/sushi/body/fast_path.py` + `_stream_chat_turn()` pre-LLM hook | *(none — stdlib `re`, `asyncio`, `ctypes`)* | `+1 MiB` steady (`<50 ms` p99) |
| **Part A (Chat 2)** | **3** | `src/sushi/body/watchdog.py` + CLI `sushi watchdog` + `ntfy` Priority 5 alert | *(none — uses existing `psutil`)* | `<25 MiB` outer supervisor; enforces `384/500 MB` |
| **Part B (Chat 3)** | **4** | `src/sushi/body/cua_mcp.py` (Windows-MCP + Cua Driver lazy adapter via `SafetyGate`) | `mcp` (client/stdio SDK) | `0 MiB` idle / `~90 MiB` active (`60s` reap) |
| **Part B (Chat 3)** | **5** | `src/sushi/body/browser_harness.py` (attach-only CDP + bounded headless guard) | *(uses `httpx` + `websockets` already in `uvicorn[standard]`)* | `0 MiB` idle / `~10 MiB` attach (`~220 MiB` bounded opt-in) |
| **Part B (Chat 3)** | **6** | `src/sushi/voice/clap_vad.py` + `src/sushi/voice/wispr_bridge.py` | `numpy onnxruntime sounddevice` | `~45 MiB` steady (`1` ORT thread, `0 MiB` pill idle) |
| **Part B (Chat 3)** | **7** | `scripts/verify_phase2.py` + `scripts/install_session1_task.ps1` + Graphify refresh | *(none)* | Total steady-state verified `<= 384 MB` |
