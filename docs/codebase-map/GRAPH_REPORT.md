# Graph Report - Sushi V2  (2026-12-01)

## Corpus Check
- 71 files · ~41,626 words
- Verdict: corpus is large enough that graph structure adds value.
- Unclassified: 10 file(s) not represented in the graph (top: (none) 6, .example 1, .template 1)

## Summary
- 895 nodes · 1812 edges · 62 communities (40 shown, 22 thin omitted)
- Extraction: 87% EXTRACTED · 13% INFERRED · 0% AMBIGUOUS · INFERRED: 239 edges (avg confidence: 0.91)
- Token cost: 0 input · 0 output

## Graph Freshness
- Built from commit: `2f9374b6`
- Run `git rev-parse HEAD` and compare to check if the graph is stale.
- Run `graphify update .` after code changes (no API cost).

## Community Hubs (Navigation)
- Project Sushi (`sushi`) — Phased Functional Specification
- app.py
- Project Sushi (`sushi`) — System Architecture & Design
- verify_phase1b.py
- Project Sushi (`sushi`) — Master Agent Rules
- .resolve_approval
- verify_phase1a.py
- index.ts
- ChatMessage
- 002-wispr-hotkey-and-voice-fallback.md
- 003-forever-free-portable-architecture.md
- sushi
- test_config.py
- Project Sushi (`Sushi`) — Session Summary & Execution Roadmap
- Deep Research & Blueprint Index
- app.js
- test_hybrid_config_and_auth.py
- router.py
- LLMRouter
- .stream
- config.py
- manifest.json
- test_stream_failover_before_first_token_and_midstream_abort
- RouterExhaustedError
- Sushi — Core Persona (`SOUL.md`)
- sw.js
- sushi/__init__.py
- IPRateLimiter
- MockD1PreparedStatement
- ._build_candidates
- test_429_triggers_immediate_failover_and_60s_cooldown
- start_tunnel.py
- SushiMode
- package.json
- middleware.py
- compilerOptions
- .commit_relay_event
- WakeDrainWorker
- test_memory.py
- OriginAuthMiddleware
- BannedModelError
- MemoryStore
- _check_memory_fts_roundtrip
- RelayClientError
- memory.py
- plan.md
- Core Principles
- ._apply_item_locally
- test_wake_drain_strict_fifo_commit_before_ack_and_flaky_ack_idempotency
- Phase 1B Deployment Guide — Forever-Free 24/7 Cloudflare Hybrid Relay (`SUSHI_MODE=hybrid`)
- README.md
- RelayClient
- Project Sushi (`sushi`) — Implementation Progress
- verify_origin_headers
- Project Sushi Constitution
- Phase 1B Tasks — Forever-Free 24/7 Cloudflare Hybrid Relay (`SUSHI_MODE=hybrid`)
- 004-sushi-pwa-mobile-app.md
- Phase 2 — Local Windows Body, Wake/Wispr & 4-Tier GUI Pyramid

## God Nodes (most connected - your core abstractions)
1. `create_app()` - 51 edges
2. `MemoryStore` - 43 edges
3. `LLMRouter` - 35 edges
4. `SushiConfig` - 27 edges
5. `WakeDrainWorker` - 24 edges
6. `load_config()` - 23 edges
7. `ChatMessage` - 22 edges
8. `_make_test_app()` - 20 edges
9. `_check_hybrid_e2e_wake_drain_and_rss()` - 19 edges
10. `RelayClient` - 18 edges

## Surprising Connections (you probably didn't know these)
- `Urgent Alerts (`src/sushi/channels/urgent_alerts.py`)` --references--> `AlertDeliveryError`  [INFERRED]
  design.md → src/sushi/channels/urgent_alerts.py
- `4. Verified Late-2026 Free LLM Fallback Router (`src/sushi/core/router.py`)` --references--> `RouterExhaustedError`  [INFERRED]
  design.md → src/sushi/core/router.py
- `Vertical Slices Overview` --references--> `OriginAuthMiddleware`  [INFERRED]
  plan.md → src/sushi/relay/middleware.py
