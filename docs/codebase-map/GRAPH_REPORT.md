# Graph Report - Sushi V2  (2026-12-02)

## Corpus Check
- 109 files · ~94,067 words
- Verdict: corpus is large enough that graph structure adds value.
- Unclassified: 10 file(s) not represented in the graph (top: (none) 6, .example 1, .template 1)

## Summary
- 2068 nodes · 4840 edges · 108 communities (77 shown, 31 thin omitted)
- Extraction: 83% EXTRACTED · 17% INFERRED · 0% AMBIGUOUS · INFERRED: 829 edges (avg confidence: 0.9)
- Token cost: 0 input · 0 output

## Graph Freshness
- Built from commit: `6c6036df`
- Run `git rev-parse HEAD` and compare to check if the graph is stale.
- Run `graphify update .` after code changes (no API cost).

## Community Hubs (Navigation)
- cua_mcp.py
- create_app
- Project Sushi (`sushi`) — System Architecture & Design
- time
- clap_vad.py
- json
- config.py
- index.ts
- ChatMessage
- 002-wispr-hotkey-and-voice-fallback.md
- 003-forever-free-portable-architecture.md
- verification/__init__.py
- sushi
- BrowserHarness
- Project Sushi (`Sushi`) — Session Summary & Execution Roadmap
- Deep Research & Blueprint Index
- app.js
- _make_test_app
- router.py
- .complete
- LLMRouter
- validate_model_allowed
- manifest.json
- TimerManager
- pipeline.py
- Sushi — Core Persona (`SOUL.md`)
- sw.js
- sushi/__init__.py
- get_master_volume
- MockD1PreparedStatement
- os_primitives.py
- classify_delegation_tier
- start_tunnel.py
- Typed Interfaces & Error Codes
- package.json
- test_validate_workspace_paths_rejects_symlink_escape
- compilerOptions
- CrossModelCritic
- MemoryStore
- app.py
- OriginAuthMiddleware
- verify_phase2.py
- config.py
- ExecutionResult
- SafetyTier
- clap_vad.py
- design.md
- ExecutionRequest
- UiaAction
- test_cua_mcp.py
- Phase 1B Deployment Guide — Forever-Free 24/7 Cloudflare Hybrid Relay (`SUSHI_MODE=hybrid`)
- FastPathRouter
- test_stream_failover_before_first_token_and_midstream_abort
- test_os_primitives_volume_lock_windows_and_clipboard_mocked
- ApprovalRecord
- SushiConfig
- DoubleClapDetector
- AudioDeviceUnavailableError
- test_voice_wake_edge_cases_handy_win32_sendinput_and_ort
- fast_path.py
- test_verification_pipeline.py
- VoiceWakeWorker
- json
- test_agy_stream_oom_cap_large_ndjson_line_and_lifespan_cleanup
- DelegationRequest
- McpSessionProtocol
- wispr_bridge.py
- test_real_mic_dsp_thresholds_sample_rate_resample_wake_worker_and_mic_test
- test_win64_sendinput_struct_size_handy_config_vad_float32_and_mic_reconnect
- Core Principles
- resolve_safe_executable
- test_os_primitives_run_shell_command_mocked_and_errors
- test_phase2_verification.py
- Project Sushi (`sushi`) — Master Agent Rules
- BannedModelError
- VerificationStatus
- CuaMcpBridge
- test_memory.py
- bridge/__init__.py
- pytest
- test_wake_drain.py
- Project Sushi (`sushi`) — Phased Functional Specification
- _bench
- capture_evidence
- IPRateLimiter
- load_config
- verify_phase1a.py
- test_double_clap_dsp_positive_negative_and_cooldown
- test_voice_wake_worker_dispatches_wispr_and_groq_vad_paths
- .execute
- memory.py
- RouterExhaustedError
- WatchdogSupervisor
- CdpWebSocketProtocol
- Project Sushi (`sushi`) — Lessons Learned & Pitfall Guardrails
- Project Sushi (`sushi`) — Implementation Progress
- SushiConfig
- test_fast_path_bypasses_verification_and_p99_stays_under_50ms
- pathlib
- DelegationMode
- test_cua_mcp_stdio_session_and_convenience_methods
- 8. Phase 1B Cloudflare Hybrid Relay Contracts (`SUSHI_MODE=hybrid`)
- _handler
- test_null_json_fields_do_not_crash_router

