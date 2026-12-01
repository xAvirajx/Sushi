# Graph Report - Sushi V2  (2026-12-01)

## Corpus Check
- 72 files · ~46,649 words
- Verdict: corpus is large enough that graph structure adds value.
- Unclassified: 10 file(s) not represented in the graph (top: (none) 6, .example 1, .template 1)

## Summary
- 923 nodes · 1855 edges · 63 communities (39 shown, 24 thin omitted)
- Extraction: 87% EXTRACTED · 13% INFERRED · 0% AMBIGUOUS · INFERRED: 232 edges (avg confidence: 0.91)
- Token cost: 0 input · 0 output

## Graph Freshness
- Built from commit: `8d635b2c`
- Run `git rev-parse HEAD` and compare to check if the graph is stale.
- Run `graphify update .` after code changes (no API cost).

## Community Hubs (Navigation)
- test_wake_drain_strict_fifo_commit_before_ack_and_flaky_ack_idempotency
- create_app
- Project Sushi (`sushi`) — System Architecture & Design
- verify_phase1b.py
- SushiConfig
- test_hybrid_config_and_auth.py
- send_urgent_alert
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
- OriginAuthMiddleware
- ._build_candidates
- start_tunnel.py
- _check_memory_fts_roundtrip
- package.json
- middleware.py
- compilerOptions
- MemoryStore
- WakeDrainWorker
- auth.py
- OriginAuthMiddleware
- BannedModelError
- test_memory.py
- verify_origin_headers
- test_cli_start_invokes_server_runner_on_loopback
- memory.py
- README.md
- test_429_triggers_immediate_failover_and_60s_cooldown
- test_hybrid_funnel_mode_runs_tailscale_funnel_and_prints_relay_url
- test_wake_drain_strict_fifo_commit_before_ack_and_flaky_ack_idempotency
- Phase 1B Deployment Guide — Forever-Free 24/7 Cloudflare Hybrid Relay (`SUSHI_MODE=hybrid`)
- test_wake_drain_exponential_backoff_on_worker_errors
- verify_phase1a.py
- .resolve_approval
- BaseModel
- extract_trycloudflare_url
- update_graph.py
- RelayClient
- .commit_relay_event
- Phase 1B Tasks — Forever-Free 24/7 Cloudflare Hybrid Relay (`SUSHI_MODE=hybrid`)

## God Nodes (most connected - your core abstractions)
1. `create_app()` - 46 edges
2. `MemoryStore` - 43 edges
3. `LLMRouter` - 35 edges
4. `SushiConfig` - 28 edges
5. `WakeDrainWorker` - 26 edges
6. `load_config()` - 23 edges
7. `ChatMessage` - 22 edges
8. `_make_test_app()` - 20 edges
9. `RelayClient` - 19 edges
10. `_check_hybrid_e2e_wake_drain_and_rss()` - 19 edges

## Surprising Connections (you probably didn't know these)
- `4. Verified Late-2026 Free LLM Fallback Router (`src/sushi/core/router.py`)` --references--> `RouterExhaustedError`  [INFERRED]
  design.md → src/sushi/core/router.py
- `Urgent Alerts (`src/sushi/channels/urgent_alerts.py`)` --references--> `AlertDeliveryError`  [INFERRED]
  design.md → src/sushi/channels/urgent_alerts.py
- `5. Verification Checklist` --references--> `WakeDrainWorker`  [INFERRED]
  docs/deploy_phase1b_relay.md → src/sushi/relay/wake_drain.py
- `7. Phase 1B Gate 5–6 (Live Cloudflare Worker, Tailscale Funnel & Sleep/Wake Findings)` --references--> `WakeDrainWorker`  [INFERRED]
  lessons.md → src/sushi/relay/wake_drain.py
- `1. Phase 1B Closure Summary` --references--> `OriginAuthMiddleware`  [INFERRED]
  HANDOFF.md → src/sushi/relay/middleware.py

## Import Cycles
- None detected.

## Communities (63 total, 24 thin omitted)

### Community 0 - "test_wake_drain_strict_fifo_commit_before_ack_and_flaky_ack_idempotency"
Cohesion: 0.18
Nodes (4): RelayClientError, test_relay_client_signs_queue_and_ack_requests(), handler(), test_wake_drain_strict_fifo_commit_before_ack_and_flaky_ack_idempotency()

### Community 1 - "create_app"
Cohesion: 0.10
Nodes (14): _approval_to_event(), create_app(), auth_me(), _broadcast(), chat_sse(), event_stream(), list_approvals(), _parse_profile() (+6 more)

