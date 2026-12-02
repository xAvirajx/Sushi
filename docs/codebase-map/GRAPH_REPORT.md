# Graph Report - Sushi V2  (2026-12-02)

## Corpus Check
- 123 files · ~104,149 words
- Verdict: corpus is large enough that graph structure adds value.
- Unclassified: 10 file(s) not represented in the graph (top: (none) 6, .example 1, .template 1)

## Summary
- 2232 nodes · 5341 edges · 131 communities (93 shown, 38 thin omitted)
- Extraction: 82% EXTRACTED · 18% INFERRED · 0% AMBIGUOUS · INFERRED: 986 edges (avg confidence: 0.91)
- Token cost: 0 input · 0 output

## Graph Freshness
- Built from commit: `9147e6a3`
- Run `git rev-parse HEAD` and compare to check if the graph is stale.
- Run `graphify update .` after code changes (no API cost).

## Community Hubs (Navigation)
- app.py
- create_app
- Project Sushi (`sushi`) — System Architecture & Design
- time
- clap_vad.py
- json
- config.py
- auth.ts
- ChatMessage
- 002-wispr-hotkey-and-voice-fallback.md
- 003-forever-free-portable-architecture.md
- verification/__init__.py
- sushi
- safety_guard.py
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
- SushiConfig
- relay.test.ts
- MockD1PreparedStatement
- body/__init__.py
- classify_delegation_tier
- start_tunnel.py
- bridge/__init__.py
- package.json
- index.ts
- compilerOptions
- CrossModelCritic
- MemoryStore
- auth.py
- OriginAuthMiddleware
- verify_phase2.py
- WatchdogSupervisor
- ExecutionResult
- safety.py
- clap_vad.py
- design.md
- ExecutionRequest
- CuaMcpBridge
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
- test_antigravity_bridge_effective_tier_and_safe_generator_model_name
- SafetyTier
- McpSessionProtocol
- WisprBridge
- test_real_mic_dsp_thresholds_sample_rate_resample_wake_worker_and_mic_test
- test_win64_sendinput_struct_size_handy_config_vad_float32_and_mic_reconnect
- Core Principles
- argparse
- test_harness_hooks.py
- test_phase2_verification.py
- wispr_bridge.py
- _FakeProcess
- queue.ts
- _make_config
- test_memory.py
- bridge/__init__.py
- pytest
- test_wake_drain.py
- Project Sushi (`sushi`) — Phased Functional Specification
- _bench
- subprocess
- IPRateLimiter
- load_config
- verify_phase1a.py
- test_antigravity_bridge_single_flight_safety_gate_and_verification_pipeline
- test_double_clap_dsp_positive_negative_and_cooldown
- test_voice_wake_worker_dispatches_wispr_and_groq_vad_paths
- antigravity.py
- test_bridge_lock_timeout_race_aclose_order_and_backend_headroom_serialization
- .list_verification_runs
- validate_model_allowed
- WatchdogSupervisor
- CdpWebSocketProtocol
- Project Sushi (`sushi`) — Lessons Learned & Pitfall Guardrails
- Project Sushi (`sushi`) — Implementation Progress
- SafetyGate
- block_secrets.py
- sys
- test_agy_stream_oom_cap_large_ndjson_line_and_lifespan_cleanup
- audit_harness_budget.py
- VerificationCircuitOpenError
- _EphemeralTkCapturePill
- VoiceBackendError
- test_agy_cli_backend_timeout_and_cancellation_kill_process_tree
- test_agy_stream_bounds_summary_events_and_cancels_sibling_pump_on_overflow
- 8. Phase 1B Cloudflare Hybrid Relay Contracts (`SUSHI_MODE=hybrid`)
- test_agy_cli_backend_detects_headless_soft_denial_on_exit_zero
- OriginAuthMiddleware
- BaseModel
- proxy.ts
- test_memory_relay_event_idempotency
- CapturePillProtocol
- DictationResult
- Project Sushi (`sushi`) — Master Agent Rules
- RouterExhaustedError
- 7. Phase 1A PWA Server, WebSocket Envelope, Urgent Alerts & Tunnel Contracts
- Project Sushi (`sushi`) — Phase 2 → Phase 3–4 Session Handoff
- ApprovalError
- transcribe_groq_wav
- Headless Batch Loop
- vertical-slice-build/SKILL.md
- ADR 006: Local Windows Session 1 Body, Execution Broker, Watchdog & Voice Wake
- Harness Ablation Audit
- hooks/README.md

## God Nodes (most connected - your core abstractions)
1. `SushiConfig` - 87 edges
2. `SafetyGate` - 83 edges
3. `MemoryStore` - 83 edges
4. `create_app()` - 70 edges
5. `LLMRouter` - 64 edges
6. `SafetyTier` - 60 edges
7. `BrowserHarness` - 38 edges
8. `FastPathRouter` - 36 edges
9. `load_config()` - 33 edges
10. `VerificationPipeline` - 31 edges

## Surprising Connections (you probably didn't know these)
- `Locked Non-Negotiable Invariants` --references--> `SafetyGate`  [INFERRED]
  AGENTS.md → src/sushi/body/safety.py
- `Locked Non-Negotiable Invariants` --references--> `SafetyGate`  [INFERRED]
  CLAUDE.md → src/sushi/body/safety.py
