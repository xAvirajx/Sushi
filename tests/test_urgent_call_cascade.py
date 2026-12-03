"""Red-first tests for 3-tier +91-compliant UrgentCallCascade, CallMeBot, and Twilio Voice."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import logging
import xml.etree.ElementTree as ET
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from fastapi.testclient import TestClient

from sushi.channels.urgent_alerts import (
    UrgentCallCascade,
    build_approval_twiml,
    verify_twilio_signature,
)
from sushi.core.config import ConfigError, SushiConfig
from sushi.core.memory import MemoryStore
from sushi.server.app import create_app


def _make_memory(tmp_path: Path) -> MemoryStore:
    cfg_dir = tmp_path / "cfg"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("You are Sushi.", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("Name: Owner", encoding="utf-8")
    return MemoryStore(data_dir=tmp_path / "data", config_dir=cfg_dir)


def _twilio_sig(url: str, params: dict[str, str], auth_token: str) -> str:
    payload = url + "".join(f"{k}{params[k]}" for k in sorted(params))
    digest = hmac.new(auth_token.encode("utf-8"), payload.encode("utf-8"), hashlib.sha1).digest()
    return base64.b64encode(digest).decode("ascii")


async def test_cascade_fires_ntfy_and_callmebot_in_parallel_and_sanitizes(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Tier 1A+1B fire together; CallMeBot caps <=256 chars and redacts secrets/URLs/logs."""
    mem = _make_memory(tmp_path)
    seen_requests: list[tuple[str, str]] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        seen_requests.append((request.method, str(request.url)))
        if "ntfy.sh" in str(request.url):
            return httpx.Response(200, json={"id": "ntfy-1"})
        if "api.callmebot.com" in str(request.url):
            return httpx.Response(200, text="Call queued")
        return httpx.Response(404)

    cfg = SushiConfig(
        ntfy_server="https://ntfy.sh",
        ntfy_topic="sushi_secret_topic_99",
        callmebot_telegram_user="secret_tg_handle_42",
        gemini_api_key="AIzaSyFakeKeyForRedactionTest12345",
    )
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    cascade = UrgentCallCascade(cfg, memory=mem, client=client)
    try:
        long_secret_msg = (
            "Urgent action needed with key AIzaSyFakeKeyForRedactionTest12345 and link "
            "https://private.internal/approve?token=supersecret999 "
            + ("details " * 60)
        )
        with caplog.at_level(logging.DEBUG):
            result = await cascade.dispatch_urgent(
                alert_id="alert-1",
                title="Red Approval",
                message=long_secret_msg,
                escalate=False,
            )

        assert result.alert_id == "alert-1"
        assert result.ntfy.status == "sent"
        assert result.callmebot.status == "sent"
        assert len(seen_requests) == 2

        cb_urls = [u for _, u in seen_requests if "api.callmebot.com" in u]
        assert len(cb_urls) == 1
        parsed = urlparse(cb_urls[0])
        assert parsed.scheme == "https"
        qs = parse_qs(parsed.query)
        assert qs["user"] == ["secret_tg_handle_42"]
        cb_text = qs["text"][0]
        assert len(cb_text) <= 256
        assert "AIzaSyFakeKeyForRedactionTest12345" not in cb_text
        assert "https://private.internal" not in cb_text
        assert "supersecret999" not in cb_text

        all_logs = "\n".join(rec.getMessage() for rec in caplog.records)
        assert "secret_tg_handle_42" not in all_logs
        assert "AIzaSyFakeKeyForRedactionTest12345" not in all_logs
        assert "user=secret_tg_handle_42" not in all_logs
        assert "Urgent+action" not in all_logs

        rows = mem.list_urgent_calls(alert_id="alert-1")
        assert {r.tier for r in rows} == {"ntfy", "callmebot"}
    finally:
        await cascade.aclose()
        await client.aclose()
        mem.close()


async def test_callmebot_disabled_gracefully_when_unset(tmp_path: Path) -> None:
    """Missing CALLMEBOT_TELEGRAM_USER skips Tier 1B cleanly without HTTP calls."""
    mem = _make_memory(tmp_path)
    seen_urls: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        return httpx.Response(200)

    cfg = SushiConfig(ntfy_topic="", callmebot_telegram_user="")
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    cascade = UrgentCallCascade(cfg, memory=mem, client=client)
    try:
        res = await cascade.dispatch_urgent(
            alert_id="alert-skip",
            title="Test",
            message="Hello",
            escalate=False,
        )
        assert res.ntfy.status == "skipped"
        assert res.callmebot.status == "skipped"
        tw_skip = await cascade.trigger_twilio_call(alert_id="a", title="T", message="M")
        assert tw_skip.status == "skipped"
        assert seen_urls == []
    finally:
        await cascade.aclose()
        await client.aclose()
        mem.close()


