"""Phase 4 TDD tests: 'Your AI' multi-backend routing, local privacy lock, and health checks."""

from __future__ import annotations

import logging
import sqlite3
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from sushi.config.keyring_store import CredentialKeyringStore
from sushi.core.config import BannedModelError, ConfigError, SushiConfig, load_config
from sushi.core.memory import MemoryStore
from sushi.core.privacy_guard import (
    CloudFallbackBlockedError,
    PrivacyBlockedError,
    is_cloud_provider,
    is_local_llm_configured,
    is_loopback_http_url,
    is_own_server_configured,
)
from sushi.core.redaction import redact_secrets
from sushi.core.router import ChatMessage, LLMRouter, RouterExhaustedError
from sushi.server.app import create_app


class _MemoryKeyringBackend:
    def __init__(self) -> None:
        self.data: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, account: str) -> str | None:
        return self.data.get((service, account))

    def set_password(self, service: str, account: str, secret: str) -> None:
        self.data[(service, account)] = secret

    def delete_password(self, service: str, account: str) -> None:
        self.data.pop((service, account), None)


def _make_memory(tmp_path: Path) -> MemoryStore:
    cfg_dir = tmp_path / "cfg"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("You are Sushi.", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("Name: Owner", encoding="utf-8")
    return MemoryStore(data_dir=tmp_path / "data", config_dir=cfg_dir)


def _make_app_and_client(
    tmp_path: Path,
    *,
    keyring_backend: _MemoryKeyringBackend | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> tuple[Any, TestClient, MemoryStore, CredentialKeyringStore, _MemoryKeyringBackend]:
    backend = keyring_backend or _MemoryKeyringBackend()
    keyring = CredentialKeyringStore(backend=backend)
    mem = _make_memory(tmp_path)
    cfg = SushiConfig(
        data_dir=tmp_path / "data",
        config_dir=tmp_path / "cfg",
        app_secret="test-secret-phase4-1234",
        local_auto_auth=True,
        gemini_api_key="AIzaSyTestFreeGeminiKey1234567890",
        groq_api_key="gsk_testGroqFreeKey1234567890",
    )
    http_client = httpx.AsyncClient(transport=transport) if transport is not None else None
    llm_router = LLMRouter(cfg, client=http_client) if http_client is not None else None
    app = create_app(
        cfg,
        memory=mem,
        router=llm_router,
        keyring_store=keyring,
    )
    client = TestClient(app, client=("127.0.0.1", 51234))
    client.headers.update({"Host": "127.0.0.1:8090", "Origin": "http://127.0.0.1:8090"})
    return app, client, mem, keyring, backend


def test_phase4_config_defaults_and_validation() -> None:
    """Default stays ₹0 free router; invalid modes, non-loopback local URLs, and bans fail."""
    cfg = SushiConfig()
    cfg.validate()
    assert cfg.ai_mode == "free_router"
    assert cfg.private_lock_local is False
    assert cfg.allow_cloud_fallback_from_local is False

    with pytest.raises(ConfigError):
        SushiConfig(ai_mode="invalid_mode").validate()

    with pytest.raises(ConfigError):
        SushiConfig(
            ai_mode="local",
            local_llm_base_url="https://evil.example.com/v1",
            local_llm_model="llama3.2",
        ).validate()

    with pytest.raises(ConfigError):
        SushiConfig(
            ai_mode="own_server",
            own_server_base_url="http://remote-insecure.example.com/v1",
            own_server_model="custom-model",
        ).validate()

    # Loopback http:// for own_server is allowed
    SushiConfig(
        ai_mode="own_server",
        own_server_base_url="http://127.0.0.1:8000/v1",
        own_server_model="custom-local",
    ).validate()

    # Banned models hard-rejected across all Phase 4 model fields
    for banned in (
        "gemini-2.0-flash",
        "llama-3.3-70b-versatile",
        "github/gpt-4.1",
        "mistral-large",
    ):
        with pytest.raises(BannedModelError):
            SushiConfig(ai_model=banned).validate()
        with pytest.raises(BannedModelError):
            SushiConfig(local_llm_model=banned).validate()
        with pytest.raises(BannedModelError):
            SushiConfig(own_server_model=banned).validate()


def test_phase4_load_config_reads_keyring_and_redacts_secrets() -> None:
    """load_config resolves own_server_api_key and oauth_access_token from keyring & redacts."""
    backend = _MemoryKeyringBackend()
    keyring = CredentialKeyringStore(backend=backend)
    keyring.set_api_key("own_server", "own-srv-secret-token-987654")
    keyring.set_api_key("chatgpt_oauth", "oauth-chatgpt-secret-token-55555")

    cfg = load_config(
        env_file=None,
        environ={
            "SUSHI_AI_MODE": "own_server",
            "SUSHI_OWN_SERVER_BASE_URL": "https://llm.myhome.example/v1",
            "SUSHI_OWN_SERVER_MODEL": "qwen2.5-14b",
        },
        keyring_store=keyring,
    )
    assert cfg.ai_mode == "own_server"
    assert cfg.own_server_api_key == "own-srv-secret-token-987654"
    assert cfg.oauth_access_token == "oauth-chatgpt-secret-token-55555"

    scrubbed = redact_secrets(
        "err own-srv-secret-token-987654 and oauth-chatgpt-secret-token-55555",
        config=cfg,
    )
    assert "own-srv-secret-token-987654" not in scrubbed
    assert "oauth-chatgpt-secret-token-55555" not in scrubbed


def test_privacy_guard_local_and_own_server_helpers() -> None:
    """Privacy guard helpers enforce loopback and classify cloud vs local providers."""
    assert issubclass(CloudFallbackBlockedError, PrivacyBlockedError)
    assert is_loopback_http_url("http://127.0.0.1:11434/v1") is True
    assert is_loopback_http_url("http://localhost:1234/v1") is True
    assert is_loopback_http_url("http://[::1]:11434/v1") is True
    assert is_loopback_http_url("http://user:pass@127.0.0.1:11434/v1") is False
    assert is_loopback_http_url("https://api.openai.com/v1") is False

    assert is_local_llm_configured("http://127.0.0.1:11434/v1", "llama3.2") is True
    assert is_local_llm_configured("https://api.openai.com/v1", "llama3.2") is False
    assert is_local_llm_configured("http://127.0.0.1:11434/v1", "") is False

    assert is_own_server_configured("https://llm.internal/v1", "my-model") is True
    assert is_own_server_configured("http://127.0.0.1:8080/v1", "my-model") is True
    assert is_own_server_configured("http://public.example/v1", "my-model") is False

    assert is_cloud_provider("ollama") is False
    assert is_cloud_provider("lmstudio") is False
    assert is_cloud_provider("gemini") is True
    assert is_cloud_provider("openai") is True
    assert is_cloud_provider("chatgpt_oauth") is True
    assert is_cloud_provider("own_server", base_url="http://127.0.0.1:9000/v1") is False
    assert is_cloud_provider("own_server", base_url="https://llm.remote.example/v1") is True


def test_memory_ai_settings_never_persists_secrets_in_sqlite(tmp_path: Path) -> None:
    """MemoryStore strips every secret field before writing AI settings to SQLite."""
    mem = _make_memory(tmp_path)
    try:
        mem.update_ai_settings(
            {
                "ai_mode": "api_key",
                "ai_provider": "openai",
                "ai_model": "gpt-4.1-mini",
                "api_key": "sk-proj-NEVER-STORE-IN-SQLITE-123456",
                "own_server_api_key": "srv-NEVER-STORE-123456",
                "oauth_token": "oauth-NEVER-STORE-123456",
                "oauth_access_token": "oauth-access-NEVER-STORE-123456",
                "private_lock_local": True,
            }
        )
        raw_db = tmp_path / "data" / "sushi.db"
        with sqlite3.connect(raw_db) as conn:
            rows = conn.execute("SELECT key, value_json FROM app_settings").fetchall()
        dumped = str(rows)
        assert "NEVER-STORE" not in dumped
        loaded = mem.get_ai_settings()
        assert loaded["ai_mode"] == "api_key"
        assert loaded["ai_provider"] == "openai"
        assert loaded["private_lock_local"] is True
    finally:
        mem.close()


async def test_local_mode_never_silently_falls_back_to_cloud_on_failure() -> None:
    """When ai_mode='local', failure of Ollama MUST NOT touch Gemini/Groq/overflow."""
    seen_urls: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        if "127.0.0.1:11434" in str(request.url):
            return httpx.Response(503, text="Ollama down")
        return httpx.Response(
            200, json={"candidates": [{"content": {"parts": [{"text": "cloud-leak"}]}}]}
        )

    cfg = SushiConfig(
        ai_mode="local",
        local_llm_backend="ollama",
        local_llm_base_url="http://127.0.0.1:11434/v1",
        local_llm_model="llama3.2",
        gemini_api_key="AIzaSyCloudKey1234567890",
        groq_api_key="gsk_cloudKey1234567890",
        openrouter_api_key="sk-or-v1-cloudKey1234567890",
    )
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    router = LLMRouter(cfg, client=client, sleep_fn=lambda _: _noop())
    try:
        with pytest.raises(RouterExhaustedError) as exc_info:
            await router.complete([ChatMessage(role="user", content="Hello local")])
        assert seen_urls
        assert all("127.0.0.1:11434" in u for u in seen_urls)
        assert all(f.provider == "ollama" for f in exc_info.value.failures)

        # Explicit cloud override while in local mode is hard-blocked
        seen_urls.clear()
        with pytest.raises(CloudFallbackBlockedError):
            await router.complete(
                [ChatMessage(role="user", content="Hello")],
                provider_override="gemini",
            )
        assert seen_urls == []

        # Stream path also never silently falls back to cloud
        with pytest.raises(CloudFallbackBlockedError):
            async for _ in router.stream(
                [ChatMessage(role="user", content="Hello")],
                provider_override="groq",
            ):
                pass
        assert seen_urls == []
    finally:
        await router.aclose()
        await client.aclose()


async def test_private_lock_local_blocks_cloud_until_explicit_user_approval() -> None:
    """private_lock_local=True blocks cloud routing unless allow_cloud_fallback=True."""
    seen_urls: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        return httpx.Response(
            200,
            json={"candidates": [{"content": {"parts": [{"text": "cloud-approved"}]}}]},
        )

    cfg = SushiConfig(
        ai_mode="free_router",
        private_lock_local=True,
        gemini_api_key="AIzaSyCloudKey1234567890",
    )
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    router = LLMRouter(cfg, client=client)
    try:
        with pytest.raises(CloudFallbackBlockedError):
            await router.complete([ChatMessage(role="user", content="Private question")])
        assert seen_urls == []

        # Explicit user approval allows this single call
        res = await router.complete(
            [ChatMessage(role="user", content="Approved question")],
            allow_cloud_fallback=True,
        )
        assert res.text == "cloud-approved"
        assert res.provider == "gemini"
        assert len(seen_urls) == 1
    finally:
        await router.aclose()
        await client.aclose()


async def test_sensitive_prompt_routes_to_configured_local_model() -> None:
    """Sensitive prompts route cleanly to configured Ollama instead of cloud or blocking."""
    seen_urls: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": "handled-locally"}}]},
        )

    cfg = SushiConfig(
        ai_mode="free_router",
        gemini_api_key="AIzaSyCloudKey1234567890",
        local_llm_backend="ollama",
        local_llm_base_url="http://127.0.0.1:11434/v1",
        local_llm_model="qwen2.5:7b",
        privacy_guard_enabled=True,
    )
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    router = LLMRouter(cfg, client=client)
    try:
        res = await router.complete(
            [ChatMessage(role="user", content="[private] my PAN ABCDE1234F")]
        )
        assert res.text == "handled-locally"
        assert res.provider == "ollama"
        assert seen_urls == ["http://127.0.0.1:11434/v1/chat/completions"]
    finally:
        await router.aclose()
        await client.aclose()


async def test_router_supports_anthropic_openai_oauth_and_own_server() -> None:
    """Router dispatches Anthropic Messages API, OpenAI/OAuth Chat, and Own Server cleanly."""
    seen: list[tuple[str, str]] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        seen.append((request.method, url))
        if "api.anthropic.com" in url:
            assert request.headers.get("x-api-key") == "sk-ant-test-key-12345"
            return httpx.Response(200, json={"content": [{"type": "text", "text": "claude-ok"}]})
        if "api.openai.com" in url:
            return httpx.Response(
                200, json={"choices": [{"message": {"content": "openai-ok"}}]}
            )
        if "llm.custom.example" in url:
            assert request.headers.get("authorization") == "Bearer custom-srv-key-999"
            return httpx.Response(
                200, json={"choices": [{"message": {"content": "own-ok"}}]}
            )
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        anth = LLMRouter(
            SushiConfig(
                ai_mode="api_key",
                ai_provider="anthropic",
                ai_model="claude-sonnet-4-5",
                anthropic_api_key="sk-ant-test-key-12345",
            ),
            client=client,
        )
        r_anth = await anth.complete([ChatMessage(role="user", content="Hi")])
        assert r_anth.text == "claude-ok"
        assert r_anth.provider == "anthropic"

        oauth = LLMRouter(
            SushiConfig(
                ai_mode="oauth",
                ai_provider="chatgpt_oauth",
                oauth_access_token="oauth-tok-1234567890",
            ),
            client=client,
        )
        r_oauth = await oauth.complete([ChatMessage(role="user", content="Hi")])
        assert r_oauth.text == "openai-ok"
        assert r_oauth.provider == "chatgpt_oauth"

        own = LLMRouter(
            SushiConfig(
                ai_mode="own_server",
                own_server_base_url="https://llm.custom.example/v1",
                own_server_model="custom-qwen",
                own_server_api_key="custom-srv-key-999",
            ),
            client=client,
        )
        r_own = await own.complete([ChatMessage(role="user", content="Hi")])
        assert r_own.text == "own-ok"
        assert r_own.provider == "own_server"


async def test_health_check_and_local_model_discovery_enforce_bans_and_redaction() -> None:
    """check_model_health and list_local_models enforce banlist, loopback, and secret redaction."""
    secret = "sk-proj-healthSecretLeakCheck99999"

    async def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == "http://127.0.0.1:11434/v1/models":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"id": "llama3.2:latest"},
                        {"id": "mistral:7b"},  # banned — must be filtered out!
                        {"id": "qwen2.5:7b"},
                    ]
                },
            )
        if url == "http://127.0.0.1:11434/v1/chat/completions":
            return httpx.Response(
                200, json={"choices": [{"message": {"content": "ok"}}]}
            )
        return httpx.Response(401, text=f"Invalid key {secret}")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        router = LLMRouter(SushiConfig(openai_api_key=secret), client=client)

        models = await router.list_local_models(
            backend="ollama", base_url="http://127.0.0.1:11434/v1"
        )
        assert models == ["llama3.2:latest", "qwen2.5:7b"]

        with pytest.raises(ValueError, match="loopback"):
            await router.list_local_models(
                backend="ollama", base_url="https://remote.example.com/v1"
            )

        banned_res = await router.check_model_health(
            provider="gemini", model="gemini-2.0-flash"
        )
        assert banned_res.ok is False
        assert banned_res.banned is True

        ok_res = await router.check_model_health(
            provider="ollama",
            model="llama3.2:latest",
            base_url="http://127.0.0.1:11434/v1",
        )
        assert ok_res.ok is True
        assert ok_res.latency_ms >= 0.0

        fail_res = await router.check_model_health(
            provider="openai",
            model="gpt-4.1-mini",
            api_key=secret,
        )
        assert fail_res.ok is False
        assert secret not in fail_res.message