- `7. Phase 1B Gate 5–6 (Live Cloudflare Worker, Tailscale Funnel & Sleep/Wake Findings)` --references--> `WakeDrainWorker`  [INFERRED]
  lessons.md → src/sushi/relay/wake_drain.py
- `SQLite Audit Table, WebSocket Event & `.env.example` Additions` --references--> `MemoryStore`  [INFERRED]
  design.md → src/sushi/core/memory.py
- `5. Verification Checklist` --references--> `WakeDrainWorker`  [INFERRED]
  docs/deploy_phase1b_relay.md → src/sushi/relay/wake_drain.py

## Import Cycles
- None detected.

## Communities (131 total, 38 thin omitted)

### Community 1 - "create_app"
Cohesion: 0.09
Nodes (21): 11. Phase 2 Gate 6 (Live Windows Session 1 Smoke Hotfixes), _approval_to_event(), create_app(), auth_me(), _broadcast(), _broadcast_approval_resolved(), chat_sse(), event_stream() (+13 more)

### Community 2 - "Project Sushi (`sushi`) — System Architecture & Design"
Cohesion: 0.14
Nodes (14): 10. Phase 3 Verification Pipeline & Antigravity Bridge Contracts, 1. Portable Deployment Modes (`SUSHI_MODE`), 2. 4-Tier Execution Pyramid (Windows Interactive Session 1), 3. Hands-Free Wake & Voice Input, 4-Stage Pipeline & Antigravity Bridge Sequence, 4-Stage Verification Pipeline, 4. Verified Late-2026 Free LLM Fallback Router (`src/sushi/core/router.py`), 5. 3-Tier SQLite WAL+FTS5 + Markdown Memory (`src/sushi/core/memory.py`) (+6 more)

### Community 3 - "time"
Cohesion: 0.15
Nodes (14): _assert_rss_within_budget(), _check_hybrid_e2e_wake_drain_and_rss(), do_GET(), do_POST(), _send_json(), _check_local_mode_server(), main(), _measure_process_tree_rss_mb() (+6 more)

### Community 4 - "clap_vad.py"
Cohesion: 0.17
Nodes (6): _check_voice_wake_pipeline(), pcm_to_wav_bytes(), _resample_mono_int16(), SileroVadGate, _to_float32(), _to_int16()

### Community 5 - "json"
Cohesion: 0.08
Nodes (7): Phase 1B — Cloudflare Worker 24/7 Hybrid Relay (`SUSHI_MODE=hybrid`) (`[x]` Complete), RelayClient, RelayClientError, RelayQueueItem, WakeDrainWorker, test_relay_client_signs_queue_and_ack_requests(), handler()

### Community 6 - "config.py"
Cohesion: 0.10
Nodes (10): Phase 1A — All-Local Core + Installable Sushi PWA (`[x]` Complete), Functional Requirements, Functional Requirements, process_tree_rss_mb(), AlertDeliveryError, AlertSkipped, send_urgent_alert(), test_configured_ntfy_sends_priority_5_and_optional_click_url() (+2 more)

### Community 7 - "auth.ts"
Cohesion: 0.14
Nodes (26): buildSessionCookie(), checkEdgeRateLimit(), constantTimeEqual(), encoder, extractClientIp(), importSessionHmacKey(), isHttpsRequest(), LOCKOUT_SECONDS (+18 more)

### Community 8 - "ChatMessage"
Cohesion: 0.10
Nodes (12): ChatMessage, _make_config(), test_429_triggers_immediate_failover_and_60s_cooldown(), test_5xx_performs_one_jittered_retry_before_failover(), fake_sleep(), test_critic_profile_excludes_gemini_family(), test_exhausted_providers_raises_structured_error(), test_fast_profile_happy_path_uses_gemini_38_flash() (+4 more)

### Community 13 - "verification/__init__.py"
Cohesion: 0.16
Nodes (7): _strip_optional_json_fence(), capture_evidence(), compute_file_sha256(), compute_paths_sha256(), evidence_digest(), render_sandboxed_evidence(), sanitize_untrusted_text()

### Community 16 - "safety_guard.py"
Cohesion: 0.11
Nodes (21): Antigravity Bridge & 4-Stage Verification Rules, is_protected_relative_path(), _validate_conversation_id(), BridgeSafetyError, _check_segment_hygiene(), classify_delegation_tier(), _decode_c_escaped_git_path(), _has_meaningful_parts() (+13 more)

### Community 17 - "Project Sushi (`Sushi`) — Session Summary & Execution Roadmap"
Cohesion: 0.20
Nodes (9): 1. Core Architectural Decisions, 2. Completed vs. Current State, 3. `.env` Setup Checklist (`D:\Sushi V2\.env`), 4. Next Steps Execution Sequence, 5. Standard Cross-Chat Handoff Snippets, Project Sushi (`Sushi`) — Session Summary & Execution Roadmap, Step 1: Build Phase 1A in a Fresh Antigravity Chat, Step 2: Launch & Install Sushi on Your Phone (+1 more)

### Community 19 - "app.js"
Cohesion: 0.09
Nodes (27): appendMessage(), approvalsTray, appView, audioChunks, chatFeed, checkRelayHealth(), composerForm, connectWebSocket() (+19 more)

