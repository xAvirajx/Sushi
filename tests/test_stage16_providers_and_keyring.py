"""Stage 16 Slice 1 tests: Credential Manager keyring store, role config & 4 provider adapters."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from sushi.brain.providers import (
    AnthropicProvider,
    DemoProvider,
    GeminiProvider,
    ModelProvider,
    OpenAICompatProvider,
    ProviderAuthError,
    ProviderImage,
    ProviderMessage,
    ProviderRateLimitError,
    build_provider_for_role,
)
from sushi.config.keyring_store import CredentialKeyringStore
from sushi.core.config import BannedModelError, ConfigError, load_config
from sushi.core.redaction import redact_secrets


class _InMemoryKeyringBackend:
    """In-memory KeyringBackendProtocol double (never touches OS credential store)."""

    def __init__(self) -> None:
        self.items: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, account: str) -> str | None:
        return self.items.get((service, account))

    def set_password(self, service: str, account: str, secret: str) -> None:
        self.items[(service, account)] = secret

    def delete_password(self, service: str, account: str) -> None:
        self.items.pop((service, account), None)


def test_keyring_store_crud_and_secret_protection() -> None:
    """CredentialKeyringStore stores/reads/deletes keys without leaking secrets in repr/errors."""
    backend = _InMemoryKeyringBackend()
    store = CredentialKeyringStore(backend=backend)

    assert store.get_api_key("anthropic") is None
    assert store.has_api_key("anthropic") is False

    secret = "sk-ant-api03-very-secret-test-key-123456"
    store.set_api_key("anthropic", secret)
    assert store.has_api_key("anthropic") is True
    assert store.get_api_key("anthropic") == secret
    assert secret not in repr(store)

    # Env value overrides keyring when present, otherwise resolves from keyring
    resolved_env = store.resolve_api_key("anthropic", env_value="  env-override-key  ")
    assert resolved_env == "env-override-key"
    assert store.resolve_api_key("anthropic", env_value="") == secret

    store.delete_api_key("anthropic")
    assert store.get_api_key("anthropic") is None

    with pytest.raises(ValueError, match="empty"):
        store.set_api_key("anthropic", "   ")
    with pytest.raises(ValueError, match="provider"):
        store.set_api_key("bad/provider name", "secret-val")


def test_role_config_defaults_and_overrides(tmp_path: Path) -> None:
    """Per-role brain config defaults to zero-cost agy/local and enforces banlist."""
    cfg = load_config(env_file=tmp_path / "missing.env", environ={})
    assert cfg.voice_provider == "gemini"
    assert cfg.voice_model == "gemini-3.8-live"
    assert cfg.planner_provider == "agy"
    assert cfg.planner_model == "gemini-4-hydrogen"
    assert cfg.decision_provider == "local"
    assert cfg.decision_model == "heuristic"
    assert cfg.agy_accounts == ("acct1", "acct2", "acct3")

    custom = load_config(
        env_file=tmp_path / "missing.env",
        environ={
            "SUSHI_VOICE_PROVIDER": "gemini",
            "SUSHI_VOICE_MODEL": "gemini-4-live",
            "SUSHI_PLANNER_PROVIDER": "anthropic",
            "SUSHI_PLANNER_MODEL": "claude-sonnet-4-5",
            "SUSHI_DECISION_PROVIDER": "openai_compat",
            "SUSHI_DECISION_MODEL": "qwen2.5-7b-instruct",
            "SUSHI_OPENAI_COMPAT_BASE_URL": "http://127.0.0.1:11434/v1",
            "SUSHI_AGY_ACCOUNTS": "alpha,beta,gamma",
        },
    )
    assert custom.voice_model == "gemini-4-live"
    assert custom.planner_provider == "anthropic"
    assert custom.planner_model == "claude-sonnet-4-5"
    assert custom.decision_provider == "openai_compat"
    assert custom.agy_accounts == ("alpha", "beta", "gamma")

    with pytest.raises(BannedModelError):
        load_config(
            env_file=tmp_path / "missing.env",
            environ={"SUSHI_PLANNER_MODEL": "gemini-2.0-flash"},
        )
    with pytest.raises(ConfigError):
        load_config(
            env_file=tmp_path / "missing.env",
            environ={"SUSHI_OPENAI_COMPAT_BASE_URL": "ftp://invalid.local/v1"},
        )


@pytest.mark.asyncio
async def test_gemini_provider_3_account_agy_failover_and_vision_stream() -> None:
    """GeminiProvider rotates across 3 agy accounts on 429 and emits vision stream + telemetry."""
    seen_keys: list[str] = []
    seen_bodies: list[dict[str, Any]] = []

    sse_body = (
        'data: {"candidates":[{"content":{"parts":[{"text":"click_id 1\\n"}]}}]}\n\n'
        'data: {"candidates":[{"content":{"parts":[{"text":"done \\"ok\\"\\n"}]}}],'
        '"usageMetadata":{"promptTokenCount":120,"candidatesTokenCount":14,"totalTokenCount":134}}\n\n'
    )

    def handler(request: httpx.Request) -> httpx.Response:
        api_key = request.headers.get("x-goog-api-key", "")
        seen_keys.append(api_key)
        seen_bodies.append(json.loads(request.content.decode("utf-8")))
        if api_key == "AIzaKeyAccountOne11111111":
            return httpx.Response(429, json={"error": {"message": "Quota exceeded"}})
        if ":streamGenerateContent" in str(request.url):
            return httpx.Response(
                200,
                content=sse_body.encode("utf-8"),
                headers={"content-type": "text/event-stream"},
            )
        json_body = {
            "candidates": [
                {"content": {"parts": [{"text": '{"ok": true, "confidence": 0.95}'}]}}
            ],
            "usageMetadata": {
                "promptTokenCount": 50,
                "candidatesTokenCount": 10,
                "totalTokenCount": 60,
            },
        }
        return httpx.Response(200, json=json_body)

    now = [100.0]
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = GeminiProvider(
            model="gemini-4-hydrogen",
            api_keys=(
                "AIzaKeyAccountOne11111111",
                "AIzaKeyAccountTwo22222222",
                "AIzaKeyAccountThree333333",
            ),
            account_names=("acct1", "acct2", "acct3"),
            http_client=client,
            clock=lambda: now[0],
        )
        assert isinstance(provider, ModelProvider)
        assert provider.supports_vision is True

        msg = ProviderMessage(
            role="user",
            content="Click the Save button",
            images=(ProviderImage(mime_type="image/png", data_b64="aGVsbG8="),),
        )
        chunks = [c async for c in provider.stream([msg], system_prompt="Planner")]
        full_text = "".join(c.delta for c in chunks)
        assert full_text == 'click_id 1\ndone "ok"\n'
        assert chunks[-1].done is True
        assert chunks[-1].telemetry is not None
        assert chunks[-1].telemetry.account == "acct2"
        assert chunks[-1].telemetry.total_tokens == 134

        # Subsequent call skips acct1 during 60s cooldown and uses acct2 directly
        json_res = await provider.complete_json(
            [ProviderMessage(role="user", content="Check")],
            json_schema={"type": "object", "properties": {"ok": {"type": "boolean"}}},
        )
        assert json_res.data == {"ok": True, "confidence": 0.95}
        assert json_res.telemetry.account == "acct2"
        assert seen_keys == [
            "AIzaKeyAccountOne11111111",
            "AIzaKeyAccountTwo22222222",
            "AIzaKeyAccountTwo22222222",
        ]
        # Verify multimodal inlineData part was sent on the vision call
        first_parts = seen_bodies[0]["contents"][0]["parts"]
        assert any("inlineData" in p for p in first_parts)

        # If all 3 slots hit 429, raises ProviderRateLimitError without leaking raw API keys
        def all_429(_req: httpx.Request) -> httpx.Response:
            return httpx.Response(429, json={"error": {"message": "exhausted"}})

        async with httpx.AsyncClient(transport=httpx.MockTransport(all_429)) as c429:
            p429 = GeminiProvider(
                model="gemini-4-hydrogen",
                api_keys=("AIzaKeyAccountOne11111111", "AIzaKeyAccountTwo22222222"),
                http_client=c429,
            )
            with pytest.raises(ProviderRateLimitError) as exc_info:
                _ = [c async for c in p429.stream([ProviderMessage(role="user", content="hi")])]
            assert "AIzaKeyAccount" not in str(exc_info.value)


@pytest.mark.asyncio
async def test_anthropic_provider_streaming_vision_and_structured_json() -> None:
    """AnthropicProvider streams text deltas, vision images, and structured JSON tools."""
    captured_payloads: list[dict[str, Any]] = []
    captured_headers: list[dict[str, str]] = []

    sse_events = (
        'event: message_start\n'
        'data: {"type":"message_start","message":{"usage":{"input_tokens":80}}}\n\n'
        'event: content_block_delta\n'
        'data: {"type":"content_block_delta",'
        '"delta":{"type":"text_delta","text":"click_id 2\\n"}}\n\n'
        'event: content_block_delta\n'
        'data: {"type":"content_block_delta",'
        '"delta":{"type":"text_delta","text":"done \\"saved\\"\\n"}}\n\n'
        'event: message_delta\n'
        'data: {"type":"message_delta","usage":{"output_tokens":12}}\n\n'
        'event: message_stop\n'
        'data: {"type":"message_stop"}\n\n'
    )

    def handler(request: httpx.Request) -> httpx.Response:
        captured_headers.append(dict(request.headers))
        body = json.loads(request.content.decode("utf-8"))
        captured_payloads.append(body)
        if body.get("stream"):
            return httpx.Response(
                200,
                content=sse_events.encode("utf-8"),
                headers={"content-type": "text/event-stream"},
            )
        return httpx.Response(
            200,
            json={
                "content": [
                    {
                        "type": "tool_use",
                        "id": "toolu_1",
                        "name": "emit_structured_json",
                        "input": {"addressed": True, "confidence": 0.91},
                    }
                ],
                "usage": {"input_tokens": 30, "output_tokens": 9},
            },
        )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler)
    ) as client:
        provider = AnthropicProvider(
            model="claude-sonnet-4-5",
            api_key="sk-ant-api03-test-key-secret-value-1234",
            http_client=client,
        )
        assert isinstance(provider, ModelProvider)
        assert provider.supports_vision is True

        chunks = [
            c
            async for c in provider.stream(
                [
                    ProviderMessage(
                        role="user",
                        content="Inspect screen",
                        images=(ProviderImage(mime_type="image/jpeg", data_b64="abc123"),),
                    )
                ],
                system_prompt="You are planner",
            )
        ]
        assert "".join(c.delta for c in chunks) == 'click_id 2\ndone "saved"\n'
        assert chunks[-1].done is True
        assert chunks[-1].telemetry is not None
        assert chunks[-1].telemetry.input_tokens == 80
        assert chunks[-1].telemetry.output_tokens == 12
        assert captured_headers[0]["x-api-key"] == "sk-ant-api03-test-key-secret-value-1234"
        user_blocks = captured_payloads[0]["messages"][0]["content"]
        assert any(b.get("type") == "image" for b in user_blocks)

        res = await provider.complete_json(
            [ProviderMessage(role="user", content="Is this addressed to Sushi?")],
            json_schema={"type": "object", "properties": {"addressed": {"type": "boolean"}}},
        )
        assert res.data == {"addressed": True, "confidence": 0.91}
        assert res.telemetry.total_tokens == 39


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("flavor", "expected_url", "api_key"),
    [
        (
            "openai",
            "https://api.openai.com/v1/chat/completions",
            "sk-openai-secret-test-key-1234567890",
        ),
        (
            "openrouter",
            "https://openrouter.ai/api/v1/chat/completions",
            "sk-or-v1-testkey1234567890abcdef",
        ),
        ("ollama", "http://127.0.0.1:11434/v1/chat/completions", ""),
        ("lmstudio", "http://127.0.0.1:1234/v1/chat/completions", ""),
    ],
)
async def test_openai_compat_provider_flavors_stream_and_json(
    flavor: str,
    expected_url: str,
    api_key: str,
) -> None:
    """OpenAICompatProvider supports OpenAI, OpenRouter, Ollama, and LM Studio endpoints."""
    urls: list[str] = []
    sse = (
        'data: {"choices":[{"delta":{"content":"scroll down 3\\n"}}]}\n\n'
        'data: {"choices":[],"usage":{"prompt_tokens":44,'
        '"completion_tokens":6,"total_tokens":50}}\n\n'
        "data: [DONE]\n\n"
    )

    def handler(request: httpx.Request) -> httpx.Response:
        urls.append(str(request.url))
        body = json.loads(request.content.decode("utf-8"))
        if body.get("stream"):
            return httpx.Response(200, content=sse.encode("utf-8"))
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": '{"risky": false, "reason": "ok"}'}}],
                "usage": {"prompt_tokens": 20, "completion_tokens": 8, "total_tokens": 28},
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = OpenAICompatProvider(
            flavor=flavor,
            model="qwen2.5-7b-instruct",
            api_key=api_key,
            http_client=client,
        )
        chunks = [
            c async for c in provider.stream([ProviderMessage(role="user", content="scroll")])
        ]
        assert "".join(c.delta for c in chunks) == "scroll down 3\n"
        assert chunks[-1].done is True
        assert chunks[-1].telemetry is not None
        assert chunks[-1].telemetry.total_tokens == 50

        res = await provider.complete_json(
            [ProviderMessage(role="user", content="check risk")],
            json_schema={"type": "object", "properties": {"risky": {"type": "boolean"}}},
        )
        assert res.data == {"risky": False, "reason": "ok"}
        assert urls == [expected_url, expected_url]


@pytest.mark.asyncio
async def test_demo_provider_and_role_factory_with_keyring(tmp_path: Path) -> None:
    """DemoProvider runs deterministically offline and role factory pulls keys from keyring."""
    demo = DemoProvider(
        scripts=['click_id 1\ndone "Clicked File"\n'],
        json_responses=[{"ok": True, "step": 1}],
        chunk_size=5,
    )
    assert isinstance(demo, ModelProvider)
    chunks = [c async for c in demo.stream([ProviderMessage(role="user", content="open file")])]
    assert len(chunks) >= 3
    assert "".join(c.delta for c in chunks) == 'click_id 1\ndone "Clicked File"\n'
    assert chunks[-1].done is True
    assert chunks[-1].telemetry is not None
    assert chunks[-1].telemetry.provider == "demo"

    res = await demo.complete_json(
        [ProviderMessage(role="user", content="verify")],
        json_schema={"type": "object"},
    )
    assert res.data == {"ok": True, "step": 1}

    backend = _InMemoryKeyringBackend()
    store = CredentialKeyringStore(backend=backend)
    store.set_api_key("anthropic", "sk-ant-api03-from-keyring-secret-12345")

    cfg = load_config(
        env_file=tmp_path / "missing.env",
        environ={
            "SUSHI_PLANNER_PROVIDER": "anthropic",
            "SUSHI_PLANNER_MODEL": "claude-sonnet-4-5",
            "SUSHI_DECISION_PROVIDER": "local",
        },
    )
    planner = build_provider_for_role(cfg, "planner", keyring_store=store)
    assert isinstance(planner, AnthropicProvider)
    assert build_provider_for_role(cfg, "decision", keyring_store=store) is None

    # OpenAI without key raises ProviderAuthError fail-closed (never silently uses empty key)
    cfg_no_key = load_config(
        env_file=tmp_path / "missing.env",
        environ={
            "SUSHI_PLANNER_PROVIDER": "openai",
            "SUSHI_PLANNER_MODEL": "gpt-4.1",
        },
    )
    with pytest.raises(ProviderAuthError):
        build_provider_for_role(cfg_no_key, "planner", keyring_store=store)

    # Secret redaction covers newly registered role keys
    cfg_with_secrets = load_config(
        env_file=tmp_path / "missing.env",
        environ={
            "ANTHROPIC_API_KEY": "anthropic-custom-literal-secret-99",
            "OPENAI_API_KEY": "openai-custom-literal-secret-88",
        },
    )
    redacted = redact_secrets(
        "leak anthropic-custom-literal-secret-99 and openai-custom-literal-secret-88",
        config=cfg_with_secrets,
    )
    assert "anthropic-custom-literal-secret-99" not in redacted
    assert "openai-custom-literal-secret-88" not in redacted


@pytest.mark.asyncio
async def test_gemini_provider_agy_cli_3_account_rotation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When API keys are unset and use_agy_cli=True, GeminiProvider rotates AGY_ACCOUNT."""
    import subprocess

    seen_accounts: list[str] = []

    monkeypatch.setattr(
        "sushi.bridge.antigravity.resolve_agy_executable",
        lambda _bin: "agy.exe",
    )

    def _fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        acct = kwargs["env"].get("AGY_ACCOUNT", "")
        seen_accounts.append(acct)
        if acct == "acct1":
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="429 quota exceeded")
        return subprocess.CompletedProcess(cmd, 0, stdout='done "from agy acct2"\n', stderr="")

    monkeypatch.setattr(subprocess, "run", _fake_run)

    provider = GeminiProvider(
        model="gemini-4-hydrogen",
        account_names=("acct1", "acct2", "acct3"),
        use_agy_cli=True,
    )
    chunks = [c async for c in provider.stream([ProviderMessage(role="user", content="hello")])]
    assert "".join(c.delta for c in chunks) == 'done "from agy acct2"\n'
    assert chunks[-1].telemetry is not None
    assert chunks[-1].telemetry.account == "acct2"
    assert seen_accounts == ["acct1", "acct2"]

    # Also verify integration with AgyFailoverProtocol (scripts/agy_accounts.py contract)
    class _FakeAgyFailover:
        def __init__(self) -> None:
            self.active = "work1"
            self.exhausted: dict[str, float] = {"work1": 60.0}
            self.used: list[str] = []
            self.cleared: list[str] = []

        def get_ordered_accounts(self) -> list[str]:
            return ["work1", "work2", "work3"]

        def is_account_in_quota_cooldown(self, name: str) -> bool:
            return name in self.exhausted

        def use_account(self, name: str) -> str:
            self.used.append(name)
            self.active = name
            return name

        def mark_account_quota_exhausted(
            self, name: str, retry_after_s: float, reason: str = ""
        ) -> float:
            del reason
            self.exhausted[name] = retry_after_s
            return 999.0

        def clear_account_quota_exhausted(self, name: str) -> None:
            self.exhausted.pop(name, None)
            self.cleared.append(name)

    failover = _FakeAgyFailover()
    seen_accounts.clear()
    provider_rot = GeminiProvider(
        model="gemini-4-hydrogen",
        use_agy_cli=True,
        agy_failover=failover,
    )
    chunks2 = [
        c async for c in provider_rot.stream([ProviderMessage(role="user", content="hello")])
    ]
    assert "".join(c.delta for c in chunks2) == 'done "from agy acct2"\n'
    # work1 was in cooldown so it skipped directly to work2!
    assert failover.used == ["work2"]
    assert failover.cleared == ["work2"]


