# Graph Report - Sushi V2  (2026-12-01)

## Corpus Check
- 92 files · ~67,311 words
- Verdict: corpus is large enough that graph structure adds value.
- Unclassified: 10 file(s) not represented in the graph (top: (none) 6, .example 1, .template 1)

## Summary
- 1509 nodes · 3238 edges · 91 communities (59 shown, 32 thin omitted)
- Extraction: 87% EXTRACTED · 13% INFERRED · 0% AMBIGUOUS · INFERRED: 432 edges (avg confidence: 0.9)
- Token cost: 0 input · 0 output

## Graph Freshness
- Built from commit: `d02bd594`
- Run `git rev-parse HEAD` and compare to check if the graph is stale.
- Run `graphify update .` after code changes (no API cost).

## Community Hubs (Navigation)
- .close
- create_app
- Project Sushi (`sushi`) — System Architecture & Design
- verify_phase1b.py
- clap_vad.py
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
- .complete
- LLMRouter
- load_config
- manifest.json
- router.py
- RouterExhaustedError
- Sushi — Core Persona (`SOUL.md`)
- sw.js
- sushi/__init__.py
- IPRateLimiter
- MockD1PreparedStatement
- body/__init__.py
- test_watchdog.py
- start_tunnel.py
- safety.py
- package.json
- app.py
- compilerOptions
- MemoryStore
- _format_iso
- auth.py
- OriginAuthMiddleware
- verify_phase1a.py
- test_memory.py
- BrowserHarness
- SafetyGate
- test_fast_path.py
- design.md
- test_safety_and_os_primitives.py
- cua_mcp.py
- test_cua_mcp_stdio_session_and_convenience_methods
- Phase 1B Deployment Guide — Forever-Free 24/7 Cloudflare Hybrid Relay (`SUSHI_MODE=hybrid`)
- .handle
- browser_harness.py
- FastPathError
- ApprovalRecord
- SushiConfig
- WatchdogSupervisor
- Project Sushi (`sushi`) — Phased Functional Specification
- test_voice_wake_edge_cases_handy_win32_sendinput_and_ort
- update_graph.py
- verify_phase2.py
- WakeDrainWorker
- ExecutionResult
- _stream_chat_turn
- test_voice_wake.py
- wispr_bridge.py
- Project Sushi (`sushi`) — Lessons Learned & Pitfall Guardrails
- test_wispr_hotkey_releases_modifiers_and_routes_fast_path
- Core Principles
- Project Sushi (`sushi`) — Phase 1B → Phase 2 Handoff
- test_double_clap_dsp_positive_negative_and_cooldown
- WisprBridge
- Project Sushi (`sushi`) — Master Agent Rules
- httpx
- sys
- .close
- CdpWebSocketProtocol
- _EphemeralTkCapturePill
- README.md
- test_kill_proc_tree_terminates_then_force_kills_survivors
- CapturePillProtocol
- Project Sushi (`sushi`) — Implementation Progress
- _FakeCdpWebSocket
- test_stream_failover_before_first_token_and_midstream_abort
- transcribe_groq_wav
- _handler

## God Nodes (most connected - your core abstractions)
1. `SushiConfig` - 59 edges
2. `MemoryStore` - 57 edges
3. `create_app()` - 51 edges
4. `SafetyGate` - 44 edges
5. `LLMRouter` - 36 edges
6. `BrowserHarness` - 31 edges
7. `OSPrimitiveError` - 26 edges
8. `load_config()` - 26 edges
9. `test_voice_wake_edge_cases_handy_win32_sendinput_and_ort()` - 25 edges
10. `FastPathRouter` - 25 edges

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

## Communities (91 total, 32 thin omitted)

### Community 0 - ".close"
Cohesion: 0.12
Nodes (4): test_pwa_sleep_banner_sse_fallback_and_sw_exclusions(), test_local_mode_never_creates_wake_drain_worker(), test_memory_relay_event_idempotency(), test_wake_drain_exponential_backoff_on_worker_errors()

### Community 1 - "create_app"
Cohesion: 0.08
Nodes (17): BannedModelError, validate_model_allowed(), _approval_to_event(), create_app(), auth_me(), _broadcast(), chat_sse(), event_stream() (+9 more)

