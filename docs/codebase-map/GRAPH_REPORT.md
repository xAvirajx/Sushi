# Graph Report - Sushi V2  (2026-12-02)

## Corpus Check
- 123 files · ~116,554 words
- Verdict: corpus is large enough that graph structure adds value.
- Unclassified: 10 file(s) not represented in the graph (top: (none) 6, .example 1, .template 1)

## Summary
- 2429 nodes · 5832 edges · 144 communities (106 shown, 38 thin omitted)
- Extraction: 81% EXTRACTED · 19% INFERRED · 0% AMBIGUOUS · INFERRED: 1134 edges (avg confidence: 0.91)
- Token cost: 0 input · 0 output

## Graph Freshness
- Built from commit: `67f7a9ed`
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
- `speckit-analyze` & `gstack-plan-eng-review` Audit Findings (Baked Into Slices)
- manifest.json
- FastPathError
- pipeline.py
- Sushi (`SOUL.md`)
- sw.js
- safety.py
- relay.test.ts
- MockD1PreparedStatement
- body/__init__.py
- classify_delegation_tier
- start_tunnel.py
- BackendExecutionResult
- package.json
- index.ts
- compilerOptions
- CrossModelCritic
- ._call_once
- sys
- OriginAuthMiddleware
- verify_phase2.py
- WatchdogSupervisor
- BrowserHarness
- WatchdogCapExceededError
- clap_vad.py
- ADR 006: Local Windows Session 1 Body, Execution Broker, Watchdog & Voice Wake
- ExecutionRequest
- test_ergo_quota_guards_large_prompt_concurrent_burst_usage_and_stream_abort
- test_cua_mcp.py
- Phase 1B Deployment Guide — Forever-Free 24/7 Cloudflare Hybrid Relay (`SUSHI_MODE=hybrid`)
- WakeDrainWorker
- load_config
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
- BrowserHarness
- DelegationRequest
- McpSessionProtocol
- main
- ApprovalRecord
- test_win64_sendinput_struct_size_handy_config_vad_float32_and_mic_reconnect
- Core Principles
- argparse
- json
- CuaMcpBridge
- CapturePillProtocol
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
- test_config.py
- .close
- test_antigravity_bridge_single_flight_safety_gate_and_verification_pipeline
- test_voice_wake.py
- .build_prompt_context
- antigravity.py
- test_bridge_lock_timeout_race_aclose_order_and_backend_headroom_serialization
- test_agy_cli_backend_plain_stdout_denial_usage_metadata_and_wedged_stdin_timeout
- .execute
- test_watchdog_bounded_backoff_and_crash_loop_circuit_breaker
- CdpWebSocketProtocol
- Project Sushi (`sushi`) — Lessons Learned & Pitfall Guardrails
- README.md
- SafetyGate
- AlertDeliveryError
- test_download_silero_vad_enforces_expected_sha256
- test_agy_stream_oom_cap_large_ndjson_line_and_lifespan_cleanup
- audit_harness_budget.py
- VerificationError
- RouterExhaustedError
- StoredMessage
- test_agy_cli_backend_timeout_and_cancellation_kill_process_tree
- test_agy_stream_bounds_summary_events_and_cancels_sibling_pump_on_overflow
- 8. Phase 1B Cloudflare Hybrid Relay Contracts (`SUSHI_MODE=hybrid`)
- test_agy_cli_backend_detects_headless_soft_denial_on_exit_zero
- send_urgent_alert
- test_agy_cli_backend_handles_stdin_oserror_on_early_exit_and_oversized_json_retry
- proxy.ts
- websocket_endpoint
- test_cua_mcp_stdio_session_and_convenience_methods
- WisprBridge
- Project Sushi (`sushi`) — Master Agent Rules
- VerificationPipeline
- test_cua_mcp_cross_task_reap_uses_same_owner_task_and_evicts_broken
- extract_client_ip
- ToolSchema
- test_wake_drain_strict_fifo_commit_before_ack_and_flaky_ack_idempotency
- Headless Batch Loop
- vertical-slice-build/SKILL.md
- Phase 3 — Generalized 4-Stage Verification Loop & Antigravity Bridge (`[x]` Complete)
- Harness Ablation Audit
- hooks/README.md
- test_antigravity_bridge_single_flight_safety_gate_and_verification_pipeline
- SushiMode
- test_browser_harness_dead_ws_recovery_timeout_and_loopback_validation
- 7. Phase 1A PWA Server, WebSocket Envelope, Urgent Alerts & Tunnel Contracts
- ChatMessage
- Project Sushi (`sushi`) — Combined Delta Pass → Wave 4 Session Handoff
- Project Sushi (`sushi`) — Implementation Progress
- DelegationMode
- Phase 2 — Local Windows Body, Wake/Wispr & 4-Tier GUI Pyramid (`[x]` Complete)
- _handler
- _read_json_payload
- test_smoke.py

## God Nodes (most connected - your core abstractions)
1. `SushiConfig` - 100 edges
2. `MemoryStore` - 96 edges
3. `SafetyGate` - 94 edges
4. `LLMRouter` - 84 edges
5. `create_app()` - 76 edges
6. `SafetyTier` - 63 edges
7. `BrowserHarness` - 43 edges
8. `ChatMessage` - 42 edges
9. `FastPathRouter` - 39 edges
10. `load_config()` - 35 edges

## Surprising Connections (you probably didn't know these)
- `SQLite Audit Table, WebSocket Event & `.env.example` Additions` --references--> `MemoryStore`  [INFERRED]
  design.md → src/sushi/core/memory.py
- `4. Verified Late-2026 Free LLM Fallback Router (`src/sushi/core/router.py`)` --references--> `RouterExhaustedError`  [INFERRED]
  design.md → src/sushi/core/router.py
- `7. Phase 1B Gate 5–6 (Live Cloudflare Worker, Tailscale Funnel & Sleep/Wake Findings)` --references--> `WakeDrainWorker`  [INFERRED]
  lessons.md → src/sushi/relay/wake_drain.py
