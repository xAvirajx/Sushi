"""Stage 12 Objective 2 tests: ₹0 Free-Tier API Overflow Router."""

from __future__ import annotations

import json

import httpx
import pytest

from sushi.core.config import OverflowProviderConfig, SushiConfig, load_config
from sushi.core.router import ChatMessage, LLMRouter, RouterExhaustedError


@pytest.mark.asyncio
async def test_overflow_router_triggers_only_on_gemini_429() -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        calls.append(url)
        if "generativelanguage.googleapis.com" in url:
            return httpx.Response(429, json={"error": {"message": "Quota exceeded"}})
        if "free-overflow.example/v1/chat/completions" in url:
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {"message": {"role": "assistant", "content": "Overflow reply OK"}}
                    ]
                },
            )
        return httpx.Response(500, text="unexpected")

    cfg = SushiConfig(
        gemini_api_key="test-gemini-key",
        overflow_providers=(
            OverflowProviderConfig(
                name="no_card_free",
                base_url="https://free-overflow.example/v1",
                model="qwen/qwen3-free",
                api_key="",
            ),
        ),
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        router = LLMRouter(cfg, client=client)
        resp = await router.complete([ChatMessage(role="user", content="ping")])

    assert resp.text == "Overflow reply OK"
    assert resp.provider == "no_card_free"
    assert resp.model == "qwen/qwen3-free"
    assert any("generativelanguage.googleapis.com" in u for u in calls)
    assert any("free-overflow.example/v1/chat/completions" in u for u in calls)


@pytest.mark.asyncio
async def test_overflow_router_does_not_trigger_on_gemini_500() -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        calls.append(url)
        if "generativelanguage.googleapis.com" in url:
            return httpx.Response(500, json={"error": {"message": "Internal server error"}})
        return httpx.Response(
            200,
            json={"choices": [{"message": {"role": "assistant", "content": "Should not run"}}]},
        )

    cfg = SushiConfig(
        gemini_api_key="test-gemini-key",
        overflow_providers=(
            OverflowProviderConfig(
                name="no_card_free",
                base_url="https://free-overflow.example/v1",
                model="qwen/qwen3-free",
            ),
        ),
    )
    async def no_sleep(_: float) -> None:
        return None

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        router = LLMRouter(cfg, client=client, sleep_fn=no_sleep)
        with pytest.raises(RouterExhaustedError):
            await router.complete([ChatMessage(role="user", content="ping")])

    assert all("free-overflow.example" not in u for u in calls)


@pytest.mark.asyncio
async def test_overflow_router_streams_on_gemini_429() -> None:
    sse_payload = (
        'data: {"choices":[{"delta":{"content":"Hello "}}]}\n\n'
        'data: {"choices":[{"delta":{"content":"overflow"}}]}\n\n'
        "data: [DONE]\n\n"
    )

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "generativelanguage.googleapis.com" in url:
            return httpx.Response(429, json={"error": {"message": "Rate limited"}})
        return httpx.Response(
            200,
            text=sse_payload,
            headers={"content-type": "text/event-stream"},
        )

    cfg = SushiConfig(
        gemini_api_key="test-gemini-key",
        overflow_providers=(
            OverflowProviderConfig(
                name="stream_free",
                base_url="https://stream-free.example/v1",
                model="free-stream-model",
            ),
        ),
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        router = LLMRouter(cfg, client=client)
        chunks = [
            chunk
            async for chunk in router.stream([ChatMessage(role="user", content="stream please")])
        ]

    assert "".join(c.delta for c in chunks) == "Hello overflow"
    assert chunks[0].provider == "stream_free"


def test_overflow_providers_from_env_and_banlist_validation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(
        "SUSHI_OVERFLOW_PROVIDERS",
        json.dumps(
            [
                {
                    "name": "free_pool",
                    "base_url": "https://pool.example/v1",
                    "model": "qwen/qwen3-free",
                }
            ]
        ),
    )
    cfg = load_config(env_file=None)
    assert len(cfg.overflow_providers) == 1
    assert cfg.overflow_providers[0].name == "free_pool"
    cfg.validate()