### Community 20 - "_make_test_app"
Cohesion: 0.09
Nodes (12): _make_test_app(), test_cookie_authenticated_ws_and_http_approvals(), test_create_app_rejects_banned_stt_model(), test_health_and_pwa_static_shell(), test_login_cookie_attributes_and_ip_lockout(), test_pwa_png_icons_safe_area_and_mobile_js_guards(), test_voice_rejects_unauthenticated_before_reading_multipart(), test_voice_upload_requires_auth_enforces_10mb_and_forwards_to_groq() (+4 more)

### Community 21 - "router.py"
Cohesion: 0.20
Nodes (7): _build_gemini_body(), _Candidate, _CandidateAttemptError, _extract_gemini_text(), _extract_openai_text(), _extract_sse_delta(), _openai_endpoint()

### Community 22 - ".complete"
Cohesion: 0.15
Nodes (5): _profile_timeout(), ProviderFailure, RouterResponse, StreamChunk, TaskProfile

### Community 23 - "LLMRouter"
Cohesion: 0.16
Nodes (4): _run_live_smoke(), LLMRouter, RouterError, test_router_init_validates_banned_config_models()

### Community 24 - "validate_model_allowed"
Cohesion: 0.22
Nodes (8): _has_non_empty_evidence(), _matches_expected_type(), _matches_json_type(), run_deterministic_checks(), _validate_schema(), DeterministicCheckResult, EvidenceBundle, _build_tail_failure_logs()

### Community 25 - "manifest.json"
Cohesion: 0.20
Nodes (9): background_color, description, display, icons, name, scope, short_name, start_url (+1 more)

### Community 27 - "pipeline.py"
Cohesion: 0.14
Nodes (9): VerificationResult, VerificationStatus, AttemptFeedback, AttemptOutcome, _emit_async(), _invoke_action(), VerificationPipeline, verify_and_repair() (+1 more)

### Community 30 - "SushiConfig"
Cohesion: 0.08
Nodes (10): _check_adversarial_verification_suite(), _default_ws_factory(), main(), run_watchdog_cli(), SushiConfig, _build_parser(), main(), _run_server() (+2 more)

### Community 31 - "relay.test.ts"
Cohesion: 0.13
Nodes (19): ORIGIN_SIGNATURE_HEADER, ORIGIN_TIMESTAMP_HEADER, worker, BANNED_MODEL_PATTERNS, BANNED_PROVIDERS, BannedModelError, extractGeminiText(), extractOpenAIText() (+11 more)

### Community 32 - "MockD1PreparedStatement"
Cohesion: 0.17
Nodes (3): 6. Phase 1B Gate 4 (Cloudflare Worker & Hybrid Relay Implementation Notes), MockD1Database, MockD1PreparedStatement

### Community 33 - "body/__init__.py"
Cohesion: 0.10
Nodes (20): create_workspace_item(), _default_activate_hwnd(), _default_enum_windows(), _default_pycaw_endpoint(), _default_read_clipboard(), _default_write_clipboard(), delete_workspace_item(), focus_window_by_title() (+12 more)

### Community 34 - "classify_delegation_tier"
Cohesion: 0.08
Nodes (13): DelegationMode, test_classify_delegation_tier_blocks_forbidden_auto_and_skip_permission_flags(), test_classify_delegation_tier_escalates_protected_paths_and_dirty_git_to_red(), test_classify_delegation_tier_plan_green_and_clean_accept_edits_yellow(), test_inspect_git_state_parses_porcelain_without_stripping_leading_space(), test_is_protected_path_catches_windows_ads_trailing_dots_and_env_variants(), test_porcelain_dotfiles_root_dot_non_git_and_safety_gate_unification(), test_resolve_agy_honors_custom_environ_path_and_protects_sushi_db_anywhere() (+5 more)

### Community 35 - "start_tunnel.py"
Cohesion: 0.06
Nodes (19): extract_tailscale_https_url(), extract_trycloudflare_url(), _load_env_hint(), main(), _print_banner(), _probe_tailscale(), render_qr_ascii(), select_provider() (+11 more)

### Community 36 - "bridge/__init__.py"
Cohesion: 0.12
Nodes (10): Addendum (Gate 5B — Late-2026 Antigravity Hardening & Security Audit), AntigravityBackend, BackendExecutionResult, create_antigravity_backend(), BridgeEvent, TokenUsage, GitState, inspect_git_state() (+2 more)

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
Cohesion: 0.10
Nodes (10): _make_config(), test_critic_blocks_banned_models_and_identical_generator_self_grading(), test_critic_excludes_generator_provider_and_fails_over_to_other_provider(), test_critic_fences_goal_and_rejects_contradictory_or_low_confidence_pass(), test_critic_invokes_non_gemini_profile_and_parses_pass_verdict(), handler(), test_critic_json_encodes_task_context_blocks_same_model_and_strips_think(), test_critic_malformed_non_json_fails_closed() (+2 more)

### Community 41 - "MemoryStore"
Cohesion: 0.10
Nodes (4): _check_memory_fts_roundtrip(), MemoryStore, _sanitize_fts_query(), StoredMessage

### Community 42 - "auth.py"
Cohesion: 0.13
Nodes (10): 5. Phase 1B Gate 3 (Hybrid Relay Engineering Review Guardrails), auth_login(), _derive_signing_key(), extract_client_ip(), is_allowed_ws_origin(), is_https_connection(), _normalize_host_port(), sign_session_token() (+2 more)

