# Graph Report - Sushi V2  (2026-12-01)

## Corpus Check
- 92 files · ~75,624 words
- Verdict: corpus is large enough that graph structure adds value.
- Unclassified: 10 file(s) not represented in the graph (top: (none) 6, .example 1, .template 1)

## Summary
- 1658 nodes · 3599 edges · 100 communities (73 shown, 27 thin omitted)
- Extraction: 86% EXTRACTED · 14% INFERRED · 0% AMBIGUOUS · INFERRED: 514 edges (avg confidence: 0.9)
- Token cost: 0 input · 0 output

## Graph Freshness
- Built from commit: `51f26730`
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
- sushi
- load_config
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
- RouterExhaustedError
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
- MemoryStore
- _format_iso
- auth.py
- OriginAuthMiddleware
- verify_phase2.py
- test_runtime_override_rejects_banned_models
- BrowserHarness
- safety.py
- clap_vad.py
- design.md
- test_safety_and_os_primitives.py
- CuaMcpBridge
- test_cua_mcp.py
- Phase 1B Deployment Guide — Forever-Free 24/7 Cloudflare Hybrid Relay (`SUSHI_MODE=hybrid`)
- FastPathRouter
- test_cua_mcp_cross_task_reap_uses_same_owner_task_and_evicts_broken
- test_os_primitives_volume_lock_windows_and_clipboard_mocked
- memory.py
- SushiConfig
- DoubleClapDetector
- AudioDeviceUnavailableError
- test_voice_wake_edge_cases_handy_win32_sendinput_and_ort
- fast_path.py
- test_watchdog.py
- VoiceWakeWorker
- .close
- test_os_primitives_blocks_cwd_binary_hijack_and_com_release_order
- Part B — Hands, Browser & Desktop Voice Wake (Chat 3: Slices 4–7)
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
- test_watchdog_bounded_backoff_and_crash_loop_circuit_breaker
- _EphemeralTkCapturePill
- test_memory.py
- _handler
- test_wake_drain.py
- Project Sushi (`sushi`) — Implementation Progress
- IPRateLimiter
- SafetyGate
- test_double_clap_dsp_positive_negative_and_cooldown
- test_voice_wake_worker_dispatches_wispr_and_groq_vad_paths
- 8. Phase 1B Cloudflare Hybrid Relay Contracts (`SUSHI_MODE=hybrid`)
- 9. Phase 2 Local Windows Body, Safety Gate, Watchdog & Voice Contracts
- test_watchdog_bounded_backoff_and_crash_loop_circuit_breaker
- pathlib
- test_os_primitives_run_shell_command_mocked_and_errors
- README.md
- fast_path.py
- test_stream_failover_before_first_token_and_midstream_abort
- 7. Phase 1A PWA Server, WebSocket Envelope, Urgent Alerts & Tunnel Contracts
- CuaMcpBridge

## God Nodes (most connected - your core abstractions)
1. `SushiConfig` - 70 edges
2. `create_app()` - 62 edges
3. `MemoryStore` - 59 edges
4. `SafetyGate` - 59 edges
5. `BrowserHarness` - 38 edges
6. `LLMRouter` - 36 edges
7. `FastPathRouter` - 30 edges
8. `CuaMcpBridge` - 29 edges
9. `load_config()` - 29 edges
10. `OSPrimitiveError` - 27 edges

## Surprising Connections (you probably didn't know these)
- `7. Phase 1B Gate 5–6 (Live Cloudflare Worker, Tailscale Funnel & Sleep/Wake Findings)` --references--> `WakeDrainWorker`  [INFERRED]
  lessons.md → src/sushi/relay/wake_drain.py
- `Urgent Alerts (`src/sushi/channels/urgent_alerts.py`)` --references--> `AlertDeliveryError`  [INFERRED]
  design.md → src/sushi/channels/urgent_alerts.py
- `4. Verified Late-2026 Free LLM Fallback Router (`src/sushi/core/router.py`)` --references--> `RouterExhaustedError`  [INFERRED]
  design.md → src/sushi/core/router.py
- `5. Verification Checklist` --references--> `WakeDrainWorker`  [INFERRED]
  docs/deploy_phase1b_relay.md → src/sushi/relay/wake_drain.py
