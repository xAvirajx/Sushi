# Graph Report - Sushi V2  (2026-12-02)

## Corpus Check
- 109 files · ~93,859 words
- Verdict: corpus is large enough that graph structure adds value.
- Unclassified: 10 file(s) not represented in the graph (top: (none) 6, .example 1, .template 1)

## Summary
- 2067 nodes · 4836 edges · 120 communities (86 shown, 34 thin omitted)
- Extraction: 83% EXTRACTED · 17% INFERRED · 0% AMBIGUOUS · INFERRED: 826 edges (avg confidence: 0.9)
- Token cost: 0 input · 0 output

## Graph Freshness
- Built from commit: `2270f0cd`
- Run `git rev-parse HEAD` and compare to check if the graph is stale.
- Run `graphify update .` after code changes (no API cost).

## Community Hubs (Navigation)
- _make_config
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
- app.py
- MockD1PreparedStatement
- os_primitives.py
- classify_delegation_tier
- start_tunnel.py
- body/__init__.py
- package.json
- safety_guard.py
- compilerOptions
- CrossModelCritic
- MemoryStore
- app.py
- OriginAuthMiddleware
- verify_phase2.py
- safety.py
- ExecutionResult
- SafetyGate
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
- test_antigravity_bridge_effective_tier_and_safe_generator_model_name
- SafetyTier
- McpSessionProtocol
- wispr_bridge.py
- test_real_mic_dsp_thresholds_sample_rate_resample_wake_worker_and_mic_test
- test_win64_sendinput_struct_size_handy_config_vad_float32_and_mic_reconnect
- Core Principles
- argparse
- test_phase2_verification.py
- Project Sushi (`sushi`) — Master Agent Rules
- WatchdogSupervisor
- Slice 1 — Phase 3 Config, SQLite `verification_runs` Audit & Stage 1 Evidence Sandbox
- CuaMcpBridge
- test_memory.py
- bridge/models.py
- pytest
- test_wake_drain.py
- Project Sushi (`sushi`) — Phased Functional Specification
- verify_phase3.py
- pathlib
- IPRateLimiter
- load_config
- verify_phase1a.py
- subprocess
- test_double_clap_dsp_positive_negative_and_cooldown
- test_voice_wake_worker_dispatches_wispr_and_groq_vad_paths
- .execute
- _FakeProcess
- .list_verification_runs
- RouterExhaustedError
- test_watchdog_bounded_backoff_and_crash_loop_circuit_breaker
- CdpWebSocketProtocol
- Project Sushi (`sushi`) — Lessons Learned & Pitfall Guardrails
- Project Sushi (`sushi`) — Implementation Progress
- FastPathRouter
- test_fast_path_bypasses_verification_and_p99_stays_under_50ms
- antigravity.py
- test_cli_watchdog_subcommand_invokes_supervisor
- test_agy_stream_oom_cap_large_ndjson_line_and_lifespan_cleanup
- ADR 007: Generalized 4-Stage Cross-Model Verification Loop & Antigravity Bridge
- test_cua_mcp_stdio_session_and_convenience_methods
- test_cua_mcp_cross_task_reap_uses_same_owner_task_and_evicts_broken
- is_protected_path
- 8. Phase 1B Cloudflare Hybrid Relay Contracts (`SUSHI_MODE=hybrid`)
- httpx
- _read_json_payload
- _handler
- .__init__
- _check_voice_wake_pipeline
- test_critic_fences_goal_and_rejects_contradictory_or_low_confidence_pass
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
- `4. Verified Late-2026 Free LLM Fallback Router (`src/sushi/core/router.py`)` --references--> `RouterExhaustedError`  [INFERRED]
  design.md → src/sushi/core/router.py
- `SQLite Audit Table, WebSocket Event & `.env.example` Additions` --references--> `MemoryStore`  [INFERRED]
  design.md → src/sushi/core/memory.py
- `Urgent Alerts (`src/sushi/channels/urgent_alerts.py`)` --references--> `AlertDeliveryError`  [INFERRED]
  design.md → src/sushi/channels/urgent_alerts.py
- `5. Verification Checklist` --references--> `WakeDrainWorker`  [INFERRED]
  docs/deploy_phase1b_relay.md → src/sushi/relay/wake_drain.py
- `7. Phase 1B Gate 5–6 (Live Cloudflare Worker, Tailscale Funnel & Sleep/Wake Findings)` --references--> `WakeDrainWorker`  [INFERRED]
  lessons.md → src/sushi/relay/wake_drain.py

## Import Cycles
- None detected.

## Communities (120 total, 34 thin omitted)

