# Graph Report - Sushi V2  (2026-12-02)

## Corpus Check
- 101 files · ~83,593 words
- Verdict: corpus is large enough that graph structure adds value.
- Unclassified: 10 file(s) not represented in the graph (top: (none) 6, .example 1, .template 1)

## Summary
- 1818 nodes · 4201 edges · 117 communities (91 shown, 26 thin omitted)
- Extraction: 83% EXTRACTED · 17% INFERRED · 0% AMBIGUOUS · INFERRED: 715 edges (avg confidence: 0.91)
- Token cost: 0 input · 0 output

## Graph Freshness
- Built from commit: `8c654db7`
- Run `git rev-parse HEAD` and compare to check if the graph is stale.
- Run `graphify update .` after code changes (no API cost).

## Community Hubs (Navigation)
- BrowserCdpUnreachableError
- create_app
- Project Sushi (`sushi`) — System Architecture & Design
- verify_phase1b.py
- clap_vad.py
- test_hybrid_config_and_auth.py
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
- app.py
- MockD1PreparedStatement
- delete_workspace_item
- CdpWebSocketProtocol
- start_tunnel.py
- body/__init__.py
- package.json
- test_cua_mcp_stdio_session_and_convenience_methods
- compilerOptions
- validate_model_allowed
- MemoryStore
- auth.py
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
- router.py
- test_os_primitives_volume_lock_windows_and_clipboard_mocked
- memory.py
- SushiConfig
- DoubleClapDetector
- AudioDeviceUnavailableError
- test_voice_wake_edge_cases_handy_win32_sendinput_and_ort
- fast_path.py
- test_verification_pipeline.py
- VoiceWakeWorker
- .close
- test_os_primitives_blocks_cwd_binary_hijack_and_com_release_order
- Part B — Antigravity Bridge & Phase 3 E2E Verification (Gate 4B / Chat 3: Slices 4–6)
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
- _handler
- pytest
- test_wake_drain.py
- Project Sushi (`sushi`) — Phased Functional Specification
- Project Sushi (`sushi`) — Implementation Progress
- test_hybrid_funnel_mode_runs_tailscale_funnel_and_prints_relay_url
- IPRateLimiter
- ConfigError
- websocket_endpoint
- SafetyGate
- test_double_clap_dsp_positive_negative_and_cooldown
- test_voice_wake_worker_dispatches_wispr_and_groq_vad_paths
- OriginAuthMiddleware
- 9. Phase 2 Local Windows Body, Safety Gate, Watchdog & Voice Contracts
- extract_client_ip
- test_exhausted_providers_raises_structured_error
- test_watchdog.py
- pathlib
- Project Sushi (`sushi`) — Lessons Learned & Pitfall Guardrails
- README.md
- test_wispr_hotkey_releases_modifiers_and_routes_fast_path
- fast_path.py
- test_stream_failover_before_first_token_and_midstream_abort
- 7. Phase 1A PWA Server, WebSocket Envelope, Urgent Alerts & Tunnel Contracts
- CuaMcpBridge
- 8. Phase 1B Cloudflare Hybrid Relay Contracts (`SUSHI_MODE=hybrid`)
- ADR 007: Generalized 4-Stage Cross-Model Verification Loop & Antigravity Bridge
- CriticVerdict
- _default_win32_key_event
- Project Sushi Constitution
- 10. Phase 3 Verification Pipeline & Antigravity Bridge Contracts
- ADR 006: Local Windows Session 1 Body, Execution Broker, Watchdog & Voice Wake
- _read_json_payload
- WatchdogCapExceededError
- Functional Requirements

## God Nodes (most connected - your core abstractions)
1. `SushiConfig` - 81 edges
2. `MemoryStore` - 71 edges
3. `create_app()` - 68 edges
4. `SafetyGate` - 66 edges
5. `LLMRouter` - 52 edges
6. `BrowserHarness` - 39 edges
7. `FastPathRouter` - 37 edges
8. `load_config()` - 30 edges
9. `CuaMcpBridge` - 30 edges
10. `OSPrimitiveError` - 27 edges

## Surprising Connections (you probably didn't know these)
- `SQLite Audit Table, WebSocket Event & `.env.example` Additions` --references--> `MemoryStore`  [INFERRED]
  design.md → src/sushi/core/memory.py
- `4. Verified Late-2026 Free LLM Fallback Router (`src/sushi/core/router.py`)` --references--> `RouterExhaustedError`  [INFERRED]
  design.md → src/sushi/core/router.py
- `Urgent Alerts (`src/sushi/channels/urgent_alerts.py`)` --references--> `AlertDeliveryError`  [INFERRED]
  design.md → src/sushi/channels/urgent_alerts.py
- `Phase 3 — Generalized 4-Stage Verification Loop & Antigravity Bridge (`[ ]` In Progress)` --references--> `SafetyGate`  [INFERRED]
  implementationprogress.md → src/sushi/body/safety.py
- `Slice 6 — End-to-End Phase 3 Verification Gate & Closure` --references--> `RouterExhaustedError`  [INFERRED]
  tasks.md → src/sushi/core/router.py

