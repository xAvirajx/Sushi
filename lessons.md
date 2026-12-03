# Project Sushi (`sushi`) — Lessons Learned & Pitfall Guardrails

> **Evidence-Gated Entry Contract (Harness² Rule):**
> - Every new entry MUST cite observed proof using: `Observed Failure Trace` → `Root Cause` → `Verified Fix & Regression Test`.
> - **Zero speculative or unverified rules**—if it has not failed in a real run/test, it does not belong here.
> - **Active Budget Cap:** Keep this file `<= 200 lines` and `<= 25 KB`. When exceeded, archive older resolved entries into `docs/lessons_archive.md` while keeping active invariants intact.

This log prevents repeating `sushi-v1-archive` mistakes and blocks deprecated/retired endpoints. Resolved Phase 1A–2 notes are archived in [docs/lessons_archive.md](docs/lessons_archive.md).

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

## 4. Phase 3 Gate 4A (4-Stage Cross-Model Verification Loop)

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

---

## 20. Phase 5 Gate 4B (`AgySdkBackend` RSS Gate & Batch Worktree Hygiene)

- **`google-antigravity==0.1.24` Idle RSS & Proxy Sensitivity:** `Observed Failure Trace:` Importing `google-antigravity==0.1.24` added `+42.95 MB` idle RSS (`37.33 MB -> 80.27 MB`, `1,947.97 ms` import, `40.8 MiB` wheel) tripping `SDK_RSS_GATE_FAILED` (`> 20 MB` idle delta), and `local_connection.py` failed loopback WS connect (`HTTP 400`) when `HTTP_PROXY` was present. `Root Cause:` Eager import of `google-genai`/`protobuf`/`opentelemetry`/`localharness` plus proxy-unaware `websockets.connect()`. `Verified Fix:` Locked `AgyCliBackend` (`0.00 MB` idle) as permanent default (`SUSHI_AGY_BACKEND=cli`) in `docs/adr/007-verification-loop-and-antigravity-bridge.md` and kept `[agy-sdk]` strictly optional, verified by `test_phase5_sdk_benchmark.py`.
- **Empty `.sushi/worktrees/<batch-id>/` Stale Parent & Shared `subprocess.run` Patch Leak:** `Observed Failure Trace:` `BatchRunner._remove_worktree()` left an empty `<batch-id>` directory flagging `audit_harness_budget.py --fail-on-stale-worktrees`, and an unscoped `monkeypatch.setattr(mod.subprocess, "run", ...)` silently stubbed subsequent `git` calls in the same test. `Root Cause:` Target-only removal without empty parent pruning, and un-scoped module-attribute patch on shared `subprocess`. `Verified Fix:` Pruned empty parent directory in `BatchRunner._remove_worktree()` and scoped patches via `monkeypatch.context()`, verified by `test_phase5_verification.py`.

---

## 21. Phase 5 Gate 5–6 (ACR & Final `v1.0.0` Closure)

- **Windows Sandbox Proxy Loopback Blocking:** `Observed Failure Trace:` `httpx`/`requests` calls to `127.0.0.1`/`localhost` in live verification gates routed through `HTTP_PROXY` (`127.0.0.1:57954`) when `NO_PROXY` was unset. `Root Cause:` Ambient sandbox proxy env vars intercepted loopback traffic. `Verified Fix:` Enforced `NO_PROXY=127.0.0.1,localhost` and `trust_env=False` in `verify_phase5.py --live`, verified by `379 passed` (`88%` coverage), `1.436 ms` fast-path p99, and `66.22 MB` live RSS.

---

## 22. Live Session 1 Bugfix Pass (Foreground Focus, Tool Loop & Hybrid Loopback)

