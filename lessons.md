# Project Sushi (`sushi`) — Lessons Learned & Pitfall Guardrails

> **Evidence-Gated Entry Contract (Harness² Rule):**
> - Every new entry MUST cite observed proof using: `Observed Failure Trace` → `Root Cause` → `Verified Fix & Regression Test`.
> - **Zero speculative or unverified rules**—if it has not failed in a real run/test, it does not belong here.
> - **Active Budget Cap:** Keep this file `<= 200 lines` and `<= 25 KB`. When exceeded, archive older resolved entries into `docs/lessons_archive.md` while keeping active invariants intact.

This log prevents repeating `sushi-v1-archive` mistakes and blocks deprecated/retired endpoints.

---

## 1. `sushi-v1-archive` Architectural & Code Pitfalls (DO NOT REPEAT)

1. **Baileys WhatsApp Self-Chat Bug & Session Fragility**
   - *What happened:* Unofficial Baileys WhatsApp Web sessions caused self-chat reply loops, frequent QR disconnections, Node sidecar bloat, and WhatsApp account ban risk.
   - *Rule:* Always use the official Meta WhatsApp Business Cloud API (`hermes whatsapp-cloud`) with `X-Hub-Signature-256` verification and `WHATSAPP_ALLOWED_NUMBERS`. Never reintroduce Baileys.

2. **6144 MB Watchdog Cap on Low-RAM Laptops**
   - *What happened:* v1's memory watchdog used a `6144 MB` ceiling, which is useless on an HP EliteBook 840 G2 with ~800 MB free RAM—the OS swapped/froze long before the watchdog fired.
   - *Rule:* Target `<= 384 MB` total RSS and enforce a hard `500 MB` cap in `sushi_watchdog.py`.

3. **ChromaDB + Ollama / Local LLM + OmniParser RAM Exhaustion**
   - *What happened:* Embedding models, ChromaDB HNSW indices, local LLMs (Ollama), and local OmniParser blew past laptop RAM and CPU budgets.
   - *Rule:* Use SQLite + FTS5 + Markdown (`<= 25 MB` RAM) for memory, and Cloud Gemini Vision (`gemini-3.8-flash`) for Tier 3 only. Never add ChromaDB, Ollama, local OmniParser, or Docker Desktop on Windows.

4. **Continuous Webcam MediaPipe Drain**
   - *What happened:* Keeping the webcam open for gesture/presence wake burned CPU and battery continuously.
   - *Rule:* Wake detection is audio-only (`double-clap` DSP + `wakewordlab` Silero VAD ONNX).

5. **Session 0 Windows Service Breaking GUI / Hotkeys / Browser**
   - *What happened:* Running desktop automation inside a Session 0 Windows Service isolated it from Interactive Session 1 windows, UIA trees, Chrome CDP, and Wispr Flow hotkeys.
   - *Rule:* Always run the Local Body in **Windows Interactive Session 1** via Task Scheduler (*"Run only when user is logged on"*).

6. **Duplicated API Routes & Copy-Pasted Glue**
   - *What happened:* v1 accumulated duplicate route handlers and diverging helper copies across files.
   - *Rule:* Single source of truth per module; refactor shared logic immediately.

7. **Silent `except: pass` Swallowing Failures**
   - *What happened:* Bare `except: pass` hid auth failures, stale tokens, and broken OS calls, causing downstream hallucinations.
   - *Rule:* Zero silent `except: pass` anywhere in `src/sushi/` or `scripts/`. Log structured context and surface failures through the 4-stage verification loop & 3-attempt circuit breaker.

---

## 2. Retired / Banned Late-2026 LLM Endpoints (HARD REJECT)

Do **NOT** configure, fallback to, or test against any of these retired/deprecated free tiers:
- **GitHub Models** (retired free endpoint)
- **Groq `llama-3.3-70b-versatile`** (deprecated; use `openai/gpt-oss-120b` or `qwen/qwen3.8-27b`)
- **Gemini `2.0-flash`** (deprecated; use `gemini-3.8-flash` & `gemini-2.5-pro`)
- **Cerebras free tier** (retired)
- **Mistral free API** (retired)

**Verified Allowed Free Stack:** Google AI Studio (`gemini-3.8-flash`, `gemini-2.5-pro`) → Groq (`openai/gpt-oss-120b`, `qwen/qwen3.8-27b`, `whisper-large-v3`) → OpenRouter `:free` → NVIDIA NIM → Cloudflare Workers AI.