## Import Cycles
- None detected.

## Communities (117 total, 26 thin omitted)

### Community 0 - "BrowserCdpUnreachableError"
Cohesion: 0.27
Nodes (3): 8. Phase 2 Gate 3 (Windows Body & Voice Engineering Review Guardrails), BrowserCdpUnreachableError, _exec()

### Community 1 - "create_app"
Cohesion: 0.15
Nodes (11): 11. Phase 2 Gate 6 (Live Windows Session 1 Smoke Hotfixes), create_app(), auth_me(), chat_sse(), event_stream(), _parse_profile(), _require_cookie_auth(), _stream_chat_turn() (+3 more)

### Community 2 - "Project Sushi (`sushi`) — System Architecture & Design"
Cohesion: 0.20
Nodes (10): 1. Portable Deployment Modes (`SUSHI_MODE`), 2. 4-Tier Execution Pyramid (Windows Interactive Session 1), 3. Hands-Free Wake & Voice Input, 4-Stage Verification Pipeline, 4. Verified Late-2026 Free LLM Fallback Router (`src/sushi/core/router.py`), 5. 3-Tier SQLite WAL+FTS5 + Markdown Memory (`src/sushi/core/memory.py`), 6. Safety Gates & Generalized 4-Stage Verification Loop, Memory Budget (`local` Mode on HP EliteBook 840 G2) (+2 more)

### Community 3 - "verify_phase1b.py"
Cohesion: 0.16
Nodes (11): _assert_rss_within_budget(), _check_hybrid_e2e_wake_drain_and_rss(), _check_local_mode_server(), main(), _measure_process_tree_rss_mb(), _pick_free_port(), _run_cmd(), _terminate_proc() (+3 more)

### Community 4 - "clap_vad.py"
Cohesion: 0.16
Nodes (6): _check_voice_wake_pipeline(), pcm_to_wav_bytes(), _resample_mono_int16(), SileroVadGate, _to_float32(), _to_int16()

### Community 5 - "test_hybrid_config_and_auth.py"
Cohesion: 0.15
Nodes (9): sign_origin_headers(), _make_hybrid_test_app(), test_hybrid_health_requires_origin_auth_and_reports_laptop_online(), test_hybrid_mode_requires_relay_secret_and_https_or_loopback_url(), test_hybrid_origin_middleware_blocks_missing_invalid_and_stale_signatures(), test_hybrid_signed_http_sse_chat_voice_and_ws_proxy_succeed(), test_local_mode_disables_docs_and_checks_auth_before_json_parse(), test_local_mode_does_not_require_origin_headers() (+1 more)

### Community 6 - "config.py"
Cohesion: 0.10
Nodes (10): Phase 1A — All-Local Core + Installable Sushi PWA (`[x]` Complete), Acceptance Gate, Functional Requirements, Phase 1A — All-Local Core + Installable Sushi PWA (`COMPLETE`), AlertDeliveryError, AlertSkipped, send_urgent_alert(), test_configured_ntfy_sends_priority_5_and_optional_click_url() (+2 more)

### Community 7 - "index.ts"
Cohesion: 0.06
Nodes (80): buildLogoutCookie(), buildSessionCookie(), checkEdgeRateLimit(), constantTimeEqual(), encoder, extractClientIp(), getCookie(), importSessionHmacKey() (+72 more)

### Community 8 - "ChatMessage"
Cohesion: 0.10
Nodes (9): _make_config(), test_429_triggers_immediate_failover_and_60s_cooldown(), test_critic_profile_excludes_gemini_family(), test_fast_profile_happy_path_uses_gemini_38_flash(), handler(), test_null_json_fields_do_not_crash_router(), test_provider_override_uses_provider_default_model_and_infer_nim(), test_reasoning_profile_uses_gemini_25_pro_first() (+1 more)

### Community 13 - "json"
Cohesion: 0.17
Nodes (7): capture_evidence(), compute_file_sha256(), evidence_digest(), render_sandboxed_evidence(), sanitize_untrusted_text(), truncate_excerpt(), EvidenceBundle

### Community 16 - "load_config"
Cohesion: 0.09
Nodes (11): load_config(), SushiMode, test_cli_rejects_non_loopback_bind_without_explicit_flag(), test_cli_start_invokes_server_runner_on_loopback(), test_cli_status_prints_summary(), test_default_config_values(), test_invalid_sushi_mode_raises(), test_loads_from_env_file_with_environ_override() (+3 more)

### Community 17 - "Project Sushi (`Sushi`) — Session Summary & Execution Roadmap"
Cohesion: 0.20
Nodes (9): 1. Core Architectural Decisions, 2. Completed vs. Current State, 3. `.env` Setup Checklist (`D:\Sushi V2\.env`), 4. Next Steps Execution Sequence, 5. Standard Cross-Chat Handoff Snippets, Project Sushi (`Sushi`) — Session Summary & Execution Roadmap, Step 1: Build Phase 1A in a Fresh Antigravity Chat, Step 2: Launch & Install Sushi on Your Phone (+1 more)

