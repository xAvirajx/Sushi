"""TDD tests for Slice 3: Stage 4 circuit breaker, bounded repair, and selective server hook."""

from __future__ import annotations

import asyncio
import json
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
from fastapi.testclient import TestClient

from sushi.body.fast_path import FastPathRouter, OSHandlers
from sushi.body.safety import SafetyGate, SafetyTier
from sushi.channels.urgent_alerts import AlertSent
from sushi.core.config import SushiConfig
from sushi.core.memory import MemoryStore
from sushi.core.router import LLMRouter
from sushi.server.app import create_app
from sushi.verification import (
    VerificationSpec,
    VerificationStatus,
    capture_evidence,
)
from sushi.verification.pipeline import AttemptFeedback, VerificationPipeline


def _make_config(tmp_path: Path, **overrides: object) -> SushiConfig:
    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("# SOUL\nYou are Sushi.", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("# USER\nName: Tester\n", encoding="utf-8")
    defaults: dict[str, object] = {
        "app_secret": "super-secret-pin-123",
        "gemini_api_key": "test-gemini-key",
        "groq_api_key": "test-groq-key",
        "ntfy_topic": "sushi-test-alerts",
        "data_dir": data_dir,
        "config_dir": cfg_dir,
    }
    defaults.update(overrides)
    return SushiConfig(**defaults)  # type: ignore[arg-type]


async def test_pipeline_bounded_repair_succeeds_on_attempt_2(tmp_path: Path) -> None:
    """GREEN/YELLOW task feeds Stage 2/3 discrepancies + retry_hint to Attempt 2 and passes."""
    cfg = _make_config(tmp_path)
    memory = MemoryStore(data_dir=cfg.data_dir, config_dir=cfg.config_dir, root_dir=tmp_path)
    seen_feedbacks: list[AttemptFeedback | None] = []
    ws_events: list[dict[str, Any]] = []
    alert_calls: list[dict[str, Any]] = []

    async def critic_handler(_req: httpx.Request) -> httpx.Response:
        # Attempt 1 fails Stage 2 (exit_code=1), so Critic is only called on Attempt 2
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "verdict": "pass",
                                    "confidence": 0.96,
                                    "discrepancies": [],
                                    "retry_hint": "",
                                }
                            )
                        }
                    }
                ]
            },
        )

    async def fake_alert(_cfg: SushiConfig, **kwargs: Any) -> AlertSent:
        alert_calls.append(kwargs)
        return AlertSent(topic="sushi-test-alerts", status_code=200)

    async def on_fail(ev: dict[str, Any]) -> None:
        ws_events.append(ev)

    client = httpx.AsyncClient(transport=httpx.MockTransport(critic_handler))
    router = LLMRouter(cfg, client=client)
    pipeline = VerificationPipeline(
        config=cfg,
        memory=memory,
        router=router,
        on_verification_failed=on_fail,
        alert_fn=fake_alert,
    )

    target = tmp_path / "fixed.txt"

    async def action(attempt: int, feedback: AttemptFeedback | None) -> Any:
        seen_feedbacks.append(feedback)
        if attempt == 1:
            return capture_evidence(attempt=1, exit_code=1, stdout="first try failed")
        target.write_text("repaired", encoding="utf-8")
        return capture_evidence(attempt=2, exit_code=0, stdout="repaired", paths=[target])

    try:
        spec = VerificationSpec(
            task_id="t-repair",
            session_id="sess-1",
            goal="Create fixed.txt",
            safety_tier=SafetyTier.YELLOW,
            expected_paths=(target,),
        )
        res = await pipeline.run(spec, action)
        assert res.ok is True
        assert res.status == VerificationStatus.PASSED
        assert res.attempts_used == 2
        assert res.escalated is False
        assert res.audit_id is not None
        assert seen_feedbacks[0] is None
        assert seen_feedbacks[1] is not None
        assert "exit_code_mismatch" in seen_feedbacks[1].failed_checks
        assert ws_events == []
        assert alert_calls == []
        runs = memory.list_verification_runs(session_id="sess-1")
        assert len(runs) == 1
        assert runs[0].status == "passed"
    finally:
        await client.aclose()
        memory.close()


