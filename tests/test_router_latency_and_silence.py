"""TDD tests for LLMRouter TTFB timeout failover, cooldowns, and WS non-silence."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx
from fastapi.testclient import TestClient

from sushi.body.cua_mcp import CuaMcpBridge
from sushi.body.fast_path import FastPathRouter, OSHandlers
from sushi.body.safety import SafetyGate
from sushi.core.config import SushiConfig
from sushi.core.memory import MemoryStore
from sushi.core.router import (
    FAST_TTFB_TIMEOUT_SECONDS,
    REASONING_TTFB_TIMEOUT_SECONDS,
    ChatMessage,
    LLMRouter,
    StreamChunk,
    TaskProfile,
)
from sushi.server.app import create_app


def _make_config(**overrides: object) -> SushiConfig:
    defaults: dict[str, object] = {
        "gemini_api_key": "test-gemini-key",
        "groq_api_key": "test-groq-key",
        "openrouter_api_key": "test-openrouter-key",
        "nvidia_nim_api_key": "test-nim-key",
    }
    defaults.update(overrides)
    return SushiConfig(**defaults)  # type: ignore[arg-type]


def test_ttfb_timeout_constants_bounded_and_distinct_from_total() -> None:
    """Fast TTFB <= 6.0s and reasoning TTFB <= 12.0s."""
    assert FAST_TTFB_TIMEOUT_SECONDS <= 6.0
    assert REASONING_TTFB_TIMEOUT_SECONDS <= 12.0


async def test_stream_ttfb_stalled_provider_fails_over_fast_and_cools_down() -> None:
    """Stalled or 5xx primary fails over immediately to Groq without sleeping 1s or retrying 20s."""
    seen_timeouts: list[dict[str, float]] = []
    calls: list[str] = []
    sleeps: list[float] = []
    now = [1000.0]

    async def fake_sleep(delay: float) -> None:
        sleeps.append(delay)

    async def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        calls.append(url)
        seen_timeouts.append(dict(request.extensions["timeout"]))
        if "generativelanguage.googleapis.com" in url:
            raise httpx.ReadTimeout("TTFB stalled on upstream")
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=(
                "data: " + json.dumps({"choices": [{"delta": {"content": "Groq Fast"}}]}) + "\n\n"
                "data: [DONE]\n\n"
            ).encode(),
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    router = LLMRouter(
        _make_config(),
        client=client,
        clock=lambda: now[0],
        sleep_fn=fake_sleep,
    )

    chunks = [
        c
        async for c in router.stream(
            [ChatMessage(role="user", content="Hi")], profile=TaskProfile.FAST
        )
    ]
    assert "".join(c.delta for c in chunks) == "Groq Fast"
    assert len(calls) == 2  # Straight failover: 1 attempt on Gemini, 1 on Groq
    assert seen_timeouts[0]["read"] <= 6.0
    assert seen_timeouts[0]["connect"] <= 6.0
    assert all(s <= 0.3 for s in sleeps)

    # Second call at t=1030s skips cooled-down Gemini in _build_candidates immediately
    now[0] = 1030.0
    calls.clear()
    chunks2 = [
        c
        async for c in router.stream(
            [ChatMessage(role="user", content="Hi again")], profile=TaskProfile.FAST
        )
    ]
    assert "".join(c.delta for c in chunks2) == "Groq Fast"
    assert len(calls) == 1
    assert "api.groq.com" in calls[0]


async def test_5xx_and_connect_error_fail_fast_to_next_healthy_candidate() -> None:
    """5xx or ConnectError fails over straight to next candidate and marks 60s health cooldown."""
    calls: list[str] = []
    now = [2000.0]

    async def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        calls.append(url)
        if "generativelanguage.googleapis.com" in url:
            return httpx.Response(503, text="Upstream down")
        if "api.groq.com" in url and "openai/gpt-oss-120b" in request.content.decode():
            raise httpx.ConnectError("Groq primary unreachable")
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": "Healthy fallback"}}]},
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    router = LLMRouter(_make_config(), client=client, clock=lambda: now[0])
    res = await router.complete(
        [ChatMessage(role="user", content="Ping")], profile=TaskProfile.FAST
    )
    assert res.text == "Healthy fallback"
    # Gemini tried once (503), Groq fast tried once (ConnectError), Groq critic succeeded
    assert len(calls) == 3

    # Cooldown skips dead endpoints on next _build_candidates call
    candidates = router._build_candidates(TaskProfile.FAST)
    assert all(
        not (c.provider == "gemini" and c.model == "gemini-3.8-flash") for c in candidates
    )


def test_desktop_intent_does_not_block_ws_with_silence_before_llm(tmp_path: Path) -> None:
    """Desktop intent turns must emit an immediate progress chunk before LLM finishes."""
    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("# SOUL\nSushi", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("# USER\nOwner", encoding="utf-8")

    cfg = SushiConfig(
        app_secret="secret-123",
        gemini_api_key="test-key",
        data_dir=data_dir,
        config_dir=cfg_dir,
    )
    mem = MemoryStore(data_dir=data_dir, config_dir=cfg_dir, root_dir=tmp_path)
    gate = SafetyGate(mem)
    handlers = OSHandlers(
        workspace_dir=data_dir / "workspace",
        launch_app_fn=lambda app: f"Launched {app}.",
    )
    fp = FastPathRouter(safety_gate=gate, handlers=handlers)
    cua = CuaMcpBridge(config=cfg, safety_gate=gate, which_fn=lambda _n: None)

    llm_started = asyncio.Event()
    allow_llm_finish = asyncio.Event()

    class _SlowDesktopRouter:
        async def stream(self, _messages: Any, **_kwargs: Any):  # type: ignore[no-untyped-def]
            llm_started.set()
            await allow_llm_finish.wait()
            yield StreamChunk(
                delta=json.dumps({"tool": "none", "reason": "No action needed"}),
                provider="gemini",
                model="gemini-3.8-flash",
            )

        async def aclose(self) -> None:
            return None

    app = create_app(
        cfg,
        memory=mem,
        router=_SlowDesktopRouter(),  # type: ignore[arg-type]
        safety_gate=gate,
        fast_path=fp,
        cua_bridge=cua,
        os_handlers=handlers,
    )
    client = TestClient(app)
    try:
        assert client.post("/api/auth/login", json={"secret": "secret-123"}).status_code == 200
        with client.websocket_connect("/ws", headers={"Origin": "http://testserver"}) as ws:
            ws.send_json(
                {
                    "type": "user_message",
                    "session_id": "silence-check",
                    "text": "open notepad and write a poem",
                }
            )
            # Must receive immediate feedback chunk BEFORE LLM finishes!
            first_ev: dict[str, Any] = {}
            for _ in range(10):
                ev = ws.receive_json()
                if ev.get("type") not in {"turn_stage", "thinking_delta"}:
                    first_ev = ev
                    break
            assert first_ev["type"] == "assistant_chunk"
            assert first_ev["provider"] == "body"
            allow_llm_finish.set()
            events = [first_ev]
            for _ in range(15):
                ev = ws.receive_json()
                events.append(ev)
                if ev["type"] in {"assistant_done", "error"}:
                    break
            assert any(e["type"] == "assistant_done" for e in events)
    finally:
        mem.close()