- `5. Verification Checklist` --references--> `WakeDrainWorker`  [INFERRED]
  docs/deploy_phase1b_relay.md → src/sushi/relay/wake_drain.py
- `Local FastAPI Hybrid Additions (`src/sushi/relay/`)` --references--> `MemoryStore`  [INFERRED]
  design.md → src/sushi/core/memory.py

## Import Cycles
- None detected.

## Communities (62 total, 22 thin omitted)

### Community 0 - "Project Sushi (`sushi`) — Phased Functional Specification"
Cohesion: 0.14
Nodes (14): Acceptance Gate, Acceptance Gate, Acceptance Gate, Acceptance Gate, Functional Requirements, Functional Requirements, Functional Requirements, Overview (+6 more)

### Community 1 - "app.py"
Cohesion: 0.06
Nodes (27): Engineering Review Findings & Edge-Case Guards (Baked Into Slices), _approval_to_event(), ApprovalDecisionPayload, ChatPayload, create_app(), auth_login(), auth_me(), _broadcast() (+19 more)

### Community 2 - "Project Sushi (`sushi`) — System Architecture & Design"
Cohesion: 0.09
Nodes (22): 1. Portable Deployment Modes (`SUSHI_MODE`), 2. 4-Tier Execution Pyramid (Windows Interactive Session 1), 3. Hands-Free Wake & Voice Input, 4-Stage Verification Pipeline, 4. Verified Late-2026 Free LLM Fallback Router (`src/sushi/core/router.py`), 5. 3-Tier SQLite WAL+FTS5 + Markdown Memory (`src/sushi/core/memory.py`), 6. Safety Gates & Generalized 4-Stage Verification Loop, 7. Phase 1A PWA Server, WebSocket Envelope, Urgent Alerts & Tunnel Contracts (+14 more)

### Community 3 - "verify_phase1b.py"
Cohesion: 0.10
Nodes (18): find_graphify_executable(), main(), update_graph(), _check_banned_models(), _check_live_server_and_rss(), main(), _measure_process_tree_rss_mb(), _pick_port() (+10 more)

### Community 4 - "Project Sushi (`sushi`) — Master Agent Rules"
Cohesion: 0.25
Nodes (7): 1. Environment, Paths & Cross-Machine Rules, 2. Graphify-First Codebase Navigation Rule, 3. Permanent Architectural Laws (Summary), 4. Mandatory Start-of-Chat & End-of-Chat Handoff Protocol, End of Every Chat, Project Sushi (`sushi`) — Master Agent Rules, Start of Every Chat

### Community 5 - ".resolve_approval"
Cohesion: 0.18
Nodes (3): ApprovalError, ApprovalRecord, test_tier3_deny_and_path_traversal_and_expiry()

### Community 6 - "verify_phase1a.py"
Cohesion: 0.09
Nodes (11): Phase 1A — All-Local Core + Installable Sushi PWA (`[x]` Complete), Acceptance Gate, Functional Requirements, Phase 1A — All-Local Core + Installable Sushi PWA (`COMPLETE`), AlertDeliveryError, AlertSent, AlertSkipped, send_urgent_alert() (+3 more)

### Community 7 - "index.ts"
Cohesion: 0.06
Nodes (70): buildLogoutCookie(), buildSessionCookie(), checkEdgeRateLimit(), constantTimeEqual(), encoder, extractClientIp(), getCookie(), importSessionHmacKey() (+62 more)

### Community 8 - "ChatMessage"
Cohesion: 0.11
Nodes (10): _make_config(), test_5xx_performs_one_jittered_retry_before_failover(), fake_sleep(), test_critic_profile_excludes_gemini_family(), test_exhausted_providers_raises_structured_error(), test_fast_profile_happy_path_uses_gemini_38_flash(), handler(), test_provider_override_uses_provider_default_model_and_infer_nim() (+2 more)

### Community 16 - "test_config.py"
Cohesion: 0.15
Nodes (7): test_cli_rejects_non_loopback_bind_without_explicit_flag(), test_cli_status_prints_summary(), test_invalid_sushi_mode_raises(), test_loads_from_env_file_with_environ_override(), test_locked_security_flags_cannot_be_disabled(), test_ram_ceiling_enforcement(), test_valid_sushi_modes()

