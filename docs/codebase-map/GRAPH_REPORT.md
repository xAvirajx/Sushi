# Graph Report - Sushi V2  (2026-12-02)

## Corpus Check
- 123 files · ~109,640 words
- Verdict: corpus is large enough that graph structure adds value.
- Unclassified: 10 file(s) not represented in the graph (top: (none) 6, .example 1, .template 1)

## Summary
- 2320 nodes · 5610 edges · 148 communities (101 shown, 47 thin omitted)
- Extraction: 80% EXTRACTED · 20% INFERRED · 0% AMBIGUOUS · INFERRED: 1098 edges (avg confidence: 0.91)
- Token cost: 0 input · 0 output

## Graph Freshness
- Built from commit: `a8f476a1`
- Run `git rev-parse HEAD` and compare to check if the graph is stale.
- Run `graphify update .` after code changes (no API cost).

## Community Hubs (Navigation)
- app.py
- create_app
- Project Sushi (`sushi`) — System Architecture & Design
- time
- clap_vad.py
- WakeDrainWorker
- AlertDeliveryError
- auth.ts
- ChatMessage
- 002-wispr-hotkey-and-voice-fallback.md
- 003-forever-free-portable-architecture.md
- safety.py
- sushi
- safety_guard.py
- Project Sushi (`Sushi`) — Session Summary & Execution Roadmap
- Deep Research & Blueprint Index
- app.js
- _make_test_app
- _format_iso
- router.py
- SushiConfig
- validate_model_allowed
- manifest.json
- TimerManager
- pipeline.py
- Sushi (`SOUL.md`)
- sw.js
- config.py
- relay.test.ts
- MockD1PreparedStatement
- body/__init__.py
- classify_delegation_tier
- start_tunnel.py
- _make_config
- package.json
- index.ts
- compilerOptions
- CrossModelCritic
- MemoryStore
- auth.py
- OriginAuthMiddleware
- verify_phase2.py
- WatchdogSupervisor
- BrowserHarness
- SafetyError
- clap_vad.py
- design.md
- ExecutionRequest
- CuaMcpBridge
- test_cua_mcp.py
- Phase 1B Deployment Guide — Forever-Free 24/7 Cloudflare Hybrid Relay (`SUSHI_MODE=hybrid`)
- middleware.py
- sys
- UiaAction
- memory.py
- SushiConfig
- DoubleClapDetector
- AudioDeviceUnavailableError
- test_voice_wake_edge_cases_handy_win32_sendinput_and_ort
- fast_path.py
- test_verification_pipeline.py
- VoiceWakeWorker
- json
- test_antigravity_bridge_effective_tier_and_safe_generator_model_name
- SafetyTier
- McpSessionProtocol
- test_wispr_hotkey_releases_modifiers_and_routes_fast_path
- test_real_mic_dsp_thresholds_sample_rate_resample_wake_worker_and_mic_test
- test_win64_sendinput_struct_size_handy_config_vad_float32_and_mic_reconnect
- Core Principles
- argparse
- test_harness_hooks.py
- main
- wispr_bridge.py
- _FakeProcess
- queue.ts
- test_antigravity_bridge.py
- test_memory.py
- bridge/__init__.py
- pytest
- test_wake_drain.py
- Project Sushi (`sushi`) — Phased Functional Specification
- _bench
- test_watchdog_run_kills_orphan_on_cancel_passes_env_file_and_stays_under_25mb
- IPRateLimiter
- test_config.py
- .close
- test_antigravity_bridge_single_flight_safety_gate_and_verification_pipeline
- test_double_clap_dsp_positive_negative_and_cooldown
- test_voice_wake_worker_dispatches_wispr_and_groq_vad_paths
- antigravity.py
- test_bridge_lock_timeout_race_aclose_order_and_backend_headroom_serialization
- .list_verification_runs
- kill_proc_tree
- test_watchdog_bounded_backoff_and_crash_loop_circuit_breaker
- CdpWebSocketProtocol
- Project Sushi (`sushi`) — Lessons Learned & Pitfall Guardrails
- Project Sushi (`sushi`) — Implementation Progress
- SafetyGate
- block_secrets.py
- sys
- test_agy_stream_oom_cap_large_ndjson_line_and_lifespan_cleanup
- audit_harness_budget.py
- SafetyTier
- load_config
- .build_prompt_context
- test_agy_cli_backend_timeout_and_cancellation_kill_process_tree
- test_agy_stream_bounds_summary_events_and_cancels_sibling_pump_on_overflow
- 8. Phase 1B Cloudflare Hybrid Relay Contracts (`SUSHI_MODE=hybrid`)
- test_agy_cli_backend_detects_headless_soft_denial_on_exit_zero
- httpx
- BrowserCdpUnreachableError
- proxy.ts
- ._apply_item_locally
- ConfigError
- DictationResult
- Project Sushi (`sushi`) — Master Agent Rules
- RouterExhaustedError
- 7. Phase 1A PWA Server, WebSocket Envelope, Urgent Alerts & Tunnel Contracts
- extract_client_ip
- Wave 3 — Phase 1A/1B & Phase 2 Retrofit (`[x]` Complete)
- .close
- Headless Batch Loop
- vertical-slice-build/SKILL.md
- websocket_endpoint
- Harness Ablation Audit
- hooks/README.md
- test_antigravity_bridge_single_flight_safety_gate_and_verification_pipeline
- _check_voice_wake_pipeline
- test_cua_mcp_stdio_session_and_convenience_methods
- test_cua_mcp_cross_task_reap_uses_same_owner_task_and_evicts_broken
- test_ergo_capability_guard_blocks_vision_and_audio_requests
- hashlib
- RelayClient
- Project Sushi (`sushi`) — Master Agent Rules
- Windows Interactive Session 1 Body & Voice Rules
- _handler
- test_locked_security_flags_cannot_be_disabled
- test_smoke.py
- WatchdogState
- WatchdogSnapshot
- test_ablated_prompts_are_concise_and_free_of_redundant_cot_prose