### Community 19 - "app.js"
Cohesion: 0.09
Nodes (27): appendMessage(), approvalsTray, appView, audioChunks, chatFeed, checkRelayHealth(), composerForm, connectWebSocket() (+19 more)

### Community 20 - "_make_test_app"
Cohesion: 0.09
Nodes (13): _make_test_app(), test_cookie_authenticated_ws_and_http_approvals(), test_create_app_rejects_banned_stt_model(), test_health_and_pwa_static_shell(), test_login_cookie_attributes_and_ip_lockout(), test_pwa_png_icons_safe_area_and_mobile_js_guards(), test_server_broadcasts_expired_red_card_and_cancels_timers_on_shutdown(), test_voice_rejects_unauthenticated_before_reading_multipart() (+5 more)

### Community 21 - "router.py"
Cohesion: 0.20
Nodes (7): _build_gemini_body(), _Candidate, _CandidateAttemptError, ChatMessage, _extract_gemini_text(), _extract_openai_text(), _extract_sse_delta()

### Community 22 - ".complete"
Cohesion: 0.22
Nodes (3): ProviderFailure, RouterExhaustedError, test_no_keys_configured_raises_structured_error()

### Community 23 - "LLMRouter"
Cohesion: 0.17
Nodes (7): Architecture & Dependency DAG (Zero Cycles), Phase 3 Implementation Plan — Generalized 4-Stage Cross-Model Verification Loop & Antigravity Bridge, `speckit-analyze` & `gstack-plan-eng-review` Audit Findings (Baked Into Slices), Vertical Slices & RAM Impact Summary, _run_live_smoke(), LLMRouter, test_router_init_validates_banned_config_models()

### Community 24 - "BannedModelError"
Cohesion: 0.22
Nodes (7): BannedModelError, _has_non_empty_evidence(), _matches_json_type(), run_deterministic_checks(), _validate_schema(), test_banned_models_rejected_at_runtime_and_startup(), test_validate_model_allowed_rejects_banned_provider()

### Community 25 - "manifest.json"
Cohesion: 0.20
Nodes (9): background_color, description, display, icons, name, scope, short_name, start_url (+1 more)

### Community 27 - "pipeline.py"
Cohesion: 0.15
Nodes (11): Typed Data Models & Error Contracts, DeterministicCheckResult, VerificationResult, VerificationSpec, AttemptFeedback, AttemptOutcome, _emit_async(), _invoke_action() (+3 more)

### Community 30 - "sushi/__init__.py"
Cohesion: 0.17
Nodes (4): _build_parser(), main(), _run_server(), test_package_imports()

### Community 31 - "app.py"
Cohesion: 0.13
Nodes (3): ApprovalDecisionPayload, ChatPayload, LoginPayload

### Community 32 - "MockD1PreparedStatement"
Cohesion: 0.17
Nodes (3): 6. Phase 1B Gate 4 (Cloudflare Worker & Hybrid Relay Implementation Notes), MockD1Database, MockD1PreparedStatement

### Community 33 - "delete_workspace_item"
Cohesion: 0.25
Nodes (6): create_workspace_item(), delete_workspace_item(), _resolve_workspace_path(), _validate_workspace_segment(), test_os_primitives_allowlist_and_workspace_jail(), test_os_primitives_delete_workspace_item_jailed_and_rejects_escape()

### Community 35 - "start_tunnel.py"
Cohesion: 0.11
Nodes (12): extract_tailscale_https_url(), extract_trycloudflare_url(), _print_banner(), _probe_tailscale(), render_qr_ascii(), select_provider(), start_tunnel(), TunnelError (+4 more)

### Community 36 - "body/__init__.py"
Cohesion: 0.20
Nodes (5): Typed Interfaces & Error Codes, ApprovalDeniedError, ApprovalRequiredError, ApprovalTimeoutError, SafetyError

### Community 37 - "package.json"
Cohesion: 0.12
Nodes (18): @cloudflare/workers-types, typescript, vitest, wrangler, devDependencies, @cloudflare/workers-types@^5.20261127.1, typescript@^5.8.2, vitest@^3.1.1 (+10 more)

### Community 39 - "compilerOptions"
Cohesion: 0.13
Nodes (14): compilerOptions, exactOptionalPropertyTypes, lib, module, moduleResolution, noEmit, noFallthroughCasesInSwitch, noImplicitReturns (+6 more)

### Community 40 - "validate_model_allowed"
Cohesion: 0.14
Nodes (9): validate_model_allowed(), CrossModelCritic, _make_config(), test_critic_blocks_banned_models_and_identical_generator_self_grading(), test_critic_invokes_non_gemini_profile_and_parses_pass_verdict(), handler(), test_critic_malformed_non_json_fails_closed(), test_critic_rejects_fabricated_success_and_neutralizes_prompt_injection() (+1 more)

### Community 41 - "MemoryStore"
Cohesion: 0.09
Nodes (5): _check_memory_fts_roundtrip(), _format_iso(), MemoryStore, _sanitize_fts_query(), StoredMessage

