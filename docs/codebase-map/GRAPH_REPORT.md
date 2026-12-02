# Graph Report - Sushi V2  (2026-12-02)

## Corpus Check
- 109 files · ~90,142 words
- Verdict: corpus is large enough that graph structure adds value.
- Unclassified: 10 file(s) not represented in the graph (top: (none) 6, .example 1, .template 1)

## Summary
- 1988 nodes · 4706 edges · 124 communities (91 shown, 33 thin omitted)
- Extraction: 83% EXTRACTED · 17% INFERRED · 0% AMBIGUOUS · INFERRED: 821 edges (avg confidence: 0.91)
- Token cost: 0 input · 0 output

## Graph Freshness
- Built from commit: `9a64548b`
- Run `git rev-parse HEAD` and compare to check if the graph is stale.
- Run `graphify update .` after code changes (no API cost).

## Community Hubs (Navigation)
- test_antigravity_bridge_single_flight_safety_gate_and_verification_pipeline
- create_app
- Project Sushi (`sushi`) — System Architecture & Design
- verify_phase1b.py
- clap_vad.py
- json
- config.py
- index.ts
- ChatMessage
- 002-wispr-hotkey-and-voice-fallback.md
- 003-forever-free-portable-architecture.md
- json
- sushi
- load_config
- Project Sushi (`Sushi`) — Session Summary & Execution Roadmap
- Deep Research & Blueprint Index
- app.js
- _make_test_app
- router.py
- .complete
- LLMRouter
- BannedModelError
- manifest.json
- TimerManager
- pipeline.py
- Sushi — Core Persona (`SOUL.md`)
- sw.js
- sushi/__init__.py
- BaseModel
- MockD1PreparedStatement
- os_primitives.py
- test_antigravity_safety_guard.py
- start_tunnel.py
- body/__init__.py
- package.json
- bridge/__init__.py
- compilerOptions
- validate_model_allowed
- MemoryStore
- app.py
- OriginAuthMiddleware
- verify_phase2.py
- config.py
- BrowserHarness
- safety.py
- clap_vad.py
- design.md
- test_safety_and_os_primitives.py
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
- .resolve_approval
- test_os_primitives_blocks_cwd_binary_hijack_and_com_release_order
- DelegationRequest
- McpSessionProtocol
- wispr_bridge.py
- test_real_mic_dsp_thresholds_sample_rate_resample_wake_worker_and_mic_test
- test_win64_sendinput_struct_size_handy_config_vad_float32_and_mic_reconnect
- Core Principles
- WakeDrainWorker
- argparse
- test_phase2_verification.py
- Project Sushi (`sushi`) — Master Agent Rules
- WatchdogSupervisor
- models.py
- _EphemeralTkCapturePill
- test_memory.py
- bridge/models.py
- pytest
- test_wake_drain.py
- Project Sushi (`sushi`) — Phased Functional Specification
- verify_phase3.py
- test_hybrid_funnel_mode_runs_tailscale_funnel_and_prints_relay_url
- IPRateLimiter
- ConfigError
- websocket_endpoint
- subprocess
- test_double_clap_dsp_positive_negative_and_cooldown
- test_voice_wake_worker_dispatches_wispr_and_groq_vad_paths
- AgyCliBackend
- 9. Phase 2 Local Windows Body, Safety Gate, Watchdog & Voice Contracts
- test_fast_path_bypasses_verification_and_p99_stays_under_50ms
- FastPathRouter
- test_watchdog_bounded_backoff_and_crash_loop_circuit_breaker
- sys
- Project Sushi (`sushi`) — Lessons Learned & Pitfall Guardrails
- Project Sushi (`sushi`) — Implementation Progress
- test_wispr_hotkey_releases_modifiers_and_routes_fast_path
- fast_path.py
- test_tunnel.py
- antigravity.py
- test_cli_watchdog_subcommand_invokes_supervisor
- test_os_primitives_run_shell_command_mocked_and_errors
- ADR 007: Generalized 4-Stage Cross-Model Verification Loop & Antigravity Bridge
- kill_proc_tree
- 10. Phase 2 Gate 5 (ACR Security, Win64 ABI, AnyIO & Watchdog Guardrails)
- _run
- test_safety_gate_red_approve_deny_and_fail_closed_timeout
- ADR 006: Local Windows Session 1 Body, Execution Broker, Watchdog & Voice Wake
- _stream_chat_turn
- test_watchdog_run_kills_orphan_on_cancel_passes_env_file_and_stays_under_25mb
- SushiConfig
- extract_tailscale_https_url
- ExecutionRequest
- test_safety_gate_classification_matrix
- ApprovalError
- test_null_json_fields_do_not_crash_router
- test_os_primitives_blocks_cwd_binary_hijack_and_com_release_order
- test_ws_delete_file_red_approval_card_deny_then_approve_and_pwa_contract

## God Nodes (most connected - your core abstractions)
1. `SushiConfig` - 89 edges
2. `MemoryStore` - 74 edges
3. `SafetyGate` - 71 edges
4. `create_app()` - 68 edges
5. `LLMRouter` - 56 edges
6. `BrowserHarness` - 39 edges
7. `FastPathRouter` - 38 edges
8. `SafetyTier` - 33 edges
9. `load_config()` - 32 edges
10. `CuaMcpBridge` - 30 edges

