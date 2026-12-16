"""Phase 4 integrated gate (offline default + --live / --live-soak / --browser-e2e)."""

from __future__ import annotations

import argparse
import ast
import asyncio
import importlib.util
import os
import socket
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path

import httpx
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = REPO_ROOT / "src"
for _path in (str(REPO_ROOT), str(SRC_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from scripts.soak_runner import run_accelerated_soak, run_chaos_drill, run_live_soak  # noqa: E402
from sushi.body.fast_path import FastPathRouter, OSHandlers  # noqa: E402
from sushi.body.path_jail import PathJailViolation, resolve_jailed_relative_path  # noqa: E402
from sushi.body.safety import SafetyGate  # noqa: E402
from sushi.body.watchdog import kill_proc_tree, process_tree_rss_mb  # noqa: E402
from sushi.core.config import SushiConfig, load_config  # noqa: E402
from sushi.core.memory import MemoryStore  # noqa: E402
from sushi.core.redaction import redact_secrets  # noqa: E402
from sushi.core.router import LLMRouter  # noqa: E402
from sushi.server.app import create_app  # noqa: E402

TARGET_RSS_MB = 1024.0
HARD_RSS_MB = 1536.0
MAX_FAST_PATH_P99_MS = 50.0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI options for the Phase 4 verification gate."""
    parser = argparse.ArgumentParser(description="Project Sushi Phase 4 Verification Gate.")
    parser.add_argument(
        "--skip-suite",
        action="store_true",
        help="Skip full pytest/ruff/mypy subprocesses (run offline behavioral & soak gates).",
    )
    parser.add_argument(
        "--live",
        action="store_true",
        help="Run optional live Phase 4 binary and microphone hardware smoke checks.",
    )
    parser.add_argument(
        "--live-soak",
        type=float,
        default=0.0,
        help="Optional live out-of-process soak duration in minutes (default: 0 = disabled).",
    )
    parser.add_argument(
        "--browser-e2e",
        action="store_true",
        help="Run PWA approval card E2E checks against the static shell and backend.",
    )
    return parser.parse_args(argv)


def _subprocess_env() -> dict[str, str]:
    env = dict(os.environ)
    existing = env.get("NO_PROXY", "")
    parts = [p.strip() for p in existing.split(",") if p.strip()]
    for host in ("127.0.0.1", "localhost"):
        if host not in parts:
            parts.append(host)
    env["NO_PROXY"] = ",".join(parts)
    env["no_proxy"] = env["NO_PROXY"]
    return env


def _run_cmd(cmd: list[str], *, label: str) -> None:
    print(f"\n[verify_phase4] === {label} ===", flush=True)
    proc = subprocess.run(
        cmd,
        cwd=REPO_ROOT,
        env=_subprocess_env(),
        capture_output=True,
        text=True,
        shell=False,
        check=False,
    )
    if proc.stdout:
        print(proc.stdout, end="", flush=True)
    if proc.stderr:
        print(proc.stderr, file=sys.stderr, end="", flush=True)
    combined = (proc.stdout or "") + (proc.stderr or "")
    if proc.returncode != 0 or "FAIL Required test coverage" in combined:
        raise RuntimeError(f"{label} failed (exit={proc.returncode})")


def _assert_fast_path_p99(p99_ms: float) -> None:
    if p99_ms >= MAX_FAST_PATH_P99_MS:
        raise RuntimeError(f"Fast-path p99 {p99_ms:.3f} ms >= {MAX_FAST_PATH_P99_MS:.1f} ms")


def _assert_rss_bounds(rss_mb: float) -> None:
    if rss_mb > HARD_RSS_MB:
        raise RuntimeError(f"Live RSS {rss_mb:.2f} MB exceeded HARD cap {HARD_RSS_MB:.0f} MB")
    if rss_mb > TARGET_RSS_MB:
        raise RuntimeError(f"Live RSS {rss_mb:.2f} MB exceeded target {TARGET_RSS_MB:.0f} MB")


def _make_temp_config(tmp_path: Path, **overrides: object) -> SushiConfig:
    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("# SOUL\nVerify Phase 4", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("# USER\nOwner", encoding="utf-8")
    defaults: dict[str, object] = {
        "app_secret": "verify-phase4-secret",
        "gemini_api_key": "test-gemini-key",
        "groq_api_key": "test-groq-key",
        "ntfy_topic": "sushi-verify-alerts",
        "data_dir": data_dir,
        "config_dir": cfg_dir,
    }
    defaults.update(overrides)
    return SushiConfig(**defaults)  # type: ignore[arg-type]


def _check_no_torch_installed() -> None:
    if importlib.util.find_spec("torch") is not None:
        raise RuntimeError("Forbidden dependency 'torch' detected in environment.")
    if importlib.util.find_spec("torchaudio") is not None:
        raise RuntimeError("Forbidden dependency 'torchaudio' detected in environment.")
    print("[verify_phase4] Zero PyTorch/torchaudio confirmed.")


def _check_fast_path_benchmark() -> float:
    async def _bench() -> float:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            cfg = _make_temp_config(Path(tmp))
            mem = MemoryStore(data_dir=cfg.data_dir, config_dir=cfg.config_dir, root_dir=Path(tmp))
            client = httpx.AsyncClient(
                transport=httpx.MockTransport(lambda _r: httpx.Response(500)),
                trust_env=False,
            )
            _ = LLMRouter(cfg, client=client)
            try:
                gate = SafetyGate(mem)
                vol = [50]
                handlers = OSHandlers(
                    now_fn=lambda: datetime(2026, 12, 2, 10, 0, tzinfo=UTC),
                    battery_fn=lambda: (85, True, None),
                    cpu_percent_fn=lambda: 10.0,
                    ram_percent_fn=lambda: 35.0,
                    get_volume_fn=lambda: vol[0],
                    set_volume_fn=lambda v: vol.__setitem__(0, v) or v,
                    set_mute_fn=lambda m: m,
                    launch_app_fn=lambda a: f"Launched {a}",
                    focus_window_fn=lambda t: t,
                )
                fp = FastPathRouter(safety_gate=gate, handlers=handlers)
                queries = [
                    "what time is it",
                    "today's date",
                    "battery status",
                    "12 * 12",
                    "set volume 45",
                    "open notepad",
                    "explain quantum entanglement",
                ]
                latencies: list[float] = []
                for idx in range(1000):
                    q = queries[idx % len(queries)]
                    t0 = time.perf_counter()
                    await fp.handle(q)
                    latencies.append((time.perf_counter() - t0) * 1000.0)
                latencies.sort()
                p99 = latencies[989]
                p50 = latencies[499]
                print(
                    f"[verify_phase4] Fast-path 1000-query benchmark: "
                    f"p50={p50:.3f} ms, p99={p99:.3f} ms (< {MAX_FAST_PATH_P99_MS:.0f} ms)"
                )
                _assert_fast_path_p99(p99)
                return p99
            finally:
                await client.aclose()
                mem.close()

    return asyncio.run(_bench())


def _scan_ast_no_shell_true() -> None:
    for root_dir in (REPO_ROOT / "src", REPO_ROOT / "scripts"):
        for py_file in root_dir.rglob("*.py"):
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            for node in ast.walk(tree):
                if isinstance(node, ast.Call):
                    for kw in node.keywords:
                        if (
                            kw.arg == "shell"
                            and isinstance(kw.value, ast.Constant)
                            and kw.value.value is True
                        ):
                            raise RuntimeError(f"Forbidden shell=True found in {py_file}")
                    if isinstance(node.func, ast.Attribute) and node.func.attr in {
                        "create_subprocess_shell",
                        "system",
                    }:
                        raise RuntimeError(f"Forbidden shell call {node.func.attr} in {py_file}")


def _check_adversarial_security_suite() -> None:
    # 1. Static AST shell=False enforcement across src/ and scripts/
    _scan_ast_no_shell_true()

    # 2. Central secret scrubber verification
    cfg_sec = SushiConfig(
        app_secret="verify-sec-pin-999",
        gemini_api_key="AIzaSyPhase4VerifySecretKey",
        groq_api_key="gsk_phase4VerifyGroqKey123",
        ntfy_server="https://ntfy.sh",
        ntfy_topic="sushi_secret_topic_42",
    )
    scrubbed = redact_secrets(
        "url=https://ntfy.sh/sushi_secret_topic_42 key=AIzaSyPhase4VerifySecretKey "
        "groq=gsk_phase4VerifyGroqKey123 Authorization: Bearer tok12345678",
        config=cfg_sec,
    )
    for leaked in (
        "sushi_secret_topic_42",
        "AIzaSyPhase4VerifySecretKey",
        "gsk_phase4VerifyGroqKey123",
        "tok12345678",
    ):
        if leaked in scrubbed:
            raise RuntimeError(f"Secret redaction failed for '{leaked}'")

    # 3. Canonical Windows path-jail checks
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        ws = Path(tmp) / "workspace"
        ws.mkdir()
        for bad_path in (
            "../escape.txt",
            "note.txt:ads",
            "CON.txt",
            r"\\server\share\x.txt",
            "config/app.yaml",
        ):
            try:
                resolve_jailed_relative_path(ws, bad_path)
            except PathJailViolation:
                pass
            else:
                raise RuntimeError(f"Path jail failed to reject '{bad_path}'")

        # 4. ASGI security headers, POST CSRF, and cookie-WS empty-Origin CSWSH reject
        cfg = _make_temp_config(Path(tmp))
        mem = MemoryStore(data_dir=cfg.data_dir, config_dir=cfg.config_dir, root_dir=Path(tmp))
        http_client = httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _r: httpx.Response(500)),
            trust_env=False,
        )
        router = LLMRouter(cfg, client=http_client)
        app = create_app(cfg, memory=mem, router=router, stt_client=http_client)
        try:
            with TestClient(app) as tc:
                health = tc.get("/api/health")
                if health.headers.get("x-content-type-options") != "nosniff":
                    raise RuntimeError("Missing X-Content-Type-Options: nosniff header.")
                if health.headers.get("x-frame-options") != "DENY":
                    raise RuntimeError("Missing X-Frame-Options: DENY header.")
                csp = health.headers.get("content-security-policy", "")
                if "'unsafe-inline'" in csp or "default-src 'self'" not in csp:
                    raise RuntimeError(f"Invalid CSP header: {csp}")

                csrf_res = tc.post(
                    "/api/auth/login",
                    json={"secret": cfg.app_secret},
                    headers={"Origin": "https://evil.example"},
                )
                if csrf_res.status_code != 403:
                    raise RuntimeError(
                        f"Cross-origin POST was not rejected: {csrf_res.status_code}"
                    )

                login_res = tc.post("/api/auth/login", json={"secret": cfg.app_secret})
                if login_res.status_code != 200:
                    raise RuntimeError("Login failed during adversarial security check.")

                ws_accepted = False
                try:
                    with tc.websocket_connect("/ws"):
                        ws_accepted = True
                except WebSocketDisconnect:
                    pass
                if ws_accepted:
                    raise RuntimeError("Cookie-authenticated /ws without Origin was accepted.")
        finally:
            asyncio.run(http_client.aclose())
            mem.close()

    print("[verify_phase4] Adversarial security suite (AST/path-jail/redaction/CSWSH/CSRF) PASSED.")


def _check_accelerated_soak() -> None:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        tmp_path = Path(tmp)
        analysis = asyncio.run(
            run_accelerated_soak(
                cycles=8,
                telemetry_path=tmp_path / "soak.jsonl",
                work_dir=tmp_path / "soak_env",
                wal_churn_writes=30,
            )
        )
        if not analysis.ok:
            raise RuntimeError(f"Accelerated soak failed: {analysis.failures}")
        chaos = asyncio.run(run_chaos_drill(work_dir=tmp_path / "chaos"))
        if not chaos.get("ok"):
            raise RuntimeError(f"Chaos drill failed: {chaos}")
        print(
            f"[verify_phase4] Accelerated soak PASSED "
            f"(steady_rss={analysis.steady_rss_mb:.2f} MB, delta={analysis.rss_delta_mb:.2f} MB, "
            f"max_wal={analysis.max_wal_mb:.2f} MB, max_lag={analysis.max_loop_lag_ms:.2f} ms, "
            f"chaos_hard_kills={chaos['hard_kills']})."
        )


def _pick_free_port(preferred: int = 8097) -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        if sock.connect_ex(("127.0.0.1", preferred)) != 0:
            return preferred
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _check_integrated_live_rss_mb() -> float:
    port = _pick_free_port()
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        tmp_path = Path(tmp)
        data_dir = tmp_path / "data"
        config_dir = tmp_path / "config"
        config_dir.mkdir()
        (config_dir / "SOUL.md").write_text("You are Sushi.", encoding="utf-8")
        (config_dir / "USER.md.template").write_text("Name: Verify", encoding="utf-8")

        runner_code = (
            "import uvicorn\n"
            "from sushi.core.config import SushiConfig\n"
            "from sushi.server.app import create_app\n"
            f"cfg = SushiConfig(data_dir={repr(str(data_dir))}, "
            f"config_dir={repr(str(config_dir))}, "
            "app_secret='verify-phase4', wake_enabled=False)\n"
            "app = create_app(cfg)\n"
            f"uvicorn.run(app, host='127.0.0.1', port={port}, log_level='warning')\n"
        )
        proc = subprocess.Popen(
            [sys.executable, "-c", runner_code],
            cwd=REPO_ROOT,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        try:
            deadline = time.monotonic() + 30.0
            with httpx.Client(
                base_url=f"http://127.0.0.1:{port}",
                timeout=2.0,
                trust_env=False,
            ) as client:
                while True:
                    try:
                        res = client.get("/api/health")
                        if res.status_code == 200:
                            break
                    except httpx.HTTPError:
                        pass
                    if time.monotonic() > deadline:
                        raise RuntimeError("Integrated Phase 4 server failed health check.")
                    time.sleep(0.2)
            rss_mb = process_tree_rss_mb(proc.pid)
            print(
                f"[verify_phase4] Integrated live Phase 4 server RSS: {rss_mb:.2f} MB "
                f"(target <= {TARGET_RSS_MB:.0f} MB, hard cap {HARD_RSS_MB:.0f} MB)"
            )
            _assert_rss_bounds(rss_mb)
            return rss_mb
        finally:
            kill_proc_tree(proc.pid)
            if proc.stdout is not None:
                proc.stdout.close()


def _check_live_smoke() -> None:
    from sushi.bridge import BridgeUnavailableError, resolve_agy_executable
    from sushi.voice.clap_vad import select_input_stream_params

    env_path = REPO_ROOT / ".env"
    cfg = load_config(env_file=env_path if env_path.is_file() else None)
    try:
        exe = resolve_agy_executable(cfg.agy_bin)
        ver = subprocess.run(
            [exe, "--version"],
            shell=False,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=5.0,
            check=False,
        )
        ver_str = (ver.stdout or ver.stderr or "unknown").strip().splitlines()[0]
        print(f"[verify_phase4 --live] Resolved agy binary: {exe} (version={ver_str})")
    except BridgeUnavailableError as exc:
        print(f"[verify_phase4 --live] agy not present on PATH: {exc}")

    sr, dev, dev_name, def_sr = select_input_stream_params(device=cfg.resolved_mic_device)
    print(
        f"[verify_phase4 --live] Mic probe: device={dev!r} name='{dev_name}' "
        f"default_sr={def_sr:.0f}Hz selected_sr={sr}Hz"
    )


def main(argv: list[str] | None = None) -> int:
    """Run the Phase 4 verification gate and return 0 on success."""
    args = parse_args(argv)

    if not args.skip_suite:
        _run_cmd(
            [
                sys.executable,
                "-m",
                "pytest",
                "--cov=sushi.core",
                "--cov=sushi.server",
                "--cov=sushi.body",
                "--cov=sushi.voice",
                "--cov=sushi.verification",
                "--cov=sushi.bridge",
                "--cov=sushi.channels",
                "--cov=sushi.relay",
                "--cov-fail-under=85",
                "-v",
            ],
            label="Python pytest (>=85% coverage)",
        )
        _run_cmd([sys.executable, "-m", "ruff", "check", "."], label="ruff")
        _run_cmd([sys.executable, "-m", "mypy", "src"], label="mypy --strict")
        _run_cmd(
            [sys.executable, str(REPO_ROOT / "scripts" / "audit_harness_budget.py")],
            label="harness budget audit",
        )

    _check_no_torch_installed()
    p99_ms = _check_fast_path_benchmark()
    _check_adversarial_security_suite()
    _check_accelerated_soak()
    rss_mb = _check_integrated_live_rss_mb()

    if args.browser_e2e:
        _run_cmd(
            [sys.executable, "-m", "pytest", "tests/test_pwa_approvals_e2e.py", "-v"],
            label="PWA approvals E2E suite",
        )

    if args.live_soak > 0.0:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            soak_res = asyncio.run(
                run_live_soak(
                    duration_hours=args.live_soak / 60.0,
                    interval_s=2.0,
                    warmup_minutes=0.0,
                    telemetry_path=Path(tmp) / "live_soak.jsonl",
                )
            )
            if not soak_res.ok:
                raise RuntimeError(f"Live soak failed: {soak_res.failures}")

    if args.live:
        _check_live_smoke()

    print(
        f"\n[verify_phase4] ALL PHASE 4 CHECKS PASSED "
        f"(fast_path_p99={p99_ms:.3f} ms < {MAX_FAST_PATH_P99_MS:.0f} ms, "
        f"live_rss={rss_mb:.2f} MB <= {TARGET_RSS_MB:.0f} MB)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