- `Locked Non-Negotiable Invariants` --references--> `SafetyGate`  [INFERRED]
  AGENTS.md → src/sushi/body/safety.py
- `Locked Non-Negotiable Invariants` --references--> `SafetyGate`  [INFERRED]
  CLAUDE.md → src/sushi/body/safety.py

## Import Cycles
- None detected.

## Communities (144 total, 38 thin omitted)

### Community 0 - "app.py"
Cohesion: 0.12
Nodes (6): ApprovalDecisionPayload, ChatPayload, LoginPayload, _derive_signing_key(), sign_session_token(), verify_session_token()

### Community 1 - "create_app"
Cohesion: 0.11
Nodes (12): 11. Phase 2 Gate 6 (Live Windows Session 1 Smoke Hotfixes), create_app(), auth_me(), chat_sse(), event_stream(), _parse_profile(), _require_cookie_auth(), _stream_chat_turn() (+4 more)

### Community 2 - "Project Sushi (`sushi`) — System Architecture & Design"
Cohesion: 0.14
Nodes (14): 10. Phase 3 Verification Pipeline & Antigravity Bridge Contracts, 1. Portable Deployment Modes (`SUSHI_MODE`), 2. 4-Tier Execution Pyramid (Windows Interactive Session 1), 3. Hands-Free Wake & Voice Input, 4-Stage Pipeline & Antigravity Bridge Sequence, 4-Stage Verification Pipeline, 4. Verified Late-2026 Free LLM Fallback Router (`src/sushi/core/router.py`), 5. 3-Tier SQLite WAL+FTS5 + Markdown Memory (`src/sushi/core/memory.py`) (+6 more)

### Community 3 - "time"
Cohesion: 0.11
Nodes (20): _check_banned_models(), _check_live_server_and_rss(), main(), _measure_process_tree_rss_mb(), _pick_port(), _run_cmd(), _assert_rss_within_budget(), _check_hybrid_e2e_wake_drain_and_rss() (+12 more)

### Community 4 - "verification/models.py"
Cohesion: 0.17
Nodes (9): BannedModelError, _has_non_empty_evidence(), _matches_expected_type(), _matches_json_type(), run_deterministic_checks(), _validate_schema(), DeterministicCheckResult, test_validate_model_allowed_rejects_banned_provider() (+1 more)

### Community 7 - "auth.ts"
Cohesion: 0.14
Nodes (26): buildSessionCookie(), checkEdgeRateLimit(), constantTimeEqual(), encoder, extractClientIp(), importSessionHmacKey(), isHttpsRequest(), LOCKOUT_SECONDS (+18 more)

### Community 8 - "ChatMessage"
Cohesion: 0.08
Nodes (13): _make_config(), test_429_triggers_immediate_failover_and_60s_cooldown(), test_5xx_performs_one_jittered_retry_before_failover(), fake_sleep(), test_critic_profile_excludes_gemini_family(), test_ergo_disabled_by_default_preserves_zero_cost_mode(), test_ergo_enabled_routes_to_bedrock_openai_v1_with_low_reasoning_and_token_cap(), test_exhausted_providers_raises_structured_error() (+5 more)

### Community 13 - "safety.py"
Cohesion: 0.09
Nodes (18): Typed Interfaces & Error Codes, Functional Requirements, _all_arg_strings(), ApprovalDeniedError, ApprovalRequiredError, ApprovalTimeoutError, _arg_text(), _check_protected_parts() (+10 more)

### Community 16 - "safety_guard.py"
Cohesion: 0.19
Nodes (12): Antigravity Bridge & 4-Stage Verification Rules, _check_segment_hygiene(), _decode_c_escaped_git_path(), _default_git_runner(), _is_junction(), _is_unc_or_device_path(), _normalize_porcelain_entry(), _parse_porcelain_paths() (+4 more)

### Community 17 - "Project Sushi (`Sushi`) — Session Summary & Execution Roadmap"
Cohesion: 0.20
Nodes (9): 1. Core Architectural Decisions, 2. Completed vs. Current State, 3. `.env` Setup Checklist (`D:\Sushi V2\.env`), 4. Next Steps Execution Sequence, 5. Standard Cross-Chat Handoff Snippets, Project Sushi (`Sushi`) — Session Summary & Execution Roadmap, Step 1: Build Phase 1A in a Fresh Antigravity Chat, Step 2: Launch & Install Sushi on Your Phone (+1 more)

### Community 19 - "app.js"
Cohesion: 0.09
Nodes (27): appendMessage(), approvalsTray, appView, audioChunks, chatFeed, checkRelayHealth(), composerForm, connectWebSocket() (+19 more)

### Community 20 - "_make_test_app"
Cohesion: 0.10
Nodes (11): _make_test_app(), test_cookie_authenticated_ws_and_http_approvals(), test_health_and_pwa_static_shell(), test_login_cookie_attributes_and_ip_lockout(), test_pwa_png_icons_safe_area_and_mobile_js_guards(), test_voice_rejects_unauthenticated_before_reading_multipart(), test_voice_upload_requires_auth_enforces_10mb_and_forwards_to_groq(), test_websocket_query_secret_rejected_and_streaming_plus_red_cards_work() (+3 more)

### Community 22 - ".complete"
Cohesion: 0.12
Nodes (6): _run_live_smoke(), _profile_timeout(), ProviderFailure, RouterResponse, StreamChunk, TaskProfile

### Community 23 - "LLMRouter"
Cohesion: 0.16
Nodes (5): _Candidate, _openai_endpoint(), RouterError, test_ergo_blocks_embedded_multimodal_payloads_and_guards_build_request(), test_ergo_build_request_rejects_effort_none_defensively()

### Community 24 - "`speckit-analyze` & `gstack-plan-eng-review` Audit Findings (Baked Into Slices)"
Cohesion: 0.50
Nodes (4): Architecture & Dependency DAG (Zero Cycles), Phase 3 Implementation Plan — Generalized 4-Stage Cross-Model Verification Loop & Antigravity Bridge, `speckit-analyze` & `gstack-plan-eng-review` Audit Findings (Baked Into Slices), Vertical Slices & RAM Impact Summary

