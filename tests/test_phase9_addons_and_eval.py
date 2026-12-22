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
    for unit_path in (
        Path("deploy/byo-linux/sushi.service"),
        Path("deploy/split/sushi-brain.service"),
    ):
        unit_txt = unit_path.read_text(encoding="utf-8")
        assert "ProtectSystem=strict" in unit_txt
        rw_lines = [ln for ln in unit_txt.splitlines() if ln.startswith("ReadWritePaths=")]
        assert len(rw_lines) == 1
        assert "/opt/sushi/data" in rw_lines[0]
        assert "/opt/sushi/skills/learned" in rw_lines[0]
        assert "/opt/sushi/skills-lock.json" in rw_lines[0]
    service_txt = Path("deploy/split/sushi-brain.service").read_text(encoding="utf-8")
    assert "MemoryHigh=1024M" in service_txt
    assert "MemoryMax=1536M" in service_txt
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


def test_gesture_worker_motion_classification_and_loop(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """gesture_worker classifies OPEN_PALM/PINCH motion, releases camera, & handles missing cv2."""
    from types import ModuleType

    import numpy as np

    from sushi.addons.gesture_worker import classify_motion_delta, main, run_gesture_loop

    # 1. Motion classification unit checks
    assert classify_motion_delta(np.zeros((10, 10)), np.zeros((8, 8))) is None
    assert classify_motion_delta(np.zeros((10, 10)), np.zeros((10, 10))) is None
    assert classify_motion_delta(
        np.zeros((20, 20), dtype=np.uint8),
        np.full((20, 20), 200, dtype=np.uint8),
    ) == ("OPEN_PALM", "stop")

    prev_g = np.zeros((60, 60), dtype=np.uint8)
    prev_g[40:55, 20:40] = 220
    curr_up = np.zeros((60, 60), dtype=np.uint8)
    curr_up[10:25, 20:40] = 220
    assert classify_motion_delta(prev_g, curr_up) == ("PINCH", "scroll_up")

    curr_dn = np.zeros((60, 60), dtype=np.uint8)
    curr_dn[45:58, 20:40] = 220
    prev_top = np.zeros((60, 60), dtype=np.uint8)
    prev_top[10:25, 20:40] = 220
    assert classify_motion_delta(prev_top, curr_dn) == ("PINCH", "scroll_down")

    # 2. Fake cv2 module covering closed camera, active frame loop, and release
    released: list[bool] = []
    frames = [
        np.zeros((240, 320, 3), dtype=np.uint8),
        np.full((240, 320, 3), 240, dtype=np.uint8),
    ]
    opened_flag = [False]

    class _FakeCap:
        def __init__(self, _idx: int, _backend: int) -> None:
            self._idx = 0

        def isOpened(self) -> bool:
            return opened_flag[0]

        def set(self, _prop: int, _val: float) -> bool:
            return True

        def read(self) -> tuple[bool, Any]:
            if self._idx >= len(frames):
                return (False, None)
            f = frames[self._idx].copy()
            self._idx += 1
            return (True, f)

        def release(self) -> None:
            released.append(True)

    fake_cv2 = ModuleType("cv2")
    fake_cv2.CAP_DSHOW = 700  # type: ignore[attr-defined]
    fake_cv2.CAP_ANY = 0  # type: ignore[attr-defined]
    fake_cv2.CAP_PROP_FRAME_WIDTH = 3  # type: ignore[attr-defined]
    fake_cv2.CAP_PROP_FRAME_HEIGHT = 4  # type: ignore[attr-defined]
    fake_cv2.CAP_PROP_FPS = 5  # type: ignore[attr-defined]
    fake_cv2.COLOR_BGR2GRAY = 6  # type: ignore[attr-defined]
    fake_cv2.VideoCapture = _FakeCap  # type: ignore[attr-defined]
    fake_cv2.resize = lambda f, _sz: f  # type: ignore[attr-defined]
    fake_cv2.cvtColor = lambda f, _code: f[:, :, 0]  # type: ignore[attr-defined]

    with monkeypatch.context() as m:
        m.setitem(sys.modules, "cv2", fake_cv2)
        assert run_gesture_loop(camera_index=0, fps=9.0, max_duration_s=1.0) == 3
        opened_flag[0] = True
        assert main(["--camera-index", "0", "--fps", "9.0", "--max-duration-s", "1.0"]) == 0
        out = capsys.readouterr().out
        assert "OPEN_PALM" in out
        assert len(released) >= 2

    # 3. Missing cv2 returns exit code 2
    import builtins

    real_import = builtins.__import__

    def _no_cv2(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "cv2":
            raise ImportError("no cv2")
        return real_import(name, *args, **kwargs)

    with monkeypatch.context() as m:
        m.delitem(sys.modules, "cv2", raising=False)
        m.setattr(builtins, "__import__", _no_cv2)
        assert run_gesture_loop() == 2


@pytest.mark.asyncio
async def test_addons_edge_branches_split_whatsapp_gestures_and_inbox(
    tmp_path: Path,
) -> None:
    """Exercise remaining branches in addons/* and inbox/transports.py."""
    import email
    import imaplib
    from email.message import EmailMessage

    import sushi.addons as addons_pkg
    from sushi.addons.split_rpc import (
        BodyToBrainFallback,
        SplitBodyClient,
        SplitRpcDispatcher,
        SplitRpcMethod,
        SplitRpcRequest,
    )
    from sushi.addons.webcam_gestures import GestureError, GestureType, WebcamGestureController
    from sushi.addons.whatsapp import (
        AgentPlatformWhatsAppTransport,
        MetaCloudApiTransport,
        WhatsAppRouteUnavailableError,
        WhatsAppSenderForbiddenError,
        WhatsAppService,
        extract_meta_webhook_events,
        verify_meta_webhook_signature,
    )
    from sushi.inbox.transports import (
        ImapSmtpInboxBackend,
        InboxAuthFailedError,
        InboxUnconfiguredError,
        MailgunInboxBackend,
    )

    assert addons_pkg.SplitRpcMethod is SplitRpcMethod
    with pytest.raises(AttributeError):
        _ = addons_pkg.NonExistentAddonSymbol  # type: ignore[attr-defined]

    mem = _make_memory(tmp_path)
    gate = SafetyGate(mem, default_ttl_seconds=0.5)
    cfg = SushiConfig(
        mode=SushiMode.SPLIT,
        app_secret="edge-app-secret-123",
        split_secret="edge-split-secret-123",
        split_body_url="https://body.tailnet.ts.net",
        inbox_email="agent@example.com",
        mailgun_api_key="mg-key-123",
        mailgun_domain="mg.example.com",
        whatsapp_enabled=True,
        whatsapp_route="agent_platform",
        whatsapp_agent_platform_url="https://ap.example.com",
        whatsapp_agent_platform_token="ap-tok-123",
        whatsapp_cloud_access_token="meta-tok-123",
        whatsapp_phone_number_id="999",
        whatsapp_allowed_numbers="+919876543210",
        gestures_enabled=False,
        data_dir=tmp_path / "data",
        config_dir=tmp_path / "cfg",
    )

    # SplitRpcDispatcher: HEALTH, APPROVAL_POLL, custom BROWSER_ACTION
    mem.create_pending_approval(
        session_id="default",
        tier="red",
        action="delete_file",
        summary="Test",
        details={},
    )
    dispatcher = SplitRpcDispatcher(
        memory=mem,
        safety_gate=gate,
        handlers={
            SplitRpcMethod.BROWSER_ACTION: lambda req: asyncio.sleep(
                0, result={"url": req.params.get("url")}
            )
        },
    )
    h_resp = await dispatcher.dispatch(
        SplitRpcRequest(request_id="r-h", method=SplitRpcMethod.HEALTH, idempotency_key="k-h")
    )
    assert h_resp.ok is True
    p_resp = await dispatcher.dispatch(
        SplitRpcRequest(
            request_id="r-p", method=SplitRpcMethod.APPROVAL_POLL, idempotency_key="k-p"
        )
    )
    assert len(p_resp.result["approvals"]) == 1
    b_resp = await dispatcher.dispatch(
        SplitRpcRequest(
            request_id="r-b",
            method=SplitRpcMethod.BROWSER_ACTION,
            params={"action": "page_info", "url": "https://example.com"},
            idempotency_key="k-b",
        )
    )
    assert b_resp.ok is True
    assert b_resp.result["url"] == "https://example.com"

    # SplitBodyClient online + empty URL + BodyToBrainFallback LOCAL mode
    empty_client = SplitBodyClient(body_url="", split_secret="", memory=mem)
    assert await empty_client.probe_health() is False
    await empty_client.aclose()
    fb = BodyToBrainFallback(brain_url="")
    assert await fb.effective_mode(SushiMode.LOCAL) == SushiMode.LOCAL
    await fb.aclose()

    # WhatsApp edge branches: Route 1 unconfigured/forbidden, buttons, Route 2 text, Service poll
    assert verify_meta_webhook_signature(b"a", "badprefix", app_secret="sec") is False
    assert verify_meta_webhook_signature(b"a", "sha256=short", app_secret="sec") is False
    text_events = extract_meta_webhook_events(
        {
            "entry": [
                {
                    "changes": [
                        {
                            "value": {
                                "messages": [
                                    {
                                        "id": "wamid.txt.1",
                                        "from": "+919876543210",
                                        "type": "text",
                                        "text": {"body": "hello"},
                                    }
                                ]
                            }
                        }
                    ]
                }
            ]
        }
    )
    assert text_events[0].text == "hello"

    unconf_ap = AgentPlatformWhatsAppTransport(config=SushiConfig())
    with pytest.raises(WhatsAppRouteUnavailableError):
        await unconf_ap.poll_outbound()
    with pytest.raises(WhatsAppRouteUnavailableError):
        await unconf_ap.send_text("+919876543210", "hi")
    await unconf_ap.aclose()

    seen_ap: list[dict[str, Any]] = []
    poll_count = [0]

    async def ap_handler(req: httpx.Request) -> httpx.Response:
        if req.method == "GET":
            poll_count[0] += 1
            if poll_count[0] == 1:
                return httpx.Response(
                    200,
                    json={
                        "events": [
                            {
                                "message_id": "ap-poll-1",
                                "from": "+919876543210",
                                "text": "ping",
                            }
                        ]
                    },
                )
            return httpx.Response(200, json={"events": []})
        seen_ap.append(json.loads(req.content.decode("utf-8")))
        return httpx.Response(200, json={"message_id": "ap-btn-1"})

    ap_http = httpx.AsyncClient(transport=httpx.MockTransport(ap_handler))
    ap_tx = AgentPlatformWhatsAppTransport(config=cfg, http_client=ap_http)
    with pytest.raises(WhatsAppSenderForbiddenError):
        await ap_tx.send_text("+910000000000", "nope")
    btn_id = await ap_tx.send_approval_buttons("+919876543210", "req-ap-1", "Confirm?")
    assert btn_id == "ap-btn-1"
    assert seen_ap[0]["buttons"][0]["id"] == "approve:req-ap-1"

    inbound_texts: list[str] = []
    wa_svc = WhatsAppService(
        config=cfg,
        memory=mem,
        transport=ap_tx,
        on_inbound_text=lambda ev: asyncio.sleep(0, result=inbound_texts.append(ev.text)),
    )
    wa_svc.start()
    await asyncio.sleep(0.05)
    await wa_svc.stop()
    assert inbound_texts == ["ping"]

    # Deny button resolution & invalid/missing request_id fail-closed
    from sushi.addons.whatsapp import WhatsAppInboundEvent

    deny_rec = mem.create_pending_approval(
        session_id="default",
        tier="red",
        action="delete_file",
        summary="Deny test",
        details={},
    )
    deny_res = await wa_svc.handle_inbound_event(
        WhatsAppInboundEvent(
            wamid="wamid.deny.1",
            from_e164="+919876543210",
            button_reply_id=f"deny:{deny_rec.request_id}",
        )
    )
    assert deny_res["status"] == "approval_resolved"
    assert deny_res["decision"] == "deny"
    bad_btn = await wa_svc.handle_inbound_event(
        WhatsAppInboundEvent(
            wamid="wamid.missing.1",
            from_e164="+919876543210",
            button_reply_id="approve:nonexistent-id",
        )
    )
    assert bad_btn["status"] == "approval_failed"
    await ap_http.aclose()

    meta_http = httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda _r: httpx.Response(200, json={"messages": [{"id": "wamid.txt.out"}]})
        )
    )
    meta_tx = MetaCloudApiTransport(config=cfg, http_client=meta_http)
    assert await meta_tx.send_text("+919876543210", "hi") == "wamid.txt.out"
    await meta_http.aclose()

    # WebcamGestureController disabled + map_gesture branches
    disabled_ctrl = WebcamGestureController(config=cfg, safety_gate=gate)
    with pytest.raises(GestureError, match="GESTURES_DISABLED"):
        await disabled_ctrl.start(trigger_source="voice")
    assert disabled_ctrl._map_gesture({"gesture": "SCROLL_UP"}) == GestureType.SCROLL_UP
    assert disabled_ctrl._map_gesture({"gesture": "SCROLL_DOWN"}) == GestureType.SCROLL_DOWN
    assert disabled_ctrl._map_gesture({"gesture": "UNKNOWN"}) is None
    await disabled_ctrl.stop()

    # ImapSmtpInboxBackend & MailgunInboxBackend
    class _FakeTokenStore:
        def __init__(self, pw: str | None) -> None:
            self._pw = pw

        def get_token(self, _svc: str, _acct: str) -> str | None:
            return self._pw

        def set_token(self, _svc: str, _acct: str, _val: str) -> None:
            return None

    unconf_imap = ImapSmtpInboxBackend(config=cfg, token_store=_FakeTokenStore(None))
    assert unconf_imap.is_configured is False
    with pytest.raises(InboxUnconfiguredError):
        await unconf_imap.fetch_unread()

    sample_msg = EmailMessage()
    sample_msg["Message-ID"] = "<imap-1@example.com>"
    sample_msg["From"] = "alice@example.com"
    sample_msg["Subject"] = "Status"
    sample_msg.set_content("Body text")
    raw_rfc822 = sample_msg.as_bytes()
    imap_ops: list[str] = []

    class _FakeImap:
        def __init__(self, _h: str, _p: int) -> None:
            self.fail_fetch = False

        def login(self, _u: str, _pw: str) -> tuple[str, list[bytes]]:
            return ("OK", [b"ok"])

        def select(self, _mb: str) -> tuple[str, list[bytes]]:
            return ("OK", [b"1"])

        def uid(self, op: str, *args: Any) -> tuple[str, Any]:
            imap_ops.append(op)
            if op == "search":
                return ("OK", [b"42"])
            if op == "fetch":
                return ("OK", [(b"42 (BODY.PEEK[] {1})", raw_rfc822)])
            return ("OK", [])

        def append(self, *_args: Any) -> tuple[str, list[bytes]]:
            imap_ops.append("append")
            return ("OK", [])

        def logout(self) -> tuple[str, list[bytes]]:
            return ("BYE", [])

    class _FakeSmtp:
        def __init__(self, _h: str, _p: int) -> None:
            pass

        def __enter__(self) -> _FakeSmtp:
            return self

        def __exit__(self, *_a: Any) -> None:
            return None

        def login(self, _u: str, _pw: str) -> None:
            return None

        def send_message(self, _msg: email.message.Message) -> None:
            imap_ops.append("smtp_send")

    imap_backend = ImapSmtpInboxBackend(
        config=cfg,
        token_store=_FakeTokenStore("app-pw-123"),
        imap_factory=lambda h, p: _FakeImap(h, p),  # type: ignore[arg-type, return-value]
        smtp_factory=lambda h, p: _FakeSmtp(h, p),  # type: ignore[arg-type, return-value]
    )
    assert imap_backend.is_configured is True
    unread = await imap_backend.fetch_unread()
    assert len(unread) == 1
    assert unread[0].message_id == "<imap-1@example.com>"
    await imap_backend.mark_triaged("<imap-1@example.com>", label="Triaged", mark_seen=True)
    draft_ref = await imap_backend.create_draft("alice@example.com", "Re:", "Ok", thread_id="t1")
    assert draft_ref.provider == "imap"
    send_ref = await imap_backend.send_email("alice@example.com", "Re:", "Sent", thread_id="t1")
    assert send_ref.provider == "smtp"
    assert "append" in imap_ops and "smtp_send" in imap_ops
    await imap_backend.aclose()

    class _FailImap(_FakeImap):
        def login(self, _u: str, _pw: str) -> tuple[str, list[bytes]]:
            raise imaplib.IMAP4.error("bad creds")

    fail_imap = ImapSmtpInboxBackend(
        config=cfg,
        token_store=_FakeTokenStore("pw"),
        imap_factory=lambda h, p: _FailImap(h, p),  # type: ignore[arg-type, return-value]
    )
    with pytest.raises(InboxAuthFailedError):
        await fail_imap.fetch_unread()

    async def mg_handler(req: httpx.Request) -> httpx.Response:
        if "fail" in req.content.decode("utf-8"):
            return httpx.Response(401, text="denied")
        return httpx.Response(200, json={"id": "<mg-1>"})

    mg_http = httpx.AsyncClient(transport=httpx.MockTransport(mg_handler))
    mg = MailgunInboxBackend(config=cfg, http_client=mg_http)
    assert mg.is_configured is True
    assert await mg.fetch_unread() == []
    await mg.mark_triaged("m1", label="ok", mark_seen=True)
    assert (await mg.create_draft("a@b.com", "s", "b")).provider == "mailgun"
    assert (await mg.send_email("a@b.com", "s", "ok", thread_id="t1")).message_id == "<mg-1>"
    with pytest.raises(InboxAuthFailedError):
        await mg.send_email("a@b.com", "s", "fail")
    await mg.aclose()
    await mg_http.aclose()

    gate.close()
    mem.close()


