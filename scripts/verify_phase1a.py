"""Phase 1A automated verification gate for Project Sushi."""

from __future__ import annotations

import argparse
import asyncio
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx
import psutil

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from sushi.channels.urgent_alerts import AlertSkipped, send_urgent_alert  # noqa: E402
from sushi.core.config import BannedModelError, load_config, validate_model_allowed  # noqa: E402
from sushi.core.memory import MemoryStore  # noqa: E402
from sushi.core.router import ChatMessage, LLMRouter, TaskProfile  # noqa: E402

TARGET_RSS_MB = 1024.0
HARD_RSS_MB = 1536.0


def _run_cmd(cmd: list[str], *, label: str) -> None:
    print(f"\n[verify_phase1a] === {label} ===")
    proc = subprocess.run(cmd, cwd=REPO_ROOT, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"{label} failed with exit code {proc.returncode}")


def _check_banned_models() -> None:
    print("\n[verify_phase1a] === Banned Model Registry Check ===")
    banned = (
        ("github_models", None),
        ("llama-3.3-70b-versatile", "groq"),
        ("gemini-2.0-flash", "gemini"),
        ("llama3.1-70b", "cerebras"),
        ("mistral-large-latest", "mistral"),
    )
    for model, provider in banned:
        try:
            validate_model_allowed(model, provider=provider)
        except BannedModelError:
            continue
        raise RuntimeError(f"Banned model was NOT rejected: {provider}:{model}")
    print("[verify_phase1a] Banned models hard-rejected cleanly.")


def _check_memory_fts_roundtrip(data_dir: Path, config_dir: Path) -> None:
    print("\n[verify_phase1a] === Memory WAL+FTS5 Round-Trip ===")
    store = MemoryStore(data_dir=data_dir, config_dir=config_dir)
    try:
        store.add_message("verify", "user", "Remember my verification token alpha-omega-99.")
        hits = store.recall("alpha-omega-99", limit=3)
        if not any("alpha-omega-99" in h.content for h in hits):
            raise RuntimeError("FTS5 recall failed to retrieve inserted memory turn.")
        req = store.propose_tier3_write(
            session_id="verify",
            target_file="USER.md",
            new_content="# USER\nVerified: true\n",
            summary="Verify Red-tier gate",
        )
        resolved = store.resolve_approval(req.request_id, decision="approve")
        if resolved.status != "approved":
            raise RuntimeError(f"Expected approved status, got {resolved.status}")
    finally:
        store.close()
    print("[verify_phase1a] Memory WAL+FTS5 + Red-tier gate round-trip OK.")


def _pick_port(preferred: int = 8090) -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        if sock.connect_ex(("127.0.0.1", preferred)) != 0:
            return preferred
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _measure_process_tree_rss_mb(pid: int) -> float:
    proc = psutil.Process(pid)
    total_bytes = proc.memory_info().rss
    for child in proc.children(recursive=True):
        try:
            total_bytes += child.memory_info().rss
        except psutil.NoSuchProcess:
            continue
    return total_bytes / (1024.0 * 1024.0)