## God Nodes (most connected - your core abstractions)
1. `SushiConfig` - 79 edges
2. `MemoryStore` - 78 edges
3. `SafetyGate` - 74 edges
4. `create_app()` - 70 edges
5. `LLMRouter` - 62 edges
6. `SafetyTier` - 51 edges
7. `BrowserHarness` - 38 edges
8. `FastPathRouter` - 36 edges
9. `load_config()` - 32 edges
10. `CuaMcpBridge` - 29 edges

## Surprising Connections (you probably didn't know these)
- `7. Phase 1B Gate 5–6 (Live Cloudflare Worker, Tailscale Funnel & Sleep/Wake Findings)` --references--> `WakeDrainWorker`  [INFERRED]
  lessons.md → src/sushi/relay/wake_drain.py
- `SQLite Audit Table, WebSocket Event & `.env.example` Additions` --references--> `MemoryStore`  [INFERRED]
  design.md → src/sushi/core/memory.py
- `5. Verification Checklist` --references--> `WakeDrainWorker`  [INFERRED]
  docs/deploy_phase1b_relay.md → src/sushi/relay/wake_drain.py
- `Urgent Alerts (`src/sushi/channels/urgent_alerts.py`)` --references--> `AlertDeliveryError`  [INFERRED]
  design.md → src/sushi/channels/urgent_alerts.py
- `4. Verified Late-2026 Free LLM Fallback Router (`src/sushi/core/router.py`)` --references--> `RouterExhaustedError`  [INFERRED]
  design.md → src/sushi/core/router.py

## Import Cycles
- None detected.

## Communities (108 total, 31 thin omitted)

### Community 0 - "cua_mcp.py"
Cohesion: 0.15
Nodes (4): _ActiveBridge, _default_session_factory(), McpSessionProtocol, reap_idle()

### Community 1 - "create_app"
Cohesion: 0.09
Nodes (23): 11. Phase 2 Gate 6 (Live Windows Session 1 Smoke Hotfixes), _approval_to_event(), create_app(), auth_me(), _broadcast(), _broadcast_approval_resolved(), chat_sse(), event_stream() (+15 more)

### Community 2 - "Project Sushi (`sushi`) — System Architecture & Design"
Cohesion: 0.11
Nodes (19): 10. Phase 3 Verification Pipeline & Antigravity Bridge Contracts, 1. Portable Deployment Modes (`SUSHI_MODE`), 2. 4-Tier Execution Pyramid (Windows Interactive Session 1), 3. Hands-Free Wake & Voice Input, 4-Stage Pipeline & Antigravity Bridge Sequence, 4-Stage Verification Pipeline, 4. Verified Late-2026 Free LLM Fallback Router (`src/sushi/core/router.py`), 5. 3-Tier SQLite WAL+FTS5 + Markdown Memory (`src/sushi/core/memory.py`) (+11 more)

### Community 3 - "time"
Cohesion: 0.16
Nodes (13): _assert_rss_within_budget(), _check_hybrid_e2e_wake_drain_and_rss(), do_GET(), do_POST(), _send_json(), _check_local_mode_server(), main(), _measure_process_tree_rss_mb() (+5 more)

### Community 4 - "clap_vad.py"
Cohesion: 0.17
Nodes (5): _check_voice_wake_pipeline(), pcm_to_wav_bytes(), _resample_mono_int16(), _to_float32(), _to_int16()

### Community 5 - "json"
Cohesion: 0.07
Nodes (9): Phase 1B — Cloudflare Worker 24/7 Hybrid Relay (`SUSHI_MODE=hybrid`) (`[x]` Complete), 5. Phase 1B Gate 3 (Hybrid Relay Engineering Review Guardrails), RelayClient, RelayClientError, RelayQueueItem, OriginAuthMiddleware, WakeDrainWorker, test_relay_client_signs_queue_and_ack_requests() (+1 more)

### Community 6 - "config.py"
Cohesion: 0.09
Nodes (11): Phase 1A — All-Local Core + Installable Sushi PWA (`[x]` Complete), Acceptance Gate, Functional Requirements, Phase 1A — All-Local Core + Installable Sushi PWA (`COMPLETE`), AlertDeliveryError, AlertSkipped, send_urgent_alert(), test_configured_ntfy_sends_priority_5_and_optional_click_url() (+3 more)

### Community 7 - "index.ts"
Cohesion: 0.06
Nodes (80): buildLogoutCookie(), buildSessionCookie(), checkEdgeRateLimit(), constantTimeEqual(), encoder, extractClientIp(), getCookie(), importSessionHmacKey() (+72 more)