def test_your_ai_api_endpoints_auth_keyring_and_zero_leak(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Settings -> Your AI endpoints store keys in keyring only and enforce auth/loopback."""
    caplog.set_level(logging.DEBUG)
    secret_key = "sk-proj-uiSavedKeyMustNotLeak99999"
    oauth_tok = "eyJhbGciOiJIUzI1NiJ9.oauthTokenMustNotLeak99999"
    srv_key = "own-server-secret-MustNotLeak99999"

    async def handler(request: httpx.Request) -> httpx.Response:
        if "127.0.0.1:11434/v1/models" in str(request.url):
            return httpx.Response(200, json={"data": [{"id": "llama3.2:latest"}]})
        if "127.0.0.1:11434/v1/chat/completions" in str(request.url):
            return httpx.Response(200, json={"choices": [{"message": {"content": "pong"}}]})
        return httpx.Response(200, json={"choices": [{"message": {"content": "pong"}}]})

    app, client, mem, keyring, backend = _make_app_and_client(
        tmp_path, transport=httpx.MockTransport(handler)
    )
    try:
        # Unauthenticated remote caller rejected
        remote = TestClient(app, client=("203.0.113.5", 5555))
        assert remote.get("/api/settings/ai", headers={"Host": "127.0.0.1:8090"}).status_code == 401

        # Authenticate strict local device
        me = client.get("/api/auth/me")
        assert me.status_code == 200

        # Default GET returns free_router and no secrets
        initial = client.get("/api/settings/ai")
        assert initial.status_code == 200
        init_data = initial.json()
        assert init_data["ai_mode"] == "free_router"
        assert init_data["private_lock_local"] is False
        assert init_data["has_oauth_token"] is False

        # Save API key mode
        r_key = client.post(
            "/api/settings/ai",
            json={
                "ai_mode": "api_key",
                "ai_provider": "openai",
                "ai_model": "gpt-4.1-mini",
                "api_key": secret_key,
            },
        )
        assert r_key.status_code == 200
        assert secret_key not in r_key.text
        assert keyring.get_api_key("openai") == secret_key

        # Save OAuth token
        r_oauth = client.post(
            "/api/settings/ai",
            json={"ai_mode": "oauth", "oauth_token": oauth_tok},
        )
        assert r_oauth.status_code == 200
        assert oauth_tok not in r_oauth.text
        assert r_oauth.json()["has_oauth_token"] is True
        assert keyring.get_api_key("chatgpt_oauth") == oauth_tok

        # Disconnect OAuth clears keyring
        r_disc = client.post("/api/settings/ai/oauth/disconnect")
        assert r_disc.status_code == 200
        assert keyring.get_api_key("chatgpt_oauth") is None
        assert r_disc.json()["has_oauth_token"] is False

        # Save own server + key
        r_own = client.post(
            "/api/settings/ai",
            json={
                "ai_mode": "own_server",
                "own_server_base_url": "https://my-llm.example/v1",
                "own_server_model": "custom-14b",
                "own_server_api_key": srv_key,
            },
        )
        assert r_own.status_code == 200
        assert srv_key not in r_own.text
        assert keyring.get_api_key("own_server") == srv_key

        # Reject banned model via POST /api/settings/ai
        r_ban = client.post(
            "/api/settings/ai",
            json={"ai_mode": "api_key", "ai_provider": "gemini", "ai_model": "gemini-2.0-flash"},
        )
        assert r_ban.status_code == 400

        # Local models discovery works on loopback and blocks non-loopback
        r_lm = client.get("/api/settings/ai/local-models?backend=ollama")
        assert r_lm.status_code == 200
        assert r_lm.json()["models"] == ["llama3.2:latest"]

        r_bad_lm = client.get(
            "/api/settings/ai/local-models?backend=ollama&base_url=https://evil.example/v1"
        )
        assert r_bad_lm.status_code == 400

        # Test this model health check
        r_hp = client.post(
            "/api/settings/ai/health",
            json={
                "provider": "ollama",
                "model": "llama3.2:latest",
                "base_url": "http://127.0.0.1:11434/v1",
            },
        )
        assert r_hp.status_code == 200
        assert r_hp.json()["ok"] is True

        # Banned model health check reports banned=True
        r_hban = client.post(
            "/api/settings/ai/health",
            json={"provider": "gemini", "model": "llama-3.3-70b-versatile"},
        )
        assert r_hban.status_code == 200
        assert r_hban.json()["ok"] is False
        assert r_hban.json()["banned"] is True

        # Non-local forwarded header rejected on credential writes
        r_fwd = client.post(
            "/api/settings/ai",
            headers={"X-Forwarded-For": "203.0.113.99"},
            json={"ai_mode": "api_key", "ai_provider": "openai", "api_key": "sk-proj-fwd123456"},
        )
        assert r_fwd.status_code == 403

        # Zero secrets in SQLite app_settings or logs
        raw_db = tmp_path / "data" / "sushi.db"
        with sqlite3.connect(raw_db) as conn:
            dump = str(conn.execute("SELECT key, value_json FROM app_settings").fetchall())
        for tok in (secret_key, oauth_tok, srv_key):
            assert tok not in dump
            assert tok not in caplog.text
    finally:
        mem.close()


async def _noop() -> None:
    return None