### Community 25 - "manifest.json"
Cohesion: 0.20
Nodes (9): background_color, description, display, icons, name, scope, short_name, start_url (+1 more)

### Community 27 - "pipeline.py"
Cohesion: 0.12
Nodes (14): _parse_critic_verdict(), _fail_closed(), _strip_optional_json_fence(), capture_evidence(), compute_file_sha256(), compute_paths_sha256(), evidence_digest(), render_sandboxed_evidence() (+6 more)

### Community 30 - "safety.py"
Cohesion: 0.07
Nodes (9): _default_http_client_factory(), _default_ws_factory(), main(), run_watchdog_cli(), _default_http_client_factory(), _default_is_wispr_running(), _HARDWAREINPUT, _MOUSEINPUT (+1 more)

### Community 31 - "relay.test.ts"
Cohesion: 0.13
Nodes (19): ORIGIN_SIGNATURE_HEADER, ORIGIN_TIMESTAMP_HEADER, worker, BANNED_MODEL_PATTERNS, BANNED_PROVIDERS, BannedModelError, extractGeminiText(), extractOpenAIText() (+11 more)

### Community 32 - "MockD1PreparedStatement"
Cohesion: 0.17
Nodes (3): 6. Phase 1B Gate 4 (Cloudflare Worker & Hybrid Relay Implementation Notes), MockD1Database, MockD1PreparedStatement

### Community 33 - "body/__init__.py"
Cohesion: 0.07
Nodes (30): Complete Execution Safety Tier Matrix, _default_battery(), create_workspace_item(), _default_activate_hwnd(), _default_enum_windows(), _default_pycaw_endpoint(), _default_read_clipboard(), _default_write_clipboard() (+22 more)

### Community 34 - "classify_delegation_tier"
Cohesion: 0.08
Nodes (18): classify_delegation_tier(), _has_meaningful_parts(), _paths_overlap(), validate_delegation_flags(), _validate_flag_value(), test_case_insensitive_protected_paths_nt_prefix_and_symlink_workspace_root(), test_classify_delegation_tier_blocks_forbidden_auto_and_skip_permission_flags(), test_classify_delegation_tier_escalates_protected_paths_and_dirty_git_to_red() (+10 more)

### Community 35 - "start_tunnel.py"
Cohesion: 0.07
Nodes (16): extract_tailscale_https_url(), extract_trycloudflare_url(), _load_env_hint(), main(), _print_banner(), _probe_tailscale(), render_qr_ascii(), select_provider() (+8 more)

### Community 36 - "BackendExecutionResult"
Cohesion: 0.33
Nodes (3): BackendExecutionResult, test_antigravity_backend_protocol_supports_sdk_dropin_and_no_runtime_asserts(), execute()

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
Cohesion: 0.08
Nodes (17): Project Sushi (`sushi`) — Canonical Glossary, SafetyTier, validate_model_allowed(), CrossModelCritic, CriticUnavailableError, Part A — 4-Stage Cross-Model Verification Loop (Gate 4A / Chat 2: Slices 1–3), Slice 2 — Stage 2 Deterministic Checks & Stage 3 Cross-Model ACR Critic, _make_config() (+9 more)

### Community 41 - "._call_once"
Cohesion: 0.22
Nodes (7): _CandidateAttemptError, _content_char_len(), _extract_bedrock_tokens(), _extract_gemini_text(), _extract_openai_text(), _extract_sse_delta(), _safe_nonneg_int()

### Community 42 - "sys"
Cohesion: 0.11
Nodes (7): main(), find_graphify_executable(), main(), update_graph(), test_install_session1_task_ps1_dry_run(), test_verify_phase2_offline_checks_pass(), test_verify_phase3_offline_checks_pass()

### Community 44 - "verify_phase2.py"
Cohesion: 0.10
Nodes (23): 14. Phase 3 Gate 5 (ACR Hardening & Verification Lessons), _check_fast_path_benchmark(), _check_integrated_live_rss_mb(), _check_live_session1_hardware(), _check_no_torch_installed(), _check_session1_installer_dry_run(), _check_watchdog_caps_and_circuit(), main() (+15 more)

### Community 45 - "WatchdogSupervisor"
Cohesion: 0.17
Nodes (4): _run(), WatchdogSnapshot, WatchdogState, WatchdogSupervisor

### Community 46 - "BrowserHarness"
Cohesion: 0.13
Nodes (5): _exec(), _exec(), _exec(), _exec(), ExecutionResult

### Community 48 - "clap_vad.py"
Cohesion: 0.10
Nodes (10): _check_voice_wake_pipeline(), BlockTelemetry, iter_microphone_blocks(), pcm_to_wav_bytes(), _resample_mono_int16(), run_mic_diagnostic(), select_input_stream_params(), SileroVadGate (+2 more)

### Community 49 - "ADR 006: Local Windows Session 1 Body, Execution Broker, Watchdog & Voice Wake"
Cohesion: 0.50
Nodes (3): ADR 006: Local Windows Session 1 Body, Execution Broker, Watchdog & Voice Wake, Consequences, Decision

### Community 50 - "ExecutionRequest"
Cohesion: 0.06
Nodes (15): _make_memory(), test_config_loads_phase2_aliases_and_rejects_excess_watchdog_hard_mb(), test_default_pycaw_endpoint_handles_mta_changed_mode(), test_memory_expire_approval_and_audit_and_listener(), test_os_primitives_blocks_cwd_binary_hijack_and_com_release_order(), test_os_primitives_blocks_ntfs_junction_and_expanded_sensitive_paths(), test_os_primitives_run_shell_command_mocked_and_errors(), test_safety_gate_blocks_relative_traversal_protected_paths_and_unknown_tier0() (+7 more)

