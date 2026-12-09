# Phase 9 Implementation Plan — Cross-App Orchestra, Roster, Agent Inbox, Opt-In Add-Ons & AST10 `v1.0.0` Release

**Spec & Contract Sources:** [ADR 012 (Phase 9)](docs/adr/012-cross-app-orchestra-roster-addons-and-v1-release.md) · [spec.md](spec.md) · [design.md](design.md) · [GLOSSARY.md](GLOSSARY.md) · [constitution.md](.specify/memory/constitution.md) *(v1.1.0)*
**Baseline:** Phase 8 Gates 0–6 Complete (`576 passed`, `85.45%` coverage, `ruff` + `mypy --strict` clean, `119.55 MiB` live RSS `<= 384 MB`, `5.437 ms` fast-path p99 `< 50 ms`, HEAD `8b8b3e0`)
**Execution Split:** **Part A (Gate 4A / Chat 2: Slices 1–2 — Core Orchestration & Channels)** and **Part B (Gate 4B / Chat 3: Slices 3–4 — ₹0 Opt-In Add-Ons, AST10 / `AgentShield` & `v1.0.0` Gate)**, strict Red-first TDD.
**Explicit Out-of-Scope:** Phase 8 Gate 6 hardware follow-ups (`hey_sushi.onnx` provisioning, Realtek mic empty dictation diagnosis, MV3 `OPTIONS /api/presence/status` `403`/CORS) remain deferred to the post-Phase-9 global sweep.

---

## Architecture & Dependency DAG (Zero Cycles)

```mermaid
flowchart TD
    Core["Existing Core: config.py + router.py + memory.py + redaction.py + privacy_guard.py + safety.py + path_jail.py + antigravity.py + browser_harness.py + server/app.py"]
    S1["Slice 1 (Gate 4A): orchestra/{models,research,visual_qa,scaffold,engine}.py + config.py (frozen Phase 9 keys) + memory.py + server/app.py + __init__.py"]
    S2["Slice 2 (Gate 4A): roster/{profiles,locks,runner}.py + inbox/{transports,service}.py + memory.py + relay/middleware.py + local_triggers.py + server/app.py"]
    S3["Slice 3 (Gate 4B): addons/{split_rpc,whatsapp,webcam_gestures,gesture_worker}.py + deploy/split/* + eval_3way_race.py + pyproject.toml ([gestures]) + memory.py + server/app.py"]
    S4["Slice 4 (Gate 4B): audit_agentshield.py + agentshield_audit.py + skills-lock.json + learning/{skill_scanner,skill_loader,skill_distiller}.py + Derivability Ablation + verify_phase9.py + README.md + Graphify"]

    Core --> S1
    S1 --> S2
    S1 --> S3
    S2 --> S4
    S3 --> S4
```

---

## `speckit-analyze` & `gstack-plan-eng-review` Audit Findings (Baked Into Slices)

1. **Zero Spec-vs-Plan-vs-Tasks Drift & Frozen Config Contract (`Slice 1`):**
   - `Slice 1` freezes all Phase 9 `SushiConfig` fields, `.validate()` bounds, and `redaction.py` secret registrations (`SUSHI_SPLIT_SECRET`, `WHATSAPP_AGENT_PLATFORM_TOKEN`, `MAILGUN_API_KEY`, `MAILGUN_WEBHOOK_SIGNING_KEY`) up front matching `.env.example`, eliminating `config.py` merge conflicts in `Slices 2–3`.
   - `AGENTS.md` stays strictly `< 60` lines (`22` lines with `CLAUDE.md` parity); all Phase 9 contracts live in `ADR-012`, `spec.md`, and `design.md`.