## God Nodes (most connected - your core abstractions)
1. `MemoryStore` - 94 edges
2. `SushiConfig` - 93 edges
3. `SafetyGate` - 90 edges
4. `SafetyTier` - 77 edges
5. `LLMRouter` - 77 edges
6. `create_app()` - 75 edges
7. `BrowserHarness` - 41 edges
8. `FastPathRouter` - 41 edges
9. `load_config()` - 35 edges
10. `OSPrimitiveError` - 32 edges

## Surprising Connections (you probably didn't know these)
- `Locked Non-Negotiable Invariants` --references--> `SafetyGate`  [INFERRED]
  AGENTS.md → src/sushi/body/safety.py
- `Locked Non-Negotiable Invariants` --references--> `SafetyGate`  [INFERRED]
  CLAUDE.md → src/sushi/body/safety.py
- `SQLite Audit Table, WebSocket Event & `.env.example` Additions` --references--> `MemoryStore`  [INFERRED]
  design.md → src/sushi/core/memory.py
- `4. Verified Late-2026 Free LLM Fallback Router (`src/sushi/core/router.py`)` --references--> `RouterExhaustedError`  [INFERRED]
  design.md → src/sushi/core/router.py
- `5. Verification Checklist` --references--> `WakeDrainWorker`  [INFERRED]
  docs/deploy_phase1b_relay.md → src/sushi/relay/wake_drain.py

## Import Cycles
- None detected.

## Communities (148 total, 47 thin omitted)

### Community 0 - "app.py"
Cohesion: 0.13
Nodes (3): ApprovalDecisionPayload, ChatPayload, LoginPayload

### Community 1 - "create_app"
Cohesion: 0.15
Nodes (11): 11. Phase 2 Gate 6 (Live Windows Session 1 Smoke Hotfixes), create_app(), auth_me(), chat_sse(), event_stream(), _parse_profile(), _require_cookie_auth(), _stream_chat_turn() (+3 more)

### Community 2 - "Project Sushi (`sushi`) — System Architecture & Design"
Cohesion: 0.14
Nodes (14): 10. Phase 3 Verification Pipeline & Antigravity Bridge Contracts, 1. Portable Deployment Modes (`SUSHI_MODE`), 2. 4-Tier Execution Pyramid (Windows Interactive Session 1), 3. Hands-Free Wake & Voice Input, 4-Stage Pipeline & Antigravity Bridge Sequence, 4-Stage Verification Pipeline, 4. Verified Late-2026 Free LLM Fallback Router (`src/sushi/core/router.py`), 5. 3-Tier SQLite WAL+FTS5 + Markdown Memory (`src/sushi/core/memory.py`) (+6 more)

### Community 3 - "time"
Cohesion: 0.12
Nodes (20): _check_live_server_and_rss(), main(), _measure_process_tree_rss_mb(), _pick_port(), _run_cmd(), _assert_rss_within_budget(), _check_hybrid_e2e_wake_drain_and_rss(), do_GET() (+12 more)

### Community 4 - "clap_vad.py"
Cohesion: 0.20
Nodes (3): SileroVadGate, _to_float32(), _to_int16()

### Community 5 - "WakeDrainWorker"
Cohesion: 0.12
Nodes (5): Cloudflare Hybrid Relay & Messaging Channel Rules, Phase 1B — Cloudflare Worker 24/7 Hybrid Relay (`SUSHI_MODE=hybrid`) (`[x]` Complete), 5. Phase 1B Gate 3 (Hybrid Relay Engineering Review Guardrails), OriginAuthMiddleware, WakeDrainWorker

### Community 6 - "AlertDeliveryError"
Cohesion: 0.20
Nodes (6): Phase 1A — All-Local Core + Installable Sushi PWA (`[x]` Complete), Acceptance Gate, Functional Requirements, Phase 1A — All-Local Core + Installable Sushi PWA (`COMPLETE`), AlertDeliveryError, AlertSkipped

### Community 7 - "auth.ts"
Cohesion: 0.14
Nodes (26): buildSessionCookie(), checkEdgeRateLimit(), constantTimeEqual(), encoder, extractClientIp(), importSessionHmacKey(), isHttpsRequest(), LOCKOUT_SECONDS (+18 more)

### Community 8 - "ChatMessage"
Cohesion: 0.07
Nodes (13): _make_config(), test_429_triggers_immediate_failover_and_60s_cooldown(), test_5xx_performs_one_jittered_retry_before_failover(), fake_sleep(), test_critic_profile_excludes_gemini_family(), test_ergo_disabled_by_default_preserves_zero_cost_mode(), test_exhausted_providers_raises_structured_error(), test_fast_profile_happy_path_uses_gemini_38_flash() (+5 more)

### Community 13 - "safety.py"
Cohesion: 0.14
Nodes (10): _all_arg_strings(), _arg_text(), _check_protected_parts(), is_protected_relative_path(), is_reversible_action(), _matches_red_pattern(), _normalize_hotkey(), _normalize_tokens() (+2 more)

### Community 16 - "safety_guard.py"
Cohesion: 0.18
Nodes (13): _check_segment_hygiene(), _decode_c_escaped_git_path(), _has_meaningful_parts(), _is_junction(), _is_unc_or_device_path(), isolate_dirty_paths(), _normalize_porcelain_entry(), _parse_porcelain_paths() (+5 more)

### Community 17 - "Project Sushi (`Sushi`) — Session Summary & Execution Roadmap"
Cohesion: 0.20
Nodes (9): 1. Core Architectural Decisions, 2. Completed vs. Current State, 3. `.env` Setup Checklist (`D:\Sushi V2\.env`), 4. Next Steps Execution Sequence, 5. Standard Cross-Chat Handoff Snippets, Project Sushi (`Sushi`) — Session Summary & Execution Roadmap, Step 1: Build Phase 1A in a Fresh Antigravity Chat, Step 2: Launch & Install Sushi on Your Phone (+1 more)

