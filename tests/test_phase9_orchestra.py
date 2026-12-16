"""Red-first tests for Phase 9 Slice 1: Cross-App Orchestra, frozen config, and SQLite."""

from __future__ import annotations

import asyncio
import contextlib
import json
import sqlite3
import subprocess
import time
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest

from sushi import main as cli_main
from sushi.body.fast_path import FastPathRouter, OSHandlers
from sushi.body.safety import SafetyGate, SafetyTier
from sushi.bridge.models import (
    BridgeMemoryBudgetError,
    DelegationMode,
    DelegationRequest,
    DelegationResult,
)
from sushi.core.config import ConfigError, SushiConfig, load_config
from sushi.core.memory import MemoryStore
from sushi.core.redaction import redact_secrets
from sushi.core.router import RouterResponse
from sushi.server.app import create_app
from sushi.verification.models import VisualCriticVerdict


def _make_png_bytes(tag: bytes = b"PNG") -> bytes:
    return b"\x89PNG\r\n\x1a\n" + tag + b"\x00" * 16


def _init_git_repo(root: Path) -> None:
    subprocess.run(["git", "init"], cwd=root, check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "user.email", "test@example.com"],
        cwd=root,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "Test User"],
        cwd=root,
        check=True,
        capture_output=True,
    )
    readme = root / "README.md"
    readme.write_text("# Workspace\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=root, check=True, capture_output=True)
    subprocess.run(
        ["git", "commit", "-m", "init"],
        cwd=root,
        check=True,
        capture_output=True,
    )


def test_phase9_frozen_config_defaults_validation_and_redaction(tmp_path: Path) -> None:
    """SushiConfig freezes all Phase 9 keys with .env.example parity and redacts secrets."""
    cfg = load_config(env_file=tmp_path / "missing.env", environ={})
    assert cfg.orchestra_max_attempts == 3
    assert cfg.orchestra_research_backend == "auto"
    assert cfg.inbox_enabled is False
    assert cfg.inbox_email == ""
    assert cfg.inbox_transport == "auto"
    assert cfg.inbox_allowed_senders == ""
    assert cfg.inbox_poll_interval_s == 180
    assert cfg.mailgun_api_key == ""
    assert cfg.mailgun_domain == ""
    assert cfg.mailgun_webhook_signing_key == ""
    assert cfg.split_body_url == ""
    assert cfg.split_secret == ""
    assert cfg.split_sqlite_retention_days == 30
    assert cfg.whatsapp_enabled is False
    assert cfg.whatsapp_route == "cloud_api"
    assert cfg.whatsapp_agent_platform_url == ""
    assert cfg.whatsapp_agent_platform_token == ""
    assert cfg.gestures_enabled is False
    assert cfg.gestures_camera_index == 0
    assert cfg.gestures_fps == pytest.approx(9.0)
    assert cfg.gestures_max_duration_s == pytest.approx(180.0)

    env_example = Path(__file__).resolve().parent.parent / ".env.example"
    cfg_example = load_config(env_file=env_example, environ={})
    assert cfg_example.orchestra_max_attempts == 3
    assert cfg_example.inbox_enabled is False
    assert cfg_example.whatsapp_enabled is False
    assert cfg_example.gestures_enabled is False

    with pytest.raises(ConfigError, match="SUSHI_ORCHESTRA_MAX_ATTEMPTS"):
        load_config(
            env_file=tmp_path / "missing.env",
            environ={"SUSHI_ORCHESTRA_MAX_ATTEMPTS": "5"},
        )
    with pytest.raises(ConfigError, match="SUSHI_ORCHESTRA_RESEARCH_BACKEND"):
        load_config(
            env_file=tmp_path / "missing.env",
            environ={"SUSHI_ORCHESTRA_RESEARCH_BACKEND": "selenium"},
        )
    with pytest.raises(ConfigError, match="SUSHI_INBOX_TRANSPORT"):
        load_config(
            env_file=tmp_path / "missing.env",
            environ={"SUSHI_INBOX_TRANSPORT": "pop3"},
        )
    with pytest.raises(ConfigError, match="SUSHI_WHATSAPP_ROUTE"):
        load_config(
            env_file=tmp_path / "missing.env",
            environ={"SUSHI_WHATSAPP_ROUTE": "baileys"},
        )
    with pytest.raises(ConfigError, match="SUSHI_GESTURES_MAX_DURATION_S"):
        load_config(
            env_file=tmp_path / "missing.env",
            environ={"SUSHI_GESTURES_MAX_DURATION_S": "300"},
        )
    with pytest.raises(ConfigError, match="SUSHI_SPLIT_SQLITE_RETENTION_DAYS"):
        load_config(
            env_file=tmp_path / "missing.env",
            environ={"SUSHI_SPLIT_SQLITE_RETENTION_DAYS": "0"},
        )

    secret_cfg = SushiConfig(
        split_secret="split-secret-token-1234",
        whatsapp_agent_platform_token="wa-plat-secret-9999",
        mailgun_api_key="mg-api-secret-5555",
        mailgun_webhook_signing_key="mg-hook-secret-7777",
    )
    scrubbed = redact_secrets(
        "split=split-secret-token-1234 wa=wa-plat-secret-9999 "
        "mg=mg-api-secret-5555 hook=mg-hook-secret-7777",
        config=secret_cfg,
    )
    assert "split-secret-token-1234" not in scrubbed
    assert "wa-plat-secret-9999" not in scrubbed
    assert "mg-api-secret-5555" not in scrubbed
    assert "mg-hook-secret-7777" not in scrubbed


@pytest.mark.asyncio
async def test_research_backend_cli_sdk_and_cdp_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ResearchBackend tries gemini-api CLI (shell=False, scrubbed env), then SDK, then CDP."""
    from sushi.orchestra.research import CompositeResearchBackend

    cfg = SushiConfig(gemini_api_key="AIzaFakeKeyForTestOnly123456")
    calls: list[dict[str, Any]] = []

    async def fake_cli_runner(
        cmd: list[str], *, env: dict[str, str], timeout_s: float
    ) -> tuple[int, str, str]:
        calls.append({"cmd": cmd, "env": env, "timeout_s": timeout_s})
        if "run" in cmd:
            return 0, json.dumps({"id": "v1_interaction_42"}), ""
        return 0, json.dumps({"status": "completed", "text": "CLI deep research findings."}), ""

    monkeypatch.setenv("SUSHI_APP_SECRET", "top-secret-should-be-scrubbed")
    backend_cli = CompositeResearchBackend(
        config=cfg,
        which_fn=lambda name: r"C:\bin\gemini-api.exe" if name == "gemini-api" else None,
        cli_runner=fake_cli_runner,
    )
    res_cli = await backend_cli.run_research("Compare WebRTC SFUs", workspace_root=tmp_path)
    assert res_cli.backend == "gemini_api_cli"
    assert "CLI deep research findings" in res_cli.summary
    assert all("SUSHI_APP_SECRET" not in c["env"] for c in calls)
    assert all(c["env"].get("GEMINI_API_KEY") == cfg.gemini_api_key for c in calls)

    # Fallback 1: CLI absent -> google-genai Interactions API adapter
    sdk_calls: list[str] = []

    async def fake_sdk_runner(goal: str, *, timeout_s: float) -> str:
        sdk_calls.append(goal)
        return "SDK deep research report via deep-research-preview-04-2026."

    backend_sdk = CompositeResearchBackend(
        config=cfg,
        which_fn=lambda _name: None,
        sdk_runner=fake_sdk_runner,
    )
    res_sdk = await backend_sdk.run_research("Audit FastAPI SSE", workspace_root=tmp_path)
    assert res_sdk.backend == "google_genai_sdk"
    assert "SDK deep research report" in res_sdk.summary
    assert sdk_calls == ["Audit FastAPI SSE"]

    # Fallback 2: CLI & SDK fail -> CDP only when allow_cdp_fallback=True
    async def failing_sdk(goal: str, *, timeout_s: float) -> str:
        raise RuntimeError("429 quota exhausted")

    class FakeBrowser:
        async def dom_snapshot(self, *, session_id: str = "default") -> dict[str, Any]:
            return {
                "url": "https://example.org/docs",
                "title": "Docs",
                "excerpt": "CDP fallback research snippet.",
            }

    backend_cdp_blocked = CompositeResearchBackend(
        config=cfg,
        which_fn=lambda _name: None,
        sdk_runner=failing_sdk,
        browser_harness=FakeBrowser(),  # type: ignore[arg-type]
    )
    from sushi.orchestra.models import OrchestraResearchError

    with pytest.raises(OrchestraResearchError, match="ORCHESTRA_RESEARCH_FAILED"):
        await backend_cdp_blocked.run_research(
            "Fallback test", workspace_root=tmp_path, allow_cdp_fallback=False
        )

    res_cdp = await backend_cdp_blocked.run_research(
        "Fallback test", workspace_root=tmp_path, allow_cdp_fallback=True
    )
    assert res_cdp.backend == "browser_cdp"
    assert "CDP fallback research snippet" in res_cdp.summary


@pytest.mark.asyncio
async def test_scaffold_jails_paths_and_gates_new_vs_overwrite(tmp_path: Path) -> None:
    """7-file workspace scaffold confines paths, uses YELLOW for new, RED for overwrite."""
    from sushi.orchestra.models import OrchestraScaffoldError
    from sushi.orchestra.scaffold import REQUIRED_SCAFFOLD_FILES, WorkspaceScaffolder

    ws = tmp_path / "ws"
    ws.mkdir()
    _init_git_repo(ws)

    store = MemoryStore(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    requested_tiers: list[tuple[str, SafetyTier]] = []

    async def fake_approval_handler(req: Any) -> bool:
        requested_tiers.append((req.action, SafetyTier.RED))
        return False

    gate = SafetyGate(store, default_ttl_seconds=5.0)
    scaffolder = WorkspaceScaffolder(safety_gate=gate)

    # Path traversal outside workspace must fail closed
    with pytest.raises(OrchestraScaffoldError, match="ORCHESTRA_SCAFFOLD_VIOLATION"):
        await scaffolder.scaffold_workspace(
            workspace_root=ws,
            goal="Test escape",
            research_summary="Summary",
            grill_answers={"scope": "mvp"},
            extra_relative_paths=[Path("../escape.md")],
        )

    # New files succeed under YELLOW without Red prompt
    res = await scaffolder.scaffold_workspace(
        workspace_root=ws,
        goal="Build dashboard",
        research_summary="Use FastAPI + PWA.",
        grill_answers={"scope": "v1"},
        session_id="s1",
    )
    assert res.safety_tier == SafetyTier.YELLOW
    for rel in REQUIRED_SCAFFOLD_FILES:
        assert (ws / rel).is_file()
    assert (ws / "CLAUDE.md").is_file()
    assert len(res.scaffold_paths) >= 7

    # Overwriting existing files escalates to RED and fails closed when denied/timed out
    gate_short = SafetyGate(store, default_ttl_seconds=0.05)
    scaffolder_red = WorkspaceScaffolder(safety_gate=gate_short)
    with pytest.raises(OrchestraScaffoldError):
        await scaffolder_red.scaffold_workspace(
            workspace_root=ws,
            goal="Overwrite test",
            research_summary="New summary",
            grill_answers={"scope": "v2"},
            session_id="s1",
            overwrite_existing=True,
        )

    # Approving the RED request allows controlled overwrite
    async def auto_approve() -> None:
        for _ in range(40):
            pending = store.list_pending_approvals()
            if pending:
                store.resolve_approval(pending[0].request_id, decision="approve")
                return
            await asyncio.sleep(0.01)

    gate_approve = SafetyGate(store, default_ttl_seconds=2.0)
    scaffolder_approve = WorkspaceScaffolder(safety_gate=gate_approve)
    approver = asyncio.create_task(auto_approve())
    res_over = await scaffolder_approve.scaffold_workspace(
        workspace_root=ws,
        goal="Overwrite approved",
        research_summary="Updated summary",
        grill_answers={"scope": "v2"},
        session_id="s1",
        overwrite_existing=True,
    )
    await approver
    assert res_over.safety_tier == SafetyTier.RED
    assert "Updated summary" in (ws / "spec.md").read_text(encoding="utf-8")
    store.close()


@pytest.mark.asyncio
async def test_visual_qa_enforces_cross_provider_independence(tmp_path: Path) -> None:
    """VisualQa refuses Gemini self-grading and routes Gemini builds to non-Gemini VLM."""
    from sushi.orchestra.visual_qa import CrossModelVisualQa

    before_png = tmp_path / "before.png"
    after_png = tmp_path / "after.png"
    before_png.write_bytes(_make_png_bytes(b"BEFORE"))
    after_png.write_bytes(_make_png_bytes(b"AFTER"))

    fake_router = AsyncMock()
    fake_router.complete.return_value = RouterResponse(
        text=json.dumps(
            {
                "verdict": "PASS",
                "confidence": 0.94,
                "unmet_criteria": [],
                "weakest_assumptions": ["Static layout only"],
                "retry_hint": "",
            }
        ),
        provider="openrouter",
        model="qwen/qwen2.5-vl-72b-instruct:free",
        latency_ms=12.0,
    )

    qa = CrossModelVisualQa(router=fake_router)
    verdict = await qa.evaluate_visual_diff(
        before_png,
        after_png,
        goal="Render dark header",
        generator_provider="gemini",
        generator_model="gemini-3.8-flash",
    )
    assert isinstance(verdict, VisualCriticVerdict)
    assert verdict.action == "PASS"
    assert verdict.critic_provider == "openrouter"
    call_kwargs = fake_router.complete.call_args.kwargs
    assert "gemini" in call_kwargs["exclude_providers"]

    # If router illegally returns gemini for a gemini/agy build, fail closed
    fake_router.complete.return_value = RouterResponse(
        text='{"verdict":"PASS","confidence":0.99,"unmet_criteria":[]}',
        provider="gemini",
        model="gemini-3.8-flash",
        latency_ms=10.0,
    )
    from sushi.verification.models import CriticUnavailableError

    with pytest.raises(CriticUnavailableError):
        await qa.evaluate_visual_diff(
            before_png,
            after_png,
            goal="Render dark header",
            generator_provider="gemini",
        )


@pytest.mark.asyncio
async def test_orchestra_state_machine_pause_resume_circuit_breaker_and_api(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Orchestra persists SQLite state, pauses/resumes, guards locks/RSS, and trips breaker."""
    from sushi.orchestra.engine import OrchestraEngine
    from sushi.orchestra.models import (
        OrchestraBusyError,
        OrchestraRequest,
        OrchestraStage,
        ResearchArtifact,
    )

    ws = tmp_path / "project_ws"
    ws.mkdir()
    _init_git_repo(ws)

    cfg = SushiConfig(
        data_dir=tmp_path / "data",
        config_dir=tmp_path / "cfg",
        app_secret="test-orchestra-secret",
        gemini_api_key="AIzaFakeKey12345678",
        agy_min_free_mb=150,
        target_ram_mb=384,
        max_ram_mb=500,
    )
    store = MemoryStore(data_dir=cfg.data_dir, config_dir=cfg.config_dir)

    research_calls = 0

    class StubResearch:
        async def run_research(
            self,
            goal: str,
            *,
            workspace_root: Path,
            timeout_s: float = 60.0,
            allow_cdp_fallback: bool = False,
        ) -> ResearchArtifact:
            nonlocal research_calls
            research_calls += 1
            return ResearchArtifact(
                goal=goal,
                summary="Research: use clean FastAPI endpoint and responsive CSS grid.",
                backend="gemini_api_cli",
                sources=("https://example.org/spec",),
            )

    delegated_requests: list[DelegationRequest] = []

    class StubBridge:
        async def delegate(
            self,
            request: DelegationRequest,
            *,
            min_tier: SafetyTier | None = None,
        ) -> DelegationResult:
            delegated_requests.append(request)
            out_dir = request.workspace_root / ".sushi" / "orchestra" / "screens"
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / "before.png").write_bytes(_make_png_bytes(b"B1"))
            (out_dir / "after.png").write_bytes(_make_png_bytes(b"A1"))
            return DelegationResult(
                ok=True,
                exit_code=0,
                mode=request.mode,
                safety_tier=SafetyTier.YELLOW,
                summary="Built feature.",
            )

    qa_sequence: list[VisualCriticVerdict] = [
        VisualCriticVerdict(
            action="PATCH",
            confidence=0.8,
            unmet_criteria=("Button contrast too low",),
            weakest_assumptions=(),
            retry_hint="Increase contrast",
            critic_provider="openrouter",
            critic_model="qwen/qwen2.5-vl-72b-instruct:free",
        ),
        VisualCriticVerdict(
            action="PASS",
            confidence=0.95,
            unmet_criteria=(),
            weakest_assumptions=(),
            retry_hint="",
            critic_provider="openrouter",
            critic_model="qwen/qwen2.5-vl-72b-instruct:free",
        ),
    ]

    class StubVisualQa:
        async def evaluate_visual_diff(
            self,
            before_path: Path,
            after_path: Path,
            *,
            goal: str,
            generator_provider: str = "gemini",
            generator_model: str = "",
            dom_excerpt: str = "",
        ) -> VisualCriticVerdict:
            return qa_sequence.pop(0)

    async def fake_screenshot(run_dir: Path, stage_label: str) -> Path:
        p = run_dir / f"{stage_label}.png"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(_make_png_bytes(stage_label.encode("ascii")))
        return p

    ws_events: list[dict[str, Any]] = []

    async def capture_event(ev: dict[str, Any]) -> None:
        ws_events.append(ev)

    gate = SafetyGate(store, default_ttl_seconds=5.0)
    engine = OrchestraEngine(
        config=cfg,
        memory=store,
        safety_gate=gate,
        bridge=StubBridge(),  # type: ignore[arg-type]
        research_backend=StubResearch(),
        visual_qa=StubVisualQa(),
        screenshot_fn=fake_screenshot,
        on_event=capture_event,
        rss_fn=lambda _pid: 120.0,
    )

    run_paused = await engine.start_run(
        OrchestraRequest(goal="Build status page", workspace_root=ws, session_id="s1")
    )
    assert run_paused.stage == OrchestraStage.AWAITING_GRILL
    assert run_paused.grill_questions
    assert research_calls == 1
    assert any(ev.get("type") == "orchestra_grill_prompt" for ev in ws_events)

    # Simulate process restart with fresh OrchestraEngine on the same SQLite DB
    engine_restarted = OrchestraEngine(
        config=cfg,
        memory=store,
        safety_gate=gate,
        bridge=StubBridge(),  # type: ignore[arg-type]
        research_backend=StubResearch(),
        visual_qa=StubVisualQa(),
        screenshot_fn=fake_screenshot,
        on_event=capture_event,
        rss_fn=lambda _pid: 120.0,
    )
    completed = await engine_restarted.resume_run(
        run_paused.run_id,
        answers={q.key: "MVP scope" for q in run_paused.grill_questions},
    )
    assert completed.stage == OrchestraStage.COMPLETED
    assert completed.attempt == 2  # PATCH once -> PASS on attempt 2
    assert research_calls == 1  # Deep Research was NOT repeated across restart
    assert completed.before_png_path and Path(completed.before_png_path).is_file()
    assert completed.after_png_path and Path(completed.after_png_path).is_file()
    assert any(ev.get("type") == "orchestra_completed" for ev in ws_events)

    # Ensure plan -> accept_edits modes and tracked scaffold_paths were passed to AntigravityBridge
    assert any(r.mode == DelegationMode.PLAN for r in delegated_requests)
    accept_reqs = [r for r in delegated_requests if r.mode == DelegationMode.ACCEPT_EDITS]
    assert accept_reqs
    assert any(Path("spec.md") in r.target_paths for r in accept_reqs)

    # Verify zero raw PNG BLOBs stored in SQLite orchestra_runs / orchestra_steps
    with contextlib.closing(sqlite3.connect(cfg.data_dir / "sushi.db")) as raw_conn:
        row = raw_conn.execute(
            "SELECT before_png_path, after_png_path FROM orchestra_runs WHERE run_id = ?",
            (completed.run_id,),
        ).fetchone()
        assert row is not None
        assert isinstance(row[0], str) and row[0].endswith("before.png")
        assert isinstance(row[1], str) and row[1].endswith("after.png")
        steps = raw_conn.execute(
            "SELECT stage, artifact_path FROM orchestra_steps WHERE run_id = ?",
            (completed.run_id,),
        ).fetchall()
        assert len(steps) >= 4
        for _, art_path in steps:
            if art_path is not None:
                assert isinstance(art_path, str)

    # RSS headroom guard blocks launch when free RAM < agy_min_free_mb
    low_ram_engine = OrchestraEngine(
        config=cfg,
        memory=store,
        safety_gate=gate,
        bridge=StubBridge(),  # type: ignore[arg-type]
        research_backend=StubResearch(),
        visual_qa=StubVisualQa(),
        screenshot_fn=fake_screenshot,
        rss_fn=lambda _pid: 410.0,  # 500 - 410 = 90 MB < 150 MB
    )
    low_run = await low_ram_engine.start_run(
        OrchestraRequest(goal="Low RAM check", workspace_root=ws)
    )
    with pytest.raises(BridgeMemoryBudgetError):
        await low_ram_engine.resume_run(
            low_run.run_id,
            answers={q.key: "ok" for q in low_run.grill_questions},
        )

    # 3-attempt circuit breaker trips on repeated PATCH/ESCALATE
    class AlwaysFailQa:
        async def evaluate_visual_diff(
            self,
            before_path: Path,
            after_path: Path,
            *,
            goal: str,
            generator_provider: str = "gemini",
            generator_model: str = "",
            dom_excerpt: str = "",
        ) -> VisualCriticVerdict:
            return VisualCriticVerdict(
                action="PATCH",
                confidence=0.2,
                unmet_criteria=("Still broken",),
                weakest_assumptions=(),
                retry_hint="Fix layout",
                critic_provider="openrouter",
                critic_model="qwen/qwen2.5-vl-72b-instruct:free",
            )

    breaker_engine = OrchestraEngine(
        config=cfg,
        memory=store,
        safety_gate=gate,
        bridge=StubBridge(),  # type: ignore[arg-type]
        research_backend=StubResearch(),
        visual_qa=AlwaysFailQa(),
        screenshot_fn=fake_screenshot,
        on_event=capture_event,
        rss_fn=lambda _pid: 120.0,
    )
    breaker_run = await breaker_engine.start_run(
        OrchestraRequest(goal="Trip breaker", workspace_root=ws)
    )
    breaker_res = await breaker_engine.resume_run(
        breaker_run.run_id,
        answers={q.key: "ok" for q in breaker_run.grill_questions},
    )
    assert breaker_res.stage == OrchestraStage.CIRCUIT_OPEN
    assert breaker_res.attempt == 3
    assert breaker_res.error_code == "ORCHESTRA_CIRCUIT_OPEN"
    assert any(ev.get("type") == "orchestra_circuit_open" for ev in ws_events)

    # Single-flight lock rejects concurrent execution with ORCHESTRA_BUSY
    entered = asyncio.Event()
    release = asyncio.Event()

    class SlowResearch:
        async def run_research(
            self,
            goal: str,
            *,
            workspace_root: Path,
            timeout_s: float = 60.0,
            allow_cdp_fallback: bool = False,
        ) -> ResearchArtifact:
            entered.set()
            await release.wait()
            return ResearchArtifact(goal=goal, summary="Slow done", backend="gemini_api_cli")

    lock_engine = OrchestraEngine(
        config=cfg,
        memory=store,
        safety_gate=gate,
        bridge=StubBridge(),  # type: ignore[arg-type]
        research_backend=SlowResearch(),
        visual_qa=AlwaysFailQa(),
        screenshot_fn=fake_screenshot,
        rss_fn=lambda _pid: 120.0,
    )
    t1 = asyncio.create_task(
        lock_engine.start_run(OrchestraRequest(goal="Run 1", workspace_root=ws))
    )
    await entered.wait()
    with pytest.raises(OrchestraBusyError, match="ORCHESTRA_BUSY"):
        await lock_engine.start_run(OrchestraRequest(goal="Run 2", workspace_root=ws))
    release.set()
    await t1

    # FastPathRouter < 50 ms Tier-0 bypass remains preserved
    fp = FastPathRouter(
        safety_gate=gate,
        handlers=OSHandlers(workspace_dir=cfg.data_dir / "workspace"),
    )
    t0 = time.perf_counter()
    fp_res = await fp.handle("what is 19 + 23")
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert fp_res.matched is True
    assert "42" in fp_res.reply
    assert elapsed_ms < 50.0

    # REST API routes: POST /api/orchestra/runs, GET /api/orchestra/runs/{id}, POST .../resume
    app = create_app(cfg, memory=store, orchestra_engine=engine)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://127.0.0.1:8090"
    ) as client:
        login = await client.post("/api/auth/login", json={"secret": cfg.app_secret})
        assert login.status_code == 200
        create_resp = await client.post(
            "/api/orchestra/runs",
            json={"goal": "API Orchestra Test", "workspace_root": str(ws)},
        )
        assert create_resp.status_code == 201
        created_data = create_resp.json()
        assert created_data["stage"] == "awaiting_grill"
        run_id = created_data["run_id"]

        get_resp = await client.get(f"/api/orchestra/runs/{run_id}")
        assert get_resp.status_code == 200
        assert get_resp.json()["run_id"] == run_id

        # Re-seed QA sequence for resume
        qa_sequence[:] = [
            VisualCriticVerdict(
                action="PASS",
                confidence=0.96,
                unmet_criteria=(),
                weakest_assumptions=(),
                retry_hint="",
                critic_provider="openrouter",
                critic_model="qwen/qwen2.5-vl-72b-instruct:free",
            )
        ]
        resume_resp = await client.post(
            f"/api/orchestra/runs/{run_id}/resume",
            json={"answers": {q["key"]: "API answer" for q in created_data["grill_questions"]}},
        )
        assert resume_resp.status_code == 200
        assert resume_resp.json()["stage"] == "completed"

    # CLI subcommand `sushi orchestra status`
    env_path = tmp_path / ".env"
    env_path.write_text(
        f"SUSHI_DATA_DIR={cfg.data_dir}\nSUSHI_CONFIG_DIR={cfg.config_dir}\n",
        encoding="utf-8",
    )
    rc = cli_main(["orchestra", "status", "--run-id", run_id, "--env-file", str(env_path)])
    assert rc == 0
    store.close()