@pytest.mark.asyncio
async def test_split_rpc_replay_action_spoofing_session_id_and_whatsapp_url_validation(
    tmp_path: Path,
) -> None:
    """Gate 5B RED: Block Split RPC replays/spoofed actions, keep session_id, check WA URL."""
    from sushi.addons.split_rpc import (
        SplitBodyClient,
        SplitRpcDispatcher,
        SplitRpcError,
        SplitRpcMethod,
        SplitRpcRequest,
        verify_split_rpc_auth,
    )

    with pytest.raises(ConfigError):
        SushiConfig(
            data_dir=tmp_path / "d_bad",
            config_dir=tmp_path / "c_bad",
            whatsapp_agent_platform_url="http://evil.example.com/hook",
        ).validate()

    mem = _make_memory(tmp_path)
    gate = SafetyGate(mem, default_ttl_seconds=0.05)
    cfg = SushiConfig(
        data_dir=tmp_path / "data",
        config_dir=tmp_path / "cfg",
        mode=SushiMode.SPLIT,
        split_secret="split-secret-abc",
    )

    # Malformed X-Forwarded-For must fail closed without IndexError
    ok_xff, _ = verify_split_rpc_auth(
        headers={"x-forwarded-for": " , ", "authorization": "Bearer split-secret-abc"},
        peer_ip="100.64.0.1",
        split_secret="split-secret-abc",
        method="POST",
        path_and_query="/api/split/rpc",
        body=b"{}",
    )
    assert ok_xff is False

    # Orchestra/Roster/Vision action spoofing must fail closed or keep RED
    dispatcher = SplitRpcDispatcher(memory=mem, safety_gate=gate)
    spoof_orch = SplitRpcRequest(
        request_id="r-spoof-1",
        method=SplitRpcMethod.ORCHESTRA_RUN,
        params={"action": "screenshot"},
        idempotency_key="idem-spoof-1",
    )
    res_orch = await dispatcher.dispatch(spoof_orch)
    assert res_orch.safety_tier == SafetyTier.RED

    spoof_vis = SplitRpcRequest(
        request_id="r-spoof-2",
        method=SplitRpcMethod.VISION_INSPECT,
        params={"action": "run_shell"},
        idempotency_key="idem-spoof-2",
    )
    with pytest.raises(SplitRpcError):
        await dispatcher.dispatch(spoof_vis)

    for spoof_m in (SplitRpcMethod.BROWSER_ACTION, SplitRpcMethod.CUA_ACTION):
        spoof_cmd = SplitRpcRequest(
            request_id=f"r-spoof-{spoof_m.value}",
            method=spoof_m,
            params={"action": "powershell"},
            idempotency_key=f"idem-spoof-{spoof_m.value}",
        )
        with pytest.raises(SplitRpcError):
            await dispatcher.dispatch(spoof_cmd)
    _, orch_tier = dispatcher._classify_request(spoof_orch)
    assert orch_tier == SafetyTier.RED

    # Outbox preserves non-default session_id across offline queue -> drain_outbox
    seen_sessions: list[str] = []
    online = False

    async def _outbox_handler(r: httpx.Request) -> httpx.Response:
        if r.url.path == "/api/health":
            return httpx.Response(200 if online else 503, json={"status": "ok"})
        body_obj = json.loads(r.content.decode("utf-8"))
        seen_sessions.append(str(body_obj.get("session_id")))
        return httpx.Response(
            200,
            json={"ok": True, "request_id": body_obj["request_id"], "safety_tier": "green"},
        )

    mock_client = httpx.AsyncClient(transport=httpx.MockTransport(_outbox_handler))
    rpc_client = SplitBodyClient(
        body_url="http://127.0.0.1:9999",
        split_secret="split-secret-abc",
        memory=mem,
        http_client=mock_client,
    )
    req_sess = SplitRpcRequest(
        request_id="r-sess",
        method=SplitRpcMethod.FAST_PATH,
        params={},
        session_id="custom-session-42",
        idempotency_key="idem-sess-42",
    )
    queued_resp = await rpc_client.call_or_queue(req_sess, safety_tier=SafetyTier.GREEN)
    assert queued_resp.result["queued"] is True
    online = True
    assert await rpc_client.drain_outbox() == 1
    await rpc_client.aclose()
    await mock_client.aclose()
    assert seen_sessions == ["custom-session-42"]

    # Live HTTP endpoint blocks identical replay request
    app = create_app(cfg)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app, client=("100.64.0.9", 54321))
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
            payload = {
                "request_id": "req-replay-1",
                "method": "health",
                "params": {},
                "idempotency_key": "idem-replay-1",
            }
            raw_body = json.dumps(payload).encode("utf-8")
            signed_headers = sign_origin_headers(
                relay_secret="split-secret-abc",
                method="POST",
                path_and_query="/api/split/rpc",
                body=raw_body,
            )
            signed_headers["Authorization"] = "Bearer split-secret-abc"
            signed_headers["Content-Type"] = "application/json"
            first = await client.post("/api/split/rpc", content=raw_body, headers=signed_headers)
            assert first.status_code == 200
            second = await client.post("/api/split/rpc", content=raw_body, headers=signed_headers)
            assert second.status_code == 409

    gate.close()
    mem.close()


