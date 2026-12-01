# Graph Report - Sushi V2  (2026-12-01)

## Corpus Check
- 72 files · ~47,834 words
- Verdict: corpus is large enough that graph structure adds value.
- Unclassified: 10 file(s) not represented in the graph (top: (none) 6, .example 1, .template 1)

## Summary
- 928 nodes · 1852 edges · 65 communities (45 shown, 20 thin omitted)
- Extraction: 88% EXTRACTED · 12% INFERRED · 0% AMBIGUOUS · INFERRED: 224 edges (avg confidence: 0.91)
- Token cost: 0 input · 0 output

## Graph Freshness
- Built from commit: `36a5dcea`
- Run `git rev-parse HEAD` and compare to check if the graph is stale.
- Run `graphify update .` after code changes (no API cost).

## Community Hubs (Navigation)
- test_wake_drain_strict_fifo_commit_before_ack_and_flaky_ack_idempotency
- create_app
- Project Sushi (`sushi`) — System Architecture & Design
- verify_phase1b.py
- test_tunnel.py
- test_hybrid_config_and_auth.py
- SushiConfig
- index.ts
- ChatMessage
- 002-wispr-hotkey-and-voice-fallback.md
- 003-forever-free-portable-architecture.md
- sushi
- test_config.py
- Project Sushi (`Sushi`) — Session Summary & Execution Roadmap
- Deep Research & Blueprint Index
- app.js
- _make_test_app
- router.py
- LLMRouter
- .stream
- load_config
- manifest.json
- test_stream_failover_before_first_token_and_midstream_abort
- RouterExhaustedError
- Sushi — Core Persona (`SOUL.md`)
- sw.js
- sushi/__init__.py
- IPRateLimiter
- MockD1PreparedStatement
- SushiMode
- ._build_candidates
- start_tunnel.py
- BaseModel
- package.json
- app.py
- compilerOptions
- MemoryStore
- .commit_relay_event
- auth.py
- OriginAuthMiddleware
- BannedModelError
- test_memory.py
- middleware.py
- ADR 006: Local Windows Session 1 Body, Execution Broker, Watchdog & Voice Wake
- Project Sushi (`sushi`)
- design.md
- test_429_triggers_immediate_failover_and_60s_cooldown
- test_hybrid_funnel_mode_runs_tailscale_funnel_and_prints_relay_url
- test_wake_drain_strict_fifo_commit_before_ack_and_flaky_ack_idempotency
- Phase 1B Deployment Guide — Forever-Free 24/7 Cloudflare Hybrid Relay (`SUSHI_MODE=hybrid`)
- Core Principles
- verify_phase1a.py
- .resolve_approval
- Project Sushi (`sushi`) — Master Agent Rules
- update_graph.py
- RelayClient
- .add_message
- Part B — Hands, Browser & Desktop Voice Wake (Chat 3: Slices 4–7)
- README.md
- Project Sushi (`sushi`) — Implementation Progress
- Project Sushi (`sushi`) — Lessons Learned & Pitfall Guardrails

## God Nodes (most connected - your core abstractions)
1. `create_app()` - 45 edges
2. `MemoryStore` - 44 edges
3. `LLMRouter` - 36 edges
4. `SushiConfig` - 28 edges
5. `WakeDrainWorker` - 24 edges
6. `ChatMessage` - 22 edges
7. `load_config()` - 22 edges
8. `_make_test_app()` - 20 edges
9. `_check_hybrid_e2e_wake_drain_and_rss()` - 19 edges
10. `_make_hybrid_test_app()` - 18 edges

## Surprising Connections (you probably didn't know these)
- `7. Phase 1B Gate 5–6 (Live Cloudflare Worker, Tailscale Funnel & Sleep/Wake Findings)` --references--> `WakeDrainWorker`  [INFERRED]
  lessons.md → src/sushi/relay/wake_drain.py
- `4. Verified Late-2026 Free LLM Fallback Router (`src/sushi/core/router.py`)` --references--> `RouterExhaustedError`  [INFERRED]
  design.md → src/sushi/core/router.py
- `Urgent Alerts (`src/sushi/channels/urgent_alerts.py`)` --references--> `AlertDeliveryError`  [INFERRED]
  design.md → src/sushi/channels/urgent_alerts.py
- `5. Verification Checklist` --references--> `WakeDrainWorker`  [INFERRED]
  docs/deploy_phase1b_relay.md → src/sushi/relay/wake_drain.py
- `Slice 3 — `500 MB`-Capped Process-Tree Watchdog` --references--> `send_urgent_alert()`  [INFERRED]
  tasks.md → src/sushi/channels/urgent_alerts.py