@pytest.mark.asyncio
async def test_orchestra_resume_failure_marks_failed_captures_before_once_and_no_double_verify(
    tmp_path: Path,
) -> None:
    """Gate 5B RED: resume_run marks FAILED on error/cancel and captures before.png once."""
    from sushi.orchestra import OrchestraEngine
    from sushi.orchestra.models import OrchestraRequest, OrchestraStage, ResearchArtifact
    from sushi.verification.models import VisualCriticVerdict

    ws = tmp_path / "ws"
    ws.mkdir()
    _init_git_repo(ws)

    cfg = SushiConfig(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    store = MemoryStore(data_dir=cfg.data_dir, config_dir=cfg.config_dir)
    gate = SafetyGate(store, default_ttl_seconds=5.0)

    delegate_calls: list[DelegationRequest] = []

    class _FakeBridge:
        async def delegate(
            self, req: DelegationRequest, *, min_tier: SafetyTier | None = None
        ) -> DelegationResult:
            delegate_calls.append(req)
            if req.session_id == "fail-build" and req.mode == DelegationMode.ACCEPT_EDITS:
                return DelegationResult(
                    ok=False,
                    exit_code=1,
                    mode=req.mode,
                    safety_tier=SafetyTier.YELLOW,
                    summary="build failed",
                    error_code="BUILD_ERR",
                )
            return DelegationResult(
                ok=True,
                exit_code=0,
                mode=req.mode,
                safety_tier=SafetyTier.YELLOW,
                summary="ok",
            )

    screenshots: list[str] = []

    async def _shot(run_dir: Path, label: str) -> Path:
        screenshots.append(label)
        run_dir.mkdir(parents=True, exist_ok=True)
        p = run_dir / f"{label}-{len(screenshots)}.png"
        p.write_bytes(_make_png_bytes())
        return p

    vqa_calls = 0

    class _RetryVisualQa:
        async def evaluate_visual_diff(
            self,
            before_path: Path,
            after_path: Path,
            *,
            goal: str,
            generator_provider: str = "gemini",
            generator_model: str = "",
            dom_excerpt: str = "",
        ) -> VisualCriticVerdict:
            nonlocal vqa_calls
            vqa_calls += 1
            return VisualCriticVerdict(
                action="PATCH",
                confidence=0.4,
                unmet_criteria=("needs work",),
                weakest_assumptions=("layout",),
                retry_hint="fix padding",
                critic_provider="openrouter",
                critic_model="qwen/qwen2.5-vl-72b-instruct:free",
            )

    class _BoomScaffolder:
        async def scaffold_workspace(self, **_kwargs: Any) -> Any:
            raise RuntimeError("scaffold crash")

    class _OkResearch:
        async def run_research(
            self,
            goal: str,
            *,
            workspace_root: Path,
            timeout_s: float = 60.0,
            allow_cdp_fallback: bool = False,
        ) -> ResearchArtifact:
            return ResearchArtifact(goal=goal, summary="research", backend="stub")

    # 1. Error in SCAFFOLD transitions SQLite stage to FAILED and re-raises
    eng_fail_scaffold = OrchestraEngine(
        config=cfg,
        memory=store,
        safety_gate=gate,
        bridge=_FakeBridge(),  # type: ignore[arg-type]
        research_backend=_OkResearch(),
        scaffolder=_BoomScaffolder(),  # type: ignore[arg-type]
        visual_qa=_RetryVisualQa(),
        screenshot_fn=_shot,
        rss_fn=lambda _pid: 120.0,
    )
    st = await eng_fail_scaffold.start_run(
        OrchestraRequest(goal="Build demo", workspace_root=ws, session_id="session-1")
    )
    ans = {q.key: "yes" for q in st.grill_questions}
    with pytest.raises(RuntimeError, match="scaffold crash"):
        await eng_fail_scaffold.resume_run(st.run_id, answers=ans)
    after_err = store.get_orchestra_run(st.run_id)
    assert after_err is not None and after_err.stage == OrchestraStage.FAILED.value
    assert after_err.status == "failed"

    # 2. Failed build skips Visual QA, verify=False on bridge reqs, before captured once
    screenshots.clear()
    delegate_calls.clear()
    eng_fail_build = OrchestraEngine(
        config=cfg,
        memory=store,
        safety_gate=gate,
        bridge=_FakeBridge(),  # type: ignore[arg-type]
        research_backend=_OkResearch(),
        visual_qa=_RetryVisualQa(),
        screenshot_fn=_shot,
        rss_fn=lambda _pid: 120.0,
    )
    st2 = await eng_fail_build.start_run(
        OrchestraRequest(goal="Build failing app", workspace_root=ws, session_id="fail-build")
    )
    ans2 = {q.key: "yes" for q in st2.grill_questions}
    res2 = await eng_fail_build.resume_run(st2.run_id, answers=ans2)
    assert res2.stage == OrchestraStage.FAILED
    assert screenshots.count("before") == 1
    assert vqa_calls == 0
    assert all(req.verify is False for req in delegate_calls)
    store.close()


@pytest.mark.asyncio
async def test_workspace_scaffolder_blocks_protected_extra_and_toctou_symlink(
    tmp_path: Path,
) -> None:
    """Gate 5B RED: Scaffolder rejects protected extra_relative_paths & TOCTOU symlinks."""
    from sushi.orchestra.models import OrchestraScaffoldError
    from sushi.orchestra.scaffold import WorkspaceScaffolder

    ws = tmp_path / "ws"
    ws.mkdir()
    outside = tmp_path / "secret.txt"
    outside.write_text("do-not-overwrite", encoding="utf-8")

    cfg = SushiConfig(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    store = MemoryStore(data_dir=cfg.data_dir, config_dir=cfg.config_dir)
    gate = SafetyGate(store, default_ttl_seconds=5.0)

    scaffolder = WorkspaceScaffolder(safety_gate=gate)
    with pytest.raises(OrchestraScaffoldError):
        await scaffolder.scaffold_workspace(
            workspace_root=ws,
            goal="Goal",
            research_summary="Summary",
            grill_answers={"scope": "x"},
            session_id="s1",
            extra_relative_paths=[Path(".env")],
        )

    class _ToctouGate(SafetyGate):
        async def gate_and_execute(
            self, req: Any, executor: Any, **_kwargs: Any
        ) -> Any:
            target = ws / "spec.md"
            if target.exists():
                target.unlink()
            try:
                target.symlink_to(outside)
            except OSError:
                pytest.skip("Symlink creation requires elevated privileges on this host")
            return await super().gate_and_execute(req, executor, **_kwargs)

    toctou_scaffolder = WorkspaceScaffolder(safety_gate=_ToctouGate(store, default_ttl_seconds=5.0))
    with pytest.raises((OrchestraScaffoldError, Exception)):
        await toctou_scaffolder.scaffold_workspace(
            workspace_root=ws,
            goal="Goal",
            research_summary="Summary",
            grill_answers={"scope": "x"},
            session_id="s1",
        )
    assert outside.read_text(encoding="utf-8") == "do-not-overwrite"
    store.close()


@pytest.mark.asyncio
async def test_visual_qa_rejects_symlink_and_path_jail_case_short_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Gate 5B RED: Visual QA rejects symlinks; path_jail handles mixed-case 8.3 prefixes."""
    from sushi.body.path_jail import PathJailViolation, check_windows_path_hygiene
    from sushi.orchestra.visual_qa import _load_image_part

    secret_png = tmp_path / "secret.png"
    secret_png.write_bytes(_make_png_bytes())
    link_png = tmp_path / "link.png"
    try:
        link_png.symlink_to(secret_png)
    except OSError:
        link_png = secret_png
    if link_png is not secret_png:
        with pytest.raises(ValueError, match="symlink|junction"):
            _load_image_part(link_png)

    ws_upper = tmp_path / "WSROOT"
    ws_upper.mkdir()
    monkeypatch.setattr(
        "sushi.body.path_jail.is_symlink_or_junction",
        lambda _p: False,
    )
    bad_short = Path(str(ws_upper).lower()) / "PROGRA~1" / "file.txt"
    with pytest.raises(PathJailViolation):
        check_windows_path_hygiene(bad_short, bad_short, workspace_root=ws_upper)

    # Verify _default_cli_runner bounded stdout/stderr drain and timeout tree kill
    import sys

    from sushi.orchestra.research import _default_cli_runner

    rc_ok, out_ok, err_ok = await _default_cli_runner(
        [sys.executable, "-c", "import sys; print('hello'); print('warn', file=sys.stderr)"],
        env={"PATH": ""},
        timeout_s=5.0,
    )
    assert rc_ok == 0 and "hello" in out_ok and "warn" in err_ok

    with pytest.raises(TimeoutError):
        await _default_cli_runner(
            [sys.executable, "-c", "import time; time.sleep(5)"],
            env={"PATH": ""},
            timeout_s=0.15,
        )

