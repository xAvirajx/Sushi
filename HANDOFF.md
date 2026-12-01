# Project Sushi (`sushi`) — Phase 2 → Phase 3–4 Session Handoff

**Date:** 2026-12-01  
**Branch:** `main` (`https://github.com/xAvirajx/Sushi.git`)  
**Completed:** Phase 2 — Local Windows Body, Wake/Wispr & 4-Tier GUI Pyramid (Gate 6 Live Windows Interactive Session 1 Smoke Passed)  
**Next Milestone:** **Phase 3–4 (4-Stage Cross-Model Verification Loop, Antigravity SDK Bridge, Security Audit & 72-Hour Soak)**

---

## Verified Phase 2 Baseline

- **Test Suite:** `uv run pytest -q` → `138 passed in 20.75s`
- **Regex Fast-Path Latency:** `0.312 ms` p99 (`< 50 ms` target)
- **Live Integrated RSS:** `118.55 MB` (`<= 384 MB` steady target, `500 MB` hard watchdog cap)
- **Codebase Graph (`docs/codebase-map/`):** `1656` nodes, `3598` edges, `112` communities

## Key Phase 2 Deliverables

- **Part A (Slices 1–3):** `src/sushi/body/safety.py` (Green/Amber/Red `SafetyGate`), `src/sushi/body/os_primitives.py`, `src/sushi/body/fast_path.py`, `src/sushi/body/watchdog.py` (`< 25 MiB` outer supervisor, `384 MB` soft / `500 MB` hard cap)
- **Part B (Slices 4–7):** `src/sushi/body/cua_mcp.py`, `src/sushi/body/browser_harness.py` (strict attach-only CDP), `src/sushi/voice/clap_vad.py` + `src/sushi/voice/wispr_bridge.py`, `scripts/download_silero_vad.py`, `scripts/verify_phase2.py`, `scripts/install_session1_task.ps1`
- **Gate 6 Live Session 1 Fixes:** Non-blocking `/ws` `user_message` dispatch for live `SafetyGate` Red cards, PWA HTTP approval fallback (`app.js`), `SUSHI_WAKE_ENABLED` lifespan wiring (`VoiceWakeWorker`), real-mic double-clap DSP tuning (`peak_min=0.08`, `rms_ratio=5.0`, `max_duration_ms=140`), and `sushi mic-test` CLI.

## Next Session Boot Checklist

1. Read `AGENTS.md`, `implementationprogress.md`, `lessons.md`, and `docs/codebase-map/GRAPH_REPORT.md`.
2. Run `git status` and `uv run pytest -q` to confirm clean `main`.
3. Begin **Phase 3–4**:
   - Ground-truth evidence collector + deterministic assertion engine (`src/sushi/verification/`)
   - Cross-Model ACR Critic (`qwen/qwen3.8-27b` / `openai/gpt-oss-120b`) + 3-attempt circuit breaker
   - Antigravity task bridge (`skills.write_approval: true`)
   - `deploy/byo-linux/` `systemd` bundle + 72-hour Windows 11 soak test