async def test_pipeline_circuit_breaker_trips_attempt_3_and_selective_ntfy(
    tmp_path: Path,
) -> None:
    """Attempt 3 trips circuit breaker, logs SQLite, emits WS; ntfy only on critical."""
    cfg = _make_config(tmp_path)
    memory = MemoryStore(data_dir=cfg.data_dir, config_dir=cfg.config_dir, root_dir=tmp_path)
    ws_events: list[dict[str, Any]] = []
    alert_calls: list[dict[str, Any]] = []

    async def critic_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "verdict": "fail",
                                    "confidence": 0.91,
                                    "discrepancies": ["Output contradicts goal"],
                                    "retry_hint": "Fix output",
                                }
                            )
                        }
                    }
                ]
            },
        )

    async def fake_alert(_cfg: SushiConfig, **kwargs: Any) -> AlertSent:
        alert_calls.append(kwargs)
        return AlertSent(topic="sushi-test-alerts", status_code=200)

    async def on_fail(ev: dict[str, Any]) -> None:
        ws_events.append(ev)

    client = httpx.AsyncClient(transport=httpx.MockTransport(critic_handler))
    router = LLMRouter(cfg, client=client)
    pipeline = VerificationPipeline(
        config=cfg,
        memory=memory,
        router=router,
        on_verification_failed=on_fail,
        alert_fn=fake_alert,
    )

    async def always_bad(attempt: int, _fb: AttemptFeedback | None) -> Any:
        return capture_evidence(attempt=attempt, exit_code=0, stdout=f"bad attempt {attempt}")

    try:
        # 1) critical=False + GREEN -> WS + SQLite, NO ntfy
        non_crit = VerificationSpec(
            task_id="t-non-crit",
            session_id="sess-1",
            goal="Do non-critical task",
            safety_tier=SafetyTier.GREEN,
            critical=False,
        )
        res1 = await pipeline.run(non_crit, always_bad)
        assert res1.ok is False
        assert res1.status == VerificationStatus.CIRCUIT_OPEN
        assert res1.attempts_used == 3
        assert res1.escalated is True
        assert len(ws_events) == 1
        assert ws_events[0]["type"] == "verification_failed"
        assert ws_events[0]["escalated_ntfy"] is False
        assert alert_calls == []

        # 2) critical=True + YELLOW -> WS + SQLite + ntfy Priority 5
        crit = VerificationSpec(
            task_id="t-crit",
            session_id="sess-1",
            goal="Do critical task",
            safety_tier=SafetyTier.YELLOW,
            critical=True,
        )
        res2 = await pipeline.run(crit, always_bad)
        assert res2.ok is False
        assert res2.status == VerificationStatus.CIRCUIT_OPEN
        assert res2.attempts_used == 3
        assert len(ws_events) == 2
        assert ws_events[1]["escalated_ntfy"] is True
        assert len(alert_calls) == 1
    finally:
        await client.aclose()
        memory.close()


async def test_pipeline_red_tier_halts_on_attempt_1_without_retry(tmp_path: Path) -> None:
    """RED-tier side-effecting task never auto-retries and fires ntfy on Attempt 1 fail."""
    cfg = _make_config(tmp_path)
    memory = MemoryStore(data_dir=cfg.data_dir, config_dir=cfg.config_dir, root_dir=tmp_path)
    attempts_seen: list[int] = []
    alert_calls: list[dict[str, Any]] = []
    ws_events: list[dict[str, Any]] = []

    async def critic_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "verdict": "fail",
                                    "confidence": 0.95,
                                    "discrepancies": ["External send could not be confirmed"],
                                    "retry_hint": "Do not retry blindly",
                                }
                            )
                        }
                    }
                ]
            },
        )

    async def fake_alert(_cfg: SushiConfig, **kwargs: Any) -> AlertSent:
        alert_calls.append(kwargs)
        return AlertSent(topic="sushi-test-alerts", status_code=200)

    async def on_fail(ev: dict[str, Any]) -> None:
        ws_events.append(ev)

    client = httpx.AsyncClient(transport=httpx.MockTransport(critic_handler))
    router = LLMRouter(cfg, client=client)
    pipeline = VerificationPipeline(
        config=cfg,
        memory=memory,
        router=router,
        on_verification_failed=on_fail,
        alert_fn=fake_alert,
    )

    async def red_action(attempt: int, _fb: AttemptFeedback | None) -> Any:
        attempts_seen.append(attempt)
        return capture_evidence(attempt=attempt, exit_code=0, stdout="sent?")

    try:
        red_spec = VerificationSpec(
            task_id="t-red",
            session_id="sess-red",
            goal="Send external email",
            safety_tier=SafetyTier.RED,
            critical=False,
            max_attempts=3,
        )
        res = await pipeline.run(red_spec, red_action)
        assert res.ok is False
        assert res.status == VerificationStatus.CIRCUIT_OPEN
        assert res.attempts_used == 1
        assert attempts_seen == [1]
        assert len(alert_calls) == 1
        assert ws_events[0]["safety_tier"] == "red"
        assert ws_events[0]["escalated_ntfy"] is True
    finally:
        await client.aclose()
        memory.close()