### Community 17 - "Project Sushi (`Sushi`) — Session Summary & Execution Roadmap"
Cohesion: 0.20
Nodes (9): 1. Core Architectural Decisions, 2. Completed vs. Current State, 3. `.env` Setup Checklist (`D:\Sushi V2\.env`), 4. Next Steps Execution Sequence, 5. Standard Cross-Chat Handoff Snippets, Project Sushi (`Sushi`) — Session Summary & Execution Roadmap, Step 1: Build Phase 1A in a Fresh Antigravity Chat, Step 2: Launch & Install Sushi on Your Phone (+1 more)

### Community 19 - "app.js"
Cohesion: 0.09
Nodes (27): appendMessage(), approvalsTray, appView, audioChunks, chatFeed, checkRelayHealth(), composerForm, connectWebSocket() (+19 more)

### Community 20 - "test_hybrid_config_and_auth.py"
Cohesion: 0.06
Nodes (17): _make_hybrid_test_app(), test_hybrid_health_allows_unauthenticated_and_reports_laptop_online(), test_hybrid_mode_requires_relay_secret_and_https_or_loopback_url(), test_hybrid_origin_middleware_blocks_missing_invalid_and_stale_signatures(), test_hybrid_signed_http_sse_chat_voice_and_ws_proxy_succeed(), test_local_mode_does_not_require_origin_headers(), test_local_mode_loads_with_empty_hybrid_fields(), _make_test_app() (+9 more)

### Community 21 - "router.py"
Cohesion: 0.18
Nodes (7): _build_gemini_body(), _Candidate, _CandidateAttemptError, ChatMessage, _extract_gemini_text(), _extract_openai_text(), _extract_sse_delta()

### Community 22 - "LLMRouter"
Cohesion: 0.17
Nodes (5): _run_live_smoke(), LLMRouter, RouterResponse, test_no_keys_configured_raises_structured_error(), test_router_init_validates_banned_config_models()

### Community 23 - ".stream"
Cohesion: 0.19
Nodes (5): _profile_timeout(), ProviderFailure, RouterExhaustedError, StreamChunk, TaskProfile

### Community 24 - "config.py"
Cohesion: 0.16
Nodes (7): ConfigError, load_config(), _parse_bool(), _parse_int(), SecurityPolicyError, SushiConfig, Slice 1 — Config, `SUSHI_MODE=hybrid` Validation & ASGI Origin Auth Middleware

### Community 25 - "manifest.json"
Cohesion: 0.20
Nodes (9): background_color, description, display, icons, name, scope, short_name, start_url (+1 more)

### Community 30 - "sushi/__init__.py"
Cohesion: 0.13
Nodes (5): _build_parser(), main(), _run_server(), test_cli_start_invokes_server_runner_on_loopback(), test_package_imports()

### Community 31 - "IPRateLimiter"
Cohesion: 0.13
Nodes (8): Current State, Files in Play, Goal, Handoff, Key Constraints, Next Steps, _AttemptWindow, IPRateLimiter

### Community 32 - "MockD1PreparedStatement"
Cohesion: 0.11
Nodes (9): 1. `sushi-v1-archive` Architectural & Code Pitfalls (DO NOT REPEAT), 2. Retired / Banned Late-2026 LLM Endpoints (HARD REJECT), 3. Workspace & Tooling Notes, 4. Phase 1A Gate 5 (ACR Security & Mobile PWA Guardrails), 5. Phase 1B Gate 3 (Hybrid Relay Engineering Review Guardrails), 6. Phase 1B Gate 4 (Cloudflare Worker & Hybrid Relay Implementation Notes), Project Sushi (`sushi`) — Lessons Learned & Pitfall Guardrails, MockD1Database (+1 more)

### Community 35 - "start_tunnel.py"
Cohesion: 0.06
Nodes (16): extract_tailscale_https_url(), extract_trycloudflare_url(), _load_env_hint(), main(), _print_banner(), _probe_tailscale(), render_qr_ascii(), select_provider() (+8 more)