async def test_twilio_rejects_plus91_from_number_fail_closed(tmp_path: Path) -> None:
    """+91 TWILIO_FROM_NUMBER is rejected at config validation and runtime dispatch."""
    bad_cfg = SushiConfig(
        twilio_account_sid="AC123",
        twilio_auth_token="tok123",
        twilio_from_number="+919876543210",
        twilio_to_number="+919123456789",
    )
    with pytest.raises(ConfigError, match=r"\+91"):
        bad_cfg.validate()

    # Also test defense-in-depth if a config object was mutated after validation
    mem = _make_memory(tmp_path)
    cfg = SushiConfig(
        twilio_account_sid="AC123",
        twilio_auth_token="tok123",
        twilio_from_number="+14155550100",
        twilio_to_number="+919123456789",
        alert_escalation_s=0.02,
    )
    object.__setattr__(cfg, "twilio_from_number", "+919876543210")
    called_twilio = False

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal called_twilio
        if "api.twilio.com" in str(request.url):
            called_twilio = True
        return httpx.Response(200)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    cascade = UrgentCallCascade(cfg, memory=mem, client=client)
    try:
        with pytest.raises(ValueError, match=r"\+91"):
            await cascade.trigger_twilio_call(
                alert_id="alert-bad-from", title="Urgent", message="Approve action"
            )
        assert not called_twilio
    finally:
        await cascade.aclose()
        await client.aclose()
        mem.close()


def test_twiml_generation_and_signature_verification() -> None:
    """TwiML emits <Say>+<Gather numDigits='1'> and HMAC-SHA1 rejects spoofed calls."""
    twiml = build_approval_twiml(
        "alert-42",
        summary="Approve <script> & email send",
        gather_url="https://sushi.example.ts.net/api/twilio/gather?alert_id=alert-42",
    )
    root = ET.fromstring(twiml)
    assert root.tag == "Response"
    say = root.find("Say")
    gather = root.find("Gather")
    assert say is not None and "Approve" in (say.text or "")
    assert gather is not None
    assert gather.attrib.get("numDigits") == "1"
    assert "alert_id=alert-42" in (gather.attrib.get("action") or "")

    url = "https://sushi.example.ts.net/api/twilio/gather?alert_id=alert-42"
    params = {"Digits": "1", "CallSid": "CA999"}
    token = "twilio-auth-secret-token"
    valid_sig = _twilio_sig(url, params, token)
    assert verify_twilio_signature(url, params, valid_sig, token) is True
    assert (
        verify_twilio_signature(
            url, {"Digits": "2", "CallSid": "CA999"}, valid_sig, token
        )
        is False
    )
    assert verify_twilio_signature(url, params, "spoofed-sig", token) is False
    assert verify_twilio_signature(url, params, "", token) is False
    assert verify_twilio_signature(url, params, valid_sig, "") is False