2. **Webhook Auth Interop in `SUSHI_MODE=hybrid` / `split` (`Slices 2, 3`):**
   - `src/sushi/relay/middleware.py` (`OriginAuthMiddleware.allow_signed_webhook_paths`) currently checks only `x-twilio-signature`. `Slices 2–3` extend it cleanly to accept raw-byte `X-Hub-Signature-256` (`/api/webhooks/whatsapp`) and Mailgun HMAC signatures (`/api/webhooks/mailgun`), while `POST /api/split/rpc` validates Tailscale peer IP (`100.64.0.0/10`, `fd7a:115c:a1e0::/48`, or loopback behind `tailscale serve`) + `SUSHI_SPLIT_SECRET` HMAC-SHA256 (`±60s`).
3. **Zero-`torch`, `0.00 MB` Idle RSS & Ephemeral Webcam Isolation (`Slice 3`):**
   - `opencv-python-headless>=5.0` is strictly isolated in `[project.optional-dependencies] gestures` in `pyproject.toml` (with `cv2`/`cv2.*` in `mypy` `ignore_missing_imports` so CI without `[gestures]` stays `mypy --strict` clean) and never imported in `sushi start`.
   - `webcam_gestures.py` spawns an ephemeral `gesture_worker.py` (`CAP_DSHOW`, `320x240`, `8–10 FPS`) with hard `180s` auto-shutoff, `cap.release()`, RAM zeroing, and `kill_proc_tree()`, guaranteeing `0 MB` / `0` camera handles on exit and zero disk/network/LLM frame persistence.
4. **Cross-Model Independence, Clean-Context Reviewer & Dirty-Tree Guard (`Slices 1, 2`):**
   - `Orchestra` routes Visual QA (`before.png` vs `after.png`) strictly across model families (`generator_provider != critic_provider`), stores PNGs on disk under `<workspace>/.sushi/orchestra/<run_id>/` (zero PNG BLOBs in `sushi.db`), and passes tracked 7-file `scaffold_paths` cleanly into `AgyCliBackend` (`plan` → `accept-edits`) under `SUSHI_AGY_MIN_FREE_MB=150` and single-flight lock.
   - `RosterRunner` caps runs at `max_steps <= 10` flat non-recursive dispatch, enforces sorted canonical `DirectoryWriteLockManager` locks (`coder`/`ops` only), and isolates `reviewer` with zero prior chat history and read-only collectors.
5. **OWASP AST10 Pinning, Invisible Unicode Tag Detection & Budget Guard (`Slice 4`):**
   - `SkillScanner` is hardened to explicitly flag invisible Unicode Tags (`U+E0000–U+E007F`), zero-width chars, and bidi overrides as `critical` findings instead of stripping silently; `skills-lock.json` (`version: 2`) pins `.agents/skills/*`, `skills/runtime/*`, and approved `skills/learned/*` with `filesSha256` + `ast10Tier`, verified fail-closed in `RuntimeSkillLoader`, `SkillDistiller`, and `scripts/audit_agentshield.py` (synced with `scripts/agentshield_audit.py`).
   - `eval_3way_race.py` removes worktrees unconditionally in `try/finally` and enforces `lessons.md <= 200` lines / `<= 25 KB`; Derivability Ablation runs on `backup/pre-phase9-ablation` with `audit_harness_budget.py` parity.

---

## Vertical Slices, Exact File Surfaces, Deps & Red-First Oracles