### Community 8 - "ChatMessage"
Cohesion: 0.13
Nodes (9): _make_config(), test_429_triggers_immediate_failover_and_60s_cooldown(), test_5xx_performs_one_jittered_retry_before_failover(), fake_sleep(), test_critic_profile_excludes_gemini_family(), test_exhausted_providers_raises_structured_error(), test_fast_profile_happy_path_uses_gemini_38_flash(), handler() (+1 more)

### Community 13 - "verification/__init__.py"
Cohesion: 0.11
Nodes (10): CrossModelCritic, _parse_critic_verdict(), _fail_closed(), _strip_optional_json_fence(), render_sandboxed_evidence(), sanitize_untrusted_text(), CriticUnavailableError, CriticVerdict (+2 more)

### Community 16 - "BrowserHarness"
Cohesion: 0.13
Nodes (6): 8. Phase 2 Gate 3 (Windows Body & Voice Engineering Review Guardrails), BrowserCdpUnreachableError, BrowserHarness, _exec(), reap_idle(), WatchdogCapExceededError

### Community 17 - "Project Sushi (`Sushi`) — Session Summary & Execution Roadmap"
Cohesion: 0.20
Nodes (9): 1. Core Architectural Decisions, 2. Completed vs. Current State, 3. `.env` Setup Checklist (`D:\Sushi V2\.env`), 4. Next Steps Execution Sequence, 5. Standard Cross-Chat Handoff Snippets, Project Sushi (`Sushi`) — Session Summary & Execution Roadmap, Step 1: Build Phase 1A in a Fresh Antigravity Chat, Step 2: Launch & Install Sushi on Your Phone (+1 more)

### Community 19 - "app.js"
Cohesion: 0.09
Nodes (27): appendMessage(), approvalsTray, appView, audioChunks, chatFeed, checkRelayHealth(), composerForm, connectWebSocket() (+19 more)

### Community 20 - "_make_test_app"
Cohesion: 0.12
Nodes (10): _make_test_app(), test_cookie_authenticated_ws_and_http_approvals(), test_health_and_pwa_static_shell(), test_login_cookie_attributes_and_ip_lockout(), test_pwa_png_icons_safe_area_and_mobile_js_guards(), test_voice_rejects_unauthenticated_before_reading_multipart(), test_voice_upload_requires_auth_enforces_10mb_and_forwards_to_groq(), test_websocket_query_secret_rejected_and_streaming_plus_red_cards_work() (+2 more)

### Community 21 - "router.py"
Cohesion: 0.22
Nodes (7): _build_gemini_body(), _Candidate, _CandidateAttemptError, ChatMessage, _extract_gemini_text(), _extract_openai_text(), _extract_sse_delta()

### Community 22 - ".complete"
Cohesion: 0.13
Nodes (7): _run_live_smoke(), _profile_timeout(), ProviderFailure, RouterResponse, TaskProfile, test_no_keys_configured_raises_structured_error(), test_reasoning_profile_uses_gemini_25_pro_first()

### Community 23 - "LLMRouter"
Cohesion: 0.14
Nodes (4): LLMRouter, _openai_endpoint(), RouterError, StreamChunk

### Community 24 - "validate_model_allowed"
Cohesion: 0.22
Nodes (11): Typed Data Models & Error Contracts, Project Sushi (`sushi`) — Canonical Glossary, _has_non_empty_evidence(), _matches_expected_type(), _matches_json_type(), run_deterministic_checks(), _validate_schema(), DeterministicCheckResult (+3 more)

### Community 25 - "manifest.json"
Cohesion: 0.20
Nodes (9): background_color, description, display, icons, name, scope, short_name, start_url (+1 more)

### Community 27 - "pipeline.py"
Cohesion: 0.13
Nodes (10): evidence_digest(), VerificationResult, AttemptFeedback, AttemptOutcome, _emit_async(), _invoke_action(), VerificationPipeline, verify_and_repair() (+2 more)

### Community 30 - "sushi/__init__.py"
Cohesion: 0.13
Nodes (6): main(), run_watchdog_cli(), _build_parser(), main(), _run_server(), test_package_imports()

### Community 31 - "get_master_volume"
Cohesion: 0.25
Nodes (6): _check_live_session1_hardware(), _default_pycaw_endpoint(), get_master_volume(), _run_with_endpoint(), set_master_volume(), set_mute()

### Community 32 - "MockD1PreparedStatement"
Cohesion: 0.17
Nodes (3): 6. Phase 1B Gate 4 (Cloudflare Worker & Hybrid Relay Implementation Notes), MockD1Database, MockD1PreparedStatement