### Community 52 - "test_cua_mcp.py"
Cohesion: 0.16
Nodes (7): _FakeMcpSession, _make_memory(), test_cua_mcp_lazy_spawn_fallback_and_idle_reap(), _session_factory(), test_cua_mcp_missing_binary_and_session0_raise_bridge_unavailable(), test_cua_mcp_safety_gate_amber_abort_and_red_fail_closed(), _session_factory()

### Community 53 - "Phase 1B Deployment Guide — Forever-Free 24/7 Cloudflare Hybrid Relay (`SUSHI_MODE=hybrid`)"
Cohesion: 0.29
Nodes (6): 1. Prerequisites, 2. Provision Cloudflare D1 & Worker (`relay/`), 3. Set Worker Secrets (NEVER in `wrangler.toml`), 4. Configure Local Laptop (`.env`) & Tailscale Funnel, 5. Verification Checklist, Phase 1B Deployment Guide — Forever-Free 24/7 Cloudflare Hybrid Relay (`SUSHI_MODE=hybrid`)

### Community 54 - "WakeDrainWorker"
Cohesion: 0.07
Nodes (9): Cloudflare Hybrid Relay & Messaging Channel Rules, Phase 1B — Cloudflare Worker 24/7 Hybrid Relay (`SUSHI_MODE=hybrid`) (`[x]` Complete), 5. Phase 1B Gate 3 (Hybrid Relay Engineering Review Guardrails), RelayClient, RelayClientError, RelayQueueItem, OriginAuthMiddleware, WakeDrainWorker (+1 more)

### Community 55 - "load_config"
Cohesion: 0.11
Nodes (6): ConfigError, load_config(), _parse_bool(), _parse_float(), _parse_int(), SecurityPolicyError

### Community 57 - "memory.py"
Cohesion: 0.13
Nodes (5): ApprovalError, _format_iso(), MemoryErrorBase, _parse_iso(), _utc_now()

### Community 58 - "SushiConfig"
Cohesion: 0.12
Nodes (14): SushiConfig, _FakeCdpWebSocket, _make_memory(), _mock_cdp_transport(), test_browser_harness_attach_only_cdp_operations(), test_browser_harness_bounded_headless_headroom_and_cleanup(), test_browser_harness_dom_text_version_fallback_and_reap(), test_browser_harness_file_backed_dom_snapshot_and_cleanup() (+6 more)

### Community 60 - "AudioDeviceUnavailableError"
Cohesion: 0.18
Nodes (3): AudioDeviceUnavailableError, _create_ort_session(), OrtSessionProtocol

### Community 62 - "fast_path.py"
Cohesion: 0.10
Nodes (10): 9. Phase 2 Local Windows Body, Safety Gate, Watchdog & Voice Contracts, Double-Clap DSP, Silero VAD & Voice Handoff (`src/sushi/voice/`), Module Boundaries (`src/sushi/body/` & `src/sushi/voice/`), Phase 2 Environment Variables (`.env.example`), Watchdog State Machine (`src/sushi/body/watchdog.py`), FastPathResult, _compute(), _format_number() (+2 more)

### Community 63 - "test_verification_pipeline.py"
Cohesion: 0.08
Nodes (20): AlertSent, LLMRouter, AttemptFeedback, _make_config(), test_fast_path_bypasses_verification_and_p99_stays_under_50ms(), handler(), test_pipeline_bounded_repair_succeeds_on_attempt_2(), critic_handler() (+12 more)

### Community 64 - "VoiceWakeWorker"
Cohesion: 0.21
Nodes (3): VoiceWakeWorker, _dispatch(), _spawn()

### Community 65 - "json"
Cohesion: 0.13
Nodes (8): _make_hybrid_test_app(), test_hybrid_health_requires_origin_auth_and_reports_laptop_online(), test_hybrid_mode_requires_relay_secret_and_https_or_loopback_url(), test_hybrid_origin_middleware_blocks_missing_invalid_and_stale_signatures(), test_hybrid_signed_http_sse_chat_voice_and_ws_proxy_succeed(), test_local_mode_disables_docs_and_checks_auth_before_json_parse(), test_local_mode_does_not_require_origin_headers(), test_local_mode_loads_with_empty_hybrid_fields()

### Community 66 - "BrowserHarness"
Cohesion: 0.15
Nodes (4): 8. Phase 2 Gate 3 (Windows Body & Voice Engineering Review Guardrails), BrowserCdpUnreachableError, BrowserHarness, reap_idle()

### Community 67 - "DelegationRequest"
Cohesion: 0.14
Nodes (7): AntigravityBridge, _verify_attempt(), DelegationRequest, capture_git_diff_stat(), is_protected_path(), isolate_dirty_paths(), test_is_protected_path_catches_windows_ads_trailing_dots_and_env_variants()

### Community 68 - "McpSessionProtocol"
Cohesion: 0.13
Nodes (4): BridgeUnavailableError, _default_session_factory(), McpSessionProtocol, _StdioMcpSession

### Community 69 - "main"
Cohesion: 0.12
Nodes (5): _build_parser(), main(), _run_server(), test_cli_start_invokes_server_runner_on_loopback(), test_cli_status_prints_summary()

### Community 72 - "Core Principles"
Cohesion: 0.15
Nodes (12): Core Principles, Development Workflow & Quality Gates, Governance, I. Forever-Free, Open-Source Portability (NON-NEGOTIABLE), II. Low-RAM Discipline (`<= 384 MB` Target / `500 MB` Hard Cap), III. Windows Interactive Session 1 Execution, IV. Tiered Permission Gates & Locked Security Defaults, Project Sushi Constitution (+4 more)

### Community 73 - "argparse"
Cohesion: 0.16
Nodes (5): download_silero_vad(), main(), main(), _parse_command(), _run_step()

### Community 74 - "json"
Cohesion: 0.10
Nodes (22): _collect_strings(), _find_secret_violation(), main(), _normalize_repo_rel_parts(), _extract_file_path(), _walk(), _run_hook(), test_audit_harness_budget_passes_and_validates_skills() (+14 more)

### Community 75 - "CuaMcpBridge"
Cohesion: 0.20
Nodes (3): _ActiveBridge, CuaMcpBridge, reap_idle()