## Surprising Connections (you probably didn't know these)
- `7. Phase 1B Gate 5–6 (Live Cloudflare Worker, Tailscale Funnel & Sleep/Wake Findings)` --references--> `WakeDrainWorker`  [INFERRED]
  lessons.md → src/sushi/relay/wake_drain.py
- `4. Verified Late-2026 Free LLM Fallback Router (`src/sushi/core/router.py`)` --references--> `RouterExhaustedError`  [INFERRED]
  design.md → src/sushi/core/router.py
- `SQLite Audit Table, WebSocket Event & `.env.example` Additions` --references--> `MemoryStore`  [INFERRED]
  design.md → src/sushi/core/memory.py
- `Urgent Alerts (`src/sushi/channels/urgent_alerts.py`)` --references--> `AlertDeliveryError`  [INFERRED]
  design.md → src/sushi/channels/urgent_alerts.py
- `5. Verification Checklist` --references--> `WakeDrainWorker`  [INFERRED]
  docs/deploy_phase1b_relay.md → src/sushi/relay/wake_drain.py

## Import Cycles
- None detected.

## Communities (124 total, 33 thin omitted)

### Community 0 - "test_antigravity_bridge_single_flight_safety_gate_and_verification_pipeline"
Cohesion: 0.09
Nodes (14): _FakeProcess, _make_config(), test_agy_cli_backend_executes_stream_json_with_shell_false_and_no_bypass(), fake_exec(), test_agy_cli_backend_missing_binary_and_antigravity_cli_path_override(), test_agy_cli_backend_rss_headroom_preflight_blocks_spawn(), fake_exec(), test_agy_cli_backend_timeout_and_cancellation_kill_process_tree() (+6 more)

### Community 1 - "create_app"
Cohesion: 0.13
Nodes (5): create_app(), auth_me(), _require_cookie_auth(), voice_transcribe(), test_create_app_rejects_banned_stt_model()

### Community 2 - "Project Sushi (`sushi`) — System Architecture & Design"
Cohesion: 0.08
Nodes (26): 10. Phase 3 Verification Pipeline & Antigravity Bridge Contracts, 1. Portable Deployment Modes (`SUSHI_MODE`), 2. 4-Tier Execution Pyramid (Windows Interactive Session 1), 3. Hands-Free Wake & Voice Input, 4-Stage Pipeline & Antigravity Bridge Sequence, 4-Stage Verification Pipeline, 4. Verified Late-2026 Free LLM Fallback Router (`src/sushi/core/router.py`), 5. 3-Tier SQLite WAL+FTS5 + Markdown Memory (`src/sushi/core/memory.py`) (+18 more)

### Community 3 - "verify_phase1b.py"
Cohesion: 0.10
Nodes (21): _check_live_server_and_rss(), main(), _measure_process_tree_rss_mb(), _pick_port(), _run_cmd(), _assert_rss_within_budget(), _check_hybrid_e2e_wake_drain_and_rss(), _check_local_mode_server() (+13 more)

### Community 4 - "clap_vad.py"
Cohesion: 0.18
Nodes (6): _check_voice_wake_pipeline(), pcm_to_wav_bytes(), _resample_mono_int16(), SileroVadGate, _to_float32(), _to_int16()

### Community 5 - "json"
Cohesion: 0.07
Nodes (13): RelayClient, RelayClientError, RelayQueueItem, sign_origin_headers(), _make_hybrid_test_app(), test_hybrid_health_requires_origin_auth_and_reports_laptop_online(), test_hybrid_mode_requires_relay_secret_and_https_or_loopback_url(), test_hybrid_origin_middleware_blocks_missing_invalid_and_stale_signatures() (+5 more)

### Community 6 - "config.py"
Cohesion: 0.10
Nodes (11): Phase 1A — All-Local Core + Installable Sushi PWA (`[x]` Complete), Acceptance Gate, Functional Requirements, Phase 1A — All-Local Core + Installable Sushi PWA (`COMPLETE`), AlertDeliveryError, AlertSkipped, send_urgent_alert(), test_configured_ntfy_sends_priority_5_and_optional_click_url() (+3 more)

### Community 7 - "index.ts"
Cohesion: 0.06
Nodes (80): buildLogoutCookie(), buildSessionCookie(), checkEdgeRateLimit(), constantTimeEqual(), encoder, extractClientIp(), getCookie(), importSessionHmacKey() (+72 more)

### Community 8 - "ChatMessage"
Cohesion: 0.11
Nodes (10): _make_config(), test_429_triggers_immediate_failover_and_60s_cooldown(), test_5xx_performs_one_jittered_retry_before_failover(), fake_sleep(), test_critic_profile_excludes_gemini_family(), test_exhausted_providers_raises_structured_error(), test_fast_profile_happy_path_uses_gemini_38_flash(), handler() (+2 more)

### Community 13 - "json"
Cohesion: 0.17
Nodes (7): capture_evidence(), compute_file_sha256(), evidence_digest(), render_sandboxed_evidence(), sanitize_untrusted_text(), truncate_excerpt(), EvidenceBundle