### Community 2 - "Project Sushi (`sushi`) — System Architecture & Design"
Cohesion: 0.07
Nodes (29): 1. Portable Deployment Modes (`SUSHI_MODE`), 2. 4-Tier Execution Pyramid (Windows Interactive Session 1), 3. Hands-Free Wake & Voice Input, 4-Stage Verification Pipeline, 4. Verified Late-2026 Free LLM Fallback Router (`src/sushi/core/router.py`), 5. 3-Tier SQLite WAL+FTS5 + Markdown Memory (`src/sushi/core/memory.py`), 6. Safety Gates & Generalized 4-Stage Verification Loop, 7. Phase 1A PWA Server, WebSocket Envelope, Urgent Alerts & Tunnel Contracts (+21 more)

### Community 3 - "verify_phase1b.py"
Cohesion: 0.18
Nodes (12): _assert_rss_within_budget(), _check_hybrid_e2e_wake_drain_and_rss(), do_GET(), do_POST(), _send_json(), _check_local_mode_server(), main(), _measure_process_tree_rss_mb() (+4 more)

### Community 4 - "clap_vad.py"
Cohesion: 0.07
Nodes (11): _check_voice_wake_pipeline(), _pcm_to_wav(), AudioDeviceUnavailableError, _create_ort_session(), DoubleClapDetector, iter_microphone_blocks(), OrtSessionProtocol, pcm_to_wav_bytes() (+3 more)

### Community 5 - "test_hybrid_config_and_auth.py"
Cohesion: 0.19
Nodes (5): _make_hybrid_test_app(), test_hybrid_health_requires_origin_auth_and_reports_laptop_online(), test_local_mode_disables_docs_and_checks_auth_before_json_parse(), test_local_mode_does_not_require_origin_headers(), test_local_mode_loads_with_empty_hybrid_fields()

### Community 6 - "SushiConfig"
Cohesion: 0.10
Nodes (9): Phase 1A — All-Local Core + Installable Sushi PWA (`[x]` Complete), Functional Requirements, AlertDeliveryError, AlertSent, AlertSkipped, send_urgent_alert(), test_configured_ntfy_sends_priority_5_and_optional_click_url(), test_ntfy_http_or_network_failure_raises_delivery_error() (+1 more)

### Community 7 - "index.ts"
Cohesion: 0.06
Nodes (80): buildLogoutCookie(), buildSessionCookie(), checkEdgeRateLimit(), constantTimeEqual(), encoder, extractClientIp(), getCookie(), importSessionHmacKey() (+72 more)

### Community 8 - "ChatMessage"
Cohesion: 0.11
Nodes (10): _make_config(), test_429_triggers_immediate_failover_and_60s_cooldown(), test_5xx_performs_one_jittered_retry_before_failover(), fake_sleep(), test_critic_profile_excludes_gemini_family(), test_exhausted_providers_raises_structured_error(), test_fast_profile_happy_path_uses_gemini_38_flash(), handler() (+2 more)

### Community 16 - "test_config.py"
Cohesion: 0.13
Nodes (7): SushiMode, test_cli_rejects_non_loopback_bind_without_explicit_flag(), test_cli_status_prints_summary(), test_default_config_values(), test_loads_from_env_file_with_environ_override(), test_locked_security_flags_cannot_be_disabled(), test_valid_sushi_modes()

### Community 17 - "Project Sushi (`Sushi`) — Session Summary & Execution Roadmap"
Cohesion: 0.20
Nodes (9): 1. Core Architectural Decisions, 2. Completed vs. Current State, 3. `.env` Setup Checklist (`D:\Sushi V2\.env`), 4. Next Steps Execution Sequence, 5. Standard Cross-Chat Handoff Snippets, Project Sushi (`Sushi`) — Session Summary & Execution Roadmap, Step 1: Build Phase 1A in a Fresh Antigravity Chat, Step 2: Launch & Install Sushi on Your Phone (+1 more)

### Community 19 - "app.js"
Cohesion: 0.09
Nodes (27): appendMessage(), approvalsTray, appView, audioChunks, chatFeed, checkRelayHealth(), composerForm, connectWebSocket() (+19 more)

### Community 20 - "_make_test_app"
Cohesion: 0.12
Nodes (11): _make_test_app(), test_cookie_authenticated_ws_and_http_approvals(), test_create_app_rejects_banned_stt_model(), test_health_and_pwa_static_shell(), test_login_cookie_attributes_and_ip_lockout(), test_pwa_png_icons_safe_area_and_mobile_js_guards(), test_voice_rejects_unauthenticated_before_reading_multipart(), test_voice_upload_requires_auth_enforces_10mb_and_forwards_to_groq() (+3 more)