- **Windows Background Focus Lock on Launched Apps:** `Observed Failure Trace:` `"open notepad"` from phone PWA launched Notepad behind Chrome instead of foregrounding it. `Root Cause:` `launch_allowlisted_app()` returned immediately without polling for the child HWND, and `_default_activate_hwnd()` omitted Win64 `argtypes`/`restypes`, `AttachThreadInput`, and `SendInput` `VK_MENU` unlock when `SetForegroundWindow` returned `0`. `Verified Fix:` Added 64-bit typed `_force_hwnd_foreground()` (`40B` `_INPUT` `VK_MENU` release + `AttachThreadInput` + `SW_RESTORE`), bounded `focus_launched_app()` polling in `os_primitives.py`, and pre-input focus enforcement in `cua_mcp.py`, verified by `test_safety_and_os_primitives.py` & `test_cua_mcp.py`.
- **Compound Desktop Commands Hallucinating Plain Text:** `Observed Failure Trace:` `"open spotify and play baby wow"` missed `fast_path.py` and streamed unexecuted `"I will open Spotify..."` text. `Root Cause:` `_stream_chat_turn()` had no tool-calling loop or anti-hallucination gate wired to `os_primitives`/`cua_mcp`. `Verified Fix:` Wired `DesktopToolDispatcher` (`SafetyGate`-gated OS/CUA + Session 1 Win32 fallback) into `_stream_chat_turn()` with bounded iterations and strict anti-hallucination checks, verified by `test_desktop_tools_and_chat.py`.
- **`http://localhost:8090` 401 in `SUSHI_MODE=hybrid`:** `Observed Failure Trace:` Direct laptop browser visit to `http://localhost:8090` returned `401 Missing origin authentication headers.`. `Root Cause:` `OriginAuthMiddleware` enforced `X-Sushi-Origin-*` HMAC even on direct loopback clients. `Verified Fix:` Allowed direct `127.0.0.1`/`::1` clients with zero proxy-forwarding or origin headers while keeping `SUSHI_APP_SECRET` auth and strict HMAC on proxied/external traffic, verified by `test_hybrid_config_and_auth.py`.

---

## 23. Phase 6 Gate 4B (Verification v2, Lazy Imports & Live Loopback Health)

- **Starlette `TestClient` WS Portal Deadlock & Live Health Path:** `Observed Failure Trace:` Calling `ws.portal.start_task_soon()` inside an open `websocket_connect` context hung `TestClient`, and live server health polling against `/health` returned `404` before `/api/health`. `Root Cause:` AnyIO `BlockingPortal` blocks inside synchronous WS receive contexts, and FastAPI exposes readiness at `/api/health`. `Verified Fix:` Drove WS flows via `ws.send_json` inside `websocket_connect`, called `client.portal` outside WS contexts, and updated `verify_phase6.py` to poll `/api/health` (`120.32 MiB` live RSS, `430 passed`).

---

## 24. Phase 6 Gate 5–6 (ACR & Live Hardware Closure)

- **Win32/DPI/GDI & `ctypes` Hardening:** `Observed Failure Trace:` Un-typed Win64 `ctypes` calls and uncleaned `PrintWindow` GDI handles risked pointer truncation and handle leaks under Per-Monitor v2 DPI scaling. `Root Cause:` Missing explicit `argtypes`/`restype` declarations and deterministic GDI `DeleteDC`/`DeleteObject` cleanup. `Verified Fix:` Typed Win64 `ctypes` signatures and enforced `try/finally` GDI cleanup in `vision_grounding.py` (`56cb6fc`), verified by `test_vision_grounding.py`.
- **`USER_CONTROL` Deadzone & Takeover Guard:** `Observed Failure Trace:` Micro-jitter on `GetCursorPos` during `40 ms` `UserControlMonitor` polling risked false `USER_CONTROL_TAKEOVER` trips. `Root Cause:` Zero-pixel cursor movement threshold without deadzone filtering. `Verified Fix:` Enforced deadzone hysteresis + `VK_ESCAPE & 0x8000` check in `user_control.py` (`09f3dab`, `56cb6fc`), verified by `test_windows_mcp_and_takeover.py`.
- **VLM Visual Critic & Bounded Collector Gates:** `Observed Failure Trace:` Unbounded `openpyxl`/`pypdf` extraction or unfenced VLM feedback could bloat context or bypass `RED`/VLM gates. `Root Cause:` Missing size/row caps in `collectors.py` and missing nonce `<untrusted_evidence>` fencing in `critic.py`. `Verified Fix:` Bounded collectors, fenced VLM feedback, and enforced `RED`/VLM gates (`5e51973`, `23a93a4`), verified by `test_verification_v2.py`.
- **Night Watch Cleanup & `shell=False` Lock:** `Observed Failure Trace:` Abrupt exit during `NightWatchController` could leave `SetThreadExecutionState` elevated. `Root Cause:` Missing `try/finally` execution-state restoration. `Verified Fix:` Restored `ES_CONTINUOUS` in `try/finally` and locked Session 1 via `Rundll32.exe` with `shell=False` (`32afa94`, `56cb6fc`), verified by `test_night_watch.py`.