### Community 16 - "load_config"
Cohesion: 0.13
Nodes (7): SushiMode, test_cli_rejects_non_loopback_bind_without_explicit_flag(), test_cli_status_prints_summary(), test_default_config_values(), test_loads_from_env_file_with_environ_override(), test_locked_security_flags_cannot_be_disabled(), test_valid_sushi_modes()

### Community 17 - "Project Sushi (`Sushi`) — Session Summary & Execution Roadmap"
Cohesion: 0.20
Nodes (9): 1. Core Architectural Decisions, 2. Completed vs. Current State, 3. `.env` Setup Checklist (`D:\Sushi V2\.env`), 4. Next Steps Execution Sequence, 5. Standard Cross-Chat Handoff Snippets, Project Sushi (`Sushi`) — Session Summary & Execution Roadmap, Step 1: Build Phase 1A in a Fresh Antigravity Chat, Step 2: Launch & Install Sushi on Your Phone (+1 more)

### Community 19 - "app.js"
Cohesion: 0.09
Nodes (27): appendMessage(), approvalsTray, appView, audioChunks, chatFeed, checkRelayHealth(), composerForm, connectWebSocket() (+19 more)

### Community 20 - "_make_test_app"
Cohesion: 0.13
Nodes (9): _make_test_app(), test_cookie_authenticated_ws_and_http_approvals(), test_health_and_pwa_static_shell(), test_login_cookie_attributes_and_ip_lockout(), test_pwa_png_icons_safe_area_and_mobile_js_guards(), test_voice_rejects_unauthenticated_before_reading_multipart(), test_voice_upload_requires_auth_enforces_10mb_and_forwards_to_groq(), test_websocket_query_secret_rejected_and_streaming_plus_red_cards_work() (+1 more)

### Community 21 - "router.py"
Cohesion: 0.22
Nodes (6): _build_gemini_body(), _Candidate, _CandidateAttemptError, ChatMessage, _extract_gemini_text(), _extract_openai_text()

### Community 22 - ".complete"
Cohesion: 0.13
Nodes (7): _run_live_smoke(), _profile_timeout(), ProviderFailure, RouterResponse, TaskProfile, test_no_keys_configured_raises_structured_error(), test_reasoning_profile_uses_gemini_25_pro_first()

### Community 23 - "LLMRouter"
Cohesion: 0.17
Nodes (4): _extract_sse_delta(), LLMRouter, StreamChunk, test_router_init_validates_banned_config_models()

### Community 24 - "BannedModelError"
Cohesion: 0.36
Nodes (5): _has_non_empty_evidence(), _matches_json_type(), run_deterministic_checks(), _validate_schema(), DeterministicCheckResult

### Community 25 - "manifest.json"
Cohesion: 0.20
Nodes (9): background_color, description, display, icons, name, scope, short_name, start_url (+1 more)

### Community 27 - "pipeline.py"
Cohesion: 0.17
Nodes (9): VerificationResult, VerificationSpec, AttemptFeedback, AttemptOutcome, _emit_async(), _invoke_action(), VerificationPipeline, verify_and_repair() (+1 more)

### Community 30 - "sushi/__init__.py"
Cohesion: 0.12
Nodes (5): _build_parser(), main(), _run_server(), test_cli_start_invokes_server_runner_on_loopback(), test_package_imports()

### Community 31 - "BaseModel"
Cohesion: 0.29
Nodes (3): ApprovalDecisionPayload, ChatPayload, LoginPayload

### Community 32 - "MockD1PreparedStatement"
Cohesion: 0.17
Nodes (3): 6. Phase 1B Gate 4 (Cloudflare Worker & Hybrid Relay Implementation Notes), MockD1Database, MockD1PreparedStatement

### Community 33 - "os_primitives.py"
Cohesion: 0.16
Nodes (12): Phase 2 — Local Windows Body, Wake/Wispr & 4-Tier GUI Pyramid (`[x]` Complete), create_workspace_item(), _default_activate_hwnd(), _default_enum_windows(), _default_read_clipboard(), _default_write_clipboard(), delete_workspace_item(), get_system_environment_tag() (+4 more)

### Community 34 - "test_antigravity_safety_guard.py"
Cohesion: 0.11
Nodes (7): DelegationMode, test_classify_delegation_tier_blocks_forbidden_auto_and_skip_permission_flags(), test_classify_delegation_tier_escalates_protected_paths_and_dirty_git_to_red(), test_classify_delegation_tier_plan_green_and_clean_accept_edits_yellow(), test_inspect_git_state_parses_porcelain_without_stripping_leading_space(), test_validate_workspace_paths_rejects_symlink_escape(), test_validate_workspace_paths_rejects_traversal_outside_and_symlink_escapes()

### Community 35 - "start_tunnel.py"
Cohesion: 0.19
Nodes (5): _print_banner(), render_qr_ascii(), select_provider(), start_tunnel(), TunnelError

### Community 36 - "body/__init__.py"
Cohesion: 0.17
Nodes (4): ApprovalDeniedError, ApprovalRequiredError, ApprovalTimeoutError, SafetyError