### Community 33 - "os_primitives.py"
Cohesion: 0.14
Nodes (13): Phase 2 — Local Windows Body, Wake/Wispr & 4-Tier GUI Pyramid (`[x]` Complete), create_workspace_item(), _default_activate_hwnd(), _default_enum_windows(), _default_read_clipboard(), _default_write_clipboard(), delete_workspace_item(), get_system_environment_tag() (+5 more)

### Community 34 - "classify_delegation_tier"
Cohesion: 0.08
Nodes (20): is_protected_relative_path(), _check_segment_hygiene(), classify_delegation_tier(), _default_git_runner(), GitState, _has_meaningful_parts(), inspect_git_state(), is_protected_path() (+12 more)

### Community 35 - "start_tunnel.py"
Cohesion: 0.06
Nodes (19): extract_tailscale_https_url(), extract_trycloudflare_url(), _load_env_hint(), main(), _print_banner(), _probe_tailscale(), render_qr_ascii(), select_provider() (+11 more)

### Community 36 - "Typed Interfaces & Error Codes"
Cohesion: 0.15
Nodes (8): 9. Phase 2 Local Windows Body, Safety Gate, Watchdog & Voice Contracts, Module Boundaries (`src/sushi/body/` & `src/sushi/voice/`), Phase 2 Environment Variables (`.env.example`), Typed Interfaces & Error Codes, Watchdog State Machine (`src/sushi/body/watchdog.py`), ApprovalDeniedError, ApprovalRequiredError, SafetyError

### Community 37 - "package.json"
Cohesion: 0.12
Nodes (18): @cloudflare/workers-types, typescript, vitest, wrangler, devDependencies, @cloudflare/workers-types@^5.20261127.1, typescript@^5.8.2, vitest@^3.1.1 (+10 more)

### Community 39 - "compilerOptions"
Cohesion: 0.13
Nodes (14): compilerOptions, exactOptionalPropertyTypes, lib, module, moduleResolution, noEmit, noFallthroughCasesInSwitch, noImplicitReturns (+6 more)

### Community 40 - "CrossModelCritic"
Cohesion: 0.13
Nodes (9): _make_config(), test_critic_blocks_banned_models_and_identical_generator_self_grading(), test_critic_excludes_generator_provider_and_fails_over_to_other_provider(), test_critic_fences_goal_and_rejects_contradictory_or_low_confidence_pass(), test_critic_invokes_non_gemini_profile_and_parses_pass_verdict(), handler(), test_critic_malformed_non_json_fails_closed(), test_critic_rejects_fabricated_success_and_neutralizes_prompt_injection() (+1 more)

### Community 41 - "MemoryStore"
Cohesion: 0.11
Nodes (4): _check_memory_fts_roundtrip(), MemoryStore, _sanitize_fts_query(), StoredMessage

### Community 42 - "app.py"
Cohesion: 0.07
Nodes (13): ApprovalDecisionPayload, ChatPayload, auth_login(), LoginPayload, _read_json_payload(), _derive_signing_key(), extract_client_ip(), is_allowed_ws_origin() (+5 more)

### Community 44 - "verify_phase2.py"
Cohesion: 0.14
Nodes (18): _check_fast_path_benchmark(), _check_integrated_live_rss_mb(), _check_no_torch_installed(), _check_session1_installer_dry_run(), _check_watchdog_caps_and_circuit(), main(), _pick_free_port(), _run_cmd() (+10 more)

### Community 45 - "config.py"
Cohesion: 0.14
Nodes (6): 14. Phase 3 Gate 5 (ACR Hardening & Verification Lessons), _default_http_client_factory(), _default_ws_factory(), _default_spawn(), kill_proc_tree(), process_tree_rss_mb()

### Community 46 - "ExecutionResult"
Cohesion: 0.14
Nodes (4): _exec(), _exec(), _exec(), ExecutionResult

### Community 47 - "SafetyTier"
Cohesion: 0.12
Nodes (8): _all_arg_strings(), _arg_text(), _matches_red_pattern(), _normalize_hotkey(), _normalize_tokens(), _normalize_win_segment(), SafetyTier, test_deterministic_checks_supports_union_types_array_items_and_numeric_bounds()

### Community 48 - "clap_vad.py"
Cohesion: 0.18
Nodes (5): AudioDeviceUnavailableError, BlockTelemetry, iter_microphone_blocks(), run_mic_diagnostic(), select_input_stream_params()