### Community 19 - "app.js"
Cohesion: 0.09
Nodes (27): appendMessage(), approvalsTray, appView, audioChunks, chatFeed, checkRelayHealth(), composerForm, connectWebSocket() (+19 more)

### Community 20 - "_make_test_app"
Cohesion: 0.12
Nodes (11): _make_test_app(), test_cookie_authenticated_ws_and_http_approvals(), test_create_app_rejects_banned_stt_model(), test_health_and_pwa_static_shell(), test_login_cookie_attributes_and_ip_lockout(), test_pwa_png_icons_safe_area_and_mobile_js_guards(), test_voice_rejects_unauthenticated_before_reading_multipart(), test_voice_upload_requires_auth_enforces_10mb_and_forwards_to_groq() (+3 more)

### Community 22 - "router.py"
Cohesion: 0.07
Nodes (17): _build_gemini_body(), _Candidate, _CandidateAttemptError, ChatMessage, _extract_gemini_text(), _extract_openai_text(), _extract_sse_delta(), MidStreamError (+9 more)

### Community 23 - "SushiConfig"
Cohesion: 0.09
Nodes (11): Architecture & Dependency DAG (Zero Cycles), Phase 3 Implementation Plan — Generalized 4-Stage Cross-Model Verification Loop & Antigravity Bridge, `speckit-analyze` & `gstack-plan-eng-review` Audit Findings (Baked Into Slices), Vertical Slices & RAM Impact Summary, _run_live_smoke(), SushiConfig, LLMRouter, test_ergo_daily_budget_guard_caps_spend_and_falls_back_cleanly() (+3 more)

### Community 24 - "validate_model_allowed"
Cohesion: 0.18
Nodes (12): _check_banned_models(), BannedModelError, validate_model_allowed(), _has_non_empty_evidence(), _matches_expected_type(), _matches_json_type(), run_deterministic_checks(), _validate_schema() (+4 more)

### Community 25 - "manifest.json"
Cohesion: 0.20
Nodes (9): background_color, description, display, icons, name, scope, short_name, start_url (+1 more)

### Community 27 - "pipeline.py"
Cohesion: 0.06
Nodes (29): Typed Data Models & Error Contracts, Project Sushi (`sushi`) — Canonical Glossary, _parse_critic_verdict(), _fail_closed(), _strip_optional_json_fence(), capture_evidence(), compute_file_sha256(), compute_paths_sha256() (+21 more)

### Community 30 - "config.py"
Cohesion: 0.11
Nodes (4): 14. Phase 3 Gate 5 (ACR Hardening & Verification Lessons), _default_ws_factory(), process_tree_rss_mb(), test_process_tree_rss_mb_aggregates_and_handles_exited()

### Community 31 - "relay.test.ts"
Cohesion: 0.13
Nodes (19): ORIGIN_SIGNATURE_HEADER, ORIGIN_TIMESTAMP_HEADER, worker, BANNED_MODEL_PATTERNS, BANNED_PROVIDERS, BannedModelError, extractGeminiText(), extractOpenAIText() (+11 more)

### Community 32 - "MockD1PreparedStatement"
Cohesion: 0.17
Nodes (3): 6. Phase 1B Gate 4 (Cloudflare Worker & Hybrid Relay Implementation Notes), MockD1Database, MockD1PreparedStatement

### Community 33 - "body/__init__.py"
Cohesion: 0.07
Nodes (26): Complete Execution Safety Tier Matrix, _check_live_session1_hardware(), create_workspace_item(), _default_activate_hwnd(), _default_enum_windows(), _default_pycaw_endpoint(), _default_read_clipboard(), _default_write_clipboard() (+18 more)

### Community 34 - "classify_delegation_tier"
Cohesion: 0.07
Nodes (22): _guarded_exec(), BridgeBusyError, BridgeSafetyError, DelegationMode, classify_delegation_tier(), GitState, inspect_git_state(), validate_delegation_flags() (+14 more)

### Community 35 - "start_tunnel.py"
Cohesion: 0.07
Nodes (16): extract_tailscale_https_url(), extract_trycloudflare_url(), _load_env_hint(), main(), _print_banner(), _probe_tailscale(), render_qr_ascii(), select_provider() (+8 more)

### Community 36 - "_make_config"
Cohesion: 0.32
Nodes (3): _make_config(), test_agy_cli_backend_missing_binary_and_antigravity_cli_path_override(), test_antigravity_backend_protocol_supports_sdk_dropin_and_no_runtime_asserts()

### Community 37 - "package.json"
Cohesion: 0.12
Nodes (18): @cloudflare/workers-types, typescript, vitest, wrangler, devDependencies, @cloudflare/workers-types@^5.20261127.1, typescript@^5.8.2, vitest@^3.1.1 (+10 more)

### Community 38 - "index.ts"
Cohesion: 0.25
Nodes (17): buildLogoutCookie(), getCookie(), SESSION_COOKIE_NAME, decoder, encoder, handleChat(), handleRelayAck(), handleRequest() (+9 more)

### Community 39 - "compilerOptions"
Cohesion: 0.13
Nodes (14): compilerOptions, exactOptionalPropertyTypes, lib, module, moduleResolution, noEmit, noFallthroughCasesInSwitch, noImplicitReturns (+6 more)

### Community 40 - "CrossModelCritic"
Cohesion: 0.12
Nodes (10): CrossModelCritic, _make_config(), test_critic_blocks_banned_models_and_identical_generator_self_grading(), test_critic_excludes_generator_provider_and_fails_over_to_other_provider(), test_critic_invokes_non_gemini_profile_and_parses_pass_verdict(), handler(), test_critic_json_encodes_task_context_blocks_same_model_and_strips_think(), test_critic_malformed_non_json_fails_closed() (+2 more)

### Community 42 - "auth.py"
Cohesion: 0.21
Nodes (6): _derive_signing_key(), is_allowed_ws_origin(), _normalize_host_port(), sign_session_token(), verify_app_secret(), verify_session_token()