### Community 21 - "router.py"
Cohesion: 0.23
Nodes (5): _build_gemini_body(), _CandidateAttemptError, ChatMessage, _extract_gemini_text(), _extract_openai_text()

### Community 22 - ".complete"
Cohesion: 0.21
Nodes (4): _profile_timeout(), ProviderFailure, TaskProfile, test_reasoning_profile_uses_gemini_25_pro_first()

### Community 23 - "LLMRouter"
Cohesion: 0.20
Nodes (3): _Candidate, LLMRouter, test_router_init_validates_banned_config_models()

### Community 24 - "load_config"
Cohesion: 0.12
Nodes (7): ConfigError, load_config(), _parse_bool(), _parse_int(), SecurityPolicyError, test_invalid_sushi_mode_raises(), test_ram_ceiling_enforcement()

### Community 25 - "manifest.json"
Cohesion: 0.20
Nodes (9): background_color, description, display, icons, name, scope, short_name, start_url (+1 more)

### Community 26 - "router.py"
Cohesion: 0.14
Nodes (6): _extract_sse_delta(), MidStreamError, _openai_endpoint(), RouterError, RouterResponse, StreamChunk

### Community 27 - "RouterExhaustedError"
Cohesion: 0.22
Nodes (3): RouterExhaustedError, test_no_keys_configured_raises_structured_error(), test_null_json_fields_do_not_crash_router()

### Community 30 - "sushi/__init__.py"
Cohesion: 0.12
Nodes (5): _build_parser(), main(), _run_server(), test_cli_start_invokes_server_runner_on_loopback(), test_package_imports()

### Community 32 - "MockD1PreparedStatement"
Cohesion: 0.17
Nodes (3): 6. Phase 1B Gate 4 (Cloudflare Worker & Hybrid Relay Implementation Notes), MockD1Database, MockD1PreparedStatement

### Community 33 - "body/__init__.py"
Cohesion: 0.08
Nodes (22): try_fast_path(), create_workspace_item(), _default_activate_hwnd(), _default_enum_windows(), _default_pycaw_endpoint(), _default_read_clipboard(), _default_write_clipboard(), focus_window_by_title() (+14 more)

### Community 34 - "test_watchdog.py"
Cohesion: 0.15
Nodes (6): _make_config(), test_cli_watchdog_subcommand_invokes_supervisor(), test_watchdog_bounded_backoff_and_crash_loop_circuit_breaker(), _fake_alert(), test_watchdog_soft_reap_and_two_sample_hard_kill_hysteresis(), _fake_alert()

### Community 35 - "start_tunnel.py"
Cohesion: 0.06
Nodes (16): extract_tailscale_https_url(), extract_trycloudflare_url(), _load_env_hint(), main(), _print_banner(), _probe_tailscale(), render_qr_ascii(), select_provider() (+8 more)

### Community 36 - "safety.py"
Cohesion: 0.16
Nodes (4): ApprovalDeniedError, ApprovalRequiredError, ApprovalTimeoutError, SafetyError

### Community 37 - "package.json"
Cohesion: 0.12
Nodes (18): @cloudflare/workers-types, typescript, vitest, wrangler, devDependencies, @cloudflare/workers-types@^5.20261127.1, typescript@^5.8.2, vitest@^3.1.1 (+10 more)

### Community 38 - "app.py"
Cohesion: 0.08
Nodes (5): ApprovalError, MemoryErrorBase, ApprovalDecisionPayload, ChatPayload, LoginPayload

### Community 39 - "compilerOptions"
Cohesion: 0.13
Nodes (14): compilerOptions, exactOptionalPropertyTypes, lib, module, moduleResolution, noEmit, noFallthroughCasesInSwitch, noImplicitReturns (+6 more)

### Community 42 - "auth.py"
Cohesion: 0.14
Nodes (11): auth_login(), websocket_endpoint(), _derive_signing_key(), extract_client_ip(), is_allowed_ws_origin(), is_https_connection(), _normalize_host_port(), sign_session_token() (+3 more)

### Community 43 - "OriginAuthMiddleware"
Cohesion: 0.23
Nodes (3): _extract_header(), _send_json_error(), verify_origin_headers()

### Community 44 - "verify_phase1a.py"
Cohesion: 0.24
Nodes (9): _check_banned_models(), _check_live_server_and_rss(), _check_memory_fts_roundtrip(), main(), _measure_process_tree_rss_mb(), _pick_port(), _run_cmd(), _run_live_smoke() (+1 more)