### Community 49 - "design.md"
Cohesion: 0.13
Nodes (9): ADR 001: Official Meta WhatsApp Business Cloud API (`hermes whatsapp-cloud`), ADR 004: Installable Sushi PWA Mobile App (Superseding ADR 001 for Phase 1A), ADR 005: Forever-Free Cloudflare Hybrid Relay (`SUSHI_MODE=hybrid`), ADR 006: Local Windows Session 1 Body, Execution Broker, Watchdog & Voice Wake, Consequences, Decision, Architecture & Dependency DAG (Zero Cycles), Phase 3 Implementation Plan — Generalized 4-Stage Cross-Model Verification Loop & Antigravity Bridge (+1 more)

### Community 50 - "ExecutionRequest"
Cohesion: 0.10
Nodes (10): ExecutionRequest, _make_memory(), test_config_loads_phase2_aliases_and_rejects_excess_watchdog_hard_mb(), test_memory_expire_approval_and_audit_and_listener(), test_os_primitives_allowlist_and_workspace_jail(), test_safety_gate_blocks_snake_camel_urls_lolbins_and_paths(), test_safety_gate_classification_matrix(), test_safety_gate_close_and_emit_failure_and_memory_listener_isolation() (+2 more)

### Community 52 - "test_cua_mcp.py"
Cohesion: 0.10
Nodes (8): _FakeMcpSession, _make_memory(), test_cua_mcp_cross_task_reap_uses_same_owner_task_and_evicts_broken(), test_cua_mcp_lazy_spawn_fallback_and_idle_reap(), _session_factory(), test_cua_mcp_missing_binary_and_session0_raise_bridge_unavailable(), test_cua_mcp_safety_gate_amber_abort_and_red_fail_closed(), _session_factory()

### Community 53 - "Phase 1B Deployment Guide — Forever-Free 24/7 Cloudflare Hybrid Relay (`SUSHI_MODE=hybrid`)"
Cohesion: 0.29
Nodes (6): 1. Prerequisites, 2. Provision Cloudflare D1 & Worker (`relay/`), 3. Set Worker Secrets (NEVER in `wrangler.toml`), 4. Configure Local Laptop (`.env`) & Tailscale Funnel, 5. Verification Checklist, Phase 1B Deployment Guide — Forever-Free 24/7 Cloudflare Hybrid Relay (`SUSHI_MODE=hybrid`)

### Community 54 - "FastPathRouter"
Cohesion: 0.14
Nodes (9): FastPathRouter, OSHandlers, _make_memory(), test_fast_path_1000_query_p99_under_50ms(), test_fast_path_green_intents_and_timers(), test_fast_path_red_delete_and_shell_routes_through_safety_gate(), test_fast_path_timer_bounds_and_cancel_all(), test_fast_path_yellow_intents_and_compound_fallthrough() (+1 more)

### Community 56 - "test_os_primitives_volume_lock_windows_and_clipboard_mocked"
Cohesion: 0.12
Nodes (7): Complete Execution Safety Tier Matrix, focus_window_by_title(), list_windows(), lock_workstation(), read_clipboard(), write_clipboard(), test_os_primitives_volume_lock_windows_and_clipboard_mocked()

### Community 58 - "SushiConfig"
Cohesion: 0.12
Nodes (8): _FakeCdpWebSocket, _make_memory(), _mock_cdp_transport(), test_browser_harness_attach_only_cdp_operations(), test_browser_harness_bounded_headless_headroom_and_cleanup(), test_browser_harness_dead_ws_recovery_timeout_and_loopback_validation(), test_browser_harness_dom_text_version_fallback_and_reap(), test_browser_harness_unreachable_cdp_fails_fast_without_spawning()

### Community 60 - "AudioDeviceUnavailableError"
Cohesion: 0.18
Nodes (3): _create_ort_session(), OrtSessionProtocol, SileroVadGate

### Community 62 - "fast_path.py"
Cohesion: 0.10
Nodes (8): Double-Clap DSP, Silero VAD & Voice Handoff (`src/sushi/voice/`), _default_battery(), FastPathError, FastPathResult, _compute(), _format_number(), normalize_fast_path_text(), try_fast_path()

### Community 63 - "test_verification_pipeline.py"
Cohesion: 0.11
Nodes (11): _run(), fake_alert(), AlertSent, test_pipeline_bounded_repair_succeeds_on_attempt_2(), critic_handler(), fake_alert(), on_fail(), test_pipeline_circuit_breaker_trips_attempt_3_and_selective_ntfy() (+3 more)

### Community 64 - "VoiceWakeWorker"
Cohesion: 0.14
Nodes (7): Key Phase 2 Deliverables, Next Session Boot Checklist, Project Sushi (`sushi`) — Phase 2 → Phase 3–4 Session Handoff, Verified Phase 2 Baseline, VoiceWakeWorker, _dispatch(), _spawn()