@pytest.mark.asyncio
async def test_build_provider_for_role_isolates_agy_from_gemini_api_key(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """DEF-04: Explicit planner_provider='agy' must never be hijacked by GEMINI_API_KEY."""
    import subprocess

    http_calls: list[str] = []
    cli_accounts: list[str] = []

    def _forbidden_http(request: httpx.Request) -> httpx.Response:
        http_calls.append(str(request.url))
        raise AssertionError(f"agy planner illegally hit REST HTTP endpoint: {request.url}")

    monkeypatch.setattr(
        "sushi.bridge.antigravity.resolve_agy_executable",
        lambda _bin: "agy.exe",
    )

    def _fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        cli_accounts.append(kwargs["env"].get("AGY_ACCOUNT", ""))
        return subprocess.CompletedProcess(cmd, 0, stdout='done "agy-oauth-ok"\n', stderr="")

    monkeypatch.setattr(subprocess, "run", _fake_run)

    # Also prove default failover loads even when GEMINI_API_KEY is present
    class _FakeFailover:
        def get_ordered_accounts(self) -> list[str]:
            return ["oauth1", "acct1"]

        def is_account_in_quota_cooldown(self, _name: str) -> bool:
            return False

        def use_account(self, _name: str) -> str:
            return _name

        def mark_account_quota_exhausted(self, _name: str, **_kwargs: Any) -> None:
            return None

        def clear_account_quota_exhausted(self, _name: str) -> None:
            return None

    monkeypatch.setattr(
        "sushi.brain.providers.gemini._load_default_agy_failover",
        lambda: _FakeFailover(),
    )

    store = CredentialKeyringStore(backend=_InMemoryKeyringBackend())
    store.set_api_key("gemini", "AIzaKeyringGeminiSecret123456")

    cfg = load_config(
        env_file=tmp_path / "missing.env",
        environ={
            "GEMINI_API_KEY": "AIzaDotEnvLiveVoiceKey123456",
            "SUSHI_PLANNER_PROVIDER": "agy",
            "SUSHI_PLANNER_MODEL": "gemini-4-hydrogen",
            "SUSHI_AGY_ACCOUNTS": "acct1,acct2",
        },
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(_forbidden_http)) as client:
        provider = build_provider_for_role(
            cfg,
            "planner",
            keyring_store=store,
            http_client=client,
        )
        assert isinstance(provider, GeminiProvider)
        chunks = [c async for c in provider.stream([ProviderMessage(role="user", content="ping")])]
        assert "".join(c.delta for c in chunks) == 'done "agy-oauth-ok"\n'
        assert http_calls == []
        assert cli_accounts == ["oauth1"]

