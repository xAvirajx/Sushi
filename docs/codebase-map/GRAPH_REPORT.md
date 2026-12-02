# Graph Report - Sushi V2  (2026-12-02)

## Corpus Check
- 123 files · ~113,099 words
- Verdict: corpus is large enough that graph structure adds value.
- Unclassified: 10 file(s) not represented in the graph (top: (none) 6, .example 1, .template 1)

## Summary
- 2368 nodes · 5768 edges · 132 communities (96 shown, 36 thin omitted)
- Extraction: 80% EXTRACTED · 20% INFERRED · 0% AMBIGUOUS · INFERRED: 1151 edges (avg confidence: 0.91)
- Token cost: 0 input · 0 output

## Graph Freshness
- Built from commit: `5d5a825b`
- Run `git rev-parse HEAD` and compare to check if the graph is stale.
- Run `graphify update .` after code changes (no API cost).

## Community Hubs (Navigation)
- app.py
- create_app
- Project Sushi (`sushi`) — System Architecture & Design
- time
- verification/models.py
- ._build_request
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
- MemoryStore
- .complete
- LLMRouter
- RouterExhaustedError
- manifest.json
- TimerManager
- pipeline.py
- Sushi (`SOUL.md`)
- sw.js
- safety.py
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
- ._call_once
- auth.py
- OriginAuthMiddleware
- verify_phase2.py
- WatchdogSupervisor
- BrowserHarness
- SafetyError
- clap_vad.py
- design.md
- ExecutionRequest
- test_ergo_quota_guards_large_prompt_concurrent_burst_usage_and_stream_abort
- test_cua_mcp.py
- Phase 1B Deployment Guide — Forever-Free 24/7 Cloudflare Hybrid Relay (`SUSHI_MODE=hybrid`)
- WakeDrainWorker
- test_os_primitives_blocks_cwd_binary_hijack_and_com_release_order
- CuaMcpBridge
- memory.py
- SushiConfig
- DoubleClapDetector
- _check_voice_wake_pipeline
- test_voice_wake_edge_cases_handy_win32_sendinput_and_ort
- fast_path.py
- test_verification_pipeline.py
- VoiceWakeWorker
- json
- ChatMessage
- SafetyTier
- McpSessionProtocol
- test_wispr_groq_fallback_and_banned_model_rejection
- test_real_mic_dsp_thresholds_sample_rate_resample_wake_worker_and_mic_test
- test_win64_sendinput_struct_size_handy_config_vad_float32_and_mic_reconnect
- Core Principles
- argparse
- test_harness_hooks.py
- voice/__init__.py
- wispr_bridge.py
- _FakeProcess
- queue.ts
- test_antigravity_bridge.py
- test_memory.py
- bridge/__init__.py
- pytest
- spec.md
- Project Sushi (`sushi`) — Phased Functional Specification
- _bench
- test_watchdog_run_kills_orphan_on_cancel_passes_env_file_and_stays_under_25mb
- IPRateLimiter
- load_config
- .close
- test_antigravity_bridge_single_flight_safety_gate_and_verification_pipeline
- test_double_clap_dsp_positive_negative_and_cooldown
- test_voice_wake_worker_dispatches_wispr_and_groq_vad_paths
- antigravity.py
- test_bridge_lock_timeout_race_aclose_order_and_backend_headroom_serialization
- test_wispr_hotkey_releases_modifiers_and_routes_fast_path
- Part A — 4-Stage Cross-Model Verification Loop (Gate 4A / Chat 2: Slices 1–3)
- test_watchdog_bounded_backoff_and_crash_loop_circuit_breaker
- CdpWebSocketProtocol
- Project Sushi (`sushi`) — Lessons Learned & Pitfall Guardrails
- Project Sushi (`sushi`) — Implementation Progress
- FastPathRouter
- block_secrets.py
- test_download_silero_vad_enforces_expected_sha256
- test_agy_stream_oom_cap_large_ndjson_line_and_lifespan_cleanup
- audit_harness_budget.py
- VerificationError
- test_null_json_fields_do_not_crash_router
- .build_prompt_context
- test_agy_cli_backend_timeout_and_cancellation_kill_process_tree
- test_agy_stream_bounds_summary_events_and_cancels_sibling_pump_on_overflow
- 8. Phase 1B Cloudflare Hybrid Relay Contracts (`SUSHI_MODE=hybrid`)
- test_agy_cli_backend_detects_headless_soft_denial_on_exit_zero
- send_urgent_alert
- SafetyError
- proxy.ts
- get_system_environment_tag
- DictationResult
- SafetyGate
- VerificationPipeline
- extract_client_ip
- ToolSchema
- Headless Batch Loop
- vertical-slice-build/SKILL.md
- Harness Ablation Audit
- hooks/README.md
- test_antigravity_bridge_single_flight_safety_gate_and_verification_pipeline
- test_ergo_capability_guard_blocks_vision_and_audio_requests
- Project Sushi (`sushi`) — Master Agent Rules
- Windows Interactive Session 1 Body & Voice Rules

## God Nodes (most connected - your core abstractions)
1. `SushiConfig` - 98 edges
2. `MemoryStore` - 95 edges
3. `SafetyGate` - 94 edges
4. `LLMRouter` - 82 edges
5. `SafetyTier` - 79 edges
6. `create_app()` - 75 edges
7. `BrowserHarness` - 43 edges
8. `FastPathRouter` - 42 edges
9. `ChatMessage` - 41 edges
10. `load_config()` - 35 edges