- `Slice 3 — `500 MB`-Capped Process-Tree Watchdog` --references--> `send_urgent_alert()`  [INFERRED]
  tasks.md → src/sushi/channels/urgent_alerts.py

## Import Cycles
- None detected.

## Communities (100 total, 27 thin omitted)

### Community 0 - "BrowserCdpUnreachableError"
Cohesion: 0.15
Nodes (4): 8. Phase 2 Gate 3 (Windows Body & Voice Engineering Review Guardrails), BrowserCdpUnreachableError, _exec(), WatchdogCapExceededError

### Community 1 - "create_app"
Cohesion: 0.11
Nodes (23): 11. Phase 2 Gate 6 (Live Windows Session 1 Smoke Hotfixes), Architecture & Dependency DAG (Zero Cycles), `gstack-plan-eng-review` & `speckit-analyze` Findings (Baked Into Slices), Phase 2 Implementation Plan — Local Windows Body, Wake/Wispr & 4-Tier GUI Pyramid, Vertical Slices & RAM Impact Summary, _approval_to_event(), create_app(), auth_me() (+15 more)

### Community 2 - "Project Sushi (`sushi`) — System Architecture & Design"
Cohesion: 0.20
Nodes (10): 1. Portable Deployment Modes (`SUSHI_MODE`), 2. 4-Tier Execution Pyramid (Windows Interactive Session 1), 3. Hands-Free Wake & Voice Input, 4-Stage Verification Pipeline, 4. Verified Late-2026 Free LLM Fallback Router (`src/sushi/core/router.py`), 5. 3-Tier SQLite WAL+FTS5 + Markdown Memory (`src/sushi/core/memory.py`), 6. Safety Gates & Generalized 4-Stage Verification Loop, Memory Budget (`local` Mode on HP EliteBook 840 G2) (+2 more)

### Community 3 - "verify_phase1b.py"
Cohesion: 0.15
Nodes (14): _check_live_server_and_rss(), main(), _measure_process_tree_rss_mb(), _pick_port(), _run_cmd(), _assert_rss_within_budget(), _check_hybrid_e2e_wake_drain_and_rss(), _check_local_mode_server() (+6 more)

### Community 4 - "clap_vad.py"
Cohesion: 0.16
Nodes (6): _check_voice_wake_pipeline(), pcm_to_wav_bytes(), _resample_mono_int16(), SileroVadGate, _to_float32(), _to_int16()

### Community 5 - "test_hybrid_config_and_auth.py"
Cohesion: 0.12
Nodes (9): sign_origin_headers(), _make_hybrid_test_app(), test_hybrid_health_requires_origin_auth_and_reports_laptop_online(), test_hybrid_mode_requires_relay_secret_and_https_or_loopback_url(), test_hybrid_origin_middleware_blocks_missing_invalid_and_stale_signatures(), test_hybrid_signed_http_sse_chat_voice_and_ws_proxy_succeed(), test_local_mode_disables_docs_and_checks_auth_before_json_parse(), test_local_mode_does_not_require_origin_headers() (+1 more)

### Community 6 - "config.py"
Cohesion: 0.05
Nodes (28): Phase 1A — All-Local Core + Installable Sushi PWA (`[x]` Complete), Acceptance Gate, Acceptance Gate, Acceptance Gate, Acceptance Gate, Acceptance Gate, Acceptance Gate, Functional Requirements (+20 more)

### Community 7 - "index.ts"
Cohesion: 0.06
Nodes (80): buildLogoutCookie(), buildSessionCookie(), checkEdgeRateLimit(), constantTimeEqual(), encoder, extractClientIp(), getCookie(), importSessionHmacKey() (+72 more)

### Community 8 - "ChatMessage"
Cohesion: 0.11
Nodes (10): _make_config(), test_429_triggers_immediate_failover_and_60s_cooldown(), test_5xx_performs_one_jittered_retry_before_failover(), fake_sleep(), test_critic_profile_excludes_gemini_family(), test_exhausted_providers_raises_structured_error(), test_fast_profile_happy_path_uses_gemini_38_flash(), handler() (+2 more)

