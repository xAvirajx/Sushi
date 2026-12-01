"""Phase 2 automated verification gate (offline-safe default + optional --live)."""

from __future__ import annotations

import argparse
import asyncio
import importlib.util
import io
import socket
import subprocess
import sys
import tempfile
import time
import wave
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import numpy as np

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from sushi.body.browser_harness import BrowserHarness  # noqa: E402
from sushi.body.cua_mcp import CuaMcpBridge, UiaAction  # noqa: E402
from sushi.body.fast_path import FastPathRouter, OSHandlers  # noqa: E402
from sushi.body.safety import ApprovalTimeoutError, SafetyGate  # noqa: E402
from sushi.body.watchdog import (  # noqa: E402
    WatchdogState,
    WatchdogSupervisor,
    kill_proc_tree,
    process_tree_rss_mb,
)
from sushi.core.config import SushiConfig  # noqa: E402
from sushi.core.memory import MemoryStore  # noqa: E402
from sushi.voice.clap_vad import (  # noqa: E402
    BLOCK_SAMPLES,
    SAMPLE_RATE,
    DoubleClapDetector,
    SileroVadGate,
)
from sushi.voice.wispr_bridge import WisprBridge  # noqa: E402

TARGET_RSS_MB = 384.0
HARD_RSS_MB = 500.0