## Import Cycles
- None detected.

## Communities (65 total, 20 thin omitted)

### Community 0 - "test_wake_drain_strict_fifo_commit_before_ack_and_flaky_ack_idempotency"
Cohesion: 0.14
Nodes (5): test_pwa_sleep_banner_sse_fallback_and_sw_exclusions(), test_local_mode_never_creates_wake_drain_worker(), handler(), test_wake_drain_exponential_backoff_on_worker_errors(), test_wake_drain_strict_fifo_commit_before_ack_and_flaky_ack_idempotency()

### Community 1 - "create_app"
Cohesion: 0.09
Nodes (19): Architecture & Dependency DAG (Zero Cycles), `gstack-plan-eng-review` & `speckit-analyze` Findings (Baked Into Slices), Phase 2 Implementation Plan — Local Windows Body, Wake/Wispr & 4-Tier GUI Pyramid, Vertical Slices & RAM Impact Summary, _approval_to_event(), create_app(), auth_me(), _broadcast() (+11 more)

### Community 2 - "Project Sushi (`sushi`) — System Architecture & Design"
Cohesion: 0.07
Nodes (29): 1. Portable Deployment Modes (`SUSHI_MODE`), 2. 4-Tier Execution Pyramid (Windows Interactive Session 1), 3. Hands-Free Wake & Voice Input, 4-Stage Verification Pipeline, 4. Verified Late-2026 Free LLM Fallback Router (`src/sushi/core/router.py`), 5. 3-Tier SQLite WAL+FTS5 + Markdown Memory (`src/sushi/core/memory.py`), 6. Safety Gates & Generalized 4-Stage Verification Loop, 7. Phase 1A PWA Server, WebSocket Envelope, Urgent Alerts & Tunnel Contracts (+21 more)

### Community 3 - "verify_phase1b.py"
Cohesion: 0.17
Nodes (12): _assert_rss_within_budget(), _check_hybrid_e2e_wake_drain_and_rss(), do_GET(), do_POST(), _send_json(), _check_local_mode_server(), main(), _measure_process_tree_rss_mb() (+4 more)

### Community 4 - "test_tunnel.py"
Cohesion: 0.20
Nodes (4): extract_trycloudflare_url(), test_extract_tailscale_https_url(), test_extract_trycloudflare_url(), test_render_qr_ascii_produces_non_empty_grid()

### Community 5 - "test_hybrid_config_and_auth.py"
Cohesion: 0.13
Nodes (8): _make_hybrid_test_app(), test_hybrid_health_requires_origin_auth_and_reports_laptop_online(), test_hybrid_mode_requires_relay_secret_and_https_or_loopback_url(), test_hybrid_origin_middleware_blocks_missing_invalid_and_stale_signatures(), test_hybrid_signed_http_sse_chat_voice_and_ws_proxy_succeed(), test_local_mode_disables_docs_and_checks_auth_before_json_parse(), test_local_mode_does_not_require_origin_headers(), test_local_mode_loads_with_empty_hybrid_fields()

### Community 6 - "SushiConfig"
Cohesion: 0.05
Nodes (29): Phase 1A — All-Local Core + Installable Sushi PWA (`[x]` Complete), Acceptance Gate, Acceptance Gate, Acceptance Gate, Acceptance Gate, Acceptance Gate, Acceptance Gate, Functional Requirements (+21 more)

### Community 7 - "index.ts"
Cohesion: 0.06
Nodes (80): buildLogoutCookie(), buildSessionCookie(), checkEdgeRateLimit(), constantTimeEqual(), encoder, extractClientIp(), getCookie(), importSessionHmacKey() (+72 more)

### Community 8 - "ChatMessage"
Cohesion: 0.11
Nodes (10): _make_config(), test_5xx_performs_one_jittered_retry_before_failover(), fake_sleep(), test_critic_profile_excludes_gemini_family(), test_exhausted_providers_raises_structured_error(), test_fast_profile_happy_path_uses_gemini_38_flash(), handler(), test_provider_override_uses_provider_default_model_and_infer_nim() (+2 more)

### Community 16 - "test_config.py"
Cohesion: 0.16
Nodes (5): test_cli_rejects_non_loopback_bind_without_explicit_flag(), test_cli_start_invokes_server_runner_on_loopback(), test_cli_status_prints_summary(), test_default_config_values(), test_loads_from_env_file_with_environ_override()