## Surprising Connections (you probably didn't know these)
- `Locked Non-Negotiable Invariants` --references--> `SafetyGate`  [INFERRED]
  AGENTS.md → src/sushi/body/safety.py
- `SQLite Audit Table, WebSocket Event & `.env.example` Additions` --references--> `MemoryStore`  [INFERRED]
  design.md → src/sushi/core/memory.py
- `4. Verified Late-2026 Free LLM Fallback Router (`src/sushi/core/router.py`)` --references--> `RouterExhaustedError`  [INFERRED]
  design.md → src/sushi/core/router.py
- `7. Phase 1B Gate 5–6 (Live Cloudflare Worker, Tailscale Funnel & Sleep/Wake Findings)` --references--> `WakeDrainWorker`  [INFERRED]
  lessons.md → src/sushi/relay/wake_drain.py
- `5. Verification Checklist` --references--> `WakeDrainWorker`  [INFERRED]
  docs/deploy_phase1b_relay.md → src/sushi/relay/wake_drain.py

## Import Cycles
- None detected.

## Communities (132 total, 36 thin omitted)

### Community 0 - "app.py"
Cohesion: 0.13
Nodes (3): ApprovalDecisionPayload, ChatPayload, LoginPayload

### Community 1 - "create_app"
Cohesion: 0.12
Nodes (20): 11. Phase 2 Gate 6 (Live Windows Session 1 Smoke Hotfixes), _approval_to_event(), create_app(), auth_me(), _broadcast(), _broadcast_approval_resolved(), chat_sse(), event_stream() (+12 more)

### Community 2 - "Project Sushi (`sushi`) — System Architecture & Design"
Cohesion: 0.11
Nodes (19): 10. Phase 3 Verification Pipeline & Antigravity Bridge Contracts, 1. Portable Deployment Modes (`SUSHI_MODE`), 2. 4-Tier Execution Pyramid (Windows Interactive Session 1), 3. Hands-Free Wake & Voice Input, 4-Stage Pipeline & Antigravity Bridge Sequence, 4-Stage Verification Pipeline, 4. Verified Late-2026 Free LLM Fallback Router (`src/sushi/core/router.py`), 5. 3-Tier SQLite WAL+FTS5 + Markdown Memory (`src/sushi/core/memory.py`) (+11 more)

### Community 3 - "time"
Cohesion: 0.10
Nodes (23): 14. Phase 3 Gate 5 (ACR Hardening & Verification Lessons), _check_live_server_and_rss(), main(), _measure_process_tree_rss_mb(), _pick_port(), _run_cmd(), _assert_rss_within_budget(), _check_hybrid_e2e_wake_drain_and_rss() (+15 more)

### Community 4 - "verification/models.py"
Cohesion: 0.16
Nodes (13): Typed Data Models & Error Contracts, Project Sushi (`sushi`) — Canonical Glossary, _has_non_empty_evidence(), _matches_expected_type(), _matches_json_type(), run_deterministic_checks(), _validate_schema(), DeterministicCheckResult (+5 more)

### Community 5 - "._build_request"
Cohesion: 0.13
Nodes (7): 16. Wave 3 ACR Hardening (Cache Prefix, Ergo Quota, Snapshots & Delete Gate), _build_gemini_body(), _detect_modalities(), MidStreamError, _openai_endpoint(), test_gemini_body_only_hoists_leading_system_prefix(), test_stream_failover_before_first_token_and_midstream_abort()

### Community 6 - "AlertDeliveryError"
Cohesion: 0.18
Nodes (4): AlertDeliveryError, _fake_alert(), test_watchdog_run_kills_orphan_on_cancel_passes_env_file_and_stays_under_25mb(), _raise_alert()

### Community 7 - "auth.ts"
Cohesion: 0.14
Nodes (26): buildSessionCookie(), checkEdgeRateLimit(), constantTimeEqual(), encoder, extractClientIp(), importSessionHmacKey(), isHttpsRequest(), LOCKOUT_SECONDS (+18 more)

### Community 8 - "ChatMessage"
Cohesion: 0.08
Nodes (13): _make_config(), test_429_triggers_immediate_failover_and_60s_cooldown(), test_5xx_performs_one_jittered_retry_before_failover(), fake_sleep(), test_critic_profile_excludes_gemini_family(), test_ergo_disabled_by_default_preserves_zero_cost_mode(), test_exhausted_providers_raises_structured_error(), test_fast_profile_happy_path_uses_gemini_38_flash() (+5 more)

### Community 13 - "safety.py"
Cohesion: 0.12
Nodes (12): _all_arg_strings(), _arg_text(), _check_protected_parts(), _collapse_posix_segments(), ExecutionRequest, is_protected_relative_path(), is_reversible_action(), _matches_red_pattern() (+4 more)

### Community 16 - "safety_guard.py"
Cohesion: 0.10
Nodes (24): Antigravity Bridge & 4-Stage Verification Rules, _verify_attempt(), BridgeSafetyError, capture_git_diff_stat(), _check_segment_hygiene(), classify_delegation_tier(), _decode_c_escaped_git_path(), _default_git_runner() (+16 more)

### Community 17 - "Project Sushi (`Sushi`) — Session Summary & Execution Roadmap"
Cohesion: 0.20
Nodes (9): 1. Core Architectural Decisions, 2. Completed vs. Current State, 3. `.env` Setup Checklist (`D:\Sushi V2\.env`), 4. Next Steps Execution Sequence, 5. Standard Cross-Chat Handoff Snippets, Project Sushi (`Sushi`) — Session Summary & Execution Roadmap, Step 1: Build Phase 1A in a Fresh Antigravity Chat, Step 2: Launch & Install Sushi on Your Phone (+1 more)