### Community 36 - "SushiMode"
Cohesion: 0.29
Nodes (3): SushiMode, test_default_config_values(), test_local_mode_never_creates_wake_drain_worker()

### Community 37 - "package.json"
Cohesion: 0.12
Nodes (18): @cloudflare/workers-types, typescript, vitest, wrangler, devDependencies, @cloudflare/workers-types@^5.20261127.1, typescript@^5.8.2, vitest@^3.1.1 (+10 more)

### Community 39 - "compilerOptions"
Cohesion: 0.13
Nodes (14): compilerOptions, exactOptionalPropertyTypes, lib, module, moduleResolution, noEmit, noFallthroughCasesInSwitch, noImplicitReturns (+6 more)

### Community 42 - "test_memory.py"
Cohesion: 0.27
Nodes (5): _setup_store(), test_fts5_bm25_recall_and_12k_prompt_budget(), test_tier1_window_prunes_to_20_turns_and_6000_chars(), test_tier3_markdown_write_requires_red_approval_and_is_idempotent(), test_wal_pragmas_and_user_md_bootstrap()

### Community 43 - "OriginAuthMiddleware"
Cohesion: 0.20
Nodes (4): Phase 1B — Cloudflare Worker 24/7 Hybrid Relay (`SUSHI_MODE=hybrid`) (`[ ]` In Progress — Gates 0–4 Complete), _extract_header(), OriginAuthMiddleware, _send_json_error()

### Community 44 - "BannedModelError"
Cohesion: 0.22
Nodes (5): BannedModelError, validate_model_allowed(), test_banned_models_rejected_at_runtime_and_startup(), test_validate_model_allowed_rejects_banned_provider(), test_create_app_rejects_banned_stt_model()

### Community 46 - "_check_memory_fts_roundtrip"
Cohesion: 0.20
Nodes (3): _check_memory_fts_roundtrip(), _sanitize_fts_query(), test_pwa_sleep_banner_sse_fallback_and_sw_exclusions()

### Community 47 - "RelayClientError"
Cohesion: 0.22
Nodes (3): RelayClientError, test_relay_client_signs_queue_and_ack_requests(), handler()

### Community 48 - "memory.py"
Cohesion: 0.28
Nodes (3): MemoryErrorBase, _parse_iso(), _utc_now()

### Community 49 - "plan.md"
Cohesion: 0.32
Nodes (4): ADR 005: Forever-Free Cloudflare Hybrid Relay (`SUSHI_MODE=hybrid`), Architecture & Request Flow Summary, Phase 1B Implementation Plan — Forever-Free 24/7 Cloudflare Hybrid Relay (`SUSHI_MODE=hybrid`), Vertical Slices Overview

### Community 50 - "Core Principles"
Cohesion: 0.25
Nodes (8): Core Principles, I. Forever-Free, Open-Source Portability (NON-NEGOTIABLE), II. Low-RAM Discipline (`<= 384 MB` Target / `500 MB` Hard Cap), III. Windows Interactive Session 1 Execution, IV. Tiered Permission Gates & Locked Security Defaults, V. Generalized 4-Stage Verification & Fail-Loud Discipline, VI. Official Channels & Verified Late-2026 Free Endpoints, VII. Test-Driven Development, Modularity & Atomic Commits

### Community 53 - "Phase 1B Deployment Guide — Forever-Free 24/7 Cloudflare Hybrid Relay (`SUSHI_MODE=hybrid`)"
Cohesion: 0.29
Nodes (6): 1. Prerequisites, 2. Provision Cloudflare D1 & Worker (`relay/`), 3. Set Worker Secrets (NEVER in `wrangler.toml`), 4. Configure Local Laptop (`.env`) & Tailscale Funnel, 5. Verification Checklist, Phase 1B Deployment Guide — Forever-Free 24/7 Cloudflare Hybrid Relay (`SUSHI_MODE=hybrid`)

