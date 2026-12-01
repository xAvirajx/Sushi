"""HTTPS tunnel launcher for the Installable Sushi PWA (Tailscale Serve -> cloudflared)."""

from __future__ import annotations

import argparse
import io
import json
import re
import shutil
import subprocess
import sys
from typing import Literal

import qrcode

TunnelProvider = Literal["tailscale", "cloudflared"]
_TRYCLOUDFLARE_RE = re.compile(r"https://[a-zA-Z0-9-]+\.trycloudflare\.com")


class TunnelError(RuntimeError):
    """Raised when no supported tunnel provider is available or fails to start."""


def extract_trycloudflare_url(text: str) -> str | None:
    """Extract a `https://*.trycloudflare.com` URL from cloudflared output."""
    match = _TRYCLOUDFLARE_RE.search(text)
    return match.group(0) if match else None


def extract_tailscale_https_url(status_json: str) -> str | None:
    """Parse `tailscale status --json` output for a running Tailnet HTTPS origin."""
    try:
        data = json.loads(status_json)
    except ValueError:
        return None
    if not isinstance(data, dict) or data.get("BackendState") != "Running":
        return None
    self_node = data.get("Self")
    if not isinstance(self_node, dict):
        return None
    dns_name = str(self_node.get("DNSName", "")).strip().rstrip(".")
    if not dns_name:
        return None
    return f"https://{dns_name}"


def select_provider(
    *,
    requested: str,
    tailscale_bin: str | None,
    tailscale_running: bool,
    cloudflared_bin: str | None,
) -> TunnelProvider:
    """Select the active HTTPS tunnel provider according to ADR-004 priority."""
    req = requested.strip().lower()
    if req == "tailscale":
        if not tailscale_bin:
            raise TunnelError("Tailscale CLI not found on PATH.")
        if not tailscale_running:
            raise TunnelError("Tailscale daemon is not in Running state.")
        return "tailscale"
    if req == "cloudflared":
        if not cloudflared_bin:
            raise TunnelError(
                "cloudflared CLI not found on PATH. "
                "Install via `winget install Cloudflare.cloudflared`."
            )
        return "cloudflared"
    if req != "auto":
        raise TunnelError(f"Unsupported tunnel provider '{requested}'.")

    if tailscale_bin and tailscale_running:
        return "tailscale"
    if cloudflared_bin:
        return "cloudflared"
    raise TunnelError(
        "Neither running Tailscale nor cloudflared was found. "
        "Install Tailscale (`tailscale up`) or `cloudflared`."
    )


def render_qr_ascii(url: str) -> str:
    """Render an ASCII/Unicode terminal QR code for `url`."""
    qr = qrcode.QRCode(border=2)
    qr.add_data(url)
    qr.make(fit=True)
    buf = io.StringIO()
    qr.print_ascii(out=buf, invert=True)
    return buf.getvalue()


def _probe_tailscale(tailscale_bin: str | None) -> str | None:
    if not tailscale_bin:
        return None
    proc = subprocess.run(
        [tailscale_bin, "status", "--json"],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        return None
    return extract_tailscale_https_url(proc.stdout)


def _print_banner(provider: TunnelProvider, url: str) -> None:
    print(f"\n[sushi-tunnel] Provider: {provider}")
    print(f"[sushi-tunnel] Open on phone: {url}\n")
    print(render_qr_ascii(url))


def start_tunnel(*, provider: str = "auto", port: int = 8090) -> int:
    """Start Tailscale Serve or cloudflared Quick Tunnel targeting 127.0.0.1:<port>."""
    tailscale_bin = shutil.which("tailscale")
    cloudflared_bin = shutil.which("cloudflared")
    tailscale_url = _probe_tailscale(tailscale_bin)

    chosen = select_provider(
        requested=provider,
        tailscale_bin=tailscale_bin,
        tailscale_running=tailscale_url is not None,
        cloudflared_bin=cloudflared_bin,
    )

    if chosen == "tailscale":
        assert tailscale_bin is not None and tailscale_url is not None
        res = subprocess.run(
            [tailscale_bin, "serve", "--bg", f"http://127.0.0.1:{port}"],
            check=False,
        )
        if res.returncode != 0:
            raise TunnelError(f"tailscale serve exited with code {res.returncode}")
        _print_banner("tailscale", tailscale_url)
        return 0

    assert cloudflared_bin is not None
    cmd = [cloudflared_bin, "tunnel", "--url", f"http://127.0.0.1:{port}"]
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    printed = False
    try:
        assert proc.stdout is not None
        for line in proc.stdout:
            sys.stdout.write(line)
            if not printed:
                found = extract_trycloudflare_url(line)
                if found:
                    _print_banner("cloudflared", found)
                    printed = True
        return proc.wait()
    except KeyboardInterrupt:
        proc.terminate()
        proc.wait(timeout=5)
        return 0


def main(argv: list[str] | None = None) -> int:
    """CLI entry point for `scripts/start_tunnel.py`."""
    parser = argparse.ArgumentParser(description="Expose local Sushi PWA over HTTPS.")
    parser.add_argument(
        "--provider",
        choices=("auto", "tailscale", "cloudflared"),
        default="auto",
        help="Tunnel provider preference (default: auto).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=8090,
        help="Local Sushi server port (default: 8090).",
    )
    args = parser.parse_args(argv)
    try:
        return start_tunnel(provider=args.provider, port=args.port)
    except TunnelError as exc:
        print(f"[sushi-tunnel] ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