### Community 19 - "app.js"
Cohesion: 0.09
Nodes (27): appendMessage(), approvalsTray, appView, audioChunks, chatFeed, checkRelayHealth(), composerForm, connectWebSocket() (+19 more)

### Community 20 - "_make_test_app"
Cohesion: 0.10
Nodes (14): _make_test_app(), test_cookie_authenticated_ws_and_http_approvals(), test_create_app_rejects_banned_stt_model(), test_health_and_pwa_static_shell(), test_login_cookie_attributes_and_ip_lockout(), test_pwa_png_icons_safe_area_and_mobile_js_guards(), test_server_broadcasts_expired_red_card_and_cancels_timers_on_shutdown(), test_voice_rejects_unauthenticated_before_reading_multipart() (+6 more)

### Community 21 - "MemoryStore"
Cohesion: 0.07
Nodes (8): _check_memory_fts_roundtrip(), ApprovalError, ApprovalRecord, _format_iso(), _json_default(), MemoryStore, StoredMessage, test_tier3_deny_and_path_traversal_and_expiry()

### Community 22 - ".complete"
Cohesion: 0.13
Nodes (6): _profile_timeout(), ProviderFailure, RouterResponse, StreamChunk, TaskProfile, test_ergo_enabled_routes_to_bedrock_openai_v1_with_low_reasoning_and_token_cap()

### Community 23 - "LLMRouter"
Cohesion: 0.13
Nodes (5): _run_live_smoke(), _Candidate, LLMRouter, RouterError, test_ergo_blocks_embedded_multimodal_payloads_and_guards_build_request()

### Community 24 - "RouterExhaustedError"
Cohesion: 0.12
Nodes (16): Part A — Generalized 4-Stage Cross-Model Verification Loop (`src/sushi/verification/`), `speckit-analyze` & `gstack-plan-eng-review` Audit Findings (Baked Into Slices), _check_banned_models(), BannedModelError, validate_model_allowed(), RouterExhaustedError, CrossModelCritic, _parse_critic_verdict() (+8 more)

### Community 25 - "manifest.json"
Cohesion: 0.20
Nodes (9): background_color, description, display, icons, name, scope, short_name, start_url (+1 more)

### Community 27 - "pipeline.py"
Cohesion: 0.14
Nodes (9): capture_evidence(), compute_file_sha256(), compute_paths_sha256(), evidence_digest(), render_sandboxed_evidence(), sanitize_untrusted_text(), truncate_excerpt(), AttemptOutcome (+1 more)

### Community 30 - "safety.py"
Cohesion: 0.06
Nodes (8): _default_http_client_factory(), _default_ws_factory(), main(), run_watchdog_cli(), _build_parser(), main(), _run_server(), test_package_imports()

### Community 31 - "relay.test.ts"
Cohesion: 0.13
Nodes (19): ORIGIN_SIGNATURE_HEADER, ORIGIN_TIMESTAMP_HEADER, worker, BANNED_MODEL_PATTERNS, BANNED_PROVIDERS, BannedModelError, extractGeminiText(), extractOpenAIText() (+11 more)

### Community 32 - "MockD1PreparedStatement"
Cohesion: 0.17
Nodes (3): 6. Phase 1B Gate 4 (Cloudflare Worker & Hybrid Relay Implementation Notes), MockD1Database, MockD1PreparedStatement

### Community 33 - "body/__init__.py"
Cohesion: 0.07
Nodes (30): Complete Execution Safety Tier Matrix, Phase 2 — Local Windows Body, Wake/Wispr & 4-Tier GUI Pyramid (`[x]` Complete), _check_live_session1_hardware(), create_workspace_item(), _default_activate_hwnd(), _default_enum_windows(), _default_pycaw_endpoint(), _default_read_clipboard() (+22 more)

### Community 34 - "classify_delegation_tier"
Cohesion: 0.08
Nodes (13): DelegationMode, GitState, test_bridge_error_codes_and_delegation_mode_flags(), test_classify_delegation_tier_blocks_forbidden_auto_and_skip_permission_flags(), test_classify_delegation_tier_escalates_protected_paths_and_dirty_git_to_red(), test_classify_delegation_tier_plan_green_and_clean_accept_edits_yellow(), test_inspect_git_state_parses_porcelain_without_stripping_leading_space(), test_is_protected_path_catches_windows_ads_trailing_dots_and_env_variants() (+5 more)

### Community 35 - "start_tunnel.py"
Cohesion: 0.05
Nodes (23): main(), extract_tailscale_https_url(), extract_trycloudflare_url(), _load_env_hint(), main(), _print_banner(), _probe_tailscale(), render_qr_ascii() (+15 more)

### Community 36 - "_make_config"
Cohesion: 0.20
Nodes (7): _make_config(), test_agy_cli_backend_executes_stream_json_with_shell_false_and_no_bypass(), fake_exec(), test_agy_cli_backend_missing_binary_and_antigravity_cli_path_override(), test_agy_cli_backend_rss_headroom_preflight_blocks_spawn(), fake_exec(), test_antigravity_backend_protocol_supports_sdk_dropin_and_no_runtime_asserts()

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
Cohesion: 0.09
Nodes (11): _make_config(), test_ablated_prompts_are_concise_and_free_of_redundant_cot_prose(), test_critic_blocks_banned_models_and_identical_generator_self_grading(), test_critic_excludes_generator_provider_and_fails_over_to_other_provider(), test_critic_fences_goal_and_rejects_contradictory_or_low_confidence_pass(), test_critic_invokes_non_gemini_profile_and_parses_pass_verdict(), handler(), test_critic_json_encodes_task_context_blocks_same_model_and_strips_think() (+3 more)