### Community 42 - "auth.py"
Cohesion: 0.20
Nodes (5): _derive_signing_key(), is_allowed_ws_origin(), _normalize_host_port(), sign_session_token(), verify_session_token()

### Community 43 - "OriginAuthMiddleware"
Cohesion: 0.18
Nodes (6): do_GET(), do_POST(), _send_json(), _extract_header(), _send_json_error(), verify_origin_headers()

### Community 44 - "verify_phase2.py"
Cohesion: 0.20
Nodes (13): _check_banned_models(), _check_live_server_and_rss(), main(), _measure_process_tree_rss_mb(), _pick_port(), _run_cmd(), _check_integrated_live_rss_mb(), _check_live_session1_hardware() (+5 more)

### Community 45 - "config.py"
Cohesion: 0.12
Nodes (8): Functional Requirements, _default_battery(), _default_spawn(), kill_proc_tree(), main(), process_tree_rss_mb(), _default_is_wispr_running(), Slice 5 — `AgyCliBackend`, RSS Headroom Guard, Cancellation Cleanup & Pipeline Integration

### Community 46 - "BrowserHarness"
Cohesion: 0.15
Nodes (5): BrowserHarness, _exec(), _exec(), _exec(), ExecutionResult

### Community 47 - "safety.py"
Cohesion: 0.21
Nodes (5): Phase 2 — Local Windows Body, Wake/Wispr & 4-Tier GUI Pyramid (`[x]` Complete), _all_arg_strings(), _arg_text(), _normalize_hotkey(), _INPUT

### Community 48 - "clap_vad.py"
Cohesion: 0.32
Nodes (3): iter_microphone_blocks(), run_mic_diagnostic(), select_input_stream_params()

### Community 49 - "design.md"
Cohesion: 0.24
Nodes (3): ADR 001: Official Meta WhatsApp Business Cloud API (`hermes whatsapp-cloud`), ADR 004: Installable Sushi PWA Mobile App (Superseding ADR 001 for Phase 1A), ADR 005: Forever-Free Cloudflare Hybrid Relay (`SUSHI_MODE=hybrid`)

### Community 50 - "test_safety_and_os_primitives.py"
Cohesion: 0.07
Nodes (11): _make_memory(), test_config_loads_phase2_aliases_and_rejects_excess_watchdog_hard_mb(), test_default_pycaw_endpoint_handles_mta_changed_mode(), test_memory_expire_approval_and_audit_and_listener(), test_os_primitives_blocks_cwd_binary_hijack_and_com_release_order(), test_os_primitives_run_shell_command_mocked_and_errors(), test_safety_gate_blocks_snake_camel_urls_lolbins_and_paths(), test_safety_gate_classification_matrix() (+3 more)

### Community 52 - "test_cua_mcp.py"
Cohesion: 0.10
Nodes (8): _FakeMcpSession, _make_memory(), test_cua_mcp_cross_task_reap_uses_same_owner_task_and_evicts_broken(), test_cua_mcp_lazy_spawn_fallback_and_idle_reap(), _session_factory(), test_cua_mcp_missing_binary_and_session0_raise_bridge_unavailable(), test_cua_mcp_safety_gate_amber_abort_and_red_fail_closed(), _session_factory()

### Community 53 - "Phase 1B Deployment Guide — Forever-Free 24/7 Cloudflare Hybrid Relay (`SUSHI_MODE=hybrid`)"
Cohesion: 0.29
Nodes (6): 1. Prerequisites, 2. Provision Cloudflare D1 & Worker (`relay/`), 3. Set Worker Secrets (NEVER in `wrangler.toml`), 4. Configure Local Laptop (`.env`) & Tailscale Funnel, 5. Verification Checklist, Phase 1B Deployment Guide — Forever-Free 24/7 Cloudflare Hybrid Relay (`SUSHI_MODE=hybrid`)

### Community 54 - "FastPathRouter"
Cohesion: 0.13
Nodes (13): _check_fast_path_benchmark(), _bench(), _check_red_tier_fail_closed(), FastPathRouter, OSHandlers, SafetyGate, _make_memory(), test_fast_path_1000_query_p99_under_50ms() (+5 more)

### Community 55 - "router.py"
Cohesion: 0.13
Nodes (7): MidStreamError, _openai_endpoint(), _profile_timeout(), RouterError, RouterResponse, StreamChunk, TaskProfile

### Community 56 - "test_os_primitives_volume_lock_windows_and_clipboard_mocked"
Cohesion: 0.09
Nodes (18): Complete Execution Safety Tier Matrix, _default_activate_hwnd(), _default_enum_windows(), _default_pycaw_endpoint(), _default_read_clipboard(), _default_write_clipboard(), focus_window_by_title(), get_master_volume() (+10 more)

### Community 57 - "memory.py"
Cohesion: 0.12
Nodes (6): ApprovalError, ApprovalRecord, MemoryErrorBase, _parse_iso(), _utc_now(), test_tier3_deny_and_path_traversal_and_expiry()