async def test_escalation_cancels_on_ack_and_fires_twilio_when_unacked(tmp_path: Path) -> None:
    """60s escalation cancels cleanly when acked; fires Twilio +1->+91 if unacked."""
    mem = _make_memory(tmp_path)
    twilio_calls: list[dict[str, str]] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "api.twilio.com" in url:
            body_qs = {k: v[0] for k, v in parse_qs(request.content.decode("utf-8")).items()}
            twilio_calls.append(body_qs)
            return httpx.Response(201, json={"sid": f"CA{len(twilio_calls)}"})
        return httpx.Response(200)

    cfg = SushiConfig(
        ntfy_topic="sushi_topic",
        callmebot_telegram_user="tg_user",
        twilio_account_sid="AC123456",
        twilio_auth_token="twilio_secret_tok",
        twilio_from_number="+14155550199",
        twilio_to_number="+919876543210",
        public_base_url="https://sushi.example.ts.net",
        alert_escalation_s=0.05,
    )
    sleep_started = asyncio.Event()
    release_sleep = asyncio.Event()
    escalated_done = asyncio.Event()

    async def _det_sleep(_sec: float) -> None:
        sleep_started.set()
        await release_sleep.wait()

    async def _on_status(ev: dict[str, str]) -> None:
        if ev.get("tier") == "twilio" and ev.get("status") == "escalated":
            escalated_done.set()

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    cascade = UrgentCallCascade(
        cfg,
        memory=mem,
        client=client,
        sleep_fn=_det_sleep,
        on_status=_on_status,  # type: ignore[arg-type]
    )
    try:
        # 1. Acknowledged before timer fires -> zero Twilio calls
        await cascade.dispatch_urgent(
            alert_id="alert-acked",
            title="Ack Test",
            message="Approve deploy",
            escalate=True,
        )
        await sleep_started.wait()
        acked = await cascade.acknowledge("alert-acked")
        assert acked is True
        await asyncio.sleep(0)
        assert twilio_calls == []
        assert mem.is_alert_acknowledged("alert-acked") is True

        # 2. Unacknowledged -> escalates to Twilio deterministically when sleep releases
        sleep_started.clear()
        release_sleep.clear()
        await cascade.dispatch_urgent(
            alert_id="alert-escalated",
            title="Unacked Test",
            message="Approve wire transfer",
            escalate=True,
        )
        await sleep_started.wait()
        release_sleep.set()
        await asyncio.wait_for(escalated_done.wait(), timeout=1.0)
        assert len(twilio_calls) == 1
        assert twilio_calls[0]["From"] == "+14155550199"
        assert twilio_calls[0]["To"] == "+919876543210"
        assert "alert_id=alert-escalated" in twilio_calls[0]["Url"]
    finally:
        await cascade.aclose()
        await client.aclose()
        mem.close()


async def test_twilio_rate_limiter_persisted_in_sqlite(tmp_path: Path) -> None:
    """Carrier-safe hourly/daily caps persist in SQLite urgent_call_log across restarts."""
    now_dt = datetime(2026, 12, 3, 12, 0, 0, tzinfo=UTC)

    def clock_now() -> datetime:
        return now_dt

    cfg = SushiConfig(
        twilio_account_sid="AC123",
        twilio_auth_token="tok123",
        twilio_from_number="+14155550199",
        twilio_to_number="+919876543210",
        twilio_max_per_hour=2,
        twilio_max_per_day=3,
    )

    twilio_hits = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal twilio_hits
        if "api.twilio.com" in str(request.url):
            twilio_hits += 1
            return httpx.Response(201, json={"sid": f"CA{twilio_hits}"})
        return httpx.Response(200)

    mem1 = _make_memory(tmp_path)
    client1 = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    c1 = UrgentCallCascade(cfg, memory=mem1, client=client1, now_fn=clock_now)
    try:
        r1 = await c1.trigger_twilio_call(alert_id="a1", title="T1", message="M1")
        r2 = await c1.trigger_twilio_call(alert_id="a2", title="T2", message="M2")
        assert r1.status == "escalated"
        assert r2.status == "escalated"
    finally:
        await c1.aclose()
        await client1.aclose()
        mem1.close()

    # Re-open MemoryStore (simulating server restart) -> 3rd call in same hour is blocked!
    mem2 = _make_memory(tmp_path)
    client2 = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    c2 = UrgentCallCascade(cfg, memory=mem2, client=client2, now_fn=clock_now)
    try:
        r3 = await c2.trigger_twilio_call(alert_id="a3", title="T3", message="M3")
        assert r3.status == "blocked_cap"
        assert twilio_hits == 2

        # Advance +65 min -> 3rd daily call succeeds, 4th blocked by daily cap=3
        now_dt = now_dt + timedelta(minutes=65)
        r4 = await c2.trigger_twilio_call(alert_id="a4", title="T4", message="M4")
        r5 = await c2.trigger_twilio_call(alert_id="a5", title="T5", message="M5")
        assert r4.status == "escalated"
        assert r5.status == "blocked_cap"
        assert twilio_hits == 3
    finally:
        await c2.aclose()
        await client2.aclose()
        mem2.close()