### Community 37 - "package.json"
Cohesion: 0.12
Nodes (18): @cloudflare/workers-types, typescript, vitest, wrangler, devDependencies, @cloudflare/workers-types@^5.20261127.1, typescript@^5.8.2, vitest@^3.1.1 (+10 more)

### Community 38 - "bridge/__init__.py"
Cohesion: 0.16
Nodes (11): _verify_attempt(), capture_git_diff_stat(), classify_delegation_tier(), GitState, inspect_git_state(), is_protected_path(), _parse_porcelain_paths(), _paths_overlap() (+3 more)

### Community 39 - "compilerOptions"
Cohesion: 0.13
Nodes (14): compilerOptions, exactOptionalPropertyTypes, lib, module, moduleResolution, noEmit, noFallthroughCasesInSwitch, noImplicitReturns (+6 more)

### Community 40 - "validate_model_allowed"
Cohesion: 0.10
Nodes (15): _check_banned_models(), BannedModelError, validate_model_allowed(), CrossModelCritic, CriticUnavailableError, Slice 2 — Stage 2 Deterministic Checks & Stage 3 Cross-Model ACR Critic, test_banned_models_rejected_at_runtime_and_startup(), test_validate_model_allowed_rejects_banned_provider() (+7 more)

### Community 41 - "MemoryStore"
Cohesion: 0.12
Nodes (4): _check_memory_fts_roundtrip(), MemoryStore, _sanitize_fts_query(), test_tier3_deny_and_path_traversal_and_expiry()

### Community 42 - "app.py"
Cohesion: 0.09
Nodes (12): 5. Phase 1B Gate 3 (Hybrid Relay Engineering Review Guardrails), OriginAuthMiddleware, auth_login(), _derive_signing_key(), extract_client_ip(), is_allowed_ws_origin(), is_https_connection(), _normalize_host_port() (+4 more)

### Community 43 - "OriginAuthMiddleware"
Cohesion: 0.21
Nodes (6): do_GET(), do_POST(), _send_json(), _extract_header(), _send_json_error(), verify_origin_headers()

### Community 44 - "verify_phase2.py"
Cohesion: 0.24
Nodes (8): _check_fast_path_benchmark(), _check_live_session1_hardware(), _check_no_torch_installed(), _check_red_tier_fail_closed(), _check_session1_installer_dry_run(), _check_watchdog_caps_and_circuit(), main(), _run_cmd()

### Community 46 - "BrowserHarness"
Cohesion: 0.07
Nodes (11): 8. Phase 2 Gate 3 (Windows Body & Voice Engineering Review Guardrails), BrowserCdpUnreachableError, BrowserHarness, _exec(), _exec(), _exec(), _exec(), CdpWebSocketProtocol (+3 more)

### Community 47 - "safety.py"
Cohesion: 0.21
Nodes (5): _all_arg_strings(), _arg_text(), _matches_red_pattern(), _normalize_hotkey(), _normalize_tokens()

### Community 48 - "clap_vad.py"
Cohesion: 0.20
Nodes (4): Typed Interfaces & Error Codes, AudioDeviceUnavailableError, iter_microphone_blocks(), select_input_stream_params()

### Community 49 - "design.md"
Cohesion: 0.24
Nodes (3): ADR 001: Official Meta WhatsApp Business Cloud API (`hermes whatsapp-cloud`), ADR 004: Installable Sushi PWA Mobile App (Superseding ADR 001 for Phase 1A), ADR 005: Forever-Free Cloudflare Hybrid Relay (`SUSHI_MODE=hybrid`)

### Community 50 - "test_safety_and_os_primitives.py"
Cohesion: 0.17
Nodes (7): _make_memory(), test_config_loads_phase2_aliases_and_rejects_excess_watchdog_hard_mb(), test_memory_expire_approval_and_audit_and_listener(), test_os_primitives_allowlist_and_workspace_jail(), test_os_primitives_delete_workspace_item_jailed_and_rejects_escape(), test_safety_gate_blocks_snake_camel_urls_lolbins_and_paths(), test_safety_gate_close_and_emit_failure_and_memory_listener_isolation()

### Community 51 - "CuaMcpBridge"
Cohesion: 0.11
Nodes (6): _run(), _ActiveBridge, BridgeUnavailableError, CuaMcpBridge, reap_idle(), UiaAction

### Community 52 - "test_cua_mcp.py"
Cohesion: 0.06
Nodes (9): _FakeMcpSession, _make_memory(), test_cua_mcp_cross_task_reap_uses_same_owner_task_and_evicts_broken(), test_cua_mcp_lazy_spawn_fallback_and_idle_reap(), _session_factory(), test_cua_mcp_missing_binary_and_session0_raise_bridge_unavailable(), test_cua_mcp_safety_gate_amber_abort_and_red_fail_closed(), _session_factory() (+1 more)

### Community 53 - "Phase 1B Deployment Guide — Forever-Free 24/7 Cloudflare Hybrid Relay (`SUSHI_MODE=hybrid`)"
Cohesion: 0.29
Nodes (6): 1. Prerequisites, 2. Provision Cloudflare D1 & Worker (`relay/`), 3. Set Worker Secrets (NEVER in `wrangler.toml`), 4. Configure Local Laptop (`.env`) & Tailscale Funnel, 5. Verification Checklist, Phase 1B Deployment Guide — Forever-Free 24/7 Cloudflare Hybrid Relay (`SUSHI_MODE=hybrid`)

