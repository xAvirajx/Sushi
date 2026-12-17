"""Stage 3 verification: /m mobile PWA, Tailnet Serve auth, CSWSH, and Deny-only SafetyGate."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from sushi.core.config import SushiConfig
from sushi.core.memory import MemoryStore
from sushi.core.router import LLMRouter
from sushi.server.app import create_app

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from start_tunnel import main as tunnel_main  # noqa: E402


def _make_mobile_test_app(
    tmp_path: Path,
    *,
    tailscale_hostname: str = "desktop-6cj1f44.tail5469ba.ts.net",
    tailscale_allowed_users: tuple[str, ...] = ("alice@example.com",),
    client_ip: str = "127.0.0.1",
) -> tuple[TestClient, MemoryStore]:
    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir(exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("You are Sushi.", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("Name: Tester", encoding="utf-8")

    cfg = SushiConfig(
        app_secret="super-secret-pin-123",
        gemini_api_key="test-gemini",
        groq_api_key="test-groq",
        data_dir=data_dir,
        config_dir=cfg_dir,
        tailscale_hostname=tailscale_hostname,
        tailscale_allowed_users=tailscale_allowed_users,
    )
    memory = MemoryStore(data_dir=data_dir, config_dir=cfg_dir)

    async def default_llm(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"candidates": []})

    llm_client = httpx.AsyncClient(transport=httpx.MockTransport(default_llm))
    router = LLMRouter(cfg, client=llm_client)
    app = create_app(cfg, memory=memory, router=router)
    client = TestClient(app, client=(client_ip, 50000))
    return client, memory


def test_mobile_routes_and_featherweight_payload_under_25kb(tmp_path: Path) -> None:
    """GET /m and /m/manifest.json work and HTML+CSS+JS uncompressed total < 25 KB."""
    client, _ = _make_mobile_test_app(tmp_path)
    res_html = client.get("/m")
    assert res_html.status_code == 200
    assert "text/html" in res_html.headers["content-type"]
    assert "Content-Security-Policy" in res_html.headers

    res_manifest = client.get("/m/manifest.json")
    assert res_manifest.status_code == 200
    manifest = res_manifest.json()
    assert manifest["start_url"] == "/m"
    assert manifest["display"] == "standalone"
    assert manifest["theme_color"] == "#0A1A1E"
    assert manifest["name"] == "Sushi Mobile"

    res_css = client.get("/static/mobile.css")
    res_js = client.get("/static/mobile.js")
    assert res_css.status_code == 200
    assert res_js.status_code == 200

    total_bytes = len(res_html.content) + len(res_css.content) + len(res_js.content)
    assert total_bytes < 25 * 1024, f"Mobile payload {total_bytes} bytes exceeds 25 KB"

    js_text = res_js.text
    forbidden_patterns = (
        "innerHTML",
        "outerHTML",
        "insertAdjacentHTML",
        "document.write",
        "eval(",
        "new Function",
        ".style.",
    )
    for forbidden in forbidden_patterns:
        assert forbidden not in js_text


def test_tailscale_identity_header_rejects_non_loopback_and_unlisted(tmp_path: Path) -> None:
    """Spoofed Tailscale-User-Login from non-loopback peers or unlisted users is rejected (403)."""
    spoof_client, _ = _make_mobile_test_app(tmp_path, client_ip="198.51.100.42")
    for path in ("/m", "/api/auth/me", "/api/approvals"):
        res = spoof_client.get(path, headers={"Tailscale-User-Login": "alice@example.com"})
        assert res.status_code in (401, 403), f"{path} returned {res.status_code}"

    unlisted_client, _ = _make_mobile_test_app(tmp_path, client_ip="127.0.0.1")
    res_unlisted = unlisted_client.get(
        "/api/auth/me", headers={"Tailscale-User-Login": "mallory@example.com"}
    )
    assert res_unlisted.status_code in (401, 403)


def test_tailscale_identity_header_accepts_loopback_allowlisted_user(tmp_path: Path) -> None:
    """Loopback 127.0.0.1 + allowlisted Tailscale-User-Login issues short-lived strict cookie."""
    client, _ = _make_mobile_test_app(tmp_path, client_ip="127.0.0.1")
    res = client.get(
        "/api/auth/me",
        headers={"Tailscale-User-Login": "alice@example.com"},
    )
    assert res.status_code == 200
    assert res.json()["authenticated"] is True
    assert res.json()["user"] == "alice@example.com"
    set_cookie = res.headers.get("set-cookie", "").lower()
    assert "sushi_session=" in set_cookie
    assert "httponly" in set_cookie
    assert "samesite=strict" in set_cookie
    assert "secure" in set_cookie


def test_ws_cswsh_allows_tailnet_and_blocks_unauthorized_origins(tmp_path: Path) -> None:
    """WebSocket accepts configured Tailnet/loopback origins and blocks unauthorized origins."""
    client, _ = _make_mobile_test_app(tmp_path)

    with (
        pytest.raises(WebSocketDisconnect),
        client.websocket_connect(
            "/ws?client=mobile",
            headers={"origin": "https://evil.attacker.example"},
        ),
    ):
        pass

    with client.websocket_connect(
        "/ws?client=mobile",
        headers={
            "host": "desktop-6cj1f44.tail5469ba.ts.net",
            "origin": "https://desktop-6cj1f44.tail5469ba.ts.net",
        },
    ) as ws:
        ws.send_json({"type": "auth", "secret": "super-secret-pin-123"})
        ws.send_json({"type": "ping"})
        pong = ws.receive_json()
        assert pong["type"] == "pong"


def test_red_tier_mobile_approval_is_deny_only(tmp_path: Path) -> None:
    """Red-tier approval attempts from /m are rejected (403), while Deny is allowed."""
    client, memory = _make_mobile_test_app(tmp_path)
    login = client.post("/api/auth/login", json={"secret": "super-secret-pin-123"})
    assert login.status_code == 200

    rec = memory.create_pending_approval(
        session_id="mobile-test",
        tier="red",
        action="run_shell",
        summary="Delete test directory",
        details={"cmd": "rm -rf /tmp/test"},
        ttl_seconds=120.0,
    )

    res_hdr = client.post(
        f"/api/approvals/{rec.request_id}",
        headers={"X-Sushi-Client": "mobile"},
        json={"decision": "approve"},
    )
    assert res_hdr.status_code == 403
    assert "RED_APPROVAL_MOBILE_FORBIDDEN" in res_hdr.json()["detail"]

    res_ref = client.post(
        f"/api/approvals/{rec.request_id}",
        headers={"Referer": "https://desktop-6cj1f44.tail5469ba.ts.net/m"},
        json={"decision": "approve"},
    )
    assert res_ref.status_code == 403

    with client.websocket_connect(
        "/ws?client=mobile",
        headers={"origin": "http://testserver"},
    ) as ws:
        ws.send_json(
            {"type": "approval_response", "request_id": rec.request_id, "decision": "approve"}
        )
        err = ws.receive_json()
        # First frame on connect is the replayed approval_request with browser_approve_allowed=False
        if err["type"] in ("approval_request", "approval_required"):
            assert err["browser_approve_allowed"] is False
            err = ws.receive_json()
        assert err["type"] == "error"
        assert err["code"] == "RED_APPROVAL_MOBILE_FORBIDDEN"

    res_deny = client.post(
        f"/api/approvals/{rec.request_id}",
        headers={"X-Sushi-Client": "mobile"},
        json={"decision": "deny"},
    )
    assert res_deny.status_code == 200
    assert res_deny.json()["decision"] == "deny"


def test_start_tunnel_default_serve_points_qr_to_mobile_and_warns_funnel(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    """Default Tailscale Serve mode generates QR for https://<host>/m and warns against Funnel."""
    recorded_cmds: list[list[str]] = []

    def fake_which(name: str) -> str | None:
        return f"/usr/bin/{name}" if name == "tailscale" else None

    def fake_run(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        recorded_cmds.append(cmd)
        if cmd[1:] == ["status", "--json"]:
            return subprocess.CompletedProcess(
                cmd,
                0,
                stdout=json.dumps(
                    {
                        "BackendState": "Running",
                        "Self": {"DNSName": "desktop-6cj1f44.tail5469ba.ts.net."},
                    }
                ),
            )
        return subprocess.CompletedProcess(cmd, 0, stdout="")

    monkeypatch.setattr("start_tunnel.shutil.which", fake_which)
    monkeypatch.setattr("start_tunnel.subprocess.run", fake_run)
    env_file = tmp_path / ".env"
    env_file.write_text("SUSHI_MODE=local\n", encoding="utf-8")

    rc = tunnel_main(["--env-file", str(env_file)])
    assert rc == 0
    out = capsys.readouterr().out
    assert "https://desktop-6cj1f44.tail5469ba.ts.net/m" in out
    assert "Funnel" in out
    assert ["/usr/bin/tailscale", "serve", "--bg", "http://127.0.0.1:8090"] in recorded_cmds
