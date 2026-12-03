# Project Sushi (`sushi`) — Archived Phase 1A–2 Lessons

Resolved Phase 1A–2 engineering and review notes archived from [lessons.md](../lessons.md) to keep the active lessons log within the `<= 200` lines / `<= 25 KB` budget.

---

## Phase 1A Gate 5 (ACR Security & Mobile PWA Guardrails)

- **Never Parse `UploadFile` / `File()` Before Auth:** FastAPI resolves `File()` multipart parsing before executing the route body, allowing unauthenticated multi-MB uploads to hit temp disk/RAM before `401`. Always check auth + `Content-Length` on `Request` before calling `await request.form(...)`.
- **Reverse-Proxy IP Extraction (`cloudflared` / Tailscale):** Behind a loopback tunnel, leftmost `X-Forwarded-For` values are client-spoofable and break per-IP rate limiting. Prefer `CF-Connecting-IP` or the rightmost `X-Forwarded-For` hop, and cap/LRU-evict in-memory rate-limiter buckets.
- **WebSocket CSWSH & Early Disconnects:** Cookie-authenticated `/ws` endpoints must validate browser `Origin` against `Host`/`X-Forwarded-Host` before `accept()`, timeout pre-auth `receive_text()`, and avoid calling `websocket.close()` after `WebSocketDisconnect`.
- **JSON `null` Fields in LLM/SSE Payloads:** Providers (especially OpenAI/OpenRouter SSE finish chunks) send `"delta": null` or `"content": null`; `dict.get("delta", {})` returns `None` rather than `{}` when the key exists with `null`. Always guard with `isinstance(..., dict)`.
- **iOS Safari & Android Chrome PWA Parity:** SVG-only manifests fail Android WebAPK / iOS `apple-touch-icon` installation (`192x192` + `512x512` PNGs required, with `"any"` and `"maskable"` in separate entries); `black-translucent` + `viewport-fit=cover` needs `env(safe-area-inset-top)` padding; and `new MediaRecorder(stream)` without forced `mimeType` avoids `NotSupportedError` when `isTypeSupported` misses.

---

## Phase 1B Gate 3 (Hybrid Relay Engineering Review Guardrails)

- **Pure ASGI Middleware Over `BaseHTTPMiddleware`:** Starlette `BaseHTTPMiddleware` does not reliably guard WebSocket upgrades or SSE streams. `OriginAuthMiddleware` MUST be raw ASGI (`scope["type"] in ("http", "websocket")`) so unauthenticated hits to `wss://<TAILSCALE_HOSTNAME>/ws` cannot bypass `SUSHI_RELAY_SECRET` verification.
- **Worker → Tailscale Funnel WebSocket `Origin`:** Proxying `/ws` from `https://<worker>` through Tailscale Funnel rewrites `Host` to `<TAILSCALE_HOSTNAME>`. `is_allowed_ws_origin` must allow `urlparse(config.relay_url).netloc` in `SUSHI_MODE=hybrid` (only after `OriginAuthMiddleware` verifies the Worker HMAC signature).
- **SQLite Idempotency Before Worker Ack:** `WakeDrainWorker` must commit `processed_relay_events(idempotency_key PRIMARY KEY)` inside SQLite **before** calling `POST /api/relay/ack` so flaky Wi-Fi ack failures never cause duplicate execution on the next `30s` tick.

---

## Phase 1B Gate 4 (Cloudflare Worker & Hybrid Relay Implementation Notes)

- **`wrangler@4` Peer Dependency & `D1PreparedStatement.raw()` Overloads:** `@cloudflare/workers-types` v5 (`^5.20261127.1`) is required by current `wrangler` and defines `raw()` with overloaded `columnNames?: boolean` signatures. Any D1 test mock must implement both overloads cleanly without `any`.
- **Graphify Query Cache Directory:** `graphify query` writes `docs/codebase-map/cache/last_query_stamp`; `.gitignore` must ignore `docs/codebase-map/cache/` alongside `docs/codebase-map/.cache/` so `git status` stays clean.

---

## Phase 1B Gate 5–6 (Live Cloudflare Worker, Tailscale Funnel & Sleep/Wake Findings)

- **Worker Header API Keys & Sanitized Errors:** Never pass LLM/STT API keys in URL query strings or leak raw upstream error bodies to PWA clients. Pass keys in request headers and return sanitized error tags while logging structured error context on the Worker.
- **Catch-All Auth & Concurrent Lockout on Worker:** Every non-public Worker route must pass through catch-all auth, and login/lockout checks must guard against concurrent brute-force races and D1 parameter/chunking limits.
- **Tailscale Funnel + Sleep/Wake Offline Queue:** When the laptop sleeps, Tailscale Funnel becomes unreachable and the Worker transitions cleanly to D1-backed sleep-chat + offline action queuing. On wake, `WakeDrainWorker` drains queued events in strict FIFO order, committing `processed_relay_events` in SQLite before calling `POST /api/relay/ack` so flaky acks never cause duplicate execution.

