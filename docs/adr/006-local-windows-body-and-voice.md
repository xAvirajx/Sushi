# ADR 006: Local Windows Session 1 Body, Execution Broker, Watchdog & Voice Wake

- **Status:** Accepted (Phase 2 Architectural Lock-In; extends ADR 002 & ADR 003)
- **Date:** 2026-12-01
- **Context:** Phase 1A and 1B established the portable core, free LLM router, SQLite WAL+FTS5 memory, Installable Sushi PWA (`127.0.0.1:8090`), and Cloudflare 24/7 hybrid relay. Phase 2 adds the Windows 11 desktop execution body, hands-free audio wake/dictation, and browser/UIA automation while targeting a constrained laptop (`<= 384 MB` steady-state RSS, `500 MB` hard watchdog ceiling, zero Docker/Ollama/ChromaDB/continuous MediaPipe).

## Decision

1. **Read-Only Archive Porting Policy (`D:\sushi-v1-archive`):**
   - `D:\sushi-v1-archive` remains strictly **read-only**. Zero wholesale file copies, vendored repos, Baileys state, ChromaDB, Ollama scripts, or multi-threaded background `tkinter` HUD loops are brought into `src/sushi/`.
   - Only pure, deterministic logic is ported and rewritten into strictly typed (`mypy --strict`, `ruff` clean), zero-silent-error (`except: pass` forbidden) modules under `src/sushi/body/` and `src/sushi/voice/` (superseding the empty Phase 0 `src/sushi/local_body/` placeholder):
     - Process-tree RSS accounting & tree termination from `sushi_watchdog.py` (`src/sushi/body/watchdog.py`, replacing the legacy `6144 MB` cap with `384 MB` soft / `500 MB` hard).
     - Deterministic `<50 ms` `fullmatch` regex fast-path patterns from `sakshi_backend.py` (`src/sushi/body/fast_path.py`).
     - `pycaw` COM + Win32 shell volume fallback (`core/volume_control.py`) and `LockWorkStation` (`ctypes.windll.user32`) in `src/sushi/body/os_primitives.py`.

2. **Windows Interactive Session 1 Execution & RAM Budget (`<= 384 MB` / `500 MB` Hard Cap):**
   - All desktop UIA, CDP attachment, audio wake, and Wispr Flow hotkey synthesis MUST execute inside **Windows Interactive Session 1** (or active logged-in desktop session) via Task Scheduler (*"Run only when user is logged on"*, `scripts/install_session1_task.ps1`), never as a Session 0 Windows Service.
   - **Steady-State RAM Allocation (~210 MiB total `<= 384 MB` target):**
     - FastAPI + Uvicorn + LLM Router + `sushi-os-mcp` (`FastMCP`): `~110 MiB` (resident)
     - SQLite WAL+FTS5 (`cache_size=-8000`, `mmap_size=0`): `~20 MiB` (resident, `<= 25 MB`)
     - Audio Wake (`sounddevice` + `onnxruntime` + `silero_vad.onnx`, 1 ORT thread): `~45 MiB` (resident)
     - Tunnel (`cloudflared` or Tailscale client): `~35 MiB` (external)
     - Tier 1 (`browser-use --cli-mcp`) & Tier 2 (`windows-mcp` / `cua-driver`): **`0 MiB` idle** (lazy-spawned on demand, auto-reaped after `60s` idle).
   - **Watchdog Enforcement (`sushi_watchdog.py`):** Polls entire process-tree RSS every `5s`:
     - `>= WATCHDOG_SOFT_MB` (`384 MB`): logs structured `WARNING`, reaps idle Tier 1/2 child bridges, triggers `gc.collect()`.
     - `>= WATCHDOG_HARD_MB` (`500 MB`) for `2` consecutive samples (`10s` hysteresis): `terminate()` → `2s` wait → `kill()` process tree, sends automatic `ntfy` Priority 5 alert, and restarts with bounded exponential backoff (`2s`, `4s`, `8s`, max `5` restarts in `10 min` → `CIRCUIT_OPEN` halt to prevent crash loops).

3. **`<50 ms` Regex Fast-Path Bypass Contract (`src/sushi/body/fast_path.py`):**
   - Evaluates incoming commands **before** any LLM router call using pre-compiled `fullmatch` regexes (normalized wake prefix + trailing punctuation; compound/ambiguous prompts fall through to the planner).
   - Covers: quick status (`time`, `date`, `battery`, `system_status`, binary arithmetic), in-process `asyncio` timers, system controls (`mute`, `unmute`, `volume_up/down`, `set_volume`, `lock_screen`), static-allowlisted app launch (`open <alias>` without WMI/Start-Menu scans), and Win32 `EnumWindows` window focus.
   - Mutating fast-path actions log synchronously to SQLite `audit_log` and emit a non-blocking Windows toast notification (avoiding a blocking `3s` sleep inside the fast-path so end-to-end **p99 latency stays `< 50 ms`**).