### Community 54 - "FastPathRouter"
Cohesion: 0.11
Nodes (12): _bench(), _make_temp_memory(), _bench(), OSHandlers, SafetyGate, _make_memory(), test_fast_path_1000_query_p99_under_50ms(), test_fast_path_green_intents_and_timers() (+4 more)

### Community 55 - "test_stream_failover_before_first_token_and_midstream_abort"
Cohesion: 0.15
Nodes (4): MidStreamError, _openai_endpoint(), RouterError, test_stream_failover_before_first_token_and_midstream_abort()

### Community 56 - "test_os_primitives_volume_lock_windows_and_clipboard_mocked"
Cohesion: 0.15
Nodes (6): Complete Execution Safety Tier Matrix, focus_window_by_title(), list_windows(), read_clipboard(), write_clipboard(), test_os_primitives_volume_lock_windows_and_clipboard_mocked()

### Community 58 - "SushiConfig"
Cohesion: 0.09
Nodes (12): _FakeCdpWebSocket, _make_memory(), _mock_cdp_transport(), _handler(), test_browser_harness_attach_only_cdp_operations(), test_browser_harness_bounded_headless_headroom_and_cleanup(), _headless_transport(), test_browser_harness_dead_ws_recovery_timeout_and_loopback_validation() (+4 more)

### Community 59 - "DoubleClapDetector"
Cohesion: 0.16
Nodes (4): BlockTelemetry, DoubleClapDetector, run_mic_diagnostic(), WakeEvent

### Community 62 - "fast_path.py"
Cohesion: 0.12
Nodes (6): Double-Clap DSP, Silero VAD & Voice Handoff (`src/sushi/voice/`), FastPathResult, _compute(), _format_number(), normalize_fast_path_text(), try_fast_path()

### Community 63 - "test_verification_pipeline.py"
Cohesion: 0.11
Nodes (12): _run(), fake_alert(), AlertSent, _make_config(), test_pipeline_bounded_repair_succeeds_on_attempt_2(), critic_handler(), fake_alert(), on_fail() (+4 more)

### Community 64 - "VoiceWakeWorker"
Cohesion: 0.14
Nodes (7): Key Phase 2 Deliverables, Next Session Boot Checklist, Project Sushi (`sushi`) — Phase 2 → Phase 3–4 Session Handoff, Verified Phase 2 Baseline, VoiceWakeWorker, _dispatch(), _spawn()

### Community 66 - "test_os_primitives_blocks_cwd_binary_hijack_and_com_release_order"
Cohesion: 0.22
Nodes (3): launch_allowlisted_app(), lock_workstation(), resolve_safe_executable()

### Community 67 - "DelegationRequest"
Cohesion: 0.14
Nodes (11): Phase 3 — Generalized 4-Stage Verification Loop & Antigravity Bridge (`[ ]` In Progress), AntigravityBackend, AntigravityBridge, _guarded_exec(), BridgeBusyError, DelegationRequest, DelegationResult, Part B — Antigravity Bridge & Phase 3 E2E Verification (Gate 4B / Chat 3: Slices 4–6) (+3 more)

### Community 68 - "McpSessionProtocol"
Cohesion: 0.15
Nodes (3): _default_session_factory(), McpSessionProtocol, _StdioMcpSession

### Community 69 - "wispr_bridge.py"
Cohesion: 0.10
Nodes (14): _run_voice(), _default_http_client_factory(), _default_win32_key_event(), DictationResult, _HARDWAREINPUT, _INPUT, _INPUT_UNION, _KEYBDINPUT (+6 more)

### Community 72 - "Core Principles"
Cohesion: 0.15
Nodes (12): Core Principles, Development Workflow & Quality Gates, Governance, I. Forever-Free, Open-Source Portability (NON-NEGOTIABLE), II. Low-RAM Discipline (`<= 384 MB` Target / `500 MB` Hard Cap), III. Windows Interactive Session 1 Execution, IV. Tiered Permission Gates & Locked Security Defaults, Project Sushi Constitution (+4 more)

### Community 74 - "argparse"
Cohesion: 0.29
Nodes (3): download_silero_vad(), main(), main()

### Community 76 - "Project Sushi (`sushi`) — Master Agent Rules"
Cohesion: 0.25
Nodes (7): 1. Environment, Paths & Cross-Machine Rules, 2. Graphify-First Codebase Navigation Rule, 3. Permanent Architectural Laws (Summary), 4. Mandatory Start-of-Chat & End-of-Chat Handoff Protocol, End of Every Chat, Project Sushi (`sushi`) — Master Agent Rules, Start of Every Chat

### Community 77 - "WatchdogSupervisor"
Cohesion: 0.15
Nodes (5): _run(), run_watchdog_cli(), WatchdogSnapshot, WatchdogState, WatchdogSupervisor