### Community 16 - "load_config"
Cohesion: 0.07
Nodes (16): ConfigError, load_config(), _parse_bool(), _parse_int(), SecurityPolicyError, SushiMode, test_banned_models_rejected_at_runtime_and_startup(), test_cli_rejects_non_loopback_bind_without_explicit_flag() (+8 more)

### Community 17 - "Project Sushi (`Sushi`) — Session Summary & Execution Roadmap"
Cohesion: 0.20
Nodes (9): 1. Core Architectural Decisions, 2. Completed vs. Current State, 3. `.env` Setup Checklist (`D:\Sushi V2\.env`), 4. Next Steps Execution Sequence, 5. Standard Cross-Chat Handoff Snippets, Project Sushi (`Sushi`) — Session Summary & Execution Roadmap, Step 1: Build Phase 1A in a Fresh Antigravity Chat, Step 2: Launch & Install Sushi on Your Phone (+1 more)

### Community 19 - "app.js"
Cohesion: 0.09
Nodes (27): appendMessage(), approvalsTray, appView, audioChunks, chatFeed, checkRelayHealth(), composerForm, connectWebSocket() (+19 more)

### Community 20 - "_make_test_app"
Cohesion: 0.10
Nodes (12): _make_test_app(), test_cookie_authenticated_ws_and_http_approvals(), test_health_and_pwa_static_shell(), test_login_cookie_attributes_and_ip_lockout(), test_pwa_png_icons_safe_area_and_mobile_js_guards(), test_server_broadcasts_expired_red_card_and_cancels_timers_on_shutdown(), test_voice_rejects_unauthenticated_before_reading_multipart(), test_voice_upload_requires_auth_enforces_10mb_and_forwards_to_groq() (+4 more)

### Community 21 - "router.py"
Cohesion: 0.20
Nodes (6): _build_gemini_body(), _Candidate, _CandidateAttemptError, ChatMessage, _extract_gemini_text(), _extract_openai_text()

### Community 22 - ".complete"
Cohesion: 0.15
Nodes (7): _run_live_smoke(), _extract_sse_delta(), _profile_timeout(), ProviderFailure, RouterResponse, StreamChunk, TaskProfile

### Community 23 - "LLMRouter"
Cohesion: 0.16
Nodes (4): LLMRouter, _openai_endpoint(), RouterError, test_router_init_validates_banned_config_models()

### Community 24 - "validate_model_allowed"
Cohesion: 0.24
Nodes (5): _check_banned_models(), BannedModelError, validate_model_allowed(), test_validate_model_allowed_rejects_banned_provider(), test_create_app_rejects_banned_stt_model()

### Community 25 - "manifest.json"
Cohesion: 0.20
Nodes (9): background_color, description, display, icons, name, scope, short_name, start_url (+1 more)

### Community 27 - "RouterExhaustedError"
Cohesion: 0.22
Nodes (3): RouterExhaustedError, test_no_keys_configured_raises_structured_error(), test_null_json_fields_do_not_crash_router()

### Community 30 - "sushi/__init__.py"
Cohesion: 0.15
Nodes (5): run_watchdog_cli(), _build_parser(), main(), _run_server(), test_package_imports()

### Community 31 - "app.py"
Cohesion: 0.12
Nodes (3): ApprovalDecisionPayload, ChatPayload, LoginPayload

### Community 32 - "MockD1PreparedStatement"
Cohesion: 0.09
Nodes (13): 10. Phase 2 Gate 5 (ACR Security, Win64 ABI, AnyIO & Watchdog Guardrails), 1. `sushi-v1-archive` Architectural & Code Pitfalls (DO NOT REPEAT), 2. Retired / Banned Late-2026 LLM Endpoints (HARD REJECT), 3. Workspace & Tooling Notes, 4. Phase 1A Gate 5 (ACR Security & Mobile PWA Guardrails), 6. Phase 1B Gate 4 (Cloudflare Worker & Hybrid Relay Implementation Notes), 7. Phase 1B Gate 5–6 (Live Cloudflare Worker, Tailscale Funnel & Sleep/Wake Findings), 9. Phase 2 Gate 4B (Cua/MCP, CDP Browser, Voice Wake & Coverage Verification Notes) (+5 more)

