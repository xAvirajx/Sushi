# Graph Report - Sushi V2  (2026-12-01)

## Corpus Check
- 47 files · ~22,064 words
- Verdict: corpus is large enough that graph structure adds value.
- Unclassified: 9 file(s) not represented in the graph (top: (none) 6, .example 1, .template 1)

## Summary
- 557 nodes · 1013 edges · 30 communities (17 shown, 13 thin omitted)
- Extraction: 89% EXTRACTED · 11% INFERRED · 0% AMBIGUOUS · INFERRED: 116 edges (avg confidence: 0.91)
- Token cost: 0 input · 0 output

## Graph Freshness
- Built from commit: `442fdb4b`
- Run `git rev-parse HEAD` and compare to check if the graph is stale.
- Run `graphify update .` after code changes (no API cost).

## Community Hubs (Navigation)
- Project Sushi (`sushi`) — Phased Functional Specification
- app.py
- Core Principles
- start_tunnel.py
- Project Sushi (`sushi`) — System Architecture & Design
- memory.py
- verify_phase1a.py
- test_smoke.py
- ChatMessage
- 002-wispr-hotkey-and-voice-fallback.md
- 003-forever-free-portable-architecture.md
- sushi
- config.py
- Project Sushi (`Sushi`) — Session Summary & Execution Roadmap
- Deep Research & Blueprint Index
- app.js
- _make_test_app
- router.py
- LLMRouter
- .complete
- test_memory.py
- manifest.json
- test_stream_failover_before_first_token_and_midstream_abort
- RouterExhaustedError
- Sushi — Core Persona (`SOUL.md`)
- sw.js

## God Nodes (most connected - your core abstractions)
1. `create_app()` - 36 edges
2. `MemoryStore` - 28 edges
3. `LLMRouter` - 28 edges
4. `SushiConfig` - 21 edges
5. `load_config()` - 20 edges
6. `ChatMessage` - 20 edges
7. `_make_test_app()` - 16 edges
8. `TaskProfile` - 15 edges
9. `send_urgent_alert()` - 14 edges
10. `BannedModelError` - 11 edges

## Surprising Connections (you probably didn't know these)
- `Phase 1A — All-Local Core + Installable Sushi PWA (`[x]` Complete)` --references--> `BannedModelError`  [INFERRED]
  implementationprogress.md → src/sushi/core/config.py
- `Phase 1A — All-Local Core + Installable Sushi PWA (`[x]` Complete)` --references--> `RouterExhaustedError`  [INFERRED]
  implementationprogress.md → src/sushi/core/router.py
- `Phase 1A — All-Local Core + Installable Sushi PWA (`[x]` Complete)` --references--> `AlertDeliveryError`  [INFERRED]
  implementationprogress.md → src/sushi/channels/urgent_alerts.py
- `Phase 1A — All-Local Core + Installable Sushi PWA (`[x]` Complete)` --references--> `AlertSkipped`  [INFERRED]
  implementationprogress.md → src/sushi/channels/urgent_alerts.py
- `_run_live_smoke()` --uses--> `AlertSkipped`  [INFERRED]
  scripts/verify_phase1a.py → src/sushi/channels/urgent_alerts.py

## Import Cycles
- None detected.

## Communities (30 total, 13 thin omitted)

### Community 0 - "Project Sushi (`sushi`) — Phased Functional Specification"
Cohesion: 0.08
Nodes (22): ADR 001: Official Meta WhatsApp Business Cloud API (`hermes whatsapp-cloud`), ADR 004: Installable Sushi PWA Mobile App (Superseding ADR 001 for Phase 1A), Acceptance Gate, Acceptance Gate, Acceptance Gate, Acceptance Gate, Acceptance Gate, Acceptance Gate (+14 more)

### Community 1 - "app.py"
Cohesion: 0.05
Nodes (21): _approval_to_event(), ApprovalDecisionPayload, create_app(), auth_login(), auth_me(), _broadcast(), list_approvals(), _require_cookie_auth() (+13 more)

### Community 2 - "Core Principles"
Cohesion: 0.15
Nodes (12): Core Principles, Development Workflow & Quality Gates, Governance, I. Forever-Free, Open-Source Portability (NON-NEGOTIABLE), II. Low-RAM Discipline (`<= 384 MB` Target / `500 MB` Hard Cap), III. Windows Interactive Session 1 Execution, IV. Tiered Permission Gates & Locked Security Defaults, Project Sushi Constitution (+4 more)

### Community 3 - "start_tunnel.py"
Cohesion: 0.08
Nodes (16): extract_tailscale_https_url(), extract_trycloudflare_url(), main(), _print_banner(), _probe_tailscale(), render_qr_ascii(), select_provider(), start_tunnel() (+8 more)

### Community 4 - "Project Sushi (`sushi`) — System Architecture & Design"
Cohesion: 0.05
Nodes (36): 1. Environment, Paths & Cross-Machine Rules, 2. Graphify-First Codebase Navigation Rule, 3. Permanent Architectural Laws (Summary), 4. Mandatory Start-of-Chat & End-of-Chat Handoff Protocol, End of Every Chat, Project Sushi (`sushi`) — Master Agent Rules, Start of Every Chat, 1. Portable Deployment Modes (`SUSHI_MODE`) (+28 more)

### Community 5 - "memory.py"
Cohesion: 0.07
Nodes (11): _check_memory_fts_roundtrip(), ApprovalError, ApprovalRecord, _format_iso(), MemoryErrorBase, MemoryStore, _parse_iso(), _sanitize_fts_query() (+3 more)

