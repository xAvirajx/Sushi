"""Unit & API tests for Component 4.4: BYOK Setup API, hot-reload, rate-limit events, and UI."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from sushi.config.keyring_store import CredentialKeyringStore
from sushi.core.config import SushiConfig
from sushi.core.router import LLMRouter, ModelHealthResult
from sushi.server.app import create_app

REPO_ROOT = Path(__file__).resolve().parent.parent
STATIC_DIR = REPO_ROOT / "src" / "sushi" / "server" / "static"


class _MemoryKeyringBackend:
    def __init__(self) -> None:
        self.items: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, account: str) -> str | None:
        return self.items.get((service, account))

    def set_password(self, service: str, account: str, secret: str) -> None:
        self.items[(service, account)] = secret

    def delete_password(self, service: str, account: str) -> None:
        self.items.pop((service, account), None)


def _make_client(
    tmp_path: Path, monkeypatch: Any, **cfg_kw: Any
) -> tuple[TestClient, Any, Any, LLMRouter]:
    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    data_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("You are Sushi.", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("Name: Tester", encoding="utf-8")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.delenv("NVIDIA_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    backend = _MemoryKeyringBackend()
    store = CredentialKeyringStore(backend=backend)
    cfg = SushiConfig(
        data_dir=data_dir,
        config_dir=cfg_dir,
        local_auto_auth=True,
        port=8090,
        gemini_api_key=cfg_kw.get("gemini_api_key", ""),
        groq_api_key=cfg_kw.get("groq_api_key", ""),
    )
    router = LLMRouter(cfg)
    app = create_app(cfg, keyring_store=store, router=router)
    client = TestClient(
        app,
        base_url="http://127.0.0.1:8090",
        client=("127.0.0.1", 50000),
        headers={"Origin": "http://127.0.0.1:8090", "Host": "127.0.0.1:8090"},
    )
    return client, app, backend, router


def test_byok_providers_get_save_test_delete_lifecycle(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """Full CRUD + live ping + hot-reload lifecycle with zero raw-key leakage."""
    client, app, backend, router = _make_client(
        tmp_path, monkeypatch, gemini_api_key="AIzaSyEnvKey1234"
    )
    with client:
        # Unauthenticated call fails closed with 401
        assert client.get("/api/setup/providers").status_code == 401
        # Local auto-auth cookie handshake (matches browser boot)
        me = client.get("/api/auth/me")
        assert me.status_code == 200 and me.json().get("authenticated") is True

        r0 = client.get("/api/setup/providers")
        assert r0.status_code == 200
        d0 = r0.json()
        assert d0["any_configured"] is True
        assert d0["primary"] == "gemini"
        by_slug = {p["provider"]: p for p in d0["providers"]}
        assert set(by_slug) == {
            "gemini",
            "groq",
            "openrouter",
            "nvidia_nim",
            "openai",
            "anthropic",
        }
        assert by_slug["gemini"]["configured"] is True
        assert by_slug["gemini"]["source"] == "env"
        assert by_slug["gemini"]["last4"] == "1234"
        assert "AIzaSyEnvKey1234" not in r0.text
        assert "aistudio.google.com" in by_slug["gemini"]["key_portal_url"]

        # Save a Groq backup key -> stored in keyring + hot-reloaded into app.state.config & router
        secret_groq = "gsk_supersecret_value_9876"
        r1 = client.post(
            "/api/setup/providers",
            json={"provider": "groq", "api_key": secret_groq},
        )
        assert r1.status_code == 200
        d1 = r1.json()
        assert secret_groq not in r1.text
        assert d1["saved"] is True
        assert d1["last4"] == "9876"
        assert d1["source"] == "keyring"
        assert "groq" in d1["fallback"]
        assert app.state.config.groq_api_key == secret_groq
        assert any(v == secret_groq for v in backend.items.values())

        # Live ping endpoint delegates to llm_router.check_model_health and returns plain English
        async def _fake_health(**kw: Any) -> ModelHealthResult:
            return ModelHealthResult(
                ok=True,
                provider=kw["provider"],
                model="openai/gpt-oss-120b",
                latency_ms=42.5,
                message="Connected to groq:openai/gpt-oss-120b in 42 ms.",
            )

        monkeypatch.setattr(router, "check_model_health", _fake_health)
        rt = client.post(
            "/api/setup/providers/test",
            json={"provider": "groq", "api_key": secret_groq},
        )
        assert rt.status_code == 200
        dt = rt.json()
        assert dt["ok"] is True
        assert dt["provider"] == "groq"
        assert dt["model"] == "openai/gpt-oss-120b"
        assert dt["latency_ms"] == 42.5
        assert dt["error"] == ""

        # Delete Groq key -> removed from keyring + hot-reloaded to empty
        rd = client.delete("/api/setup/providers/groq")
        assert rd.status_code == 200
        dd = rd.json()
        assert dd["deleted"] is True
        assert "groq" not in dd["fallback"]
        assert app.state.config.groq_api_key == ""
        assert not any(v == secret_groq for v in backend.items.values())


def test_byok_providers_reports_unconfigured_first_run(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """When zero LLM keys exist, any_configured=False triggers first-run BYOK setup."""
    client, _app, _backend, _router = _make_client(tmp_path, monkeypatch)
    with client:
        assert client.get("/api/auth/me").status_code == 200
        r = client.get("/api/setup/providers")
        assert r.status_code == 200
        d = r.json()
        assert d["any_configured"] is False
        assert d["primary"] == ""
        assert d["fallback"] == []


def test_byok_ui_dom_and_strict_local_csp() -> None:
    """BYOK modal, Settings trigger, and rate-limit toast obey STRICT_LOCAL_CSP."""
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    js = (STATIC_DIR / "app.js").read_text(encoding="utf-8")
    css = (STATIC_DIR / "styles.css").read_text(encoding="utf-8")

    for req_id in (
        "byok-setup-modal",
        "open-byok-setup-btn",
        "byok-gemini-portal-link",
        "byok-gemini-key-input",
        "byok-gemini-save-btn",
        "byok-backup-list",
        "byok-chain-status",
        "rate-limit-banner",
        "rate-limit-banner-text",
        "rate-limit-open-settings-btn",
    ):
        assert f'id="{req_id}"' in html, f"Missing DOM id #{req_id}"

    assert "100% Free" in html
    assert "Windows Credential Manager" in html
    assert "/api/setup/providers" in js
    assert "/api/setup/providers/test" in js
    assert "provider_rate_limit" in js
    assert ".byok-setup-card" in css

    # STRICT_LOCAL_CSP compliance
    assert 'style="' not in html
    assert "<style" not in html.lower()
    for asset_name, text in (("index.html", html), ("app.js", js), ("styles.css", css)):
        assert not re.search(r"https?://", text), f"External URL found in {asset_name}"
    for forbidden in (".style.", "innerHTML", "outerHTML", "insertAdjacentHTML", "document.write"):
        assert forbidden not in js, f"CSP violation {forbidden!r} in app.js"


def test_router_rate_limit_listener_emits_on_429() -> None:
    """attach_rate_limit_listener receives structured notice when a provider hits HTTP 429."""
    from sushi.core.router import _emit_rate_limit_notice, attach_rate_limit_listener

    seen: list[dict[str, Any]] = []
    with attach_rate_limit_listener(seen.append):
        _emit_rate_limit_notice(
            provider="gemini",
            model="gemini-3.8-flash",
            reason="429 quota exceeded",
            retry_after_s=12.0,
        )
    assert len(seen) == 1
    assert seen[0]["provider"] == "gemini"
    assert seen[0]["retry_after_s"] == 12.0


def test_ws_emits_provider_rate_limit_without_contextvar_or_dict_crash(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """Streaming a 429 fallback over /ws emits provider_rate_limit and completes cleanly."""
    from sushi.core.router import StreamChunk, _emit_rate_limit_notice

    client, _app, _backend, router = _make_client(
        tmp_path, monkeypatch, gemini_api_key="AIzaFakeKey1234", groq_api_key="gskFakeKey5678"
    )

    async def _fake_stream(*_a: Any, **_kw: Any) -> Any:
        _emit_rate_limit_notice(
            provider="gemini",
            model="gemini-3.8-flash",
            reason="429 quota exceeded",
            retry_after_s=30.0,
        )
        yield StreamChunk(delta="Hello from backup!", provider="groq", model="openai/gpt-oss-120b")

    monkeypatch.setattr(router, "stream", _fake_stream)

    with client:
        assert client.get("/api/auth/me").status_code == 200
        with client.websocket_connect("/ws", headers={"Origin": "http://127.0.0.1:8090"}) as ws:
            ws.send_json(
                {
                    "type": "user_message",
                    "session_id": "rl-test",
                    "text": "say hello",
                    "profile": "fast",
                }
            )
            events: list[dict[str, Any]] = []
            for _ in range(30):
                ev = ws.receive_json()
                events.append(ev)
                if ev.get("type") in {"assistant_done", "error"}:
                    break
            assert not any(e.get("type") == "error" for e in events)
            rl_evs = [e for e in events if e.get("type") == "provider_rate_limit"]
            assert len(rl_evs) == 1
            assert rl_evs[0]["rate_limited_provider"] == "gemini"
            assert rl_evs[0]["fallback_provider"] == "groq"
            done = [e for e in events if e.get("type") == "assistant_done"]
            assert done and "Hello from backup!" in done[0]["full_text"]