### Community 44 - "verify_phase2.py"
Cohesion: 0.18
Nodes (10): _check_fast_path_benchmark(), _check_integrated_live_rss_mb(), _check_live_session1_hardware(), _check_no_torch_installed(), _check_red_tier_fail_closed(), _check_session1_installer_dry_run(), _check_watchdog_caps_and_circuit(), main() (+2 more)

### Community 45 - "WatchdogSupervisor"
Cohesion: 0.11
Nodes (5): _run(), _default_spawn(), WatchdogSnapshot, WatchdogState, WatchdogSupervisor

### Community 46 - "ExecutionResult"
Cohesion: 0.08
Nodes (8): 8. Phase 2 Gate 3 (Windows Body & Voice Engineering Review Guardrails), BrowserCdpUnreachableError, BrowserHarness, _exec(), _exec(), _exec(), _exec(), reap_idle()

### Community 47 - "safety.py"
Cohesion: 0.07
Nodes (15): Typed Interfaces & Error Codes, Functional Requirements, _all_arg_strings(), ApprovalDeniedError, ApprovalRequiredError, ApprovalTimeoutError, _arg_text(), ExecutionRequest (+7 more)

### Community 48 - "clap_vad.py"
Cohesion: 0.18
Nodes (5): AudioDeviceUnavailableError, BlockTelemetry, iter_microphone_blocks(), run_mic_diagnostic(), select_input_stream_params()

### Community 49 - "design.md"
Cohesion: 0.24
Nodes (3): ADR 001: Official Meta WhatsApp Business Cloud API (`hermes whatsapp-cloud`), ADR 004: Installable Sushi PWA Mobile App (Superseding ADR 001 for Phase 1A), ADR 005: Forever-Free Cloudflare Hybrid Relay (`SUSHI_MODE=hybrid`)

### Community 50 - "ExecutionRequest"
Cohesion: 0.06
Nodes (13): _make_memory(), test_config_loads_phase2_aliases_and_rejects_excess_watchdog_hard_mb(), test_default_pycaw_endpoint_handles_mta_changed_mode(), test_memory_expire_approval_and_audit_and_listener(), test_os_primitives_allowlist_and_workspace_jail(), test_os_primitives_blocks_cwd_binary_hijack_and_com_release_order(), test_os_primitives_delete_workspace_item_jailed_and_rejects_escape(), test_os_primitives_run_shell_command_mocked_and_errors() (+5 more)

### Community 51 - "CuaMcpBridge"
Cohesion: 0.11
Nodes (6): _ActiveBridge, BridgeUnavailableError, CuaMcpBridge, reap_idle(), UiaAction, ExecutionResult

### Community 52 - "test_cua_mcp.py"
Cohesion: 0.08
Nodes (8): _FakeMcpSession, _make_memory(), test_cua_mcp_cross_task_reap_uses_same_owner_task_and_evicts_broken(), test_cua_mcp_lazy_spawn_fallback_and_idle_reap(), _session_factory(), test_cua_mcp_missing_binary_and_session0_raise_bridge_unavailable(), _session_factory(), test_cua_mcp_stdio_session_and_convenience_methods()

### Community 53 - "Phase 1B Deployment Guide — Forever-Free 24/7 Cloudflare Hybrid Relay (`SUSHI_MODE=hybrid`)"
Cohesion: 0.29
Nodes (6): 1. Prerequisites, 2. Provision Cloudflare D1 & Worker (`relay/`), 3. Set Worker Secrets (NEVER in `wrangler.toml`), 4. Configure Local Laptop (`.env`) & Tailscale Funnel, 5. Verification Checklist, Phase 1B Deployment Guide — Forever-Free 24/7 Cloudflare Hybrid Relay (`SUSHI_MODE=hybrid`)

### Community 54 - "FastPathRouter"
Cohesion: 0.15
Nodes (7): _make_memory(), test_fast_path_1000_query_p99_under_50ms(), test_fast_path_green_intents_and_timers(), test_fast_path_red_delete_and_shell_routes_through_safety_gate(), test_fast_path_timer_bounds_and_cancel_all(), test_fast_path_yellow_intents_and_compound_fallthrough(), test_stream_chat_turn_uses_fast_path_before_llm()

### Community 56 - "test_os_primitives_volume_lock_windows_and_clipboard_mocked"
Cohesion: 0.12
Nodes (9): 9. Phase 2 Local Windows Body, Safety Gate, Watchdog & Voice Contracts, Complete Execution Safety Tier Matrix, Module Boundaries (`src/sushi/body/` & `src/sushi/voice/`), Phase 2 Environment Variables (`.env.example`), Watchdog State Machine (`src/sushi/body/watchdog.py`), list_windows(), read_clipboard(), write_clipboard() (+1 more)

### Community 57 - "ApprovalRecord"
Cohesion: 0.15
Nodes (3): ApprovalRecord, _format_iso(), _parse_iso()

### Community 58 - "SushiConfig"
Cohesion: 0.09
Nodes (12): _FakeCdpWebSocket, _make_memory(), _mock_cdp_transport(), _handler(), test_browser_harness_attach_only_cdp_operations(), test_browser_harness_bounded_headless_headroom_and_cleanup(), _headless_transport(), test_browser_harness_dead_ws_recovery_timeout_and_loopback_validation() (+4 more)

### Community 62 - "fast_path.py"
Cohesion: 0.10
Nodes (7): Double-Clap DSP, Silero VAD & Voice Handoff (`src/sushi/voice/`), FastPathError, FastPathResult, _compute(), _format_number(), normalize_fast_path_text(), try_fast_path()