### Community 6 - "verify_phase1a.py"
Cohesion: 0.07
Nodes (14): Phase 1A — All-Local Core + Installable Sushi PWA (`[x]` Complete), _check_live_server_and_rss(), main(), _measure_process_tree_rss_mb(), _pick_port(), _run_cmd(), AlertDeliveryError, AlertSent (+6 more)

### Community 8 - "ChatMessage"
Cohesion: 0.11
Nodes (11): ChatMessage, _make_config(), test_429_triggers_immediate_failover_and_60s_cooldown(), test_5xx_performs_one_jittered_retry_before_failover(), fake_sleep(), test_critic_profile_excludes_gemini_family(), test_exhausted_providers_raises_structured_error(), test_fast_profile_happy_path_uses_gemini_38_flash() (+3 more)

### Community 16 - "config.py"
Cohesion: 0.05
Nodes (23): _check_banned_models(), BannedModelError, ConfigError, load_config(), _parse_bool(), _parse_int(), SecurityPolicyError, SushiMode (+15 more)

### Community 17 - "Project Sushi (`Sushi`) — Session Summary & Execution Roadmap"
Cohesion: 0.20
Nodes (9): 1. Core Architectural Decisions, 2. Completed vs. Current State, 3. `.env` Setup Checklist (`D:\Sushi V2\.env`), 4. Next Steps Execution Sequence, 5. Standard Cross-Chat Handoff Snippets, Project Sushi (`Sushi`) — Session Summary & Execution Roadmap, Step 1: Build Phase 1A in a Fresh Antigravity Chat, Step 2: Launch & Install Sushi on Your Phone (+1 more)

### Community 19 - "app.js"
Cohesion: 0.10
Nodes (23): appendMessage(), approvalsTray, appView, audioChunks, chatFeed, composerForm, connectWebSocket(), loginError (+15 more)

### Community 20 - "_make_test_app"
Cohesion: 0.16
Nodes (6): _make_test_app(), test_cookie_authenticated_ws_and_http_approvals(), test_health_and_pwa_static_shell(), test_login_cookie_attributes_and_ip_lockout(), test_voice_upload_requires_auth_enforces_10mb_and_forwards_to_groq(), test_websocket_query_secret_rejected_and_streaming_plus_red_cards_work()

### Community 21 - "router.py"
Cohesion: 0.20
Nodes (6): _build_gemini_body(), _CandidateAttemptError, _extract_gemini_text(), _extract_openai_text(), _extract_sse_delta(), StreamChunk

### Community 23 - ".complete"
Cohesion: 0.18
Nodes (5): _run_live_smoke(), _profile_timeout(), ProviderFailure, RouterResponse, TaskProfile

### Community 24 - "test_memory.py"
Cohesion: 0.27
Nodes (5): _setup_store(), test_fts5_bm25_recall_and_12k_prompt_budget(), test_tier1_window_prunes_to_20_turns_and_6000_chars(), test_tier3_markdown_write_requires_red_approval_and_is_idempotent(), test_wal_pragmas_and_user_md_bootstrap()

### Community 25 - "manifest.json"
Cohesion: 0.20
Nodes (9): background_color, description, display, icons, name, scope, short_name, start_url (+1 more)

### Community 27 - "RouterExhaustedError"
Cohesion: 0.25
Nodes (4): _openai_endpoint(), RouterError, RouterExhaustedError, test_no_keys_configured_raises_structured_error()

## Knowledge Gaps
- **1 isolated node(s):** `sushi`
  These have ≤1 connection - possible missing edges or undocumented components. (Counts symbols only; 292 node(s) total have ≤1 connection when file, concept and rationale nodes are included.)
- **13 thin communities (<3 nodes) omitted from report** — run `graphify query` to explore isolated nodes.

## Suggested Questions
_Questions this graph is uniquely positioned to answer:_

- **Why does `Phase 1A — All-Local Core + Installable Sushi PWA (`[x]` Complete)` connect `verify_phase1a.py` to `config.py`, `RouterExhaustedError`, `Project Sushi (`sushi`) — System Architecture & Design`?**
  _High betweenness centrality (0.211) - this node is a cross-community bridge._
- **Are the 6 inferred relationships involving `create_app()` (e.g. with `BannedModelError` and `SushiConfig`) actually correct?**
  _`create_app()` has 6 INFERRED edges - model-reasoned connections that need verification._
- **What connects `sushi` to the rest of the system?**
  _1 weakly-connected nodes found - possible documentation gaps or missing edges._
- **Should `Project Sushi (`sushi`) — Phased Functional Specification` be split into smaller, more focused modules?**
  _Cohesion score 0.08 - nodes in this community are weakly interconnected._
- **Why does `Project Sushi (`sushi`) — Implementation Progress` connect `Project Sushi (`sushi`) — System Architecture & Design` to `verify_phase1a.py`?**
  _High betweenness centrality (0.210) - this node is a cross-community bridge._
- **Are the 5 inferred relationships involving `MemoryStore` (e.g. with `_check_memory_fts_roundtrip()` and `ChatMessage`) actually correct?**
  _`MemoryStore` has 5 INFERRED edges - model-reasoned connections that need verification._
- **Should `app.py` be split into smaller, more focused modules?**
  _Cohesion score 0.05427547363031234 - nodes in this community are weakly interconnected._