def _run_cmd(cmd: list[str], *, label: str) -> None:
    print(f"\n[verify_phase2] === {label} ===", flush=True)
    proc = subprocess.run(
        cmd,
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.stdout:
        print(proc.stdout, end="", flush=True)
    if proc.stderr:
        print(proc.stderr, file=sys.stderr, end="", flush=True)
    if proc.returncode != 0 or "FAIL Required test coverage" in (proc.stdout + proc.stderr):
        raise RuntimeError(f"{label} failed with exit code {proc.returncode}")


def _make_temp_memory(tmp_path: Path) -> MemoryStore:
    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("# SOUL\nVerify", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("# USER\nOwner", encoding="utf-8")
    return MemoryStore(data_dir=data_dir, config_dir=cfg_dir, root_dir=tmp_path)


def _check_no_torch_installed() -> None:
    if importlib.util.find_spec("torch") is not None:
        raise RuntimeError("Forbidden dependency 'torch' detected in environment.")
    if importlib.util.find_spec("torchaudio") is not None:
        raise RuntimeError("Forbidden dependency 'torchaudio' detected in environment.")
    print("[verify_phase2] Zero PyTorch/torchaudio confirmed.")


def _check_fast_path_benchmark() -> float:
    async def _bench() -> float:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            mem = _make_temp_memory(Path(tmp))
            try:
                gate = SafetyGate(mem)
                vol = [50]
                handlers = OSHandlers(
                    now_fn=lambda: datetime(2026, 12, 1, 14, 30, tzinfo=UTC),
                    battery_fn=lambda: (80, True, None),
                    cpu_percent_fn=lambda: 12.0,
                    ram_percent_fn=lambda: 40.0,
                    get_volume_fn=lambda: vol[0],
                    set_volume_fn=lambda v: vol.__setitem__(0, v) or v,
                    set_mute_fn=lambda m: m,
                    launch_app_fn=lambda a: f"Launched {a}",
                    focus_window_fn=lambda t: t,
                )
                router = FastPathRouter(safety_gate=gate, handlers=handlers)
                queries = [
                    "what time is it",
                    "today's date",
                    "battery status",
                    "25 * 4",
                    "set volume 60",
                    "open notepad",
                    "explain quantum gravity",
                ]
                latencies: list[float] = []
                for idx in range(1000):
                    q = queries[idx % len(queries)]
                    t0 = time.perf_counter()
                    await router.handle(q)
                    latencies.append((time.perf_counter() - t0) * 1000.0)
                latencies.sort()
                p99 = latencies[989]
                p50 = latencies[499]
                print(
                    f"[verify_phase2] Fast-path 1000-query benchmark: "
                    f"p50={p50:.3f} ms, p99={p99:.3f} ms (< 50.0 ms)"
                )
                if p99 >= 50.0:
                    raise RuntimeError(f"Fast-path p99 {p99:.3f} ms >= 50.0 ms")
                return p99
            finally:
                mem.close()

    return asyncio.run(_bench())


def _check_red_tier_fail_closed() -> None:
    async def _run() -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            tmp_path = Path(tmp)
            mem = _make_temp_memory(tmp_path)
            gate = SafetyGate(mem)
            cfg = SushiConfig(data_dir=tmp_path / "data", config_dir=tmp_path / "config")
            try:
                cua = CuaMcpBridge(
                    config=cfg,
                    safety_gate=gate,
                    which_fn=lambda name: f"C:\\mock\\{name}.exe",
                    enum_windows_fn=lambda: [(1, "Notepad")],
                    amber_countdown_s=0.0,
                )
                try:
                    await cua.execute(
                        UiaAction(tool_name="click", args={"label": "Delete Production DB"}),
                        ttl_seconds=0.03,
                    )
                except ApprovalTimeoutError:
                    pass
                else:
                    raise RuntimeError("Red-tier Tier 2 delete did not fail closed.")

                browser = BrowserHarness(config=cfg, safety_gate=gate, amber_countdown_s=0.0)
                try:
                    await browser.submit_form("form#pay", ttl_seconds=0.03)
                except ApprovalTimeoutError:
                    pass
                else:
                    raise RuntimeError("Red-tier Tier 1 submit did not fail closed.")

                if gate.pending_event_count != 0:
                    raise RuntimeError(
                        f"SafetyGate leaked pending events: {gate.pending_event_count}"
                    )
                expired_count = mem._conn.execute(
                    "SELECT COUNT(*) FROM pending_approvals WHERE status = 'expired'"
                ).fetchone()[0]
                if expired_count != 2:
                    raise RuntimeError(f"Expected 2 expired approvals, got {expired_count}")
            finally:
                gate.close()
                mem.close()

    asyncio.run(_run())
    print("[verify_phase2] Red-tier fail-closed block & timeout PASSED.")


def _check_watchdog_caps_and_circuit() -> None:
    async def _run() -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            cfg = SushiConfig(
                data_dir=Path(tmp) / "data",
                config_dir=Path(tmp) / "config",
                ntfy_topic="verify-phase2",
                target_ram_mb=384,
                max_ram_mb=500,
            )
            samples = iter([220.0, 395.0, 510.0, 280.0, 512.0, 520.0])
            reaps: list[str] = []
            kills: list[int] = []
            alerts: list[str] = []
            now_box = [1000.0]

            async def _fake_alert(title: str, _msg: str) -> None:
                alerts.append(title)

            sup = WatchdogSupervisor(
                cfg,
                rss_fn=lambda _pid: next(samples),
                kill_fn=lambda pid: kills.append(pid) or True,
                soft_reap_fn=lambda: reaps.append("reap") or None,
                alert_fn=_fake_alert,
                clock=lambda: now_box[0],
            )
            s1 = await sup.poll_once(999)
            s2 = await sup.poll_once(999)
            s3 = await sup.poll_once(999)
            s4 = await sup.poll_once(999)
            s5 = await sup.poll_once(999)
            s6 = await sup.poll_once(999)

            if (
                s1.state != WatchdogState.HEALTHY
                or s2.state != WatchdogState.SOFT_REAP
                or s3.consecutive_hard_breaches != 1
                or s4.state != WatchdogState.HEALTHY
                or s5.consecutive_hard_breaches != 1
                or s6.state != WatchdogState.HARD_KILL_BACKOFF
                or kills != [999]
                or len(alerts) != 1
                or len(reaps) < 2
            ):
                raise RuntimeError("Watchdog soft/hard hysteresis check failed.")

    asyncio.run(_run())
    print("[verify_phase2] Watchdog 384 MB soft reap & 500 MB x2 hard-kill + ntfy PASSED.")


def _pcm_to_wav(samples: np.ndarray) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(samples.astype(np.int16).tobytes())
    return buf.getvalue()


def _check_voice_wake_pipeline() -> None:
    def _clap(peak: float = 0.8) -> np.ndarray:
        n = int(SAMPLE_RATE * 0.03)
        rng = np.random.default_rng(7)
        sig = rng.uniform(-1.0, 1.0, size=n) * np.hanning(n)
        sig = (sig / (float(np.max(np.abs(sig))) or 1.0)) * peak
        return (sig * 32767.0).astype(np.int16)

    def _sil(ms: float) -> np.ndarray:
        return np.zeros(int(SAMPLE_RATE * ms / 1000.0), dtype=np.int16)

    detector = DoubleClapDetector()
    pos = np.concatenate([_sil(160), _clap(), _sil(300), _clap(), _sil(200)])
    if len(detector.process_wav_bytes(_pcm_to_wav(pos))) != 1:
        raise RuntimeError("DoubleClapDetector failed on positive synthetic WAV.")

    noise = np.concatenate(
        [_sil(160), _clap(), _sil(80), _clap(), _sil(80), _clap(), _sil(200)]
    )
    if DoubleClapDetector().process_wav_bytes(_pcm_to_wav(noise)) != []:
        raise RuntimeError("DoubleClapDetector failed to reject keyboard chatter.")

    class _FakeOrt:
        def run(self, _names: Any, feed: dict[str, Any]) -> list[np.ndarray]:
            chunk = feed["input"][:, 64:]
            prob = 0.9 if float(np.max(np.abs(chunk))) > 0.1 else 0.02
            return [np.array([[prob]], dtype=np.float32), feed["state"]]

    vad = SileroVadGate(session=_FakeOrt())
    t = np.arange(BLOCK_SAMPLES, dtype=np.float32) / SAMPLE_RATE
    speech_blk = (0.5 * np.sin(2.0 * np.pi * 220.0 * t) * 32767.0).astype(np.int16)
    blocks = (
        [np.zeros(BLOCK_SAMPLES, dtype=np.int16) for _ in range(2)]
        + [speech_blk for _ in range(4)]
        + [np.zeros(BLOCK_SAMPLES, dtype=np.int16) for _ in range(25)]
    )
    wav_bytes = vad.capture_speech(iter(blocks))
    if not wav_bytes:
        raise RuntimeError("SileroVadGate returned empty WAV buffer.")

    async def _run_voice() -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            tmp_path = Path(tmp)
            mem = _make_temp_memory(tmp_path)
            try:
                gate = SafetyGate(mem)
                fp = FastPathRouter(
                    safety_gate=gate,
                    handlers=OSHandlers(
                        now_fn=lambda: datetime(2026, 12, 1, 15, 0, tzinfo=UTC)
                    ),
                )
                cfg = SushiConfig(
                    data_dir=tmp_path / "data",
                    config_dir=tmp_path / "config",
                    voice_backend="groq",
                    groq_api_key="verify-key",
                )

                def _mock_groq() -> httpx.AsyncClient:
                    return httpx.AsyncClient(
                        transport=httpx.MockTransport(
                            lambda _req: httpx.Response(200, json={"text": "what is the time"})
                        )
                    )

                bridge = WisprBridge(
                    config=cfg, fast_path=fp, http_client_factory=_mock_groq
                )
                res = await bridge.capture_and_route(wav_bytes=wav_bytes)
                if not (
                    res.fast_path and res.fast_path.matched and "3:00 PM" in res.fast_path.reply
                ):
                    raise RuntimeError(f"Voice fast-path round-trip failed: {res}")
            finally:
                mem.close()

    asyncio.run(_run_voice())
    print("[verify_phase2] Double-clap DSP + Silero VAD + Groq STT round-trip PASSED.")


def _pick_free_port(preferred: int = 8095) -> int:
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
            "import sushi.body.cua_mcp\n"
            "import sushi.body.browser_harness\n"
            "import sushi.voice.clap_vad\n"
            "import sushi.voice.wispr_bridge\n"
            f"cfg = SushiConfig(data_dir=r'{data_dir}', config_dir=r'{config_dir}', "
            "app_secret='verify-phase2')\n"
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
            deadline = time.monotonic() + 15.0
            with httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=2.0) as client:
                while True:
                    try:
                        res = client.get("/api/health")
                        if res.status_code == 200:
                            break
                    except httpx.HTTPError:
                        pass
                    if time.monotonic() > deadline:
                        raise RuntimeError("Integrated Phase 2 server failed health check.")
                    time.sleep(0.2)
            rss_mb = process_tree_rss_mb(proc.pid)
            print(
                f"[verify_phase2] Integrated live server+body+voice RSS: {rss_mb:.2f} MB "
                f"(target <= {TARGET_RSS_MB:.0f} MB, hard cap {HARD_RSS_MB:.0f} MB)"
            )
            if rss_mb > HARD_RSS_MB:
                raise RuntimeError(f"Live RSS {rss_mb:.2f} MB exceeded HARD cap {HARD_RSS_MB} MB")
            if rss_mb > TARGET_RSS_MB:
                raise RuntimeError(f"Live RSS {rss_mb:.2f} MB exceeded target {TARGET_RSS_MB} MB")
            return rss_mb
        finally:
            kill_proc_tree(proc.pid)
            if proc.stdout is not None:
                proc.stdout.close()


def _check_session1_installer_dry_run() -> None:
    ps1 = REPO_ROOT / "scripts" / "install_session1_task.ps1"
    if not ps1.is_file():
        raise RuntimeError(f"Missing {ps1}")
    if sys.platform == "win32":
        proc = subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(ps1),
                "-DryRun",
            ],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0 or "Interactive" not in proc.stdout:
            raise RuntimeError(f"install_session1_task.ps1 -DryRun failed: {proc.stderr}")
    print("[verify_phase2] Session 1 Task Scheduler installer (-DryRun) PASSED.")