### Community 58 - "SushiConfig"
Cohesion: 0.11
Nodes (9): _FakeCdpWebSocket, _make_memory(), _mock_cdp_transport(), test_browser_harness_attach_only_cdp_operations(), test_browser_harness_bounded_headless_headroom_and_cleanup(), test_browser_harness_dead_ws_recovery_timeout_and_loopback_validation(), test_browser_harness_dom_text_version_fallback_and_reap(), test_browser_harness_red_tier_blocks_submit_auth_and_downloads() (+1 more)

### Community 59 - "DoubleClapDetector"
Cohesion: 0.18
Nodes (3): BlockTelemetry, DoubleClapDetector, WakeEvent

### Community 60 - "AudioDeviceUnavailableError"
Cohesion: 0.18
Nodes (3): AudioDeviceUnavailableError, _create_ort_session(), OrtSessionProtocol

### Community 62 - "fast_path.py"
Cohesion: 0.11
Nodes (5): FastPathError, _compute(), _format_number(), normalize_fast_path_text(), SafetyTier

### Community 63 - "test_verification_pipeline.py"
Cohesion: 0.08
Nodes (14): AlertSent, VerificationRunRecord, _make_config(), test_fast_path_bypasses_verification_and_p99_stays_under_50ms(), handler(), test_pipeline_bounded_repair_succeeds_on_attempt_2(), critic_handler(), fake_alert() (+6 more)

### Community 64 - "VoiceWakeWorker"
Cohesion: 0.14
Nodes (7): Key Phase 2 Deliverables, Next Session Boot Checklist, Project Sushi (`sushi`) — Phase 2 → Phase 3–4 Session Handoff, Verified Phase 2 Baseline, VoiceWakeWorker, _dispatch(), _spawn()

### Community 66 - "test_os_primitives_blocks_cwd_binary_hijack_and_com_release_order"
Cohesion: 0.24
Nodes (3): launch_allowlisted_app(), resolve_safe_executable(), run_shell_command()

### Community 67 - "Part B — Antigravity Bridge & Phase 3 E2E Verification (Gate 4B / Chat 3: Slices 4–6)"
Cohesion: 0.40
Nodes (4): Part B — Antigravity Bridge & Phase 3 E2E Verification (Gate 4B / Chat 3: Slices 4–6), Phase 3 Tasks — Generalized 4-Stage Verification Loop & Antigravity Bridge, Slice 4 — Antigravity Delegation Envelope, Workspace Jail & Data-Loss Guards, Slice 6 — End-to-End Phase 3 Verification Gate & Closure

### Community 68 - "McpSessionProtocol"
Cohesion: 0.13
Nodes (4): BridgeUnavailableError, _default_session_factory(), McpSessionProtocol, _StdioMcpSession

### Community 69 - "wispr_bridge.py"
Cohesion: 0.12
Nodes (8): _run_voice(), _default_http_client_factory(), DictationResult, _resolve_vk(), send_hotkey(), transcribe_groq_wav(), VoiceBackendError, WisprBridge

### Community 72 - "Core Principles"
Cohesion: 0.25
Nodes (8): Core Principles, I. Forever-Free, Open-Source Portability (NON-NEGOTIABLE), II. Low-RAM Discipline (`<= 384 MB` Target / `500 MB` Hard Cap), III. Windows Interactive Session 1 Execution, IV. Tiered Permission Gates & Locked Security Defaults, V. Generalized 4-Stage Verification & Fail-Loud Discipline, VI. Official Channels & Verified Late-2026 Free Endpoints, VII. Test-Driven Development, Modularity & Atomic Commits

### Community 73 - "WakeDrainWorker"
Cohesion: 0.08
Nodes (7): Phase 1B — Cloudflare Worker 24/7 Hybrid Relay (`SUSHI_MODE=hybrid`) (`[x]` Complete), RelayClient, RelayClientError, RelayQueueItem, WakeDrainWorker, test_relay_client_signs_queue_and_ack_requests(), handler()

### Community 76 - "Project Sushi (`sushi`) — Master Agent Rules"
Cohesion: 0.25
Nodes (7): 1. Environment, Paths & Cross-Machine Rules, 2. Graphify-First Codebase Navigation Rule, 3. Permanent Architectural Laws (Summary), 4. Mandatory Start-of-Chat & End-of-Chat Handoff Protocol, End of Every Chat, Project Sushi (`sushi`) — Master Agent Rules, Start of Every Chat

### Community 77 - "WatchdogSupervisor"
Cohesion: 0.12
Nodes (7): _check_watchdog_caps_and_circuit(), _run(), run_watchdog_cli(), WatchdogSnapshot, WatchdogState, WatchdogSupervisor, SushiConfig

### Community 78 - "models.py"
Cohesion: 0.16
Nodes (7): CriticUnavailableError, VerificationCircuitOpenError, VerificationError, VerificationStatus, Part A — 4-Stage Cross-Model Verification Loop (Gate 4A / Chat 2: Slices 1–3), Slice 1 — Phase 3 Config, SQLite `verification_runs` Audit & Stage 1 Evidence Sandbox, Slice 2 — Stage 2 Deterministic Checks & Stage 3 Cross-Model ACR Critic