### Community 41 - "._call_once"
Cohesion: 0.22
Nodes (7): _CandidateAttemptError, _content_char_len(), _extract_bedrock_tokens(), _extract_gemini_text(), _extract_openai_text(), _extract_sse_delta(), _safe_nonneg_int()

### Community 42 - "auth.py"
Cohesion: 0.19
Nodes (6): _derive_signing_key(), is_allowed_ws_origin(), _normalize_host_port(), sign_session_token(), verify_app_secret(), verify_session_token()

### Community 44 - "verify_phase2.py"
Cohesion: 0.10
Nodes (17): _check_fast_path_benchmark(), _check_no_torch_installed(), _check_session1_installer_dry_run(), _check_watchdog_caps_and_circuit(), main(), _pick_free_port(), _run_cmd(), _check_adversarial_verification_suite() (+9 more)

### Community 45 - "WatchdogSupervisor"
Cohesion: 0.17
Nodes (4): _run(), WatchdogSnapshot, WatchdogState, WatchdogSupervisor

### Community 46 - "BrowserHarness"
Cohesion: 0.08
Nodes (8): BrowserCdpUnreachableError, BrowserHarness, _exec(), _exec(), _exec(), _exec(), reap_idle(), ExecutionResult

### Community 47 - "SafetyError"
Cohesion: 0.12
Nodes (8): 9. Phase 2 Local Windows Body, Safety Gate, Watchdog & Voice Contracts, Module Boundaries (`src/sushi/body/` & `src/sushi/voice/`), Phase 2 Environment Variables (`.env.example`), Typed Interfaces & Error Codes, Watchdog State Machine (`src/sushi/body/watchdog.py`), ApprovalDeniedError, ApprovalRequiredError, WatchdogCapExceededError

### Community 48 - "clap_vad.py"
Cohesion: 0.17
Nodes (7): iter_microphone_blocks(), pcm_to_wav_bytes(), _resample_mono_int16(), run_mic_diagnostic(), select_input_stream_params(), _to_float32(), _to_int16()

### Community 49 - "design.md"
Cohesion: 0.22
Nodes (6): ADR 006: Local Windows Session 1 Body, Execution Broker, Watchdog & Voice Wake, Consequences, Decision, Architecture & Dependency DAG (Zero Cycles), Phase 3 Implementation Plan — Generalized 4-Stage Cross-Model Verification Loop & Antigravity Bridge, Vertical Slices & RAM Impact Summary

### Community 50 - "ExecutionRequest"
Cohesion: 0.07
Nodes (12): _make_memory(), test_config_loads_phase2_aliases_and_rejects_excess_watchdog_hard_mb(), test_memory_expire_approval_and_audit_and_listener(), test_os_primitives_blocks_ntfs_junction_and_expanded_sensitive_paths(), test_safety_gate_blocks_relative_traversal_protected_paths_and_unknown_tier0(), test_safety_gate_blocks_snake_camel_urls_lolbins_and_paths(), test_safety_gate_classification_matrix(), test_safety_gate_close_and_emit_failure_and_memory_listener_isolation() (+4 more)

### Community 52 - "test_cua_mcp.py"
Cohesion: 0.08
Nodes (9): _FakeMcpSession, _make_memory(), test_cua_mcp_cross_task_reap_uses_same_owner_task_and_evicts_broken(), test_cua_mcp_lazy_spawn_fallback_and_idle_reap(), _session_factory(), test_cua_mcp_missing_binary_and_session0_raise_bridge_unavailable(), test_cua_mcp_safety_gate_amber_abort_and_red_fail_closed(), _session_factory() (+1 more)

### Community 53 - "Phase 1B Deployment Guide — Forever-Free 24/7 Cloudflare Hybrid Relay (`SUSHI_MODE=hybrid`)"
Cohesion: 0.29
Nodes (6): 1. Prerequisites, 2. Provision Cloudflare D1 & Worker (`relay/`), 3. Set Worker Secrets (NEVER in `wrangler.toml`), 4. Configure Local Laptop (`.env`) & Tailscale Funnel, 5. Verification Checklist, Phase 1B Deployment Guide — Forever-Free 24/7 Cloudflare Hybrid Relay (`SUSHI_MODE=hybrid`)

### Community 54 - "WakeDrainWorker"
Cohesion: 0.05
Nodes (14): Cloudflare Hybrid Relay & Messaging Channel Rules, Phase 1B — Cloudflare Worker 24/7 Hybrid Relay (`SUSHI_MODE=hybrid`) (`[x]` Complete), 5. Phase 1B Gate 3 (Hybrid Relay Engineering Review Guardrails), RelayClient, RelayClientError, RelayQueueItem, OriginAuthMiddleware, sign_origin_headers() (+6 more)

### Community 55 - "test_os_primitives_blocks_cwd_binary_hijack_and_com_release_order"
Cohesion: 0.14
Nodes (3): test_default_pycaw_endpoint_handles_mta_changed_mode(), test_os_primitives_blocks_cwd_binary_hijack_and_com_release_order(), test_os_primitives_run_shell_command_mocked_and_errors()

### Community 56 - "CuaMcpBridge"
Cohesion: 0.11
Nodes (5): _ActiveBridge, BridgeUnavailableError, CuaMcpBridge, reap_idle(), UiaAction

### Community 57 - "memory.py"
Cohesion: 0.12
Nodes (6): KnowledgeNote, MemoryErrorBase, _parse_iso(), _sanitize_fts_query(), _utc_now(), VerificationRunRecord