@pytest.mark.asyncio
async def test_webcam_gestures_single_flight_start_and_cancellation(
    tmp_path: Path,
) -> None:
    """Gate 5B RED: Concurrent start() is single-flight and stop() propagates CancelledError."""
    from sushi.addons.webcam_gestures import WebcamGestureController

    mem = _make_memory(tmp_path)
    gate = SafetyGate(mem, default_ttl_seconds=0.05)
    cfg = SushiConfig(
        data_dir=tmp_path / "data", config_dir=tmp_path / "cfg", gestures_enabled=True
    )

    spawn_count = 0

    class _DummyStream:
        def __init__(self, lines: list[bytes] | None = None) -> None:
            self._lines = list(lines or [])

        async def readline(self) -> bytes:
            if self._lines:
                return self._lines.pop(0)
            await asyncio.sleep(5)
            return b""

    class _DummyProc:
        def __init__(self, pid: int) -> None:
            self.pid = pid
            self.returncode: int | None = None
            self.stdout = _DummyStream()
            self.stderr = _DummyStream([b"worker init stderr line\n"])

        def terminate(self) -> None:
            self.returncode = 0

        async def wait(self) -> int:
            return 0

    async def _slow_spawn(_cmd: list[str], _env: dict[str, str]) -> Any:
        nonlocal spawn_count
        spawn_count += 1
        await asyncio.sleep(0.05)
        return _DummyProc(1000 + spawn_count)

    ctrl = WebcamGestureController(
        config=cfg,
        safety_gate=gate,
        has_cv2_fn=lambda: True,
        spawn_worker_fn=_slow_spawn,
        kill_tree_fn=lambda _pid: None,
    )
    r1, r2 = await asyncio.gather(ctrl.start(), ctrl.start())
    assert spawn_count == 1
    assert (r1 and not r2) or (r2 and not r1)

    stop_task = asyncio.create_task(ctrl.stop())
    await asyncio.sleep(0)
    stop_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await stop_task
    await ctrl.stop()
    gate.close()
    mem.close()