### Community 45 - "test_memory.py"
Cohesion: 0.23
Nodes (6): _setup_store(), test_fts5_bm25_recall_and_12k_prompt_budget(), test_tier1_window_prunes_to_20_turns_and_6000_chars(), test_tier3_deny_and_path_traversal_and_expiry(), test_tier3_markdown_write_requires_red_approval_and_is_idempotent(), test_wal_pragmas_and_user_md_bootstrap()

### Community 46 - "BrowserHarness"
Cohesion: 0.10
Nodes (8): 8. Phase 2 Gate 3 (Windows Body & Voice Engineering Review Guardrails), _run(), BrowserCdpUnreachableError, BrowserHarness, _exec(), _exec(), _exec(), _exec()

### Community 48 - "test_fast_path.py"
Cohesion: 0.14
Nodes (10): _bench(), _run_voice(), _make_temp_memory(), FastPathRouter, OSHandlers, _make_memory(), test_fast_path_1000_query_p99_under_50ms(), test_fast_path_green_intents_and_timers() (+2 more)

### Community 49 - "design.md"
Cohesion: 0.18
Nodes (6): ADR 001: Official Meta WhatsApp Business Cloud API (`hermes whatsapp-cloud`), ADR 004: Installable Sushi PWA Mobile App (Superseding ADR 001 for Phase 1A), ADR 005: Forever-Free Cloudflare Hybrid Relay (`SUSHI_MODE=hybrid`), ADR 006: Local Windows Session 1 Body, Execution Broker, Watchdog & Voice Wake, Consequences, Decision

### Community 50 - "test_safety_and_os_primitives.py"
Cohesion: 0.13
Nodes (8): ExecutionRequest, _make_memory(), test_config_loads_phase2_aliases_and_rejects_excess_watchdog_hard_mb(), test_memory_expire_approval_and_audit_and_listener(), test_os_primitives_allowlist_and_workspace_jail(), test_safety_gate_classification_matrix(), test_safety_gate_green_yellow_and_countdown_abort(), test_safety_gate_red_approve_deny_and_fail_closed_timeout()

### Community 51 - "cua_mcp.py"
Cohesion: 0.09
Nodes (7): _ActiveBridge, BridgeUnavailableError, CuaMcpBridge, _default_session_factory(), McpSessionProtocol, reap_idle(), _StdioMcpSession

### Community 52 - "test_cua_mcp_stdio_session_and_convenience_methods"
Cohesion: 0.10
Nodes (8): _FakeMcpSession, _make_memory(), test_cua_mcp_lazy_spawn_fallback_and_idle_reap(), _session_factory(), test_cua_mcp_missing_binary_and_session0_raise_bridge_unavailable(), test_cua_mcp_safety_gate_amber_abort_and_red_fail_closed(), _session_factory(), test_cua_mcp_stdio_session_and_convenience_methods()

### Community 53 - "Phase 1B Deployment Guide — Forever-Free 24/7 Cloudflare Hybrid Relay (`SUSHI_MODE=hybrid`)"
Cohesion: 0.29
Nodes (6): 1. Prerequisites, 2. Provision Cloudflare D1 & Worker (`relay/`), 3. Set Worker Secrets (NEVER in `wrangler.toml`), 4. Configure Local Laptop (`.env`) & Tailscale Funnel, 5. Verification Checklist, Phase 1B Deployment Guide — Forever-Free 24/7 Cloudflare Hybrid Relay (`SUSHI_MODE=hybrid`)

### Community 54 - ".handle"
Cohesion: 0.11
Nodes (5): FastPathResult, _compute(), _format_number(), normalize_fast_path_text(), SafetyTier

### Community 55 - "browser_harness.py"
Cohesion: 0.11
Nodes (7): _default_http_client_factory(), _default_ws_factory(), _default_spawn(), kill_proc_tree(), main(), process_tree_rss_mb(), WatchdogCapExceededError

### Community 57 - "ApprovalRecord"
Cohesion: 0.15
Nodes (3): ApprovalRecord, _parse_iso(), _utc_now()

### Community 58 - "SushiConfig"
Cohesion: 0.19
Nodes (8): SushiConfig, _make_memory(), _mock_cdp_transport(), test_browser_harness_attach_only_cdp_operations(), test_browser_harness_bounded_headless_headroom_and_cleanup(), test_browser_harness_dom_text_version_fallback_and_reap(), test_browser_harness_red_tier_blocks_submit_auth_and_downloads(), test_browser_harness_unreachable_cdp_fails_fast_without_spawning()

