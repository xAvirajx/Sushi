# Phase 9 Tasks — Cross-App Orchestra, Roster, Agent Inbox, Opt-In Add-Ons & AST10 `v1.0.0` Release

**Rule:** Strict Red-first TDD (`tests/` written and verified failing before implementation in every slice). Zero `except: pass`, zero `shell=True`, zero `torch`/`torchaudio`/`mediapipe`/Baileys, `ruff check .` + `mypy src` (`--strict`) clean, `>= 85%` coverage, `NO_PROXY=127.0.0.1,localhost` + `trust_env=False` for loopback tests, `0.00 MB` idle RSS delta for disabled add-ons/inbox, `<= 384 MB` live RSS (`500 MB` hard cap), `< 50 ms` fast-path p99, `AGENTS.md < 60` lines, and zero regressions on Phase 1A–8 tests. Phase 8 Gate 6 hardware follow-ups remain out of scope for the post-Phase-9 global sweep.

---

# Part A — Core Orchestration & Channels (Gate 4A / Chat 2: Slices 1–2)

## Slice 1 — Cross-App Orchestra (`src/sushi/orchestra/`)
**Dependencies:** Phase 8 baseline (`576 passed`, `85.45%` coverage, HEAD `8b8b3e0`).
**Exact Files Touched:**
- Create: `src/sushi/orchestra/{__init__,models,research,visual_qa,scaffold,engine}.py`, `tests/test_phase9_orchestra.py`
- Modify: `src/sushi/core/{config,memory,redaction}.py`, `src/sushi/server/app.py`, `src/sushi/__init__.py`
**Simplicity Check:** Reuses `AntigravityBridge` / `AgyCliBackend`, `BrowserHarness`, `VisualVlmCritic` / `CrossModelCritic`, `SafetyGate`, `path_jail.py`, and `MemoryStore` (`orchestra_runs` / `orchestra_steps` storing disk PNG paths only, zero BLOBs in SQLite).

- [x] **T1.1 (Red-First Orchestra, Config & SQLite Tests):** Create `tests/test_phase9_orchestra.py` and confirm Red-first failure covering:
  - `SushiConfig` parses and validates all Phase 9 keys (`orchestra_*`, `inbox_*`, `mailgun_*`, `split_*`, `whatsapp_*`, `gestures_*`) with `.env.example` parity, and `redact_secrets()` scrubs new Phase 9 secrets (`SUSHI_SPLIT_SECRET`, `WHATSAPP_AGENT_PLATFORM_TOKEN`, `MAILGUN_API_KEY`, `MAILGUN_WEBHOOK_SIGNING_KEY`).
  - `ResearchBackendProtocol` tries `gemini-api` CLI (`shell=False`, `scrub_child_env()`) when present, falls back to `google-genai` Interactions API (`deep-research-preview-04-2026`), and falls back to opt-in attach-only `BrowserHarness` CDP on quota/unavailability.
  - `Scaffold` enforces `path_jail.py` confinement to `workspace_root`, creates missing 7-file workspace docs under `SafetyTier.YELLOW`, escalates overwrites of existing docs to `SafetyTier.RED` (`120s` fail-closed), and tracks scaffolded paths cleanly into `AgyCliBackend` (`--mode plan` → `--mode accept-edits`).
  - `OrchestraEngine` persists `orchestra_runs` + `orchestra_steps` in `MemoryStore` (zero PNG BLOBs in SQLite), pauses cleanly at `AWAITING_GRILL` and resumes via `POST /api/orchestra/runs/{run_id}/resume`, enforces single-flight `ORCHESTRA_BUSY`, `SUSHI_AGY_MIN_FREE_MB=150` headroom guard, cross-provider `VisualQaProtocol` (`generator_provider != critic_provider`), and the 3-attempt circuit breaker (`CIRCUIT_OPEN`, `1` attempt for `RED`).
- [x] **T1.2 (Freeze Phase 9 `SushiConfig`, Secret Redaction & Orchestra SQLite Tables):**
  - Add all Phase 9 config fields & `.validate()` bounds to `src/sushi/core/config.py`, register Phase 9 secret fields in `src/sushi/core/redaction.py`, and add `orchestra_runs` + `orchestra_steps` tables + CRUD methods to `src/sushi/core/memory.py`.
- [x] **T1.3 (Implement `src/sushi/orchestra/`, API Routes & `sushi orchestra` CLI):**
  - Implement `models.py`, `research.py`, `visual_qa.py`, `scaffold.py`, `engine.py`, and `__init__.py`.
  - Wire `POST /api/orchestra/runs`, `GET /api/orchestra/runs/{run_id}`, `POST /api/orchestra/runs/{run_id}/resume`, and `orchestra_*` WS events in `src/sushi/server/app.py`, plus `sushi orchestra` subcommands in `src/sushi/__init__.py`.