### Community 44 - "verify_phase2.py"
Cohesion: 0.11
Nodes (17): _check_integrated_live_rss_mb(), _check_no_torch_installed(), _check_session1_installer_dry_run(), _check_watchdog_caps_and_circuit(), _run(), main(), _pick_free_port(), _run_cmd() (+9 more)

### Community 46 - "BrowserHarness"
Cohesion: 0.13
Nodes (6): BrowserHarness, _exec(), _exec(), _exec(), _exec(), ExecutionResult

### Community 47 - "SafetyError"
Cohesion: 0.12
Nodes (9): Typed Interfaces & Error Codes, Acceptance Gate, Functional Requirements, Phase 2 — Local Windows Body, Wake/Wispr & 4-Tier GUI Pyramid (`IN PROGRESS — SPEC LOCKED`), ApprovalDeniedError, ApprovalRequiredError, ApprovalTimeoutError, SafetyError (+1 more)

### Community 48 - "clap_vad.py"
Cohesion: 0.16
Nodes (5): AudioDeviceUnavailableError, BlockTelemetry, iter_microphone_blocks(), run_mic_diagnostic(), select_input_stream_params()

### Community 49 - "design.md"
Cohesion: 0.16
Nodes (6): ADR 001: Official Meta WhatsApp Business Cloud API (`hermes whatsapp-cloud`), ADR 004: Installable Sushi PWA Mobile App (Superseding ADR 001 for Phase 1A), ADR 005: Forever-Free Cloudflare Hybrid Relay (`SUSHI_MODE=hybrid`), ADR 006: Local Windows Session 1 Body, Execution Broker, Watchdog & Voice Wake, Consequences, Decision

### Community 50 - "ExecutionRequest"
Cohesion: 0.06
Nodes (15): ExecutionRequest, _make_memory(), test_config_loads_phase2_aliases_and_rejects_excess_watchdog_hard_mb(), test_default_pycaw_endpoint_handles_mta_changed_mode(), test_memory_expire_approval_and_audit_and_listener(), test_os_primitives_allowlist_and_workspace_jail(), test_os_primitives_blocks_cwd_binary_hijack_and_com_release_order(), test_os_primitives_delete_workspace_item_jailed_and_rejects_escape() (+7 more)

### Community 51 - "CuaMcpBridge"
Cohesion: 0.20
Nodes (3): _ActiveBridge, CuaMcpBridge, reap_idle()

### Community 52 - "test_cua_mcp.py"
Cohesion: 0.16
Nodes (7): _FakeMcpSession, _make_memory(), test_cua_mcp_lazy_spawn_fallback_and_idle_reap(), _session_factory(), test_cua_mcp_missing_binary_and_session0_raise_bridge_unavailable(), test_cua_mcp_safety_gate_amber_abort_and_red_fail_closed(), _session_factory()

### Community 53 - "Phase 1B Deployment Guide — Forever-Free 24/7 Cloudflare Hybrid Relay (`SUSHI_MODE=hybrid`)"
Cohesion: 0.29
Nodes (6): 1. Prerequisites, 2. Provision Cloudflare D1 & Worker (`relay/`), 3. Set Worker Secrets (NEVER in `wrangler.toml`), 4. Configure Local Laptop (`.env`) & Tailscale Funnel, 5. Verification Checklist, Phase 1B Deployment Guide — Forever-Free 24/7 Cloudflare Hybrid Relay (`SUSHI_MODE=hybrid`)

### Community 54 - "middleware.py"
Cohesion: 0.16
Nodes (4): RelayClientError, RelayQueueItem, sign_origin_headers(), verify_origin_headers()

### Community 55 - "sys"
Cohesion: 0.18
Nodes (6): _extract_file_path(), _walk(), main(), find_graphify_executable(), main(), update_graph()

### Community 57 - "memory.py"
Cohesion: 0.21
Nodes (4): ApprovalError, ApprovalRecord, _parse_iso(), _utc_now()

### Community 58 - "SushiConfig"
Cohesion: 0.11
Nodes (10): _FakeCdpWebSocket, _make_memory(), _mock_cdp_transport(), test_browser_harness_attach_only_cdp_operations(), test_browser_harness_bounded_headless_headroom_and_cleanup(), test_browser_harness_dead_ws_recovery_timeout_and_loopback_validation(), test_browser_harness_dom_text_version_fallback_and_reap(), test_browser_harness_file_backed_dom_snapshot_and_cleanup() (+2 more)

### Community 62 - "fast_path.py"
Cohesion: 0.09
Nodes (11): 9. Phase 2 Local Windows Body, Safety Gate, Watchdog & Voice Contracts, Double-Clap DSP, Silero VAD & Voice Handoff (`src/sushi/voice/`), Module Boundaries (`src/sushi/body/` & `src/sushi/voice/`), Phase 2 Environment Variables (`.env.example`), Watchdog State Machine (`src/sushi/body/watchdog.py`), FastPathError, FastPathResult, _compute() (+3 more)

### Community 63 - "test_verification_pipeline.py"
Cohesion: 0.08
Nodes (18): AlertSent, _make_config(), test_fast_path_bypasses_verification_and_p99_stays_under_50ms(), handler(), test_pipeline_bounded_repair_succeeds_on_attempt_2(), critic_handler(), fake_alert(), on_fail() (+10 more)

### Community 64 - "VoiceWakeWorker"
Cohesion: 0.14
Nodes (7): Key Phase 2 Deliverables, Next Session Boot Checklist, Project Sushi (`sushi`) — Phase 2 → Phase 3–4 Session Handoff, Verified Phase 2 Baseline, VoiceWakeWorker, _dispatch(), _spawn()