### Community 2 - "Project Sushi (`sushi`) — System Architecture & Design"
Cohesion: 0.07
Nodes (29): 1. Portable Deployment Modes (`SUSHI_MODE`), 2. 4-Tier Execution Pyramid (Windows Interactive Session 1), 3. Hands-Free Wake & Voice Input, 4-Stage Verification Pipeline, 4. Verified Late-2026 Free LLM Fallback Router (`src/sushi/core/router.py`), 5. 3-Tier SQLite WAL+FTS5 + Markdown Memory (`src/sushi/core/memory.py`), 6. Safety Gates & Generalized 4-Stage Verification Loop, 7. Phase 1A PWA Server, WebSocket Envelope, Urgent Alerts & Tunnel Contracts (+21 more)

### Community 3 - "verify_phase1b.py"
Cohesion: 0.22
Nodes (8): _assert_rss_within_budget(), _check_hybrid_e2e_wake_drain_and_rss(), _check_local_mode_server(), main(), _measure_process_tree_rss_mb(), _pick_free_port(), _run_cmd(), _terminate_proc()

### Community 4 - "SushiConfig"
Cohesion: 0.24
Nodes (4): SecurityPolicyError, SushiConfig, _stream_chat_turn(), Slice 1 — Config, `SUSHI_MODE=hybrid` Validation & ASGI Origin Auth Middleware

### Community 5 - "test_hybrid_config_and_auth.py"
Cohesion: 0.13
Nodes (7): _make_hybrid_test_app(), test_hybrid_health_requires_origin_auth_and_reports_laptop_online(), test_hybrid_mode_requires_relay_secret_and_https_or_loopback_url(), test_hybrid_origin_middleware_blocks_missing_invalid_and_stale_signatures(), test_local_mode_disables_docs_and_checks_auth_before_json_parse(), test_local_mode_does_not_require_origin_headers(), test_local_mode_loads_with_empty_hybrid_fields()

### Community 6 - "send_urgent_alert"
Cohesion: 0.06
Nodes (28): Phase 1A — All-Local Core + Installable Sushi PWA (`[x]` Complete), Acceptance Gate, Acceptance Gate, Acceptance Gate, Acceptance Gate, Acceptance Gate, Acceptance Gate, Functional Requirements (+20 more)

### Community 7 - "index.ts"
Cohesion: 0.06
Nodes (80): buildLogoutCookie(), buildSessionCookie(), checkEdgeRateLimit(), constantTimeEqual(), encoder, extractClientIp(), getCookie(), importSessionHmacKey() (+72 more)

### Community 8 - "ChatMessage"
Cohesion: 0.11
Nodes (10): _make_config(), test_5xx_performs_one_jittered_retry_before_failover(), fake_sleep(), test_critic_profile_excludes_gemini_family(), test_exhausted_providers_raises_structured_error(), test_fast_profile_happy_path_uses_gemini_38_flash(), handler(), test_provider_override_uses_provider_default_model_and_infer_nim() (+2 more)

### Community 16 - "test_config.py"
Cohesion: 0.14
Nodes (7): SushiMode, test_cli_rejects_non_loopback_bind_without_explicit_flag(), test_cli_status_prints_summary(), test_default_config_values(), test_loads_from_env_file_with_environ_override(), test_locked_security_flags_cannot_be_disabled(), test_valid_sushi_modes()

### Community 17 - "Project Sushi (`Sushi`) — Session Summary & Execution Roadmap"
Cohesion: 0.20
Nodes (9): 1. Core Architectural Decisions, 2. Completed vs. Current State, 3. `.env` Setup Checklist (`D:\Sushi V2\.env`), 4. Next Steps Execution Sequence, 5. Standard Cross-Chat Handoff Snippets, Project Sushi (`Sushi`) — Session Summary & Execution Roadmap, Step 1: Build Phase 1A in a Fresh Antigravity Chat, Step 2: Launch & Install Sushi on Your Phone (+1 more)

### Community 19 - "app.js"
Cohesion: 0.09
Nodes (27): appendMessage(), approvalsTray, appView, audioChunks, chatFeed, checkRelayHealth(), composerForm, connectWebSocket() (+19 more)

### Community 20 - "_make_test_app"
Cohesion: 0.10
Nodes (11): _make_test_app(), test_cookie_authenticated_ws_and_http_approvals(), test_create_app_rejects_banned_stt_model(), test_health_and_pwa_static_shell(), test_login_cookie_attributes_and_ip_lockout(), test_pwa_png_icons_safe_area_and_mobile_js_guards(), test_voice_rejects_unauthenticated_before_reading_multipart(), test_voice_upload_requires_auth_enforces_10mb_and_forwards_to_groq() (+3 more)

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
Cohesion: 0.19
Nodes (6): ConfigError, load_config(), _parse_bool(), _parse_int(), test_invalid_sushi_mode_raises(), test_ram_ceiling_enforcement()