| Chat | Slice | Exact Files Touched (Create / Modify) | `.env.example` & `pyproject.toml` Updates | Red-Capable Verification Oracle | Commit Boundary |
| --- | --- | --- | --- | --- | --- |
| **Gate 4A (Chat 2)** | **1** | **Create:** `src/sushi/orchestra/{__init__,models,research,visual_qa,scaffold,engine}.py`, `tests/test_phase9_orchestra.py`<br>**Modify:** `src/sushi/core/{config,memory,redaction}.py`, `src/sushi/server/app.py`, `src/sushi/__init__.py` | **Env:** Phase 9 keys already locked in `.env.example`; `config.py` + `redaction.py` freeze all Phase 9 settings/secrets | `NO_PROXY=127.0.0.1,localhost uv run pytest tests/test_phase9_orchestra.py tests/test_config.py` | `feat(orchestra): add resumable Cross-App Orchestra, Deep Research/CDP fallback, 7-file scaffold, and Visual QA` |
| **Gate 4A (Chat 2)** | **2** | **Create:** `src/sushi/roster/{__init__,profiles,locks,runner}.py`, `src/sushi/inbox/{__init__,transports,service}.py`, `tests/test_phase9_roster_and_inbox.py`<br>**Modify:** `src/sushi/core/memory.py`, `src/sushi/relay/middleware.py`, `src/sushi/scheduler/local_triggers.py`, `src/sushi/server/app.py` | *(Config frozen in Slice 1)* | `NO_PROXY=127.0.0.1,localhost uv run pytest tests/test_phase9_roster_and_inbox.py` | `feat(roster,inbox): add single-harness 5-profile Roster with write locks and isolated Agent Inbox` |
| **Gate 4B (Chat 3)** | **3** | **Create:** `src/sushi/addons/{__init__,split_rpc,whatsapp,webcam_gestures,gesture_worker}.py`, `deploy/split/{sushi-brain.service,README.md}`, `scripts/eval_3way_race.py`, `prompts/eval/example_race_manifest.json`, `tests/test_phase9_addons_and_eval.py`<br>**Modify:** `pyproject.toml`, `src/sushi/core/memory.py`, `src/sushi/relay/middleware.py`, `src/sushi/server/app.py` | **Deps:** optional `[project.optional-dependencies] gestures = ["opencv-python-headless>=5.0"]` + `mypy` `cv2` override (0 base deps, 0 `torch`/`mediapipe`) | `NO_PROXY=127.0.0.1,localhost uv run pytest tests/test_phase9_addons_and_eval.py tests/test_hybrid_config_and_auth.py` | `feat(addons,eval): add split Tailscale RPC, WhatsApp Routes 1-2, 180s webcam gestures, and 3-way race eval` |
| **Gate 4B (Chat 3)** | **4** | **Create:** `scripts/audit_agentshield.py`, `scripts/verify_phase9.py`, `tests/test_phase9_ast10_and_gate.py`<br>**Modify:** `scripts/agentshield_audit.py`, `skills-lock.json`, `src/sushi/learning/{skill_scanner,skill_loader,skill_distiller}.py`, `README.md`, `implementationprogress.md`, `lessons.md`, `docs/codebase-map/{GRAPH_REPORT.md,graph.json}` | *(None)* | `NO_PROXY=127.0.0.1,localhost uv run pytest tests/test_phase9_ast10_and_gate.py tests/test_skill_distiller_and_scanner.py` | `feat(security,phase9): add OWASP AST10 AgentShield, skills-lock pinning, ablation audit, and v1.0.0 verify_phase9` |

---

## GSTACK REVIEW REPORT

| Review | Trigger | Why | Runs | Status | Findings |
| --- | --- | --- | --- | --- | --- |
| Scope & Consistency (`speckit-analyze`) | Pre-Gate 4 lock-in | Verify `ADR-012`, `constitution.md` v1.1.0, `spec.md`, `design.md`, `plan.md`, `tasks.md` parity | 1 | PASS | Froze Phase 9 `SushiConfig` in Slice 1; mapped all FRs/NFRs to 4 slices; preserved Phase 8 follow-ups out-of-scope |
| Eng Architecture (`gstack-plan-eng-review`) | Pre-Gate 4 lock-in | Validate DAG, RAM/latency ceilings, webhook/RPC auth, and AST10 edge cases | 1 | PASS | Caught `OriginAuthMiddleware` webhook header gap, `[gestures]` optional extra + `mypy` override, and `SkillScanner` `U+E0000–U+E007F` explicit flagging |

VERDICT: APPROVED — Ready for Gate 4A (Chat 2: Slices 1–2) and Gate 4B (Chat 3: Slices 3–4).
NO UNRESOLVED DECISIONS
