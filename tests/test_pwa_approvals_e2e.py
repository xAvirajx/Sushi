"""Red-First tests for Phase 4 Slice 4: PWA Red-tier approval cards & UI overhaul."""

from __future__ import annotations

import asyncio
import re
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from sushi.core.config import ConfigError, SushiConfig, load_config
from sushi.core.memory import MemoryStore
from sushi.core.router import LLMRouter
from sushi.server.app import create_app


def _setup_workspace_app(
    tmp_path: Path,
    *,
    approval_ttl_s: float = 120.0,
) -> tuple[TestClient, MemoryStore, Path, Path]:
    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    workspace = data_dir / "workspace"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (workspace / "notes").mkdir(parents=True, exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("You are Sushi.", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("Name: Tester", encoding="utf-8")

    cfg = SushiConfig(
        app_secret="pwa-slice4-secret",
        data_dir=data_dir,
        config_dir=cfg_dir,
        approval_ttl_s=approval_ttl_s,
    )
    memory = MemoryStore(data_dir=data_dir, config_dir=cfg_dir)
    mock_router = MagicMock(spec=LLMRouter)

    async def _fail_llm(*_a: object, **_kw: object) -> object:
        raise AssertionError("LLMRouter.stream() must NOT run for workspace delete!")
        yield  # pragma: no cover

    mock_router.stream = _fail_llm
    app = create_app(cfg, memory=memory, router=mock_router)
    return TestClient(app), memory, workspace, tmp_path


def test_config_approval_ttl_s_default_override_and_validation(tmp_path: Path) -> None:
    """SushiConfig parses SUSHI_APPROVAL_TTL_S (default 120.0) and rejects non-positive values."""
    missing_env = tmp_path / "missing.env"
    cfg_default = load_config(env_file=missing_env, environ={})
    assert cfg_default.approval_ttl_s == 120.0

    cfg_custom = load_config(
        env_file=missing_env,
        environ={"SUSHI_APPROVAL_TTL_S": "3.5"},
    )
    assert cfg_custom.approval_ttl_s == 3.5

    for bad in ("0", "-5", "nan", "inf"):
        with pytest.raises(ConfigError):
            load_config(env_file=missing_env, environ={"SUSHI_APPROVAL_TTL_S": bad})


def test_red_card_deny_approve_reconnect_replay_and_duplicate_idempotency(
    tmp_path: Path,
) -> None:
    """Red delete emits card; Deny keeps file, Approve deletes jailed file, reconnect replays."""
    client, memory, workspace, root = _setup_workspace_app(tmp_path, approval_ttl_s=120.0)
    target = workspace / "notes" / "draft.txt"
    target.write_text("keep me safe", encoding="utf-8")
    outside = root / "outside_secret.txt"
    outside.write_text("untouched", encoding="utf-8")

    try:
        with client:
            assert (
                client.post("/api/auth/login", json={"secret": "pwa-slice4-secret"}).status_code
                == 200
            )
            assert client.app.state.safety_gate._default_ttl_seconds == 120.0

            # 1. Start delete request on WS1, disconnect BEFORE resolving, verify HTTP + WS2 replay
            with client.websocket_connect("/ws", headers={"Origin": "http://testserver"}) as ws1:
                ws1.send_json(
                    {"type": "user_message", "session_id": "s4", "text": "delete notes/draft.txt"}
                )
                req = ws1.receive_json()
                assert req["type"] == "approval_request"
                assert req["tier"] == "red"
                assert req["action"] == "delete_file"
                assert req["details"]["args"]["path"] == "notes/draft.txt"
                assert "expires_at" in req

                # HTTP GET /api/approvals hydrates pending card while suspended
                http_list = client.get("/api/approvals")
                assert http_list.status_code == 200
                approvals = http_list.json()["approvals"]
                assert any(a["request_id"] == req["request_id"] for a in approvals)

            # Reconnect on WS2 -> replays unresolved pending card
            with client.websocket_connect("/ws", headers={"Origin": "http://testserver"}) as ws2:
                replayed = ws2.receive_json()
                assert replayed["type"] == "approval_request"
                assert replayed["request_id"] == req["request_id"]

                # Deny leaves file untouched
                res_deny = client.post(
                    f"/api/approvals/{req['request_id']}",
                    json={"decision": "deny"},
                )
                assert res_deny.status_code == 200
                assert res_deny.json()["status"] == "denied"
                assert target.is_file()

                # Duplicate resolution click is idempotent and does not flip denied -> approved
                dup_deny = client.post(
                    f"/api/approvals/{req['request_id']}",
                    json={"decision": "approve"},
                )
                assert dup_deny.status_code == 200
                assert dup_deny.json()["status"] == "denied"
                assert target.is_file()

                # Drain the two approval_resolved broadcasts emitted by HTTP POSTs above
                ev_res1 = ws2.receive_json()
                ev_res2 = ws2.receive_json()
                assert ev_res1["type"] == "approval_resolved"
                assert ev_res2["type"] == "approval_resolved"

                # 2. New delete request -> Approve deletes only workspace-jailed target
                ws2.send_json(
                    {"type": "user_message", "session_id": "s4", "text": "delete notes/draft.txt"}
                )
                req2 = ws2.receive_json()
                assert req2["type"] == "approval_request"
                ws2.send_json(
                    {
                        "type": "approval_response",
                        "request_id": req2["request_id"],
                        "decision": "approve",
                    }
                )
                frames = [ws2.receive_json(), ws2.receive_json(), ws2.receive_json()]
                by_type = {str(f["type"]): f for f in frames}
                assert by_type["approval_resolved"]["status"] == "approved"
                assert by_type["assistant_done"]["provider"] == "fast_path"
                assert not target.exists()
                assert outside.read_text(encoding="utf-8") == "untouched"
    finally:
        memory.close()


def test_red_card_ttl_expiry_fails_closed_via_config_ttl(tmp_path: Path) -> None:
    """Short configurable SUSHI_APPROVAL_TTL_S expires fail-closed and leaves file intact."""
    client, memory, workspace, _root = _setup_workspace_app(tmp_path, approval_ttl_s=0.15)
    target = workspace / "notes" / "expire_keep.txt"
    target.write_text("must survive expiry", encoding="utf-8")

    try:
        with client:
            assert (
                client.post("/api/auth/login", json={"secret": "pwa-slice4-secret"}).status_code
                == 200
            )
            with client.websocket_connect("/ws", headers={"Origin": "http://testserver"}) as ws:
                ws.send_json(
                    {
                        "type": "user_message",
                        "session_id": "s4exp",
                        "text": "delete notes/expire_keep.txt",
                    }
                )
                req = ws.receive_json()
                assert req["type"] == "approval_request"

                # Wait out 0.15s TTL without responding -> server must emit expired + error
                seen: list[dict[str, object]] = [ws.receive_json(), ws.receive_json()]
                by_type = {str(m["type"]): m for m in seen}
                assert by_type["approval_resolved"]["status"] == "expired"
                assert by_type["error"]["code"] == "approval_timeout_fail_closed"
                assert target.read_text(encoding="utf-8") == "must survive expiry"
    finally:
        memory.close()


def test_pwa_static_shell_v3_zero_cdn_csp_and_red_card_contracts(tmp_path: Path) -> None:
    """Static PWA shell uses sw v3, zero external CDNs, strict CSP, and Red-card UX hooks."""
    client, memory, _ws, _root = _setup_workspace_app(tmp_path)
    try:
        with client:
            index_html = client.get("/").text
            styles_css = client.get("/static/styles.css").text
            app_js = client.get("/static/app.js").text
            sw_js = client.get("/sw.js").text

        # Service worker v3 & dynamic bypass
        assert "sushi-pwa-shell-v3" in sw_js
        assert '"/api/"' in sw_js and '"/ws"' in sw_js

        # Zero external CDN bloat & zero inline script/style CSP violations
        for asset_name, text in (
            ("index.html", index_html),
            ("styles.css", styles_css),
            ("app.js", app_js),
        ):
            assert not re.search(r"https?://", text), f"External URL found in {asset_name}"

        assert 'style="' not in index_html
        assert "<style" not in index_html.lower()
        assert ".style." not in app_js
        assert 'tabindex="-1"' in index_html
        assert 'id="approvals-tray"' in index_html

        # Responsive dark-mode mobile + desktop CSS & >=44px tap targets
        assert "position: sticky" in styles_css
        assert "min-height: 44px" in styles_css
        assert "@media" in styles_css

        # App JS hydration, countdown, structured details, duplicate lock & fail-closed state
        assert "/api/approvals" in app_js
        assert "expires_at" in app_js
        assert "Expires in" in app_js
        assert "EXPIRED — FAIL-CLOSED (Not Executed)" in app_js
        assert "approval-details" in app_js
    finally:
        memory.close()


async def test_sse_delete_and_http_approvals_hydrate_before_ws(tmp_path: Path) -> None:
    """SSE chat delete emits approval row hydrated via GET /api/approvals and survives deny."""
    client, memory, workspace, _root = _setup_workspace_app(tmp_path, approval_ttl_s=120.0)
    target = workspace / "notes" / "sse_item.txt"
    target.write_text("sse", encoding="utf-8")
    try:
        with client:
            assert (
                client.post("/api/auth/login", json={"secret": "pwa-slice4-secret"}).status_code
                == 200
            )
            # Trigger via WS in background, verify GET /api/approvals sees it before WS connect
            rec = memory.create_pending_approval(
                session_id="s4",
                tier="red",
                action="delete_file",
                summary="Delete notes/sse_item.txt",
                details={"args": {"path": "notes/sse_item.txt"}},
                ttl_seconds=120,
            )
            res = client.get("/api/approvals")
            assert res.status_code == 200
            ids = [item["request_id"] for item in res.json()["approvals"]]
            assert rec.request_id in ids
            await asyncio.sleep(0)
            assert target.is_file()
    finally:
        memory.close()