def test_server_twilio_endpoints_verify_signature_and_ack(tmp_path: Path) -> None:
    """Twilio /twiml & /gather reject spoofed signatures with 403 and handle 1/2 + /ack."""
    mem = _make_memory(tmp_path)
    cfg = SushiConfig(
        data_dir=tmp_path / "data",
        config_dir=tmp_path / "cfg",
        app_secret="test-app-secret-1234",
        twilio_account_sid="AC123",
        twilio_auth_token="twilio-webhook-secret",
        twilio_from_number="+14155550100",
        twilio_to_number="+919876543210",
        public_base_url="https://sushi.example.ts.net",
    )
    app = create_app(cfg, memory=mem)
    with TestClient(app) as client:
        # Unauthenticated /api/alerts/{id}/ack -> 401
        unauth = client.post("/api/alerts/a-9/ack")
        assert unauth.status_code == 401

        login = client.post("/api/auth/login", json={"secret": "test-app-secret-1234"})
        assert login.status_code == 200
        ack_res = client.post("/api/alerts/a-9/ack")
        assert ack_res.status_code == 200
        assert ack_res.json()["acknowledged"] is True
        assert mem.is_alert_acknowledged("a-9") is True

        # Spoofed signature -> 403 on /api/twilio/twiml and /api/twilio/gather
        bad_twiml = client.post(
            "/api/twilio/twiml?alert_id=a-10",
            data={"CallSid": "CA10"},
            headers={"X-Twilio-Signature": "invalid-signature"},
        )
        assert bad_twiml.status_code == 403

        bad_gather = client.post(
            "/api/twilio/gather?alert_id=a-10",
            data={"Digits": "1", "CallSid": "CA10"},
            headers={"X-Twilio-Signature": "invalid-signature"},
        )
        assert bad_gather.status_code == 403

        # Valid signature -> 200 TwiML
        twiml_url = "https://sushi.example.ts.net/api/twilio/twiml?alert_id=a-10"
        twiml_params = {"CallSid": "CA10"}
        ok_twiml = client.post(
            "/api/twilio/twiml?alert_id=a-10",
            data=twiml_params,
            headers={
                "X-Twilio-Signature": _twilio_sig(
                    twiml_url, twiml_params, "twilio-webhook-secret"
                )
            },
        )
        assert ok_twiml.status_code == 200
        assert "<Gather" in ok_twiml.text

        # Valid gather Digits=1 resolves pending approval & acknowledges alert
        pending = mem.create_pending_approval(
            session_id="default",
            tier="red",
            action="gmail_send",
            summary="Send email to client",
        )
        gather_url = f"https://sushi.example.ts.net/api/twilio/gather?alert_id={pending.request_id}"
        gather_params = {"Digits": "1", "CallSid": "CA10"}
        ok_gather = client.post(
            f"/api/twilio/gather?alert_id={pending.request_id}",
            data=gather_params,
            headers={
                "X-Twilio-Signature": _twilio_sig(
                    gather_url, gather_params, "twilio-webhook-secret"
                )
            },
        )
        assert ok_gather.status_code == 200
        assert "approved" in ok_gather.text.lower()
        assert mem.is_alert_acknowledged(pending.request_id) is True

        # Valid gather Digits=2 denies pending approval
        pending2 = mem.create_pending_approval(
            session_id="default",
            tier="red",
            action="gmail_send",
            summary="Send another email",
        )
        gather_url2 = f"https://sushi.example.ts.net/api/twilio/gather?alert_id={pending2.request_id}"
        gather_params2 = {"Digits": "2", "CallSid": "CA11"}
        ok_abort = client.post(
            f"/api/twilio/gather?alert_id={pending2.request_id}",
            data=gather_params2,
            headers={
                "X-Twilio-Signature": _twilio_sig(
                    gather_url2, gather_params2, "twilio-webhook-secret"
                )
            },
        )
        assert ok_abort.status_code == 200
        assert "aborted" in ok_abort.text.lower()
        assert mem.count_approvals(status="denied") >= 1

        # Invalid gather digit returns safe retry message
        gather_params3 = {"Digits": "9", "CallSid": "CA12"}
        ok_invalid = client.post(
            f"/api/twilio/gather?alert_id={pending2.request_id}",
            data=gather_params3,
            headers={
                "X-Twilio-Signature": _twilio_sig(
                    gather_url2, gather_params3, "twilio-webhook-secret"
                )
            },
        )
        assert ok_invalid.status_code == 200
        assert "invalid input" in ok_invalid.text.lower()