### Community 25 - "manifest.json"
Cohesion: 0.20
Nodes (9): background_color, description, display, icons, name, scope, short_name, start_url (+1 more)

### Community 30 - "sushi/__init__.py"
Cohesion: 0.17
Nodes (4): _build_parser(), main(), _run_server(), test_package_imports()

### Community 32 - "MockD1PreparedStatement"
Cohesion: 0.11
Nodes (9): 1. `sushi-v1-archive` Architectural & Code Pitfalls (DO NOT REPEAT), 2. Retired / Banned Late-2026 LLM Endpoints (HARD REJECT), 3. Workspace & Tooling Notes, 4. Phase 1A Gate 5 (ACR Security & Mobile PWA Guardrails), 6. Phase 1B Gate 4 (Cloudflare Worker & Hybrid Relay Implementation Notes), 7. Phase 1B Gate 5–6 (Live Cloudflare Worker, Tailscale Funnel & Sleep/Wake Findings), Project Sushi (`sushi`) — Lessons Learned & Pitfall Guardrails, MockD1Database (+1 more)

### Community 33 - "OriginAuthMiddleware"
Cohesion: 0.25
Nodes (6): Phase 1B — Cloudflare Worker 24/7 Hybrid Relay (`SUSHI_MODE=hybrid`) (`[x]` Complete), Architecture & Request Flow Summary, Engineering Review Findings & Edge-Case Guards (Baked Into Slices), Phase 1B Implementation Plan — Forever-Free 24/7 Cloudflare Hybrid Relay (`SUSHI_MODE=hybrid`), Vertical Slices Overview, OriginAuthMiddleware

### Community 35 - "start_tunnel.py"
Cohesion: 0.12
Nodes (10): extract_tailscale_https_url(), _load_env_hint(), main(), _print_banner(), _probe_tailscale(), render_qr_ascii(), select_provider(), start_tunnel() (+2 more)

### Community 37 - "package.json"
Cohesion: 0.12
Nodes (18): @cloudflare/workers-types, typescript, vitest, wrangler, devDependencies, @cloudflare/workers-types@^5.20261127.1, typescript@^5.8.2, vitest@^3.1.1 (+10 more)

### Community 38 - "middleware.py"
Cohesion: 0.12
Nodes (3): _wait_for_health(), RelayQueueItem, sign_origin_headers()

### Community 39 - "compilerOptions"
Cohesion: 0.13
Nodes (14): compilerOptions, exactOptionalPropertyTypes, lib, module, moduleResolution, noEmit, noFallthroughCasesInSwitch, noImplicitReturns (+6 more)

### Community 42 - "auth.py"
Cohesion: 0.13
Nodes (11): 5. Phase 1B Gate 3 (Hybrid Relay Engineering Review Guardrails), auth_login(), _derive_signing_key(), extract_client_ip(), is_allowed_ws_origin(), is_https_connection(), _normalize_host_port(), sign_session_token() (+3 more)

### Community 44 - "BannedModelError"
Cohesion: 0.28
Nodes (4): BannedModelError, validate_model_allowed(), test_banned_models_rejected_at_runtime_and_startup(), test_validate_model_allowed_rejects_banned_provider()

### Community 45 - "test_memory.py"
Cohesion: 0.27
Nodes (5): _setup_store(), test_fts5_bm25_recall_and_12k_prompt_budget(), test_tier1_window_prunes_to_20_turns_and_6000_chars(), test_tier3_markdown_write_requires_red_approval_and_is_idempotent(), test_wal_pragmas_and_user_md_bootstrap()

### Community 46 - "verify_origin_headers"
Cohesion: 0.50
Nodes (4): do_GET(), do_POST(), _send_json(), verify_origin_headers()

### Community 49 - "README.md"
Cohesion: 0.05
Nodes (34): 1. Environment, Paths & Cross-Machine Rules, 2. Graphify-First Codebase Navigation Rule, 3. Permanent Architectural Laws (Summary), 4. Mandatory Start-of-Chat & End-of-Chat Handoff Protocol, End of Every Chat, Project Sushi (`sushi`) — Master Agent Rules, Start of Every Chat, ADR 001: Official Meta WhatsApp Business Cloud API (`hermes whatsapp-cloud`) (+26 more)

### Community 51 - "test_hybrid_funnel_mode_runs_tailscale_funnel_and_prints_relay_url"
Cohesion: 0.14
Nodes (4): test_extract_tailscale_https_url(), test_funnel_flag_requires_running_tailscale(), test_hybrid_funnel_mode_runs_tailscale_funnel_and_prints_relay_url(), test_render_qr_ascii_produces_non_empty_grid()