### Community 76 - "CapturePillProtocol"
Cohesion: 0.13
Nodes (3): CapturePillProtocol, _default_pill_factory(), _EphemeralTkCapturePill

### Community 77 - "_FakeProcess"
Cohesion: 0.21
Nodes (8): _FakeProcess, fake_exec(), test_agy_cli_backend_pins_model_runs_cached_version_preflight_and_supports_json_schema(), fake_exec(), fake_version_exec(), status_denial_exec(), test_agy_cli_backend_rss_headroom_preflight_blocks_spawn(), fake_exec()

### Community 78 - "queue.ts"
Cohesion: 0.22
Nodes (12): handleRelayQueue(), ackQueueItems(), countPendingQueue(), enqueueOfflineItem(), EnqueueResult, listPendingQueue(), MAX_QUEUE_ITEMS, parseRow() (+4 more)

### Community 79 - "test_antigravity_bridge.py"
Cohesion: 0.17
Nodes (5): test_agy_cli_backend_enforces_api_key_auth_and_scrubs_subprocess_env(), capture_exec(), fail_if_spawned(), test_agy_cli_backend_rejects_invalid_auth_mode_and_redacts_events(), leak_exec()

### Community 80 - "test_memory.py"
Cohesion: 0.15
Nodes (11): _setup_store(), test_compiled_knowledge_tier_is_evidence_gated_deduplicated_and_bounded(), test_context_compaction_bounds_verbose_tool_and_retry_traces(), test_dynamic_context_truncation_keeps_closing_tag_and_compacts_assistant_retries(), test_fts5_bm25_recall_and_12k_prompt_budget(), test_prompt_cache_isolates_mid_history_system_normalizes_compacted_role_and_dynamic_state(), test_prompt_cache_static_prefix_byte_identical_across_turns(), test_tier1_window_prunes_to_20_turns_and_6000_chars() (+3 more)

### Community 81 - "bridge/__init__.py"
Cohesion: 0.10
Nodes (13): _guarded_exec(), BridgeAuthError, BridgeBusyError, BridgeError, BridgeEvent, BridgeSafetyError, BridgeTimeoutError, BridgeUnavailableError (+5 more)

### Community 82 - "pytest"
Cohesion: 0.13
Nodes (9): _setup_memory(), test_config_loads_phase3_agy_fields_and_enforces_verification_bounds(), test_deterministic_checks_fail_on_exit_empty_missing_path_schema_and_banned_model(), test_deterministic_checks_pass_when_exit_paths_schema_and_models_valid(), test_deterministic_checks_supports_union_types_array_items_and_numeric_bounds(), test_evidence_capture_truncates_hashes_and_nonce_sandboxes_injections(), test_memory_verification_runs_table_and_tier3_untouched(), test_render_sandboxed_evidence_sanitizes_file_hashes_keys_and_captured_at() (+1 more)

### Community 83 - "spec.md"
Cohesion: 0.24
Nodes (3): ADR 001: Official Meta WhatsApp Business Cloud API (`hermes whatsapp-cloud`), ADR 004: Installable Sushi PWA Mobile App (Superseding ADR 001 for Phase 1A), ADR 005: Forever-Free Cloudflare Hybrid Relay (`SUSHI_MODE=hybrid`)

### Community 84 - "Project Sushi (`sushi`) — Phased Functional Specification"
Cohesion: 0.15
Nodes (13): Acceptance Gate, Acceptance Gate, Acceptance Gate, Acceptance Gate, Functional Requirements, Functional Requirements, Overview, Phase 0 — Greenfield Setup & Persistent Environment (`COMPLETE`) (+5 more)

### Community 85 - "_bench"
Cohesion: 0.18
Nodes (4): _run(), fake_alert(), _run(), _make_temp_config()

### Community 86 - "test_watchdog_run_kills_orphan_on_cancel_passes_env_file_and_stays_under_25mb"
Cohesion: 0.20
Nodes (3): test_cli_watchdog_subcommand_invokes_supervisor(), test_kill_proc_tree_terminates_then_force_kills_survivors(), test_process_tree_rss_mb_aggregates_and_handles_exited()

### Community 88 - "test_config.py"
Cohesion: 0.15
Nodes (7): test_banned_models_rejected_at_runtime_and_startup(), test_bedrock_ergo_disabled_by_default_and_validates_bounds(), test_cli_rejects_non_loopback_bind_without_explicit_flag(), test_invalid_sushi_mode_raises(), test_locked_security_flags_cannot_be_disabled(), test_ram_ceiling_enforcement(), test_valid_sushi_modes()

### Community 89 - ".close"
Cohesion: 0.08
Nodes (7): test_pwa_sleep_banner_sse_fallback_and_sw_exclusions(), test_server_broadcasts_expired_red_card_and_cancels_timers_on_shutdown(), test_server_gemini_cache_prefix_identical_and_sse_delete_routes_to_red_gate(), test_ws_delete_file_red_approval_card_deny_then_approve_and_pwa_contract(), test_local_mode_never_creates_wake_drain_worker(), test_memory_relay_event_idempotency(), test_wake_drain_exponential_backoff_on_worker_errors()

### Community 91 - "test_antigravity_bridge_single_flight_safety_gate_and_verification_pipeline"
Cohesion: 0.20
Nodes (6): test_antigravity_bridge_single_flight_safety_gate_and_verification_pipeline(), execute(), fake_git(), test_bridge_resumes_conversation_with_tail_logs_extracts_usage_and_trips_3_strike(), fake_exec(), tracked_exec()

### Community 92 - "test_voice_wake.py"
Cohesion: 0.08
Nodes (11): _make_clap_impulse(), _make_memory(), _pcm_to_wav_bytes(), _silence(), _sustained_speech(), test_double_clap_dsp_positive_negative_and_cooldown(), test_real_mic_dsp_thresholds_sample_rate_resample_wake_worker_and_mic_test(), test_silero_vad_onnx_gating_and_in_memory_wav() (+3 more)