### Community 17 - "Project Sushi (`Sushi`) — Session Summary & Execution Roadmap"
Cohesion: 0.20
Nodes (9): 1. Core Architectural Decisions, 2. Completed vs. Current State, 3. `.env` Setup Checklist (`D:\Sushi V2\.env`), 4. Next Steps Execution Sequence, 5. Standard Cross-Chat Handoff Snippets, Project Sushi (`Sushi`) — Session Summary & Execution Roadmap, Step 1: Build Phase 1A in a Fresh Antigravity Chat, Step 2: Launch & Install Sushi on Your Phone (+1 more)

### Community 19 - "app.js"
Cohesion: 0.09
Nodes (27): appendMessage(), approvalsTray, appView, audioChunks, chatFeed, checkRelayHealth(), composerForm, connectWebSocket() (+19 more)

### Community 20 - "_make_test_app"
Cohesion: 0.11
Nodes (10): _make_test_app(), test_cookie_authenticated_ws_and_http_approvals(), test_create_app_rejects_banned_stt_model(), test_health_and_pwa_static_shell(), test_login_cookie_attributes_and_ip_lockout(), test_pwa_png_icons_safe_area_and_mobile_js_guards(), test_voice_rejects_unauthenticated_before_reading_multipart(), test_voice_upload_requires_auth_enforces_10mb_and_forwards_to_groq() (+2 more)

### Community 21 - "router.py"
Cohesion: 0.18
Nodes (7): _build_gemini_body(), _Candidate, _CandidateAttemptError, ChatMessage, _extract_gemini_text(), _extract_openai_text(), _extract_sse_delta()

### Community 22 - "LLMRouter"
Cohesion: 0.17
Nodes (5): _run_live_smoke(), LLMRouter, RouterResponse, test_no_keys_configured_raises_structured_error(), test_router_init_validates_banned_config_models()

### Community 23 - ".stream"
Cohesion: 0.19
Nodes (5): _profile_timeout(), ProviderFailure, RouterExhaustedError, StreamChunk, TaskProfile

### Community 24 - "load_config"
Cohesion: 0.15
Nodes (7): ConfigError, load_config(), _parse_bool(), _parse_int(), SecurityPolicyError, test_invalid_sushi_mode_raises(), test_ram_ceiling_enforcement()

### Community 25 - "manifest.json"
Cohesion: 0.20
Nodes (9): background_color, description, display, icons, name, scope, short_name, start_url (+1 more)

### Community 30 - "sushi/__init__.py"
Cohesion: 0.17
Nodes (4): _build_parser(), main(), _run_server(), test_package_imports()

### Community 32 - "MockD1PreparedStatement"
Cohesion: 0.17
Nodes (3): 6. Phase 1B Gate 4 (Cloudflare Worker & Hybrid Relay Implementation Notes), MockD1Database, MockD1PreparedStatement

### Community 33 - "SushiMode"
Cohesion: 0.25
Nodes (3): SushiMode, test_locked_security_flags_cannot_be_disabled(), test_valid_sushi_modes()

### Community 35 - "start_tunnel.py"
Cohesion: 0.13
Nodes (8): extract_tailscale_https_url(), _print_banner(), _probe_tailscale(), render_qr_ascii(), select_provider(), start_tunnel(), TunnelError, test_select_provider_prefers_tailscale_then_cloudflared()

### Community 36 - "BaseModel"
Cohesion: 0.29
Nodes (3): ApprovalDecisionPayload, ChatPayload, LoginPayload

### Community 37 - "package.json"
Cohesion: 0.12
Nodes (18): @cloudflare/workers-types, typescript, vitest, wrangler, devDependencies, @cloudflare/workers-types@^5.20261127.1, typescript@^5.8.2, vitest@^3.1.1 (+10 more)

### Community 39 - "compilerOptions"
Cohesion: 0.13
Nodes (14): compilerOptions, exactOptionalPropertyTypes, lib, module, moduleResolution, noEmit, noFallthroughCasesInSwitch, noImplicitReturns (+6 more)

### Community 40 - "MemoryStore"
Cohesion: 0.24
Nodes (5): MemoryStore, Part A — Core Local Body (Chat 2: Slices 1–3), Slice 1 — Config Aliases, Execution Safety Gate & OS Primitives, Slice 2 — `<50 ms` Regex Fast-Path, Slice 3 — `500 MB`-Capped Process-Tree Watchdog

### Community 42 - "auth.py"
Cohesion: 0.13
Nodes (10): auth_login(), _derive_signing_key(), extract_client_ip(), is_allowed_ws_origin(), is_https_connection(), _normalize_host_port(), sign_session_token(), verify_app_secret() (+2 more)

### Community 44 - "BannedModelError"
Cohesion: 0.28
Nodes (4): BannedModelError, validate_model_allowed(), test_banned_models_rejected_at_runtime_and_startup(), test_validate_model_allowed_rejects_banned_provider()

