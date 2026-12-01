"""Tests for forever-free ntfy Priority 5 urgent alert delivery."""

from __future__ import annotations

import logging

import httpx
import pytest

from sushi.channels.urgent_alerts import (
    AlertDeliveryError,
    AlertSent,
    AlertSkipped,
    send_urgent_alert,
)
from sushi.core.config import SushiConfig


async def test_unset_ntfy_topic_logs_warning_and_returns_skipped(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Missing NTFY_TOPIC is non-fatal: logs WARNING and returns AlertSkipped."""
    cfg = SushiConfig(ntfy_topic="")
    with caplog.at_level(logging.WARNING):
        result = await send_urgent_alert(
            cfg,
            title="Approval Required",
            message="Confirm delete",
        )
    assert isinstance(result, AlertSkipped)
    assert "NTFY_TOPIC" in result.reason
    assert any("NTFY_TOPIC" in rec.message for rec in caplog.records)


async def test_configured_ntfy_sends_priority_5_and_optional_click_url() -> None:
    """Configured NTFY_TOPIC posts Priority: 5, Title, Tags, and Click headers."""
    captured: dict[str, object] = {}

    async def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["headers"] = dict(request.headers)
        captured["body"] = request.content.decode("utf-8")
        return httpx.Response(200, json={"id": "msg-1"})

    cfg = SushiConfig(ntfy_server="https://ntfy.sh", ntfy_topic="sushi_test_topic")
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    result = await send_urgent_alert(
        cfg,
        title="Red-Tier Approval",
        message="Approve USER.md update",
        click_url="https://sushi.example.ts.net/",
        client=client,
    )
    assert isinstance(result, AlertSent)
    assert result.topic == "sushi_test_topic"
    assert result.status_code == 200
    assert captured["url"] == "https://ntfy.sh/sushi_test_topic"
    headers = captured["headers"]
    assert isinstance(headers, dict)
    assert headers["priority"] == "5"
    assert headers["title"] == "Red-Tier Approval"
    assert headers["tags"] == "rotating_light,sushi"
    assert headers["click"] == "https://sushi.example.ts.net/"
    assert captured["body"] == "Approve USER.md update"


async def test_ntfy_http_or_network_failure_raises_delivery_error() -> None:
    """HTTP >= 400 or transport failure raises structured AlertDeliveryError."""
    cfg = SushiConfig(ntfy_server="https://ntfy.sh", ntfy_topic="sushi_test_topic")

    bad_http = httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda _req: httpx.Response(502, text="Bad Gateway")
        )
    )
    with pytest.raises(AlertDeliveryError, match="502"):
        await send_urgent_alert(
            cfg, title="Test", message="Body", client=bad_http
        )

    def raise_timeout(_req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("timed out")

    bad_net = httpx.AsyncClient(transport=httpx.MockTransport(raise_timeout))
    with pytest.raises(AlertDeliveryError, match="ConnectTimeout"):
        await send_urgent_alert(
            cfg, title="Test", message="Body", client=bad_net
        )