async def test_cascade_handles_callmebot_and_twilio_http_and_transport_errors(
    tmp_path: Path,
) -> None:
    """CallMeBot & Twilio record failed status cleanly on HTTP 500 or transport errors."""
    mem = _make_memory(tmp_path)

    async def fail_http(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="Upstream down")

    cfg = SushiConfig(
        ntfy_topic="sushi_err_topic",
        callmebot_telegram_user="err_user",
        twilio_account_sid="AC123",
        twilio_auth_token="tok123",
        twilio_from_number="+14155550100",
        twilio_to_number="+919876543210",
    )
    c_http = httpx.AsyncClient(transport=httpx.MockTransport(fail_http))
    cascade1 = UrgentCallCascade(cfg, memory=mem, client=c_http)
    try:
        res1 = await cascade1.dispatch_urgent(
            alert_id="err-1", title="Fail", message="Test", escalate=False
        )
        assert res1.ntfy.status == "failed"
        assert res1.callmebot.status == "failed"
        tw1 = await cascade1.trigger_twilio_call(alert_id="err-1", title="Fail", message="Test")
        assert tw1.status == "failed"
    finally:
        await cascade1.aclose()
        await c_http.aclose()

    def raise_net(_req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("timeout")

    c_net = httpx.AsyncClient(transport=httpx.MockTransport(raise_net))
    cascade2 = UrgentCallCascade(cfg, memory=mem, client=c_net)
    try:
        res2 = await cascade2.dispatch_urgent(
            alert_id="err-2", title="Net", message="Test", escalate=False
        )
        assert res2.callmebot.status == "failed"
        tw2 = await cascade2.trigger_twilio_call(alert_id="err-2", title="Net", message="Test")
        assert tw2.status == "failed"
    finally:
        await cascade2.aclose()
        await c_net.aclose()
        mem.close()


# ---------------------------------------------------------------------------
# Gate 5B Regressions: P7-H6 (+91 forms/graceful dispatch), P7-M3
# ---------------------------------------------------------------------------


def test_twilio_rejects_noncanonical_indian_from_number_variants_and_degrades_cleanly(
    tmp_path: Path,
) -> None:
    """P7-H6: Block +91, 0091, 91XXXXXXXXXX sender numbers and avoid crashing dispatch_urgent."""
    for bad_from in ("+91 98765-43210", "00919876543210", "919876543210"):
        with pytest.raises(ConfigError, match=r"\+91"):
            SushiConfig(
                twilio_account_sid="AC123",
                twilio_auth_token="tok123",
                twilio_from_number=bad_from,
                twilio_to_number="+919123456789",
            ).validate()

    async def _run() -> None:
        mem = _make_memory(tmp_path)

        async def handler(_req: httpx.Request) -> httpx.Response:
            return httpx.Response(200, text="ok")

        cfg = SushiConfig(
            ntfy_topic="test_topic_1234",
            callmebot_telegram_user="tg_handle_valid",
            twilio_account_sid="AC123",
            twilio_auth_token="tok123",
            twilio_from_number="+14155550100",
            twilio_to_number="+919123456789",
        )
        object.__setattr__(cfg, "twilio_from_number", "00919876543210")
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        cascade = UrgentCallCascade(cfg, memory=mem, client=client)
        try:
            res = await cascade.dispatch_urgent(
                alert_id="alert-bad-tw",
                title="Urgent",
                message="Need review",
                escalate=True,
            )
            assert res.ntfy.status == "sent"
            assert res.callmebot.status == "sent"
            assert res.twilio_scheduled is False
        finally:
            await cascade.aclose()
            await client.aclose()
            mem.close()

    asyncio.run(_run())


async def test_callmebot_scrubs_pii_and_short_handles_and_bounds_acked_cache(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """P7-M3: CallMeBot scrubs PAN/Aadhaar PII, protects short handles (<8 chars), bounds cache."""
    from sushi.channels.urgent_alerts import sanitize_callmebot_message

    cfg = SushiConfig(callmebot_telegram_user="tg_u1")
    sanitized = sanitize_callmebot_message(
        "Approve PAN ABCDE1234F and Aadhaar 2345 6789 0123",
        config=cfg,
    )
    assert "ABCDE1234F" not in sanitized
    assert "2345 6789 0123" not in sanitized
    assert "[REDACTED]" in sanitized

    mem = _make_memory(tmp_path)

    async def err_handler(request: httpx.Request) -> httpx.Response:
        if "api.callmebot.com" in str(request.url):
            return httpx.Response(500, text=f"bad request for {request.url}")
        return httpx.Response(200)

    client = httpx.AsyncClient(transport=httpx.MockTransport(err_handler))
    cascade = UrgentCallCascade(cfg, memory=mem, client=client)
    try:
        with caplog.at_level(logging.ERROR):
            res = await cascade.dispatch_urgent(
                alert_id="short-tg",
                title="Alert",
                message="user tg_u1 needs attention",
                escalate=False,
            )
        assert res.callmebot.status == "failed"
        logs = "\n".join(rec.getMessage() for rec in caplog.records)
        assert "tg_u1" not in logs
        assert "tg_u1" not in res.callmebot.detail

        # Bounded cache prevents unbounded memory growth over long uptimes
        for idx in range(2500):
            await cascade.acknowledge(f"ack-{idx}")
        assert len(cascade._acked_alerts) <= 2048
    finally:
        await cascade.aclose()
        await client.aclose()
        mem.close()


def test_server_twilio_blocks_replay_requires_callsid_alert_id_and_works_in_hybrid_mode(
    tmp_path: Path,
) -> None:
    """P7-H6: Require alert_id+CallSid, block replay of gather webhooks, allow Twilio in HYBRID."""
    from sushi.core.config import SushiMode

    mem = _make_memory(tmp_path)
    cfg = SushiConfig(
        mode=SushiMode.HYBRID,
        data_dir=tmp_path / "data",
        config_dir=tmp_path / "cfg",
        app_secret="hybrid-secret-1234",
        relay_url="https://relay.example.workers.dev",
        relay_secret="relay-secret-1234",
        twilio_account_sid="AC123",
        twilio_auth_token="twilio-webhook-secret",
        twilio_from_number="+14155550100",
        twilio_to_number="+919876543210",
        public_base_url="https://sushi.example.ts.net",
    )
    app = create_app(cfg, memory=mem)
    try:
        # Simulate external Twilio callback IP (not loopback!) in HYBRID mode
        with TestClient(app, client=("198.51.100.10", 443)) as client:
            # Hybrid OriginAuthMiddleware must STILL block unauthenticated /api/health
            assert client.get("/api/health").status_code == 401

            # Bad Twilio signature still fails closed with 403
            bad_twiml = client.post(
                "/api/twilio/twiml?alert_id=a-1",
                data={"CallSid": "CA-HYB"},
                headers={"X-Twilio-Signature": "invalid-sig"},
            )
            assert bad_twiml.status_code == 403

            # Missing alert_id (formerly silent "urgent" default) must fail closed 400
            url_no_aid = "https://sushi.example.ts.net/api/twilio/twiml"
            sig_no_aid = _twilio_sig(
                url_no_aid, {"CallSid": "CA-NO-AID"}, "twilio-webhook-secret"
            )
            res_no_aid = client.post(
                "/api/twilio/twiml",
                data={"CallSid": "CA-NO-AID"},
                headers={"X-Twilio-Signature": sig_no_aid},
            )
            assert res_no_aid.status_code == 400

            # Missing CallSid on /gather must return 400
            pending = mem.create_pending_approval(
                session_id="default",
                tier="red",
                action="gmail_send",
                summary="Send wire email",
            )
            url_g = (
                f"https://sushi.example.ts.net/api/twilio/gather?alert_id={pending.request_id}"
            )
            sig_no_sid = _twilio_sig(url_g, {"Digits": "1"}, "twilio-webhook-secret")
            res_no_sid = client.post(
                f"/api/twilio/gather?alert_id={pending.request_id}",
                data={"Digits": "1"},
                headers={"X-Twilio-Signature": sig_no_sid},
            )
            assert res_no_sid.status_code == 400

            # First valid signed gather approves and consumes (CallSid, alert_id)
            params = {"Digits": "1", "CallSid": "CA-REPLAY-1"}
            sig = _twilio_sig(url_g, params, "twilio-webhook-secret")
            res1 = client.post(
                f"/api/twilio/gather?alert_id={pending.request_id}",
                data=params,
                headers={"X-Twilio-Signature": sig},
            )
            assert res1.status_code == 200
            assert "approved" in res1.text.lower()

            # Replaying the exact same signed request is detected and blocked from re-executing
            res2 = client.post(
                f"/api/twilio/gather?alert_id={pending.request_id}",
                data=params,
                headers={"X-Twilio-Signature": sig},
            )
            assert res2.status_code == 200
            assert "already" in res2.text.lower()
    finally:
        mem.close()