### Community 45 - "test_memory.py"
Cohesion: 0.27
Nodes (5): _setup_store(), test_fts5_bm25_recall_and_12k_prompt_budget(), test_tier1_window_prunes_to_20_turns_and_6000_chars(), test_tier3_markdown_write_requires_red_approval_and_is_idempotent(), test_wal_pragmas_and_user_md_bootstrap()

### Community 46 - "middleware.py"
Cohesion: 0.12
Nodes (5): RelayClientError, RelayQueueItem, sign_origin_headers(), verify_origin_headers(), test_relay_client_signs_queue_and_ack_requests()

### Community 47 - "ADR 006: Local Windows Session 1 Body, Execution Broker, Watchdog & Voice Wake"
Cohesion: 0.67
Nodes (3): ADR 006: Local Windows Session 1 Body, Execution Broker, Watchdog & Voice Wake, Consequences, Decision

### Community 48 - "Project Sushi (`sushi`)"
Cohesion: 0.67
Nodes (3): Key Documents, Project Sushi (`sushi`), Quick Start

### Community 49 - "design.md"
Cohesion: 0.24
Nodes (3): ADR 001: Official Meta WhatsApp Business Cloud API (`hermes whatsapp-cloud`), ADR 004: Installable Sushi PWA Mobile App (Superseding ADR 001 for Phase 1A), ADR 005: Forever-Free Cloudflare Hybrid Relay (`SUSHI_MODE=hybrid`)

### Community 51 - "test_hybrid_funnel_mode_runs_tailscale_funnel_and_prints_relay_url"
Cohesion: 0.17
Nodes (4): _load_env_hint(), main(), test_funnel_flag_requires_running_tailscale(), test_hybrid_funnel_mode_runs_tailscale_funnel_and_prints_relay_url()

### Community 53 - "Phase 1B Deployment Guide — Forever-Free 24/7 Cloudflare Hybrid Relay (`SUSHI_MODE=hybrid`)"
Cohesion: 0.29
Nodes (6): 1. Prerequisites, 2. Provision Cloudflare D1 & Worker (`relay/`), 3. Set Worker Secrets (NEVER in `wrangler.toml`), 4. Configure Local Laptop (`.env`) & Tailscale Funnel, 5. Verification Checklist, Phase 1B Deployment Guide — Forever-Free 24/7 Cloudflare Hybrid Relay (`SUSHI_MODE=hybrid`)

### Community 54 - "Core Principles"
Cohesion: 0.25
Nodes (8): Core Principles, I. Forever-Free, Open-Source Portability (NON-NEGOTIABLE), II. Low-RAM Discipline (`<= 384 MB` Target / `500 MB` Hard Cap), III. Windows Interactive Session 1 Execution, IV. Tiered Permission Gates & Locked Security Defaults, V. Generalized 4-Stage Verification & Fail-Loud Discipline, VI. Official Channels & Verified Late-2026 Free Endpoints, VII. Test-Driven Development, Modularity & Atomic Commits

### Community 55 - "verify_phase1a.py"
Cohesion: 0.32
Nodes (6): _check_banned_models(), _check_live_server_and_rss(), main(), _measure_process_tree_rss_mb(), _pick_port(), _run_cmd()

### Community 57 - ".resolve_approval"
Cohesion: 0.16
Nodes (5): _check_memory_fts_roundtrip(), ApprovalRecord, _parse_iso(), _utc_now(), test_tier3_deny_and_path_traversal_and_expiry()

### Community 59 - "Project Sushi (`sushi`) — Master Agent Rules"
Cohesion: 0.25
Nodes (7): 1. Environment, Paths & Cross-Machine Rules, 2. Graphify-First Codebase Navigation Rule, 3. Permanent Architectural Laws (Summary), 4. Mandatory Start-of-Chat & End-of-Chat Handoff Protocol, End of Every Chat, Project Sushi (`sushi`) — Master Agent Rules, Start of Every Chat

### Community 62 - "update_graph.py"
Cohesion: 0.33
Nodes (3): find_graphify_executable(), main(), update_graph()

### Community 65 - "RelayClient"
Cohesion: 0.09
Nodes (8): 1. Phase 1B Closure Summary, 2. Next Session Boot (`Phase 2`), Project Sushi (`sushi`) — Phase 1B → Phase 2 Handoff, Phase 1B — Cloudflare Worker 24/7 Hybrid Relay (`SUSHI_MODE=hybrid`) (`[x]` Complete), 5. Phase 1B Gate 3 (Hybrid Relay Engineering Review Guardrails), RelayClient, OriginAuthMiddleware, WakeDrainWorker