### Community 65 - "json"
Cohesion: 0.13
Nodes (9): sign_origin_headers(), _make_hybrid_test_app(), test_hybrid_health_requires_origin_auth_and_reports_laptop_online(), test_hybrid_mode_requires_relay_secret_and_https_or_loopback_url(), test_hybrid_origin_middleware_blocks_missing_invalid_and_stale_signatures(), test_hybrid_signed_http_sse_chat_voice_and_ws_proxy_succeed(), test_local_mode_disables_docs_and_checks_auth_before_json_parse(), test_local_mode_does_not_require_origin_headers() (+1 more)

### Community 66 - "test_agy_stream_oom_cap_large_ndjson_line_and_lifespan_cleanup"
Cohesion: 0.05
Nodes (23): BackendExecutionResult, _FakeProcess, _make_config(), test_agy_cli_backend_executes_stream_json_with_shell_false_and_no_bypass(), fake_exec(), test_agy_cli_backend_missing_binary_and_antigravity_cli_path_override(), test_agy_cli_backend_rss_headroom_preflight_blocks_spawn(), fake_exec() (+15 more)

### Community 67 - "DelegationRequest"
Cohesion: 0.11
Nodes (13): Phase 3 — Generalized 4-Stage Verification Loop & Antigravity Bridge (`[x]` Complete), AntigravityBackend, AntigravityBridge, _guarded_exec(), _verify_attempt(), BridgeBusyError, DelegationRequest, DelegationResult (+5 more)

### Community 69 - "wispr_bridge.py"
Cohesion: 0.06
Nodes (17): CapturePillProtocol, _default_http_client_factory(), _default_is_wispr_running(), _default_pill_factory(), _default_win32_key_event(), DictationResult, _EphemeralTkCapturePill, _HARDWAREINPUT (+9 more)

### Community 72 - "Core Principles"
Cohesion: 0.15
Nodes (12): Core Principles, Development Workflow & Quality Gates, Governance, I. Forever-Free, Open-Source Portability (NON-NEGOTIABLE), II. Low-RAM Discipline (`<= 384 MB` Target / `500 MB` Hard Cap), III. Windows Interactive Session 1 Execution, IV. Tiered Permission Gates & Locked Security Defaults, Project Sushi Constitution (+4 more)

### Community 73 - "resolve_safe_executable"
Cohesion: 0.25
Nodes (3): launch_allowlisted_app(), resolve_safe_executable(), test_os_primitives_blocks_cwd_binary_hijack_and_com_release_order()

### Community 76 - "Project Sushi (`sushi`) — Master Agent Rules"
Cohesion: 0.25
Nodes (7): 1. Environment, Paths & Cross-Machine Rules, 2. Graphify-First Codebase Navigation Rule, 3. Permanent Architectural Laws (Summary), 4. Mandatory Start-of-Chat & End-of-Chat Handoff Protocol, End of Every Chat, Project Sushi (`sushi`) — Master Agent Rules, Start of Every Chat

### Community 77 - "BannedModelError"
Cohesion: 0.25
Nodes (3): BannedModelError, test_router_init_validates_banned_config_models(), test_runtime_override_rejects_banned_models()

### Community 80 - "test_memory.py"
Cohesion: 0.24
Nodes (6): _setup_store(), test_fts5_bm25_recall_and_12k_prompt_budget(), test_tier1_window_prunes_to_20_turns_and_6000_chars(), test_tier3_deny_and_path_traversal_and_expiry(), test_tier3_markdown_write_requires_red_approval_and_is_idempotent(), test_wal_pragmas_and_user_md_bootstrap()

### Community 81 - "bridge/__init__.py"
Cohesion: 0.12
Nodes (8): BridgeError, BridgeEvent, BridgeSafetyError, BridgeTimeoutError, BridgeUnavailableError, validate_delegation_flags(), _validate_flag_value(), test_bridge_error_codes_and_delegation_mode_flags()

### Community 82 - "pytest"
Cohesion: 0.17
Nodes (7): _setup_memory(), test_config_loads_phase3_agy_fields_and_enforces_verification_bounds(), test_deterministic_checks_fail_on_exit_empty_missing_path_schema_and_banned_model(), test_deterministic_checks_pass_when_exit_paths_schema_and_models_valid(), test_evidence_capture_truncates_hashes_and_nonce_sandboxes_injections(), test_memory_verification_runs_table_and_tier3_untouched(), test_render_sandboxed_evidence_sanitizes_file_hashes_keys_and_captured_at()