---

## Phase 2 Gate 3 (Windows Body & Voice Engineering Review Guardrails)

- **`silero-vad` PyPI Package vs. Pure ONNX Runtime:** Installing `silero-vad` directly pulls `torch`/`torchaudio` (~500+ MB disk, blowing RAM). Use `onnxruntime` (`intra_op_num_threads=1`, `inter_op_num_threads=1`) + `numpy` + standalone `silero_vad.onnx` (`~1.8 MB`) to stay around `~45 MiB` total audio wake RSS.
- **Browser CDP Silent Chromium Fallback Trap:** `browser-use --cli-mcp` silently launches a fresh temp Chromium (`~250–400 MB`) if Chrome/Edge CDP isn't listening. `BrowserHarness` must default to strict attach-only (`BrowserCdpUnreachableError`), allowing bounded headless only via explicit opt-in after verifying RSS headroom and enforcing `try/finally` process-tree cleanup.
- **Outer-Process Watchdog Supervisor:** Running `watchdog.py` inside the monitored FastAPI process cannot recover from an OOM deadlock. `WatchdogSupervisor` runs as a `< 25 MiB` outer process polling the `sushi start` tree every `5s` (`384 MB` soft reap, `500 MB` x2 consecutive hard kill + `ntfy` Priority 5 + bounded backoff).
- **Windows-Only Package Markers:** Packages like `pycaw` and `comtypes` must use `; sys_platform == 'win32'` in `pyproject.toml` so the Linux `azure-eastasia` dev workbench stays syncable.

---

## Phase 2 Gate 4B (Cua/MCP, CDP Browser, Voice Wake & Coverage Verification Notes)

- **`pytest-cov` Submodule Import with `numpy` on Python 3.14:** Passing a leaf submodule path like `--cov=sushi.voice.clap_vad` pre-imports `numpy` before pytest collection and triggers `ImportError: cannot load module more than once per process`. Target the package (`--cov=sushi.voice`) instead.
- **`pytest-cov` `cov-fail-under` Exit Code vs. Output:** In `pytest-cov` 7.1.0 + `pytest` 9.2.0, `pytest -q` can print `FAIL Required test coverage of 85% not reached` while still returning `0` under certain modes; verification wrappers (`scripts/verify_phase2.py`) should explicitly check both `returncode != 0` and `"FAIL Required test coverage"` in captured output.
- **`onnxruntime` & `sounddevice` Missing `py.typed`:** Neither `onnxruntime` nor `sounddevice` ships `py.typed`; list them under `[[tool.mypy.overrides]]` (`ignore_missing_imports = true`) in `pyproject.toml` while keeping `numpy` strictly typed.

---

## Phase 2 Gate 5 (ACR Security, Win64 ABI, AnyIO & Watchdog Guardrails)

- **Win64 `SendInput` `INPUT` Union Size (`40` Bytes):** Declaring only `KEYBDINPUT` inside `_INPUT_UNION` makes `ctypes.sizeof(_INPUT) == 32` instead of `40` on 64-bit Windows (since `MOUSEINPUT` is 32 bytes), causing `user32.SendInput` to fail with `ERROR_INVALID_PARAMETER`; always include `MOUSEINPUT` + `HARDWAREINPUT` in the union and set `KEYEVENTF_EXTENDEDKEY` on `VK_LWIN`/`VK_RWIN`.
- **AnyIO `TaskGroup` Cancel-Scope Affinity in MCP `stdio_client`:** `mcp.client.stdio.stdio_client` enters an `anyio.create_task_group()` internally; calling `AsyncExitStack.aclose()` from another asyncio task (`reap_idle()`) raises `RuntimeError: Attempted to exit cancel scope in a different task` and leaks child processes. Host stdio MCP sessions inside a single dedicated owner `asyncio.Task`.
- **Windows `shutil.which` CWD Hijack & COM Release Order:** `shutil.which("foo.exe")` on Windows prepends `os.curdir` (`.`) unless a directory-qualified path is passed; resolve executables per sanitized absolute `PATH` directory excluding `cwd`. For `comtypes` COM pointers, release local references (`endpoint = None`) **before** `CoUninitialize()` in `finally:`.
- **Regex `\b` Token Normalization & Dual Raw/Split Matching:** Word-boundary `\b...\b` regexes miss snake_case (`user_password`, `btn_send`) and camelCase (`DeleteUser`, `requestSubmit`), while camelCase splitting breaks compound words (`PowerShell` → `Power Shell`). Always match against both raw and token-split forms, and enforce explicit `http`/`https` scheme checks on browser `goto_url`.
- **Lazy Package `__init__.py` for `< 25 MiB` Outer Watchdog:** Eagerly importing peer modules (`safety.py`, `MemoryStore`, `httpx`) in `sushi/body/__init__.py` inflates `sushi watchdog` RSS to `35 MB`; use PEP 562 `__getattr__` lazy exports so `watchdog` starts well under `25 MiB`.
- **Synthetic WAV Fixtures vs. Real Laptop Mic AGC/DSP:** Synthetic WAV fixtures pass unit tests cleanly, but real laptop microphones (e.g., HP EliteBook Windows Session 1) apply hardware AGC and noise suppression that attenuate/clip sharp transients; live threshold calibration (`peak_min`, `rms_ratio`, `max_duration_ms`) is required during hardware polish.