### Community 67 - "Part B — Hands, Browser & Desktop Voice Wake (Chat 3: Slices 4–7)"
Cohesion: 0.29
Nodes (6): Part B — Hands, Browser & Desktop Voice Wake (Chat 3: Slices 4–7), Phase 2 Tasks — Local Windows Body, Wake/Wispr & 4-Tier GUI Pyramid, Slice 4 — Unified Cua Driver + Windows-MCP Adapter, Slice 5 — Lightweight CDP Browser Harness, Slice 6 — Desktop Voice Wake (Double-Clap DSP + Silero VAD ONNX + Wispr/Groq), Slice 7 — End-to-End Phase 2 Verification, Session 1 Installer & Closure

### Community 68 - "README.md"
Cohesion: 0.22
Nodes (5): Project Sushi (`sushi`) — Canonical Glossary, Development Workflow & Quality Gates, Governance, Project Sushi Constitution, Technology & Workspace Constraints

### Community 69 - "Project Sushi (`sushi`) — Implementation Progress"
Cohesion: 0.33
Nodes (5): Phase 0 — Greenfield Setup & Persistent Environment (`[x]` Complete), Phase 2 — Local Windows Body, Wake/Wispr & 4-Tier GUI Pyramid (`[~]` In Progress — Gate 3 Complete), Phase 3 — Generalized 4-Stage Verification Loop & Antigravity Bridge (`[ ]` Pending), Phase 4 — Hardening, BYO Linux Split Bundle & 72h Soak Test (`[ ]` Pending), Project Sushi (`sushi`) — Implementation Progress

### Community 70 - "Project Sushi (`sushi`) — Lessons Learned & Pitfall Guardrails"
Cohesion: 0.29
Nodes (7): 1. `sushi-v1-archive` Architectural & Code Pitfalls (DO NOT REPEAT), 2. Retired / Banned Late-2026 LLM Endpoints (HARD REJECT), 3. Workspace & Tooling Notes, 4. Phase 1A Gate 5 (ACR Security & Mobile PWA Guardrails), 7. Phase 1B Gate 5–6 (Live Cloudflare Worker, Tailscale Funnel & Sleep/Wake Findings), 8. Phase 2 Gate 3 (Windows Body & Voice Engineering Review Guardrails), Project Sushi (`sushi`) — Lessons Learned & Pitfall Guardrails

## Knowledge Gaps
- **1 isolated node(s):** `sushi`
  These have ≤1 connection - possible missing edges or undocumented components. (Counts symbols only; 451 node(s) total have ≤1 connection when file, concept and rationale nodes are included.)
- **20 thin communities (<3 nodes) omitted from report** — run `graphify query` to explore isolated nodes.

## Suggested Questions
_Questions this graph is uniquely positioned to answer:_

- **Why does `Project Sushi (`sushi`) — Lessons Learned & Pitfall Guardrails` connect `Project Sushi (`sushi`) — Lessons Learned & Pitfall Guardrails` to `MockD1PreparedStatement`, `RelayClient`, `README.md`?**
  _High betweenness centrality (0.225) - this node is a cross-community bridge._
- **Are the 3 inferred relationships involving `create_app()` (e.g. with `.validate()` and `OriginAuthMiddleware`) actually correct?**
  _`create_app()` has 3 INFERRED edges - model-reasoned connections that need verification._
- **What connects `sushi` to the rest of the system?**
  _1 weakly-connected nodes found - possible documentation gaps or missing edges._
- **Should `test_wake_drain_strict_fifo_commit_before_ack_and_flaky_ack_idempotency` be split into smaller, more focused modules?**
  _Cohesion score 0.14166666666666666 - nodes in this community are weakly interconnected._
- **Why does `6. Phase 1B Gate 4 (Cloudflare Worker & Hybrid Relay Implementation Notes)` connect `MockD1PreparedStatement` to `Project Sushi (`sushi`) — Lessons Learned & Pitfall Guardrails`?**
  _High betweenness centrality (0.207) - this node is a cross-community bridge._
- **Are the 15 inferred relationships involving `MemoryStore` (e.g. with `Local FastAPI Hybrid Additions (`src/sushi/relay/`)` and ``gstack-plan-eng-review` & `speckit-analyze` Findings (Baked Into Slices)`) actually correct?**
  _`MemoryStore` has 15 INFERRED edges - model-reasoned connections that need verification._
- **Should `create_app` be split into smaller, more focused modules?**
  _Cohesion score 0.0873440285204991 - nodes in this community are weakly interconnected._