### Community 33 - "delete_workspace_item"
Cohesion: 0.43
Nodes (4): create_workspace_item(), delete_workspace_item(), _resolve_workspace_path(), _validate_workspace_segment()

### Community 35 - "start_tunnel.py"
Cohesion: 0.07
Nodes (16): extract_tailscale_https_url(), extract_trycloudflare_url(), _load_env_hint(), main(), _print_banner(), _probe_tailscale(), render_qr_ascii(), select_provider() (+8 more)

### Community 36 - "body/__init__.py"
Cohesion: 0.16
Nodes (4): ApprovalDeniedError, ApprovalRequiredError, ApprovalTimeoutError, SafetyError

### Community 37 - "package.json"
Cohesion: 0.12
Nodes (18): @cloudflare/workers-types, typescript, vitest, wrangler, devDependencies, @cloudflare/workers-types@^5.20261127.1, typescript@^5.8.2, vitest@^3.1.1 (+10 more)

### Community 39 - "compilerOptions"
Cohesion: 0.13
Nodes (14): compilerOptions, exactOptionalPropertyTypes, lib, module, moduleResolution, noEmit, noFallthroughCasesInSwitch, noImplicitReturns (+6 more)

### Community 40 - "MemoryStore"
Cohesion: 0.14
Nodes (5): MemoryStore, Part A — Core Local Body (Chat 2: Slices 1–3), Slice 1 — Config Aliases, Execution Safety Gate & OS Primitives, Slice 2 — `<50 ms` Regex Fast-Path, Slice 3 — `500 MB`-Capped Process-Tree Watchdog

### Community 41 - "_format_iso"
Cohesion: 0.14
Nodes (3): _check_memory_fts_roundtrip(), _sanitize_fts_query(), StoredMessage

### Community 42 - "auth.py"
Cohesion: 0.12
Nodes (10): auth_login(), _read_json_payload(), _derive_signing_key(), extract_client_ip(), is_allowed_ws_origin(), is_https_connection(), _normalize_host_port(), sign_session_token() (+2 more)

### Community 43 - "OriginAuthMiddleware"
Cohesion: 0.21
Nodes (6): do_GET(), do_POST(), _send_json(), _extract_header(), _send_json_error(), verify_origin_headers()

### Community 44 - "verify_phase2.py"
Cohesion: 0.13
Nodes (15): _check_fast_path_benchmark(), _check_integrated_live_rss_mb(), _check_live_session1_hardware(), _check_no_torch_installed(), _check_red_tier_fail_closed(), _check_session1_installer_dry_run(), _check_watchdog_caps_and_circuit(), main() (+7 more)

### Community 46 - "BrowserHarness"
Cohesion: 0.15
Nodes (5): BrowserHarness, _exec(), _exec(), _exec(), ExecutionResult

### Community 47 - "safety.py"
Cohesion: 0.23
Nodes (4): Phase 2 — Local Windows Body, Wake/Wispr & 4-Tier GUI Pyramid (`[x]` Complete), _all_arg_strings(), _arg_text(), _normalize_hotkey()

### Community 48 - "clap_vad.py"
Cohesion: 0.22
Nodes (3): AudioDeviceUnavailableError, iter_microphone_blocks(), select_input_stream_params()

### Community 49 - "design.md"
Cohesion: 0.18
Nodes (6): ADR 001: Official Meta WhatsApp Business Cloud API (`hermes whatsapp-cloud`), ADR 004: Installable Sushi PWA Mobile App (Superseding ADR 001 for Phase 1A), ADR 005: Forever-Free Cloudflare Hybrid Relay (`SUSHI_MODE=hybrid`), ADR 006: Local Windows Session 1 Body, Execution Broker, Watchdog & Voice Wake, Consequences, Decision

### Community 50 - "test_safety_and_os_primitives.py"
Cohesion: 0.10
Nodes (10): _make_memory(), test_config_loads_phase2_aliases_and_rejects_excess_watchdog_hard_mb(), test_memory_expire_approval_and_audit_and_listener(), test_os_primitives_allowlist_and_workspace_jail(), test_os_primitives_delete_workspace_item_jailed_and_rejects_escape(), test_safety_gate_blocks_snake_camel_urls_lolbins_and_paths(), test_safety_gate_classification_matrix(), test_safety_gate_close_and_emit_failure_and_memory_listener_isolation() (+2 more)