### Community 78 - "models.py"
Cohesion: 0.15
Nodes (6): Typed Data Models & Error Contracts, VerificationCircuitOpenError, VerificationError, VerificationStatus, Part A — 4-Stage Cross-Model Verification Loop (Gate 4A / Chat 2: Slices 1–3), Slice 1 — Phase 3 Config, SQLite `verification_runs` Audit & Stage 1 Evidence Sandbox

### Community 79 - "_EphemeralTkCapturePill"
Cohesion: 0.13
Nodes (3): CapturePillProtocol, _default_pill_factory(), _EphemeralTkCapturePill

### Community 80 - "test_memory.py"
Cohesion: 0.27
Nodes (5): _setup_store(), test_fts5_bm25_recall_and_12k_prompt_budget(), test_tier1_window_prunes_to_20_turns_and_6000_chars(), test_tier3_markdown_write_requires_red_approval_and_is_idempotent(), test_wal_pragmas_and_user_md_bootstrap()

### Community 81 - "bridge/models.py"
Cohesion: 0.13
Nodes (6): BridgeError, BridgeEvent, BridgeSafetyError, BridgeTimeoutError, BridgeUnavailableError, test_bridge_error_codes_and_delegation_mode_flags()

### Community 82 - "pytest"
Cohesion: 0.21
Nodes (6): _setup_memory(), test_config_loads_phase3_agy_fields_and_enforces_verification_bounds(), test_deterministic_checks_fail_on_exit_empty_missing_path_schema_and_banned_model(), test_deterministic_checks_pass_when_exit_paths_schema_and_models_valid(), test_evidence_capture_truncates_hashes_and_nonce_sandboxes_injections(), test_memory_verification_runs_table_and_tier3_untouched()

### Community 83 - "test_wake_drain.py"
Cohesion: 0.10
Nodes (6): test_pwa_sleep_banner_sse_fallback_and_sw_exclusions(), test_local_mode_never_creates_wake_drain_worker(), test_memory_relay_event_idempotency(), handler(), test_wake_drain_exponential_backoff_on_worker_errors(), test_wake_drain_strict_fifo_commit_before_ack_and_flaky_ack_idempotency()

### Community 84 - "Project Sushi (`sushi`) — Phased Functional Specification"
Cohesion: 0.18
Nodes (11): Acceptance Gate, Acceptance Gate, Acceptance Gate, Functional Requirements, Functional Requirements, Overview, Phase 0 — Greenfield Setup & Persistent Environment (`COMPLETE`), Phase 1B — Forever-Free 24/7 Cloudflare Hybrid Relay (`COMPLETE`) (+3 more)

### Community 85 - "verify_phase3.py"
Cohesion: 0.22
Nodes (10): _check_adversarial_verification_suite(), _check_antigravity_bridge_safety_and_cleanup(), _check_fast_path_benchmark_with_verification(), _check_integrated_live_rss_mb(), _check_live_smoke(), _check_no_torch_installed(), main(), _pick_free_port() (+2 more)

### Community 86 - "test_hybrid_funnel_mode_runs_tailscale_funnel_and_prints_relay_url"
Cohesion: 0.17
Nodes (4): _load_env_hint(), main(), test_funnel_flag_requires_running_tailscale(), test_hybrid_funnel_mode_runs_tailscale_funnel_and_prints_relay_url()

### Community 88 - "ConfigError"
Cohesion: 0.12
Nodes (7): ConfigError, load_config(), _parse_bool(), _parse_int(), SecurityPolicyError, test_invalid_sushi_mode_raises(), test_ram_ceiling_enforcement()

### Community 89 - "websocket_endpoint"
Cohesion: 0.31
Nodes (9): _approval_to_event(), _broadcast(), _broadcast_approval_resolved(), list_approvals(), resolve_approval_http(), _send_ws_json(), websocket_endpoint(), _run_user_turn() (+1 more)

### Community 91 - "subprocess"
Cohesion: 0.24
Nodes (5): find_graphify_executable(), main(), update_graph(), _default_spawn(), _default_git_runner()

### Community 92 - "test_double_clap_dsp_positive_negative_and_cooldown"
Cohesion: 0.21
Nodes (6): _make_clap_impulse(), _pcm_to_wav_bytes(), _silence(), _sustained_speech(), test_double_clap_dsp_positive_negative_and_cooldown(), test_silero_vad_onnx_gating_and_in_memory_wav()

### Community 94 - "AgyCliBackend"
Cohesion: 0.24
Nodes (3): AgyCliBackend, parse_stream_json_events(), BridgeMemoryBudgetError

### Community 95 - "9. Phase 2 Local Windows Body, Safety Gate, Watchdog & Voice Contracts"
Cohesion: 0.50
Nodes (4): 9. Phase 2 Local Windows Body, Safety Gate, Watchdog & Voice Contracts, Module Boundaries (`src/sushi/body/` & `src/sushi/voice/`), Phase 2 Environment Variables (`.env.example`), Watchdog State Machine (`src/sushi/body/watchdog.py`)

### Community 96 - "test_fast_path_bypasses_verification_and_p99_stays_under_50ms"
Cohesion: 0.22
Nodes (4): VerificationRunRecord, test_fast_path_bypasses_verification_and_p99_stays_under_50ms(), handler(), test_selective_verify_chat_broadcasts_verification_failed_over_ws()

