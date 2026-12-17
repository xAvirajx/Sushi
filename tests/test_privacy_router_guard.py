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
        while True:
            ev = ws.receive_json()
            if ev.get("type") not in {"turn_stage", "thinking_delta"}:
                break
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


# ---------------------------------------------------------------------------
# Gate 5B Regressions: P7-H2 (Evasion + Critic Block) & P7-L1 (Dynamic Preview)
# ---------------------------------------------------------------------------


def test_privacy_guard_catches_case_encoding_zerowidth_dsn_jwt_and_split_evasion() -> None:
    """P7-H2: Detect lowercase PAN/IFSC, zero-width/split/URL/Base64 secrets, DSNs, JWTs."""
    import base64

    guard = PrivacyRouterGuard()
    b64_key = base64.b64encode(b"AIzaSyEncodedGoogleKey123456").decode("ascii")
    b64_pan = base64.b64encode(b"PAN ABCDE1234F").decode("ascii")

    evasions = [
        ("lowercase pan abcde1234f", "indian_pan", "abcde1234f"),
        ("ifsc code hdfc0001234", "indian_ifsc", "hdfc0001234"),
        ("zero width AB\u200bCDE1234F", "indian_pan", "CDE1234F"),
        ("split pan A B C D E 1 2 3 4 F", "indian_pan", "1 2 3 4"),
        ("split key AIza SySplitSecretGoogle12345", "api_key_google", "SySplitSecretGoogle12345"),
        ("url %41%49%7a%61SySecretGoogleKey123456", "api_key_google", "%41%49%7a%61"),
        (f"blob {b64_key}", "api_key_google", b64_key),
        (f"note {b64_pan}", "indian_pan", b64_pan),
        ("postgres://alice:SuperPass99@db.internal:5432/prod", "dsn_credential", "SuperPass99"),
        (
            "token eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ1c2VyMSJ9.SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV",
            "jwt_token",
            "eyJhbGciOiJIUzI1NiJ9",
        ),
        ("config MY_API_KEY=prodSecretValue9876", "env_secret", "prodSecretValue9876"),
    ]
    for sample, expected_cat, leaked_sub in evasions:
        res = guard.scan_text(sample)
        assert res.sensitive is True, f"Missed evasion sample: {sample!r}"
        assert expected_cat in res.categories, (
            f"Missing {expected_cat} in {res.categories} for {sample!r}"
        )
        assert leaked_sub not in res.redacted_text, (
            f"Leaked {leaked_sub!r} in {res.redacted_text!r}"
        )


def test_privacy_guard_preview_strips_dynamic_context_envelope() -> None:
    """P7-L1: Retry Redacted preview includes user text only, not <dynamic_context> wrapper."""
    guard = PrivacyRouterGuard()
    msg = ChatMessage(
        role="user",
        content=(
            "<dynamic_context>\n[Recall 1] Internal memo note\n</dynamic_context>\n\n"
            "My PAN is ABCDE1234F, check tax"
        ),
    )
    res = guard.scan_messages([msg])
    assert res.sensitive is True
    assert "<dynamic_context>" not in res.redacted_text
    assert "Internal memo note" not in res.redacted_text
    assert "ABCDE1234F" not in res.redacted_text
    assert "check tax" in res.redacted_text