### Community 0 - "_make_config"
Cohesion: 0.21
Nodes (8): _make_config(), test_agy_cli_backend_executes_stream_json_with_shell_false_and_no_bypass(), fake_exec(), test_agy_cli_backend_missing_binary_and_antigravity_cli_path_override(), test_agy_cli_backend_rss_headroom_preflight_blocks_spawn(), fake_exec(), test_agy_duration_prompt_binding_cwd_hijack_and_cmd_block(), fake_exec()

### Community 1 - "create_app"
Cohesion: 0.12
Nodes (20): 11. Phase 2 Gate 6 (Live Windows Session 1 Smoke Hotfixes), _approval_to_event(), create_app(), auth_me(), _broadcast(), _broadcast_approval_resolved(), chat_sse(), event_stream() (+12 more)

### Community 2 - "Project Sushi (`sushi`) — System Architecture & Design"
Cohesion: 0.11
Nodes (19): 10. Phase 3 Verification Pipeline & Antigravity Bridge Contracts, 1. Portable Deployment Modes (`SUSHI_MODE`), 2. 4-Tier Execution Pyramid (Windows Interactive Session 1), 3. Hands-Free Wake & Voice Input, 4-Stage Pipeline & Antigravity Bridge Sequence, 4-Stage Verification Pipeline, 4. Verified Late-2026 Free LLM Fallback Router (`src/sushi/core/router.py`), 5. 3-Tier SQLite WAL+FTS5 + Markdown Memory (`src/sushi/core/memory.py`) (+11 more)

### Community 3 - "time"
Cohesion: 0.18
Nodes (12): _assert_rss_within_budget(), _check_hybrid_e2e_wake_drain_and_rss(), do_GET(), do_POST(), _send_json(), _check_local_mode_server(), main(), _measure_process_tree_rss_mb() (+4 more)

### Community 4 - "clap_vad.py"
Cohesion: 0.23
Nodes (4): pcm_to_wav_bytes(), _resample_mono_int16(), _to_float32(), _to_int16()

### Community 5 - "json"
Cohesion: 0.08
Nodes (10): Phase 1B — Cloudflare Worker 24/7 Hybrid Relay (`SUSHI_MODE=hybrid`) (`[x]` Complete), 5. Phase 1B Gate 3 (Hybrid Relay Engineering Review Guardrails), RelayClient, RelayClientError, RelayQueueItem, OriginAuthMiddleware, sign_origin_headers(), verify_origin_headers() (+2 more)

### Community 6 - "config.py"
Cohesion: 0.10
Nodes (11): Phase 1A — All-Local Core + Installable Sushi PWA (`[x]` Complete), Acceptance Gate, Functional Requirements, Phase 1A — All-Local Core + Installable Sushi PWA (`COMPLETE`), AlertDeliveryError, AlertSkipped, send_urgent_alert(), test_configured_ntfy_sends_priority_5_and_optional_click_url() (+3 more)

### Community 7 - "index.ts"
Cohesion: 0.06
Nodes (80): buildLogoutCookie(), buildSessionCookie(), checkEdgeRateLimit(), constantTimeEqual(), encoder, extractClientIp(), getCookie(), importSessionHmacKey() (+72 more)

### Community 8 - "ChatMessage"
Cohesion: 0.10
Nodes (11): _make_config(), test_429_triggers_immediate_failover_and_60s_cooldown(), test_5xx_performs_one_jittered_retry_before_failover(), fake_sleep(), test_critic_profile_excludes_gemini_family(), test_exhausted_providers_raises_structured_error(), test_fast_profile_happy_path_uses_gemini_38_flash(), handler() (+3 more)

### Community 13 - "verification/__init__.py"
Cohesion: 0.10
Nodes (15): Typed Data Models & Error Contracts, _parse_critic_verdict(), _fail_closed(), _strip_optional_json_fence(), capture_evidence(), compute_file_sha256(), evidence_digest(), render_sandboxed_evidence() (+7 more)

### Community 16 - "BrowserHarness"
Cohesion: 0.15
Nodes (5): 8. Phase 2 Gate 3 (Windows Body & Voice Engineering Review Guardrails), BrowserCdpUnreachableError, BrowserHarness, _exec(), reap_idle()

### Community 17 - "Project Sushi (`Sushi`) — Session Summary & Execution Roadmap"
Cohesion: 0.20
Nodes (9): 1. Core Architectural Decisions, 2. Completed vs. Current State, 3. `.env` Setup Checklist (`D:\Sushi V2\.env`), 4. Next Steps Execution Sequence, 5. Standard Cross-Chat Handoff Snippets, Project Sushi (`Sushi`) — Session Summary & Execution Roadmap, Step 1: Build Phase 1A in a Fresh Antigravity Chat, Step 2: Launch & Install Sushi on Your Phone (+1 more)

