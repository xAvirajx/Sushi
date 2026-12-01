# Graph Report - Sushi V2  (2026-12-01)

## Corpus Check
- 47 files · ~23,767 words
- Verdict: corpus is large enough that graph structure adds value.
- Unclassified: 9 file(s) not represented in the graph (top: (none) 6, .example 1, .template 1)

## Summary
- 588 nodes · 1091 edges · 37 communities (20 shown, 17 thin omitted)
- Extraction: 87% EXTRACTED · 13% INFERRED · 0% AMBIGUOUS · INFERRED: 137 edges (avg confidence: 0.91)
- Token cost: 0 input · 0 output

## Graph Freshness
- Built from commit: `503d3265`
- Run `git rev-parse HEAD` and compare to check if the graph is stale.
- Run `graphify update .` after code changes (no API cost).

## Community Hubs (Navigation)
- Project Sushi (`sushi`) — Phased Functional Specification
- app.py
- Project Sushi (`sushi`) — System Architecture & Design
- start_tunnel.py
- Project Sushi (`sushi`) — System Architecture & Design
- memory.py
- verify_phase1a.py
- test_smoke.py
- ChatMessage
- 002-wispr-hotkey-and-voice-fallback.md
- 003-forever-free-portable-architecture.md
- sushi
- load_config
- Project Sushi (`Sushi`) — Session Summary & Execution Roadmap
- Deep Research & Blueprint Index
- app.js
- _make_test_app
- router.py
- LLMRouter
- .complete
- load_config
- manifest.json
- test_stream_failover_before_first_token_and_midstream_abort
- RouterExhaustedError
- Sushi — Core Persona (`SOUL.md`)
- sw.js
- sushi/__init__.py
- IPRateLimiter
- .validate
- MidStreamError
- test_429_triggers_immediate_failover_and_60s_cooldown
- config.py
- SushiMode

## God Nodes (most connected - your core abstractions)
1. `create_app()` - 39 edges
2. `LLMRouter` - 32 edges
3. `MemoryStore` - 28 edges
4. `SushiConfig` - 23 edges
5. `ChatMessage` - 22 edges
6. `load_config()` - 20 edges
7. `_make_test_app()` - 20 edges
8. `TaskProfile` - 15 edges
9. `send_urgent_alert()` - 14 edges
10. `BannedModelError` - 13 edges

## Surprising Connections (you probably didn't know these)
- `Phase 1A — All-Local Core + Installable Sushi PWA (`[x]` Complete)` --references--> `BannedModelError`  [INFERRED]
  implementationprogress.md → src/sushi/core/config.py
- `Phase 1A — All-Local Core + Installable Sushi PWA (`[x]` Complete)` --references--> `RouterExhaustedError`  [INFERRED]
  implementationprogress.md → src/sushi/core/router.py
- `Phase 1A — All-Local Core + Installable Sushi PWA (`[x]` Complete)` --references--> `IPRateLimiter`  [INFERRED]
  implementationprogress.md → src/sushi/server/auth.py
- `Phase 1A — All-Local Core + Installable Sushi PWA (`[x]` Complete)` --references--> `AlertDeliveryError`  [INFERRED]
  implementationprogress.md → src/sushi/channels/urgent_alerts.py
- `Phase 1A — All-Local Core + Installable Sushi PWA (`[x]` Complete)` --references--> `AlertSkipped`  [INFERRED]
  implementationprogress.md → src/sushi/channels/urgent_alerts.py

## Import Cycles
- None detected.

## Communities (37 total, 17 thin omitted)

### Community 0 - "Project Sushi (`sushi`) — Phased Functional Specification"
Cohesion: 0.08
Nodes (22): ADR 001: Official Meta WhatsApp Business Cloud API (`hermes whatsapp-cloud`), ADR 004: Installable Sushi PWA Mobile App (Superseding ADR 001 for Phase 1A), Acceptance Gate, Acceptance Gate, Acceptance Gate, Acceptance Gate, Acceptance Gate, Acceptance Gate (+14 more)

