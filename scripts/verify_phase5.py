"""Phase 5 master verification gate (offline default + --live / --live-sdk-bench)."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import importlib.util
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = REPO_ROOT / "src"
for _path in (str(REPO_ROOT), str(SRC_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from scripts.benchmark_agy_sdk import run_benchmark as run_sdk_benchmark  # noqa: E402
from sushi.body.fast_path import FastPathRouter, OSHandlers  # noqa: E402
from sushi.body.safety import SafetyGate  # noqa: E402
from sushi.body.watchdog import kill_proc_tree, process_tree_rss_mb  # noqa: E402
from sushi.bridge.antigravity import BackendExecutionResult  # noqa: E402
from sushi.bridge.batch import BatchRunner  # noqa: E402
from sushi.core.config import SushiConfig, load_config  # noqa: E402
from sushi.core.memory import MemoryStore  # noqa: E402
from sushi.core.router import LLMRouter  # noqa: E402

TARGET_RSS_MB = 1024.0
HARD_RSS_MB = 1536.0
MAX_FAST_PATH_P99_MS = 50.0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI flags for the Phase 5 master verification gate."""
    parser = argparse.ArgumentParser(description="Project Sushi Phase 5 Verification Gate.")
    parser.add_argument(
        "--skip-suite",
        action="store_true",
        help="Skip full pytest/ruff/mypy subprocesses (run offline behavioral & live RSS gates).",
    )
    parser.add_argument(
        "--live",
        action="store_true",
        help="Run optional live Phase 5 binary and microphone smoke checks.",
    )
    parser.add_argument(
        "--live-sdk-bench",
        action="store_true",
        help="Require live [agy-sdk] installation and enforce live SDK RSS gate.",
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
    print(f"\n[verify_phase5] === {label} ===", flush=True)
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
    (cfg_dir / "SOUL.md").write_text("# SOUL\nVerify Phase 5", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("# USER\nOwner", encoding="utf-8")
    defaults: dict[str, object] = {
        "app_secret": "verify-phase5-secret",
        "gemini_api_key": "sushi-verify-placeholder-key",
        "groq_api_key": "sushi-verify-groq-placeholder",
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
    print("[verify_phase5] Zero PyTorch/torchaudio confirmed.")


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
                    now_fn=lambda: datetime(2026, 12, 3, 1, 0, tzinfo=UTC),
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
                    f"[verify_phase5] Fast-path 1000-query benchmark: "
                    f"p50={p50:.3f} ms, p99={p99:.3f} ms (< {MAX_FAST_PATH_P99_MS:.0f} ms)"
                )
                _assert_fast_path_p99(p99)
                return p99
            finally:
                await client.aclose()
                mem.close()

    return asyncio.run(_bench())


def _git_cmd(cwd: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(cwd), *args],
        shell=False,
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout.strip()


def _check_batch_dry_run_zero_soft_denials() -> None:
    """Validate 1-target batch dry-run executes Target 0 only with zero stderr soft-denials."""

    class _DryRunStubBackend:
        async def execute(
            self,
            _request: Any,
            *,
            resolved_root: Path,
            timeout_s: float,
            **_kw: Any,
        ) -> BackendExecutionResult:
            _ = timeout_s
            (resolved_root / "src" / "a.py").write_text("VAL = 10\n", encoding="utf-8")
            return BackendExecutionResult(
                ok=True,
                exit_code=0,
                summary=json.dumps({"summary": "Updated target t1"}),
                stderr_excerpt="",
                soft_denials=(),
                conversation_id="dry-run-conv-1",
            )

    async def _run() -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            tmp_path = Path(tmp)
            repo = tmp_path / "repo"
            repo.mkdir()
            _git_cmd(repo, "init", "-b", "main")
            _git_cmd(repo, "config", "user.name", "Verify Phase5")
            _git_cmd(repo, "config", "user.email", "verify@example.com")
            (repo / "src").mkdir()
            (repo / "src" / "a.py").write_text("VAL = 1\n", encoding="utf-8")
            (repo / "src" / "b.py").write_text("VAL = 2\n", encoding="utf-8")
            (repo / "prompts" / "batch").mkdir(parents=True)
            (repo / "prompts" / "batch" / "task.md").write_text(
                "Update {target_id} at {target_paths} ({verify_cmd}).",
                encoding="utf-8",
            )
            (repo / "prompts" / "out.schema.json").write_text(
                json.dumps({"type": "object", "required": ["summary"]}),
                encoding="utf-8",
            )
            manifest_path = repo / "manifest.json"
            manifest_path.write_text(
                json.dumps(
                    {
                        "batch_id": "verify-dry-run",
                        "base_ref": "main",
                        "targets": [
                            {
                                "id": "t1",
                                "prompt_template": "prompts/batch/task.md",
                                "target_paths": ["src/a.py"],
                                "verify_cmd": ["uv", "run", "pytest", "tests/test_smoke.py"],
                                "json_schema_path": "prompts/out.schema.json",
                                "mode": "accept-edits",
                            },
                            {
                                "id": "t2",
                                "prompt_template": "prompts/batch/task.md",
                                "target_paths": ["src/b.py"],
                                "verify_cmd": ["uv", "run", "pytest", "tests/test_smoke.py"],
                                "json_schema_path": "prompts/out.schema.json",
                                "mode": "accept-edits",
                            },
                        ],
                    }
                ),
                encoding="utf-8",
            )
            _git_cmd(repo, "add", ".")
            _git_cmd(repo, "commit", "-m", "chore: seed dry-run repo")

            cfg = _make_temp_config(tmp_path)
            mem = MemoryStore(
                data_dir=cfg.data_dir, config_dir=cfg.config_dir, root_dir=tmp_path
            )
            gate = SafetyGate(mem)

            async def _fake_verify(
                _cmd: list[str], _cwd: Path, _env: dict[str, str], _timeout: float
            ) -> tuple[int, str, str]:
                return (0, "1 passed", "")

            try:
                runner = BatchRunner(
                    config=cfg,
                    workspace_root=repo,
                    backend=_DryRunStubBackend(),
                    safety_gate=gate,
                    verify_runner=_fake_verify,
                )
                report = await runner.run(manifest_path, confirm_batch=False)
                if not report.dry_run or report.attempted_targets != 1 or report.succeeded != 1:
                    raise RuntimeError(f"Unexpected 1-target batch dry-run report: {report}")
                outcome = report.outcomes[0]
                if outcome.soft_denials or outcome.stderr_tail:
                    raise RuntimeError(
                        f"Batch dry-run emitted soft denials/stderr: {outcome}"
                    )
                worktrees_dir = repo / ".sushi" / "worktrees"
                if worktrees_dir.exists() and any(worktrees_dir.rglob("*")):
                    raise RuntimeError("Batch dry-run left stale worktree directories behind.")
            finally:
                gate.close()
                mem.close()

    asyncio.run(_run())
    print("[verify_phase5] 1-target batch dry-run (0 soft-denials, clean worktree) PASSED.")


def _check_sdk_benchmark_status(*, require_sdk: bool = False) -> None:
    report = run_sdk_benchmark(require_sdk=require_sdk, raise_on_fail=require_sdk)
    if report.default_backend != "cli":
        raise RuntimeError(f"Expected default_backend='cli', got {report.default_backend!r}")
    if not report.cli_cleanup_ok:
        raise RuntimeError("AgyCliBackend cleanup check failed in RSS benchmark.")
    print(
        f"[verify_phase5] CLI vs SDK RSS benchmark status: "
        f"cli_idle={report.cli_idle_rss_mb:.2f} MB, cli_peak={report.cli_peak_rss_mb:.2f} MB, "
        f"sdk_installed={report.sdk_installed}, default_backend={report.default_backend} "
        f"({report.decision_reason})"
    )


def _pick_free_port(preferred: int = 8098) -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind(("127.0.0.1", preferred))
            return preferred
        except OSError:
            pass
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
            "app_secret='verify-phase5', wake_enabled=False)\n"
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
                        raise RuntimeError("Integrated Phase 5 server failed health check.")
                    time.sleep(0.2)
            rss_mb = process_tree_rss_mb(proc.pid)
            print(
                f"[verify_phase5] Integrated live Phase 5 server RSS: {rss_mb:.2f} MB "
                f"(target <= {TARGET_RSS_MB:.0f} MB, hard cap {HARD_RSS_MB:.0f} MB)"
            )
            _assert_rss_bounds(rss_mb)
            return rss_mb
        finally:
            kill_proc_tree(proc.pid)
            with contextlib.suppress(subprocess.TimeoutExpired, OSError):
                proc.wait(timeout=2.0)
            if proc.stdout is not None:
                proc.stdout.close()


def _check_live_smoke() -> None:
    from sushi.bridge import BridgeUnavailableError, resolve_agy_executable
    from sushi.voice.clap_vad import AudioDeviceUnavailableError, select_input_stream_params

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
        print(f"[verify_phase5 --live] Resolved agy binary: {exe} (version={ver_str})")
    except BridgeUnavailableError as exc:
        print(f"[verify_phase5 --live] agy not present on PATH: {exc}")

    try:
        sr, dev, dev_name, def_sr = select_input_stream_params(device=cfg.resolved_mic_device)
        print(
            f"[verify_phase5 --live] Mic probe: device={dev!r} name='{dev_name}' "
            f"default_sr={def_sr:.0f}Hz selected_sr={sr}Hz"
        )
    except AudioDeviceUnavailableError as exc:
        print(f"[verify_phase5 --live] Mic probe skipped (no input device): {exc}")


def main(argv: list[str] | None = None) -> int:
    """Run the Phase 5 master verification gate and return 0 on success."""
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
        [
            sys.executable,
            str(REPO_ROOT / "scripts" / "audit_harness_budget.py"),
            "--fail-on-stale-worktrees",
        ],
        label="harness & lessons budget audit",
    )
    _run_cmd(
        [sys.executable, str(REPO_ROOT / "scripts" / "agentshield_audit.py")],
        label="AgentShield v1.0.0 security audit",
    )

    _check_no_torch_installed()
    p99_ms = _check_fast_path_benchmark()
    _check_batch_dry_run_zero_soft_denials()
    _check_sdk_benchmark_status(require_sdk=args.live_sdk_bench)
    rss_mb = _check_integrated_live_rss_mb()

    if args.live:
        _check_live_smoke()

    print(
        f"\n[verify_phase5] ALL PHASE 5 GATES PASSED "
        f"(fast_path_p99={p99_ms:.3f} ms < {MAX_FAST_PATH_P99_MS:.0f} ms, "
        f"live_rss={rss_mb:.2f} MB <= {TARGET_RSS_MB:.0f} MB)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