### Community 79 - "_EphemeralTkCapturePill"
Cohesion: 0.13
Nodes (3): CapturePillProtocol, _default_pill_factory(), _EphemeralTkCapturePill

### Community 80 - "test_memory.py"
Cohesion: 0.27
Nodes (5): _setup_store(), test_fts5_bm25_recall_and_12k_prompt_budget(), test_tier1_window_prunes_to_20_turns_and_6000_chars(), test_tier3_markdown_write_requires_red_approval_and_is_idempotent(), test_wal_pragmas_and_user_md_bootstrap()

### Community 81 - "_handler"
Cohesion: 0.40
Nodes (3): _handler(), _headless_transport(), _version_only_transport()

### Community 82 - "pytest"
Cohesion: 0.21
Nodes (6): _setup_memory(), test_config_loads_phase3_agy_fields_and_enforces_verification_bounds(), test_deterministic_checks_fail_on_exit_empty_missing_path_schema_and_banned_model(), test_deterministic_checks_pass_when_exit_paths_schema_and_models_valid(), test_evidence_capture_truncates_hashes_and_nonce_sandboxes_injections(), test_memory_verification_runs_table_and_tier3_untouched()

### Community 83 - "test_wake_drain.py"
Cohesion: 0.10
Nodes (5): test_pwa_sleep_banner_sse_fallback_and_sw_exclusions(), test_local_mode_never_creates_wake_drain_worker(), test_memory_relay_event_idempotency(), test_wake_drain_exponential_backoff_on_worker_errors(), test_wake_drain_strict_fifo_commit_before_ack_and_flaky_ack_idempotency()

### Community 84 - "Project Sushi (`sushi`) — Phased Functional Specification"
Cohesion: 0.14
Nodes (14): Acceptance Gate, Acceptance Gate, Acceptance Gate, Explicit Phase 4 Exclusions (Out of Scope for Phase 3), Functional Requirements, Functional Requirements, Non-Functional Requirements & Acceptance Gate, Overview (+6 more)

### Community 85 - "Project Sushi (`sushi`) — Implementation Progress"
Cohesion: 0.33
Nodes (5): Phase 0 — Greenfield Setup & Persistent Environment (`[x]` Complete), Phase 3 — Generalized 4-Stage Verification Loop & Antigravity Bridge (`[ ]` In Progress), Phase 4 — Hardening, BYO Linux Split Bundle & 72h Soak Test (`[ ]` Pending), Post-Core Polish Backlog (Deferred Until After Core Agent Phases), Project Sushi (`sushi`) — Implementation Progress

### Community 86 - "test_hybrid_funnel_mode_runs_tailscale_funnel_and_prints_relay_url"
Cohesion: 0.17
Nodes (4): _load_env_hint(), main(), test_funnel_flag_requires_running_tailscale(), test_hybrid_funnel_mode_runs_tailscale_funnel_and_prints_relay_url()

### Community 88 - "ConfigError"
Cohesion: 0.17
Nodes (4): ConfigError, _parse_bool(), _parse_int(), SecurityPolicyError

### Community 89 - "websocket_endpoint"
Cohesion: 0.31
Nodes (9): _approval_to_event(), _broadcast(), _broadcast_approval_resolved(), list_approvals(), resolve_approval_http(), _send_ws_json(), websocket_endpoint(), _run_user_turn() (+1 more)

### Community 92 - "test_double_clap_dsp_positive_negative_and_cooldown"
Cohesion: 0.26
Nodes (6): _make_clap_impulse(), _pcm_to_wav_bytes(), _silence(), _sustained_speech(), test_double_clap_dsp_positive_negative_and_cooldown(), test_silero_vad_onnx_gating_and_in_memory_wav()

### Community 93 - "test_voice_wake_worker_dispatches_wispr_and_groq_vad_paths"
Cohesion: 0.13
Nodes (4): _make_memory(), test_voice_wake_worker_dispatches_wispr_and_groq_vad_paths(), test_wispr_groq_fallback_and_banned_model_rejection(), _groq_transport()

### Community 94 - "OriginAuthMiddleware"
Cohesion: 0.33
Nodes (3): Local FastAPI Hybrid Additions (`src/sushi/relay/`), 5. Phase 1B Gate 3 (Hybrid Relay Engineering Review Guardrails), OriginAuthMiddleware

### Community 95 - "9. Phase 2 Local Windows Body, Safety Gate, Watchdog & Voice Contracts"
Cohesion: 0.29
Nodes (6): 9. Phase 2 Local Windows Body, Safety Gate, Watchdog & Voice Contracts, Double-Clap DSP, Silero VAD & Voice Handoff (`src/sushi/voice/`), Module Boundaries (`src/sushi/body/` & `src/sushi/voice/`), Phase 2 Environment Variables (`.env.example`), Watchdog State Machine (`src/sushi/body/watchdog.py`), try_fast_path()

### Community 96 - "extract_client_ip"
Cohesion: 0.29
Nodes (4): auth_login(), extract_client_ip(), is_https_connection(), verify_app_secret()

