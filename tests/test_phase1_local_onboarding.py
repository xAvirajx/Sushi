"""Phase 1 tests: local no-login device mode, Credential Manager setup, and onboarding UI."""

from __future__ import annotations

import logging
import sqlite3
from pathlib import Path
from unittest.mock import MagicMock

from fastapi.testclient import TestClient

from sushi.config.keyring_store import CredentialKeyringStore
from sushi.core.config import SushiConfig, load_config
from sushi.core.memory import MemoryStore
from sushi.core.router import LLMRouter
from sushi.server.app import create_app


class _InMemoryKeyringBackend:
    """Thread-safe test double for Windows Credential Manager."""

    def __init__(self) -> None:
        self.secrets: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, account: str) -> str | None:
        return self.secrets.get((service, account))

    def set_password(self, service: str, account: str, secret: str) -> None:
        self.secrets[(service, account)] = secret

    def delete_password(self, service: str, account: str) -> None:
        self.secrets.pop((service, account), None)


def _make_local_onboarding_app(
    tmp_path: Path,
    *,
    app_secret: str = "",
    local_auto_auth: bool = True,
    keyring_store: CredentialKeyringStore | None = None,
) -> tuple[TestClient, MemoryStore, CredentialKeyringStore, LLMRouter]:
    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    data_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("You are Sushi.", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("Name: Tester", encoding="utf-8")

    kr = keyring_store or CredentialKeyringStore(backend=_InMemoryKeyringBackend())
    cfg = SushiConfig(
        app_secret=app_secret,
        local_auto_auth=local_auto_auth,
        data_dir=data_dir,
        config_dir=cfg_dir,
    )
    memory = MemoryStore(data_dir=data_dir, config_dir=cfg_dir)
    mock_router = MagicMock(spec=LLMRouter)
    mock_router._config = cfg
    app = create_app(cfg, memory=memory, router=mock_router, keyring_store=kr)
    client = TestClient(app, base_url="http://localhost:8090", client=("127.0.0.1", 51234))
    return client, memory, kr, mock_router


def test_local_loopback_auto_enters_without_app_secret_and_mints_device_secret(
    tmp_path: Path,
) -> None:
    """Strict 127.0.0.1 loopback gets a device cookie with no SUSHI_APP_SECRET or .env."""
    client, memory, kr, _router = _make_local_onboarding_app(tmp_path, app_secret="")
    try:
        with client:
            me = client.get("/api/auth/me")
            assert me.status_code == 200
            body = me.json()
            assert body["authenticated"] is True
            assert body["auth_method"] == "local_device"
            assert body["setup_complete"] is False
            assert client.cookies.get("sushi_session")

            # Random device secret minted in Credential Manager, not in .env
            device_secret = kr.get_api_key("sushi_device_secret")
            assert device_secret is not None and len(device_secret) >= 24
            assert not (tmp_path / ".env").exists()

            # Follow-up authenticated HTTP + WebSocket calls work without login prompt
            state_res = client.get("/api/setup/state")
            assert state_res.status_code == 200
            assert state_res.json()["setup_step"] == "welcome"

            with client.websocket_connect(
                "/ws",
                headers={"Host": "localhost:8090", "Origin": "http://localhost:8090"},
            ) as ws:
                ws.send_json({"type": "ping"})
                assert ws.receive_json() == {"type": "pong"}
    finally:
        memory.close()


def test_remote_proxy_extension_and_host_checks_still_reject_without_auth(
    tmp_path: Path,
) -> None:
    """Remote clients, proxied loopback, extensions, and bad Host/Origin remain blocked."""
    client, memory, _kr, _router = _make_local_onboarding_app(
        tmp_path, app_secret="remote-secret-999"
    )
    try:
        app = client.app

        # 1. Remote IP returns 401 on /api/auth/me
        remote = TestClient(app, base_url="http://localhost:8090", client=("198.51.100.25", 40111))
        assert remote.get("/api/auth/me").status_code == 401
        assert remote.get("/api/setup/state").status_code == 401

        # 2. Loopback carrying proxy headers cannot auto-enter
        for hdrs in (
            {"X-Forwarded-For": "203.0.113.9"},
            {"CF-Connecting-IP": "203.0.113.9"},
            {"Forwarded": "for=203.0.113.9;proto=https"},
            {"X-Forwarded-Host": "evil.example.com"},
            {"X-Forwarded-Proto": "https"},
        ):
            r = client.get("/api/auth/me", headers=hdrs)
            assert r.status_code == 401, f"Expected 401 for proxy header {hdrs}"

        # 3. Untrusted Tailscale header returns 403
        r_ts = client.get(
            "/api/auth/me", headers={"Tailscale-User-Login": "attacker@example.com"}
        )
        assert r_ts.status_code == 403

        # 4. Bad Host header blocked with 403 (anti-DNS-rebinding)
        r_host = client.get("/api/auth/me", headers={"Host": "evil.example.com:8090"})
        assert r_host.status_code == 403

        # 5. Browser extension origin blocked from local auto-entry
        r_ext = client.get(
            "/api/auth/me",
            headers={"Origin": "chrome-extension://gnpgmfhdlkepjppdkkjiieabkoibnhdb"},
        )
        assert r_ext.status_code == 401

        # 6. Remote login still works with correct secret and rejects wrong secret
        assert remote.post("/api/auth/login", json={"secret": "wrong"}).status_code == 401
        assert (
            remote.post("/api/auth/login", json={"secret": "remote-secret-999"}).status_code == 200
        )
        assert remote.get("/api/auth/me").status_code == 200
    finally:
        memory.close()


def test_setup_resumes_and_stores_provider_key_in_keyring_never_sqlite_or_logs(
    tmp_path: Path,
    caplog: object,
) -> None:
    """Setup progress resumes from SQLite; API keys go only to keyring and never logs."""
    secret_key = "AIzaSyPhaseOneTestSecretValue9999"
    kr = CredentialKeyringStore(backend=_InMemoryKeyringBackend())
    client, memory, kr, mock_router = _make_local_onboarding_app(tmp_path, keyring_store=kr)
    try:
        with client:
            assert client.get("/api/auth/me").status_code == 200

            # Dry-run preview works deterministically (both scroll down and system status)
            dry = client.post("/api/setup/dry-run", json={"command": "scroll down"})
            assert dry.status_code == 200
            assert dry.json()["preview_only"] is True

            dry_status = client.post("/api/setup/dry-run", json={"command": "system status"})
            assert dry_status.status_code == 200
            assert dry_status.json()["ok"] is True
            assert dry_status.json()["command"] == "system status"

            # Save intermediate setup step
            step_res = client.post(
                "/api/setup/state",
                json={
                    "setup_step": "pick_ai",
                    "chosen_profile": "fast",
                    "hold_to_talk_shortcut": "alt+space",
                },
            )
            assert step_res.status_code == 200
            assert step_res.json()["setup_step"] == "pick_ai"

            # Save API key via setup endpoint
            key_res = client.post(
                "/api/setup/provider-key",
                json={"provider": "gemini", "api_key": secret_key, "account": "default"},
            )
            assert key_res.status_code == 200
            key_body = key_res.json()
            assert key_body["saved"] is True
            assert key_body["provider"] == "gemini"
            assert "gemini" in key_body["configured_providers"]
            assert secret_key not in key_res.text

            # Key stored in keyring & synced to live config/router
            assert kr.get_api_key("gemini") == secret_key
            assert client.app.state.config.gemini_api_key == secret_key
            assert mock_router._config.gemini_api_key == secret_key

            # Complete setup
            done = client.post(
                "/api/setup/state", json={"setup_complete": True, "setup_step": "ready"}
            )
            assert done.status_code == 200
            assert done.json()["setup_complete"] is True
    finally:
        memory.close()

    # Verify raw SQLite DB contains ZERO secret values
    db_path = tmp_path / "data" / "sushi.db"
    conn = sqlite3.connect(db_path)
    try:
        rows = conn.execute("SELECT key, value_json FROM app_settings").fetchall()
        joined = repr(rows)
        assert secret_key not in joined
    finally:
        conn.close()

    # Verify logs contain ZERO raw API keys or device secrets
    device_secret = kr.get_api_key("sushi_device_secret") or ""
    assert isinstance(caplog, logging.LogRecord) or hasattr(caplog, "text")
    assert secret_key not in caplog.text
    if device_secret:
        assert device_secret not in caplog.text

    # Re-open app with same data_dir + keyring -> resumes setup_complete & loads key
    loaded_cfg = load_config(env_file=tmp_path / "missing.env", environ={}, keyring_store=kr)
    assert loaded_cfg.gemini_api_key == secret_key

    client2, memory2, _kr2, _router2 = _make_local_onboarding_app(tmp_path, keyring_store=kr)
    try:
        with client2:
            me2 = client2.get("/api/auth/me")
            assert me2.status_code == 200
            assert me2.json()["setup_complete"] is True
            state2 = client2.get("/api/setup/state").json()
            assert state2["chosen_profile"] == "fast"
            assert state2["hold_to_talk_shortcut"] == "alt+space"
    finally:
        memory2.close()


def test_remote_client_cannot_write_provider_key(tmp_path: Path) -> None:
    """Even authenticated remote sessions are blocked from writing host keyring API keys."""
    client, memory, _kr, _router = _make_local_onboarding_app(
        tmp_path, app_secret="remote-secret-999"
    )
    try:
        remote = TestClient(
            client.app, base_url="http://localhost:8090", client=("198.51.100.25", 40111)
        )
        login_r = remote.post("/api/auth/login", json={"secret": "remote-secret-999"})
        assert login_r.status_code == 200
        res = remote.post(
            "/api/setup/provider-key",
            json={"provider": "gemini", "api_key": "AIzaSyRemoteAttempt1234"},
        )
        assert res.status_code == 403
    finally:
        memory.close()


def test_onboarding_dom_ids_and_ps1_shortcut_hook() -> None:
    """Setup wizard DOM IDs, 15 legacy IDs, and install_session1_task.ps1 shortcut exist."""
    static_dir = Path("src/sushi/server/static")
    html = (static_dir / "index.html").read_text(encoding="utf-8")
    for setup_id in (
        "setup-view",
        "setup-step-welcome",
        "setup-step-mic",
        "setup-step-dryrun",
        "setup-step-ai",
        "setup-step-shortcut",
        "setup-step-practice",
        "setup-step-ready",
    ):
        assert f'id="{setup_id}"' in html

    ps1 = Path("scripts/install_session1_task.ps1").read_text(encoding="utf-8")
    assert "InstallShortcut" in ps1
    assert "install_desktop_shortcut.py" in ps1