### Community 19 - "app.js"
Cohesion: 0.09
Nodes (27): appendMessage(), approvalsTray, appView, audioChunks, chatFeed, checkRelayHealth(), composerForm, connectWebSocket() (+19 more)

### Community 20 - "_make_test_app"
Cohesion: 0.10
Nodes (13): _make_test_app(), test_cookie_authenticated_ws_and_http_approvals(), test_create_app_rejects_banned_stt_model(), test_health_and_pwa_static_shell(), test_login_cookie_attributes_and_ip_lockout(), test_pwa_png_icons_safe_area_and_mobile_js_guards(), test_server_broadcasts_expired_red_card_and_cancels_timers_on_shutdown(), test_voice_rejects_unauthenticated_before_reading_multipart() (+5 more)

### Community 21 - "router.py"
Cohesion: 0.17
Nodes (9): _build_gemini_body(), _Candidate, _CandidateAttemptError, ChatMessage, _extract_gemini_text(), _extract_openai_text(), _extract_sse_delta(), _openai_endpoint() (+1 more)

### Community 22 - ".complete"
Cohesion: 0.18
Nodes (5): _run_live_smoke(), _profile_timeout(), ProviderFailure, RouterResponse, TaskProfile

### Community 23 - "LLMRouter"
Cohesion: 0.16
Nodes (3): LLMRouter, StreamChunk, test_router_init_validates_banned_config_models()

### Community 24 - "validate_model_allowed"
Cohesion: 0.18
Nodes (10): BannedModelError, validate_model_allowed(), _has_non_empty_evidence(), _matches_expected_type(), _matches_json_type(), run_deterministic_checks(), _validate_schema(), DeterministicCheckResult (+2 more)

### Community 25 - "manifest.json"
Cohesion: 0.20
Nodes (9): background_color, description, display, icons, name, scope, short_name, start_url (+1 more)

### Community 27 - "pipeline.py"
Cohesion: 0.13
Nodes (11): Project Sushi (`sushi`) — Canonical Glossary, VerificationResult, VerificationSpec, AttemptFeedback, AttemptOutcome, _emit_async(), _invoke_action(), VerificationPipeline (+3 more)

### Community 30 - "sushi/__init__.py"
Cohesion: 0.12
Nodes (5): _build_parser(), main(), _run_server(), test_package_imports(), test_cli_watchdog_subcommand_invokes_supervisor()

### Community 31 - "app.py"
Cohesion: 0.13
Nodes (3): ApprovalDecisionPayload, ChatPayload, LoginPayload

### Community 32 - "MockD1PreparedStatement"
Cohesion: 0.17
Nodes (3): 6. Phase 1B Gate 4 (Cloudflare Worker & Hybrid Relay Implementation Notes), MockD1Database, MockD1PreparedStatement

### Community 33 - "os_primitives.py"
Cohesion: 0.11
Nodes (18): create_workspace_item(), _default_activate_hwnd(), _default_enum_windows(), _default_pycaw_endpoint(), _default_read_clipboard(), _default_write_clipboard(), delete_workspace_item(), get_system_environment_tag() (+10 more)

### Community 34 - "classify_delegation_tier"
Cohesion: 0.10
Nodes (13): _guarded_exec(), DelegationRequest, classify_delegation_tier(), GitState, inspect_git_state(), test_classify_delegation_tier_blocks_forbidden_auto_and_skip_permission_flags(), test_classify_delegation_tier_escalates_protected_paths_and_dirty_git_to_red(), test_classify_delegation_tier_plan_green_and_clean_accept_edits_yellow() (+5 more)

### Community 35 - "start_tunnel.py"
Cohesion: 0.11
Nodes (11): extract_tailscale_https_url(), extract_trycloudflare_url(), _load_env_hint(), main(), _print_banner(), _probe_tailscale(), render_qr_ascii(), select_provider() (+3 more)

### Community 36 - "body/__init__.py"
Cohesion: 0.10
Nodes (9): Typed Interfaces & Error Codes, 10. Phase 2 Gate 5 (ACR Security, Win64 ABI, AnyIO & Watchdog Guardrails), __getattr__(), ApprovalDeniedError, ApprovalRequiredError, ApprovalTimeoutError, SafetyError, WatchdogCapExceededError (+1 more)

### Community 37 - "package.json"
Cohesion: 0.12
Nodes (18): @cloudflare/workers-types, typescript, vitest, wrangler, devDependencies, @cloudflare/workers-types@^5.20261127.1, typescript@^5.8.2, vitest@^3.1.1 (+10 more)

### Community 38 - "safety_guard.py"
Cohesion: 0.16
Nodes (10): BridgeSafetyError, _check_segment_hygiene(), _has_meaningful_parts(), _parse_porcelain_paths(), _paths_overlap(), _unquote_git_path(), validate_delegation_flags(), _validate_flag_value() (+2 more)