### Community 59 - "WatchdogSupervisor"
Cohesion: 0.16
Nodes (5): _run(), run_watchdog_cli(), WatchdogSnapshot, WatchdogState, WatchdogSupervisor

### Community 60 - "Project Sushi (`sushi`) — Phased Functional Specification"
Cohesion: 0.11
Nodes (19): Acceptance Gate, Acceptance Gate, Acceptance Gate, Acceptance Gate, Acceptance Gate, Acceptance Gate, Functional Requirements, Functional Requirements (+11 more)

### Community 62 - "update_graph.py"
Cohesion: 0.39
Nodes (3): find_graphify_executable(), main(), update_graph()

### Community 64 - "verify_phase2.py"
Cohesion: 0.24
Nodes (10): _check_fast_path_benchmark(), _check_integrated_live_rss_mb(), _check_live_session1_hardware(), _check_no_torch_installed(), _check_red_tier_fail_closed(), _check_session1_installer_dry_run(), _check_watchdog_caps_and_circuit(), main() (+2 more)

### Community 65 - "WakeDrainWorker"
Cohesion: 0.07
Nodes (12): 1. Phase 1B Closure Summary, Phase 1B — Cloudflare Worker 24/7 Hybrid Relay (`SUSHI_MODE=hybrid`) (`[x]` Complete), 5. Phase 1B Gate 3 (Hybrid Relay Engineering Review Guardrails), RelayClient, RelayClientError, RelayQueueItem, OriginAuthMiddleware, sign_origin_headers() (+4 more)

### Community 67 - "_stream_chat_turn"
Cohesion: 0.13
Nodes (15): Architecture & Dependency DAG (Zero Cycles), `gstack-plan-eng-review` & `speckit-analyze` Findings (Baked Into Slices), Phase 2 Implementation Plan — Local Windows Body, Wake/Wispr & 4-Tier GUI Pyramid, Vertical Slices & RAM Impact Summary, _stream_chat_turn(), Part A — Core Local Body (Chat 2: Slices 1–3), Part B — Hands, Browser & Desktop Voice Wake (Chat 3: Slices 4–7), Phase 2 Tasks — Local Windows Body, Wake/Wispr & 4-Tier GUI Pyramid (+7 more)

### Community 69 - "wispr_bridge.py"
Cohesion: 0.22
Nodes (8): _default_is_wispr_running(), _default_win32_key_event(), _INPUT, _INPUT_UNION, _KEYBDINPUT, _resolve_vk(), send_hotkey(), VoiceBackendError

### Community 70 - "Project Sushi (`sushi`) — Lessons Learned & Pitfall Guardrails"
Cohesion: 0.29
Nodes (7): 1. `sushi-v1-archive` Architectural & Code Pitfalls (DO NOT REPEAT), 2. Retired / Banned Late-2026 LLM Endpoints (HARD REJECT), 3. Workspace & Tooling Notes, 4. Phase 1A Gate 5 (ACR Security & Mobile PWA Guardrails), 7. Phase 1B Gate 5–6 (Live Cloudflare Worker, Tailscale Funnel & Sleep/Wake Findings), 9. Phase 2 Gate 4B (Cua/MCP, CDP Browser, Voice Wake & Coverage Verification Notes), Project Sushi (`sushi`) — Lessons Learned & Pitfall Guardrails

### Community 71 - "test_wispr_hotkey_releases_modifiers_and_routes_fast_path"
Cohesion: 0.16
Nodes (4): _make_memory(), test_wispr_groq_fallback_and_banned_model_rejection(), _groq_transport(), test_wispr_hotkey_releases_modifiers_and_routes_fast_path()

### Community 72 - "Core Principles"
Cohesion: 0.15
Nodes (12): Core Principles, Development Workflow & Quality Gates, Governance, I. Forever-Free, Open-Source Portability (NON-NEGOTIABLE), II. Low-RAM Discipline (`<= 384 MB` Target / `500 MB` Hard Cap), III. Windows Interactive Session 1 Execution, IV. Tiered Permission Gates & Locked Security Defaults, Project Sushi Constitution (+4 more)