### Community 97 - "FastPathRouter"
Cohesion: 0.27
Nodes (8): Part A — Generalized 4-Stage Cross-Model Verification Loop (`src/sushi/verification/`), Explicit Phase 4 Exclusions (Out of Scope for Phase 3), Functional Requirements, Non-Functional Requirements & Acceptance Gate, Phase 3 — Generalized 4-Stage Verification Loop & Antigravity Bridge (`IN PROGRESS — SPEC LOCKED`), FastPathRouter, RouterExhaustedError, Slice 6 — End-to-End Phase 3 Verification Gate & Closure

### Community 98 - "test_watchdog_bounded_backoff_and_crash_loop_circuit_breaker"
Cohesion: 0.19
Nodes (5): _make_config(), test_watchdog_bounded_backoff_and_crash_loop_circuit_breaker(), test_watchdog_cli_main_and_keyboard_interrupt(), test_watchdog_soft_reap_and_two_sample_hard_kill_hysteresis(), _fake_alert()

### Community 99 - "sys"
Cohesion: 0.18
Nodes (3): test_install_session1_task_ps1_dry_run(), test_verify_phase2_offline_checks_pass(), test_verify_phase3_offline_checks_pass()

### Community 100 - "Project Sushi (`sushi`) — Lessons Learned & Pitfall Guardrails"
Cohesion: 0.22
Nodes (9): 12. Phase 3 Gate 4A (4-Stage Cross-Model Verification Loop), 13. Phase 3 Gate 4B (Antigravity CLI Bridge & Verification Gate), 1. `sushi-v1-archive` Architectural & Code Pitfalls (DO NOT REPEAT), 2. Retired / Banned Late-2026 LLM Endpoints (HARD REJECT), 3. Workspace & Tooling Notes, 4. Phase 1A Gate 5 (ACR Security & Mobile PWA Guardrails), 7. Phase 1B Gate 5–6 (Live Cloudflare Worker, Tailscale Funnel & Sleep/Wake Findings), 9. Phase 2 Gate 4B (Cua/MCP, CDP Browser, Voice Wake & Coverage Verification Notes) (+1 more)

### Community 101 - "Project Sushi (`sushi`) — Implementation Progress"
Cohesion: 0.17
Nodes (8): Phase 0 — Greenfield Setup & Persistent Environment (`[x]` Complete), Phase 1B — Cloudflare Worker 24/7 Hybrid Relay (`SUSHI_MODE=hybrid`) (`[x]` Complete), Phase 4 — Hardening, BYO Linux Split Bundle & 72h Soak Test (`[ ]` Pending), Post-Core Polish Backlog (Deferred Until After Core Agent Phases), Project Sushi (`sushi`) — Implementation Progress, Key Documents, Project Sushi (`sushi`), Quick Start

### Community 102 - "test_wispr_hotkey_releases_modifiers_and_routes_fast_path"
Cohesion: 0.16
Nodes (4): _make_memory(), test_wispr_groq_fallback_and_banned_model_rejection(), _groq_transport(), test_wispr_hotkey_releases_modifiers_and_routes_fast_path()

### Community 103 - "fast_path.py"
Cohesion: 0.26
Nodes (5): _default_pycaw_endpoint(), get_master_volume(), _run_with_endpoint(), set_master_volume(), set_mute()

### Community 104 - "test_tunnel.py"
Cohesion: 0.20
Nodes (4): extract_trycloudflare_url(), test_extract_trycloudflare_url(), test_render_qr_ascii_produces_non_empty_grid(), test_select_provider_prefers_tailscale_then_cloudflared()

### Community 105 - "antigravity.py"
Cohesion: 0.22
Nodes (4): SafetyTier, BackendExecutionResult, _is_explicit_path(), resolve_agy_executable()

### Community 106 - "test_cli_watchdog_subcommand_invokes_supervisor"
Cohesion: 0.20
Nodes (3): test_cli_watchdog_subcommand_invokes_supervisor(), test_kill_proc_tree_terminates_then_force_kills_survivors(), test_process_tree_rss_mb_aggregates_and_handles_exited()

### Community 108 - "ADR 007: Generalized 4-Stage Cross-Model Verification Loop & Antigravity Bridge"
Cohesion: 0.40
Nodes (5): ADR 007: Generalized 4-Stage Cross-Model Verification Loop & Antigravity Bridge, Consequences & Hard Invariants, Considered Alternatives, Decision, Part B — Antigravity Bridge (`src/sushi/bridge/`)

### Community 109 - "kill_proc_tree"
Cohesion: 0.20
Nodes (10): Project Sushi (`sushi`) — Canonical Glossary, Architecture & Dependency DAG (Zero Cycles), Phase 3 Implementation Plan — Generalized 4-Stage Cross-Model Verification Loop & Antigravity Bridge, `speckit-analyze` & `gstack-plan-eng-review` Audit Findings (Baked Into Slices), Vertical Slices & RAM Impact Summary, kill_proc_tree(), _parse_critic_verdict(), _fail_closed() (+2 more)