### Community 58 - "SushiConfig"
Cohesion: 0.09
Nodes (18): SushiConfig, _FakeCdpWebSocket, _make_memory(), _mock_cdp_transport(), _handler(), test_browser_harness_attach_only_cdp_operations(), test_browser_harness_bounded_headless_headroom_and_cleanup(), _headless_transport() (+10 more)

### Community 60 - "_check_voice_wake_pipeline"
Cohesion: 0.13
Nodes (4): _check_voice_wake_pipeline(), _create_ort_session(), OrtSessionProtocol, SileroVadGate

### Community 62 - "fast_path.py"
Cohesion: 0.10
Nodes (8): Double-Clap DSP, Silero VAD & Voice Handoff (`src/sushi/voice/`), _default_battery(), FastPathError, FastPathResult, _compute(), _format_number(), normalize_fast_path_text(), try_fast_path()

### Community 63 - "test_verification_pipeline.py"
Cohesion: 0.08
Nodes (17): AlertSent, _make_config(), test_fast_path_bypasses_verification_and_p99_stays_under_50ms(), handler(), critic_handler(), fake_alert(), on_fail(), test_pipeline_circuit_breaker_trips_attempt_3_and_selective_ntfy() (+9 more)

### Community 64 - "VoiceWakeWorker"
Cohesion: 0.14
Nodes (7): Key Phase 2 Deliverables, Next Session Boot Checklist, Project Sushi (`sushi`) — Phase 2 → Phase 3–4 Session Handoff, Verified Phase 2 Baseline, VoiceWakeWorker, _dispatch(), _spawn()

### Community 65 - "json"
Cohesion: 0.14
Nodes (8): _make_hybrid_test_app(), test_hybrid_health_requires_origin_auth_and_reports_laptop_online(), test_hybrid_mode_requires_relay_secret_and_https_or_loopback_url(), test_hybrid_origin_middleware_blocks_missing_invalid_and_stale_signatures(), test_hybrid_signed_http_sse_chat_voice_and_ws_proxy_succeed(), test_local_mode_disables_docs_and_checks_auth_before_json_parse(), test_local_mode_does_not_require_origin_headers(), test_local_mode_loads_with_empty_hybrid_fields()

### Community 67 - "SafetyTier"
Cohesion: 0.11
Nodes (14): Part B — Antigravity Bridge (`src/sushi/bridge/`), Phase 3 — Generalized 4-Stage Verification Loop & Antigravity Bridge (`[x]` Complete), SafetyTier, AntigravityBackend, AntigravityBridge, _guarded_exec(), BridgeBusyError, DelegationRequest (+6 more)

### Community 68 - "McpSessionProtocol"
Cohesion: 0.15
Nodes (3): _default_session_factory(), McpSessionProtocol, _StdioMcpSession

### Community 69 - "test_wispr_groq_fallback_and_banned_model_rejection"
Cohesion: 0.33
Nodes (3): _make_memory(), test_wispr_groq_fallback_and_banned_model_rejection(), _groq_transport()

### Community 72 - "Core Principles"
Cohesion: 0.15
Nodes (12): Core Principles, Development Workflow & Quality Gates, Governance, I. Forever-Free, Open-Source Portability (NON-NEGOTIABLE), II. Low-RAM Discipline (`<= 384 MB` Target / `500 MB` Hard Cap), III. Windows Interactive Session 1 Execution, IV. Tiered Permission Gates & Locked Security Defaults, Project Sushi Constitution (+4 more)

### Community 73 - "argparse"
Cohesion: 0.18
Nodes (5): download_silero_vad(), main(), main(), _parse_command(), _run_step()

### Community 74 - "test_harness_hooks.py"
Cohesion: 0.19
Nodes (12): _extract_file_path(), _walk(), _run_hook(), test_audit_harness_budget_passes_and_validates_skills(), test_block_secrets_allows_safe_targets(), test_block_secrets_blocks_sensitive_targets(), test_block_secrets_handles_malformed_or_empty_stdin_fail_closed(), test_fast_lint_passes_clean_py_and_ignores_non_py() (+4 more)

### Community 76 - "wispr_bridge.py"
Cohesion: 0.08
Nodes (15): CapturePillProtocol, _default_http_client_factory(), _default_is_wispr_running(), _default_pill_factory(), _default_win32_key_event(), _EphemeralTkCapturePill, _HARDWAREINPUT, _INPUT (+7 more)

### Community 77 - "_FakeProcess"
Cohesion: 0.20
Nodes (8): _FakeProcess, test_agy_cli_backend_enforces_api_key_auth_and_scrubs_subprocess_env(), capture_exec(), fail_if_spawned(), test_agy_cli_backend_pins_model_runs_cached_version_preflight_and_supports_json_schema(), fake_exec(), fake_version_exec(), hang_exec()

### Community 78 - "queue.ts"
Cohesion: 0.22
Nodes (12): handleRelayQueue(), ackQueueItems(), countPendingQueue(), enqueueOfflineItem(), EnqueueResult, listPendingQueue(), MAX_QUEUE_ITEMS, parseRow() (+4 more)

### Community 80 - "test_memory.py"
Cohesion: 0.19
Nodes (8): _setup_store(), test_compiled_knowledge_tier_is_evidence_gated_deduplicated_and_bounded(), test_context_compaction_bounds_verbose_tool_and_retry_traces(), test_fts5_bm25_recall_and_12k_prompt_budget(), test_prompt_cache_isolates_mid_history_system_normalizes_compacted_role_and_dynamic_state(), test_tier1_window_prunes_to_20_turns_and_6000_chars(), test_tier3_markdown_write_requires_red_approval_and_is_idempotent(), test_wal_pragmas_and_user_md_bootstrap()