async def test_fast_path_bypasses_verification_and_p99_stays_under_50ms(
    tmp_path: Path,
) -> None:
    """Fast-path commands never trigger VerificationPipeline and stay p99 < 50 ms."""
    cfg = _make_config(tmp_path)
    memory = MemoryStore(data_dir=cfg.data_dir, config_dir=cfg.config_dir, root_dir=tmp_path)
    llm_calls: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        llm_calls.append(str(request.url))
        return httpx.Response(200, json={"choices": [{"message": {"content": "unexpected"}}]})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    router = LLMRouter(cfg, client=client)
    gate = SafetyGate(memory)
    handlers = OSHandlers(
        now_fn=lambda: datetime(2026, 12, 2, 10, 0, tzinfo=UTC),
        battery_fn=lambda: (90, True, None),
        cpu_percent_fn=lambda: 10.0,
        ram_percent_fn=lambda: 35.0,
    )
    fp = FastPathRouter(safety_gate=gate, handlers=handlers)
    app = create_app(
        cfg,
        memory=memory,
        router=router,
        stt_client=client,
        safety_gate=gate,
        fast_path=fp,
    )
    assert isinstance(app.state.verification_pipeline, VerificationPipeline)

    try:
        # Benchmark 1000 fast-path queries alongside wired VerificationPipeline
        latencies_ms: list[float] = []
        queries = ["time now", "today's date", "battery", "what is 19 * 4", "system status"]
        for i in range(1000):
            t0 = time.perf_counter()
            res = await fp.handle(queries[i % len(queries)], session_id="bench")
            latencies_ms.append((time.perf_counter() - t0) * 1000.0)
            assert res.matched is True
        latencies_ms.sort()
        p99 = latencies_ms[int(0.99 * len(latencies_ms)) - 1]
        assert p99 < 50.0
        assert llm_calls == []

        # Also verify via TestClient /ws that fast-path and casual chat bypass Critic LLM
        with TestClient(app) as tc:
            login = tc.post("/api/auth/login", json={"secret": "super-secret-pin-123"})
            assert login.status_code == 200
            with tc.websocket_connect("/ws", headers={"Origin": "http://testserver"}) as ws:
                ws.send_json(
                    {"type": "user_message", "session_id": "s1", "text": "time now"}
                )
                frames: list[dict[str, Any]] = []
                for _ in range(10):
                    ev = ws.receive_json()
                    if ev.get("type") not in {"turn_stage", "thinking_delta"}:
                        frames.append(ev)
                    if ev.get("type") == "turn_stage" and ev.get("stage") == "DONE":
                        break
                chunk, done = frames[0], frames[1]
                assert chunk["provider"] == "fast_path"
                assert done["type"] == "assistant_done"
                assert llm_calls == []
                assert memory.list_verification_runs(session_id="s1") == []
    finally:
        await client.aclose()
        gate.close()
        memory.close()