### Community 63 - "test_verification_pipeline.py"
Cohesion: 0.07
Nodes (19): _run(), fake_alert(), AlertSent, _make_config(), handler(), test_pipeline_bounded_repair_succeeds_on_attempt_2(), critic_handler(), fake_alert() (+11 more)

### Community 64 - "VoiceWakeWorker"
Cohesion: 0.21
Nodes (3): VoiceWakeWorker, _dispatch(), _spawn()

### Community 65 - "json"
Cohesion: 0.13
Nodes (8): _make_hybrid_test_app(), test_hybrid_health_requires_origin_auth_and_reports_laptop_online(), test_hybrid_mode_requires_relay_secret_and_https_or_loopback_url(), test_hybrid_origin_middleware_blocks_missing_invalid_and_stale_signatures(), test_hybrid_signed_http_sse_chat_voice_and_ws_proxy_succeed(), test_local_mode_disables_docs_and_checks_auth_before_json_parse(), test_local_mode_does_not_require_origin_headers(), test_local_mode_loads_with_empty_hybrid_fields()

### Community 66 - "test_antigravity_bridge_effective_tier_and_safe_generator_model_name"
Cohesion: 0.18
Nodes (5): test_antigravity_bridge_bounded_repair_and_explicit_path_errors(), execute(), test_antigravity_bridge_effective_tier_and_safe_generator_model_name(), execute(), critic_handler()

### Community 67 - "SafetyTier"
Cohesion: 0.15
Nodes (8): Phase 3 — Generalized 4-Stage Verification Loop & Antigravity Bridge (`[x]` Complete), SafetyTier, AntigravityBridge, _guarded_exec(), _verify_attempt(), DelegationRequest, DelegationResult, capture_git_diff_stat()

### Community 68 - "McpSessionProtocol"
Cohesion: 0.15
Nodes (3): _default_session_factory(), McpSessionProtocol, _StdioMcpSession

### Community 72 - "Core Principles"
Cohesion: 0.15
Nodes (12): Core Principles, Development Workflow & Quality Gates, Governance, I. Forever-Free, Open-Source Portability (NON-NEGOTIABLE), II. Low-RAM Discipline (`<= 384 MB` Target / `500 MB` Hard Cap), III. Windows Interactive Session 1 Execution, IV. Tiered Permission Gates & Locked Security Defaults, Project Sushi Constitution (+4 more)

### Community 73 - "argparse"
Cohesion: 0.17
Nodes (5): download_silero_vad(), main(), main(), _parse_command(), _run_step()

### Community 74 - "test_harness_hooks.py"
Cohesion: 0.23
Nodes (10): _run_hook(), test_audit_harness_budget_passes_and_validates_skills(), test_block_secrets_allows_safe_targets(), test_block_secrets_blocks_sensitive_targets(), test_block_secrets_handles_malformed_or_empty_stdin_fail_closed(), test_fast_lint_passes_clean_py_and_ignores_non_py(), test_fast_lint_propagates_ruff_failure_for_bad_py(), test_hooks_json_wiring_and_no_shell_true() (+2 more)

### Community 76 - "wispr_bridge.py"
Cohesion: 0.19
Nodes (10): Windows Interactive Session 1 Body & Voice Rules, 10. Phase 2 Gate 5 (ACR Security, Win64 ABI, AnyIO & Watchdog Guardrails), __getattr__(), _default_is_wispr_running(), _default_win32_key_event(), _HARDWAREINPUT, _INPUT, _INPUT_UNION (+2 more)

### Community 77 - "_FakeProcess"
Cohesion: 0.16
Nodes (9): _FakeProcess, test_agy_cli_backend_enforces_api_key_auth_and_scrubs_subprocess_env(), capture_exec(), fail_if_spawned(), test_agy_cli_backend_pins_model_runs_cached_version_preflight_and_supports_json_schema(), fake_exec(), fake_version_exec(), __init__() (+1 more)

### Community 78 - "queue.ts"
Cohesion: 0.22
Nodes (12): handleRelayQueue(), ackQueueItems(), countPendingQueue(), enqueueOfflineItem(), EnqueueResult, listPendingQueue(), MAX_QUEUE_ITEMS, parseRow() (+4 more)

### Community 79 - "_make_config"
Cohesion: 0.23
Nodes (7): _make_config(), test_agy_cli_backend_executes_stream_json_with_shell_false_and_no_bypass(), fake_exec(), test_agy_cli_backend_missing_binary_and_antigravity_cli_path_override(), test_agy_cli_backend_rss_headroom_preflight_blocks_spawn(), fake_exec(), test_agy_cli_backend_validates_strips_extra_args_and_guards_long_prompts()

### Community 80 - "test_memory.py"
Cohesion: 0.27
Nodes (5): _setup_store(), test_fts5_bm25_recall_and_12k_prompt_budget(), test_tier1_window_prunes_to_20_turns_and_6000_chars(), test_tier3_markdown_write_requires_red_approval_and_is_idempotent(), test_wal_pragmas_and_user_md_bootstrap()

### Community 81 - "bridge/__init__.py"
Cohesion: 0.12
Nodes (10): Part B — Antigravity Bridge (`src/sushi/bridge/`), BridgeAuthError, BridgeBusyError, BridgeError, BridgeMemoryBudgetError, BridgeTimeoutError, Part B — Antigravity Bridge & Phase 3 E2E Verification (Gate 4B / Chat 3: Slices 4–6), Slice 4 — Antigravity Delegation Envelope, Workspace Jail & Data-Loss Guards (+2 more)