### Community 97 - "test_exhausted_providers_raises_structured_error"
Cohesion: 0.25
Nodes (3): test_5xx_performs_one_jittered_retry_before_failover(), fake_sleep(), test_exhausted_providers_raises_structured_error()

### Community 98 - "test_watchdog.py"
Cohesion: 0.08
Nodes (11): _make_config(), test_cli_watchdog_subcommand_invokes_supervisor(), test_kill_proc_tree_terminates_then_force_kills_survivors(), test_process_tree_rss_mb_aggregates_and_handles_exited(), test_watchdog_bounded_backoff_and_crash_loop_circuit_breaker(), _fake_alert(), test_watchdog_cli_main_and_keyboard_interrupt(), test_watchdog_run_kills_orphan_on_cancel_passes_env_file_and_stays_under_25mb() (+3 more)

### Community 99 - "pathlib"
Cohesion: 0.12
Nodes (5): test_install_session1_task_ps1_dry_run(), test_verify_phase2_offline_checks_pass(), test_extract_tailscale_https_url(), test_extract_trycloudflare_url(), test_render_qr_ascii_produces_non_empty_grid()

### Community 100 - "Project Sushi (`sushi`) — Lessons Learned & Pitfall Guardrails"
Cohesion: 0.29
Nodes (7): 1. `sushi-v1-archive` Architectural & Code Pitfalls (DO NOT REPEAT), 2. Retired / Banned Late-2026 LLM Endpoints (HARD REJECT), 3. Workspace & Tooling Notes, 4. Phase 1A Gate 5 (ACR Security & Mobile PWA Guardrails), 7. Phase 1B Gate 5–6 (Live Cloudflare Worker, Tailscale Funnel & Sleep/Wake Findings), 9. Phase 2 Gate 4B (Cua/MCP, CDP Browser, Voice Wake & Coverage Verification Notes), Project Sushi (`sushi`) — Lessons Learned & Pitfall Guardrails

### Community 101 - "README.md"
Cohesion: 0.33
Nodes (3): Key Documents, Project Sushi (`sushi`), Quick Start

### Community 103 - "fast_path.py"
Cohesion: 0.15
Nodes (6): FastPathResult, ExecutionRequest, _matches_red_pattern(), _normalize_tokens(), _HARDWAREINPUT, _MOUSEINPUT

### Community 105 - "7. Phase 1A PWA Server, WebSocket Envelope, Urgent Alerts & Tunnel Contracts"
Cohesion: 0.40
Nodes (5): 7. Phase 1A PWA Server, WebSocket Envelope, Urgent Alerts & Tunnel Contracts, FastAPI HTTP & Auth Endpoints (`src/sushi/server/`), Tunnel & Verification Scripts (`scripts/`), Urgent Alerts (`src/sushi/channels/urgent_alerts.py`), WebSocket Message Envelope (`GET /ws`)

### Community 106 - "CuaMcpBridge"
Cohesion: 0.20
Nodes (3): _ActiveBridge, CuaMcpBridge, reap_idle()

### Community 107 - "8. Phase 1B Cloudflare Hybrid Relay Contracts (`SUSHI_MODE=hybrid`)"
Cohesion: 0.33
Nodes (6): 8. Phase 1B Cloudflare Hybrid Relay Contracts (`SUSHI_MODE=hybrid`), Origin Auth Header Signing (`SUSHI_RELAY_SECRET`), PWA Offline/Sleep & Queued-Message Indicators (`src/sushi/server/static/`), `relay/` TypeScript Cloudflare Worker Structure (Free Tier Only), Worker D1 Schema (`relay/schema.sql`), Worker Endpoints & Request/Response Contracts

### Community 108 - "ADR 007: Generalized 4-Stage Cross-Model Verification Loop & Antigravity Bridge"
Cohesion: 0.33
Nodes (6): ADR 007: Generalized 4-Stage Cross-Model Verification Loop & Antigravity Bridge, Consequences & Hard Invariants, Considered Alternatives, Decision, Part A — Generalized 4-Stage Cross-Model Verification Loop (`src/sushi/verification/`), Part B — Antigravity Bridge (`src/sushi/bridge/`)

### Community 109 - "CriticVerdict"
Cohesion: 0.40
Nodes (5): Project Sushi (`sushi`) — Canonical Glossary, _parse_critic_verdict(), _fail_closed(), _strip_optional_json_fence(), CriticVerdict

### Community 110 - "_default_win32_key_event"
Cohesion: 0.33
Nodes (5): 10. Phase 2 Gate 5 (ACR Security, Win64 ABI, AnyIO & Watchdog Guardrails), __getattr__(), _default_win32_key_event(), _INPUT_UNION, _KEYBDINPUT

### Community 111 - "Project Sushi Constitution"
Cohesion: 0.40
Nodes (4): Development Workflow & Quality Gates, Governance, Project Sushi Constitution, Technology & Workspace Constraints

### Community 112 - "10. Phase 3 Verification Pipeline & Antigravity Bridge Contracts"
Cohesion: 0.50
Nodes (4): 10. Phase 3 Verification Pipeline & Antigravity Bridge Contracts, 4-Stage Pipeline & Antigravity Bridge Sequence, Module Boundaries (`src/sushi/verification/` & `src/sushi/bridge/`), SQLite Audit Table, WebSocket Event & `.env.example` Additions