### Community 52 - "test_cua_mcp.py"
Cohesion: 0.16
Nodes (7): _FakeMcpSession, _make_memory(), test_cua_mcp_lazy_spawn_fallback_and_idle_reap(), _session_factory(), test_cua_mcp_missing_binary_and_session0_raise_bridge_unavailable(), test_cua_mcp_safety_gate_amber_abort_and_red_fail_closed(), _session_factory()

### Community 53 - "Phase 1B Deployment Guide — Forever-Free 24/7 Cloudflare Hybrid Relay (`SUSHI_MODE=hybrid`)"
Cohesion: 0.29
Nodes (6): 1. Prerequisites, 2. Provision Cloudflare D1 & Worker (`relay/`), 3. Set Worker Secrets (NEVER in `wrangler.toml`), 4. Configure Local Laptop (`.env`) & Tailscale Funnel, 5. Verification Checklist, Phase 1B Deployment Guide — Forever-Free 24/7 Cloudflare Hybrid Relay (`SUSHI_MODE=hybrid`)

### Community 54 - "FastPathRouter"
Cohesion: 0.14
Nodes (9): FastPathRouter, OSHandlers, _make_memory(), test_fast_path_1000_query_p99_under_50ms(), test_fast_path_green_intents_and_timers(), test_fast_path_red_delete_and_shell_routes_through_safety_gate(), test_fast_path_timer_bounds_and_cancel_all(), test_fast_path_yellow_intents_and_compound_fallthrough() (+1 more)

### Community 56 - "test_os_primitives_volume_lock_windows_and_clipboard_mocked"
Cohesion: 0.09
Nodes (17): _default_activate_hwnd(), _default_enum_windows(), _default_pycaw_endpoint(), _default_read_clipboard(), _default_write_clipboard(), focus_window_by_title(), get_master_volume(), get_system_environment_tag() (+9 more)

### Community 57 - "memory.py"
Cohesion: 0.13
Nodes (6): ApprovalError, ApprovalRecord, _format_iso(), MemoryErrorBase, _parse_iso(), _utc_now()

### Community 58 - "SushiConfig"
Cohesion: 0.11
Nodes (10): SushiConfig, _FakeCdpWebSocket, _make_memory(), _mock_cdp_transport(), test_browser_harness_attach_only_cdp_operations(), test_browser_harness_bounded_headless_headroom_and_cleanup(), test_browser_harness_dead_ws_recovery_timeout_and_loopback_validation(), test_browser_harness_dom_text_version_fallback_and_reap() (+2 more)

### Community 59 - "DoubleClapDetector"
Cohesion: 0.16
Nodes (4): BlockTelemetry, DoubleClapDetector, run_mic_diagnostic(), WakeEvent

### Community 62 - "fast_path.py"
Cohesion: 0.09
Nodes (7): FastPathError, FastPathResult, _compute(), _format_number(), normalize_fast_path_text(), try_fast_path(), SafetyTier

### Community 63 - "test_watchdog.py"
Cohesion: 0.16
Nodes (3): test_cli_watchdog_subcommand_invokes_supervisor(), test_kill_proc_tree_terminates_then_force_kills_survivors(), test_process_tree_rss_mb_aggregates_and_handles_exited()

### Community 64 - "VoiceWakeWorker"
Cohesion: 0.14
Nodes (7): Key Phase 2 Deliverables, Next Session Boot Checklist, Project Sushi (`sushi`) — Phase 2 → Phase 3–4 Session Handoff, Verified Phase 2 Baseline, VoiceWakeWorker, _dispatch(), _spawn()

### Community 66 - "test_os_primitives_blocks_cwd_binary_hijack_and_com_release_order"
Cohesion: 0.20
Nodes (4): launch_allowlisted_app(), resolve_safe_executable(), run_shell_command(), test_os_primitives_blocks_cwd_binary_hijack_and_com_release_order()