### Community 82 - "pytest"
Cohesion: 0.10
Nodes (12): BannedModelError, test_banned_models_rejected_at_runtime_and_startup(), test_validate_model_allowed_rejects_banned_provider(), _setup_memory(), test_config_loads_phase3_agy_fields_and_enforces_verification_bounds(), test_deterministic_checks_fail_on_exit_empty_missing_path_schema_and_banned_model(), test_deterministic_checks_pass_when_exit_paths_schema_and_models_valid(), test_deterministic_checks_supports_union_types_array_items_and_numeric_bounds() (+4 more)

### Community 83 - "test_wake_drain.py"
Cohesion: 0.12
Nodes (5): test_tier3_deny_and_path_traversal_and_expiry(), test_pwa_sleep_banner_sse_fallback_and_sw_exclusions(), test_local_mode_never_creates_wake_drain_worker(), test_wake_drain_exponential_backoff_on_worker_errors(), test_wake_drain_strict_fifo_commit_before_ack_and_flaky_ack_idempotency()

### Community 84 - "Project Sushi (`sushi`) — Phased Functional Specification"
Cohesion: 0.11
Nodes (18): Acceptance Gate, Acceptance Gate, Acceptance Gate, Acceptance Gate, Acceptance Gate, Explicit Phase 4 Exclusions (Out of Scope for Phase 3), Functional Requirements, Functional Requirements (+10 more)

### Community 86 - "subprocess"
Cohesion: 0.32
Nodes (9): _check_antigravity_bridge_safety_and_cleanup(), _check_integrated_live_rss_mb(), _check_live_smoke(), _check_no_torch_installed(), main(), _pick_free_port(), _run_cmd(), _subprocess_env() (+1 more)

### Community 88 - "load_config"
Cohesion: 0.06
Nodes (14): ConfigError, load_config(), _parse_bool(), _parse_int(), SecurityPolicyError, SushiMode, test_cli_rejects_non_loopback_bind_without_explicit_flag(), test_cli_start_invokes_server_runner_on_loopback() (+6 more)

### Community 89 - "verify_phase1a.py"
Cohesion: 0.29
Nodes (7): _check_banned_models(), _check_live_server_and_rss(), main(), _measure_process_tree_rss_mb(), _pick_port(), _run_cmd(), _default_battery()

### Community 91 - "test_antigravity_bridge_single_flight_safety_gate_and_verification_pipeline"
Cohesion: 0.20
Nodes (6): test_antigravity_bridge_single_flight_safety_gate_and_verification_pipeline(), execute(), fake_git(), test_bridge_resumes_conversation_with_tail_logs_extracts_usage_and_trips_3_strike(), fake_exec(), tracked_exec()

### Community 92 - "test_double_clap_dsp_positive_negative_and_cooldown"
Cohesion: 0.13
Nodes (9): _make_clap_impulse(), _make_memory(), _pcm_to_wav_bytes(), _silence(), _sustained_speech(), test_double_clap_dsp_positive_negative_and_cooldown(), test_silero_vad_onnx_gating_and_in_memory_wav(), test_wispr_groq_fallback_and_banned_model_rejection() (+1 more)

### Community 94 - "antigravity.py"
Cohesion: 0.11
Nodes (21): AgyCliBackend, _consume_line(), _pump_stderr(), _pump_stdout(), _record_denial(), _as_nonneg_int(), _bound_event_value(), _extract_conversation_id() (+13 more)

### Community 95 - "test_bridge_lock_timeout_race_aclose_order_and_backend_headroom_serialization"
Cohesion: 0.20
Nodes (6): 15. Phase 3 Gate 5A/5B (Antigravity Bridge & Verification Hardening), test_agy_duration_prompt_binding_cwd_hijack_and_cmd_block(), fake_exec(), test_bridge_lock_timeout_race_aclose_order_and_backend_headroom_serialization(), execute(), slow_exec()

### Community 97 - "validate_model_allowed"
Cohesion: 0.12
Nodes (18): Typed Data Models & Error Contracts, Project Sushi (`sushi`) — Canonical Glossary, Architecture & Dependency DAG (Zero Cycles), Phase 3 Implementation Plan — Generalized 4-Stage Cross-Model Verification Loop & Antigravity Bridge, `speckit-analyze` & `gstack-plan-eng-review` Audit Findings (Baked Into Slices), Vertical Slices & RAM Impact Summary, kill_proc_tree(), validate_model_allowed() (+10 more)

### Community 98 - "WatchdogSupervisor"
Cohesion: 0.08
Nodes (11): _make_config(), test_cli_watchdog_subcommand_invokes_supervisor(), test_kill_proc_tree_terminates_then_force_kills_survivors(), test_process_tree_rss_mb_aggregates_and_handles_exited(), test_watchdog_bounded_backoff_and_crash_loop_circuit_breaker(), _fake_alert(), test_watchdog_cli_main_and_keyboard_interrupt(), test_watchdog_run_kills_orphan_on_cancel_passes_env_file_and_stays_under_25mb() (+3 more)