### Community 54 - "README.md"
Cohesion: 0.29
Nodes (4): Project Sushi (`sushi`) — Canonical Glossary, Key Documents, Project Sushi (`sushi`), Quick Start

### Community 56 - "Project Sushi (`sushi`) — Implementation Progress"
Cohesion: 0.33
Nodes (5): Phase 0 — Greenfield Setup & Persistent Environment (`[x]` Complete), Phase 2 — Local Windows Body, Wake/Wispr & 4-Tier GUI Pyramid (`[ ]` Pending), Phase 3 — Generalized 4-Stage Verification Loop & Antigravity Bridge (`[ ]` Pending), Phase 4 — Hardening, BYO Linux Split Bundle & 72h Soak Test (`[ ]` Pending), Project Sushi (`sushi`) — Implementation Progress

### Community 57 - "verify_origin_headers"
Cohesion: 0.50
Nodes (4): do_GET(), do_POST(), _send_json(), verify_origin_headers()

### Community 58 - "Project Sushi Constitution"
Cohesion: 0.40
Nodes (4): Development Workflow & Quality Gates, Governance, Project Sushi Constitution, Technology & Workspace Constraints

### Community 59 - "Phase 1B Tasks — Forever-Free 24/7 Cloudflare Hybrid Relay (`SUSHI_MODE=hybrid`)"
Cohesion: 0.40
Nodes (4): Phase 1B Tasks — Forever-Free 24/7 Cloudflare Hybrid Relay (`SUSHI_MODE=hybrid`), Slice 2 — Cloudflare Worker TypeScript Scaffold (`relay/`) & Vitest Suite, Slice 4 — Zero-Build PWA Sleep/Queued UX & Permanent Tunnel Funnel Support, Slice 5 — End-to-End Phase 1B Verification, Deployment Guide & Graphify Refresh

### Community 61 - "Phase 2 — Local Windows Body, Wake/Wispr & 4-Tier GUI Pyramid"
Cohesion: 0.67
Nodes (3): Acceptance Gate, Functional Requirements, Phase 2 — Local Windows Body, Wake/Wispr & 4-Tier GUI Pyramid

## Knowledge Gaps
- **1 isolated node(s):** `sushi`
  These have ≤1 connection - possible missing edges or undocumented components. (Counts symbols only; 434 node(s) total have ≤1 connection when file, concept and rationale nodes are included.)
- **22 thin communities (<3 nodes) omitted from report** — run `graphify query` to explore isolated nodes.

## Suggested Questions
_Questions this graph is uniquely positioned to answer:_

- **Why does `Project Sushi (`sushi`) — Lessons Learned & Pitfall Guardrails` connect `MockD1PreparedStatement` to `README.md`?**
  _High betweenness centrality (0.213) - this node is a cross-community bridge._
- **Are the 10 inferred relationships involving `create_app()` (e.g. with `BannedModelError` and `SushiConfig`) actually correct?**
  _`create_app()` has 10 INFERRED edges - model-reasoned connections that need verification._
- **What connects `sushi` to the rest of the system?**
  _1 weakly-connected nodes found - possible documentation gaps or missing edges._
- **Should `Project Sushi (`sushi`) — Phased Functional Specification` be split into smaller, more focused modules?**
  _Cohesion score 0.14285714285714285 - nodes in this community are weakly interconnected._
- **Why does `5. Phase 1B Gate 3 (Hybrid Relay Engineering Review Guardrails)` connect `MockD1PreparedStatement` to `WakeDrainWorker`, `OriginAuthMiddleware`, `app.py`?**
  _High betweenness centrality (0.191) - this node is a cross-community bridge._
- **Are the 15 inferred relationships involving `MemoryStore` (e.g. with `Local FastAPI Hybrid Additions (`src/sushi/relay/`)` and `Engineering Review Findings & Edge-Case Guards (Baked Into Slices)`) actually correct?**
  _`MemoryStore` has 15 INFERRED edges - model-reasoned connections that need verification._
- **Should `app.py` be split into smaller, more focused modules?**
  _Cohesion score 0.05734767025089606 - nodes in this community are weakly interconnected._