### Community 93 - ".build_prompt_context"
Cohesion: 0.19
Nodes (3): _json_default(), KnowledgeNote, _sanitize_fts_query()

### Community 94 - "antigravity.py"
Cohesion: 0.14
Nodes (21): _consume_line(), _pump_stderr(), _pump_stdout(), _record_denial(), _as_nonneg_int(), _bound_event_value(), _extract_conversation_id(), _extract_event_denials() (+13 more)

### Community 95 - "test_bridge_lock_timeout_race_aclose_order_and_backend_headroom_serialization"
Cohesion: 0.20
Nodes (6): 15. Phase 3 Gate 5A/5B (Antigravity Bridge & Verification Hardening), test_agy_duration_prompt_binding_cwd_hijack_and_cmd_block(), fake_exec(), test_bridge_lock_timeout_race_aclose_order_and_backend_headroom_serialization(), execute(), slow_exec()

### Community 96 - "test_agy_cli_backend_plain_stdout_denial_usage_metadata_and_wedged_stdin_timeout"
Cohesion: 0.14
Nodes (4): test_agy_cli_backend_plain_stdout_denial_usage_metadata_and_wedged_stdin_timeout(), __init__(), usage_exec(), __init__()

### Community 97 - ".execute"
Cohesion: 0.11
Nodes (12): Addendum (Gate 5B — Late-2026 Antigravity Hardening & Security Audit), Part B — Antigravity Bridge (`src/sushi/bridge/`), 17. Combined Delta Pass (Harness, Bridge Pipe/Retry & Wave 3 Edge Hardening), AgyCliBackend, _feed_stdin(), AntigravityBackend, create_antigravity_backend(), _redact_secret() (+4 more)

### Community 98 - "test_watchdog_bounded_backoff_and_crash_loop_circuit_breaker"
Cohesion: 0.19
Nodes (5): _make_config(), test_watchdog_bounded_backoff_and_crash_loop_circuit_breaker(), test_watchdog_cli_main_and_keyboard_interrupt(), test_watchdog_soft_reap_and_two_sample_hard_kill_hysteresis(), _fake_alert()

### Community 99 - "CdpWebSocketProtocol"
Cohesion: 0.22
Nodes (4): _bound_interactive_items(), _exec(), CdpWebSocketProtocol, _is_symlink_or_junction()

### Community 100 - "Project Sushi (`sushi`) — Lessons Learned & Pitfall Guardrails"
Cohesion: 0.22
Nodes (9): 12. Phase 3 Gate 4A (4-Stage Cross-Model Verification Loop), 13. Phase 3 Gate 4B (Antigravity CLI Bridge & Verification Gate), 1. `sushi-v1-archive` Architectural & Code Pitfalls (DO NOT REPEAT), 2. Retired / Banned Late-2026 LLM Endpoints (HARD REJECT), 3. Workspace & Tooling Notes, 4. Phase 1A Gate 5 (ACR Security & Mobile PWA Guardrails), 7. Phase 1B Gate 5–6 (Live Cloudflare Worker, Tailscale Funnel & Sleep/Wake Findings), 9. Phase 2 Gate 4B (Cua/MCP, CDP Browser, Voice Wake & Coverage Verification Notes) (+1 more)

### Community 101 - "README.md"
Cohesion: 0.18
Nodes (7): Engineering Principles, Exact Commands, Locked Non-Negotiable Invariants, Project Sushi (`sushi`) — Master Agent Rules, Key Documents, Project Sushi (`sushi`), Quick Start

### Community 102 - "SafetyGate"
Cohesion: 0.07
Nodes (26): Core LLM Router, Memory & PWA Server Rules, ADR 007: Generalized 4-Stage Cross-Model Verification Loop & Antigravity Bridge, Consequences & Hard Invariants, Considered Alternatives, Decision, Part A — Generalized 4-Stage Cross-Model Verification Loop (`src/sushi/verification/`), _bench(), _check_red_tier_fail_closed() (+18 more)

### Community 103 - "AlertDeliveryError"
Cohesion: 0.18
Nodes (7): Phase 1A — All-Local Core + Installable Sushi PWA (`[x]` Complete), Acceptance Gate, Functional Requirements, Phase 1A — All-Local Core + Installable Sushi PWA (`COMPLETE`), AlertDeliveryError, AlertSkipped, _fake_alert()

### Community 105 - "test_agy_stream_oom_cap_large_ndjson_line_and_lifespan_cleanup"
Cohesion: 0.20
Nodes (3): test_agy_stream_oom_cap_large_ndjson_line_and_lifespan_cleanup(), aclose(), hang_exec()

### Community 106 - "audit_harness_budget.py"
Cohesion: 0.36
Nodes (3): _estimate_tokens(), main(), _parse_frontmatter()

### Community 108 - "RouterExhaustedError"
Cohesion: 0.15
Nodes (8): Explicit Phase 4 Exclusions (Out of Scope for Phase 3), Functional Requirements, Non-Functional Requirements & Acceptance Gate, Phase 3 — Generalized 4-Stage Verification Loop & Antigravity Bridge (`IN PROGRESS — SPEC LOCKED`), RouterExhaustedError, Slice 6 — End-to-End Phase 3 Verification Gate & Closure, test_no_keys_configured_raises_structured_error(), test_null_json_fields_do_not_crash_router()

### Community 109 - "StoredMessage"
Cohesion: 0.18
Nodes (4): compact_retry_traces(), compact_tool_output(), StoredMessage, test_compact_retry_traces_collapses_trailing_assistant_retries_after_tool_turn()

### Community 110 - "test_agy_cli_backend_timeout_and_cancellation_kill_process_tree"
Cohesion: 0.18
Nodes (5): test_agy_cli_backend_timeout_and_cancellation_kill_process_tree(), communicate(), slow_exec(), test_agy_cli_backend_validates_strips_extra_args_and_guards_long_prompts(), communicate()