---

## 3. Workspace & Tooling Notes

- **Quoted Windows Paths:** Always quote `"D:\Sushi V2"` in PowerShell/CMD/bash because of the space.
- **Read-Only Archive:** Never write to `"D:\sushi-v1-archive"`.
- **No Duplicate Skill Triggers:** `@opengsd/gsd-core` is installed as a global CLI (`gsd-tools` / `gsd-mcp-server`); do not install a duplicate local `.agents/skills/gsd-*` copy when global `gsd-*` skills already exist in `~/.gemini/config/skills/`.
- **Windows Temp SQLite WAL (`-shm`) Cleanup:** On Windows, `subprocess.Popen.terminate()` kills processes abruptly without closing SQLite WAL `-shm` mappings immediately, causing `TemporaryDirectory()` cleanup to raise `PermissionError [WinError 5]`. Always terminate child processes explicitly and pass `TemporaryDirectory(ignore_cleanup_errors=True)` in Windows test/verification harnesses.
- **FastAPI `Annotated[UploadFile, File()]`:** Use `Annotated[UploadFile, File()]` instead of `file: UploadFile = File(...)` to satisfy Ruff `B008` without per-line ignores.

---

## 4. Phase 1A Gate 5 (ACR Security & Mobile PWA Guardrails)

- **Never Parse `UploadFile` / `File()` Before Auth:** FastAPI resolves `File()` multipart parsing before executing the route body, allowing unauthenticated multi-MB uploads to hit temp disk/RAM before `401`. Always check auth + `Content-Length` on `Request` before calling `await request.form(...)`.
- **Reverse-Proxy IP Extraction (`cloudflared` / Tailscale):** Behind a loopback tunnel, leftmost `X-Forwarded-For` values are client-spoofable and break per-IP rate limiting. Prefer `CF-Connecting-IP` or the rightmost `X-Forwarded-For` hop, and cap/LRU-evict in-memory rate-limiter buckets.
- **WebSocket CSWSH & Early Disconnects:** Cookie-authenticated `/ws` endpoints must validate browser `Origin` against `Host`/`X-Forwarded-Host` before `accept()`, timeout pre-auth `receive_text()`, and avoid calling `websocket.close()` after `WebSocketDisconnect`.
- **JSON `null` Fields in LLM/SSE Payloads:** Providers (especially OpenAI/OpenRouter SSE finish chunks) send `"delta": null` or `"content": null`; `dict.get("delta", {})` returns `None` rather than `{}` when the key exists with `null`. Always guard with `isinstance(..., dict)`.
- **iOS Safari & Android Chrome PWA Parity:** SVG-only manifests fail Android WebAPK / iOS `apple-touch-icon` installation (`192x192` + `512x512` PNGs required, with `"any"` and `"maskable"` in separate entries); `black-translucent` + `viewport-fit=cover` needs `env(safe-area-inset-top)` padding; and `new MediaRecorder(stream)` without forced `mimeType` avoids `NotSupportedError` when `isTypeSupported` misses.

---

## 5. Phase 1B Gate 3 (Hybrid Relay Engineering Review Guardrails)

- **Pure ASGI Middleware Over `BaseHTTPMiddleware`:** Starlette `BaseHTTPMiddleware` does not reliably guard WebSocket upgrades or SSE streams. `OriginAuthMiddleware` MUST be raw ASGI (`scope["type"] in ("http", "websocket")`) so unauthenticated hits to `wss://<TAILSCALE_HOSTNAME>/ws` cannot bypass `SUSHI_RELAY_SECRET` verification.
- **Worker → Tailscale Funnel WebSocket `Origin`:** Proxying `/ws` from `https://<worker>` through Tailscale Funnel rewrites `Host` to `<TAILSCALE_HOSTNAME>`. `is_allowed_ws_origin` must allow `urlparse(config.relay_url).netloc` in `SUSHI_MODE=hybrid` (only after `OriginAuthMiddleware` verifies the Worker HMAC signature).
- **SQLite Idempotency Before Worker Ack:** `WakeDrainWorker` must commit `processed_relay_events(idempotency_key PRIMARY KEY)` inside SQLite **before** calling `POST /api/relay/ack` so flaky Wi-Fi ack failures never cause duplicate execution on the next `30s` tick.

