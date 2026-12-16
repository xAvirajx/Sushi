"""Phase 1B automated verification gate for Project Sushi (`SUSHI_MODE=local` + `hybrid`)."""

from __future__ import annotations

import json
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx
import psutil

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from sushi.relay.middleware import (  # noqa: E402
    ORIGIN_SIGNATURE_HEADER,
    ORIGIN_TIMESTAMP_HEADER,
    sign_origin_headers,
    verify_origin_headers,
)

TARGET_RSS_MB = 1024.0
HARD_RSS_MB = 1536.0


def _run_cmd(cmd: list[str], *, label: str, cwd: Path = REPO_ROOT) -> None:
    print(f"\n[verify_phase1b] === {label} ===")
    proc = subprocess.run(cmd, cwd=cwd, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"{label} failed with exit code {proc.returncode}")


def _pick_free_port(preferred: int = 8090) -> int:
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


def _terminate_proc(proc: subprocess.Popen[str]) -> None:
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


def _wait_for_health(
    base_url: str, *, relay_secret: str | None = None, timeout_s: float = 30.0
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_s
    with httpx.Client(base_url=base_url, timeout=2.0) as client:
        while True:
            try:
                headers = (
                    sign_origin_headers(relay_secret, "GET", "/api/health", b"")
                    if relay_secret
                    else {}
                )
                res = client.get("/api/health", headers=headers)
                if res.status_code == 200:
                    return dict(res.json())
            except httpx.HTTPError:
                pass
            if time.monotonic() > deadline:
                raise RuntimeError(
                    f"Server at {base_url} failed to become healthy within {timeout_s}s."
                )
            time.sleep(0.2)


def _assert_rss_within_budget(rss_mb: float, label: str) -> None:
    print(
        f"[verify_phase1b] {label} RSS: {rss_mb:.2f} MB "
        f"(target <= {TARGET_RSS_MB:.0f} MB, hard cap {HARD_RSS_MB:.0f} MB)"
    )
    if rss_mb > HARD_RSS_MB:
        raise RuntimeError(f"{label} RSS {rss_mb:.2f} MB exceeded HARD cap {HARD_RSS_MB:.0f} MB")
    if rss_mb > TARGET_RSS_MB:
        raise RuntimeError(f"{label} RSS {rss_mb:.2f} MB exceeded target {TARGET_RSS_MB:.0f} MB")


def _check_local_mode_server() -> float:
    print("\n[verify_phase1b] === Live SUSHI_MODE=local Regression & RSS Check ===")
    port = _pick_free_port(8090)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        tmp_path = Path(tmp)
        env_path = tmp_path / ".env"
        data_dir = tmp_path / "data"
        config_dir = tmp_path / "config"
        config_dir.mkdir()
        (config_dir / "SOUL.md").write_text("You are Sushi.", encoding="utf-8")
        (config_dir / "USER.md.template").write_text("Name: Verify", encoding="utf-8")

        app_secret = "verify-local-secret"
        env_path.write_text(
            f"SUSHI_MODE=local\n"
            f"SUSHI_APP_SECRET={app_secret}\n"
            f"SUSHI_DATA_DIR={data_dir}\n"
            f"SUSHI_CONFIG_DIR={config_dir}\n",
            encoding="utf-8",
        )
        env = os.environ.copy()
        env.update(
            {
                "SUSHI_MODE": "local",
                "SUSHI_APP_SECRET": app_secret,
                "SUSHI_DATA_DIR": str(data_dir),
                "SUSHI_CONFIG_DIR": str(config_dir),
            }
        )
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
            health = _wait_for_health(base_url)
            if health.get("mode") != "local":
                raise RuntimeError(f"Expected local mode, got {health}")
            with httpx.Client(base_url=base_url, timeout=5.0) as client:
                res = client.post("/api/auth/login", json={"secret": app_secret})
                if res.status_code != 200:
                    raise RuntimeError(f"Local login failed without Origin Auth: {res.status_code}")
            rss_mb = _measure_process_tree_rss_mb(proc.pid)
            _assert_rss_within_budget(rss_mb, "SUSHI_MODE=local")
            return rss_mb
        finally:
            _terminate_proc(proc)


def _check_hybrid_e2e_wake_drain_and_rss() -> float:
    print("\n[verify_phase1b] === Live SUSHI_MODE=hybrid OriginAuth + Wake-Drain E2E ===")
    relay_secret = "verify-phase1b-relay-secret"
    app_secret = "verify-phase1b-app-secret"

    queue_items: list[dict[str, Any]] = [
        {
            "id": 1,
            "idempotency_key": "e2e-item-1",
            "session_id": "verify-hybrid",
            "kind": "chat",
            "payload": {"text": "Queued chat turn 1"},
            "created_at": 100,
            "expires_at": 9_999_999_999,
        },
        {
            "id": 2,
            "idempotency_key": "e2e-item-2",
            "session_id": "verify-hybrid",
            "kind": "voice_transcript",
            "payload": {"text": "Queued voice turn 2"},
            "created_at": 101,
            "expires_at": 9_999_999_999,
        },
        {
            "id": 3,
            "idempotency_key": "e2e-item-3",
            "session_id": "verify-hybrid",
            "kind": "action",
            "payload": {"text": "Queued action turn 3"},
            "created_at": 102,
            "expires_at": 9_999_999_999,
        },
    ]
    state: dict[str, Any] = {
        "acked_ids": set(),
        "ack_calls": 0,
        "queue_calls": 0,
    }
    lock = threading.Lock()

    class MockRelayHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def _send_json(self, code: int, payload: dict[str, Any]) -> None:
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            if not self.path.startswith("/api/relay/queue"):
                self._send_json(404, {"detail": "not found"})
                return
            ok, reason = verify_origin_headers(
                relay_secret=relay_secret,
                method="GET",
                path_and_query=self.path,
                body=b"",
                timestamp_raw=self.headers.get(ORIGIN_TIMESTAMP_HEADER),
                signature_raw=self.headers.get(ORIGIN_SIGNATURE_HEADER),
            )
            if not ok:
                self._send_json(401, {"detail": reason})
                return
            with lock:
                state["queue_calls"] += 1
                acked: set[int] = state["acked_ids"]
                remaining = [item for item in queue_items if item["id"] not in acked]
            self._send_json(200, {"items": remaining})

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(length) if length > 0 else b""
            if self.path != "/api/relay/ack":
                self._send_json(404, {"detail": "not found"})
                return
            ok, reason = verify_origin_headers(
                relay_secret=relay_secret,
                method="POST",
                path_and_query=self.path,
                body=body,
                timestamp_raw=self.headers.get(ORIGIN_TIMESTAMP_HEADER),
                signature_raw=self.headers.get(ORIGIN_SIGNATURE_HEADER),
            )
            if not ok:
                self._send_json(401, {"detail": reason})
                return
            with lock:
                state["ack_calls"] += 1
                # Inject a transient 503 on first ack to prove SQLite idempotency on retry
                if state["ack_calls"] == 1:
                    self._send_json(503, {"detail": "simulated transient wifi drop"})
                    return
                data = json.loads(body.decode("utf-8"))
                acked_now = 0
                for item_id in data.get("ids", []):
                    if int(item_id) not in state["acked_ids"]:
                        state["acked_ids"].add(int(item_id))
                        acked_now += 1
            self._send_json(200, {"acked": acked_now})

    worker_server = ThreadingHTTPServer(("127.0.0.1", 0), MockRelayHandler)
    worker_port = worker_server.server_address[1]
    worker_thread = threading.Thread(target=worker_server.serve_forever, daemon=True)
    worker_thread.start()

    server_port = _pick_free_port(8091)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        tmp_path = Path(tmp)
        env_path = tmp_path / ".env"
        data_dir = tmp_path / "data"
        config_dir = tmp_path / "config"
        config_dir.mkdir()
        (config_dir / "SOUL.md").write_text("You are Sushi.", encoding="utf-8")
        (config_dir / "USER.md.template").write_text("Name: Verify", encoding="utf-8")

        relay_url = f"http://127.0.0.1:{worker_port}"
        env_path.write_text(
            f"SUSHI_MODE=hybrid\n"
            f"SUSHI_APP_SECRET={app_secret}\n"
            f"SUSHI_RELAY_URL={relay_url}\n"
            f"SUSHI_RELAY_SECRET={relay_secret}\n"
            f"SUSHI_RELAY_DRAIN_INTERVAL_S=1\n"
            f"SUSHI_DATA_DIR={data_dir}\n"
            f"SUSHI_CONFIG_DIR={config_dir}\n",
            encoding="utf-8",
        )
        env = os.environ.copy()
        env.update(
            {
                "SUSHI_MODE": "hybrid",
                "SUSHI_APP_SECRET": app_secret,
                "SUSHI_RELAY_URL": relay_url,
                "SUSHI_RELAY_SECRET": relay_secret,
                "SUSHI_RELAY_DRAIN_INTERVAL_S": "1",
                "SUSHI_DATA_DIR": str(data_dir),
                "SUSHI_CONFIG_DIR": str(config_dir),
            }
        )

        proc = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "sushi",
                "start",
                "--host",
                "127.0.0.1",
                "--port",
                str(server_port),
                "--env-file",
                str(env_path),
            ],
            cwd=REPO_ROOT,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        base_url = f"http://127.0.0.1:{server_port}"
        try:
            health = _wait_for_health(base_url, relay_secret=relay_secret)
            if health.get("mode") != "hybrid" or health.get("laptop_online") is not True:
                raise RuntimeError(f"Unexpected hybrid health payload: {health}")

            with httpx.Client(base_url=base_url, timeout=5.0) as client:
                # Direct unsigned Funnel /api/health and /api/auth/login MUST be rejected with 401
                unauth_health = client.get("/api/health")
                if unauth_health.status_code != 401:
                    raise RuntimeError(
                        "Expected 401 for unsigned hybrid /api/health, "
                        f"got {unauth_health.status_code}"
                    )
                unauth = client.post("/api/auth/login", json={"secret": app_secret})
                if unauth.status_code != 401:
                    raise RuntimeError(
                        f"Expected 401 for unsigned hybrid login, got {unauth.status_code}"
                    )

                # Signed Worker Origin hit MUST succeed with 200
                body = json.dumps({"secret": app_secret}).encode("utf-8")
                hdrs = sign_origin_headers(relay_secret, "POST", "/api/auth/login", body)
                signed = client.post(
                    "/api/auth/login",
                    content=body,
                    headers={"Content-Type": "application/json", **hdrs},
                )
                if signed.status_code != 200:
                    raise RuntimeError(
                        f"Signed hybrid login failed: {signed.status_code} {signed.text}"
                    )

            # Wait up to 12s for WakeDrainWorker (5s backoff after first 503 ack) to ack all 3 items
            deadline = time.monotonic() + 12.0
            while time.monotonic() < deadline:
                with lock:
                    if state["acked_ids"] == {1, 2, 3}:
                        break
                time.sleep(0.25)
            else:
                raise RuntimeError(f"WakeDrainWorker did not ack all items in time: {state}")

            # Verify strict FIFO insertion & zero duplicates in SQLite
            db_path = data_dir / "sushi.db"
            conn = sqlite3.connect(db_path)
            try:
                msgs = [
                    r[0]
                    for r in conn.execute(
                        "SELECT content FROM messages "
                        "WHERE session_id = 'verify-hybrid' ORDER BY id ASC"
                    ).fetchall()
                ]
                processed_count = conn.execute(
                    "SELECT COUNT(*) FROM processed_relay_events"
                ).fetchone()[0]
            finally:
                conn.close()

            expected = [
                "Queued chat turn 1",
                "Queued voice turn 2",
                "Queued action turn 3",
            ]
            if msgs != expected or processed_count != 3:
                raise RuntimeError(
                    f"Wake-drain FIFO/idempotency mismatch: "
                    f"msgs={msgs}, processed={processed_count}"
                )

            rss_mb = _measure_process_tree_rss_mb(proc.pid)
            _assert_rss_within_budget(rss_mb, "SUSHI_MODE=hybrid")
            print(
                "[verify_phase1b] Hybrid E2E OriginAuth + Wake-Drain FIFO/idempotency PASSED."
            )
            return rss_mb
        finally:
            _terminate_proc(proc)
            worker_server.shutdown()
            worker_server.server_close()