### Community 67 - "Part B — Hands, Browser & Desktop Voice Wake (Chat 3: Slices 4–7)"
Cohesion: 0.29
Nodes (6): Part B — Hands, Browser & Desktop Voice Wake (Chat 3: Slices 4–7), Phase 2 Tasks — Local Windows Body, Wake/Wispr & 4-Tier GUI Pyramid, Slice 4 — Unified Cua Driver + Windows-MCP Adapter, Slice 5 — Lightweight CDP Browser Harness, Slice 6 — Desktop Voice Wake (Double-Clap DSP + Silero VAD ONNX + Wispr/Groq), Slice 7 — End-to-End Phase 2 Verification, Session 1 Installer & Closure

### Community 68 - "McpSessionProtocol"
Cohesion: 0.13
Nodes (4): BridgeUnavailableError, _default_session_factory(), McpSessionProtocol, _StdioMcpSession

### Community 69 - "wispr_bridge.py"
Cohesion: 0.10
Nodes (13): _default_http_client_factory(), _default_is_wispr_running(), _default_win32_key_event(), DictationResult, _HARDWAREINPUT, _INPUT, _KEYBDINPUT, _MOUSEINPUT (+5 more)

### Community 71 - "test_win64_sendinput_struct_size_handy_config_vad_float32_and_mic_reconnect"
Cohesion: 0.12
Nodes (3): _make_memory(), test_win64_sendinput_struct_size_handy_config_vad_float32_and_mic_reconnect(), test_wispr_hotkey_releases_modifiers_and_routes_fast_path()

### Community 72 - "Core Principles"
Cohesion: 0.15
Nodes (12): Core Principles, Development Workflow & Quality Gates, Governance, I. Forever-Free, Open-Source Portability (NON-NEGOTIABLE), II. Low-RAM Discipline (`<= 384 MB` Target / `500 MB` Hard Cap), III. Windows Interactive Session 1 Execution, IV. Tiered Permission Gates & Locked Security Defaults, Project Sushi Constitution (+4 more)

### Community 73 - "WakeDrainWorker"
Cohesion: 0.08
Nodes (8): Phase 1B — Cloudflare Worker 24/7 Hybrid Relay (`SUSHI_MODE=hybrid`) (`[x]` Complete), RelayClient, RelayClientError, RelayQueueItem, WakeDrainWorker, test_relay_client_signs_queue_and_ack_requests(), handler(), test_wake_drain_strict_fifo_commit_before_ack_and_flaky_ack_idempotency()

### Community 74 - "argparse"
Cohesion: 0.29
Nodes (3): download_silero_vad(), main(), main()

### Community 76 - "Project Sushi (`sushi`) — Master Agent Rules"
Cohesion: 0.25
Nodes (7): 1. Environment, Paths & Cross-Machine Rules, 2. Graphify-First Codebase Navigation Rule, 3. Permanent Architectural Laws (Summary), 4. Mandatory Start-of-Chat & End-of-Chat Handoff Protocol, End of Every Chat, Project Sushi (`sushi`) — Master Agent Rules, Start of Every Chat

### Community 77 - "WatchdogSupervisor"
Cohesion: 0.18
Nodes (4): _run(), WatchdogSnapshot, WatchdogState, WatchdogSupervisor

### Community 78 - "test_watchdog_bounded_backoff_and_crash_loop_circuit_breaker"
Cohesion: 0.29
Nodes (3): test_watchdog_bounded_backoff_and_crash_loop_circuit_breaker(), _fake_alert(), _fake_alert()

### Community 79 - "_EphemeralTkCapturePill"
Cohesion: 0.13
Nodes (3): CapturePillProtocol, _default_pill_factory(), _EphemeralTkCapturePill

### Community 80 - "test_memory.py"
Cohesion: 0.23
Nodes (6): _setup_store(), test_fts5_bm25_recall_and_12k_prompt_budget(), test_tier1_window_prunes_to_20_turns_and_6000_chars(), test_tier3_deny_and_path_traversal_and_expiry(), test_tier3_markdown_write_requires_red_approval_and_is_idempotent(), test_wal_pragmas_and_user_md_bootstrap()