---

## 6. Phase 1B Gate 4 (Cloudflare Worker & Hybrid Relay Implementation Notes)

- **`wrangler@4` Peer Dependency & `D1PreparedStatement.raw()` Overloads:** `@cloudflare/workers-types` v5 (`^5.20261127.1`) is required by current `wrangler` and defines `raw()` with overloaded `columnNames?: boolean` signatures. Any D1 test mock must implement both overloads cleanly without `any`.
- **Graphify Query Cache Directory:** `graphify query` writes `docs/codebase-map/cache/last_query_stamp`; `.gitignore` must ignore `docs/codebase-map/cache/` alongside `docs/codebase-map/.cache/` so `git status` stays clean.

---

## 7. Phase 1B Gate 5–6 (Live Cloudflare Worker, Tailscale Funnel & Sleep/Wake Findings)

- **Worker Header API Keys & Sanitized Errors:** Never pass LLM/STT API keys in URL query strings or leak raw upstream error bodies to PWA clients. Pass keys in request headers and return sanitized error tags while logging structured error context on the Worker.
- **Catch-All Auth & Concurrent Lockout on Worker:** Every non-public Worker route must pass through catch-all auth, and login/lockout checks must guard against concurrent brute-force races and D1 parameter/chunking limits.
- **Tailscale Funnel + Sleep/Wake Offline Queue:** When the laptop sleeps, Tailscale Funnel becomes unreachable and the Worker transitions cleanly to D1-backed sleep-chat + offline action queuing. On wake, `WakeDrainWorker` drains queued events in strict FIFO order, committing `processed_relay_events` in SQLite before calling `POST /api/relay/ack` so flaky acks never cause duplicate execution.

---

## 8. Phase 2 Gate 3 (Windows Body & Voice Engineering Review Guardrails)

- **`silero-vad` PyPI Package vs. Pure ONNX Runtime:** Installing `silero-vad` directly pulls `torch`/`torchaudio` (~500+ MB disk, blowing RAM). Use `onnxruntime` (`intra_op_num_threads=1`, `inter_op_num_threads=1`) + `numpy` + standalone `silero_vad.onnx` (`~1.8 MB`) to stay around `~45 MiB` total audio wake RSS.
- **Browser CDP Silent Chromium Fallback Trap:** `browser-use --cli-mcp` silently launches a fresh temp Chromium (`~250–400 MB`) if Chrome/Edge CDP isn't listening. `BrowserHarness` must default to strict attach-only (`BrowserCdpUnreachableError`), allowing bounded headless only via explicit opt-in after verifying RSS headroom and enforcing `try/finally` process-tree cleanup.
- **Outer-Process Watchdog Supervisor:** Running `watchdog.py` inside the monitored FastAPI process cannot recover from an OOM deadlock. `WatchdogSupervisor` runs as a `< 25 MiB` outer process polling the `sushi start` tree every `5s` (`384 MB` soft reap, `500 MB` x2 consecutive hard kill + `ntfy` Priority 5 + bounded backoff).
- **Windows-Only Package Markers:** Packages like `pycaw` and `comtypes` must use `; sys_platform == 'win32'` in `pyproject.toml` so the Linux `azure-eastasia` dev workbench stays syncable.

---

## 9. Phase 2 Gate 4B (Cua/MCP, CDP Browser, Voice Wake & Coverage Verification Notes)

- **`pytest-cov` Submodule Import with `numpy` on Python 3.14:** Passing a leaf submodule path like `--cov=sushi.voice.clap_vad` pre-imports `numpy` before pytest collection and triggers `ImportError: cannot load module more than once per process`. Target the package (`--cov=sushi.voice`) instead.
- **`pytest-cov` `cov-fail-under` Exit Code vs. Output:** In `pytest-cov` 7.1.0 + `pytest` 9.2.0, `pytest -q` can print `FAIL Required test coverage of 85% not reached` while still returning `0` under certain modes; verification wrappers (`scripts/verify_phase2.py`) should explicitly check both `returncode != 0` and `"FAIL Required test coverage"` in captured output.
- **`onnxruntime` & `sounddevice` Missing `py.typed`:** Neither `onnxruntime` nor `sounddevice` ships `py.typed`; list them under `[[tool.mypy.overrides]]` (`ignore_missing_imports = true`) in `pyproject.toml` while keeping `numpy` strictly typed.