### Community 113 - "ADR 006: Local Windows Session 1 Body, Execution Broker, Watchdog & Voice Wake"
Cohesion: 0.50
Nodes (3): ADR 006: Local Windows Session 1 Body, Execution Broker, Watchdog & Voice Wake, Consequences, Decision

### Community 114 - "_stream_chat_turn"
Cohesion: 0.18
Nodes (8): 11. Phase 2 Gate 6 (Live Windows Session 1 Smoke Hotfixes), chat_sse(), event_stream(), _parse_profile(), _stream_chat_turn(), _verify_action(), _voice_agent_fallback(), _read_json_payload()

### Community 116 - "SushiConfig"
Cohesion: 0.24
Nodes (4): Acceptance Gate, Functional Requirements, Phase 2 — Local Windows Body, Wake/Wispr & 4-Tier GUI Pyramid (`IN PROGRESS — SPEC LOCKED`), SushiConfig

### Community 117 - "extract_tailscale_https_url"
Cohesion: 0.40
Nodes (3): extract_tailscale_https_url(), _probe_tailscale(), test_extract_tailscale_https_url()

## Knowledge Gaps
- **1 isolated node(s):** `sushi`
  These have ≤1 connection - possible missing edges or undocumented components. (Counts symbols only; 939 node(s) total have ≤1 connection when file, concept and rationale nodes are included.)
- **33 thin communities (<3 nodes) omitted from report** — run `graphify query` to explore isolated nodes.

## Suggested Questions
_Questions this graph is uniquely positioned to answer:_

- **Why does `SushiConfig` connect `SushiConfig` to `test_antigravity_bridge_single_flight_safety_gate_and_verification_pipeline`, `create_app`, `verify_phase1b.py`, `clap_vad.py`, `json`, `config.py`, `ChatMessage`, `load_config`, `_make_test_app`, `.complete`, `LLMRouter`, `pipeline.py`, `sushi/__init__.py`, `validate_model_allowed`, `app.py`, `verify_phase2.py`, `config.py`, `BrowserHarness`, `CuaMcpBridge`, `test_cua_mcp.py`, `FastPathRouter`, `SushiConfig`, `test_voice_wake_edge_cases_handy_win32_sendinput_and_ort`, `test_verification_pipeline.py`, `DelegationRequest`, `McpSessionProtocol`, `wispr_bridge.py`, `test_real_mic_dsp_thresholds_sample_rate_resample_wake_worker_and_mic_test`, `WatchdogSupervisor`, `models.py`, `pytest`, `test_wake_drain.py`, `verify_phase3.py`, `ConfigError`, `test_voice_wake_worker_dispatches_wispr_and_groq_vad_paths`, `AgyCliBackend`, `test_watchdog_bounded_backoff_and_crash_loop_circuit_breaker`, `test_wispr_hotkey_releases_modifiers_and_routes_fast_path`, `antigravity.py`, `test_cli_watchdog_subcommand_invokes_supervisor`, `_run`, `test_ws_delete_file_red_approval_card_deny_then_approve_and_pwa_contract`?**
  _High betweenness centrality (0.123) - this node is a cross-community bridge._
- **Are the 61 inferred relationships involving `SushiConfig` (e.g. with `_check_red_tier_fail_closed()` and `_check_voice_wake_pipeline()`) actually correct?**
  _`SushiConfig` has 61 INFERRED edges - model-reasoned connections that need verification._
- **What connects `sushi` to the rest of the system?**
  _1 weakly-connected nodes found - possible documentation gaps or missing edges._
- **Should `test_antigravity_bridge_single_flight_safety_gate_and_verification_pipeline` be split into smaller, more focused modules?**
  _Cohesion score 0.09359605911330049 - nodes in this community are weakly interconnected._
- **Why does `MemoryStore` connect `MemoryStore` to `test_antigravity_bridge_single_flight_safety_gate_and_verification_pipeline`, `create_app`, `Project Sushi (`sushi`) — System Architecture & Design`, `json`, `_make_test_app`, `pipeline.py`, `body/__init__.py`, `app.py`, `config.py`, `test_safety_and_os_primitives.py`, `test_cua_mcp.py`, `FastPathRouter`, `ApprovalRecord`, `SushiConfig`, `test_verification_pipeline.py`, `.resolve_approval`, `WakeDrainWorker`, `models.py`, `test_memory.py`, `pytest`, `test_wake_drain.py`, `test_fast_path_bypasses_verification_and_p99_stays_under_50ms`, `test_wispr_hotkey_releases_modifiers_and_routes_fast_path`, `10. Phase 2 Gate 5 (ACR Security, Win64 ABI, AnyIO & Watchdog Guardrails)`?**
  _High betweenness centrality (0.117) - this node is a cross-community bridge._
- **Are the 28 inferred relationships involving `MemoryStore` (e.g. with `Local FastAPI Hybrid Additions (`src/sushi/relay/`)` and `SQLite Audit Table, WebSocket Event & `.env.example` Additions`) actually correct?**
  _`MemoryStore` has 28 INFERRED edges - model-reasoned connections that need verification._
- **Should `create_app` be split into smaller, more focused modules?**
  _Cohesion score 0.1323529411764706 - nodes in this community are weakly interconnected._