### Community 81 - "_handler"
Cohesion: 0.40
Nodes (3): _handler(), _headless_transport(), _version_only_transport()

### Community 83 - "test_wake_drain.py"
Cohesion: 0.12
Nodes (4): test_pwa_sleep_banner_sse_fallback_and_sw_exclusions(), test_local_mode_never_creates_wake_drain_worker(), test_memory_relay_event_idempotency(), test_wake_drain_exponential_backoff_on_worker_errors()

### Community 85 - "Project Sushi (`sushi`) — Implementation Progress"
Cohesion: 0.33
Nodes (5): Phase 0 — Greenfield Setup & Persistent Environment (`[x]` Complete), Phase 3 — Generalized 4-Stage Verification Loop & Antigravity Bridge (`[ ]` Pending), Phase 4 — Hardening, BYO Linux Split Bundle & 72h Soak Test (`[ ]` Pending), Post-Core Polish Backlog (Deferred Until After Core Agent Phases), Project Sushi (`sushi`) — Implementation Progress

### Community 91 - "SafetyGate"
Cohesion: 0.21
Nodes (5): _bench(), _run(), _run_voice(), _make_temp_memory(), SafetyGate

### Community 92 - "test_double_clap_dsp_positive_negative_and_cooldown"
Cohesion: 0.13
Nodes (8): _make_clap_impulse(), _pcm_to_wav_bytes(), _silence(), _sustained_speech(), test_double_clap_dsp_positive_negative_and_cooldown(), test_silero_vad_onnx_gating_and_in_memory_wav(), test_wispr_groq_fallback_and_banned_model_rejection(), _groq_transport()

### Community 94 - "8. Phase 1B Cloudflare Hybrid Relay Contracts (`SUSHI_MODE=hybrid`)"
Cohesion: 0.17
Nodes (9): 8. Phase 1B Cloudflare Hybrid Relay Contracts (`SUSHI_MODE=hybrid`), Local FastAPI Hybrid Additions (`src/sushi/relay/`), Origin Auth Header Signing (`SUSHI_RELAY_SECRET`), PWA Offline/Sleep & Queued-Message Indicators (`src/sushi/server/static/`), `relay/` TypeScript Cloudflare Worker Structure (Free Tier Only), Worker D1 Schema (`relay/schema.sql`), Worker Endpoints & Request/Response Contracts, 5. Phase 1B Gate 3 (Hybrid Relay Engineering Review Guardrails) (+1 more)

### Community 95 - "9. Phase 2 Local Windows Body, Safety Gate, Watchdog & Voice Contracts"
Cohesion: 0.29
Nodes (7): 9. Phase 2 Local Windows Body, Safety Gate, Watchdog & Voice Contracts, Complete Execution Safety Tier Matrix, Double-Clap DSP, Silero VAD & Voice Handoff (`src/sushi/voice/`), Module Boundaries (`src/sushi/body/` & `src/sushi/voice/`), Phase 2 Environment Variables (`.env.example`), Typed Interfaces & Error Codes, Watchdog State Machine (`src/sushi/body/watchdog.py`)

### Community 98 - "test_watchdog_bounded_backoff_and_crash_loop_circuit_breaker"
Cohesion: 0.18
Nodes (5): _make_config(), test_watchdog_cli_main_and_keyboard_interrupt(), test_watchdog_run_kills_orphan_on_cancel_passes_env_file_and_stays_under_25mb(), _raise_alert(), test_watchdog_soft_reap_and_two_sample_hard_kill_hysteresis()

### Community 99 - "pathlib"
Cohesion: 0.13
Nodes (5): find_graphify_executable(), main(), update_graph(), test_install_session1_task_ps1_dry_run(), test_verify_phase2_offline_checks_pass()

### Community 101 - "README.md"
Cohesion: 0.29
Nodes (4): Project Sushi (`sushi`) — Canonical Glossary, Key Documents, Project Sushi (`sushi`), Quick Start

### Community 103 - "fast_path.py"
Cohesion: 0.19
Nodes (4): _default_battery(), ExecutionRequest, _matches_red_pattern(), _normalize_tokens()