4. **Unified Execution Broker & Green / Yellow (Amber) / Red Safety Tiers:**
   - Every Tier 0–3 tool executes exclusively through the central Safety Gate (`src/sushi/body/safety.py`) and unified adapters (`src/sushi/body/os_primitives.py`, `cua_mcp.py`, `browser_harness.py`):
     - **Tier 0 (`os_primitives.py` / `cua_mcp.py`):** Deterministic Windows OS/file/clipboard/volume/window tools (`shell=False`).
     - **Tier 1 (CDP Browser Harness — `src/sushi/body/browser_harness.py`):** Attaches strictly to an existing user Chrome/Edge session (`BROWSER_CDP_URL`, e.g., `http://127.0.0.1:9222` or `chrome://inspect/#remote-debugging`) by default (`BrowserCdpUnreachableError` if absent), with an explicit RAM-checked `allow_bounded_headless=True` mode enforcing strict `try/finally` process-tree cleanup so browser RAM never leaks into Sushi.
     - **Tier 2 (Native Desktop UIA & Synthetic Input):** `windows-mcp` (primary UIA tree) + `cua-driver` (synthetic cursor fallback for unlabeled controls), lazy-spawned in Session 1 with `60s` idle reap.
     - **Tier 3 (Cloud Vision Fallback):** Cloud Gemini Vision (`gemini-3.8-flash`) on scaled screenshots only when Tier 1/2 fail.
   - **Safety Tiers:**
     - **Green:** Read-only OS/DOM/UIA/screenshot/status/timer queries → auto-execute.
     - **Yellow / Amber:** Reversible local mutations (allowlisted app launch, window focus, volume, lock screen, workspace-only non-overwrite file/folder create, safe UI scroll/click/type) → logged to `audit_log` + non-blocking toast (fast-path) or `3s` abortable countdown (Tier 1/2 GUI actions).
     - **Red:** Shell/PowerShell/`cmd` execution, non-allowlisted executable launch, file delete/move/overwrite, credential/registry/Task Scheduler/settings changes, browser form submit/purchase/external send/password inputs, and Tier-3 Markdown writes → pauses execution, persists a `pending_approvals` row (`120s` TTL for live desktop actions), pushes the Phase 1A PWA `/ws` `[Approve]`/`[Deny]` card + Windows toast, and **fails closed (`ApprovalTimeoutError` → `deny`)** on timeout.

5. **Double-Clap DSP + Silero VAD → Wispr Flow (`Ctrl+Win+Space`) & Groq Fallback:**
   - **Audio Capture:** `sounddevice` (`int16`, `16 kHz` mono, `512`-sample / `32 ms` blocks).
   - **Double-Clap DSP Gate:** Detects two sharp transients (`peak >= 0.35` normalized AND `peak >= 6x` rolling RMS floor, impulse duration `<= 90 ms`, inter-clap gap `150–700 ms`, `2.0s` cooldown) to reject keyboard typing bursts, thuds, and speech.
   - **Silero VAD ONNX:** `silero_vad.onnx` (`~1.8 MB`) via `onnxruntime` (`intra_op_num_threads=1`, `inter_op_num_threads=1`, zero PyTorch) gates speech (`prob >= 0.5`, `700 ms` silence end, `20s` max).
   - **Dictation Handoff (`VOICE_BACKEND=wispr|groq|handy`):**
     - `wispr` (default): Spawns an **ephemeral on-demand capture pill** (`0 MB` idle RAM, destroyed immediately after submit/cancel), focuses it, and injects `WISPR_HOTKEY` (`Ctrl+Win+Space` via Win32 `SendInput`) for account-independent capture on the active Wispr Flow installation.
     - `groq` (1-line toggle or automatic fallback when Wispr process is absent): Encodes VAD-trimmed PCM to in-memory WAV (`io.BytesIO`, zero `ffmpeg`/disk) and transcribes via Groq `whisper-large-v3`.

## Consequences
- Keeps idle desktop footprint near `~210 MiB` (`<= 384 MB`) while providing full Tier 0–3 automation.
- Guarantees zero silent error swallowing and fail-closed human approval on all destructive or external desktop actions.
- Requires `.env.example` additions (`VOICE_BACKEND`, `WATCHDOG_SOFT_MB`, `WATCHDOG_HARD_MB`, `BROWSER_CDP_URL`, `WISPR_HOTKEY`) accepted alongside existing `SUSHI_*` config aliases.