### Community 100 - "Project Sushi (`sushi`) — Lessons Learned & Pitfall Guardrails"
Cohesion: 0.20
Nodes (10): 12. Phase 3 Gate 4A (4-Stage Cross-Model Verification Loop), 13. Phase 3 Gate 4B (Antigravity CLI Bridge & Verification Gate), 14. Phase 3 Gate 5 (ACR Hardening & Verification Lessons), 1. `sushi-v1-archive` Architectural & Code Pitfalls (DO NOT REPEAT), 2. Retired / Banned Late-2026 LLM Endpoints (HARD REJECT), 3. Workspace & Tooling Notes, 4. Phase 1A Gate 5 (ACR Security & Mobile PWA Guardrails), 7. Phase 1B Gate 5–6 (Live Cloudflare Worker, Tailscale Funnel & Sleep/Wake Findings) (+2 more)

### Community 101 - "Project Sushi (`sushi`) — Implementation Progress"
Cohesion: 0.12
Nodes (11): Engineering Principles, Exact Commands, Locked Non-Negotiable Invariants, Project Sushi (`sushi`) — Master Agent Rules, Phase 0 — Greenfield Setup & Persistent Environment (`[x]` Complete), Phase 4 — Hardening, BYO Linux Split Bundle & 72h Soak Test (`[ ]` Pending), Post-Core Polish Backlog (Deferred Until After Core Agent Phases), Project Sushi (`sushi`) — Implementation Progress (+3 more)

### Community 102 - "SafetyGate"
Cohesion: 0.10
Nodes (18): Core LLM Router, Memory & PWA Server Rules, ADR 007: Generalized 4-Stage Cross-Model Verification Loop & Antigravity Bridge, Consequences & Hard Invariants, Considered Alternatives, Decision, Part A — Generalized 4-Stage Cross-Model Verification Loop (`src/sushi/verification/`), Phase 2 — Local Windows Body, Wake/Wispr & 4-Tier GUI Pyramid (`[x]` Complete), _bench() (+10 more)

### Community 103 - "block_secrets.py"
Cohesion: 0.28
Nodes (3): _collect_strings(), _find_secret_violation(), main()

### Community 104 - "sys"
Cohesion: 0.10
Nodes (6): _extract_file_path(), _walk(), main(), test_install_session1_task_ps1_dry_run(), test_verify_phase2_offline_checks_pass(), test_verify_phase3_offline_checks_pass()

### Community 106 - "audit_harness_budget.py"
Cohesion: 0.36
Nodes (3): _estimate_tokens(), main(), _parse_frontmatter()

### Community 109 - "VoiceBackendError"
Cohesion: 0.29
Nodes (3): _resolve_vk(), send_hotkey(), VoiceBackendError

### Community 110 - "test_agy_cli_backend_timeout_and_cancellation_kill_process_tree"
Cohesion: 0.25
Nodes (4): test_agy_cli_backend_timeout_and_cancellation_kill_process_tree(), communicate(), slow_exec(), communicate()

### Community 112 - "8. Phase 1B Cloudflare Hybrid Relay Contracts (`SUSHI_MODE=hybrid`)"
Cohesion: 0.33
Nodes (6): 8. Phase 1B Cloudflare Hybrid Relay Contracts (`SUSHI_MODE=hybrid`), Origin Auth Header Signing (`SUSHI_RELAY_SECRET`), PWA Offline/Sleep & Queued-Message Indicators (`src/sushi/server/static/`), `relay/` TypeScript Cloudflare Worker Structure (Free Tier Only), Worker D1 Schema (`relay/schema.sql`), Worker Endpoints & Request/Response Contracts

### Community 114 - "OriginAuthMiddleware"
Cohesion: 0.29
Nodes (3): Cloudflare Hybrid Relay & Messaging Channel Rules, Local FastAPI Hybrid Additions (`src/sushi/relay/`), OriginAuthMiddleware

### Community 115 - "BaseModel"
Cohesion: 0.29
Nodes (3): ApprovalDecisionPayload, ChatPayload, LoginPayload

### Community 116 - "proxy.ts"
Cohesion: 0.48
Nodes (6): buildUpstreamHeaders(), FORWARDED_HTTP_HEADERS, FORWARDED_WS_HEADERS, getNormalizedTailscaleOrigin(), proxyToLaptop(), proxyWebSocketToLaptop()

### Community 120 - "Project Sushi (`sushi`) — Master Agent Rules"
Cohesion: 0.40
Nodes (4): Engineering Principles, Exact Commands, Locked Non-Negotiable Invariants, Project Sushi (`sushi`) — Master Agent Rules

### Community 121 - "RouterExhaustedError"
Cohesion: 0.20
Nodes (4): RouterExhaustedError, Slice 6 — End-to-End Phase 3 Verification Gate & Closure, test_no_keys_configured_raises_structured_error(), test_null_json_fields_do_not_crash_router()

### Community 122 - "7. Phase 1A PWA Server, WebSocket Envelope, Urgent Alerts & Tunnel Contracts"
Cohesion: 0.40
Nodes (5): 7. Phase 1A PWA Server, WebSocket Envelope, Urgent Alerts & Tunnel Contracts, FastAPI HTTP & Auth Endpoints (`src/sushi/server/`), Tunnel & Verification Scripts (`scripts/`), Urgent Alerts (`src/sushi/channels/urgent_alerts.py`), WebSocket Message Envelope (`GET /ws`)