### Community 81 - "bridge/__init__.py"
Cohesion: 0.09
Nodes (11): Addendum (Gate 5B — Late-2026 Antigravity Hardening & Security Audit), AgyCliBackend, BackendExecutionResult, create_antigravity_backend(), BridgeAuthError, BridgeError, BridgeEvent, BridgeMemoryBudgetError (+3 more)

### Community 82 - "pytest"
Cohesion: 0.16
Nodes (8): _setup_memory(), test_config_loads_phase3_agy_fields_and_enforces_verification_bounds(), test_deterministic_checks_fail_on_exit_empty_missing_path_schema_and_banned_model(), test_deterministic_checks_pass_when_exit_paths_schema_and_models_valid(), test_evidence_capture_truncates_hashes_and_nonce_sandboxes_injections(), test_memory_verification_runs_table_and_tier3_untouched(), test_render_sandboxed_evidence_sanitizes_file_hashes_keys_and_captured_at(), test_stage1_2_sanitizes_control_delimiters_and_requires_edit_mutations()

### Community 83 - "spec.md"
Cohesion: 0.29
Nodes (3): ADR 001: Official Meta WhatsApp Business Cloud API (`hermes whatsapp-cloud`), ADR 004: Installable Sushi PWA Mobile App (Superseding ADR 001 for Phase 1A), ADR 005: Forever-Free Cloudflare Hybrid Relay (`SUSHI_MODE=hybrid`)

### Community 84 - "Project Sushi (`sushi`) — Phased Functional Specification"
Cohesion: 0.11
Nodes (19): Acceptance Gate, Acceptance Gate, Acceptance Gate, Acceptance Gate, Acceptance Gate, Explicit Phase 4 Exclusions (Out of Scope for Phase 3), Functional Requirements, Functional Requirements (+11 more)

### Community 85 - "_bench"
Cohesion: 0.18
Nodes (4): _run(), fake_alert(), _run(), _make_temp_config()

### Community 86 - "test_watchdog_run_kills_orphan_on_cancel_passes_env_file_and_stays_under_25mb"
Cohesion: 0.20
Nodes (3): test_cli_watchdog_subcommand_invokes_supervisor(), test_kill_proc_tree_terminates_then_force_kills_survivors(), test_process_tree_rss_mb_aggregates_and_handles_exited()

### Community 88 - "load_config"
Cohesion: 0.06
Nodes (17): ConfigError, load_config(), _parse_bool(), _parse_float(), _parse_int(), SecurityPolicyError, SushiMode, test_bedrock_ergo_disabled_by_default_and_validates_bounds() (+9 more)

### Community 89 - ".close"
Cohesion: 0.14
Nodes (4): test_stream_chat_turn_uses_fast_path_before_llm(), test_pwa_sleep_banner_sse_fallback_and_sw_exclusions(), test_local_mode_never_creates_wake_drain_worker(), test_memory_relay_event_idempotency()

### Community 91 - "test_antigravity_bridge_single_flight_safety_gate_and_verification_pipeline"
Cohesion: 0.40
Nodes (3): test_bridge_resumes_conversation_with_tail_logs_extracts_usage_and_trips_3_strike(), fake_exec(), tracked_exec()

### Community 92 - "test_double_clap_dsp_positive_negative_and_cooldown"
Cohesion: 0.24
Nodes (6): _make_clap_impulse(), _pcm_to_wav_bytes(), _silence(), _sustained_speech(), test_double_clap_dsp_positive_negative_and_cooldown(), test_silero_vad_onnx_gating_and_in_memory_wav()

### Community 94 - "antigravity.py"
Cohesion: 0.12
Nodes (20): _consume_line(), _pump_stderr(), _pump_stdout(), _record_denial(), _as_nonneg_int(), _bound_event_value(), _extract_conversation_id(), _extract_event_denials() (+12 more)

### Community 95 - "test_bridge_lock_timeout_race_aclose_order_and_backend_headroom_serialization"
Cohesion: 0.20
Nodes (6): 15. Phase 3 Gate 5A/5B (Antigravity Bridge & Verification Hardening), test_agy_duration_prompt_binding_cwd_hijack_and_cmd_block(), fake_exec(), test_bridge_lock_timeout_race_aclose_order_and_backend_headroom_serialization(), execute(), slow_exec()

### Community 98 - "test_watchdog_bounded_backoff_and_crash_loop_circuit_breaker"
Cohesion: 0.18
Nodes (5): _make_config(), test_watchdog_bounded_backoff_and_crash_loop_circuit_breaker(), test_watchdog_cli_main_and_keyboard_interrupt(), test_watchdog_soft_reap_and_two_sample_hard_kill_hysteresis(), _fake_alert()

### Community 99 - "CdpWebSocketProtocol"
Cohesion: 0.22
Nodes (4): _bound_interactive_items(), _exec(), CdpWebSocketProtocol, _is_symlink_or_junction()