### Community 65 - "json"
Cohesion: 0.13
Nodes (8): _make_hybrid_test_app(), test_hybrid_health_requires_origin_auth_and_reports_laptop_online(), test_hybrid_mode_requires_relay_secret_and_https_or_loopback_url(), test_hybrid_origin_middleware_blocks_missing_invalid_and_stale_signatures(), test_hybrid_signed_http_sse_chat_voice_and_ws_proxy_succeed(), test_local_mode_disables_docs_and_checks_auth_before_json_parse(), test_local_mode_does_not_require_origin_headers(), test_local_mode_loads_with_empty_hybrid_fields()

### Community 67 - "SafetyTier"
Cohesion: 0.14
Nodes (10): Part B — Antigravity Bridge (`src/sushi/bridge/`), Phase 3 — Generalized 4-Stage Verification Loop & Antigravity Bridge (`[x]` Complete), AntigravityBackend, AntigravityBridge, _verify_attempt(), DelegationRequest, DelegationResult, capture_git_diff_stat() (+2 more)

### Community 68 - "McpSessionProtocol"
Cohesion: 0.13
Nodes (4): BridgeUnavailableError, _default_session_factory(), McpSessionProtocol, _StdioMcpSession

### Community 69 - "test_wispr_hotkey_releases_modifiers_and_routes_fast_path"
Cohesion: 0.16
Nodes (4): _make_memory(), test_wispr_groq_fallback_and_banned_model_rejection(), _groq_transport(), test_wispr_hotkey_releases_modifiers_and_routes_fast_path()

### Community 72 - "Core Principles"
Cohesion: 0.15
Nodes (12): Core Principles, Development Workflow & Quality Gates, Governance, I. Forever-Free, Open-Source Portability (NON-NEGOTIABLE), II. Low-RAM Discipline (`<= 384 MB` Target / `500 MB` Hard Cap), III. Windows Interactive Session 1 Execution, IV. Tiered Permission Gates & Locked Security Defaults, Project Sushi Constitution (+4 more)

### Community 73 - "argparse"
Cohesion: 0.23
Nodes (4): main(), _parse_command(), _run_step(), main()

### Community 74 - "test_harness_hooks.py"
Cohesion: 0.24
Nodes (10): _run_hook(), test_audit_harness_budget_passes_and_validates_skills(), test_block_secrets_allows_safe_targets(), test_block_secrets_blocks_sensitive_targets(), test_block_secrets_handles_malformed_or_empty_stdin_fail_closed(), test_fast_lint_passes_clean_py_and_ignores_non_py(), test_fast_lint_propagates_ruff_failure_for_bad_py(), test_hooks_json_wiring_and_no_shell_true() (+2 more)

### Community 75 - "main"
Cohesion: 0.15
Nodes (4): _build_parser(), main(), _run_server(), test_cli_start_invokes_server_runner_on_loopback()

### Community 76 - "wispr_bridge.py"
Cohesion: 0.08
Nodes (15): CapturePillProtocol, _default_http_client_factory(), _default_is_wispr_running(), _default_pill_factory(), _default_win32_key_event(), _EphemeralTkCapturePill, _HARDWAREINPUT, _INPUT (+7 more)

### Community 77 - "_FakeProcess"
Cohesion: 0.20
Nodes (8): _FakeProcess, test_agy_cli_backend_enforces_api_key_auth_and_scrubs_subprocess_env(), capture_exec(), fail_if_spawned(), test_agy_cli_backend_pins_model_runs_cached_version_preflight_and_supports_json_schema(), fake_exec(), fake_version_exec(), hang_exec()

### Community 78 - "queue.ts"
Cohesion: 0.22
Nodes (12): handleRelayQueue(), ackQueueItems(), countPendingQueue(), enqueueOfflineItem(), EnqueueResult, listPendingQueue(), MAX_QUEUE_ITEMS, parseRow() (+4 more)

### Community 79 - "test_antigravity_bridge.py"
Cohesion: 0.25
Nodes (4): test_agy_cli_backend_executes_stream_json_with_shell_false_and_no_bypass(), fake_exec(), test_agy_cli_backend_rss_headroom_preflight_blocks_spawn(), fake_exec()

### Community 80 - "test_memory.py"
Cohesion: 0.20
Nodes (8): _setup_store(), test_compiled_knowledge_tier_is_evidence_gated_deduplicated_and_bounded(), test_context_compaction_bounds_verbose_tool_and_retry_traces(), test_fts5_bm25_recall_and_12k_prompt_budget(), test_tier1_window_prunes_to_20_turns_and_6000_chars(), test_tier3_deny_and_path_traversal_and_expiry(), test_tier3_markdown_write_requires_red_approval_and_is_idempotent(), test_wal_pragmas_and_user_md_bootstrap()

### Community 81 - "bridge/__init__.py"
Cohesion: 0.09
Nodes (9): Addendum (Gate 5B — Late-2026 Antigravity Hardening & Security Audit), AgyCliBackend, create_antigravity_backend(), BridgeAuthError, BridgeError, BridgeEvent, BridgeMemoryBudgetError, BridgeTimeoutError (+1 more)

### Community 82 - "pytest"
Cohesion: 0.15
Nodes (8): _setup_memory(), test_config_loads_phase3_agy_fields_and_enforces_verification_bounds(), test_deterministic_checks_fail_on_exit_empty_missing_path_schema_and_banned_model(), test_deterministic_checks_pass_when_exit_paths_schema_and_models_valid(), test_evidence_capture_truncates_hashes_and_nonce_sandboxes_injections(), test_memory_verification_runs_table_and_tier3_untouched(), test_render_sandboxed_evidence_sanitizes_file_hashes_keys_and_captured_at(), test_stage1_2_sanitizes_control_delimiters_and_requires_edit_mutations()

### Community 83 - "test_wake_drain.py"
Cohesion: 0.18
Nodes (4): test_relay_client_signs_queue_and_ack_requests(), handler(), test_wake_drain_exponential_backoff_on_worker_errors(), test_wake_drain_strict_fifo_commit_before_ack_and_flaky_ack_idempotency()