### Community 123 - "Project Sushi (`sushi`) — Phase 2 → Phase 3–4 Session Handoff"
Cohesion: 0.40
Nodes (4): Key Phase 2 Deliverables, Next Session Boot Checklist, Project Sushi (`sushi`) — Phase 2 → Phase 3–4 Session Handoff, Verified Phase 2 Baseline

### Community 126 - "Headless Batch Loop"
Cohesion: 0.50
Nodes (3): Headless Batch Loop, Mandatory 1-Target Dry-Run First, Required Architecture

### Community 127 - "vertical-slice-build/SKILL.md"
Cohesion: 0.50
Nodes (3): Phase 1 — Clarify & Freeze Scope, Phase 2 — Define 1–4 Ordered Vertical Slices, Phase 3 — Execute One Slice at a Time

### Community 128 - "ADR 006: Local Windows Session 1 Body, Execution Broker, Watchdog & Voice Wake"
Cohesion: 0.50
Nodes (3): ADR 006: Local Windows Session 1 Body, Execution Broker, Watchdog & Voice Wake, Consequences, Decision

## Knowledge Gaps
- **1 isolated node(s):** `sushi`
  These have ≤1 connection - possible missing edges or undocumented components. (Counts symbols only; 1047 node(s) total have ≤1 connection when file, concept and rationale nodes are included.)
- **38 thin communities (<3 nodes) omitted from report** — run `graphify query` to explore isolated nodes.

## Suggested Questions
_Questions this graph is uniquely positioned to answer:_

- **Why does `SafetyGate` connect `SafetyGate` to `app.py`, `create_app`, `clap_vad.py`, `SushiConfig`, `body/__init__.py`, `classify_delegation_tier`, `bridge/__init__.py`, `MemoryStore`, `verify_phase2.py`, `ExecutionResult`, `safety.py`, `ExecutionRequest`, `CuaMcpBridge`, `test_cua_mcp.py`, `FastPathRouter`, `ApprovalRecord`, `SushiConfig`, `test_voice_wake_edge_cases_handy_win32_sendinput_and_ort`, `test_antigravity_bridge_effective_tier_and_safe_generator_model_name`, `SafetyTier`, `McpSessionProtocol`, `WisprBridge`, `test_win64_sendinput_struct_size_handy_config_vad_float32_and_mic_reconnect`, `wispr_bridge.py`, `bridge/__init__.py`, `test_antigravity_bridge_single_flight_safety_gate_and_verification_pipeline`, `test_double_clap_dsp_positive_negative_and_cooldown`, `test_voice_wake_worker_dispatches_wispr_and_groq_vad_paths`, `antigravity.py`, `test_bridge_lock_timeout_race_aclose_order_and_backend_headroom_serialization`, `validate_model_allowed`, `CdpWebSocketProtocol`, `Project Sushi (`sushi`) — Implementation Progress`, `test_agy_stream_oom_cap_large_ndjson_line_and_lifespan_cleanup`, `test_agy_cli_backend_detects_headless_soft_denial_on_exit_zero`, `Project Sushi (`sushi`) — Master Agent Rules`, `Project Sushi (`sushi`) — Phase 2 → Phase 3–4 Session Handoff`?**
  _High betweenness centrality (0.119) - this node is a cross-community bridge._
- **Are the 61 inferred relationships involving `SushiConfig` (e.g. with `_run()` and `_run_voice()`) actually correct?**
  _`SushiConfig` has 61 INFERRED edges - model-reasoned connections that need verification._
- **What connects `sushi` to the rest of the system?**
  _1 weakly-connected nodes found - possible documentation gaps or missing edges._
- **Should `app.py` be split into smaller, more focused modules?**
  _Cohesion score 0.1166429587482219 - nodes in this community are weakly interconnected._
- **Why does `MemoryStore` connect `MemoryStore` to `app.py`, `create_app`, `Project Sushi (`sushi`) — System Architecture & Design`, `json`, `_make_test_app`, `pipeline.py`, `classify_delegation_tier`, `bridge/__init__.py`, `safety.py`, `ExecutionRequest`, `test_cua_mcp.py`, `FastPathRouter`, `ApprovalRecord`, `SushiConfig`, `test_verification_pipeline.py`, `json`, `test_antigravity_bridge_effective_tier_and_safe_generator_model_name`, `wispr_bridge.py`, `test_memory.py`, `pytest`, `test_wake_drain.py`, `test_antigravity_bridge_single_flight_safety_gate_and_verification_pipeline`, `test_double_clap_dsp_positive_negative_and_cooldown`, `test_bridge_lock_timeout_race_aclose_order_and_backend_headroom_serialization`, `.list_verification_runs`, `validate_model_allowed`, `SafetyGate`, `test_agy_stream_oom_cap_large_ndjson_line_and_lifespan_cleanup`, `test_agy_cli_backend_detects_headless_soft_denial_on_exit_zero`, `OriginAuthMiddleware`, `test_memory_relay_event_idempotency`?**
  _High betweenness centrality (0.119) - this node is a cross-community bridge._
- **Are the 58 inferred relationships involving `SafetyGate` (e.g. with `Locked Non-Negotiable Invariants` and `Locked Non-Negotiable Invariants`) actually correct?**
  _`SafetyGate` has 58 INFERRED edges - model-reasoned connections that need verification._
- **Should `create_app` be split into smaller, more focused modules?**
  _Cohesion score 0.09206349206349207 - nodes in this community are weakly interconnected._