### Community 74 - "test_double_clap_dsp_positive_negative_and_cooldown"
Cohesion: 0.24
Nodes (6): _make_clap_impulse(), _pcm_to_wav_bytes(), _silence(), _sustained_speech(), test_double_clap_dsp_positive_negative_and_cooldown(), test_silero_vad_onnx_gating_and_in_memory_wav()

### Community 76 - "Project Sushi (`sushi`) — Master Agent Rules"
Cohesion: 0.25
Nodes (7): 1. Environment, Paths & Cross-Machine Rules, 2. Graphify-First Codebase Navigation Rule, 3. Permanent Architectural Laws (Summary), 4. Mandatory Start-of-Chat & End-of-Chat Handoff Protocol, End of Every Chat, Project Sushi (`sushi`) — Master Agent Rules, Start of Every Chat

### Community 82 - "README.md"
Cohesion: 0.29
Nodes (4): Project Sushi (`sushi`) — Canonical Glossary, Key Documents, Project Sushi (`sushi`), Quick Start

### Community 85 - "Project Sushi (`sushi`) — Implementation Progress"
Cohesion: 0.33
Nodes (5): Phase 0 — Greenfield Setup & Persistent Environment (`[x]` Complete), Phase 2 — Local Windows Body, Wake/Wispr & 4-Tier GUI Pyramid (`[~]` In Progress — Gate 4 Complete), Phase 3 — Generalized 4-Stage Verification Loop & Antigravity Bridge (`[ ]` Pending), Phase 4 — Hardening, BYO Linux Split Bundle & 72h Soak Test (`[ ]` Pending), Project Sushi (`sushi`) — Implementation Progress

### Community 89 - "_handler"
Cohesion: 0.40
Nodes (3): _handler(), _headless_transport(), _version_only_transport()

## Knowledge Gaps
- **1 isolated node(s):** `sushi`
  These have ≤1 connection - possible missing edges or undocumented components. (Counts symbols only; 722 node(s) total have ≤1 connection when file, concept and rationale nodes are included.)
- **32 thin communities (<3 nodes) omitted from report** — run `graphify query` to explore isolated nodes.

## Suggested Questions
_Questions this graph is uniquely positioned to answer:_

- **Why does `SushiConfig` connect `SushiConfig` to `.close`, `create_app`, `test_hybrid_config_and_auth.py`, `SushiConfig`, `ChatMessage`, `test_config.py`, `_make_test_app`, `LLMRouter`, `load_config`, `router.py`, `RouterExhaustedError`, `sushi/__init__.py`, `test_watchdog.py`, `app.py`, `BrowserHarness`, `test_fast_path.py`, `cua_mcp.py`, `test_cua_mcp_stdio_session_and_convenience_methods`, `browser_harness.py`, `WatchdogSupervisor`, `Project Sushi (`sushi`) — Phased Functional Specification`, `test_voice_wake_edge_cases_handy_win32_sendinput_and_ort`, `SushiConfig`, `_stream_chat_turn`, `wispr_bridge.py`, `test_wispr_hotkey_releases_modifiers_and_routes_fast_path`, `CdpWebSocketProtocol`, `transcribe_groq_wav`?**
  _High betweenness centrality (0.147) - this node is a cross-community bridge._
- **Are the 39 inferred relationships involving `SushiConfig` (e.g. with `_run()` and `_run_voice()`) actually correct?**
  _`SushiConfig` has 39 INFERRED edges - model-reasoned connections that need verification._
- **What connects `sushi` to the rest of the system?**
  _1 weakly-connected nodes found - possible documentation gaps or missing edges._
- **Should `.close` be split into smaller, more focused modules?**
  _Cohesion score 0.12418300653594772 - nodes in this community are weakly interconnected._
- **Why does `Project Sushi (`sushi`) — Lessons Learned & Pitfall Guardrails` connect `Project Sushi (`sushi`) — Lessons Learned & Pitfall Guardrails` to `MockD1PreparedStatement`, `WakeDrainWorker`, `README.md`, `BrowserHarness`?**
  _High betweenness centrality (0.146) - this node is a cross-community bridge._
- **Are the 18 inferred relationships involving `MemoryStore` (e.g. with `Local FastAPI Hybrid Additions (`src/sushi/relay/`)` and ``gstack-plan-eng-review` & `speckit-analyze` Findings (Baked Into Slices)`) actually correct?**
  _`MemoryStore` has 18 INFERRED edges - model-reasoned connections that need verification._
- **Should `create_app` be split into smaller, more focused modules?**
  _Cohesion score 0.0761904761904762 - nodes in this community are weakly interconnected._