### Community 112 - "8. Phase 1B Cloudflare Hybrid Relay Contracts (`SUSHI_MODE=hybrid`)"
Cohesion: 0.29
Nodes (7): 8. Phase 1B Cloudflare Hybrid Relay Contracts (`SUSHI_MODE=hybrid`), Local FastAPI Hybrid Additions (`src/sushi/relay/`), Origin Auth Header Signing (`SUSHI_RELAY_SECRET`), PWA Offline/Sleep & Queued-Message Indicators (`src/sushi/server/static/`), `relay/` TypeScript Cloudflare Worker Structure (Free Tier Only), Worker D1 Schema (`relay/schema.sql`), Worker Endpoints & Request/Response Contracts

### Community 114 - "send_urgent_alert"
Cohesion: 0.15
Nodes (4): send_urgent_alert(), test_configured_ntfy_sends_priority_5_and_optional_click_url(), test_ntfy_http_or_network_failure_raises_delivery_error(), test_unset_ntfy_topic_logs_warning_and_returns_skipped()

### Community 116 - "proxy.ts"
Cohesion: 0.48
Nodes (6): buildUpstreamHeaders(), FORWARDED_HTTP_HEADERS, FORWARDED_WS_HEADERS, getNormalizedTailscaleOrigin(), proxyToLaptop(), proxyWebSocketToLaptop()

### Community 117 - "websocket_endpoint"
Cohesion: 0.31
Nodes (9): _approval_to_event(), _broadcast(), _broadcast_approval_resolved(), list_approvals(), resolve_approval_http(), _send_ws_json(), websocket_endpoint(), _run_user_turn() (+1 more)

### Community 119 - "WisprBridge"
Cohesion: 0.10
Nodes (7): DictationResult, _resolve_vk(), send_hotkey(), transcribe_groq_wav(), VoiceBackendError, WisprBridge, test_wispr_hotkey_releases_modifiers_and_routes_fast_path()

### Community 120 - "Project Sushi (`sushi`) — Master Agent Rules"
Cohesion: 0.40
Nodes (4): Engineering Principles, Exact Commands, Locked Non-Negotiable Invariants, Project Sushi (`sushi`) — Master Agent Rules

### Community 121 - "VerificationPipeline"
Cohesion: 0.13
Nodes (10): Typed Data Models & Error Contracts, VerificationResult, VerificationSpec, VerificationStatus, AttemptOutcome, _emit_async(), _invoke_action(), VerificationPipeline (+2 more)

### Community 123 - "extract_client_ip"
Cohesion: 0.20
Nodes (6): auth_login(), extract_client_ip(), is_allowed_ws_origin(), is_https_connection(), _normalize_host_port(), verify_app_secret()

### Community 124 - "ToolSchema"
Cohesion: 0.22
Nodes (5): Wave 3 — Phase 1A/1B & Phase 2 Retrofit (`[x]` Complete), discover_tools(), get_baseline_tools(), ToolSchema, test_deferred_tool_discovery_lean_baseline_and_readonly_priority()

### Community 125 - "test_wake_drain_strict_fifo_commit_before_ack_and_flaky_ack_idempotency"
Cohesion: 0.25
Nodes (3): _check_memory_fts_roundtrip(), handler(), test_wake_drain_strict_fifo_commit_before_ack_and_flaky_ack_idempotency()

### Community 126 - "Headless Batch Loop"
Cohesion: 0.50
Nodes (3): Headless Batch Loop, Mandatory 1-Target Dry-Run First, Required Architecture

### Community 127 - "vertical-slice-build/SKILL.md"
Cohesion: 0.50
Nodes (3): Phase 1 — Clarify & Freeze Scope, Phase 2 — Define 1–4 Ordered Vertical Slices, Phase 3 — Execute One Slice at a Time

### Community 131 - "test_antigravity_bridge_single_flight_safety_gate_and_verification_pipeline"
Cohesion: 0.15
Nodes (8): _make_config(), test_agy_cli_backend_executes_stream_json_with_shell_false_and_no_bypass(), test_agy_cli_backend_missing_binary_and_antigravity_cli_path_override(), test_antigravity_bridge_bounded_repair_and_explicit_path_errors(), execute(), test_antigravity_bridge_effective_tier_and_safe_generator_model_name(), execute(), critic_handler()

### Community 132 - "SushiMode"
Cohesion: 0.29
Nodes (3): SushiMode, test_default_config_values(), test_loads_from_env_file_with_environ_override()

### Community 134 - "7. Phase 1A PWA Server, WebSocket Envelope, Urgent Alerts & Tunnel Contracts"
Cohesion: 0.40
Nodes (5): 7. Phase 1A PWA Server, WebSocket Envelope, Urgent Alerts & Tunnel Contracts, FastAPI HTTP & Auth Endpoints (`src/sushi/server/`), Tunnel & Verification Scripts (`scripts/`), Urgent Alerts (`src/sushi/channels/urgent_alerts.py`), WebSocket Message Envelope (`GET /ws`)

### Community 135 - "ChatMessage"
Cohesion: 0.16
Nodes (9): 16. Wave 3 ACR Hardening (Cache Prefix, Ergo Quota, Snapshots & Delete Gate), _build_gemini_body(), ChatMessage, _detect_modalities(), get_provider_capabilities(), _is_excluded(), ProviderCapabilities, test_ergo_capability_guard_blocks_vision_and_audio_requests() (+1 more)

### Community 136 - "Project Sushi (`sushi`) — Combined Delta Pass → Wave 4 Session Handoff"
Cohesion: 0.40
Nodes (4): Delta Commits & Hardened Areas, Next Session Boot Checklist, Project Sushi (`sushi`) — Combined Delta Pass → Wave 4 Session Handoff, Verified Current Baseline

### Community 137 - "Project Sushi (`sushi`) — Implementation Progress"
Cohesion: 0.40
Nodes (4): Phase 0 — Greenfield Setup & Persistent Environment (`[x]` Complete), Phase 4 — Security Hardening Audit, BYO Linux Split Bundle, 72h Soak & Post-Core Polish (`[ ]` Pending), Post-Core Polish Backlog (Deferred Until After Core Agent Phases), Project Sushi (`sushi`) — Implementation Progress

