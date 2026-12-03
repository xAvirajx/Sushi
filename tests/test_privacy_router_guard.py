"""Red-first tests for PrivacyRouterGuard, Azure Foundry privacy tier, and CF fallback."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from sushi.core.config import SushiConfig
from sushi.core.memory import MemoryStore
from sushi.core.privacy_guard import PrivacyBlockedError, PrivacyRouterGuard
from sushi.core.router import ChatMessage, LLMRouter, TaskProfile
from sushi.server.app import create_app


def _make_memory(tmp_path: Path) -> MemoryStore:
    cfg_dir = tmp_path / "cfg"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("You are Sushi.", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("Name: Owner", encoding="utf-8")
    return MemoryStore(data_dir=tmp_path / "data", config_dir=cfg_dir)


def test_privacy_guard_detects_secrets_pii_luhn_and_private_tag() -> None:
    """Detects API keys, Luhn cards, bank/IFSC, PAN/Aadhaar, passwords, and [private]."""
    guard = PrivacyRouterGuard()

    clean = guard.scan_text("Explain Python asyncio TaskGroup error handling.")
    assert clean.sensitive is False
    assert clean.categories == ()
    assert guard.scan_text("").sensitive is False
    assert guard.scan_text(None).sensitive is False

    samples = [
        ("Use key AIzaSySecretGoogleKey1234567890", "api_key_google"),
        ("Groq token gsk_secretGroqToken123456789", "api_key_groq"),
        ("OpenAI sk-proj-AbCdEfGhIjKlMnOpQrStUvWxYz1234", "api_key_openai"),
        ("AWS AKIAIOSFODNN7EXAMPLE", "aws_access_key"),
        ("Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.payloadtoken123", "bearer_token"),
        ("Card 4532 0151 1283 0366", "credit_card"),
        ("PAN ABCDE1234F for tax filing", "indian_pan"),
        ("Aadhaar 2345 6789 0123", "indian_aadhaar"),
        ("IFSC HDFC0001234 Account No: 987654321012", "indian_ifsc"),
        ("password=mySuperSecretPassword99", "password"),
        ("[private] summarize my salary slip", "explicit_private_tag"),
    ]
    for text, expected_cat in samples:
        res = guard.scan_text(text)
        assert res.sensitive is True, f"Expected sensitive=True for {text!r}"
        assert expected_cat in res.categories, f"Missing {expected_cat} in {res.categories}"
        assert "AIzaSySecretGoogleKey1234567890" not in res.redacted_text
        assert "ABCDE1234F" not in res.redacted_text
        assert "2345 6789 0123" not in res.redacted_text

    # Non-Luhn 16-digit number should NOT trigger credit_card
    fake_card = guard.scan_text("Order ID 4532 0151 1283 0367 shipped.")
    assert "credit_card" not in fake_card.categories

    # High-entropy opaque secret & redact_messages() helper
    opaque = guard.scan_text("token is X9kP2mQ8zR4vL7nB3wJ6yT1cF5hD0sA")
    assert opaque.sensitive is True
    assert "high_entropy_secret" in opaque.categories

    msgs = [
        ChatMessage(role="system", content="System prompt"),
        ChatMessage(role="user", content="[private] My PAN is ABCDE1234F"),
    ]
    redacted_msgs = guard.redact_messages(msgs)
    assert len(redacted_msgs) == 2
    assert "ABCDE1234F" not in redacted_msgs[1].content
    assert guard.scan_messages(redacted_msgs).sensitive is False


async def test_router_never_sends_sensitive_payload_to_gemini_and_fails_closed() -> None:
    """Hard invariant: sensitive payloads NEVER touch Gemini and fail closed if unconfigured."""
    seen_urls: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        return httpx.Response(
            200, json={"candidates": [{"content": {"parts": [{"text": "leaked"}]}}]}
        )

    cfg = SushiConfig(
        gemini_api_key="test-gemini-free-key",
        groq_api_key="test-groq-free-key",
        openrouter_api_key="test-or-key",
        privacy_guard_enabled=True,
        privacy_allow_cf=False,
    )
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    router = LLMRouter(cfg, client=client)
    try:
        for prompt in (
            "[private] Draft my medical leave email",
            "My PAN is ABCDE1234F",
            "My Gemini key is AIzaSySecretKeyLeakCheck12345",
        ):
            with pytest.raises(PrivacyBlockedError) as exc_info:
                await router.complete([ChatMessage(role="user", content=prompt)])
            assert exc_info.value.categories
            assert exc_info.value.redacted_preview

            # Even with explicit gemini override, MUST still fail closed!
            with pytest.raises(PrivacyBlockedError):
                await router.complete(
                    [ChatMessage(role="user", content=prompt)],
                    provider_override="gemini",
                )
        assert seen_urls == []
    finally:
        await router.aclose()
        await client.aclose()


async def test_router_routes_sensitive_payload_to_azure_foundry_when_configured() -> None:
    """Opt-in Azure AI Foundry handles sensitive payloads cleanly for complete() and stream()."""
    seen_urls: list[str] = []
    seen_headers: list[dict[str, str]] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        seen_headers.append(dict(request.headers))
        payload = json.loads(request.content.decode("utf-8"))
        if payload.get("stream"):
            sse = (
                'data: {"choices":[{"delta":{"content":"Private "}}]}\n\n'
                'data: {"choices":[{"delta":{"content":"handled"}}]}\n\n'
                "data: [DONE]\n\n"
            )
            return httpx.Response(200, text=sse, headers={"content-type": "text/event-stream"})
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": "Azure Foundry private reply"}}]},
        )

    cfg = SushiConfig(
        gemini_api_key="test-gemini-key",
        azure_foundry_endpoint="https://my-foundry.services.ai.azure.com/models",
        azure_foundry_api_key="azure-foundry-secret-key",
        azure_foundry_model="gpt-4o-mini",
        privacy_guard_enabled=True,
    )
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    router = LLMRouter(cfg, client=client)
    try:
        res = await router.complete(
            [ChatMessage(role="user", content="[private] Check PAN ABCDE1234F")],
            profile=TaskProfile.FAST,
        )
        assert res.provider == "azure_foundry"
        assert res.text == "Azure Foundry private reply"
        assert all("services.ai.azure.com" in u for u in seen_urls)
        assert all("generativelanguage.googleapis.com" not in u for u in seen_urls)
        assert seen_headers[0]["api-key"] == "azure-foundry-secret-key"

        chunks = [
            c.delta
            async for c in router.stream(
                [ChatMessage(role="user", content="[private] Stream sensitive query")]
            )
        ]
        assert "".join(chunks) == "Private handled"
    finally:
        await router.aclose()
        await client.aclose()


async def test_router_routes_sensitive_to_cloudflare_only_when_opted_in() -> None:
    """Cloudflare Workers AI handles sensitive payloads ONLY when privacy_allow_cf=True."""
    seen_urls: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        return httpx.Response(
            200,
            json={"result": {"response": "CF privacy fallback reply"}},
        )

    cfg = SushiConfig(
        gemini_api_key="test-gemini-key",
        cloudflare_account_id="cf-acct-123",
        cloudflare_api_token="cf-tok-secret",
        privacy_guard_enabled=True,
        privacy_allow_cf=True,
    )
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    router = LLMRouter(cfg, client=client)
    try:
        res = await router.complete(
            [ChatMessage(role="user", content="[private] Analyze local tax note")]
        )
        assert res.provider == "cloudflare"
        assert res.text == "CF privacy fallback reply"
        assert all("api.cloudflare.com" in u for u in seen_urls)
    finally:
        await router.aclose()
        await client.aclose()


async def test_router_preserves_cf_fallback_and_cache_prefix_stability(tmp_path: Path) -> None:
    """Normal queries fall back to CF lowest priority; static prompt prefix stays byte-identical."""
    mem = _make_memory(tmp_path)
    p1 = mem.build_static_prefix()
    mem.add_message("s1", "user", "First turn")
    mem.add_message("s1", "assistant", "First reply")
    p2 = mem.build_static_prefix()
    assert p1 == p2
    mem.close()

    seen_urls: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        seen_urls.append(url)
        if "api.cloudflare.com" in url:
            return httpx.Response(200, json={"result": {"response": "CF lowest-priority reply"}})
        return httpx.Response(429, text="rate limited")

    cfg = SushiConfig(
        gemini_api_key="g-key",
        groq_api_key="q-key",
        cloudflare_account_id="cf-acct",
        cloudflare_api_token="cf-tok",
    )
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    router = LLMRouter(cfg, client=client)
    try:
        res = await router.complete([ChatMessage(role="user", content="Hello world")])
        assert res.provider == "cloudflare"
        assert "generativelanguage.googleapis.com" in seen_urls[0]
        assert "api.cloudflare.com" in seen_urls[-1]
    finally:
        await router.aclose()
        await client.aclose()


def test_server_ws_privacy_blocked_and_redacted_retry(tmp_path: Path) -> None:
    """WS emits privacy_blocked on sensitive input and allows safe redacted retry."""
    mem = _make_memory(tmp_path)
    seen_urls: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        if "streamGenerateContent" in str(request.url):
            sse = (
                'data: {"candidates":[{"content":{"parts":[{"text":"Safe redacted answer"}]}}]}\n\n'
            )
            return httpx.Response(200, text=sse, headers={"content-type": "text/event-stream"})
        return httpx.Response(
            200,
            json={"candidates": [{"content": {"parts": [{"text": "Safe redacted answer"}]}}]},
        )

    cfg = SushiConfig(
        data_dir=tmp_path / "data",
        config_dir=tmp_path / "cfg",
        app_secret="ws-privacy-secret-123",
        gemini_api_key="AIzaSyFakeRouterTestKey999999",
        privacy_guard_enabled=True,
        privacy_allow_cf=False,
    )
    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    router = LLMRouter(cfg, client=http_client)
    app = create_app(cfg, memory=mem, router=router)
    with TestClient(app) as client, client.websocket_connect("/ws") as ws:
        ws.send_json({"type": "auth", "secret": "ws-privacy-secret-123"})
        ws.send_json(
            {
                "type": "user_message",
                "session_id": "default",
                "text": "My PAN is ABCDE1234F, check tax slab",
                "profile": "fast",
            }
        )
        ev = ws.receive_json()
        assert ev["type"] == "privacy_blocked"
        assert "indian_pan" in ev["categories"]
        assert "ABCDE1234F" not in ev["redacted_preview"]
        assert "retry_redacted" in ev["actions"]
        assert seen_urls == []

        # User clicks Retry Redacted
        ws.send_json(
            {
                "type": "user_message",
                "session_id": "default",
                "text": ev["redacted_preview"],
                "profile": "fast",
            }
        )
        chunks: list[dict[str, object]] = []
        while True:
            msg = ws.receive_json()
            chunks.append(msg)
            if msg["type"] in {"assistant_done", "error", "privacy_blocked"}:
                break
        assert any(m["type"] == "assistant_done" for m in chunks)
        assert len(seen_urls) == 1