def main() -> int:
    """Run all Phase 1B automated verification gates."""
    _run_cmd(
        [
            sys.executable,
            "-m",
            "pytest",
            "--cov=sushi.core",
            "--cov=sushi.server",
            "--cov=sushi.channels",
            "--cov=sushi.relay",
            "--cov-fail-under=85",
            "-v",
        ],
        label="Python pytest (>=85% coverage)",
    )
    _run_cmd(
        [sys.executable, "-m", "ruff", "check", "src", "tests", "scripts"],
        label="ruff check",
    )
    _run_cmd([sys.executable, "-m", "mypy", "src"], label="mypy --strict")

    npm_bin = shutil.which("npm")
    if npm_bin is None:
        raise RuntimeError("npm CLI not found on PATH; cannot run relay/ Vitest suite.")
    relay_dir = REPO_ROOT / "relay"
    _run_cmd([npm_bin, "run", "typecheck"], label="relay/ tsc --noEmit", cwd=relay_dir)
    _run_cmd([npm_bin, "test"], label="relay/ vitest run", cwd=relay_dir)

    local_rss = _check_local_mode_server()
    hybrid_rss = _check_hybrid_e2e_wake_drain_and_rss()

    print(
        f"\n[verify_phase1b] ALL CHECKS PASSED "
        f"(local_rss={local_rss:.2f} MB, hybrid_rss={hybrid_rss:.2f} MB <= {TARGET_RSS_MB:.0f} MB)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