### Community 39 - "compilerOptions"
Cohesion: 0.13
Nodes (14): compilerOptions, exactOptionalPropertyTypes, lib, module, moduleResolution, noEmit, noFallthroughCasesInSwitch, noImplicitReturns (+6 more)

### Community 40 - "CrossModelCritic"
Cohesion: 0.13
Nodes (9): CrossModelCritic, _make_config(), test_critic_blocks_banned_models_and_identical_generator_self_grading(), test_critic_excludes_generator_provider_and_fails_over_to_other_provider(), test_critic_invokes_non_gemini_profile_and_parses_pass_verdict(), handler(), test_critic_malformed_non_json_fails_closed(), test_critic_rejects_fabricated_success_and_neutralizes_prompt_injection() (+1 more)

### Community 41 - "MemoryStore"
Cohesion: 0.09
Nodes (5): _check_memory_fts_roundtrip(), _format_iso(), MemoryStore, _sanitize_fts_query(), StoredMessage

### Community 42 - "app.py"
Cohesion: 0.14
Nodes (9): auth_login(), _derive_signing_key(), extract_client_ip(), is_allowed_ws_origin(), is_https_connection(), _normalize_host_port(), sign_session_token(), verify_app_secret() (+1 more)

### Community 44 - "verify_phase2.py"
Cohesion: 0.16
Nodes (9): _check_integrated_live_rss_mb(), _check_no_torch_installed(), _check_session1_installer_dry_run(), _check_watchdog_caps_and_circuit(), _run(), main(), _pick_free_port(), _run_cmd() (+1 more)

### Community 45 - "safety.py"
Cohesion: 0.11
Nodes (4): _default_ws_factory(), _matches_red_pattern(), _normalize_tokens(), process_tree_rss_mb()

### Community 46 - "ExecutionResult"
Cohesion: 0.15
Nodes (4): _exec(), _exec(), _exec(), ExecutionResult

### Community 47 - "SafetyGate"
Cohesion: 0.18
Nodes (7): Phase 2 — Local Windows Body, Wake/Wispr & 4-Tier GUI Pyramid (`[x]` Complete), _check_red_tier_fail_closed(), _run(), _all_arg_strings(), _arg_text(), _normalize_hotkey(), SafetyGate

### Community 48 - "clap_vad.py"
Cohesion: 0.16
Nodes (5): AudioDeviceUnavailableError, BlockTelemetry, iter_microphone_blocks(), run_mic_diagnostic(), select_input_stream_params()

### Community 49 - "design.md"
Cohesion: 0.16
Nodes (6): ADR 001: Official Meta WhatsApp Business Cloud API (`hermes whatsapp-cloud`), ADR 004: Installable Sushi PWA Mobile App (Superseding ADR 001 for Phase 1A), ADR 005: Forever-Free Cloudflare Hybrid Relay (`SUSHI_MODE=hybrid`), ADR 006: Local Windows Session 1 Body, Execution Broker, Watchdog & Voice Wake, Consequences, Decision

### Community 50 - "ExecutionRequest"
Cohesion: 0.06
Nodes (14): ExecutionRequest, _make_memory(), test_config_loads_phase2_aliases_and_rejects_excess_watchdog_hard_mb(), test_default_pycaw_endpoint_handles_mta_changed_mode(), test_memory_expire_approval_and_audit_and_listener(), test_os_primitives_allowlist_and_workspace_jail(), test_os_primitives_blocks_cwd_binary_hijack_and_com_release_order(), test_os_primitives_delete_workspace_item_jailed_and_rejects_escape() (+6 more)

### Community 52 - "test_cua_mcp.py"
Cohesion: 0.16
Nodes (7): _FakeMcpSession, _make_memory(), test_cua_mcp_lazy_spawn_fallback_and_idle_reap(), _session_factory(), test_cua_mcp_missing_binary_and_session0_raise_bridge_unavailable(), test_cua_mcp_safety_gate_amber_abort_and_red_fail_closed(), _session_factory()

### Community 53 - "Phase 1B Deployment Guide — Forever-Free 24/7 Cloudflare Hybrid Relay (`SUSHI_MODE=hybrid`)"
Cohesion: 0.29
Nodes (6): 1. Prerequisites, 2. Provision Cloudflare D1 & Worker (`relay/`), 3. Set Worker Secrets (NEVER in `wrangler.toml`), 4. Configure Local Laptop (`.env`) & Tailscale Funnel, 5. Verification Checklist, Phase 1B Deployment Guide — Forever-Free 24/7 Cloudflare Hybrid Relay (`SUSHI_MODE=hybrid`)