### Community 105 - "7. Phase 1A PWA Server, WebSocket Envelope, Urgent Alerts & Tunnel Contracts"
Cohesion: 0.40
Nodes (5): 7. Phase 1A PWA Server, WebSocket Envelope, Urgent Alerts & Tunnel Contracts, FastAPI HTTP & Auth Endpoints (`src/sushi/server/`), Tunnel & Verification Scripts (`scripts/`), Urgent Alerts (`src/sushi/channels/urgent_alerts.py`), WebSocket Message Envelope (`GET /ws`)

### Community 106 - "CuaMcpBridge"
Cohesion: 0.20
Nodes (3): _ActiveBridge, CuaMcpBridge, reap_idle()

## Knowledge Gaps
- **1 isolated node(s):** `sushi`
  These have ≤1 connection - possible missing edges or undocumented components. (Counts symbols only; 813 node(s) total have ≤1 connection when file, concept and rationale nodes are included.)
- **27 thin communities (<3 nodes) omitted from report** — run `graphify query` to explore isolated nodes.

## Suggested Questions
_Questions this graph is uniquely positioned to answer:_

- **Why does `SushiConfig` connect `SushiConfig` to `BrowserCdpUnreachableError`, `create_app`, `clap_vad.py`, `test_hybrid_config_and_auth.py`, `config.py`, `ChatMessage`, `load_config`, `_make_test_app`, `router.py`, `LLMRouter`, `validate_model_allowed`, `RouterExhaustedError`, `sushi/__init__.py`, `app.py`, `CdpWebSocketProtocol`, `test_cua_mcp_stdio_session_and_convenience_methods`, `MemoryStore`, `verify_phase2.py`, `BrowserHarness`, `test_cua_mcp.py`, `FastPathRouter`, `test_cua_mcp_cross_task_reap_uses_same_owner_task_and_evicts_broken`, `test_voice_wake_edge_cases_handy_win32_sendinput_and_ort`, `test_watchdog.py`, `McpSessionProtocol`, `wispr_bridge.py`, `test_real_mic_dsp_thresholds_sample_rate_resample_wake_worker_and_mic_test`, `test_win64_sendinput_struct_size_handy_config_vad_float32_and_mic_reconnect`, `WatchdogSupervisor`, `test_wake_drain.py`, `.__init__`, `SafetyGate`, `test_double_clap_dsp_positive_negative_and_cooldown`, `test_voice_wake_worker_dispatches_wispr_and_groq_vad_paths`, `test_watchdog_bounded_backoff_and_crash_loop_circuit_breaker`, `fast_path.py`, `CuaMcpBridge`?**
  _High betweenness centrality (0.173) - this node is a cross-community bridge._
- **Are the 47 inferred relationships involving `SushiConfig` (e.g. with `_check_red_tier_fail_closed()` and `_check_voice_wake_pipeline()`) actually correct?**
  _`SushiConfig` has 47 INFERRED edges - model-reasoned connections that need verification._
- **What connects `sushi` to the rest of the system?**
  _1 weakly-connected nodes found - possible documentation gaps or missing edges._
- **Should `create_app` be split into smaller, more focused modules?**
  _Cohesion score 0.10887096774193548 - nodes in this community are weakly interconnected._
- **Why does `Project Sushi (`sushi`) — Lessons Learned & Pitfall Guardrails` connect `MockD1PreparedStatement` to `BrowserCdpUnreachableError`, `create_app`, `README.md`, `8. Phase 1B Cloudflare Hybrid Relay Contracts (`SUSHI_MODE=hybrid`)`?**
  _High betweenness centrality (0.126) - this node is a cross-community bridge._
- **Are the 12 inferred relationships involving `create_app()` (e.g. with `Phase 2 — Local Windows Body, Wake/Wispr & 4-Tier GUI Pyramid (`[x]` Complete)` and `11. Phase 2 Gate 6 (Live Windows Session 1 Smoke Hotfixes)`) actually correct?**
  _`create_app()` has 12 INFERRED edges - model-reasoned connections that need verification._
- **Should `test_hybrid_config_and_auth.py` be split into smaller, more focused modules?**
  _Cohesion score 0.11742424242424243 - nodes in this community are weakly interconnected._