### Community 83 - "test_wake_drain.py"
Cohesion: 0.11
Nodes (5): test_pwa_sleep_banner_sse_fallback_and_sw_exclusions(), test_local_mode_never_creates_wake_drain_worker(), test_memory_relay_event_idempotency(), test_wake_drain_exponential_backoff_on_worker_errors(), test_wake_drain_strict_fifo_commit_before_ack_and_flaky_ack_idempotency()

### Community 84 - "Project Sushi (`sushi`) — Phased Functional Specification"
Cohesion: 0.15
Nodes (13): Acceptance Gate, Acceptance Gate, Acceptance Gate, Acceptance Gate, Functional Requirements, Functional Requirements, Overview, Phase 0 — Greenfield Setup & Persistent Environment (`COMPLETE`) (+5 more)

### Community 85 - "_bench"
Cohesion: 0.25
Nodes (3): _run(), _bench(), _make_temp_config()

### Community 86 - "capture_evidence"
Cohesion: 0.33
Nodes (3): capture_evidence(), compute_file_sha256(), truncate_excerpt()

### Community 88 - "load_config"
Cohesion: 0.07
Nodes (16): ConfigError, load_config(), _parse_bool(), _parse_int(), SecurityPolicyError, SushiMode, test_banned_models_rejected_at_runtime_and_startup(), test_cli_rejects_non_loopback_bind_without_explicit_flag() (+8 more)

### Community 89 - "verify_phase1a.py"
Cohesion: 0.19
Nodes (8): download_silero_vad(), main(), _check_banned_models(), _check_live_server_and_rss(), main(), _measure_process_tree_rss_mb(), _pick_port(), _run_cmd()

### Community 92 - "test_double_clap_dsp_positive_negative_and_cooldown"
Cohesion: 0.23
Nodes (6): _make_clap_impulse(), _pcm_to_wav_bytes(), _silence(), _sustained_speech(), test_double_clap_dsp_positive_negative_and_cooldown(), test_silero_vad_onnx_gating_and_in_memory_wav()

### Community 94 - ".execute"
Cohesion: 0.12
Nodes (11): AgyCliBackend, _consume_line(), _pump_stderr(), _pump_stdout(), _extract_event_summary(), _is_explicit_path(), parse_stream_json_events(), _reject_dangerous_windows_shim() (+3 more)

### Community 96 - "memory.py"
Cohesion: 0.16
Nodes (5): ApprovalError, MemoryErrorBase, _parse_iso(), _utc_now(), VerificationRunRecord

### Community 97 - "RouterExhaustedError"
Cohesion: 0.13
Nodes (13): Part A — Generalized 4-Stage Cross-Model Verification Loop (`src/sushi/verification/`), `speckit-analyze` & `gstack-plan-eng-review` Audit Findings (Baked Into Slices), Explicit Phase 4 Exclusions (Out of Scope for Phase 3), Functional Requirements, Non-Functional Requirements & Acceptance Gate, Phase 3 — Generalized 4-Stage Verification Loop & Antigravity Bridge (`IN PROGRESS — SPEC LOCKED`), validate_model_allowed(), RouterExhaustedError (+5 more)

### Community 98 - "WatchdogSupervisor"
Cohesion: 0.05
Nodes (14): _run(), WatchdogSnapshot, WatchdogState, WatchdogSupervisor, _make_config(), test_cli_watchdog_subcommand_invokes_supervisor(), test_kill_proc_tree_terminates_then_force_kills_survivors(), test_process_tree_rss_mb_aggregates_and_handles_exited() (+6 more)

### Community 100 - "Project Sushi (`sushi`) — Lessons Learned & Pitfall Guardrails"
Cohesion: 0.15
Nodes (12): 10. Phase 2 Gate 5 (ACR Security, Win64 ABI, AnyIO & Watchdog Guardrails), 12. Phase 3 Gate 4A (4-Stage Cross-Model Verification Loop), 13. Phase 3 Gate 4B (Antigravity CLI Bridge & Verification Gate), 1. `sushi-v1-archive` Architectural & Code Pitfalls (DO NOT REPEAT), 2. Retired / Banned Late-2026 LLM Endpoints (HARD REJECT), 3. Workspace & Tooling Notes, 4. Phase 1A Gate 5 (ACR Security & Mobile PWA Guardrails), 7. Phase 1B Gate 5–6 (Live Cloudflare Worker, Tailscale Funnel & Sleep/Wake Findings) (+4 more)