---

## Phase 2 Gate 6 (Live Windows Session 1 Smoke Hotfixes)

- **Never Await `SafetyGate` Red Cards Inline Inside `/ws` Receive Loop:** Running `_stream_chat_turn` synchronously inside `while True: raw_text = await websocket.receive_text()` deadlocks the connection—`SafetyGate` emits `approval_request` and suspends on `asyncio.Event`, while the user's `approval_response` on the same WebSocket can never be read until the 120s timeout expires. Dispatch `user_message` turns as tracked background `asyncio.Task`s with per-socket `asyncio.Lock` around `send_json()`.
- **Real Laptop Mic Double-Clap Thresholds & Sample-Rate Fallback:** Synthetic WAV claps (`peak=0.8`, `30ms`, `16 kHz`) mask real HP EliteBook Realtek mic physics (Windows AGC/noise suppression + room reverb yield `peak ~0.10-0.25`, `~100ms` tail, `44100/48000 Hz` native rate). Use `CLAP_PEAK_MIN=0.08`, `CLAP_RMS_RATIO=5.0`, `CLAP_MAX_DURATION_MS=140.0`, median noise floor, proportional tail threshold, and automatic `44100/48000 -> 16000 Hz` resampling, plus `SUSHI_WAKE_ENABLED` wired into `create_app()` lifespan (`VoiceWakeWorker`) and `sushi mic-test` for live threshold verification.

---

## Phase 3–4 Resolved Lessons (Archived from `lessons.md`)

- **Loopback `httpx.Client` Under Sandbox `HTTP_PROXY`:** Always set `NO_PROXY=127.0.0.1,localhost` and `trust_env=False` on loopback test/health clients so sandbox proxies never intercept `127.0.0.1`.
- **Porcelain Status & Windows Symlink Guards:** Never `.strip()` full `git status --porcelain` output before `line[3:]` slicing (`splitlines()` first), and test symlink escape with `OSError` fallback mocks alongside traversal tests on unprivileged Windows.
- **Cross-Provider Critic, `agy` Resolution & Windows Path Jail (`41cca9f`, `15505dd`, `549be9e`, `97b4e62`):** Strictly enforce `generator != critic` + nonce `<untrusted_evidence>` fences; resolve `agy` on sanitized `PATH` (no `cwd` hijack); reject Windows `CON`/`NUL`/UNC/ADS/`:` /trailing-dot paths & unquote C-escaped porcelain names; detect soft denials on exit `0` + scrub env; replace sleep-based lock tests with `asyncio.Event`.
- **Wave 3 ACR & Delta Hardening (`67f7a9e`):** Hoist only leading `system` turns in Gemini `systemInstruction`, downgrade mid-history `system`/`tool` turns, enforce pre-flight + concurrent `_bedrock_inflight_usd` + `finally:` stream billing on Ergo, binary-search UTF-8 snapshot caps + `O_EXCL`/junction checks, collapse `.`/`..` against `PROTECTED_PATH_PREFIXES`, handle `AgyCliBackend` stdin `OSError` + >20 KB `stream-json` retry, and block vague unquoted delete fillers.
- **Phase 4 CSWSH, Approvals, Mic Calibration & Uvicorn Redaction (`47509eb`, `7affd46`, `744d795`, `2d06c55`, `7c1ef99`):** Include `Origin` on cookie-authenticated `/ws` tests; keep `resolve_approval()` idempotent with PWA `/api/approvals` hydration & fail-closed expiry UX; probe `default_samplerate` first with `resolved_device` + bounded re-probe backoff; preserve `tuple` in `SecretRedactionFilter` for `uvicorn.access`; enforce WS `Origin`/scheme and `POST` CSRF in `relay/`.