async def test_verification_pipeline_handles_critic_privacy_block_without_crashing(
    tmp_path: Path,
) -> None:
    """P7-H2: Azure run with verify=True degrades instead of raising PrivacyBlockedError."""
    from sushi.body.safety import SafetyTier
    from sushi.verification.critic import CrossModelCritic
    from sushi.verification.evidence import capture_evidence
    from sushi.verification.models import (
        EvidenceBundle,
        VerificationSpec,
        VerificationStatus,
    )
    from sushi.verification.pipeline import VerificationPipeline

    mem = _make_memory(tmp_path)

    async def handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={})

    cfg = SushiConfig(
        data_dir=tmp_path / "data",
        config_dir=tmp_path / "cfg",
        gemini_api_key="AIzaSyFreeTierKey123456",
        groq_api_key="gsk_FreeTierKey123456",
        azure_foundry_endpoint="https://my-foundry.services.ai.azure.com/models",
        azure_foundry_api_key="az-secret",
        privacy_guard_enabled=True,
        privacy_allow_cf=False,
    )
    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    router = LLMRouter(cfg, client=http_client)
    try:
        pipeline = VerificationPipeline(
            config=cfg,
            memory=mem,
            router=router,
            critic=CrossModelCritic(router),
        )
        spec = VerificationSpec(
            task_id="priv-crit-1",
            session_id="default",
            goal="Process PAN ABCDE1234F tax draft",
            safety_tier=SafetyTier.GREEN,
            generator_provider="azure_foundry",
            generator_model="gpt-4o-mini",
            max_attempts=1,
        )

        async def _action(_attempt: int, _fb: object) -> EvidenceBundle:
            return capture_evidence(attempt=1, exit_code=0, stdout="Processed safely")

        result = await pipeline.run(spec, _action)
        assert result.ok is False
        assert result.status == VerificationStatus.CRITIC_UNAVAILABLE
    finally:
        await router.aclose()
        await http_client.aclose()
        mem.close()


def test_privacy_guard_ignores_luhn_digit_runs_in_hex_hashes_uuids_and_nonces() -> None:
    """Hex nonces, SHA-256 digests, and UUIDs must not false-positive as credit_card PANs."""
    guard = PrivacyRouterGuard()

    false_positive_samples = [
        # 16-char hex nonce with hex letter prefix + 15 Luhn-valid digits
        (
            '<untrusted_evidence nonce="f378282246310005">\n'
            '{"stdout_excerpt": "ok"}\n</untrusted_evidence>'
        ),
        # 16-char hex nonce that happens to be 16 all-decimal Luhn-valid digits
        '<task_context nonce="4532015112830366">\n{"goal": "Edit code"}\n</task_context>',
        (
            '<untrusted_evidence nonce="4532015112830366">\n'
            '{"stdout_excerpt": "ok"}\n</untrusted_evidence>'
        ),
        # 64-char SHA-256 hex digest containing a 16-digit Luhn-valid run
        (
            '{"file_hashes": {"out.txt": '
            '"a4532015112830366bcdef0123456789abcdef0123456789abcdef0123456789"}}'
        ),
        # UUID whose 4-12 tail groups form a Luhn-valid 16-digit hyphenated run
        "session_id=550e8400-e29b-41d4-4532-015112830366",
    ]
    for text in false_positive_samples:
        res = guard.scan_text(text)
        assert "credit_card" not in res.categories, f"False positive credit_card on {text!r}"
        assert res.sensitive is False, (
            f"Expected sensitive=False for {text!r}, got {res.categories}"
        )

    # Real 13-19 digit PANs (plain, spaced, hyphenated, and inside evidence body) remain blocked
    real_pans = [
        ("4000000000006", "4000000000006"),
        ("Amex 378282246310005", "378282246310005"),
        ("Card 4532 0151 1283 0366", "4532 0151 1283 0366"),
        ("Card 4532-0151-1283-0366", "4532-0151-1283-0366"),
        ("PAN 4000000000000000006", "4000000000000000006"),
        (
            '<untrusted_evidence nonce="4532015112830366">\n'
            '{"stdout_excerpt": "leaked 4532-0151-1283-0366"}\n'
            "</untrusted_evidence>",
            "4532-0151-1283-0366",
        ),
    ]
    for text, secret in real_pans:
        res = guard.scan_text(text)
        assert res.sensitive is True, f"Missed real PAN in {text!r}"
        assert "credit_card" in res.categories, f"Missing credit_card for {text!r}"
        assert secret not in res.redacted_text, f"Leaked PAN {secret!r} in {res.redacted_text!r}"