---

## 10. Phase 2 Gate 5 (ACR Security, Win64 ABI, AnyIO & Watchdog Guardrails)

- **Win64 `SendInput` `INPUT` Union Size (`40` Bytes):** Declaring only `KEYBDINPUT` inside `_INPUT_UNION` makes `ctypes.sizeof(_INPUT) == 32` instead of `40` on 64-bit Windows (since `MOUSEINPUT` is 32 bytes), causing `user32.SendInput` to fail with `ERROR_INVALID_PARAMETER`; always include `MOUSEINPUT` + `HARDWAREINPUT` in the union and set `KEYEVENTF_EXTENDEDKEY` on `VK_LWIN`/`VK_RWIN`.
- **AnyIO `TaskGroup` Cancel-Scope Affinity in MCP `stdio_client`:** `mcp.client.stdio.stdio_client` enters an `anyio.create_task_group()` internally; calling `AsyncExitStack.aclose()` from another asyncio task (`reap_idle()`) raises `RuntimeError: Attempted to exit cancel scope in a different task` and leaks child processes. Host stdio MCP sessions inside a single dedicated owner `asyncio.Task`.
- **Windows `shutil.which` CWD Hijack & COM Release Order:** `shutil.which("foo.exe")` on Windows prepends `os.curdir` (`.`) unless a directory-qualified path is passed; resolve executables per sanitized absolute `PATH` directory excluding `cwd`. For `comtypes` COM pointers, release local references (`endpoint = None`) **before** `CoUninitialize()` in `finally:`.
- **Regex `\b` Token Normalization & Dual Raw/Split Matching:** Word-boundary `\b...\b` regexes miss snake_case (`user_password`, `btn_send`) and camelCase (`DeleteUser`, `requestSubmit`), while camelCase splitting breaks compound words (`PowerShell` → `Power Shell`). Always match against both raw and token-split forms, and enforce explicit `http`/`https` scheme checks on browser `goto_url`.
- **Lazy Package `__init__.py` for `< 25 MiB` Outer Watchdog:** Eagerly importing peer modules (`safety.py`, `MemoryStore`, `httpx`) in `sushi/body/__init__.py` inflates `sushi watchdog` RSS to `35 MB`; use PEP 562 `__getattr__` lazy exports so `watchdog` starts well under `25 MiB`.
- **Synthetic WAV Fixtures vs. Real Laptop Mic AGC/DSP:** Synthetic WAV fixtures pass unit tests cleanly, but real laptop microphones (e.g., HP EliteBook Windows Session 1) apply hardware AGC and noise suppression that attenuate/clip sharp transients; live threshold calibration (`peak_min`, `rms_ratio`, `max_duration_ms`) is required during hardware polish.

---

## 11. Phase 2 Gate 6 (Live Windows Session 1 Smoke Hotfixes)

- **Never Await `SafetyGate` Red Cards Inline Inside `/ws` Receive Loop:** Running `_stream_chat_turn` synchronously inside `while True: raw_text = await websocket.receive_text()` deadlocks the connection—`SafetyGate` emits `approval_request` and suspends on `asyncio.Event`, while the user's `approval_response` on the same WebSocket can never be read until the 120s timeout expires. Dispatch `user_message` turns as tracked background `asyncio.Task`s with per-socket `asyncio.Lock` around `send_json()`.
- **Real Laptop Mic Double-Clap Thresholds & Sample-Rate Fallback:** Synthetic WAV claps (`peak=0.8`, `30ms`, `16 kHz`) mask real HP EliteBook Realtek mic physics (Windows AGC/noise suppression + room reverb yield `peak ~0.10-0.25`, `~100ms` tail, `44100/48000 Hz` native rate). Use `CLAP_PEAK_MIN=0.08`, `CLAP_RMS_RATIO=5.0`, `CLAP_MAX_DURATION_MS=140.0`, median noise floor, proportional tail threshold, and automatic `44100/48000 -> 16000 Hz` resampling, plus `SUSHI_WAKE_ENABLED` wired into `create_app()` lifespan (`VoiceWakeWorker`) and `sushi mic-test` for live threshold verification.

---

## 12. Phase 3 Gate 4A (4-Stage Cross-Model Verification Loop)