## 25. Phase 7 Gate 4B (Privacy Guard, Urgent Alerts & Coverage Gate)

- **Server-Level Privacy Guard & `httpx` Log Redaction:** `Observed Failure Trace:` Duck-typed test routers omit `llm_router._privacy_guard`, and `httpx` INFO logs emit full CallMeBot `?user=&text=` query parameters. `Root Cause:` Tight coupling to router internals and attaching `SecretRedactionFilter` only to root loggers without `httpx`/`httpcore` child scrubbing. `Verified Fix:` Instantiated `PrivacyRouterGuard` in `app.py` to screen turns before persistence/dispatch, and added `?user=`/`?text=` redaction + `httpx` logger filtering (`4e5f7f6`), verified by `test_privacy_router_guard.py` and `test_urgent_call_cascade.py`.
- **Strict JSON Coverage Gate & SW Cache Versioning:** `Observed Failure Trace:` `pytest-cov` 7.1 + `pytest` 9.2 exited `0` even when below `85%`, and bumping `sw.js` to `sushi-pwa-shell-v5` broke exact-string PWA shell tests. `Root Cause:` Unchecked `pytest` exit code on coverage threshold and hardcoded cache tags in tests. `Verified Fix:` Enforced `--cov-report=json` `>= 85.00%` assertion in `scripts/verify_phase7.py` and synced PWA shell tests (`489 passed`, `85.05%` cov), verified by `test_phase7_verification.py`.

---

## 26. Phase 7 Gate 5–6 (ACR Hardening & Live Hardware Closure)

- **MCP Token-Budget & `McpHub` Discovery Cap:** `Observed Failure Trace:` Uncapped MCP tool schemas and untrusted server outputs risked context bloat and prompt injection. `Root Cause:` Returning full tool schemas without token caps or `<untrusted_evidence>` fencing. `Verified Fix:` Enforced BM25 `discover_mcp_tools`/`search_tools` token-capped discovery and nonce `<untrusted_evidence>` wrapping in `McpHub`, verified by `test_mcp_hub.py`.
- **Local Scheduler Sleep/Catch-Up & Buffer Race:** `Observed Failure Trace:` Laptop sleep >4h, concurrent cron leases, and 7-min reply buffer cancellation raced under `PersonalCronEngine`/`LocalTriggerEngine`. `Root Cause:` Missing 4h catch-up vs. skip policy, atomic cron lease, and buffer cancellation lock. `Verified Fix:` Added 4h catch-up/skip, atomic cron lease, and buffer race guard (`262646d`), verified by `test_personal_cron.py`, `test_local_triggers.py`, & `d176351`.
- **CallMeBot/Twilio `+91` & `CallSid` Replay:** `Observed Failure Trace:` `+91` `TWILIO_FROM_NUMBER` failed Indian carrier rules, and Twilio webhook lacked `CallSid` replay binding. `Root Cause:` Missing `+91` fail-closed guard and `CallSid` idempotency check. `Verified Fix:` Rejected `+91` `From` in `config.py`/`urgent_alerts.py` (`b2dcc0d`) and bound `CallSid` replay in `app.py` (`c55a552`), verified by `test_urgent_call_cascade.py` & `d176351`.
- **PII Guard Evasion & Critic Bypass:** `Observed Failure Trace:` Obfuscated PII payloads and unscreened critic turns risked bypassing `PrivacyRouterGuard`. `Root Cause:` Normalization gaps in `privacy_guard.py` and missing critic-path screening. `Verified Fix:` Closed guard evasion and critic block gaps (`b2dcc0d`), verified by `test_privacy_router_guard.py` & `d176351`.
- **`SkillScanner` & `SkillDistiller` Static Rules:** `Observed Failure Trace:` Unscanned `SKILL.md` drafts or unbounded `MemoryStore` inserts risked unsafe shell/code patterns. `Root Cause:` Missing static AST/regex `SkillScanner` rules before `skill_drafts` persistence. `Verified Fix:` Hardened `skill_scanner.py`, `skill_distiller.py`, and `MemoryStore` (`9197258`), verified by `test_skill_distiller_and_scanner.py`.