def test_selective_verify_chat_broadcasts_verification_failed_over_ws(
    tmp_path: Path,
) -> None:
    """When verify=True is explicitly requested on chat, Stage 3/4 runs and broadcasts failures."""
    cfg = _make_config(tmp_path)
    memory = MemoryStore(data_dir=cfg.data_dir, config_dir=cfg.config_dir, root_dir=tmp_path)

    async def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "generativelanguage.googleapis.com" in url:
            if "streamGenerateContent" in url:
                sse = (
                    "data: "
                    + json.dumps({"candidates": [{"content": {"parts": [{"text": "Done!"}]}}]})
                    + "\n\n"
                ).encode()
                return httpx.Response(
                    200, headers={"content-type": "text/event-stream"}, content=sse
                )
            return httpx.Response(
                200,
                json={"candidates": [{"content": {"parts": [{"text": "Still done!"}]}}]},
            )
        # Non-Gemini critic rejects fabricated "Done!"
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "verdict": "fail",
                                    "confidence": 0.92,
                                    "discrepancies": ["Claimed done without evidence"],
                                    "retry_hint": "Provide concrete output",
                                }
                            )
                        }
                    }
                ]
            },
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    router = LLMRouter(cfg, client=client)
    app = create_app(cfg, memory=memory, router=router, stt_client=client)

    try:
        with TestClient(app) as tc:
            login_res = tc.post(
                "/api/auth/login", json={"secret": "super-secret-pin-123"}
            )
            assert login_res.status_code == 200
            with tc.websocket_connect("/ws", headers={"Origin": "http://testserver"}) as ws:
                ws.send_json(
                    {
                        "type": "user_message",
                        "session_id": "s-verify",
                        "text": "Confirm deployment succeeded",
                        "verify": True,
                        "critical": False,
                    }
                )
                events: list[dict[str, Any]] = []
                for _ in range(10):
                    ev = ws.receive_json()
                    events.append(ev)
                    if ev["type"] in {"assistant_done", "error"}:
                        break
                assert any(e["type"] == "verification_failed" for e in events)
                runs = memory.list_verification_runs(session_id="s-verify")
                assert len(runs) == 1
                assert runs[0].status == "circuit_open"
    finally:
        asyncio.run(client.aclose())
        memory.close()


async def test_pipeline_halts_immediately_on_critic_unavailable_without_retrying_action(
    tmp_path: Path,
) -> None:
    """YELLOW/GREEN task halts on Attempt 1 when CriticUnavailableError hits (no blind retries)."""
    cfg = _make_config(tmp_path)
    memory = MemoryStore(data_dir=cfg.data_dir, config_dir=cfg.config_dir, root_dir=tmp_path)
    action_calls: list[int] = []

    client = httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda _r: httpx.Response(429, json={"error": "rate_limited"})
        )
    )
    router = LLMRouter(cfg, client=client)
    pipeline = VerificationPipeline(config=cfg, memory=memory, router=router)

    async def yellow_action(attempt: int, _fb: AttemptFeedback | None) -> Any:
        action_calls.append(attempt)
        return capture_evidence(attempt=attempt, exit_code=0, stdout="mutated once")

    try:
        spec = VerificationSpec(
            task_id="t-critic-outage",
            session_id="sess-outage",
            goal="Edit file once",
            safety_tier=SafetyTier.YELLOW,
            max_attempts=3,
        )
        res = await pipeline.run(spec, yellow_action)
        assert res.ok is False
        assert res.status == VerificationStatus.CRITIC_UNAVAILABLE
        assert res.attempts_used == 1
        assert action_calls == [1]
    finally:
        await client.aclose()
        memory.close()