### Community 54 - "FastPathRouter"
Cohesion: 0.14
Nodes (7): _make_memory(), test_fast_path_1000_query_p99_under_50ms(), test_fast_path_green_intents_and_timers(), test_fast_path_red_delete_and_shell_routes_through_safety_gate(), test_fast_path_timer_bounds_and_cancel_all(), test_fast_path_yellow_intents_and_compound_fallthrough(), test_stream_chat_turn_uses_fast_path_before_llm()

### Community 56 - "test_os_primitives_volume_lock_windows_and_clipboard_mocked"
Cohesion: 0.10
Nodes (12): 9. Phase 2 Local Windows Body, Safety Gate, Watchdog & Voice Contracts, Complete Execution Safety Tier Matrix, Module Boundaries (`src/sushi/body/` & `src/sushi/voice/`), Phase 2 Environment Variables (`.env.example`), Watchdog State Machine (`src/sushi/body/watchdog.py`), _check_live_session1_hardware(), focus_window_by_title(), get_master_volume() (+4 more)

### Community 57 - "ApprovalRecord"
Cohesion: 0.14
Nodes (5): ApprovalError, ApprovalRecord, MemoryErrorBase, _parse_iso(), _utc_now()

### Community 58 - "SushiConfig"
Cohesion: 0.11
Nodes (10): SushiConfig, _FakeCdpWebSocket, _make_memory(), _mock_cdp_transport(), test_browser_harness_attach_only_cdp_operations(), test_browser_harness_bounded_headless_headroom_and_cleanup(), test_browser_harness_dead_ws_recovery_timeout_and_loopback_validation(), test_browser_harness_dom_text_version_fallback_and_reap() (+2 more)

### Community 60 - "AudioDeviceUnavailableError"
Cohesion: 0.19
Nodes (3): _create_ort_session(), OrtSessionProtocol, SileroVadGate

### Community 62 - "fast_path.py"
Cohesion: 0.10
Nodes (7): Double-Clap DSP, Silero VAD & Voice Handoff (`src/sushi/voice/`), FastPathError, FastPathResult, _compute(), _format_number(), normalize_fast_path_text(), try_fast_path()

### Community 63 - "test_verification_pipeline.py"
Cohesion: 0.13
Nodes (9): AlertSent, test_pipeline_bounded_repair_succeeds_on_attempt_2(), critic_handler(), fake_alert(), on_fail(), test_pipeline_circuit_breaker_trips_attempt_3_and_selective_ntfy(), fake_alert(), test_pipeline_red_tier_halts_on_attempt_1_without_retry() (+1 more)

### Community 64 - "VoiceWakeWorker"
Cohesion: 0.14
Nodes (7): Key Phase 2 Deliverables, Next Session Boot Checklist, Project Sushi (`sushi`) — Phase 2 → Phase 3–4 Session Handoff, Verified Phase 2 Baseline, VoiceWakeWorker, _dispatch(), _spawn()

### Community 65 - "json"
Cohesion: 0.16
Nodes (8): _make_hybrid_test_app(), test_hybrid_health_requires_origin_auth_and_reports_laptop_online(), test_hybrid_mode_requires_relay_secret_and_https_or_loopback_url(), test_hybrid_origin_middleware_blocks_missing_invalid_and_stale_signatures(), test_hybrid_signed_http_sse_chat_voice_and_ws_proxy_succeed(), test_local_mode_disables_docs_and_checks_auth_before_json_parse(), test_local_mode_does_not_require_origin_headers(), test_local_mode_loads_with_empty_hybrid_fields()

### Community 66 - "test_antigravity_bridge_effective_tier_and_safe_generator_model_name"
Cohesion: 0.14
Nodes (8): BackendExecutionResult, test_antigravity_bridge_bounded_repair_and_explicit_path_errors(), execute(), test_antigravity_bridge_effective_tier_and_safe_generator_model_name(), execute(), test_antigravity_bridge_single_flight_safety_gate_and_verification_pipeline(), critic_handler(), execute()

### Community 67 - "SafetyTier"
Cohesion: 0.15
Nodes (4): SafetyTier, AntigravityBridge, _verify_attempt(), capture_git_diff_stat()

### Community 68 - "McpSessionProtocol"
Cohesion: 0.13
Nodes (4): BridgeUnavailableError, _default_session_factory(), McpSessionProtocol, _StdioMcpSession

### Community 69 - "wispr_bridge.py"
Cohesion: 0.07
Nodes (15): CapturePillProtocol, _default_http_client_factory(), _default_pill_factory(), _default_win32_key_event(), DictationResult, _EphemeralTkCapturePill, _HARDWAREINPUT, _INPUT (+7 more)

### Community 72 - "Core Principles"
Cohesion: 0.15
Nodes (12): Core Principles, Development Workflow & Quality Gates, Governance, I. Forever-Free, Open-Source Portability (NON-NEGOTIABLE), II. Low-RAM Discipline (`<= 384 MB` Target / `500 MB` Hard Cap), III. Windows Interactive Session 1 Execution, IV. Tiered Permission Gates & Locked Security Defaults, Project Sushi Constitution (+4 more)