- **Loopback `httpx.Client` Under Sandbox `HTTP_PROXY`:** When `http_proxy`/`https_proxy` is set in the shell environment without `no_proxy=127.0.0.1,localhost`, `httpx.Client` routes local `127.0.0.1` health checks in `scripts/verify_phase2.py` through the proxy (`400 Direct IP access is not allowed`). Always set `NO_PROXY=127.0.0.1,localhost` when running loopback integration scripts behind a proxy, and use `MockTransport` or `trust_env=False` in new loopback test clients.

---

## 13. Phase 3 Gate 4B (Antigravity CLI Bridge & Verification Gate)

- **Porcelain Status Leading Space Preservation:** Calling `.strip()` on the full `git status --porcelain` string eats the leading space on line 1 (e.g., `" M file.py"` → `"M file.py"`), corrupting `line[3:]` path slicing. Always split lines first (`splitlines()`) without stripping the overall output.
- **Symlink Tests on Windows Without Developer Mode:** `os.symlink()` raises `OSError` for unprivileged Windows users; keep traversal/outside-path assertions in an always-run test and test symlink escape cleanly with an `OSError` fallback mock on `Path.resolve` so security assertions never skip silently on Windows.

---

## 14. Phase 3 Gate 5 (ACR Hardening & Verification Lessons)

- **Cross-Provider Critic & Evidence Fence Enforcement:** Stage 3 `CrossModelCritic` must strictly enforce non-Gemini provider independence and wrap untrusted stdout/stderr/DOM/Antigravity logs in per-run nonce-delimited `<untrusted_evidence>` tags; never allow same-provider fallback or un-fenced evidence injection.
- **Bridge `agy` Resolution, Flag Hygiene & OOM Bounds:** Resolve `agy` via sanitized `PATH` (no `cwd` hijack), block forbidden flags (`--mode auto`, `--dangerously-skip-permissions`), enforce workspace path jail + clean-tree guards, and preflight `process_tree_rss_mb` headroom (`SUSHI_AGY_MIN_FREE_MB=150`) with `kill_proc_tree` in `try/finally`.
- **Loopback `httpx` Proxy Bypass & Test Client Cleanup:** Set `trust_env=False` on loopback `httpx.Client` health checks (and `NO_PROXY=127.0.0.1,localhost` in Windows verification runs) so sandbox `HTTP_PROXY`/`schannel` settings do not intercept `127.0.0.1`, and close async clients/subprocesses deterministically to avoid test races.

---

## 15. Phase 3 Gate 5A/5B (Antigravity Bridge & Verification Hardening)

- **Windows Device/UNC/ADS Path & Quoted Porcelain Bypass:** `Observed Failure Trace:` Windows device names (`CON`, `NUL`), UNC roots (`\\server\share`), Alternate Data Streams (`file.txt:stream`), trailing dots, and octal-quoted `git status --porcelain` paths bypassed naive `Path.resolve()` jail checks. `Root Cause:` `Path.resolve()` does not strip ADS/trailing-dot aliases or unquote C-escaped porcelain filenames. `Verified Fix:` Hardened `safety_guard.py` (`41cca9f`) with explicit device/UNC/ADS/trailing-dot rejection and porcelain unquoting, verified by `test_antigravity_safety_guard.py`.
- **Headless `agy` Soft-Denial Trap & API-Key Auth:** `Observed Failure Trace:` Headless `agy` invocations could exit `0` while returning soft-denial/auth-prompt text or leaking parent env vars. `Root Cause:` Exit-code-only checks missed semantic denial in NDJSON output, and un-scrubbed env inherited ambient tokens. `Verified Fix:` Enforced API-key auth, scrubbed subprocess env, and added soft-denial detection (`15505dd`) + `--conversation` resume/usage telemetry (`549be9e`), verified by `test_antigravity_bridge.py`.
- **Lock Timeout Sleep Flakiness in Bridge Tests:** `Observed Failure Trace:` Fixed `asyncio.sleep()` in bridge lock-timeout tests risked timing races under load. `Root Cause:` Wall-clock sleep instead of deterministic synchronization. `Verified Fix:` Replaced sleep with deterministic `asyncio.Event` wait (`97b4e62`), verified by `test_bridge_lock_timeout_race_aclose_order_and_backend_headroom_serialization`.

---

## 16. Wave 3 ACR Hardening (Cache Prefix, Ergo Quota, Snapshots & Delete Gate)