def _check_live_session1_hardware() -> None:
    from sushi.body.os_primitives import get_master_volume, list_windows

    windows = list_windows()
    vol = get_master_volume()
    print(f"[verify_phase2 --live] visible_windows={len(windows)}, master_volume={vol}%")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Project Sushi Phase 2 Verification Gate.")
    parser.add_argument(
        "--skip-suite",
        action="store_true",
        help="Skip pytest/ruff/mypy subprocesses (run fast offline behavioral & RSS gates only).",
    )
    parser.add_argument(
        "--live",
        action="store_true",
        help="Run optional live Windows Session 1 desktop checks.",
    )
    args = parser.parse_args(argv)

    if not args.skip_suite:
        _run_cmd(
            [
                sys.executable,
                "-m",
                "pytest",
                "--cov=sushi.body",
                "--cov=sushi.voice",
                "--cov=sushi.core",
                "--cov=sushi.server",
                "--cov-fail-under=85",
                "-v",
            ],
            label="Python pytest (>=85% coverage)",
        )
        _run_cmd([sys.executable, "-m", "ruff", "check", "src", "tests", "scripts"], label="ruff")
        _run_cmd([sys.executable, "-m", "mypy", "src"], label="mypy --strict")

    _check_no_torch_installed()
    p99_ms = _check_fast_path_benchmark()
    _check_red_tier_fail_closed()
    _check_watchdog_caps_and_circuit()
    _check_voice_wake_pipeline()
    _check_session1_installer_dry_run()
    rss_mb = _check_integrated_live_rss_mb()

    if args.live:
        _check_live_session1_hardware()

    print(
        f"\n[verify_phase2] ALL PHASE 2 CHECKS PASSED "
        f"(fast_path_p99={p99_ms:.3f} ms < 50 ms, "
        f"live_rss={rss_mb:.2f} MB <= {TARGET_RSS_MB:.0f} MB)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