### Community 75 - "test_phase2_verification.py"
Cohesion: 0.13
Nodes (3): test_download_silero_vad_enforces_expected_sha256(), test_install_session1_task_ps1_dry_run(), test_verify_phase2_offline_checks_pass()

### Community 76 - "Project Sushi (`sushi`) — Master Agent Rules"
Cohesion: 0.25
Nodes (7): 1. Environment, Paths & Cross-Machine Rules, 2. Graphify-First Codebase Navigation Rule, 3. Permanent Architectural Laws (Summary), 4. Mandatory Start-of-Chat & End-of-Chat Handoff Protocol, End of Every Chat, Project Sushi (`sushi`) — Master Agent Rules, Start of Every Chat

### Community 77 - "WatchdogSupervisor"
Cohesion: 0.21
Nodes (3): run_watchdog_cli(), WatchdogState, WatchdogSupervisor

### Community 78 - "Slice 1 — Phase 3 Config, SQLite `verification_runs` Audit & Stage 1 Evidence Sandbox"
Cohesion: 0.29
Nodes (4): VerificationStatus, Part A — 4-Stage Cross-Model Verification Loop (Gate 4A / Chat 2: Slices 1–3), Phase 3 Tasks — Generalized 4-Stage Verification Loop & Antigravity Bridge, Slice 1 — Phase 3 Config, SQLite `verification_runs` Audit & Stage 1 Evidence Sandbox

### Community 79 - "CuaMcpBridge"
Cohesion: 0.20
Nodes (3): _ActiveBridge, CuaMcpBridge, reap_idle()

### Community 80 - "test_memory.py"
Cohesion: 0.23
Nodes (6): _setup_store(), test_fts5_bm25_recall_and_12k_prompt_budget(), test_tier1_window_prunes_to_20_turns_and_6000_chars(), test_tier3_deny_and_path_traversal_and_expiry(), test_tier3_markdown_write_requires_red_approval_and_is_idempotent(), test_wal_pragmas_and_user_md_bootstrap()

### Community 81 - "bridge/models.py"
Cohesion: 0.14
Nodes (7): BridgeBusyError, BridgeError, BridgeTimeoutError, Part B — Antigravity Bridge & Phase 3 E2E Verification (Gate 4B / Chat 3: Slices 4–6), Slice 4 — Antigravity Delegation Envelope, Workspace Jail & Data-Loss Guards, Slice 5 — `AgyCliBackend`, RSS Headroom Guard, Cancellation Cleanup & Pipeline Integration, test_bridge_error_codes_and_delegation_mode_flags()

### Community 82 - "pytest"
Cohesion: 0.15
Nodes (8): _setup_memory(), test_config_loads_phase3_agy_fields_and_enforces_verification_bounds(), test_deterministic_checks_fail_on_exit_empty_missing_path_schema_and_banned_model(), test_deterministic_checks_pass_when_exit_paths_schema_and_models_valid(), test_deterministic_checks_supports_union_types_array_items_and_numeric_bounds(), test_evidence_capture_truncates_hashes_and_nonce_sandboxes_injections(), test_memory_verification_runs_table_and_tier3_untouched(), test_render_sandboxed_evidence_sanitizes_file_hashes_keys_and_captured_at()

### Community 83 - "test_wake_drain.py"
Cohesion: 0.12
Nodes (5): test_local_mode_never_creates_wake_drain_worker(), test_memory_relay_event_idempotency(), handler(), test_wake_drain_exponential_backoff_on_worker_errors(), test_wake_drain_strict_fifo_commit_before_ack_and_flaky_ack_idempotency()

### Community 84 - "Project Sushi (`sushi`) — Phased Functional Specification"
Cohesion: 0.14
Nodes (14): Acceptance Gate, Acceptance Gate, Acceptance Gate, Acceptance Gate, Functional Requirements, Functional Requirements, Functional Requirements, Overview (+6 more)

### Community 85 - "verify_phase3.py"
Cohesion: 0.13
Nodes (14): _check_adversarial_verification_suite(), _run(), fake_alert(), _check_antigravity_bridge_safety_and_cleanup(), _run(), _check_fast_path_benchmark_with_verification(), _check_integrated_live_rss_mb(), _check_live_smoke() (+6 more)

### Community 86 - "pathlib"
Cohesion: 0.09
Nodes (6): test_verify_phase3_offline_checks_pass(), test_extract_tailscale_https_url(), test_extract_trycloudflare_url(), test_funnel_flag_requires_running_tailscale(), test_hybrid_funnel_mode_runs_tailscale_funnel_and_prints_relay_url(), test_render_qr_ascii_produces_non_empty_grid()