### Community 101 - "Project Sushi (`sushi`) — Implementation Progress"
Cohesion: 0.18
Nodes (7): Phase 0 — Greenfield Setup & Persistent Environment (`[x]` Complete), Phase 4 — Hardening, BYO Linux Split Bundle & 72h Soak Test (`[ ]` Pending), Post-Core Polish Backlog (Deferred Until After Core Agent Phases), Project Sushi (`sushi`) — Implementation Progress, Key Documents, Project Sushi (`sushi`), Quick Start

### Community 102 - "SushiConfig"
Cohesion: 0.08
Nodes (17): ADR 007: Generalized 4-Stage Cross-Model Verification Loop & Antigravity Bridge, Consequences & Hard Invariants, Considered Alternatives, Decision, Part B — Antigravity Bridge (`src/sushi/bridge/`), _bench(), _check_red_tier_fail_closed(), _run() (+9 more)

### Community 103 - "test_fast_path_bypasses_verification_and_p99_stays_under_50ms"
Cohesion: 0.27
Nodes (5): _make_config(), test_fast_path_bypasses_verification_and_p99_stays_under_50ms(), handler(), test_selective_verify_chat_broadcasts_verification_failed_over_ws(), test_verify_chat_buffers_unverified_chunks_and_tracks_attempt2_provider_drift()

### Community 104 - "pathlib"
Cohesion: 0.09
Nodes (3): test_install_session1_task_ps1_dry_run(), test_verify_phase2_offline_checks_pass(), test_verify_phase3_offline_checks_pass()

### Community 112 - "8. Phase 1B Cloudflare Hybrid Relay Contracts (`SUSHI_MODE=hybrid`)"
Cohesion: 0.29
Nodes (7): 8. Phase 1B Cloudflare Hybrid Relay Contracts (`SUSHI_MODE=hybrid`), Local FastAPI Hybrid Additions (`src/sushi/relay/`), Origin Auth Header Signing (`SUSHI_RELAY_SECRET`), PWA Offline/Sleep & Queued-Message Indicators (`src/sushi/server/static/`), `relay/` TypeScript Cloudflare Worker Structure (Free Tier Only), Worker D1 Schema (`relay/schema.sql`), Worker Endpoints & Request/Response Contracts

### Community 115 - "_handler"
Cohesion: 0.40
Nodes (3): _handler(), _headless_transport(), _version_only_transport()

## Knowledge Gaps
- **1 isolated node(s):** `sushi`
  These have ≤1 connection - possible missing edges or undocumented components. (Counts symbols only; 981 node(s) total have ≤1 connection when file, concept and rationale nodes are included.)
- **31 thin communities (<3 nodes) omitted from report** — run `graphify query` to explore isolated nodes.

## Suggested Questions
_Questions this graph is uniquely positioned to answer:_

- **Why does `Project Sushi (`sushi`) — Lessons Learned & Pitfall Guardrails` connect `Project Sushi (`sushi`) — Lessons Learned & Pitfall Guardrails` to `MockD1PreparedStatement`, `create_app`, `json`, `Project Sushi (`sushi`) — Implementation Progress`, `config.py`, `BrowserHarness`?**
  _High betweenness centrality (0.139) - this node is a cross-community bridge._
- **Are the 49 inferred relationships involving `SushiConfig` (e.g. with `_run()` and `_run_voice()`) actually correct?**
  _`SushiConfig` has 49 INFERRED edges - model-reasoned connections that need verification._
- **What connects `sushi` to the rest of the system?**
  _1 weakly-connected nodes found - possible documentation gaps or missing edges._
- **Should `create_app` be split into smaller, more focused modules?**
  _Cohesion score 0.09047619047619047 - nodes in this community are weakly interconnected._
- **Why does `6. Phase 1B Gate 4 (Cloudflare Worker & Hybrid Relay Implementation Notes)` connect `MockD1PreparedStatement` to `Project Sushi (`sushi`) — Lessons Learned & Pitfall Guardrails`?**
  _High betweenness centrality (0.133) - this node is a cross-community bridge._
- **Are the 29 inferred relationships involving `MemoryStore` (e.g. with `Local FastAPI Hybrid Additions (`src/sushi/relay/`)` and `SQLite Audit Table, WebSocket Event & `.env.example` Additions`) actually correct?**
  _`MemoryStore` has 29 INFERRED edges - model-reasoned connections that need verification._
- **Should `Project Sushi (`sushi`) — System Architecture & Design` be split into smaller, more focused modules?**
  _Cohesion score 0.10526315789473684 - nodes in this community are weakly interconnected._