def test_eval_3way_race_security_hardening(tmp_path: Path) -> None:
    """Gate 5B RED: Reject path/flag/uv bypasses and redact secrets before [-400:] slicing."""
    import importlib.util

    script_path = Path(__file__).resolve().parents[1] / "scripts" / "eval_3way_race.py"
    spec = importlib.util.spec_from_file_location("eval_3way_race_mod", script_path)
    assert spec is not None and spec.loader is not None
    eval_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(eval_mod)

    # 1. Arbitrary `uv run python -c ...` verify command rejected
    with pytest.raises(eval_mod.EvalRaceError):
        eval_mod._validate_verify_cmd(["uv", "run", "python", "-c", "import os"])

    # 2. Traversal task_id & flag-like base_ref rejected
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "t@e.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Tester"], cwd=repo, check=True)
    (repo / "a.txt").write_text("hi\n", encoding="utf-8")
    subprocess.run(["git", "add", "a.txt"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)

    cfg = SushiConfig(data_dir=tmp_path / "d", config_dir=tmp_path / "c")
    bad_task_manifest = tmp_path / "bad_task.json"
    bad_task_manifest.write_text(
        json.dumps(
            {
                "race_id": "r-bad-task",
                "base_ref": "HEAD",
                "tasks": [
                    {
                        "task_id": "../../outside",
                        "prompt": "x",
                        "verify_cmd": ["uv", "run", "pytest"],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(eval_mod.EvalRaceError):
        eval_mod.run_3way_race(repo_root=repo, manifest_path=bad_task_manifest, config=cfg)

    bad_ref_manifest = tmp_path / "bad_ref.json"
    bad_ref_manifest.write_text(
        json.dumps(
            {
                "race_id": "r-bad-ref",
                "base_ref": "--upload-pack=evil",
                "tasks": [
                    {
                        "task_id": "t1",
                        "prompt": "x",
                        "verify_cmd": ["uv", "run", "pytest"],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(eval_mod.EvalRaceError):
        eval_mod.run_3way_race(repo_root=repo, manifest_path=bad_ref_manifest, config=cfg)

    # 3. Redaction runs BEFORE [-400:] tail slicing so tokens straddling boundary cannot leak
    tok = "AIza" + "SyBoundarySecretToken1234567890"
    boundary_manifest = tmp_path / "redact_boundary.json"
    boundary_manifest.write_text(
        json.dumps(
            {
                "race_id": "r-redact",
                "base_ref": "HEAD",
                "tasks": [
                    {
                        "task_id": "t1",
                        "prompt": "x",
                        "verify_cmd": ["uv", "run", "pytest"],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    out_with_boundary_tok = ("A" * 100) + tok + ("Z" * 380)
    report = eval_mod.run_3way_race(
        repo_root=repo,
        manifest_path=boundary_manifest,
        config=cfg,
        dry_run=True,
        competitor_runner=lambda _c, _wt, _p: (0, out_with_boundary_tok, ""),
        verify_runner=lambda _cmd, _wt: (0, "ok", ""),
    )
    for row in report["results"]:
        assert "BoundarySecretToken" not in row["stdout_tail"]


async def test_inbox_service_aclose_closes_owned_router_and_app_shutdown_cleanup(
    tmp_path: Path,
) -> None:
    """InboxService.aclose closes owned LLMRouter; tray quit sets server exit & version==1.0.0."""
    from types import SimpleNamespace

    from fastapi.testclient import TestClient

    from sushi.body.safety import SafetyGate
    from sushi.core.router import LLMRouter
    from sushi.inbox.service import InboxService
    from sushi.server.app import create_app

    mem = _make_memory(tmp_path)
    gate = SafetyGate(mem)
    try:
        cfg = SushiConfig(
            data_dir=tmp_path / "data",
            config_dir=tmp_path / "config",
            app_secret="shutdown-secret-123",
            tray_enabled=False,
            wake_enabled=False,
            cron_enabled=False,
        )

        # 1. Owned router is closed by InboxService.aclose(); borrowed router is left open
        owned_router_closed = False
        svc_owned = InboxService(config=cfg, memory=mem, safety_gate=gate)
        orig_aclose = svc_owned._router.aclose

        async def _spy_owned_aclose() -> None:
            nonlocal owned_router_closed
            owned_router_closed = True
            await orig_aclose()

        svc_owned._router.aclose = _spy_owned_aclose  # type: ignore[method-assign]
        await svc_owned.aclose()
        assert owned_router_closed is True

        shared_router = LLMRouter(cfg)
        shared_closed = False

        async def _spy_shared_aclose() -> None:
            nonlocal shared_closed
            shared_closed = True

        shared_router.aclose = _spy_shared_aclose  # type: ignore[method-assign]
        svc_borrowed = InboxService(
            config=cfg, memory=mem, safety_gate=gate, router=shared_router
        )
        await svc_borrowed.aclose()
        assert shared_closed is False
        await LLMRouter.aclose(shared_router)

        # 2. app.version matches pyproject 1.0.0 & tray quit triggers clean server shutdown
        quit_calls: list[str] = []
        app = create_app(cfg, memory=mem, on_quit=lambda: quit_calls.append("quit"))
        assert app.version == "2.0.0"

        fake_srv = SimpleNamespace(should_exit=False)
        app.state.uvicorn_server = fake_srv
        with TestClient(app):
            app.state.tray_controller._on_action("quit")
            assert fake_srv.should_exit is True
            assert quit_calls == ["quit"]
    finally:
        gate.close()
        mem.close()