### Community 88 - "load_config"
Cohesion: 0.06
Nodes (17): main(), ConfigError, load_config(), _parse_bool(), _parse_int(), SecurityPolicyError, SushiMode, test_banned_models_rejected_at_runtime_and_startup() (+9 more)

### Community 89 - "verify_phase1a.py"
Cohesion: 0.27
Nodes (8): _check_banned_models(), _check_live_server_and_rss(), main(), _measure_process_tree_rss_mb(), _pick_port(), _run_cmd(), _default_battery(), _default_is_wispr_running()

### Community 91 - "subprocess"
Cohesion: 0.39
Nodes (3): find_graphify_executable(), main(), update_graph()

### Community 92 - "test_double_clap_dsp_positive_negative_and_cooldown"
Cohesion: 0.16
Nodes (9): _make_clap_impulse(), _make_memory(), _pcm_to_wav_bytes(), _silence(), _sustained_speech(), test_double_clap_dsp_positive_negative_and_cooldown(), test_silero_vad_onnx_gating_and_in_memory_wav(), test_wispr_groq_fallback_and_banned_model_rejection() (+1 more)

### Community 94 - ".execute"
Cohesion: 0.15
Nodes (8): AgyCliBackend, _consume_line(), _pump_stderr(), _pump_stdout(), _extract_event_summary(), parse_stream_json_events(), _StreamOverflowError, BridgeMemoryBudgetError

### Community 95 - "_FakeProcess"
Cohesion: 0.18
Nodes (5): _FakeProcess, test_agy_cli_backend_timeout_and_cancellation_kill_process_tree(), communicate(), slow_exec(), hang_exec()

### Community 97 - "RouterExhaustedError"
Cohesion: 0.16
Nodes (12): Architecture & Dependency DAG (Zero Cycles), Phase 3 Implementation Plan — Generalized 4-Stage Cross-Model Verification Loop & Antigravity Bridge, `speckit-analyze` & `gstack-plan-eng-review` Audit Findings (Baked Into Slices), Vertical Slices & RAM Impact Summary, Explicit Phase 4 Exclusions (Out of Scope for Phase 3), Functional Requirements, Non-Functional Requirements & Acceptance Gate, Phase 3 — Generalized 4-Stage Verification Loop & Antigravity Bridge (`IN PROGRESS — SPEC LOCKED`) (+4 more)

### Community 98 - "test_watchdog_bounded_backoff_and_crash_loop_circuit_breaker"
Cohesion: 0.16
Nodes (6): _make_config(), test_watchdog_bounded_backoff_and_crash_loop_circuit_breaker(), _fake_alert(), test_watchdog_cli_main_and_keyboard_interrupt(), test_watchdog_soft_reap_and_two_sample_hard_kill_hysteresis(), _fake_alert()

### Community 100 - "Project Sushi (`sushi`) — Lessons Learned & Pitfall Guardrails"
Cohesion: 0.22
Nodes (9): 12. Phase 3 Gate 4A (4-Stage Cross-Model Verification Loop), 13. Phase 3 Gate 4B (Antigravity CLI Bridge & Verification Gate), 1. `sushi-v1-archive` Architectural & Code Pitfalls (DO NOT REPEAT), 2. Retired / Banned Late-2026 LLM Endpoints (HARD REJECT), 3. Workspace & Tooling Notes, 4. Phase 1A Gate 5 (ACR Security & Mobile PWA Guardrails), 7. Phase 1B Gate 5–6 (Live Cloudflare Worker, Tailscale Funnel & Sleep/Wake Findings), 9. Phase 2 Gate 4B (Cua/MCP, CDP Browser, Voice Wake & Coverage Verification Notes) (+1 more)

### Community 101 - "Project Sushi (`sushi`) — Implementation Progress"
Cohesion: 0.18
Nodes (7): Phase 0 — Greenfield Setup & Persistent Environment (`[x]` Complete), Phase 4 — Hardening, BYO Linux Split Bundle & 72h Soak Test (`[ ]` Pending), Post-Core Polish Backlog (Deferred Until After Core Agent Phases), Project Sushi (`sushi`) — Implementation Progress, Key Documents, Project Sushi (`sushi`), Quick Start

### Community 102 - "FastPathRouter"
Cohesion: 0.12
Nodes (9): _check_fast_path_benchmark(), _bench(), _run_voice(), _make_temp_memory(), _bench(), FastPathRouter, OSHandlers, WisprBridge (+1 more)

### Community 103 - "test_fast_path_bypasses_verification_and_p99_stays_under_50ms"
Cohesion: 0.27
Nodes (5): _make_config(), test_fast_path_bypasses_verification_and_p99_stays_under_50ms(), handler(), test_selective_verify_chat_broadcasts_verification_failed_over_ws(), test_verify_chat_buffers_unverified_chunks_and_tracks_attempt2_provider_drift()

