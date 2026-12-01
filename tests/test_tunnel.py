"""Tests for Tailscale Serve / cloudflared tunnel launcher and QR rendering."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from start_tunnel import (  # noqa: E402
    TunnelError,
    extract_tailscale_https_url,
    extract_trycloudflare_url,
    render_qr_ascii,
    select_provider,
)


def test_extract_trycloudflare_url() -> None:
    """Extracts Quick Tunnel HTTPS URL from cloudflared stderr/stdout lines."""
    sample = (
        "2026-12-01T08:00:00Z INF +-----------------------------------+\n"
        "2026-12-01T08:00:00Z INF |  https://sushi-demo-123.trycloudflare.com  |\n"
    )
    assert extract_trycloudflare_url(sample) == "https://sushi-demo-123.trycloudflare.com"
    assert extract_trycloudflare_url("no url yet") is None


def test_extract_tailscale_https_url() -> None:
    """Parses `tailscale status --json` Self.DNSName into an HTTPS origin."""
    payload = json.dumps(
        {"BackendState": "Running", "Self": {"DNSName": "elitebook.tailnet.ts.net."}}
    )
    assert extract_tailscale_https_url(payload) == "https://elitebook.tailnet.ts.net"

    stopped = json.dumps(
        {"BackendState": "Stopped", "Self": {"DNSName": "elitebook.tailnet.ts.net."}}
    )
    assert extract_tailscale_https_url(stopped) is None


def test_select_provider_prefers_tailscale_then_cloudflared() -> None:
    """Auto mode picks Tailscale when running, otherwise falls back to cloudflared."""
    assert (
        select_provider(
            requested="auto",
            tailscale_bin="tailscale",
            tailscale_running=True,
            cloudflared_bin="cloudflared",
        )
        == "tailscale"
    )
    assert (
        select_provider(
            requested="auto",
            tailscale_bin="tailscale",
            tailscale_running=False,
            cloudflared_bin="cloudflared",
        )
        == "cloudflared"
    )
    with pytest.raises(TunnelError):
        select_provider(
            requested="auto",
            tailscale_bin=None,
            tailscale_running=False,
            cloudflared_bin=None,
        )


def test_render_qr_ascii_produces_non_empty_grid() -> None:
    """Terminal QR renderer outputs multi-line block/ASCII QR for HTTPS URL."""
    qr_text = render_qr_ascii("https://sushi-demo-123.trycloudflare.com")
    lines = [line for line in qr_text.splitlines() if line.strip()]
    assert len(lines) > 10