### Community 1 - "app.py"
Cohesion: 0.06
Nodes (24): BannedModelError, validate_model_allowed(), _approval_to_event(), ApprovalDecisionPayload, create_app(), auth_login(), auth_me(), _broadcast() (+16 more)

### Community 2 - "Project Sushi (`sushi`) — System Architecture & Design"
Cohesion: 0.13
Nodes (15): 1. Portable Deployment Modes (`SUSHI_MODE`), 2. 4-Tier Execution Pyramid (Windows Interactive Session 1), 3. Hands-Free Wake & Voice Input, 4-Stage Verification Pipeline, 4. Verified Late-2026 Free LLM Fallback Router (`src/sushi/core/router.py`), 5. 3-Tier SQLite WAL+FTS5 + Markdown Memory (`src/sushi/core/memory.py`), 6. Safety Gates & Generalized 4-Stage Verification Loop, 7. Phase 1A PWA Server, WebSocket Envelope, Urgent Alerts & Tunnel Contracts (+7 more)

### Community 3 - "start_tunnel.py"
Cohesion: 0.06
Nodes (22): extract_tailscale_https_url(), extract_trycloudflare_url(), main(), _print_banner(), _probe_tailscale(), render_qr_ascii(), select_provider(), start_tunnel() (+14 more)

### Community 4 - "Project Sushi (`sushi`) — System Architecture & Design"
Cohesion: 0.05
Nodes (34): 1. Environment, Paths & Cross-Machine Rules, 2. Graphify-First Codebase Navigation Rule, 3. Permanent Architectural Laws (Summary), 4. Mandatory Start-of-Chat & End-of-Chat Handoff Protocol, End of Every Chat, Project Sushi (`sushi`) — Master Agent Rules, Start of Every Chat, Project Sushi (`sushi`) — Canonical Glossary (+26 more)

### Community 5 - "memory.py"
Cohesion: 0.06
Nodes (16): _check_memory_fts_roundtrip(), ApprovalError, ApprovalRecord, _format_iso(), MemoryErrorBase, MemoryStore, _parse_iso(), _sanitize_fts_query() (+8 more)

### Community 6 - "verify_phase1a.py"
Cohesion: 0.11
Nodes (8): Phase 1A — All-Local Core + Installable Sushi PWA (`[x]` Complete), AlertDeliveryError, AlertSent, AlertSkipped, send_urgent_alert(), test_configured_ntfy_sends_priority_5_and_optional_click_url(), test_ntfy_http_or_network_failure_raises_delivery_error(), test_unset_ntfy_topic_logs_warning_and_returns_skipped()

### Community 8 - "ChatMessage"
Cohesion: 0.11
Nodes (10): _make_config(), test_5xx_performs_one_jittered_retry_before_failover(), fake_sleep(), test_critic_profile_excludes_gemini_family(), test_exhausted_providers_raises_structured_error(), test_fast_profile_happy_path_uses_gemini_38_flash(), handler(), test_provider_override_uses_provider_default_model_and_infer_nim() (+2 more)

### Community 16 - "load_config"
Cohesion: 0.17
Nodes (6): test_banned_models_rejected_at_runtime_and_startup(), test_cli_rejects_non_loopback_bind_without_explicit_flag(), test_cli_status_prints_summary(), test_default_config_values(), test_locked_security_flags_cannot_be_disabled(), test_valid_sushi_modes()

### Community 17 - "Project Sushi (`Sushi`) — Session Summary & Execution Roadmap"
Cohesion: 0.20
Nodes (9): 1. Core Architectural Decisions, 2. Completed vs. Current State, 3. `.env` Setup Checklist (`D:\Sushi V2\.env`), 4. Next Steps Execution Sequence, 5. Standard Cross-Chat Handoff Snippets, Project Sushi (`Sushi`) — Session Summary & Execution Roadmap, Step 1: Build Phase 1A in a Fresh Antigravity Chat, Step 2: Launch & Install Sushi on Your Phone (+1 more)

### Community 19 - "app.js"
Cohesion: 0.09
Nodes (23): appendMessage(), approvalsTray, appView, audioChunks, chatFeed, composerForm, connectWebSocket(), loginError (+15 more)