### Community 100 - "Project Sushi (`sushi`) — Lessons Learned & Pitfall Guardrails"
Cohesion: 0.20
Nodes (10): 12. Phase 3 Gate 4A (4-Stage Cross-Model Verification Loop), 13. Phase 3 Gate 4B (Antigravity CLI Bridge & Verification Gate), 1. `sushi-v1-archive` Architectural & Code Pitfalls (DO NOT REPEAT), 2. Retired / Banned Late-2026 LLM Endpoints (HARD REJECT), 3. Workspace & Tooling Notes, 4. Phase 1A Gate 5 (ACR Security & Mobile PWA Guardrails), 7. Phase 1B Gate 5–6 (Live Cloudflare Worker, Tailscale Funnel & Sleep/Wake Findings), 8. Phase 2 Gate 3 (Windows Body & Voice Engineering Review Guardrails) (+2 more)

### Community 101 - "Project Sushi (`sushi`) — Implementation Progress"
Cohesion: 0.17
Nodes (8): Phase 0 — Greenfield Setup & Persistent Environment (`[x]` Complete), Phase 1A — All-Local Core + Installable Sushi PWA (`[x]` Complete), Phase 4 — Hardening, BYO Linux Split Bundle & 72h Soak Test (`[ ]` Pending), Post-Core Polish Backlog (Deferred Until After Core Agent Phases), Project Sushi (`sushi`) — Implementation Progress, Key Documents, Project Sushi (`sushi`), Quick Start

### Community 102 - "FastPathRouter"
Cohesion: 0.13
Nodes (12): _bench(), FastPathRouter, OSHandlers, _make_memory(), test_fast_path_1000_query_p99_under_50ms(), test_fast_path_ambiguous_natural_delete_and_extensionless_workspace_targets(), test_fast_path_green_intents_and_timers(), test_fast_path_natural_workspace_delete_phrases_route_to_red_gate() (+4 more)

### Community 103 - "block_secrets.py"
Cohesion: 0.29
Nodes (3): _collect_strings(), _find_secret_violation(), main()

### Community 106 - "audit_harness_budget.py"
Cohesion: 0.36
Nodes (3): _estimate_tokens(), main(), _parse_frontmatter()

### Community 109 - ".build_prompt_context"
Cohesion: 0.18
Nodes (4): Wave 3 — Phase 1A/1B & Phase 2 Retrofit (`[x]` Complete), compact_retry_traces(), compact_tool_output(), test_prompt_cache_static_prefix_byte_identical_across_turns()

### Community 110 - "test_agy_cli_backend_timeout_and_cancellation_kill_process_tree"
Cohesion: 0.25
Nodes (4): test_agy_cli_backend_timeout_and_cancellation_kill_process_tree(), communicate(), slow_exec(), communicate()

### Community 112 - "8. Phase 1B Cloudflare Hybrid Relay Contracts (`SUSHI_MODE=hybrid`)"
Cohesion: 0.29
Nodes (7): 8. Phase 1B Cloudflare Hybrid Relay Contracts (`SUSHI_MODE=hybrid`), Local FastAPI Hybrid Additions (`src/sushi/relay/`), Origin Auth Header Signing (`SUSHI_RELAY_SECRET`), PWA Offline/Sleep & Queued-Message Indicators (`src/sushi/server/static/`), `relay/` TypeScript Cloudflare Worker Structure (Free Tier Only), Worker D1 Schema (`relay/schema.sql`), Worker Endpoints & Request/Response Contracts

### Community 114 - "send_urgent_alert"
Cohesion: 0.14
Nodes (5): AlertSkipped, send_urgent_alert(), test_configured_ntfy_sends_priority_5_and_optional_click_url(), test_ntfy_http_or_network_failure_raises_delivery_error(), test_unset_ntfy_topic_logs_warning_and_returns_skipped()

### Community 116 - "proxy.ts"
Cohesion: 0.48
Nodes (6): buildUpstreamHeaders(), FORWARDED_HTTP_HEADERS, FORWARDED_WS_HEADERS, getNormalizedTailscaleOrigin(), proxyToLaptop(), proxyWebSocketToLaptop()

### Community 120 - "SafetyGate"
Cohesion: 0.09
Nodes (17): Engineering Principles, Exact Commands, Locked Non-Negotiable Invariants, Project Sushi (`sushi`) — Master Agent Rules, Core LLM Router, Memory & PWA Server Rules, ADR 007: Generalized 4-Stage Cross-Model Verification Loop & Antigravity Bridge, Consequences & Hard Invariants, Considered Alternatives (+9 more)

### Community 121 - "VerificationPipeline"
Cohesion: 0.15
Nodes (8): VerificationResult, AttemptFeedback, _emit_async(), _invoke_action(), VerificationPipeline, verify_and_repair(), Slice 3 — Stage 4 Circuit Breaker, Bounded Repair & Selective Server Integration, test_pipeline_bounded_repair_succeeds_on_attempt_2()

### Community 123 - "extract_client_ip"
Cohesion: 0.22
Nodes (4): auth_login(), _read_json_payload(), extract_client_ip(), is_https_connection()

### Community 124 - "ToolSchema"
Cohesion: 0.22
Nodes (4): discover_tools(), get_baseline_tools(), ToolSchema, test_deferred_tool_discovery_lean_baseline_and_readonly_priority()

### Community 126 - "Headless Batch Loop"
Cohesion: 0.50
Nodes (3): Headless Batch Loop, Mandatory 1-Target Dry-Run First, Required Architecture

### Community 127 - "vertical-slice-build/SKILL.md"
Cohesion: 0.50
Nodes (3): Phase 1 — Clarify & Freeze Scope, Phase 2 — Define 1–4 Ordered Vertical Slices, Phase 3 — Execute One Slice at a Time