### Community 140 - "Phase 2 — Local Windows Body, Wake/Wispr & 4-Tier GUI Pyramid (`[x]` Complete)"
Cohesion: 0.22
Nodes (8): Windows Interactive Session 1 Body & Voice Rules, Phase 2 — Local Windows Body, Wake/Wispr & 4-Tier GUI Pyramid (`[x]` Complete), 10. Phase 2 Gate 5 (ACR Security, Win64 ABI, AnyIO & Watchdog Guardrails), __getattr__(), _default_win32_key_event(), _INPUT, _INPUT_UNION, _KEYBDINPUT

### Community 141 - "_handler"
Cohesion: 0.40
Nodes (3): _handler(), _headless_transport(), _version_only_transport()

## Knowledge Gaps
- **1 isolated node(s):** `sushi`
  These have ≤1 connection - possible missing edges or undocumented components. (Counts symbols only; 1143 node(s) total have ≤1 connection when file, concept and rationale nodes are included.)
- **38 thin communities (<3 nodes) omitted from report** — run `graphify query` to explore isolated nodes.

## Suggested Questions
_Questions this graph is uniquely positioned to answer:_

- **Why does `SushiConfig` connect `SushiConfig` to `app.py`, `create_app`, `test_antigravity_bridge_single_flight_safety_gate_and_verification_pipeline`, `SushiMode`, `test_browser_harness_dead_ws_recovery_timeout_and_loopback_validation`, `verification/models.py`, `ChatMessage`, `ChatMessage`, `.__init__`, `safety.py`, `_make_test_app`, `LLMRouter`, `pipeline.py`, `safety.py`, `CrossModelCritic`, `verify_phase2.py`, `WatchdogSupervisor`, `test_ergo_quota_guards_large_prompt_concurrent_burst_usage_and_stream_abort`, `test_cua_mcp.py`, `load_config`, `test_voice_wake_edge_cases_handy_win32_sendinput_and_ort`, `test_verification_pipeline.py`, `json`, `BrowserHarness`, `DelegationRequest`, `McpSessionProtocol`, `main`, `CuaMcpBridge`, `pytest`, `_bench`, `test_watchdog_run_kills_orphan_on_cancel_passes_env_file_and_stays_under_25mb`, `test_config.py`, `.close`, `test_voice_wake.py`, `antigravity.py`, `.execute`, `test_watchdog_bounded_backoff_and_crash_loop_circuit_breaker`, `CdpWebSocketProtocol`, `SafetyGate`, `RouterExhaustedError`, `send_urgent_alert`, `test_cua_mcp_stdio_session_and_convenience_methods`, `WisprBridge`, `VerificationPipeline`, `test_cua_mcp_cross_task_reap_uses_same_owner_task_and_evicts_broken`?**
  _High betweenness centrality (0.121) - this node is a cross-community bridge._
- **Are the 75 inferred relationships involving `SushiConfig` (e.g. with `_run()` and `_run_voice()`) actually correct?**
  _`SushiConfig` has 75 INFERRED edges - model-reasoned connections that need verification._
- **What connects `sushi` to the rest of the system?**
  _1 weakly-connected nodes found - possible documentation gaps or missing edges._
- **Should `app.py` be split into smaller, more focused modules?**
  _Cohesion score 0.11956521739130435 - nodes in this community are weakly interconnected._
- **Why does `SafetyGate` connect `SafetyGate` to `Phase 3 — Generalized 4-Stage Verification Loop & Antigravity Bridge (`[x]` Complete)`, `create_app`, `app.py`, `test_antigravity_bridge_single_flight_safety_gate_and_verification_pipeline`, `test_browser_harness_dead_ws_recovery_timeout_and_loopback_validation`, `Phase 2 — Local Windows Body, Wake/Wispr & 4-Tier GUI Pyramid (`[x]` Complete)`, `safety.py`, `MemoryStore`, `safety.py`, `body/__init__.py`, `classify_delegation_tier`, `BackendExecutionResult`, `CrossModelCritic`, `verify_phase2.py`, `clap_vad.py`, `ExecutionRequest`, `test_cua_mcp.py`, `SushiConfig`, `test_voice_wake_edge_cases_handy_win32_sendinput_and_ort`, `test_verification_pipeline.py`, `BrowserHarness`, `McpSessionProtocol`, `ApprovalRecord`, `test_win64_sendinput_struct_size_handy_config_vad_float32_and_mic_reconnect`, `CuaMcpBridge`, `bridge/__init__.py`, `test_antigravity_bridge_single_flight_safety_gate_and_verification_pipeline`, `test_voice_wake.py`, `antigravity.py`, `test_bridge_lock_timeout_race_aclose_order_and_backend_headroom_serialization`, `.execute`, `CdpWebSocketProtocol`, `README.md`, `test_agy_stream_oom_cap_large_ndjson_line_and_lifespan_cleanup`, `test_agy_cli_backend_detects_headless_soft_denial_on_exit_zero`, `test_agy_cli_backend_handles_stdin_oserror_on_early_exit_and_oversized_json_retry`, `test_cua_mcp_stdio_session_and_convenience_methods`, `WisprBridge`, `Project Sushi (`sushi`) — Master Agent Rules`, `test_cua_mcp_cross_task_reap_uses_same_owner_task_and_evicts_broken`, `ToolSchema`?**
  _High betweenness centrality (0.120) - this node is a cross-community bridge._
- **Are the 44 inferred relationships involving `MemoryStore` (e.g. with `Local FastAPI Hybrid Additions (`src/sushi/relay/`)` and `SQLite Audit Table, WebSocket Event & `.env.example` Additions`) actually correct?**
  _`MemoryStore` has 44 INFERRED edges - model-reasoned connections that need verification._
- **Should `create_app` be split into smaller, more focused modules?**
  _Cohesion score 0.10869565217391304 - nodes in this community are weakly interconnected._