def _check_live_server_and_rss() -> float:
    print("\n[verify_phase1a] === Live Server Auth + RSS Check ===")
    port = _pick_port(8090)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        tmp_path = Path(tmp)
        env_path = tmp_path / ".env"
        data_dir = tmp_path / "data"
        config_dir = tmp_path / "config"
        config_dir.mkdir()
        (config_dir / "SOUL.md").write_text("You are Sushi.", encoding="utf-8")
        (config_dir / "USER.md.template").write_text("Name: Verify", encoding="utf-8")

        _check_memory_fts_roundtrip(data_dir, config_dir)

        test_secret = "verify-phase1a-secret"
        env_path.write_text(
            f"SUSHI_MODE=local\n"
            f"SUSHI_APP_SECRET={test_secret}\n"
            f"SUSHI_DATA_DIR={data_dir}\n"
            f"SUSHI_CONFIG_DIR={config_dir}\n",
            encoding="utf-8",
        )

        env = os.environ.copy()
        env["SUSHI_APP_SECRET"] = test_secret
        env["SUSHI_DATA_DIR"] = str(data_dir)
        env["SUSHI_CONFIG_DIR"] = str(config_dir)

        proc = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "sushi",
                "start",
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
                "--env-file",
                str(env_path),
            ],
            cwd=REPO_ROOT,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        base_url = f"http://127.0.0.1:{port}"
        try:
            deadline = time.monotonic() + 30.0
            with httpx.Client(base_url=base_url, timeout=2.0) as client:
                while True:
                    try:
                        r = client.get("/api/health")
                        if r.status_code == 200:
                            break
                    except httpx.HTTPError:
                        pass
                    if time.monotonic() > deadline:
                        raise RuntimeError("Sushi server failed to become healthy within 15s.")
                    time.sleep(0.2)

                bad = client.post("/api/auth/login", json={"secret": "wrong-secret"})
                if bad.status_code != 401:
                    raise RuntimeError(f"Expected 401 on bad secret, got {bad.status_code}")

                good = client.post("/api/auth/login", json={"secret": test_secret})
                if good.status_code != 200:
                    raise RuntimeError(f"Expected 200 on valid secret, got {good.status_code}")
                if client.get("/api/auth/me").status_code != 200:
                    raise RuntimeError("Cookie-authenticated /api/auth/me failed.")

                rss_mb = _measure_process_tree_rss_mb(proc.pid)
                print(
                    f"[verify_phase1a] Live server RSS on 127.0.0.1:{port}: "
                    f"{rss_mb:.2f} MB (target <= {TARGET_RSS_MB:.0f} MB, "
                    f"hard cap {HARD_RSS_MB:.0f} MB)"
                )
                if rss_mb > HARD_RSS_MB:
                    raise RuntimeError(
                        f"RSS {rss_mb:.2f} MB exceeded HARD cap {HARD_RSS_MB:.0f} MB"
                    )
                if rss_mb > TARGET_RSS_MB:
                    raise RuntimeError(
                        f"RSS {rss_mb:.2f} MB exceeded target {TARGET_RSS_MB:.0f} MB"
                    )
                return rss_mb
        finally:
            try:
                parent = psutil.Process(proc.pid)
                for child in parent.children(recursive=True):
                    child.terminate()
            except psutil.NoSuchProcess:
                pass
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
            if proc.stdout is not None:
                proc.stdout.close()


async def _run_live_smoke() -> None:
    print("\n[verify_phase1a] === Live Endpoint Smoke Check (--live) ===")
    cfg = load_config(env_file=REPO_ROOT / ".env")
    router = LLMRouter(cfg)
    try:
        res = await router.complete(
            [ChatMessage(role="user", content="Reply with one word: OK")],
            profile=TaskProfile.FAST,
            max_tokens=16,
        )
        print(f"[verify_phase1a] Live LLM OK: {res.provider}:{res.model} -> {res.text!r}")
    finally:
        await router.aclose()

    alert_res = await send_urgent_alert(
        cfg,
        title="Sushi Phase 1A Verify",
        message="Live Phase 1A verification passed.",
    )
    if isinstance(alert_res, AlertSkipped):
        print(f"[verify_phase1a] ntfy skipped: {alert_res.reason}")
    else:
        print(f"[verify_phase1a] ntfy sent: topic={alert_res.topic} status={alert_res.status_code}")


def main(argv: list[str] | None = None) -> int:
    """Run the Phase 1A verification suite."""
    parser = argparse.ArgumentParser(description="Verify Phase 1A acceptance gates.")
    parser.add_argument(
        "--live",
        action="store_true",
        help="Also run live Gemini/Groq/ntfy smoke checks using .env.",
    )
    args = parser.parse_args(argv)

    _run_cmd(
        [
            sys.executable,
            "-m",
            "pytest",
            "--cov=sushi.core",
            "--cov=sushi.server",
            "--cov=sushi.channels",
            "--cov-fail-under=85",
            "-v",
        ],
        label="pytest (>=85% coverage)",
    )
    _run_cmd(
        [sys.executable, "-m", "ruff", "check", "src", "tests", "scripts"],
        label="ruff check",
    )
    _run_cmd([sys.executable, "-m", "mypy", "src"], label="mypy --strict")
    _check_banned_models()
    rss_mb = _check_live_server_and_rss()

    if args.live:
        asyncio.run(_run_live_smoke())

    print(f"\n[verify_phase1a] ALL CHECKS PASSED (RSS={rss_mb:.2f} MB <= 1024 MB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