- [x] **T1.4 (Slice 1 Gate & Atomic Commit):** Pass `NO_PROXY=127.0.0.1,localhost uv run pytest tests/test_phase9_orchestra.py tests/test_config.py`, `uv run ruff check .`, `uv run mypy src`, and commit atomically (`feat(orchestra): add resumable Cross-App Orchestra, Deep Research/CDP fallback, 7-file scaffold, and Visual QA`).

---

## Slice 2 — Minimal-Harness Multi-Bot Teammate Roster (`src/sushi/roster/`) & Dedicated Agent Inbox (`src/sushi/inbox/`)
**Dependencies:** Slice 1 complete (frozen `SushiConfig` & secret redaction).
**Exact Files Touched:**
- Create: `src/sushi/roster/{__init__,profiles,locks,runner}.py`, `src/sushi/inbox/{__init__,transports,service}.py`, `tests/test_phase9_roster_and_inbox.py`
- Modify: `src/sushi/core/memory.py`, `src/sushi/relay/middleware.py`, `src/sushi/scheduler/local_triggers.py`, `src/sushi/server/app.py`
**Simplicity Check:** Single in-process `RosterRunner` (`0 MB` extra daemons, `max_steps <= 10`) over `LLMRouter`/`SafetyGate`/`AgyCliBackend`; `InboxService` reuses `GoogleOAuthClient`/`GmailConnector` + stdlib `imaplib`/`smtplib` DPAPI App Password + shared `trigger_dedup` (`0 MB` idle when `SUSHI_INBOX_ENABLED=false`).

- [x] **T2.1 (Red-First Roster & Dedicated Inbox Tests):** Create `tests/test_phase9_roster_and_inbox.py` and confirm Red-first failure covering:
  - `RosterProfile` enforces immutable `name`, `allowed_tools`, `model_tier`, `write_paths`, `read_only`, `max_tokens`, and `clean_context`; `RosterRunner` raises `ROSTER_TOOL_FORBIDDEN` / `ROSTER_WRITE_FORBIDDEN` on policy violations, enforces `ROSTER_STEP_LIMIT_EXCEEDED` (`max_steps <= 10`), serializes concurrent directory writes via `DirectoryWriteLockManager` (`ROSTER_WRITE_LOCK_TIMEOUT`), and isolates `reviewer` with zero `coder`/`architect` history and non-generator `TaskProfile.CRITIC`.
  - `InboxTransportProtocol` works across `GmailApiInboxBackend` (`account="agent_inbox"`), `ImapSmtpInboxBackend` (`imaplib.IMAP4_SSL` + DPAPI App Password, marking `\Seen` strictly post-commit and never on `PrivacyBlockedError`), and opt-in `MailgunInboxBackend` (`POST /api/webhooks/mailgun` HMAC-SHA256 verification).
  - `InboxService` wraps inbound emails in `<untrusted_email nonce="...">`, runs `PrivacyRouterGuard.scan()` pre-LLM (blocking/redacting secrets/PII before free-tier `LLMRouter`), restricts auto-drafts to `SUSHI_INBOX_ALLOWED_SENDERS` (unknown senders = read-only triage only), gates send/delete behind `SafetyTier.RED` (`120s` fail-closed), caps `inbox_triage` at `200` rows, and incurs `0.00 MB` idle overhead when `SUSHI_INBOX_ENABLED=false`.
- [x] **T2.2 (Implement `src/sushi/roster/`, `src/sushi/inbox/` & Wiring):**
  - Implement `src/sushi/roster/{__init__,profiles,locks,runner}.py` and `src/sushi/inbox/{__init__,transports,service}.py`.
  - Add `inbox_triage` (`200`-row cap) to `src/sushi/core/memory.py`, extend signed webhook handling in `src/sushi/relay/middleware.py`, connect optional `InboxService` feed to `src/sushi/scheduler/local_triggers.py`, and add `POST /api/webhooks/mailgun` + opt-in lifespan hook in `src/sushi/server/app.py`.
- [x] **T2.3 (Slice 2 Gate & Atomic Commit):** Pass `NO_PROXY=127.0.0.1,localhost uv run pytest tests/test_phase9_roster_and_inbox.py`, `uv run ruff check .`, `uv run mypy src`, and commit atomically (`feat(roster,inbox): add single-harness 5-profile Roster with write locks and isolated Agent Inbox`).

---

