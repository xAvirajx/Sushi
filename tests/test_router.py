"""Tests for the verified late-2026 free LLM fallback router."""

from __future__ import annotations

import json

import httpx
import pytest

from sushi.core.config import BannedModelError, SushiConfig
from sushi.core.router import (
    ChatMessage,
    LLMRouter,
    MidStreamError,
    RouterExhaustedError,
    TaskProfile,
)


def _make_config(**overrides: object) -> SushiConfig:
    defaults: dict[str, object] = {
        "gemini_api_key": "test-gemini-key",
        "groq_api_key": "test-groq-key",
        "openrouter_api_key": "test-openrouter-key",
        "nvidia_nim_api_key": "test-nim-key",
    }
    defaults.update(overrides)
    return SushiConfig(**defaults)  # type: ignore[arg-type]


async def test_fast_profile_happy_path_uses_gemini_38_flash() -> None:
    """Fast profile calls gemini-3.8-flash first and returns structured response."""
    seen_urls: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {"content": {"parts": [{"text": "Hello from Gemini 3.8!"}]}}
                ]
            },
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    router = LLMRouter(_make_config(), client=client)
    res = await router.complete(
        [ChatMessage(role="user", content="Hi")],
        profile=TaskProfile.FAST,
    )
    assert res.text == "Hello from Gemini 3.8!"
    assert res.provider == "gemini"
    assert res.model == "gemini-3.8-flash"
    assert "gemini-3.8-flash:generateContent" in seen_urls[0]


async def test_429_triggers_immediate_failover_and_60s_cooldown() -> None:
    """HTTP 429 fails over immediately to Groq and puts Gemini in 60s cooldown."""
    calls: list[str] = []
    now = 1000.0

    def clock() -> float:
        return now

    async def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        calls.append(url)
        if "generativelanguage.googleapis.com" in url:
            return httpx.Response(429, json={"error": {"message": "Quota exceeded"}})
        if "api.groq.com" in url:
            return httpx.Response(
                200,
                json={"choices": [{"message": {"content": "Groq OSS-120B reply"}}]},
            )
        return httpx.Response(500, text="unexpected")

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    router = LLMRouter(_make_config(), client=client, clock=clock)

    res1 = await router.complete([ChatMessage(role="user", content="Ping")])
    assert res1.provider == "groq"
    assert res1.model == "openai/gpt-oss-120b"
    assert res1.text == "Groq OSS-120B reply"
    assert len(calls) == 2

    # Second call at t=1030s skips Gemini completely due to 60s cooldown
    now = 1030.0
    calls.clear()
    res2 = await router.complete([ChatMessage(role="user", content="Ping again")])
    assert res2.provider == "groq"
    assert len(calls) == 1
    assert "api.groq.com" in calls[0]

    # After 60s expires (t=1061s), Gemini is tried again
    now = 1061.0
    calls.clear()
    await router.complete([ChatMessage(role="user", content="After cooldown")])
    assert "generativelanguage.googleapis.com" in calls[0]


async def test_5xx_performs_one_jittered_retry_before_failover() -> None:
    """Transient 5xx performs exactly 1 retry before failing over to next provider."""
    gemini_attempts = 0
    sleeps: list[float] = []

    async def fake_sleep(delay: float) -> None:
        sleeps.append(delay)

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal gemini_attempts
        url = str(request.url)
        if "generativelanguage.googleapis.com" in url:
            gemini_attempts += 1
            return httpx.Response(503, text="Service Unavailable")
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": "Recovered via Groq"}}]},
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    router = LLMRouter(_make_config(), client=client, sleep_fn=fake_sleep)

    res = await router.complete([ChatMessage(role="user", content="Test retry")])
    assert gemini_attempts == 2
    assert len(sleeps) == 1
    assert 0.5 <= sleeps[0] <= 1.5
    assert res.provider == "groq"


async def test_critic_profile_excludes_gemini_family() -> None:
    """Critic profile routes strictly through non-Gemini providers for ACR independence."""
    seen_hosts: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        seen_hosts.append(request.url.host)
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": "VERDICT: PASS"}}]},
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    router = LLMRouter(_make_config(), client=client)
    res = await router.complete(
        [ChatMessage(role="user", content="Audit this evidence")],
        profile=TaskProfile.CRITIC,
    )
    assert res.provider == "groq"
    assert res.model == "qwen/qwen3.8-27b"
    assert "generativelanguage.googleapis.com" not in seen_hosts


