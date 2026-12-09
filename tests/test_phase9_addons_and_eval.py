"""Red-first tests for Phase 9 Slice 3: Opt-In Add-Ons & 3-Way Harness Eval."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from sushi.body.safety import SafetyGate, SafetyTier
from sushi.core.config import ConfigError, SushiConfig, SushiMode, load_config
from sushi.core.memory import MemoryStore
from sushi.relay.middleware import sign_origin_headers
from sushi.server.app import create_app


def _make_memory(tmp_path: Path) -> MemoryStore:
    cfg_dir = tmp_path / "cfg"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("You are Sushi.", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("Name: Tester", encoding="utf-8")
    return MemoryStore(data_dir=tmp_path / "data", config_dir=cfg_dir)


def test_addons_lazy_import_and_gestures_extra_zero_torch() -> None:
    """sushi.addons & sushi.core never load cv2/torch/mediapipe; [gestures] is optional."""
    pyproject_data = tomllib.loads(Path("pyproject.toml").read_text(encoding="utf-8"))
    base_deps = [d.lower() for d in pyproject_data["project"]["dependencies"]]
    assert not any("opencv" in d or "torch" in d or "mediapipe" in d for d in base_deps)

    opt_deps = pyproject_data["project"]["optional-dependencies"]
    assert "gestures" in opt_deps
    gestures_deps = [d.lower() for d in opt_deps["gestures"]]
    assert any("opencv-python-headless" in d for d in gestures_deps)
    assert not any("torch" in d or "mediapipe" in d for d in gestures_deps)

    probe = (
        "import sys; "
        "import sushi.core, sushi.addons, sushi.server.app; "
        "loaded = [m for m in ('cv2', 'torch', 'torchaudio', 'mediapipe') if m in sys.modules]; "
        "assert not loaded, f'Unexpected heavy imports: {loaded}'"
    )
    proc = subprocess.run(
        [sys.executable, "-c", probe],
        shell=False,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout


def test_split_shared_secret_alias_and_tailscale_ip_guard(tmp_path: Path) -> None:
    """SUSHI_SPLIT_SHARED_SECRET alias resolves and Tailscale/loopback IP check fails closed."""
    from sushi.addons.split_rpc import is_tailscale_or_loopback_ip

    cfg = load_config(
        env_file=tmp_path / "missing.env",
        environ={
            "SUSHI_MODE": "split",
            "SUSHI_SPLIT_SHARED_SECRET": "alias-split-secret-123",
        },
    )
    assert cfg.mode == SushiMode.SPLIT
    assert cfg.split_secret == "alias-split-secret-123"

    assert is_tailscale_or_loopback_ip("127.0.0.1") is True
    assert is_tailscale_or_loopback_ip("::1") is True
    assert is_tailscale_or_loopback_ip("100.64.0.1") is True
    assert is_tailscale_or_loopback_ip("100.127.255.254") is True
    assert is_tailscale_or_loopback_ip("fd7a:115c:a1e0::1") is True

    assert is_tailscale_or_loopback_ip("192.168.1.10") is False
    assert is_tailscale_or_loopback_ip("10.0.0.5") is False
    assert is_tailscale_or_loopback_ip("203.0.113.9") is False
    assert is_tailscale_or_loopback_ip("not-an-ip") is False


@pytest.mark.asyncio
async def test_split_rpc_endpoint_auth_safety_and_offline_outbox(tmp_path: Path) -> None:
    """POST /api/split/rpc enforces tailnet+HMAC auth, method allowlist, SafetyGate, & outbox."""
    from sushi.addons.split_rpc import (
        BodyToBrainFallback,
        SplitBodyClient,
        SplitBodyOfflineError,
        SplitOutboxFullError,
        SplitRpcMethod,
        SplitRpcRequest,
        verify_split_rpc_auth,
    )

    mem = _make_memory(tmp_path)
    gate = SafetyGate(mem, default_ttl_seconds=0.25)
    now_box = [1_700_000_000.0]
    cfg = SushiConfig(
        mode=SushiMode.SPLIT,
        app_secret="split-app-secret-123",
        split_secret="split-shared-secret-999",
        split_body_url="https://win-body.tailnet.ts.net",
        data_dir=tmp_path / "data",
        config_dir=tmp_path / "cfg",
    )

    # Direct auth unit checks: non-tailnet peer & stale replay rejected
    raw_payload = json.dumps(
        {
            "request_id": "req-1",
            "method": "fast_path",
            "params": {"text": "current time"},
            "idempotency_key": "idem-1",
        }
    ).encode("utf-8")
    valid_hdrs = sign_origin_headers(
        cfg.split_secret,
        "POST",
        "/api/split/rpc",
        raw_payload,
        timestamp=int(now_box[0]),
    )
    ok_peer, _ = verify_split_rpc_auth(
        peer_ip="100.100.10.5",
        split_secret=cfg.split_secret,
        method="POST",
        path_and_query="/api/split/rpc",
        body=raw_payload,
        headers=valid_hdrs,
        now=now_box[0],
    )
    assert ok_peer is True

    bad_peer, reason_peer = verify_split_rpc_auth(
        peer_ip="203.0.113.55",
        split_secret=cfg.split_secret,
        method="POST",
        path_and_query="/api/split/rpc",
        body=raw_payload,
        headers=valid_hdrs,
        now=now_box[0],
    )
    assert bad_peer is False
    assert "tailscale" in reason_peer.lower() or "peer" in reason_peer.lower()

    stale_hdrs = sign_origin_headers(
        cfg.split_secret,
        "POST",
        "/api/split/rpc",
        raw_payload,
        timestamp=int(now_box[0]) - 120,
    )
    bad_replay, _ = verify_split_rpc_auth(
        peer_ip="100.100.10.5",
        split_secret=cfg.split_secret,
        method="POST",
        path_and_query="/api/split/rpc",
        body=raw_payload,
        headers=stale_hdrs,
        now=now_box[0],
    )
    assert bad_replay is False

    # HTTP route checks via FastAPI TestClient
    app = create_app(
        cfg,
        memory=mem,
        safety_gate=gate,
        clock=lambda: now_box[0],
    )
    with TestClient(app) as client:
        # 1. Missing HMAC rejected
        unauth = client.post("/api/split/rpc", content=raw_payload)
        assert unauth.status_code in {401, 403}

        # 2. Tampered HMAC rejected
        tampered_hdrs = dict(valid_hdrs)
        tampered_hdrs["X-Sushi-Origin-Signature"] = "0" * 64
        bad_sig = client.post("/api/split/rpc", content=raw_payload, headers=tampered_hdrs)
        assert bad_sig.status_code in {401, 403}

        # 3. Non-allowlisted method rejected
        bad_method_bytes = json.dumps(
            {
                "request_id": "req-bad",
                "method": "arbitrary_shell",
                "params": {},
                "idempotency_key": "idem-bad",
            }
        ).encode("utf-8")
        bad_method_hdrs = sign_origin_headers(
            cfg.split_secret,
            "POST",
            "/api/split/rpc",
            bad_method_bytes,
            timestamp=int(now_box[0]),
        )
        bad_method = client.post(
            "/api/split/rpc", content=bad_method_bytes, headers=bad_method_hdrs
        )
        assert bad_method.status_code == 403
        assert "SPLIT_METHOD_FORBIDDEN" in bad_method.text

        # 4. Valid fast_path GREEN RPC succeeds
        good = client.post("/api/split/rpc", content=raw_payload, headers=valid_hdrs)
        assert good.status_code == 200
        body = good.json()
        assert body["ok"] is True
        assert body["safety_tier"] == "green"

        # 5. Red-tier RPC fails closed on SafetyGate timeout
        red_bytes = json.dumps(
            {
                "request_id": "req-red",
                "method": "os_exec",
                "params": {"action": "run_shell", "command": "echo hi"},
                "idempotency_key": "idem-red",
            }
        ).encode("utf-8")
        red_hdrs = sign_origin_headers(
            cfg.split_secret,
            "POST",
            "/api/split/rpc",
            red_bytes,
            timestamp=int(now_box[0]),
        )
        red_resp = client.post("/api/split/rpc", content=red_bytes, headers=red_hdrs)
        assert red_resp.status_code == 200
        red_data = red_resp.json()
        assert red_data["ok"] is False
        assert red_data["safety_tier"] == "red"
        assert red_data["error_code"] == "APPROVAL_TIMEOUT_FAIL_CLOSED"

    # Offline Brain -> Body outbox fallback & Body -> Brain local fallback
    async def offline_handler(_req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("Body sleeping")

    offline_http = httpx.AsyncClient(transport=httpx.MockTransport(offline_handler))
    split_client = SplitBodyClient(
        body_url=cfg.split_body_url,
        split_secret=cfg.split_secret,
        memory=mem,
        http_client=offline_http,
    )
    try:
        # RED command rejected immediately when body sleeps
        with pytest.raises(SplitBodyOfflineError):
            await split_client.call_or_queue(
                SplitRpcRequest(
                    request_id="req-off-red",
                    method=SplitRpcMethod.OS_EXEC,
                    params={"action": "delete_file", "path": "foo.txt"},
                    idempotency_key="idem-off-red",
                ),
                safety_tier=SafetyTier.RED,
            )

        # GREEN/YELLOW queued in split_outbox (capped at 50)
        for idx in range(50):
            queued_resp = await split_client.call_or_queue(
                SplitRpcRequest(
                    request_id=f"req-q-{idx}",
                    method=SplitRpcMethod.FAST_PATH,
                    params={"text": "current time"},
                    idempotency_key=f"idem-q-{idx}",
                ),
                safety_tier=SafetyTier.GREEN,
            )
            assert queued_resp.ok is True
            assert queued_resp.result["queued"] is True

        # Idempotent duplicate does not overflow cap
        dup_resp = await split_client.call_or_queue(
            SplitRpcRequest(
                request_id="req-q-0",
                method=SplitRpcMethod.FAST_PATH,
                params={"text": "current time"},
                idempotency_key="idem-q-0",
            ),
            safety_tier=SafetyTier.GREEN,
        )
        assert dup_resp.result["queued"] is True

        with pytest.raises(SplitOutboxFullError):
            await split_client.call_or_queue(
                SplitRpcRequest(
                    request_id="req-q-50",
                    method=SplitRpcMethod.FAST_PATH,
                    params={"text": "current time"},
                    idempotency_key="idem-q-50",
                ),
                safety_tier=SafetyTier.GREEN,
            )

        # Body -> Brain fallback returns SushiMode.LOCAL when Brain unreachable
        fallback = BodyToBrainFallback(
            brain_url="https://brain.tailnet.ts.net",
            http_client=offline_http,
        )
        assert await fallback.effective_mode(SushiMode.SPLIT) == SushiMode.LOCAL
    finally:
        await offline_http.aclose()

    # Wake drain replays queued items when Body comes back online
    replayed_ids: list[str] = []

    async def online_handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/api/health":
            return httpx.Response(200, json={"status": "ok"})
        payload = json.loads(req.content.decode("utf-8"))
        replayed_ids.append(payload["request_id"])
        return httpx.Response(
            200,
            json={"ok": True, "request_id": payload["request_id"], "result": {"ok": True}},
        )

    online_http = httpx.AsyncClient(transport=httpx.MockTransport(online_handler))
    split_client_online = SplitBodyClient(
        body_url=cfg.split_body_url,
        split_secret=cfg.split_secret,
        memory=mem,
        http_client=online_http,
    )
    try:
        drained = await split_client_online.drain_outbox()
        assert drained == 50
        assert len(replayed_ids) == 50
        assert mem.list_pending_split_outbox() == []
    finally:
        await online_http.aclose()
        gate.close()
        mem.close()

    # deploy/split/ artifacts check
    for rel in (
        "deploy/split/sushi-brain.service",
        "deploy/split/n8n-pruned.env.example",
        "deploy/split/Caddyfile",
        "deploy/split/README.md",
    ):
        assert Path(rel).is_file(), f"Missing {rel}"
    service_txt = Path("deploy/split/sushi-brain.service").read_text(encoding="utf-8")
    assert "MemoryMax=500M" in service_txt
    assert "SUSHI_MODE=split" in service_txt


@pytest.mark.asyncio
async def test_memory_prune_old_records_retention(tmp_path: Path) -> None:
    """MemoryStore.prune_old_records() deletes aged episodic rows while keeping recent rows."""
    mem = _make_memory(tmp_path)
    try:
        mem.add_message("s1", "user", "old-turn")
        with mem._lock:
            mem._conn.execute(
                "UPDATE messages SET created_at = '2020-01-01T00:00:00+00:00'"
            )
            mem._conn.commit()
        mem.add_message("s1", "user", "fresh-turn")
        deleted = mem.prune_old_records(retention_days=30)
        assert deleted >= 1
        rows = mem.recall("turn", limit=10)
        assert len(rows) == 1
        assert rows[0].content == "fresh-turn"
    finally:
        mem.close()


@pytest.mark.asyncio
async def test_whatsapp_routes_1_and_2_hmac_allowlist_dedup_and_red_buttons(
    tmp_path: Path,
) -> None:
    """WhatsApp Route 1 redacts non-E2E outbound text; Route 2 verifies raw HMAC & Red buttons."""
    from sushi.addons.whatsapp import (
        AgentPlatformWhatsAppTransport,
        MetaCloudApiTransport,
        verify_meta_webhook_signature,
    )

    # Zero Baileys check
    wa_src = Path("src/sushi/addons/whatsapp.py").read_text(encoding="utf-8").lower()
    assert "baileys" not in wa_src

    mem = _make_memory(tmp_path)
    gate = SafetyGate(mem, default_ttl_seconds=2.0)

    # Route 1: AgentPlatform outbound long-poll + secret redaction guard
    sent_payloads: list[dict[str, Any]] = []

    async def route1_handler(req: httpx.Request) -> httpx.Response:
        if req.method == "GET":
            return httpx.Response(
                200,
                json={
                    "events": [
                        {
                            "message_id": "ap-msg-1",
                            "from": "+919876543210",
                            "text": "status",
                        }
                    ]
                },
            )
        sent_payloads.append(json.loads(req.content.decode("utf-8")))
        return httpx.Response(200, json={"message_id": "ap-out-1"})

    r1_http = httpx.AsyncClient(transport=httpx.MockTransport(route1_handler))
    cfg = SushiConfig(
        mode=SushiMode.HYBRID,
        app_secret="wa-app-secret-123",
        relay_secret="wa-relay-secret-123",
        gemini_api_key="AIzaSyFakeGeminiKeyForRedactionTest123",
        whatsapp_enabled=True,
        whatsapp_route="auto",
        whatsapp_agent_platform_url="https://agent-platform.example",
        whatsapp_agent_platform_token="ap-token-xyz",
        whatsapp_cloud_access_token="meta-perm-token-123",
        whatsapp_phone_number_id="1234567890",
        whatsapp_verify_token="meta-verify-tok",
        whatsapp_app_secret="meta-app-secret-xyz",
        whatsapp_allowed_numbers="+919876543210",
        data_dir=tmp_path / "data",
        config_dir=tmp_path / "cfg",
    )
    r1 = AgentPlatformWhatsAppTransport(config=cfg, http_client=r1_http)
    try:
        events = await r1.poll_outbound()
        assert len(events) == 1
        assert events[0].from_e164 == "+919876543210"
        await r1.send_text(
            "+919876543210",
            "Leak check AIzaSyFakeGeminiKeyForRedactionTest123 and wa-app-secret-123",
        )
        assert len(sent_payloads) == 1
        assert "AIzaSy" not in sent_payloads[0]["text"]
        assert "wa-app-secret-123" not in sent_payloads[0]["text"]
        assert "[REDACTED]" in sent_payloads[0]["text"]
    finally:
        await r1_http.aclose()

    # Route 2: Meta Cloud API raw-byte HMAC + webhook challenge + Red [Approve]/[Deny] buttons
    meta_outbound: list[dict[str, Any]] = []

    async def meta_handler(req: httpx.Request) -> httpx.Response:
        meta_outbound.append(json.loads(req.content.decode("utf-8")))
        return httpx.Response(200, json={"messages": [{"id": "wamid.out.1"}]})

    meta_http = httpx.AsyncClient(transport=httpx.MockTransport(meta_handler))
    meta_tx = MetaCloudApiTransport(config=cfg, http_client=meta_http)
    await meta_tx.send_approval_buttons("+919876543210", "req-meta-1", "Delete old draft?")
    assert meta_outbound[0]["interactive"]["action"]["buttons"][0]["reply"]["id"] == (
        "approve:req-meta-1"
    )
    assert meta_outbound[0]["interactive"]["action"]["buttons"][1]["reply"]["id"] == (
        "deny:req-meta-1"
    )
    await meta_http.aclose()

    def _sign_meta(raw: bytes) -> str:
        sig = hmac.new(cfg.whatsapp_app_secret.encode("utf-8"), raw, hashlib.sha256).hexdigest()
        return f"sha256={sig}"

    cfg_webhook = SushiConfig(
        mode=SushiMode.HYBRID,
        app_secret="wa-app-secret-123",
        relay_secret="wa-relay-secret-123",
        whatsapp_enabled=True,
        whatsapp_route="cloud_api",
        whatsapp_cloud_access_token="meta-perm-token-123",
        whatsapp_phone_number_id="1234567890",
        whatsapp_verify_token="meta-verify-tok",
        whatsapp_app_secret="meta-app-secret-xyz",
        whatsapp_allowed_numbers="+919876543210",
        data_dir=tmp_path / "data",
        config_dir=tmp_path / "cfg",
    )
    app = create_app(cfg_webhook, memory=mem, safety_gate=gate)
    with TestClient(app) as client:
        # FastAPI webhook verification + replay dedup + approval binding
        pending = mem.create_pending_approval(
            session_id="default",
            tier="red",
            action="delete_file",
            summary="Delete test file",
            details={"path": "tmp.txt"},
            ttl_seconds=120.0,
        )
        # GET verify challenge
        ok_chal = client.get(
            "/api/webhooks/whatsapp",
            params={
                "hub.mode": "subscribe",
                "hub.verify_token": "meta-verify-tok",
                "hub.challenge": "987654",
            },
        )
        assert ok_chal.status_code == 200
        assert ok_chal.text == "987654"

        bad_chal = client.get(
            "/api/webhooks/whatsapp",
            params={
                "hub.mode": "subscribe",
                "hub.verify_token": "wrong-tok",
                "hub.challenge": "987654",
            },
        )
        assert bad_chal.status_code == 403

        # Tampered raw-byte X-Hub-Signature-256 rejected BEFORE JSON parse
        malformed_raw = b"{not-json"
        bad_sig_resp = client.post(
            "/api/webhooks/whatsapp",
            content=malformed_raw,
            headers={"X-Hub-Signature-256": "sha256=" + "0" * 64},
        )
        assert bad_sig_resp.status_code == 403

        # Unauthorized E.164 sender ignored/rejected
        unallowed_payload = json.dumps(
            {
                "entry": [
                    {
                        "changes": [
                            {
                                "value": {
                                    "messages": [
                                        {
                                            "id": "wamid.evil.1",
                                            "from": "911111111111",
                                            "type": "interactive",
                                            "interactive": {
                                                "button_reply": {
                                                    "id": f"approve:{pending.request_id}"
                                                }
                                            },
                                        }
                                    ]
                                }
                            }
                        ]
                    }
                ]
            }
        ).encode("utf-8")
        unallowed_resp = client.post(
            "/api/webhooks/whatsapp",
            content=unallowed_payload,
            headers={"X-Hub-Signature-256": _sign_meta(unallowed_payload)},
        )
        assert unallowed_resp.status_code == 403
        assert any(
            a.request_id == pending.request_id and a.status == "pending"
            for a in mem.list_pending_approvals()
        )

        # Allowlisted interactive [Approve] resolves pending_approval & deduplicates wamid
        valid_payload = json.dumps(
            {
                "entry": [
                    {
                        "changes": [
                            {
                                "value": {
                                    "messages": [
                                        {
                                            "id": "wamid.ok.1",
                                            "from": "919876543210",
                                            "type": "interactive",
                                            "interactive": {
                                                "button_reply": {
                                                    "id": f"approve:{pending.request_id}"
                                                }
                                            },
                                        }
                                    ]
                                }
                            }
                        ]
                    }
                ]
            }
        ).encode("utf-8")
        ok_resp = client.post(
            "/api/webhooks/whatsapp",
            content=valid_payload,
            headers={"X-Hub-Signature-256": _sign_meta(valid_payload)},
        )
        assert ok_resp.status_code == 200
        assert ok_resp.json()["processed"] == 1
        assert not any(a.request_id == pending.request_id for a in mem.list_pending_approvals())
        assert mem.count_approvals(status="approved") == 1

        dup_resp = client.post(
            "/api/webhooks/whatsapp",
            content=valid_payload,
            headers={"X-Hub-Signature-256": _sign_meta(valid_payload)},
        )
        assert dup_resp.status_code == 200
        assert dup_resp.json()["deduplicated"] == 1

    assert verify_meta_webhook_signature(
        b"abc", _sign_meta(b"abc"), app_secret="meta-app-secret-xyz"
    )
    gate.close()
    mem.close()


@pytest.mark.asyncio
async def test_webcam_gestures_opt_in_180s_shutoff_debounce_and_privacy_pause(
    tmp_path: Path,
) -> None:
    """Webcam gestures require trigger, clamp FPS <= 10, pause on privacy, & auto-shutoff."""
    from sushi.addons.webcam_gestures import (
        GestureDependencyMissingError,
        GestureType,
        WebcamGestureController,
    )
    from sushi.body.user_control import UserControlEvent
    from sushi.voice.audio_bus import BargeInEvent

    # Config rejects > 180s gesture timeout
    with pytest.raises(ConfigError, match="SUSHI_GESTURES_MAX_DURATION_S"):
        SushiConfig(gestures_max_duration_s=181.0).validate()

    mem = _make_memory(tmp_path)
    gate = SafetyGate(mem, default_ttl_seconds=1.0)
    barge_events: list[BargeInEvent] = []
    scroll_events: list[str] = []
    cleanup_calls: list[str] = []

    class FakeWorkerProc:
        def __init__(self) -> None:
            self.pid = 99999
            self.returncode: int | None = None
            self._lines = asyncio.Queue[bytes]()
            self._lines.put_nowait(json.dumps({"gesture": "OPEN_PALM"}).encode() + b"\n")
            pinch_line = json.dumps({"gesture": "PINCH", "direction": "scroll_down"}).encode()
            self._lines.put_nowait(pinch_line + b"\n")
            self._lines.put_nowait(pinch_line + b"\n")

        @property
        def stdout(self) -> Any:
            return self

        async def readline(self) -> bytes:
            try:
                return await asyncio.wait_for(self._lines.get(), timeout=0.05)
            except TimeoutError:
                if self.returncode is not None:
                    return b""
                await asyncio.sleep(0.02)
                return b"" if self.returncode is not None else b"\n"

        async def wait(self) -> int:
            if self.returncode is None:
                self.returncode = 0
            return self.returncode

        def terminate(self) -> None:
            self.returncode = 0

        def kill(self) -> None:
            self.returncode = -9

    fake_proc = FakeWorkerProc()
    fg_title_box = ["Visual Studio Code"]

    controller = WebcamGestureController(
        config=SushiConfig(
            gestures_enabled=True,
            gestures_fps=9.0,
            gestures_max_duration_s=180.0,
        ),
        safety_gate=gate,
        on_barge_in=lambda ev: barge_events.append(ev),
        on_scroll=lambda g: scroll_events.append(g.value),
        foreground_title_fn=lambda: fg_title_box[0],
        has_cv2_fn=lambda: True,
        spawn_worker_fn=lambda _cmd, _env: fake_proc,  # type: ignore[arg-type, return-value]
        kill_tree_fn=lambda _pid: cleanup_calls.append("killed"),
        scroll_debounce_s=0.4,
    )

    # Requires explicit voice/command trigger
    with pytest.raises(ValueError, match="trigger_source"):
        await controller.start(trigger_source="background_auto")

    # Missing cv2 dependency fails cleanly with GESTURE_DEPENDENCY_MISSING
    missing_ctrl = WebcamGestureController(
        config=SushiConfig(gestures_enabled=True),
        safety_gate=gate,
        has_cv2_fn=lambda: False,
    )
    with pytest.raises(GestureDependencyMissingError, match="GESTURE_DEPENDENCY_MISSING"):
        await missing_ctrl.start(trigger_source="voice")

    # Start explicitly and auto-shutoff on short timer (verifying 180s timer mechanism)
    await controller.start(trigger_source="voice", timeout_s=0.25)
    assert controller.is_active is True
    await asyncio.sleep(0.45)
    assert controller.is_active is False
    assert cleanup_calls, "Expected deterministic worker cleanup on auto-shutoff"
    assert any(ev.reason == "gesture_stop" for ev in barge_events)
    assert scroll_events == ["scroll_down"]  # second PINCH within 400ms debounced

    # Sensitive window & USER_CONTROL auto-pause YELLOW scroll
    scroll_events.clear()
    fg_title_box[0] = "1Password — Vault"
    await controller.handle_worker_event({"gesture": "PINCH", "direction": "scroll_up"})
    assert scroll_events == []

    fg_title_box[0] = "Notepad"
    gate.record_user_control(UserControlEvent(reason="escape", delta_px=0.0, timestamp=1.0))
    await controller.handle_worker_event({"gesture": GestureType.SCROLL_UP.value})
    assert scroll_events == []

    gate.close()
    mem.close()


def test_eval_3way_race_dry_run_ergo_opt_in_and_worktree_cleanup(tmp_path: Path) -> None:
    """3-way eval defaults to $0 dry-run, blocks Ergo unless opted in, and removes worktrees."""
    from scripts.eval_3way_race import (
        ErgoOptInRequiredError,
        build_race_plan,
        run_3way_race,
    )

    manifest_path = Path("prompts/eval/example_race_manifest.json")
    assert manifest_path.is_file()

    # Create a tiny temporary git repo to exercise real worktree create + unconditional cleanup
    repo = tmp_path / "repo"
    repo.mkdir()
    for cmd in (
        ["git", "-C", str(repo), "init"],
        ["git", "-C", str(repo), "config", "user.email", "test@example.com"],
        ["git", "-C", str(repo), "config", "user.name", "Test"],
    ):
        subprocess.run(cmd, shell=False, check=True, capture_output=True)
    (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
    (repo / "lessons.md").write_text("# Lessons\n", encoding="utf-8")
    subprocess.run(
        ["git", "-C", str(repo), "add", "."],
        shell=False,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "-C", str(repo), "commit", "-m", "init"],
        shell=False,
        check=True,
        capture_output=True,
    )

    cfg_default = SushiConfig()
    # Ergo refused unless explicitly opted in
    with pytest.raises(ErgoOptInRequiredError):
        build_race_plan(cfg_default, allow_paid_ergo=True)

    with pytest.raises(ErgoOptInRequiredError):
        build_race_plan(
            SushiConfig(bedrock_enabled=True, aws_bearer_token_bedrock="tok-123"),
            allow_paid_ergo=False,
        )

    plan = build_race_plan(cfg_default, allow_paid_ergo=False)
    assert plan == ["agy", "claude"]

    ergo_cfg = SushiConfig(
        bedrock_enabled=True,
        aws_bearer_token_bedrock="tok-123",
        ergo_model="global.amazon.ergo-1.0",
        ergo_reasoning_effort="low",
        ergo_max_tokens=32_768,
        bedrock_daily_usd_cap=1.0,
    )
    assert build_race_plan(ergo_cfg, allow_paid_ergo=True) == ["agy", "claude", "ergo"]

    # Run dry-run race with a simulated competitor failure to verify try/finally worktree removal
    seen_competitors: list[str] = []

    def fake_runner(competitor: str, worktree_dir: Path, _prompt: str) -> tuple[int, str, str]:
        seen_competitors.append(competitor)
        if competitor == "claude":
            raise RuntimeError("Simulated claude crash")
        return (0, "ok", "")

    report = run_3way_race(
        repo_root=repo,
        manifest_path=manifest_path,
        config=cfg_default,
        dry_run=True,
        allow_paid_ergo=False,
        write_lessons=True,
        competitor_runner=fake_runner,
        verify_runner=lambda _cmd, _cwd: (0, "verified", ""),
    )
    assert seen_competitors == ["agy", "claude"]
    assert report["dry_run"] is True
    assert not (repo / ".sushi" / "worktrees").exists()
    eval_logs = list((repo / ".sushi" / "eval_logs").glob("*.json"))
    assert len(eval_logs) == 1
    assert "agy" in (repo / "lessons.md").read_text(encoding="utf-8")
