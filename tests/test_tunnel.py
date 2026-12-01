"""Tests for Tailscale Serve / cloudflared tunnel launcher and QR rendering."""

from __future__ import annotations

import json
import subprocess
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
from start_tunnel import main as tunnel_main  # noqa: E402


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


def test_hybrid_funnel_mode_runs_tailscale_funnel_and_prints_relay_url(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    """Hybrid/--funnel mode invokes `tailscale funnel --bg <port>` and prints SUSHI_RELAY_URL."""
    recorded_cmds: list[list[str]] = []

    def fake_which(name: str) -> str | None:
        return f"/usr/bin/{name}" if name == "tailscale" else None

    def fake_run(
        cmd: list[str], **kwargs: object
    ) -> subprocess.CompletedProcess[str]:
        recorded_cmds.append(cmd)
        if cmd[1:] == ["status", "--json"]:
            return subprocess.CompletedProcess(
                cmd,
                0,
                stdout=json.dumps(
                    {
                        "BackendState": "Running",
                        "Self": {"DNSName": "laptop.tailnet.ts.net."},
                    }
                ),
            )
        return subprocess.CompletedProcess(cmd, 0, stdout="")

    monkeypatch.setattr("start_tunnel.shutil.which", fake_which)
    monkeypatch.setattr("start_tunnel.subprocess.run", fake_run)
    env_file = tmp_path / ".env"
    env_file.write_text(
        "SUSHI_MODE=hybrid\nSUSHI_RELAY_URL=https://sushi-relay.example.workers.dev\n",
        encoding="utf-8",
    )

    rc = tunnel_main(
        ["--mode", "hybrid", "--port", "8090", "--env-file", str(env_file)]
    )
    assert rc == 0
    assert any(
        cmd[1:] == ["funnel", "--bg", "8090"] for cmd in recorded_cmds
    )
    out = capsys.readouterr().out
    assert "https://laptop.tailnet.ts.net" in out
    assert "https://sushi-relay.example.workers.dev" in out


def test_funnel_flag_requires_running_tailscale(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`--funnel` fails fast with TunnelError (exit 1) when Tailscale is unavailable."""
    monkeypatch.setattr("start_tunnel.shutil.which", lambda _name: None)
    rc = tunnel_main(["--funnel", "--port", "8090"])
    assert rc == 1