def test_privacy_guard_ignores_unix_ms_timestamps_in_dynamic_context_and_metadata() -> None:
    """DEF-06: 13-digit Unix ms timestamps in <dynamic_context> must not flag Luhn PAN."""
    guard = PrivacyRouterGuard()

    # 1776297700001 is Luhn-valid as raw digits and appears in epoch-ms IDs & JSON.
    safe_samples = [
        "Event recorded at 1776297700001 ms",
        "<dynamic_context>\n- [audit-fresh-1776297700001/user] status\n</dynamic_context>",
        (
            '<dynamic_context>\n- [s/a] {"ts": 1776297700001, '
            '"timestamp": 1776297700001}\n</dynamic_context>'
        ),
        "valid_at=1776297700001 created_at=1776297700001 hwnd=4532015112830366",
        '{"session_id": "4532015112830366", "time_ms": 1776297700001}',
    ]
    for sample in safe_samples:
        res = guard.scan_text(sample)
        assert "credit_card" not in res.categories, f"Timestamp false-positive on {sample!r}"
        assert res.sensitive is False, f"Unexpected sensitive flag on {sample!r}: {res.categories}"

    formatted_card = guard.scan_text("Please charge Card 4532-0151-1283-0366")
    assert formatted_card.sensitive is True
    assert "credit_card" in formatted_card.categories


@pytest.mark.asyncio
async def test_router_does_not_force_unconfigured_azure_foundry_on_privacy_fallback() -> None:
    """DEF-06: Unconfigured/placeholder Azure Foundry must never be selected or dispatched to."""
    seen_hosts: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        seen_hosts.append(request.url.host or "")
        if "api.cloudflare.com" in str(request.url):
            return httpx.Response(200, json={"result": {"response": "cf-private-ok"}})
        raise AssertionError(f"Unexpected dispatch to {request.url}")

    # 1. Placeholder Azure + no CF -> fail closed with actionable error and zero HTTP calls
    cfg_placeholder = SushiConfig(
        gemini_api_key="AIzaDummyKey00000000000000000000000",
        azure_foundry_endpoint="https://your-foundry.services.ai.azure.com/models",
        azure_foundry_api_key="your_azure_foundry_key",
        privacy_allow_cf=False,
    )
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    router = LLMRouter(cfg_placeholder, client=client)
    try:
        with pytest.raises(PrivacyBlockedError) as exc_info:
            await router.complete(
                [ChatMessage(role="user", content="Card 4532-0151-1283-0366")],
                provider_override="azure_foundry",
            )
        assert "azure" in str(exc_info.value).lower() or "configured" in str(exc_info.value).lower()
        assert seen_hosts == []

        with pytest.raises(PrivacyBlockedError) as exc_default:
            await router.complete(
                [ChatMessage(role="user", content="Card 4532-0151-1283-0366")],
            )
        msg_def = str(exc_default.value).lower()
        assert "azure" in msg_def or "configured" in msg_def
        assert seen_hosts == []
    finally:
        await router.aclose()

    # 2. Unconfigured Azure + configured CF -> routes cleanly to Cloudflare without hitting Azure
    cfg_cf = SushiConfig(
        gemini_api_key="AIzaDummyKey00000000000000000000000",
        azure_foundry_endpoint="",
        azure_foundry_api_key="",
        privacy_allow_cf=True,
        cloudflare_account_id="cf-acct",
        cloudflare_api_token="cf-token",
    )
    router_cf = LLMRouter(cfg_cf, client=client)
    try:
        res = await router_cf.complete(
            [ChatMessage(role="user", content="Card 4532-0151-1283-0366")]
        )
        assert res.provider == "cloudflare"
        assert res.text == "cf-private-ok"
        assert seen_hosts == ["api.cloudflare.com"]
    finally:
        await router_cf.aclose()
        await client.aclose()