### Community 131 - "test_antigravity_bridge_single_flight_safety_gate_and_verification_pipeline"
Cohesion: 0.12
Nodes (8): test_antigravity_bridge_bounded_repair_and_explicit_path_errors(), execute(), test_antigravity_bridge_effective_tier_and_safe_generator_model_name(), execute(), test_antigravity_bridge_single_flight_safety_gate_and_verification_pipeline(), critic_handler(), execute(), fake_git()

### Community 135 - "test_ergo_capability_guard_blocks_vision_and_audio_requests"
Cohesion: 0.25
Nodes (4): get_provider_capabilities(), _is_excluded(), ProviderCapabilities, test_ergo_capability_guard_blocks_vision_and_audio_requests()

### Community 139 - "Project Sushi (`sushi`) — Master Agent Rules"
Cohesion: 0.40
Nodes (4): Engineering Principles, Exact Commands, Locked Non-Negotiable Invariants, Project Sushi (`sushi`) — Master Agent Rules

### Community 140 - "Windows Interactive Session 1 Body & Voice Rules"
Cohesion: 0.40
Nodes (3): Windows Interactive Session 1 Body & Voice Rules, 10. Phase 2 Gate 5 (ACR Security, Win64 ABI, AnyIO & Watchdog Guardrails), __getattr__()

## Knowledge Gaps
- **1 isolated node(s):** `sushi`
  These have ≤1 connection - possible missing edges or undocumented components. (Counts symbols only; 1107 node(s) total have ≤1 connection when file, concept and rationale nodes are included.)
- **36 thin communities (<3 nodes) omitted from report** — run `graphify query` to explore isolated nodes.

## Suggested Questions
_Questions this graph is uniquely positioned to answer:_

- **Why does `SushiConfig` connect `SushiConfig` to `app.py`, `create_app`, `verification/models.py`, `test_ergo_capability_guard_blocks_vision_and_audio_requests`, `ChatMessage`, `.__init__`, `_make_test_app`, `.complete`, `LLMRouter`, `pipeline.py`, `safety.py`, `_make_config`, `CrossModelCritic`, `verify_phase2.py`, `WatchdogSupervisor`, `BrowserHarness`, `test_ergo_quota_guards_large_prompt_concurrent_burst_usage_and_stream_abort`, `test_cua_mcp.py`, `CuaMcpBridge`, `test_voice_wake_edge_cases_handy_win32_sendinput_and_ort`, `test_verification_pipeline.py`, `json`, `ChatMessage`, `SafetyTier`, `McpSessionProtocol`, `test_wispr_groq_fallback_and_banned_model_rejection`, `test_real_mic_dsp_thresholds_sample_rate_resample_wake_worker_and_mic_test`, `wispr_bridge.py`, `bridge/__init__.py`, `pytest`, `_bench`, `test_watchdog_run_kills_orphan_on_cancel_passes_env_file_and_stays_under_25mb`, `load_config`, `.close`, `test_voice_wake_worker_dispatches_wispr_and_groq_vad_paths`, `antigravity.py`, `test_wispr_hotkey_releases_modifiers_and_routes_fast_path`, `test_watchdog_bounded_backoff_and_crash_loop_circuit_breaker`, `CdpWebSocketProtocol`, `send_urgent_alert`, `DictationResult`, `SafetyGate`, `VerificationPipeline`?**
  _High betweenness centrality (0.136) - this node is a cross-community bridge._
- **Are the 73 inferred relationships involving `SushiConfig` (e.g. with `_run()` and `_run_voice()`) actually correct?**
  _`SushiConfig` has 73 INFERRED edges - model-reasoned connections that need verification._
- **What connects `sushi` to the rest of the system?**
  _1 weakly-connected nodes found - possible documentation gaps or missing edges._
- **Should `app.py` be split into smaller, more focused modules?**
  _Cohesion score 0.1323529411764706 - nodes in this community are weakly interconnected._
- **Why does `MemoryStore` connect `MemoryStore` to `app.py`, `create_app`, `Project Sushi (`sushi`) — System Architecture & Design`, `test_antigravity_bridge_single_flight_safety_gate_and_verification_pipeline`, `verification/models.py`, `Windows Interactive Session 1 Body & Voice Rules`, `_make_test_app`, `pipeline.py`, `safety.py`, `classify_delegation_tier`, `_make_config`, `ExecutionRequest`, `test_cua_mcp.py`, `WakeDrainWorker`, `memory.py`, `SushiConfig`, `test_verification_pipeline.py`, `json`, `ChatMessage`, `test_wispr_groq_fallback_and_banned_model_rejection`, `test_memory.py`, `pytest`, `_bench`, `.close`, `test_antigravity_bridge_single_flight_safety_gate_and_verification_pipeline`, `test_bridge_lock_timeout_race_aclose_order_and_backend_headroom_serialization`, `FastPathRouter`, `test_agy_stream_oom_cap_large_ndjson_line_and_lifespan_cleanup`, `.build_prompt_context`, `8. Phase 1B Cloudflare Hybrid Relay Contracts (`SUSHI_MODE=hybrid`)`, `test_agy_cli_backend_detects_headless_soft_denial_on_exit_zero`, `SafetyGate`, `VerificationPipeline`?**
  _High betweenness centrality (0.106) - this node is a cross-community bridge._
- **Are the 43 inferred relationships involving `MemoryStore` (e.g. with `Local FastAPI Hybrid Additions (`src/sushi/relay/`)` and `SQLite Audit Table, WebSocket Event & `.env.example` Additions`) actually correct?**
  _`MemoryStore` has 43 INFERRED edges - model-reasoned connections that need verification._
- **Should `create_app` be split into smaller, more focused modules?**
  _Cohesion score 0.12315270935960591 - nodes in this community are weakly interconnected._