- **Prompt-Cache Prefix & Role Normalization:** `Observed Failure Trace:` Mid-history `role="system"` turns leaked into Gemini `systemInstruction`, `compact_retry_traces()` emitted bare `role="tool"` summaries, and `set`/`Path` in `dynamic_state` raised `TypeError`. `Root Cause:` `_build_gemini_body()` hoisted every `system` message, and `compact_retry_traces()` omitted `role="user"` normalization. `Verified Fix:` Restricted `systemInstruction` to leading `system` turns, downgraded mid-history `system`/`tool` turns, normalized compacted summaries to `role="user"`, and added `_json_default`, verified by `test_memory.py` & `test_router.py`.
- **Ergo Multimodal & Quota Bypass Hardening:** `Observed Failure Trace:` Embedded `image_url`/`data:image/` payloads without `has_image=True`, large input prompts, concurrent `asyncio.gather` bursts, unparseable `usage` dicts, and `stream().aclose()`/`MidStreamError` slipped into or bypassed `bedrock_daily_usd_cap`. `Root Cause:` Flag-only capability checks, post-hoc spend checks without in-flight reservation, and missing `try/finally` stream billing. `Verified Fix:` Added content modality inspection + `_build_request()` guard, pre-flight input cost + `_bedrock_inflight_usd` reservation, heuristic usage fallback, and `finally:` stream billing, verified by `test_router.py` & `test_config.py`.
- **Snapshot Integrity, Symlink/Junction Guards & WS Error Scope:** `Observed Failure Trace:` Byte-slicing multibyte UTF-8 JSON corrupted snapshots, `os.symlink()` hijacked `snapshot_*.json`, `reap_idle()` skipped cleanup when `_ws is None`, and `app.py` caught `RuntimeError` across `_stream_chat_turn` swallowing internal errors. `Root Cause:` Fixed char slicing, missing `O_EXCL`/symlink/junction checks and temp-dir check in `reap_idle()`, and overbroad `except (WebSocketDisconnect, RuntimeError)`. `Verified Fix:` Binary-searched UTF-8 JSON cap + `O_EXCL`/junction checks, expanded `reap_idle()`, and scoped WS send handling with redacted `turn_execution_error`, verified by `test_browser_harness.py` & `test_server.py`.
- **Relative Path Traversal, NTFS Junctions & Tier-0 Reversibility:** `Observed Failure Trace:` `notes/../config/app.yaml` bypassed `PROTECTED_PATH_BLOCKED`, NTFS junctions bypassed `is_symlink()`, unknown Tier-0 tools returned `is_reversible_action() == True`, and fail-closed `is_reversible_action()` initially stalled clean `antigravity_accept_edits` at Red. `Root Cause:` Stripping `..` without collapsing hops, missing `os.path.isjunction`, and missing clean `antigravity_accept_edits` branch. `Verified Fix:` Collapsed `.`/`..` segments, checked `os.path.isjunction`, fail-closed unknown Tier-0 tools while keeping clean `antigravity_*` at `GREEN`/`YELLOW`, and expanded natural/extensionless workspace delete matching, verified by `test_safety_and_os_primitives.py`, `test_fast_path.py`, and `test_antigravity_bridge.py`.

---

## 17. Combined Delta Pass (Harness, Bridge Pipe/Retry & Wave 3 Edge Hardening)