async def test_exhausted_providers_raises_structured_error() -> None:
    """When all providers fail, RouterExhaustedError lists every provider failure."""

    async def fake_sleep(_delay: float) -> None:
        return None

    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, text="rate limited")

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    router = LLMRouter(_make_config(), client=client, sleep_fn=fake_sleep)

    with pytest.raises(RouterExhaustedError) as exc_info:
        await router.complete([ChatMessage(role="user", content="Fail all")])

    failures = exc_info.value.failures
    assert len(failures) >= 4
    providers = {f.provider for f in failures}
    assert {"gemini", "groq", "openrouter", "nvidia_nim"}.issubset(providers)


@pytest.mark.parametrize(
    ("model", "provider"),
    [
        ("gemini-2.0-flash", None),
        ("llama-3.3-70b-versatile", "groq"),
        ("gpt-4o", "github_models"),
        ("llama3.1-70b", "cerebras"),
        ("mistral-large-latest", "mistral"),
    ],
)
async def test_runtime_override_rejects_banned_models(
    model: str, provider: str | None
) -> None:
    """Runtime model/provider overrides hard-reject banned endpoints before HTTP."""

    async def handler(_request: httpx.Request) -> httpx.Response:
        raise AssertionError("HTTP should never be invoked for banned models")

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    router = LLMRouter(_make_config(), client=client)

    with pytest.raises(BannedModelError):
        await router.complete(
            [ChatMessage(role="user", content="Hello")],
            model_override=model,
            provider_override=provider,
        )


async def test_reasoning_profile_uses_gemini_25_pro_first() -> None:
    """Reasoning profile prioritizes gemini-2.5-pro and uses 45s timeout."""
    seen_timeouts: list[float] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        seen_timeouts.append(float(request.extensions["timeout"]["read"]))
        return httpx.Response(
            200,
            json={
                "candidates": [{"content": {"parts": [{"text": "Deep reasoning"}]}}]
            },
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    router = LLMRouter(_make_config(), client=client)
    res = await router.complete(
        [ChatMessage(role="user", content="Plan phase 2")],
        profile=TaskProfile.REASONING,
    )
    assert res.model == "gemini-2.5-pro"
    assert seen_timeouts[0] == 45.0


async def test_no_keys_configured_raises_structured_error() -> None:
    """Empty API keys raise RouterExhaustedError rather than silent empty string."""
    client = httpx.AsyncClient(transport=httpx.MockTransport(lambda _r: httpx.Response(200)))
    router = LLMRouter(SushiConfig(), client=client)
    with pytest.raises(RouterExhaustedError, match="No API keys"):
        await router.complete([ChatMessage(role="user", content="Hi")])


async def test_stream_failover_before_first_token_and_midstream_abort() -> None:
    """Streaming fails over before first token, but aborts cleanly if broken mid-stream."""
    sse_ok = (
        "data: " + json.dumps({"choices": [{"delta": {"content": "Hel"}}]}) + "\n\n"
        "data: " + json.dumps({"choices": [{"delta": {"content": "lo"}}]}) + "\n\n"
        "data: [DONE]\n\n"
    ).encode()

    async def pre_token_failover_handler(request: httpx.Request) -> httpx.Response:
        if "generativelanguage.googleapis.com" in str(request.url):
            return httpx.Response(429, text="quota")
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=sse_ok,
        )

    client1 = httpx.AsyncClient(transport=httpx.MockTransport(pre_token_failover_handler))
    router1 = LLMRouter(_make_config(), client=client1)
    chunks = [
        c
        async for c in router1.stream(
            [ChatMessage(role="user", content="Stream hi")]
        )
    ]
    assert "".join(c.delta for c in chunks) == "Hello"
    assert chunks[0].provider == "groq"

    class BrokenMidStream(httpx.AsyncByteStream):
        async def __aiter__(self):  # type: ignore[no-untyped-def]
            yield (
                "data: "
                + json.dumps(
                    {
                        "candidates": [
                            {"content": {"parts": [{"text": "Partial"}]}}
                        ]
                    }
                )
                + "\n\n"
            ).encode()
            raise httpx.ReadTimeout("stream dropped mid-response")

        async def aclose(self) -> None:
            return None

    async def midstream_fail_handler(request: httpx.Request) -> httpx.Response:
        if "generativelanguage.googleapis.com" in str(request.url):
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                stream=BrokenMidStream(),
            )
        raise AssertionError("Must NOT splice in secondary provider after first token")

    client2 = httpx.AsyncClient(transport=httpx.MockTransport(midstream_fail_handler))
    router2 = LLMRouter(_make_config(), client=client2)
    received: list[str] = []
    with pytest.raises(MidStreamError):
        async for chunk in router2.stream([ChatMessage(role="user", content="Break")]):
            received.append(chunk.delta)
    assert received == ["Partial"]