### Community 84 - "Project Sushi (`sushi`) — Phased Functional Specification"
Cohesion: 0.18
Nodes (11): Acceptance Gate, Acceptance Gate, Acceptance Gate, Functional Requirements, Functional Requirements, Overview, Phase 0 — Greenfield Setup & Persistent Environment (`COMPLETE`), Phase 1B — Forever-Free 24/7 Cloudflare Hybrid Relay (`COMPLETE`) (+3 more)

### Community 85 - "_bench"
Cohesion: 0.18
Nodes (4): _run(), fake_alert(), _run(), _make_temp_config()

### Community 86 - "test_watchdog_run_kills_orphan_on_cancel_passes_env_file_and_stays_under_25mb"
Cohesion: 0.15
Nodes (4): test_cli_watchdog_subcommand_invokes_supervisor(), test_kill_proc_tree_terminates_then_force_kills_survivors(), test_watchdog_run_kills_orphan_on_cancel_passes_env_file_and_stays_under_25mb(), _raise_alert()

### Community 88 - "test_config.py"
Cohesion: 0.17
Nodes (5): test_bedrock_ergo_disabled_by_default_and_validates_bounds(), test_cli_rejects_non_loopback_bind_without_explicit_flag(), test_cli_status_prints_summary(), test_invalid_sushi_mode_raises(), test_ram_ceiling_enforcement()

### Community 89 - ".close"
Cohesion: 0.17
Nodes (4): _check_memory_fts_roundtrip(), test_pwa_sleep_banner_sse_fallback_and_sw_exclusions(), test_server_broadcasts_expired_red_card_and_cancels_timers_on_shutdown(), test_ws_delete_file_red_approval_card_deny_then_approve_and_pwa_contract()

### Community 91 - "test_antigravity_bridge_single_flight_safety_gate_and_verification_pipeline"
Cohesion: 0.40
Nodes (3): test_bridge_resumes_conversation_with_tail_logs_extracts_usage_and_trips_3_strike(), fake_exec(), tracked_exec()

### Community 92 - "test_double_clap_dsp_positive_negative_and_cooldown"
Cohesion: 0.23
Nodes (6): _make_clap_impulse(), _pcm_to_wav_bytes(), _silence(), _sustained_speech(), test_double_clap_dsp_positive_negative_and_cooldown(), test_silero_vad_onnx_gating_and_in_memory_wav()

### Community 94 - "antigravity.py"
Cohesion: 0.14
Nodes (20): _consume_line(), _pump_stderr(), _pump_stdout(), _record_denial(), _as_nonneg_int(), BackendExecutionResult, _bound_event_value(), _extract_conversation_id() (+12 more)

### Community 95 - "test_bridge_lock_timeout_race_aclose_order_and_backend_headroom_serialization"
Cohesion: 0.20
Nodes (6): 15. Phase 3 Gate 5A/5B (Antigravity Bridge & Verification Hardening), test_agy_duration_prompt_binding_cwd_hijack_and_cmd_block(), fake_exec(), test_bridge_lock_timeout_race_aclose_order_and_backend_headroom_serialization(), execute(), slow_exec()

### Community 97 - "kill_proc_tree"
Cohesion: 0.17
Nodes (8): Antigravity Bridge & 4-Stage Verification Rules, kill_proc_tree(), _is_explicit_path(), _reject_dangerous_windows_shim(), resolve_agy_executable(), Part B — Antigravity Bridge & Phase 3 E2E Verification (Gate 4B / Chat 3: Slices 4–6), Phase 3 Tasks — Generalized 4-Stage Verification Loop & Antigravity Bridge, Slice 5 — `AgyCliBackend`, RSS Headroom Guard, Cancellation Cleanup & Pipeline Integration

### Community 98 - "test_watchdog_bounded_backoff_and_crash_loop_circuit_breaker"
Cohesion: 0.17
Nodes (6): _make_config(), test_watchdog_bounded_backoff_and_crash_loop_circuit_breaker(), _fake_alert(), test_watchdog_cli_main_and_keyboard_interrupt(), test_watchdog_soft_reap_and_two_sample_hard_kill_hysteresis(), _fake_alert()

### Community 100 - "Project Sushi (`sushi`) — Lessons Learned & Pitfall Guardrails"
Cohesion: 0.22
Nodes (9): 12. Phase 3 Gate 4A (4-Stage Cross-Model Verification Loop), 13. Phase 3 Gate 4B (Antigravity CLI Bridge & Verification Gate), 1. `sushi-v1-archive` Architectural & Code Pitfalls (DO NOT REPEAT), 2. Retired / Banned Late-2026 LLM Endpoints (HARD REJECT), 3. Workspace & Tooling Notes, 4. Phase 1A Gate 5 (ACR Security & Mobile PWA Guardrails), 7. Phase 1B Gate 5–6 (Live Cloudflare Worker, Tailscale Funnel & Sleep/Wake Findings), 9. Phase 2 Gate 4B (Cua/MCP, CDP Browser, Voice Wake & Coverage Verification Notes) (+1 more)

### Community 101 - "Project Sushi (`sushi`) — Implementation Progress"
Cohesion: 0.18
Nodes (7): Phase 0 — Greenfield Setup & Persistent Environment (`[x]` Complete), Phase 4 — Hardening, BYO Linux Split Bundle & 72h Soak Test (`[ ]` Pending), Post-Core Polish Backlog (Deferred Until After Core Agent Phases), Project Sushi (`sushi`) — Implementation Progress, Key Documents, Project Sushi (`sushi`), Quick Start

### Community 102 - "SafetyGate"
Cohesion: 0.07
Nodes (27): Core LLM Router, Memory & PWA Server Rules, ADR 007: Generalized 4-Stage Cross-Model Verification Loop & Antigravity Bridge, Consequences & Hard Invariants, Considered Alternatives, Decision, Phase 2 — Local Windows Body, Wake/Wispr & 4-Tier GUI Pyramid (`[x]` Complete), _check_fast_path_benchmark(), _bench() (+19 more)