# Part B — ₹0 Opt-In Add-Ons, AST10 / `AgentShield` & `v1.0.0` Gate (Gate 4B / Chat 3: Slices 3–4)

## Slice 3 — Config-Gated ₹0 Opt-In Add-Ons (`src/sushi/addons/`, `deploy/split/`, `scripts/eval_3way_race.py`)
**Dependencies:** Slices 1–2 complete.
**Exact Files Touched:**
- Create: `src/sushi/addons/{__init__,split_rpc,whatsapp,webcam_gestures,gesture_worker}.py`, `deploy/split/{sushi-brain.service,README.md}`, `scripts/eval_3way_race.py`, `prompts/eval/example_race_manifest.json`, `tests/test_phase9_addons_and_eval.py`
- Modify: `pyproject.toml`, `src/sushi/core/memory.py`, `src/sushi/relay/middleware.py`, `src/sushi/server/app.py`
**Simplicity Check:** Lazy imports + disabled-by-default flags keep idle RSS delta at `0.00 MB`; `opencv-python-headless` isolated in optional `[gestures]` extra inside an ephemeral `180s`-capped subprocess.

- [x] **T3.1 (Red-First Split RPC, WhatsApp, Webcam Gestures & 3-Way Race Tests):** Create `tests/test_phase9_addons_and_eval.py` and confirm Red-first failure covering:
  - `SUSHI_MODE=split`: `POST /api/split/rpc` rejects non-tailnet/non-loopback peers and invalid/replayed `X-Sushi-Origin-*` HMAC (`401`/`403`), rejects non-allowlisted `SplitRpcMethod`s (`SPLIT_METHOD_FORBIDDEN`), routes every call through local Windows `SafetyGate`, queues bounded non-Red tasks (`<= 50`) in `split_outbox` when Body sleeps, falls back to `local` when Brain unreachable, and prunes old SQLite rows per `SUSHI_SPLIT_SQLITE_RETENTION_DAYS`.
  - Separate-identity WhatsApp (`SUSHI_WHATSAPP_ENABLED=false` default = `0 MB` idle): Route 1 (`WhatsApp Agent Platform` outbound long-polling) + Route 2 (`GET`/`POST /api/webhooks/whatsapp` verifying raw-byte `X-Hub-Signature-256` with `hmac.compare_digest` before JSON parse, `WHATSAPP_ALLOWED_NUMBERS`, `wamid` dedup, and `request_id`-bound `[Approve]`/`[Deny]` `120s` fail-closed buttons); zero Baileys.
  - Webcam gestures: lazy-imported `opencv-python-headless` (`[gestures]`), ephemeral `gesture_worker.py` (`CAP_DSHOW`, `320x240`, `8–10 FPS`), `stop` → `BargeInEvent(reason="gesture_stop")` (`GREEN`), `scroll_up`/`scroll_down` → `400 ms` debounced `YELLOW` scroll (auto-paused on `USER_CONTROL` / sensitive windows), hard `180s` auto-shutoff + `cap.release()` + `kill_proc_tree()`, zero frames saved/transmitted.
  - `scripts/eval_3way_race.py`: `--dry-run` default (`$0` spend, `agy` vs `claude -p`), `--allow-paid-ergo` opt-in for Bedrock Ergo (`global.amazon.ergo-1.0`, `reasoning.effort="low"`, `max_tokens=32768`, `SUSHI_BEDROCK_DAILY_USD_CAP`), identical allowlisted `verify_cmd`, guaranteed `try/finally` worktree removal, `.sushi/eval_logs/` trace JSON, and `--write-lessons` respecting `lessons.md <= 200` lines / `<= 25 KB`.
- [x] **T3.2 (Implement `src/sushi/addons/`, `deploy/split/`, `pyproject.toml`, `scripts/eval_3way_race.py` & Server Wiring):**
  - Add `[project.optional-dependencies] gestures = ["opencv-python-headless>=5.0"]` + `mypy` `cv2` override in `pyproject.toml` (confirm zero `torch`/`mediapipe`).
  - Add `split_outbox` + `prune_old_records()` to `src/sushi/core/memory.py`; implement `src/sushi/addons/{__init__,split_rpc,whatsapp,webcam_gestures,gesture_worker}.py`, `deploy/split/{sushi-brain.service,README.md}`, `scripts/eval_3way_race.py`, and `prompts/eval/example_race_manifest.json`.
  - Wire `POST /api/split/rpc`, `GET`/`POST /api/webhooks/whatsapp`, `OriginAuthMiddleware` `X-Hub-Signature-256` webhook support (`src/sushi/relay/middleware.py`), and config-gated lifespan hooks in `src/sushi/server/app.py`.
