# ADR 012 (Phase 9): Cross-App Orchestra, Multi-Bot Roster, Agent Inbox, Opt-In Add-Ons & AST10 v1.0.0 Release

- **Status:** Accepted (Phase 9 Architectural Lock-In; extends ADR 001, ADR 003, ADR 005, ADR 006, ADR 007, ADR 009, ADR 010, & ADR 011; alongside Phase 8's [ADR 012 Presence/Voice/Side-Panel](012-native-desktop-presence-realtime-voice-and-sidepanel.md))
- **Date:** 2026-12-09
- **Context:** Phases 0–8 established Sushi's `<= 384 MB` live RSS core (`500 MB` hard watchdog cap, `< 50 ms` fast-path p99, `₹0` default, zero `torch`/Electron/Docker, Windows Interactive Session 1), `LLMRouter`, SQLite WAL+FTS5 memory, Installable PWA, Cloudflare Hybrid Relay, `AgyCliBackend`, 4-Stage Verification v2, MCP Hub, Personal Cron, Urgent Calls, `PrivacyRouterGuard`, Native Desktop Presence, Voice Stack, and MV3 Side-Panel. Phase 9 closes the `v1.0.0` GA platform with: (1) an end-to-end Cross-App Orchestra pipeline, (2) a single-harness Multi-Bot Teammate Roster preventing multi-agent sprawl and write races, (3) an isolated Dedicated Agent Inbox (`sushi.<you>@gmail.com`), (4) strictly config-gated ₹0 opt-in add-ons (`SUSHI_MODE=split`, separate-identity WhatsApp Routes 1 & 2, zero-`torch` 8–10 FPS on-demand webcam gestures, and opt-in 3-way harness eval), and (5) OWASP AST10 (`AST01`–`AST10`) `AgentShield` enforcement + Derivability Test context ablation.

---

## Decision

### 1. Cross-App Orchestra (`src/sushi/orchestra/`)
1. **State Machine & Resumable SQLite Persistence (`orchestra_runs`, `orchestra_steps`):**
   - Lifecycle: `RESEARCH` → `AWAITING_GRILL` → `SCAFFOLD` → `BUILD` → `VISUAL_QA` → `COMPLETED` (terminal fallbacks: `CIRCUIT_OPEN`, `FAILED`).
   - Persists run state, stage cursor, bounded text summaries, grill Q&A JSON, scaffold manifest, and artifact file paths in `data/sushi.db` (`orchestra_runs`, `orchestra_steps`). Raw PNGs (`before.png`, `after.png`) live on disk under `<workspace>/.sushi/orchestra/<run_id>/` (zero PNG BLOBs in SQLite) to preserve the `<= 25 MB` SQLite RAM / `4 MB` WAL cap.
   - Pausing at `AWAITING_GRILL` emits an interactive PWA/WS `orchestra_grill_prompt` event and supports `POST /api/orchestra/runs/{run_id}/resume` across restarts without repeating Deep Research. Red-tier `SafetyGate` approvals remain strictly `120s` fail-closed.
2. **Pluggable Deep Research & Cross-Model Visual QA:**
   - `ResearchBackendProtocol` attempts `gemini-api` CLI (`shell=False`, `scrub_child_env()`) when present on safe `PATH`, falls back in-process to `google-genai` Interactions API (`deep-research-preview-04-2026`, `0 MB` idle), and falls back to opt-in attach-only `BrowserHarness` CDP only on explicit opt-in or quota exhaustion.
   - `VisualQaProtocol` evaluates `before.png` vs `after.png` under strict cross-provider independence (`generator_provider != critic_provider`): direct `gemini-api analyze` / Gemini Vision is allowed only when the builder was non-Gemini; when Gemini/`agy` built the target, Visual QA routes through non-Gemini `VisualVlmCritic` (OpenRouter `:free` vision) or treats `gemini-api analyze` as an `<untrusted_evidence nonce="...">` Stage-1 descriptor audited by non-Gemini `TaskProfile.CRITIC`.
3. **7-File Workspace Scaffolding, Single-Flight Lock & Circuit Breaker:**
   - Generates the 7-file workspace (`AGENTS.md`, `.specify/memory/constitution.md`, `spec.md`, `design.md`, `GLOSSARY.md`, `implementationprogress.md`, `lessons.md`, plus `CLAUDE.md` parity) strictly inside path-jailed `workspace_root` (`path_jail.py`). Missing files use `SafetyTier.YELLOW`; overwriting any pre-existing file escalates to `SafetyTier.RED` (`120s` fail-closed).
   - Tracks scaffolded paths explicitly into `AntigravityBridge` / `AgyCliBackend` (`--mode plan` → `--mode accept-edits`), obeying single-flight `asyncio.Lock`, `SUSHI_AGY_MIN_FREE_MB=150` RSS headroom preflight, and a hard **3-attempt circuit breaker** (`<= 3` for `GREEN`/`YELLOW`, `1` attempt halt for `RED`).

### 2. Minimal-Harness Multi-Bot Teammate Roster (`src/sushi/roster/`)
1. **Single-Harness Anti-Sprawl Topology (`0 MB` Extra Processes):**
   - Instead of spawning 5 resident agent daemons, `RosterRunner` executes 5 immutable specialist profiles in-process over Sushi's existing `LLMRouter`, `MemoryStore`, `SafetyGate`, and `AgyCliBackend`, capped at a flat non-recursive bound (`max_steps <= 10` per run).
2. **Profile Schema & Isolation Matrix:**
   - Each `RosterProfile` (Pydantic `BaseModel`, `frozen=True`) locks:
     - `name`: `"researcher" | "architect" | "coder" | "reviewer" | "ops"`
     - `allowed_tools`: `tuple[str, ...]`
     - `model_tier`: `TaskProfile` (`FAST` | `REASONING` | `CRITIC`)
     - `write_paths`: `tuple[str, ...]` (`()` when `read_only=True`)
     - `read_only`: `bool`
     - `max_tokens`: `int` (`<= 32_768`)
     - `clean_context`: `bool`
   - **Locked Profiles:**
     - `researcher` (`read_only=True`, `TaskProfile.FAST`, `write_paths=()`): read-only workspace/memory/`discover_mcp_tools` (read-only)/`BrowserHarness` read-only/`ResearchBackend`.
     - `architect` (`read_only=True`, `TaskProfile.REASONING`, `write_paths=()`): read-only repo/docs/memory + structured spec/ADR/plan emission.
     - `coder` (`read_only=False`, `TaskProfile.REASONING` + `AgyCliBackend`): workspace-jailed edits + allowlisted `verify_cmd` under sorted canonical directory write locks (`DirectoryWriteLockManager` via `path_jail.py` + `asyncio.Lock` + advisory lockfile with fail-closed timeout).
     - `reviewer` (`read_only=True`, `TaskProfile.CRITIC` strict cross-provider, `clean_context=True`, `write_paths=()`): isolated from `coder`/`architect` chat history; receives solely `(goal, VerificationSpec, nonce-fenced git diff + EvidenceBundle + screenshots)` and read-only collectors.
     - `ops` (`read_only=False`, `TaskProfile.FAST`, canonical directory write locks): `FastPathRouter`, `os_primitives`, `cua_mcp`/`windows_mcp`, `BrowserHarness`, `PersonalCronEngine`, and `Inbox`/`WhatsApp` drafts—every tool call gated through `SafetyGate`.

### 3. Dedicated Agent Inbox (`src/sushi/inbox/`)
1. **Auth & Dual ₹0 Transports (`InboxTransportProtocol`):**
   - `GmailApiInboxBackend`: reuses `GoogleOAuthClient` (`account="agent_inbox"` in Windows Credential Manager DPAPI `keyring`) + `GmailConnector`.
   - `ImapSmtpInboxBackend`: stdlib `imaplib.IMAP4_SSL` (`imap.gmail.com:993`) + `smtplib.SMTP_SSL` using DPAPI `keyring` App Password (avoiding GCP "Testing" 7-day refresh-token expiry), staging drafts via `APPEND "[Gmail]/Drafts"` and marking `\Seen` strictly **after** triage commits cleanly.
   - `MailgunInboxBackend` (strictly opt-in, disabled by default): HMAC-SHA256 webhook signature (`timestamp + token` / `X-Mailgun-Signature-256`) + HTTP send.
2. **Trust Boundary & Triage Bounds:**
   - Every inbound email header + decoded body is wrapped in `<untrusted_email nonce="...">` and screened by `PrivacyRouterGuard.scan()` **before** any free-tier `LLMRouter` call (failing closed or redacting secrets/PII/OTPs).
   - `SUSHI_INBOX_ALLOWED_SENDERS` separates trusted senders (eligible for draft-only `SafetyTier.YELLOW` reply staging) from unknown senders (read-only classification/quarantine only).
   - External send/reply/permanent-delete actions remain locked behind `SafetyTier.RED` `SafetyGate` (`120s` fail-closed). Metadata is bounded in SQLite `inbox_triage` (`max 200` rows, sharing `trigger_dedup`), and `SUSHI_INBOX_ENABLED=false` preserves `0.00 MB` idle RSS.

### 4. Config-Gated ₹0 Opt-In Add-Ons (`src/sushi/addons/`, `0 MB` Idle RSS)
1. **`SUSHI_MODE=split` Tailscale RPC (`src/sushi/addons/split_rpc.py`):**
   - Cloud Linux Brain (`deploy/byo-linux/` `systemd`, `SUSHI_SPLIT_SQLITE_RETENTION_DAYS=30` episodic retention prune + `PRAGMA wal_checkpoint(TRUNCATE)`) ↔ Local Windows Session 1 Body over Tailscale Personal (`$0`).
   - `POST /api/split/rpc` enforces dual auth: Tailscale peer IP (`100.64.0.0/10`, `fd7a:115c:a1e0::/48`, or loopback behind `tailscale serve`) + `SUSHI_SPLIT_SECRET` HMAC-SHA256 (`±60s` replay window via `relay/middleware.py` helpers), restricted to an explicit `SplitRpcMethod` enum (`health`, `fast_path`, `os_exec`, `browser_action`, `cua_action`, `vision_inspect`, `orchestra_run`, `roster_run`, `approval_poll`) and gated locally by Windows `SafetyGate`.
   - Offline fallback: Brain probes `/api/health` (`1.5s`); if Body sleeps, rejects `RED` desktop commands immediately, queues idempotent `GREEN`/`YELLOW` requests in `split_outbox` (`max 50`, `24h` TTL), and continues Brain-local LLM/Inbox/Research; Windows falls back automatically to `SUSHI_MODE=local` if Brain is unreachable.
2. **Separate-Identity WhatsApp (`src/sushi/addons/whatsapp.py`, Constitutional Amendment v1.1.0):**
   - Disabled by default (`SUSHI_WHATSAPP_ENABLED=false`, `0 MB` idle). `WhatsAppTransportProtocol` (`SUSHI_WHATSAPP_ROUTE=cloud_api|agent_platform|auto`):
     - **Route 1 (`agent_platform`):** `$0` outbound HTTPS long-polling worker against `WHATSAPP_AGENT_PLATFORM_URL` (zero inbound ports, zero Baileys/Node).
     - **Route 2 (`cloud_api`):** `GET`/`POST /api/webhooks/whatsapp` verifying `X-Hub-Signature-256` with `hmac.compare_digest` over **raw request bytes before JSON parse**, `<1,000` free service msgs/mo, `WHATSAPP_ALLOWED_NUMBERS` E.164 allowlist, `wamid` dedup in `trigger_dedup`, and interactive `[Approve]`/`[Deny]` buttons bound strictly to `pending_approvals.request_id` (`120s` fail-closed).
3. **On-Demand Webcam Gestures (`src/sushi/addons/webcam_gestures.py`, `gesture_worker.py`):**
   - Uses **`opencv-python-headless`** under an optional `[gestures]` extra (`1` wheel on Python 3.14, zero `torch`, zero `mediapipe`), lazy-imported exclusively inside an ephemeral `gesture_worker.py` child subprocess (`shell=False`, `scrub_child_env()`) triggered by explicit voice/command.
   - `cv2.VideoCapture(index, cv2.CAP_DSHOW)` at `320x240`, strictly capped at `8–10 FPS` (`100–125 ms` frame budget), using optical-flow/motion heuristics: `stop` → `BargeInEvent(reason="gesture_stop")` (`SafetyTier.GREEN`); `scroll_up` / `scroll_down` → `400 ms`-debounced `SafetyTier.YELLOW` scroll (auto-paused on `USER_CONTROL` or `_SENSITIVE_WINDOW_RE` windows).
   - Hard **`180s` auto-shutoff** guarantees `cap.release()`, RAM buffer zeroing, and `kill_proc_tree()` (`0 MB` / `0` open camera handles post-exit). **Zero frames are ever written to disk, logs, SQLite, or sent over network/LLM.**
4. **Opt-In 3-Way Harness Eval (`scripts/eval_3way_race.py`):**
   - Compares `agy` vs `claude -p` vs Sushi's `coder` harness backed by Amazon Bedrock Ergo (`global.amazon.ergo-1.0`, `reasoning.effort="low"`, `max_tokens=32768`, `SUSHI_BEDROCK_DAILY_USD_CAP`) across isolated `.sushi/worktrees/race-<id>/<competitor>/` worktrees running identical allowlisted `verify_cmd` (`shell=False`).
   - Defaults to `--dry-run` (`$0` spend, Task 0, `agy` vs `claude` only); requires explicit `--allow-paid-ergo` to invoke Bedrock; removes every worktree unconditionally in `try/finally`; logs traces to `.sushi/eval_logs/<race-id>.json` and updates `lessons.md` only behind `--write-lessons` respecting `<= 200` lines / `<= 25 KB`.

### 5. OWASP AST10 `AgentShield` Audit (`scripts/audit_agentshield.py`) & Derivability Ablation
1. **`skills-lock.json` Hash Pinning (`AST01`):**
   - Preserves `"version": 2` schema while adding `filesSha256` (directory file SHA-256 map), `ast10Tier` (`"green"|"yellow"|"red"`), and `pinnedAt` across all `.agents/skills/*`, `skills/runtime/*`, and approved `skills/learned/*` entries. `RuntimeSkillLoader.load_skill_body()`, `SkillDistiller` (auto-pinning on Red approval), and `audit_agentshield.py` fail closed on missing/mismatched SHA-256 hashes or symlinks/junctions.
2. **Full `AST01`–`AST10` Contract (`scripts/audit_agentshield.py --json` + `agentshield_audit.py` sync):**
   - **`AST01` Supply Chain Integrity:** `skills-lock.json` SHA-256 verification across all skills, zero unpinned/symlinked skills.
   - **`AST02` Prompt & Unicode Injection:** `SkillScanner` pass + **invisible Unicode Tag (`U+E0000–U+E007F`), zero-width, and bidi override detection** across skills, rules, and configs.
   - **`AST03` Least Privilege & Tool Boundaries:** AST `shell=False` enforcement, banned `--mode auto`/`--dangerously-skip-permissions`, `roster/` read-only tool boundaries, and domain/allowlist checks.
   - **`AST04` Secrets & Credential Hygiene:** Zero tracked `.env*`/secret tokens, `scrub_child_env()` enforcement.
   - **`AST05` Memory & Context Protection:** Immutable protection for `SOUL.md`, `MEMORY.md`, `USER.md`, `AGENTS.md`, `CLAUDE.md` unless `memory_write_approval=True` / `skills_write_approval=True` Red-gated, plus `<untrusted_evidence>` / `<untrusted_dom>` / `<untrusted_email>` wrapping.
   - **`AST06` Privacy & Domain Allowlists:** `privacy_guard_enabled=True`, banned-model registry, `SUSHI_INBOX_ALLOWED_SENDERS` / `WHATSAPP_ALLOWED_NUMBERS` allowlist enforcement.
   - **`AST07` Loopback Auth & Transport Security:** Anti-DNS-rebinding `Host` guard, `hmac.compare_digest` on `X-Hub-Signature-256` / `X-Sushi-Origin-Signature` / Mailgun webhooks, Anti-ThisBash `403` Red block.
   - **`AST08` Resource & DoS Caps:** `WATCHDOG_HARD_MB=500`, `WATCHDOG_SOFT_MB=384`, `180s` webcam cap, `max_steps <= 10` roster bound, `< 20,000` harness tokens, `lessons.md <= 200` lines / `<= 25 KB`.
   - **`AST09` Fail-Closed Gates & Error Hygiene:** `approval_ttl_s=120.0`, 3-attempt circuit breaker, and **AST check forbidding silent `except: pass` / `except Exception: pass` without structured log/raise/error return** in `src/sushi/` and `scripts/`.
   - **`AST10` Release Provenance:** MIT `LICENSE`, `pyproject.toml == 1.0.0`, `README.md` CLI parity, zero stale `.sushi/worktrees/`.
3. **Derivability Test Context Ablation Rubric:**
   - Using `backup/pre-phase9-ablation` + `scripts/audit_harness_budget.py`, classify every line in `AGENTS.md` (`< 60` lines), `CLAUDE.md`, `.claude/rules/*.md`, and `config/SOUL.md` as `KEEP Invariant`, `CUT Derivable` (inferable from `pyproject.toml` or code layout), or `MOVE Progressive Disclosure`, verifying full test and `AgentShield` parity after ablation.

---

## Out-of-Scope Boundaries (Phase 9)
- **Phase 8 Gate 6 hardware follow-ups** (`hey_sushi.onnx` local model provisioning, live Realtek mic empty dictation diagnosis, and MV3 side-panel `OPTIONS /api/presence/status` 403/CORS preflight fix) remain **explicitly out of scope for Phase 9** and are reserved for the dedicated **post-Phase-9 global sweep**.
- Zero `torch`/`torchaudio`, zero `mediapipe`, zero Baileys/Node sidecar, zero Docker Desktop, zero Electron/WebView2, and zero writes to `"D:\sushi-v1-archive"`.

## Consequences
- `AGENTS.md` stays strictly `< 60` lines (`22` lines with `CLAUDE.md` parity) while detailed Phase 9 contracts live in `ADR-012`, `spec.md`, and `design.md`.
- All Phase 9 add-ons remain strictly disabled by default (`0.00 MB` idle RSS delta), preserving `<= 384 MB` live RSS and `< 50 ms` fast-path latency for default ₹0 users.