### Community 52 - "test_wake_drain_strict_fifo_commit_before_ack_and_flaky_ack_idempotency"
Cohesion: 0.13
Nodes (3): test_pwa_sleep_banner_sse_fallback_and_sw_exclusions(), test_local_mode_never_creates_wake_drain_worker(), test_memory_relay_event_idempotency()

### Community 53 - "Phase 1B Deployment Guide — Forever-Free 24/7 Cloudflare Hybrid Relay (`SUSHI_MODE=hybrid`)"
Cohesion: 0.29
Nodes (6): 1. Prerequisites, 2. Provision Cloudflare D1 & Worker (`relay/`), 3. Set Worker Secrets (NEVER in `wrangler.toml`), 4. Configure Local Laptop (`.env`) & Tailscale Funnel, 5. Verification Checklist, Phase 1B Deployment Guide — Forever-Free 24/7 Cloudflare Hybrid Relay (`SUSHI_MODE=hybrid`)

### Community 55 - "verify_phase1a.py"
Cohesion: 0.29
Nodes (6): _check_banned_models(), _check_live_server_and_rss(), main(), _measure_process_tree_rss_mb(), _pick_port(), _run_cmd()

### Community 57 - ".resolve_approval"
Cohesion: 0.18
Nodes (4): ApprovalError, ApprovalRecord, _parse_iso(), test_tier3_deny_and_path_traversal_and_expiry()

### Community 59 - "BaseModel"
Cohesion: 0.29
Nodes (3): ApprovalDecisionPayload, ChatPayload, LoginPayload

### Community 62 - "update_graph.py"
Cohesion: 0.33
Nodes (3): find_graphify_executable(), main(), update_graph()

### Community 65 - "RelayClient"
Cohesion: 0.18
Nodes (4): 1. Phase 1B Closure Summary, 2. Next Session Boot (`Phase 2`), Project Sushi (`sushi`) — Phase 1B → Phase 2 Handoff, RelayClient

### Community 67 - "Phase 1B Tasks — Forever-Free 24/7 Cloudflare Hybrid Relay (`SUSHI_MODE=hybrid`)"
Cohesion: 0.40
Nodes (4): Phase 1B Tasks — Forever-Free 24/7 Cloudflare Hybrid Relay (`SUSHI_MODE=hybrid`), Slice 2 — Cloudflare Worker TypeScript Scaffold (`relay/`) & Vitest Suite, Slice 4 — Zero-Build PWA Sleep/Queued UX & Permanent Tunnel Funnel Support, Slice 5 — End-to-End Phase 1B Verification, Deployment Guide & Graphify Refresh

## Knowledge Gaps
- **1 isolated node(s):** `sushi`
  These have ≤1 connection - possible missing edges or undocumented components. (Counts symbols only; 449 node(s) total have ≤1 connection when file, concept and rationale nodes are included.)
- **24 thin communities (<3 nodes) omitted from report** — run `graphify query` to explore isolated nodes.

## Suggested Questions
_Questions this graph is uniquely positioned to answer:_

- **Why does `Project Sushi (`sushi`) — Lessons Learned & Pitfall Guardrails` connect `MockD1PreparedStatement` to `README.md`, `auth.py`?**
  _High betweenness centrality (0.223) - this node is a cross-community bridge._
- **Are the 4 inferred relationships involving `create_app()` (e.g. with `.validate()` and `OriginAuthMiddleware`) actually correct?**
  _`create_app()` has 4 INFERRED edges - model-reasoned connections that need verification._
- **What connects `sushi` to the rest of the system?**
  _1 weakly-connected nodes found - possible documentation gaps or missing edges._
- **Should `create_app` be split into smaller, more focused modules?**
  _Cohesion score 0.10098522167487685 - nodes in this community are weakly interconnected._
- **Why does `MockD1PreparedStatement` connect `MockD1PreparedStatement` to `index.ts`?**
  _High betweenness centrality (0.195) - this node is a cross-community bridge._
- **Are the 14 inferred relationships involving `MemoryStore` (e.g. with `Local FastAPI Hybrid Additions (`src/sushi/relay/`)` and `Engineering Review Findings & Edge-Case Guards (Baked Into Slices)`) actually correct?**
  _`MemoryStore` has 14 INFERRED edges - model-reasoned connections that need verification._
- **Should `Project Sushi (`sushi`) — System Architecture & Design` be split into smaller, more focused modules?**
  _Cohesion score 0.06896551724137931 - nodes in this community are weakly interconnected._