- [x] **T3.3 (Slice 3 Gate & Atomic Commit):** Pass `NO_PROXY=127.0.0.1,localhost uv run pytest tests/test_phase9_addons_and_eval.py tests/test_hybrid_config_and_auth.py`, `uv run ruff check .`, `uv run mypy src`, verify `0.00 MB` idle delta when add-ons disabled, and commit atomically (`feat(addons,eval): add split Tailscale RPC, WhatsApp Routes 1-2, 180s webcam gestures, and 3-way race eval`).

---

## Slice 4 — OWASP AST10 `AgentShield`, `skills-lock.json` Pinning, Derivability Ablation & `v1.0.0` Gate
**Dependencies:** Slices 1–3 complete.
**Exact Files Touched:**
- Create: `scripts/audit_agentshield.py`, `scripts/verify_phase9.py`, `tests/test_phase9_ast10_and_gate.py`
- Modify: `scripts/agentshield_audit.py`, `skills-lock.json`, `src/sushi/learning/{skill_scanner,skill_loader,skill_distiller}.py`, `README.md`, `implementationprogress.md`, `lessons.md`, `docs/codebase-map/{GRAPH_REPORT.md,graph.json}`
**Simplicity Check:** Deterministic stdlib AST10 auditor + SHA-256 lock verification (`0 MB` runtime overhead) synced cleanly with `agentshield_audit.py` so existing Phase 5–8 tests stay green.

- [x] **T4.1 (Red-First OWASP AST10, Unicode Tag, Lock-Pinning & Phase 9 Gate Tests):** Create `tests/test_phase9_ast10_and_gate.py` and confirm Red-first failure covering:
  - `SkillScanner` flags invisible Unicode Tags (`U+E0000–U+E007F`), zero-width chars, and bidi overrides explicitly as `critical` `invisible_unicode_tag` findings rather than silent stripping.
  - `skills-lock.json` v2 validates `computedHash`, `filesSha256`, `ast10Tier`, and `pinnedAt` for `.agents/skills/*`, `skills/runtime/*`, and approved `skills/learned/*`; `RuntimeSkillLoader.load_skill_body()` fails closed on missing/mismatched SHA-256 hashes, and `SkillDistiller` auto-pins approved drafts on Red-tier confirmation.
  - `scripts/audit_agentshield.py --json` detects violations across all 10 OWASP AST10 controls (`AST01`–`AST10`), including unpinned skills, Unicode Tag injections, `shell=True`, bare `except: pass` / `except Exception: pass` without log/raise, unlocked `SOUL.md`/`MEMORY.md`/`AGENTS.md` gates, missing allowlists/loopback auth, and stale `.sushi/worktrees/`.
  - `scripts/verify_phase9.py` verifies `0.00 MB` idle add-on RSS, `< 50 ms` fast-path p99, `<= 384 MB` live RSS, zero `torch`/`mediapipe`/Baileys, `AGENTS.md < 60` lines, and `v1.0.0` `README.md` parity.
- [x] **T4.2 (Implement AST10 Pinning, `audit_agentshield.py`, Derivability Ablation, `verify_phase9.py` & `v1.0.0` Docs):**
  - Harden `src/sushi/learning/{skill_scanner,skill_loader,skill_distiller}.py` and regenerate `skills-lock.json` v2 hashes across all tracked skills.
  - Implement `scripts/audit_agentshield.py` (`AST01`–`AST10` + `--json`) and sync `scripts/agentshield_audit.py` as a backward-compatible wrapper.
  - Create `backup/pre-phase9-ablation` branch, execute Derivability Test Context Ablation (`KEEP Invariant` vs `CUT Derivable` vs `MOVE Progressive Disclosure`) across `AGENTS.md`/`CLAUDE.md`/`.claude/rules/`/`config/SOUL.md`, and verify `audit_harness_budget.py` + full suite parity.
  - Update `README.md` for `v1.0.0` GA (preserving all required CLI commands + documenting Phase 9 Orchestra, Roster, Inbox, Add-Ons, AST10 audit, and `eval_3way_race.py`) and implement `scripts/verify_phase9.py --live`.
- [x] **T4.3 (Full Gate Verification & Phase 9 Closure):** Run `NO_PROXY=127.0.0.1,localhost uv run pytest` (`>= 85%` cov), `uv run ruff check .`, `uv run mypy src`, `uv run python scripts/audit_harness_budget.py`, `uv run python scripts/audit_agentshield.py`, `uv run python scripts/verify_phase9.py --live`, refresh Graphify (`uv run python scripts/update_graph.py`), update `implementationprogress.md` and `lessons.md`, and commit atomically on `main`.