### Community 103 - "block_secrets.py"
Cohesion: 0.24
Nodes (3): _collect_strings(), _find_secret_violation(), main()

### Community 104 - "sys"
Cohesion: 0.11
Nodes (4): test_download_silero_vad_enforces_expected_sha256(), test_install_session1_task_ps1_dry_run(), test_verify_phase2_offline_checks_pass(), test_verify_phase3_offline_checks_pass()

### Community 106 - "audit_harness_budget.py"
Cohesion: 0.27
Nodes (4): _estimate_tokens(), main(), _parse_frontmatter(), _parse_float()

### Community 107 - "SafetyTier"
Cohesion: 0.17
Nodes (3): SafetyTier, test_critic_fences_goal_and_rejects_contradictory_or_low_confidence_pass(), test_deterministic_checks_supports_union_types_array_items_and_numeric_bounds()

### Community 108 - "load_config"
Cohesion: 0.20
Nodes (4): load_config(), SushiMode, test_default_config_values(), test_loads_from_env_file_with_environ_override()

### Community 110 - "test_agy_cli_backend_timeout_and_cancellation_kill_process_tree"
Cohesion: 0.15
Nodes (6): test_agy_cli_backend_timeout_and_cancellation_kill_process_tree(), communicate(), slow_exec(), test_agy_cli_backend_validates_strips_extra_args_and_guards_long_prompts(), communicate(), __init__()

### Community 112 - "8. Phase 1B Cloudflare Hybrid Relay Contracts (`SUSHI_MODE=hybrid`)"
Cohesion: 0.29
Nodes (7): 8. Phase 1B Cloudflare Hybrid Relay Contracts (`SUSHI_MODE=hybrid`), Local FastAPI Hybrid Additions (`src/sushi/relay/`), Origin Auth Header Signing (`SUSHI_RELAY_SECRET`), PWA Offline/Sleep & Queued-Message Indicators (`src/sushi/server/static/`), `relay/` TypeScript Cloudflare Worker Structure (Free Tier Only), Worker D1 Schema (`relay/schema.sql`), Worker Endpoints & Request/Response Contracts

### Community 115 - "BrowserCdpUnreachableError"
Cohesion: 0.27
Nodes (3): 8. Phase 2 Gate 3 (Windows Body & Voice Engineering Review Guardrails), BrowserCdpUnreachableError, _exec()

### Community 116 - "proxy.ts"
Cohesion: 0.48
Nodes (6): buildUpstreamHeaders(), FORWARDED_HTTP_HEADERS, FORWARDED_WS_HEADERS, getNormalizedTailscaleOrigin(), proxyToLaptop(), proxyWebSocketToLaptop()

### Community 118 - "ConfigError"
Cohesion: 0.20
Nodes (4): ConfigError, _parse_bool(), _parse_int(), SecurityPolicyError

### Community 120 - "Project Sushi (`sushi`) — Master Agent Rules"
Cohesion: 0.40
Nodes (4): Engineering Principles, Exact Commands, Locked Non-Negotiable Invariants, Project Sushi (`sushi`) — Master Agent Rules

### Community 121 - "RouterExhaustedError"
Cohesion: 0.15
Nodes (9): Part A — Generalized 4-Stage Cross-Model Verification Loop (`src/sushi/verification/`), Explicit Phase 4 Exclusions (Out of Scope for Phase 3), Functional Requirements, Non-Functional Requirements & Acceptance Gate, Phase 3 — Generalized 4-Stage Verification Loop & Antigravity Bridge (`IN PROGRESS — SPEC LOCKED`), send_urgent_alert(), RouterExhaustedError, Slice 6 — End-to-End Phase 3 Verification Gate & Closure (+1 more)

### Community 122 - "7. Phase 1A PWA Server, WebSocket Envelope, Urgent Alerts & Tunnel Contracts"
Cohesion: 0.40
Nodes (5): 7. Phase 1A PWA Server, WebSocket Envelope, Urgent Alerts & Tunnel Contracts, FastAPI HTTP & Auth Endpoints (`src/sushi/server/`), Tunnel & Verification Scripts (`scripts/`), Urgent Alerts (`src/sushi/channels/urgent_alerts.py`), WebSocket Message Envelope (`GET /ws`)

### Community 123 - "extract_client_ip"
Cohesion: 0.22
Nodes (4): auth_login(), _read_json_payload(), extract_client_ip(), is_https_connection()

### Community 124 - "Wave 3 — Phase 1A/1B & Phase 2 Retrofit (`[x]` Complete)"
Cohesion: 0.10
Nodes (9): Wave 3 — Phase 1A/1B & Phase 2 Retrofit (`[x]` Complete), discover_tools(), get_baseline_tools(), ToolSchema, compact_retry_traces(), compact_tool_output(), KnowledgeNote, MemoryErrorBase (+1 more)

### Community 126 - "Headless Batch Loop"
Cohesion: 0.50
Nodes (3): Headless Batch Loop, Mandatory 1-Target Dry-Run First, Required Architecture

### Community 127 - "vertical-slice-build/SKILL.md"
Cohesion: 0.50
Nodes (3): Phase 1 — Clarify & Freeze Scope, Phase 2 — Define 1–4 Ordered Vertical Slices, Phase 3 — Execute One Slice at a Time

### Community 128 - "websocket_endpoint"
Cohesion: 0.31
Nodes (9): _approval_to_event(), _broadcast(), _broadcast_approval_resolved(), list_approvals(), resolve_approval_http(), _send_ws_json(), websocket_endpoint(), _run_user_turn() (+1 more)

### Community 131 - "test_antigravity_bridge_single_flight_safety_gate_and_verification_pipeline"
Cohesion: 0.20
Nodes (6): test_antigravity_bridge_bounded_repair_and_explicit_path_errors(), execute(), test_antigravity_bridge_single_flight_safety_gate_and_verification_pipeline(), critic_handler(), execute(), fake_git()