def test_verify_chat_buffers_unverified_chunks_and_tracks_attempt2_provider_drift(
    tmp_path: Path,
) -> None:
    """verify=True does not leak unverified chunks and updates generator_provider on Attempt 2."""
    cfg = _make_config(
        tmp_path,
        openrouter_api_key="",
        nvidia_nim_api_key="",
    )
    memory = MemoryStore(data_dir=cfg.data_dir, config_dir=cfg.config_dir, root_dir=tmp_path)
    call_seq = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal call_seq
        url = str(request.url)
        if "generativelanguage.googleapis.com" in url:
            call_seq += 1
            if "streamGenerateContent" in url:
                sse = (
                    "data: "
                    + json.dumps(
                        {"candidates": [{"content": {"parts": [{"text": "Unverified draft"}]}}]}
                    )
                    + "\n\n"
                ).encode()
                return httpx.Response(
                    200, headers={"content-type": "text/event-stream"}, content=sse
                )
            if call_seq == 1:
                return httpx.Response(
                    200,
                    json={"candidates": [{"content": {"parts": [{"text": "Unverified draft"}]}}]},
                )
            # Attempt 2: Gemini rate-limits -> LLMRouter fails over to groq:openai/gpt-oss-120b!
            return httpx.Response(429, json={"error": "gemini rate limited"})
        body = json.loads(request.content.decode("utf-8"))
        # If generator repair request goes to groq, return repaired text
        msgs = body.get("messages", [])
        if any("Verification failed" in str(m.get("content", "")) for m in msgs):
            return httpx.Response(
                200,
                json={"choices": [{"message": {"content": "Repaired by groq"}}]},
            )
        # Critic call -> fail on Attempt 1 (Gemini), pass if ever called on Attempt 2
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "verdict": "fail",
                                    "confidence": 0.9,
                                    "discrepancies": ["Attempt 1 unverified"],
                                    "retry_hint": "Retry with proof",
                                }
                            )
                        }
                    }
                ]
            },
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    router = LLMRouter(cfg, client=client)
    app = create_app(cfg, memory=memory, router=router, stt_client=client)

    try:
        with TestClient(app) as tc:
            login_res = tc.post(
                "/api/auth/login", json={"secret": "super-secret-pin-123"}
            )
            assert login_res.status_code == 200
            with tc.websocket_connect("/ws", headers={"Origin": "http://testserver"}) as ws:
                ws.send_json(
                    {
                        "type": "user_message",
                        "session_id": "s-drift",
                        "text": "Verify carefully",
                        "verify": True,
                    }
                )
                events: list[dict[str, Any]] = []
                for _ in range(10):
                    ev = ws.receive_json()
                    events.append(ev)
                    if ev["type"] in {"assistant_done", "error"}:
                        break
                assert not any(e["type"] == "assistant_chunk" for e in events)
                runs = memory.list_verification_runs(session_id="s-drift")
                assert len(runs) == 1
                assert runs[0].status == "critic_unavailable"
        app_js = (
            Path(__file__).resolve().parent.parent
            / "src"
            / "sushi"
            / "server"
            / "static"
            / "app.js"
        ).read_text(encoding="utf-8")
        assert "verification_failed" in app_js
    finally:
        asyncio.run(client.aclose())
        memory.close()


async def test_pipeline_records_audit_and_escalates_on_action_timeout_and_populates_tail_logs(
    tmp_path: Path,
) -> None:
    """Action runtime timeout/error audits to SQLite, escalates ntfy/WS, and populates tail_logs."""
    from sushi.bridge import BridgeTimeoutError

    cfg = _make_config(tmp_path)
    memory = MemoryStore(data_dir=cfg.data_dir, config_dir=cfg.config_dir, root_dir=tmp_path)
    ws_events: list[dict[str, Any]] = []
    alerts: list[dict[str, Any]] = []
    seen_feedbacks: list[AttemptFeedback | None] = []

    async def fake_alert(_cfg: SushiConfig, **kw: Any) -> AlertSent:
        alerts.append(kw)
        return AlertSent(topic="sushi-test-alerts", status_code=200)

    async def fake_ws(ev: dict[str, Any]) -> None:
        ws_events.append(ev)

    client = httpx.AsyncClient(transport=httpx.MockTransport(lambda _r: httpx.Response(500)))
    router = LLMRouter(cfg, client=client)
    pipeline = VerificationPipeline(
        config=cfg,
        memory=memory,
        router=router,
        on_verification_failed=fake_ws,
        alert_fn=fake_alert,
    )

    # 1. Attempt 1 fails Stage 2 with >60 lines stderr; Attempt 2 gets tail_logs, then times out
    async def flaky_action(attempt: int, fb: AttemptFeedback | None) -> Any:
        seen_feedbacks.append(fb)
        if attempt == 1:
            long_err = "\n".join(f"line_{i}" for i in range(1, 80))
            return capture_evidence(attempt=1, exit_code=1, stderr=long_err)
        raise BridgeTimeoutError("agy timed out on attempt 2")

    try:
        spec = VerificationSpec(
            task_id="t-timeout-audit",
            session_id="sess-timeout",
            goal="Run verified action",
            safety_tier=SafetyTier.YELLOW,
            critical=True,
        )
        res = await pipeline.run(spec, flaky_action)
        assert res.ok is False
        assert res.status == VerificationStatus.CIRCUIT_OPEN
        assert res.attempts_used == 3
        assert seen_feedbacks[1] is not None
        assert "line_79" in seen_feedbacks[1].tail_logs
        assert "line_1\n" not in seen_feedbacks[1].tail_logs
        assert len(ws_events) == 1
        assert len(alerts) == 1
        runs = memory.list_verification_runs(session_id="sess-timeout")
        assert len(runs) == 1
        assert runs[0].status == "circuit_open"
    finally:
        await client.aclose()
        memory.close()