### Community 105 - "antigravity.py"
Cohesion: 0.13
Nodes (9): Phase 3 — Generalized 4-Stage Verification Loop & Antigravity Bridge (`[ ]` In Progress), AntigravityBackend, _is_explicit_path(), _reject_dangerous_windows_shim(), resolve_agy_executable(), BridgeEvent, BridgeUnavailableError, DelegationMode (+1 more)

### Community 106 - "test_cli_watchdog_subcommand_invokes_supervisor"
Cohesion: 0.17
Nodes (3): test_kill_proc_tree_terminates_then_force_kills_survivors(), test_process_tree_rss_mb_aggregates_and_handles_exited(), test_watchdog_run_kills_orphan_on_cancel_passes_env_file_and_stays_under_25mb()

### Community 108 - "ADR 007: Generalized 4-Stage Cross-Model Verification Loop & Antigravity Bridge"
Cohesion: 0.33
Nodes (6): ADR 007: Generalized 4-Stage Cross-Model Verification Loop & Antigravity Bridge, Consequences & Hard Invariants, Considered Alternatives, Decision, Part A — Generalized 4-Stage Cross-Model Verification Loop (`src/sushi/verification/`), Part B — Antigravity Bridge (`src/sushi/bridge/`)

### Community 111 - "is_protected_path"
Cohesion: 0.25
Nodes (4): is_protected_relative_path(), _normalize_win_segment(), is_protected_path(), test_is_protected_path_catches_windows_ads_trailing_dots_and_env_variants()

### Community 112 - "8. Phase 1B Cloudflare Hybrid Relay Contracts (`SUSHI_MODE=hybrid`)"
Cohesion: 0.29
Nodes (7): 8. Phase 1B Cloudflare Hybrid Relay Contracts (`SUSHI_MODE=hybrid`), Local FastAPI Hybrid Additions (`src/sushi/relay/`), Origin Auth Header Signing (`SUSHI_RELAY_SECRET`), PWA Offline/Sleep & Queued-Message Indicators (`src/sushi/server/static/`), `relay/` TypeScript Cloudflare Worker Structure (Free Tier Only), Worker D1 Schema (`relay/schema.sql`), Worker Endpoints & Request/Response Contracts

### Community 115 - "_handler"
Cohesion: 0.40
Nodes (3): _handler(), _headless_transport(), _version_only_transport()

## Knowledge Gaps
- **1 isolated node(s):** `sushi`
  These have ≤1 connection - possible missing edges or undocumented components. (Counts symbols only; 981 node(s) total have ≤1 connection when file, concept and rationale nodes are included.)
- **34 thin communities (<3 nodes) omitted from report** — run `graphify query` to explore isolated nodes.

## Suggested Questions
_Questions this graph is uniquely positioned to answer:_

- **Why does `Project Sushi (`sushi`) — Lessons Learned & Pitfall Guardrails` connect `Project Sushi (`sushi`) — Lessons Learned & Pitfall Guardrails` to `MockD1PreparedStatement`, `create_app`, `body/__init__.py`, `json`, `Project Sushi (`sushi`) — Implementation Progress`, `BrowserHarness`?**
  _High betweenness centrality (0.130) - this node is a cross-community bridge._
- **Are the 49 inferred relationships involving `SushiConfig` (e.g. with `_run()` and `_run_voice()`) actually correct?**
  _`SushiConfig` has 49 INFERRED edges - model-reasoned connections that need verification._
- **What connects `sushi` to the rest of the system?**
  _1 weakly-connected nodes found - possible documentation gaps or missing edges._
- **Should `create_app` be split into smaller, more focused modules?**
  _Cohesion score 0.12315270935960591 - nodes in this community are weakly interconnected._
- **Why does `6. Phase 1B Gate 4 (Cloudflare Worker & Hybrid Relay Implementation Notes)` connect `MockD1PreparedStatement` to `Project Sushi (`sushi`) — Lessons Learned & Pitfall Guardrails`?**
  _High betweenness centrality (0.125) - this node is a cross-community bridge._
- **Are the 29 inferred relationships involving `MemoryStore` (e.g. with `Local FastAPI Hybrid Additions (`src/sushi/relay/`)` and `SQLite Audit Table, WebSocket Event & `.env.example` Additions`) actually correct?**
  _`MemoryStore` has 29 INFERRED edges - model-reasoned connections that need verification._
- **Should `Project Sushi (`sushi`) — System Architecture & Design` be split into smaller, more focused modules?**
  _Cohesion score 0.10526315789473684 - nodes in this community are weakly interconnected._