### Community 113 - "ADR 006: Local Windows Session 1 Body, Execution Broker, Watchdog & Voice Wake"
Cohesion: 0.50
Nodes (3): ADR 006: Local Windows Session 1 Body, Execution Broker, Watchdog & Voice Wake, Consequences, Decision

### Community 116 - "Functional Requirements"
Cohesion: 0.67
Nodes (3): Acceptance Gate, Functional Requirements, Phase 2 — Local Windows Body, Wake/Wispr & 4-Tier GUI Pyramid (`IN PROGRESS — SPEC LOCKED`)

## Knowledge Gaps
- **1 isolated node(s):** `sushi`
  These have ≤1 connection - possible missing edges or undocumented components. (Counts symbols only; 868 node(s) total have ≤1 connection when file, concept and rationale nodes are included.)
- **26 thin communities (<3 nodes) omitted from report** — run `graphify query` to explore isolated nodes.

## Suggested Questions
_Questions this graph is uniquely positioned to answer:_

- **Why does `SushiConfig` connect `WatchdogSupervisor` to `create_app`, `verify_phase1b.py`, `clap_vad.py`, `test_hybrid_config_and_auth.py`, `config.py`, `ChatMessage`, `load_config`, `_make_test_app`, `.complete`, `LLMRouter`, `pipeline.py`, `sushi/__init__.py`, `app.py`, `CdpWebSocketProtocol`, `test_cua_mcp_stdio_session_and_convenience_methods`, `validate_model_allowed`, `config.py`, `BrowserHarness`, `test_cua_mcp.py`, `FastPathRouter`, `router.py`, `SushiConfig`, `test_voice_wake_edge_cases_handy_win32_sendinput_and_ort`, `test_verification_pipeline.py`, `McpSessionProtocol`, `wispr_bridge.py`, `test_real_mic_dsp_thresholds_sample_rate_resample_wake_worker_and_mic_test`, `models.py`, `pytest`, `test_wake_drain.py`, `ConfigError`, `SafetyGate`, `test_voice_wake_worker_dispatches_wispr_and_groq_vad_paths`, `test_watchdog.py`, `test_wispr_hotkey_releases_modifiers_and_routes_fast_path`, `fast_path.py`, `CuaMcpBridge`, `Functional Requirements`?**
  _High betweenness centrality (0.145) - this node is a cross-community bridge._
- **Are the 56 inferred relationships involving `SushiConfig` (e.g. with `_check_red_tier_fail_closed()` and `_check_voice_wake_pipeline()`) actually correct?**
  _`SushiConfig` has 56 INFERRED edges - model-reasoned connections that need verification._
- **What connects `sushi` to the rest of the system?**
  _1 weakly-connected nodes found - possible documentation gaps or missing edges._
- **Should `create_app` be split into smaller, more focused modules?**
  _Cohesion score 0.14619883040935672 - nodes in this community are weakly interconnected._
- **Why does `SafetyGate` connect `FastPathRouter` to `create_app`, `verify_phase1b.py`, `clap_vad.py`, `app.py`, `CdpWebSocketProtocol`, `test_cua_mcp_stdio_session_and_convenience_methods`, `MemoryStore`, `BrowserHarness`, `safety.py`, `test_safety_and_os_primitives.py`, `test_cua_mcp.py`, `memory.py`, `SushiConfig`, `test_voice_wake_edge_cases_handy_win32_sendinput_and_ort`, `test_verification_pipeline.py`, `VoiceWakeWorker`, `test_os_primitives_blocks_cwd_binary_hijack_and_com_release_order`, `Part B — Antigravity Bridge & Phase 3 E2E Verification (Gate 4B / Chat 3: Slices 4–6)`, `McpSessionProtocol`, `wispr_bridge.py`, `test_win64_sendinput_struct_size_handy_config_vad_float32_and_mic_reconnect`, `Project Sushi (`sushi`) — Implementation Progress`, `SafetyGate`, `test_voice_wake_worker_dispatches_wispr_and_groq_vad_paths`, `test_wispr_hotkey_releases_modifiers_and_routes_fast_path`, `fast_path.py`, `CuaMcpBridge`, `ADR 007: Generalized 4-Stage Cross-Model Verification Loop & Antigravity Bridge`, `CriticVerdict`, `Functional Requirements`?**
  _High betweenness centrality (0.124) - this node is a cross-community bridge._
- **Are the 25 inferred relationships involving `MemoryStore` (e.g. with `Local FastAPI Hybrid Additions (`src/sushi/relay/`)` and `SQLite Audit Table, WebSocket Event & `.env.example` Additions`) actually correct?**
  _`MemoryStore` has 25 INFERRED edges - model-reasoned connections that need verification._
- **Should `test_hybrid_config_and_auth.py` be split into smaller, more focused modules?**
  _Cohesion score 0.14624505928853754 - nodes in this community are weakly interconnected._