- **Hook Relative Traversal & Archive Redirection Bypass:** `Observed Failure Trace:` `write_file` to `tests/../config/SOUL.md`, `open(id_rsa)`, and `echo > D:\sushi-v1-archive\leak.txt` exited `0` in `block_secrets.py`. `Root Cause:` Splitting paths on `/` without collapsing `..`, omitting `()[]{}` word-boundaries in `SENSITIVE_PATTERNS`, and omitting copy/redirection operators in `_DESTRUCTIVE_CMD_RE`. `Verified Fix:` Resolved/collapsed relative paths against `REPO_ROOT`, unified bracket boundaries, and added `_ARCHIVE_REDIRECT_RE` + copy/new-item verbs (`67f7a9e`), verified by `test_harness_hooks.py`.
- **`AgyCliBackend` Stdin Pipe `OSError` & Oversized `json` Retry Crash:** `Observed Failure Trace:` Early child exit during `stdin.drain()` raised `TaskGroup` `ExceptionGroup` masking `BRIDGE_SOFT_DENIAL`, and >20KB `repair_prompt` without `conversation_id` under `output_format="json"` raised `BridgeSafetyError`. `Root Cause:` Uncaught `OSError` in `_feed_stdin` and fixed `request.output_format` on retry. `Verified Fix:` Handled pipe `OSError` (re-raising `TimeoutError`) with `finally: proc.stdin.close()` and switched >20KB retry requests to `stream-json` (`67f7a9e`), verified by `test_antigravity_bridge.py`.
- **Trailing Assistant Retry Chatter & Vague Delete Fillers:** `Observed Failure Trace:` `compact_retry_traces()` kept middle assistant retries when preceded by a `tool` turn, and `"delete this file please"` triggered a 120s Red `SafetyGate` for filename `'please'`. `Root Cause:` `retry_cutoff_idx` ignored `retry_indices[-1]` whenever `last_tool_idx >= 0`, and lazy `(.+?)` consumed filler/preposition words when unquoted. `Verified Fix:` Used `max(last_tool_idx, retry_indices[-1])` (`67f7a9e`) and rejected unquoted vague nouns/`from|in workspace` fillers (`67f7a9e`), verified by `test_memory.py` & `test_fast_path.py`.

---

## 18. Phase 4 Gate 4A–4B (CSWSH Merge, Idempotent Approvals & Mic Calibration)

- **Worktree Branch CSWSH Origin Mismatch:** `Observed Failure Trace:` Cookie-authenticated `/ws` connects in `test_phase4_stability.py` failed with `WebSocketDisconnect(code=4403)` after merging `worker-security` and `worker-soak`. `Root Cause:` `worker-soak` branched before `worker-security` enforced `Origin` on cookie-authenticated `/ws` upgrades. `Verified Fix:` Added `headers={"Origin": "http://testserver"}` to cookie-authenticated `/ws` tests (`47509eb`), verified by `test_phase4_stability.py`.
- **Idempotent `resolve_approval()` & PWA Expiry UX:** `Observed Failure Trace:` Duplicate `POST /api/approvals/{id}` returned `200` with existing `status="denied"`, and `app.js` lacked `/api/approvals` boot hydration and fail-closed expired card state. `Root Cause:` `resolve_approval()` returns non-pending rows idempotently (`memory.py`), while `app.js` removed expired cards without surfacing fail-closed status. `Verified Fix:` Wired `SUSHI_APPROVAL_TTL_S`, boot/WS-open `/api/approvals` hydration, live countdown, and `EXPIRED — FAIL-CLOSED (Not Executed)` UI (`7affd46`), verified by `test_pwa_approvals_e2e.py` & `/browser` E2E.
- **Native Mic Sample-Rate Order & No-Mic Re-Probe:** `Observed Failure Trace:` `select_input_stream_params()` probed `16000 Hz` ahead of `default_samplerate` (`44100/48000 Hz`) without `resolved_device`, and `VoiceWakeWorker` exited permanently on `AudioDeviceUnavailableError`. `Root Cause:` Candidate list prioritized `target_rate` first, and `_run_thread()` terminated on missing mic. `Verified Fix:` Probed `default_sr` first with `resolved_device`, added bounded-backoff re-probe loop & `.env` recommendations in `sushi mic-test` (`744d795`), verified by `test_voice_wake.py`.

---

## 19. Phase 4 Gate 5A/5B (Uvicorn Access Tuple & Relay CSRF)

- **`uvicorn.access` `record.args` Tuple Preservation:** `Observed Failure Trace:` `SecretRedactionFilter.filter()` broke `uvicorn.access` `%`-formatting when `record.args` was not preserved as a `tuple`. `Root Cause:` `uvicorn.access` passes a 5-tuple `(client_addr, method, full_path, http_version, status_code)` for `%s`/`%d` formatting. `Verified Fix:` Preserved `tuple` type when redacting `record.args` (`2d06c55`).
- **Relay WS `Origin`/Scheme & POST CSRF Enforcement:** `Observed Failure Trace:` Cross-origin WS upgrades or `POST` requests without matching `Origin`/`Referer` could bypass Worker-side CSRF checks. `Root Cause:` Missing uniform `Origin`/scheme and `POST` CSRF validation in `relay/`. `Verified Fix:` Enforced WS `Origin`/scheme and `POST` CSRF checks (`7c1ef99`).