### Community 132 - "_check_voice_wake_pipeline"
Cohesion: 0.25
Nodes (3): _check_voice_wake_pipeline(), pcm_to_wav_bytes(), _resample_mono_int16()

### Community 135 - "test_ergo_capability_guard_blocks_vision_and_audio_requests"
Cohesion: 0.25
Nodes (4): get_provider_capabilities(), _is_excluded(), ProviderCapabilities, test_ergo_capability_guard_blocks_vision_and_audio_requests()

### Community 139 - "Project Sushi (`sushi`) — Master Agent Rules"
Cohesion: 0.40
Nodes (4): Engineering Principles, Exact Commands, Locked Non-Negotiable Invariants, Project Sushi (`sushi`) — Master Agent Rules

### Community 140 - "Windows Interactive Session 1 Body & Voice Rules"
Cohesion: 0.40
Nodes (3): Windows Interactive Session 1 Body & Voice Rules, 10. Phase 2 Gate 5 (ACR Security, Win64 ABI, AnyIO & Watchdog Guardrails), __getattr__()

### Community 141 - "_handler"
Cohesion: 0.40
Nodes (3): _handler(), _headless_transport(), _version_only_transport()

## Knowledge Gaps
- **1 isolated node(s):** `sushi`
  These have ≤1 connection - possible missing edges or undocumented components. (Counts symbols only; 1087 node(s) total have ≤1 connection when file, concept and rationale nodes are included.)
- **47 thin communities (<3 nodes) omitted from report** — run `graphify query` to explore isolated nodes.

## Suggested Questions
_Questions this graph is uniquely positioned to answer:_

- **Why does `SushiConfig` connect `SushiConfig` to `app.py`, `create_app`, `test_cua_mcp_stdio_session_and_convenience_methods`, `test_cua_mcp_cross_task_reap_uses_same_owner_task_and_evicts_broken`, `test_ergo_capability_guard_blocks_vision_and_audio_requests`, `ChatMessage`, `.__init__`, `_make_test_app`, `router.py`, `pipeline.py`, `config.py`, `body/__init__.py`, `_make_config`, `CrossModelCritic`, `verify_phase2.py`, `WatchdogSupervisor`, `BrowserHarness`, `SafetyError`, `CuaMcpBridge`, `test_cua_mcp.py`, `SushiConfig`, `test_voice_wake_edge_cases_handy_win32_sendinput_and_ort`, `test_verification_pipeline.py`, `json`, `SafetyTier`, `McpSessionProtocol`, `test_wispr_hotkey_releases_modifiers_and_routes_fast_path`, `test_real_mic_dsp_thresholds_sample_rate_resample_wake_worker_and_mic_test`, `main`, `wispr_bridge.py`, `bridge/__init__.py`, `pytest`, `_bench`, `test_watchdog_run_kills_orphan_on_cancel_passes_env_file_and_stays_under_25mb`, `.close`, `test_voice_wake_worker_dispatches_wispr_and_groq_vad_paths`, `antigravity.py`, `test_watchdog_bounded_backoff_and_crash_loop_circuit_breaker`, `CdpWebSocketProtocol`, `SafetyGate`, `load_config`, `httpx`, `ConfigError`, `DictationResult`, `RouterExhaustedError`?**
  _High betweenness centrality (0.110) - this node is a cross-community bridge._
- **Are the 43 inferred relationships involving `MemoryStore` (e.g. with `Local FastAPI Hybrid Additions (`src/sushi/relay/`)` and `SQLite Audit Table, WebSocket Event & `.env.example` Additions`) actually correct?**
  _`MemoryStore` has 43 INFERRED edges - model-reasoned connections that need verification._
- **What connects `sushi` to the rest of the system?**
  _1 weakly-connected nodes found - possible documentation gaps or missing edges._
- **Should `app.py` be split into smaller, more focused modules?**
  _Cohesion score 0.1323529411764706 - nodes in this community are weakly interconnected._
- **Why does `MemoryStore` connect `MemoryStore` to `app.py`, `create_app`, `Project Sushi (`sushi`) — System Architecture & Design`, `test_antigravity_bridge_single_flight_safety_gate_and_verification_pipeline`, `WakeDrainWorker`, `RelayClient`, `Windows Interactive Session 1 Body & Voice Rules`, `safety.py`, `_make_test_app`, `_format_iso`, `router.py`, `SushiConfig`, `pipeline.py`, `classify_delegation_tier`, `_make_config`, `ExecutionRequest`, `test_cua_mcp.py`, `middleware.py`, `memory.py`, `SushiConfig`, `test_verification_pipeline.py`, `json`, `test_antigravity_bridge_effective_tier_and_safe_generator_model_name`, `test_wispr_hotkey_releases_modifiers_and_routes_fast_path`, `test_memory.py`, `pytest`, `test_wake_drain.py`, `_bench`, `.close`, `test_antigravity_bridge_single_flight_safety_gate_and_verification_pipeline`, `test_bridge_lock_timeout_race_aclose_order_and_backend_headroom_serialization`, `.list_verification_runs`, `SafetyGate`, `test_agy_stream_oom_cap_large_ndjson_line_and_lifespan_cleanup`, `.build_prompt_context`, `8. Phase 1B Cloudflare Hybrid Relay Contracts (`SUSHI_MODE=hybrid`)`, `test_agy_cli_backend_detects_headless_soft_denial_on_exit_zero`, `._apply_item_locally`, `Wave 3 — Phase 1A/1B & Phase 2 Retrofit (`[x]` Complete)`?**
  _High betweenness centrality (0.107) - this node is a cross-community bridge._
- **Are the 68 inferred relationships involving `SushiConfig` (e.g. with `_run()` and `_run_voice()`) actually correct?**
  _`SushiConfig` has 68 INFERRED edges - model-reasoned connections that need verification._
- **Should `create_app` be split into smaller, more focused modules?**
  _Cohesion score 0.14619883040935672 - nodes in this community are weakly interconnected._