### Community 20 - "_make_test_app"
Cohesion: 0.11
Nodes (11): _make_test_app(), test_cookie_authenticated_ws_and_http_approvals(), test_create_app_rejects_banned_stt_model(), test_health_and_pwa_static_shell(), test_login_cookie_attributes_and_ip_lockout(), test_pwa_png_icons_safe_area_and_mobile_js_guards(), test_voice_rejects_unauthenticated_before_reading_multipart(), test_voice_upload_requires_auth_enforces_10mb_and_forwards_to_groq() (+3 more)

### Community 21 - "router.py"
Cohesion: 0.20
Nodes (7): _build_gemini_body(), _Candidate, _CandidateAttemptError, ChatMessage, _extract_gemini_text(), _extract_openai_text(), _extract_sse_delta()

### Community 22 - "LLMRouter"
Cohesion: 0.19
Nodes (3): LLMRouter, StreamChunk, test_router_init_validates_banned_config_models()

### Community 23 - ".complete"
Cohesion: 0.18
Nodes (5): _run_live_smoke(), _profile_timeout(), ProviderFailure, RouterResponse, TaskProfile

### Community 24 - "load_config"
Cohesion: 0.17
Nodes (6): ConfigError, load_config(), _parse_bool(), _parse_int(), test_invalid_sushi_mode_raises(), test_ram_ceiling_enforcement()

### Community 25 - "manifest.json"
Cohesion: 0.20
Nodes (9): background_color, description, display, icons, name, scope, short_name, start_url (+1 more)

### Community 27 - "RouterExhaustedError"
Cohesion: 0.22
Nodes (3): RouterExhaustedError, test_no_keys_configured_raises_structured_error(), test_null_json_fields_do_not_crash_router()

### Community 30 - "sushi/__init__.py"
Cohesion: 0.18
Nodes (3): _build_parser(), main(), test_cli_start_invokes_server_runner_on_loopback()

### Community 33 - "MidStreamError"
Cohesion: 0.25
Nodes (3): MidStreamError, _openai_endpoint(), RouterError

## Knowledge Gaps
- **1 isolated node(s):** `sushi`
  These have ≤1 connection - possible missing edges or undocumented components. (Counts symbols only; 308 node(s) total have ≤1 connection when file, concept and rationale nodes are included.)
- **17 thin communities (<3 nodes) omitted from report** — run `graphify query` to explore isolated nodes.

## Suggested Questions
_Questions this graph is uniquely positioned to answer:_

- **Why does `Phase 1A — All-Local Core + Installable Sushi PWA (`[x]` Complete)` connect `verify_phase1a.py` to `app.py`, `RouterExhaustedError`, `Project Sushi (`sushi`) — System Architecture & Design`, `IPRateLimiter`?**
  _High betweenness centrality (0.210) - this node is a cross-community bridge._
- **Are the 6 inferred relationships involving `create_app()` (e.g. with `BannedModelError` and `SushiConfig`) actually correct?**
  _`create_app()` has 6 INFERRED edges - model-reasoned connections that need verification._
- **What connects `sushi` to the rest of the system?**
  _1 weakly-connected nodes found - possible documentation gaps or missing edges._
- **Should `Project Sushi (`sushi`) — Phased Functional Specification` be split into smaller, more focused modules?**
  _Cohesion score 0.08 - nodes in this community are weakly interconnected._
- **Why does `Project Sushi (`sushi`) — Implementation Progress` connect `Project Sushi (`sushi`) — System Architecture & Design` to `verify_phase1a.py`?**
  _High betweenness centrality (0.206) - this node is a cross-community bridge._
- **Are the 15 inferred relationships involving `LLMRouter` (e.g. with `_run_live_smoke()` and `SushiConfig`) actually correct?**
  _`LLMRouter` has 15 INFERRED edges - model-reasoned connections that need verification._
- **Should `app.py` be split into smaller, more focused modules?**
  _Cohesion score 0.055288461538461536 - nodes in this community are weakly interconnected._