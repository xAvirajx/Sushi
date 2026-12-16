"""Automated CLI vs. SDK RSS, latency, and cleanup benchmark gate for Phase 5."""

from __future__ import annotations

import argparse
import asyncio
import importlib
import importlib.util
import json
import os
import sys
import tempfile
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = REPO_ROOT / "src"
for _p in (str(REPO_ROOT), str(SRC_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from sushi.body.safety import SafetyGate, SafetyTier  # noqa: E402
from sushi.body.watchdog import process_tree_rss_mb  # noqa: E402
from sushi.bridge.antigravity import AgyCliBackend  # noqa: E402
from sushi.bridge.models import (  # noqa: E402
    BridgeTimeoutError,
    DelegationMode,
    DelegationRequest,
    SdkRssGateError,
)
from sushi.core.config import SushiConfig  # noqa: E402
from sushi.core.memory import MemoryStore  # noqa: E402

TARGET_RSS_MB = 1024.0
HARD_RSS_MB = 1536.0
DEFAULT_MAX_IDLE_DELTA_MB = 20.0


@dataclass(frozen=True, slots=True)
class BenchmarkReport:
    """Structured comparison of AgyCliBackend vs. optional AgySdkBackend."""

    cli_idle_rss_mb: float
    cli_base_process_rss_mb: float
    cli_peak_rss_mb: float
    cli_latency_ms: float
    cli_cleanup_ok: bool
    sdk_installed: bool
    sdk_idle_rss_mb: float | None
    sdk_idle_delta_mb: float | None
    sdk_peak_rss_mb: float | None
    sdk_latency_ms: float | None
    sdk_cleanup_ok: bool | None
    max_rss_mb: float
    max_idle_delta_mb: float
    passed: bool
    default_backend: str
    decision_reason: str
    error_code: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize benchmark report as a JSON-compatible dictionary."""
        return asdict(self)


def evaluate_sdk_rss_gate(
    *,
    cli_idle_rss_mb: float,
    cli_peak_rss_mb: float,
    sdk_idle_delta_mb: float,
    sdk_peak_rss_mb: float,
    sdk_cleanup_ok: bool,
    cli_base_process_rss_mb: float = 0.0,
    cli_latency_ms: float = 0.0,
    cli_cleanup_ok: bool = True,
    sdk_latency_ms: float | None = None,
    sdk_installed: bool = True,
    max_rss_mb: float = TARGET_RSS_MB,
    max_idle_delta_mb: float = DEFAULT_MAX_IDLE_DELTA_MB,
    raise_on_fail: bool = False,
) -> BenchmarkReport:
    """Enforce <= 1024 MiB RSS, justified idle delta vs CLI, and clean shutdown."""
    failures: list[str] = []
    if sdk_peak_rss_mb > HARD_RSS_MB:
        failures.append(
            f"SDK peak RSS {sdk_peak_rss_mb:.2f} MB exceeds hard cap {HARD_RSS_MB:.0f} MB"
        )
    if sdk_peak_rss_mb > max_rss_mb:
        failures.append(
            f"SDK peak RSS {sdk_peak_rss_mb:.2f} MB exceeds target {max_rss_mb:.0f} MB"
        )
    if sdk_idle_delta_mb > max_idle_delta_mb:
        failures.append(
            f"SDK idle RSS delta {sdk_idle_delta_mb:.2f} MB exceeds justified limit "
            f"{max_idle_delta_mb:.1f} MB vs AgyCliBackend (0.0 MB idle)"
        )
    if not sdk_cleanup_ok:
        failures.append("SDK cancellation/aclose cleanup left active state or child processes")

    passed = len(failures) == 0
    sdk_idle_total = round(cli_base_process_rss_mb + sdk_idle_delta_mb, 2)
    if not passed:
        reason = "Locked AgyCliBackend as default: " + "; ".join(failures)
        report = BenchmarkReport(
            cli_idle_rss_mb=round(cli_idle_rss_mb, 2),
            cli_base_process_rss_mb=round(cli_base_process_rss_mb, 2),
            cli_peak_rss_mb=round(cli_peak_rss_mb, 2),
            cli_latency_ms=round(cli_latency_ms, 2),
            cli_cleanup_ok=cli_cleanup_ok,
            sdk_installed=sdk_installed,
            sdk_idle_rss_mb=sdk_idle_total,
            sdk_idle_delta_mb=round(sdk_idle_delta_mb, 2),
            sdk_peak_rss_mb=round(sdk_peak_rss_mb, 2),
            sdk_latency_ms=round(sdk_latency_ms, 2) if sdk_latency_ms is not None else None,
            sdk_cleanup_ok=sdk_cleanup_ok,
            max_rss_mb=max_rss_mb,
            max_idle_delta_mb=max_idle_delta_mb,
            passed=False,
            default_backend="cli",
            decision_reason=reason,
            error_code="SDK_RSS_GATE_FAILED",
        )
        if raise_on_fail:
            raise SdkRssGateError(reason)
        return report

    return BenchmarkReport(
        cli_idle_rss_mb=round(cli_idle_rss_mb, 2),
        cli_base_process_rss_mb=round(cli_base_process_rss_mb, 2),
        cli_peak_rss_mb=round(cli_peak_rss_mb, 2),
        cli_latency_ms=round(cli_latency_ms, 2),
        cli_cleanup_ok=cli_cleanup_ok,
        sdk_installed=sdk_installed,
        sdk_idle_rss_mb=sdk_idle_total,
        sdk_idle_delta_mb=round(sdk_idle_delta_mb, 2),
        sdk_peak_rss_mb=round(sdk_peak_rss_mb, 2),
        sdk_latency_ms=round(sdk_latency_ms, 2) if sdk_latency_ms is not None else None,
        sdk_cleanup_ok=sdk_cleanup_ok,
        max_rss_mb=max_rss_mb,
        max_idle_delta_mb=max_idle_delta_mb,
        passed=True,
        default_backend="cli",
        decision_reason=(
            f"SDK within budget (peak={sdk_peak_rss_mb:.2f} MB <= {max_rss_mb:.0f} MB, "
            f"idle_delta={sdk_idle_delta_mb:.2f} MB); AgyCliBackend remains zero-idle-RAM default."
        ),
        error_code=None,
    )


def _make_bench_config(tmp_path: Path, **overrides: object) -> SushiConfig:
    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("# SOUL\nBenchmark", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("# USER\nBenchmark", encoding="utf-8")
    defaults: dict[str, object] = {
        "app_secret": "bench-secret",
        "gemini_api_key": "sushi-bench-placeholder-key",
        "data_dir": data_dir,
        "config_dir": cfg_dir,
    }
    defaults.update(overrides)
    return SushiConfig(**defaults)  # type: ignore[arg-type]


async def _measure_cli_backend() -> tuple[float, float, float, bool]:
    """Measure AgyCliBackend base RSS, peak process-tree RSS, latency, and cleanup."""
    base_rss = process_tree_rss_mb(os.getpid())
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        tmp_path = Path(tmp)
        ws = tmp_path / "ws"
        ws.mkdir()
        cfg = _make_bench_config(tmp_path)

        async def _stub_exec(*_args: str, **kwargs: Any) -> Any:
            return await asyncio.create_subprocess_exec(
                sys.executable,
                "-c",
                (
                    "import json; "
                    "print(json.dumps({'type':'result','summary':'cli ok','conversation_id':'c1'}))"
                ),
                stdin=kwargs.get("stdin"),
                stdout=kwargs.get("stdout"),
                stderr=kwargs.get("stderr"),
                cwd=kwargs.get("cwd"),
                env=kwargs.get("env"),
            )

        async def _slow_exec(*_args: str, **kwargs: Any) -> Any:
            return await asyncio.create_subprocess_exec(
                sys.executable,
                "-c",
                "import time; time.sleep(5.0)",
                stdin=kwargs.get("stdin"),
                stdout=kwargs.get("stdout"),
                stderr=kwargs.get("stderr"),
                cwd=kwargs.get("cwd"),
                env=kwargs.get("env"),
            )

        backend = AgyCliBackend(
            cfg,
            which_fn=lambda _n: sys.executable,
            subprocess_exec=_stub_exec,
        )
        t0 = time.perf_counter()
        res = await backend.execute(
            DelegationRequest(prompt="Benchmark CLI", workspace_root=ws, mode=DelegationMode.PLAN),
            resolved_root=ws.resolve(),
            timeout_s=10.0,
        )
        latency_ms = (time.perf_counter() - t0) * 1000.0
        peak_rss = max(base_rss, process_tree_rss_mb(os.getpid()))
        if not res.ok:
            raise RuntimeError(f"CLI benchmark stub failed: {res.stderr_excerpt}")

        # Verify timeout/cancellation cleans up active child PIDs deterministically
        slow_backend = AgyCliBackend(
            cfg,
            which_fn=lambda _n: sys.executable,
            subprocess_exec=_slow_exec,
        )
        cleanup_ok = False
        try:
            await slow_backend.execute(
                DelegationRequest(prompt="Cancel CLI", workspace_root=ws, mode=DelegationMode.PLAN),
                resolved_root=ws.resolve(),
                timeout_s=0.1,
            )
        except BridgeTimeoutError:
            await slow_backend.aclose()
            cleanup_ok = len(slow_backend._active_procs) == 0
        return (base_rss, peak_rss, latency_ms, cleanup_ok)


async def _measure_live_sdk_backend(base_rss_mb: float) -> tuple[float, float, float, bool]:
    """Measure live google-antigravity SDK idle delta, peak RSS, latency, and cleanup."""
    from sushi.bridge.sdk_backend import AgySdkBackend

    importlib.import_module("google.antigravity")
    idle_after_import = process_tree_rss_mb(os.getpid())
    idle_delta = max(0.0, idle_after_import - base_rss_mb)

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        tmp_path = Path(tmp)
        ws = tmp_path / "ws"
        ws.mkdir()
        cfg = _make_bench_config(tmp_path, agy_backend="sdk")
        mem = MemoryStore(data_dir=cfg.data_dir, config_dir=cfg.config_dir, root_dir=tmp_path)
        gate = SafetyGate(mem)
        backend = AgySdkBackend(cfg, safety_gate=gate)
        peak_rss = idle_after_import
        latency_ms = 0.0
        cleanup_ok = False
        try:
            t0 = time.perf_counter()
            if os.environ.get("GEMINI_API_KEY", "").strip():
                real_cfg = _make_bench_config(
                    tmp_path,
                    agy_backend="sdk",
                    gemini_api_key=os.environ["GEMINI_API_KEY"].strip(),
                )
                real_backend = AgySdkBackend(real_cfg, safety_gate=gate)
                try:
                    await real_backend.execute(
                        DelegationRequest(
                            prompt="Reply with OK only.",
                            workspace_root=ws,
                            mode=DelegationMode.PLAN,
                        ),
                        resolved_root=ws.resolve(),
                        timeout_s=15.0,
                        safety_tier=SafetyTier.GREEN,
                    )
                finally:
                    await real_backend.aclose()
                    cleanup_ok = len(real_backend._active_agents) == 0
            else:
                await backend.aclose()
                cleanup_ok = len(backend._active_agents) == 0
            latency_ms = (time.perf_counter() - t0) * 1000.0
            peak_rss = max(peak_rss, process_tree_rss_mb(os.getpid()))
        finally:
            await backend.aclose()
            gate.close()
            mem.close()
        return (idle_delta, peak_rss, latency_ms, cleanup_ok)


def run_benchmark(
    *,
    max_rss_mb: float = TARGET_RSS_MB,
    max_idle_delta_mb: float = DEFAULT_MAX_IDLE_DELTA_MB,
    require_sdk: bool = False,
    simulate_sdk_peak_mb: float | None = None,
    simulate_sdk_idle_delta_mb: float | None = None,
    raise_on_fail: bool = False,
) -> BenchmarkReport:
    """Run CLI vs. SDK RSS, latency, and cleanup benchmark and evaluate the gate."""
    base_rss, cli_peak, cli_latency, cli_cleanup = asyncio.run(_measure_cli_backend())
    sdk_installed = importlib.util.find_spec("google.antigravity") is not None

    if simulate_sdk_peak_mb is not None or simulate_sdk_idle_delta_mb is not None:
        sim_peak = simulate_sdk_peak_mb if simulate_sdk_peak_mb is not None else cli_peak
        sim_delta = (
            simulate_sdk_idle_delta_mb if simulate_sdk_idle_delta_mb is not None else 0.0
        )
        return evaluate_sdk_rss_gate(
            cli_idle_rss_mb=0.0,
            cli_base_process_rss_mb=base_rss,
            cli_peak_rss_mb=cli_peak,
            cli_latency_ms=cli_latency,
            cli_cleanup_ok=cli_cleanup,
            sdk_idle_delta_mb=sim_delta,
            sdk_peak_rss_mb=sim_peak,
            sdk_cleanup_ok=True,
            sdk_installed=sdk_installed,
            max_rss_mb=max_rss_mb,
            max_idle_delta_mb=max_idle_delta_mb,
            raise_on_fail=raise_on_fail,
        )

    if not sdk_installed:
        reason = (
            "Optional [agy-sdk] (google-antigravity) is not installed; "
            "AgyCliBackend remains locked as zero-idle-RAM default (SUSHI_AGY_BACKEND=cli)."
        )
        if require_sdk:
            report = BenchmarkReport(
                cli_idle_rss_mb=0.0,
                cli_base_process_rss_mb=round(base_rss, 2),
                cli_peak_rss_mb=round(cli_peak, 2),
                cli_latency_ms=round(cli_latency, 2),
                cli_cleanup_ok=cli_cleanup,
                sdk_installed=False,
                sdk_idle_rss_mb=None,
                sdk_idle_delta_mb=None,
                sdk_peak_rss_mb=None,
                sdk_latency_ms=None,
                sdk_cleanup_ok=None,
                max_rss_mb=max_rss_mb,
                max_idle_delta_mb=max_idle_delta_mb,
                passed=False,
                default_backend="cli",
                decision_reason=reason,
                error_code="SDK_RSS_GATE_FAILED",
            )
            if raise_on_fail:
                raise SdkRssGateError(reason)
            return report

        return BenchmarkReport(
            cli_idle_rss_mb=0.0,
            cli_base_process_rss_mb=round(base_rss, 2),
            cli_peak_rss_mb=round(cli_peak, 2),
            cli_latency_ms=round(cli_latency, 2),
            cli_cleanup_ok=cli_cleanup,
            sdk_installed=False,
            sdk_idle_rss_mb=None,
            sdk_idle_delta_mb=None,
            sdk_peak_rss_mb=None,
            sdk_latency_ms=None,
            sdk_cleanup_ok=None,
            max_rss_mb=max_rss_mb,
            max_idle_delta_mb=max_idle_delta_mb,
            passed=True,
            default_backend="cli",
            decision_reason=reason,
            error_code=None,
        )

    idle_delta, sdk_peak, sdk_latency, sdk_cleanup = asyncio.run(
        _measure_live_sdk_backend(base_rss)
    )
    return evaluate_sdk_rss_gate(
        cli_idle_rss_mb=0.0,
        cli_base_process_rss_mb=base_rss,
        cli_peak_rss_mb=cli_peak,
        cli_latency_ms=cli_latency,
        cli_cleanup_ok=cli_cleanup,
        sdk_idle_delta_mb=idle_delta,
        sdk_peak_rss_mb=sdk_peak,
        sdk_latency_ms=sdk_latency,
        sdk_cleanup_ok=sdk_cleanup,
        sdk_installed=True,
        max_rss_mb=max_rss_mb,
        max_idle_delta_mb=max_idle_delta_mb,
        raise_on_fail=raise_on_fail,
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Benchmark AgyCliBackend vs. optional AgySdkBackend RSS and latency."
    )
    parser.add_argument("--json", action="store_true", help="Emit structured JSON report.")
    parser.add_argument(
        "--require-sdk",
        action="store_true",
        help="Fail with SDK_RSS_GATE_FAILED if [agy-sdk] is not installed.",
    )
    parser.add_argument(
        "--max-rss-mb",
        type=float,
        default=TARGET_RSS_MB,
        help=f"Maximum allowed live RSS in MB (default: {TARGET_RSS_MB:.0f}).",
    )
    parser.add_argument(
        "--max-idle-delta-mb",
        type=float,
        default=DEFAULT_MAX_IDLE_DELTA_MB,
        help=(
            f"Maximum allowed SDK idle RSS delta in MB "
            f"(default: {DEFAULT_MAX_IDLE_DELTA_MB:.0f})."
        ),
    )
    parser.add_argument(
        "--simulate-sdk-peak-mb",
        type=float,
        default=None,
        help="Simulate SDK peak RSS (MB) for deterministic gate verification.",
    )
    parser.add_argument(
        "--simulate-sdk-idle-delta-mb",
        type=float,
        default=None,
        help="Simulate SDK idle RSS delta (MB) for deterministic gate verification.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """Execute the CLI vs. SDK benchmark gate and exit non-zero on failure."""
    args = _build_parser().parse_args(argv)
    report = run_benchmark(
        max_rss_mb=args.max_rss_mb,
        max_idle_delta_mb=args.max_idle_delta_mb,
        require_sdk=args.require_sdk,
        simulate_sdk_peak_mb=args.simulate_sdk_peak_mb,
        simulate_sdk_idle_delta_mb=args.simulate_sdk_idle_delta_mb,
        raise_on_fail=False,
    )
    if args.json:
        print(json.dumps(report.to_dict(), indent=2))
    else:
        print(
            f"[benchmark_agy_sdk] cli_idle={report.cli_idle_rss_mb:.2f} MB "
            f"cli_base={report.cli_base_process_rss_mb:.2f} MB "
            f"cli_peak={report.cli_peak_rss_mb:.2f} MB "
            f"cli_latency={report.cli_latency_ms:.2f} ms "
            f"cli_cleanup_ok={report.cli_cleanup_ok} "
            f"sdk_installed={report.sdk_installed} "
            f"default_backend={report.default_backend}"
        )
        if report.sdk_peak_rss_mb is not None:
            print(
                f"[benchmark_agy_sdk] sdk_idle_delta={report.sdk_idle_delta_mb:.2f} MB "
                f"sdk_peak={report.sdk_peak_rss_mb:.2f} MB "
                f"sdk_cleanup_ok={report.sdk_cleanup_ok}"
            )
        if report.error_code:
            print(f"{report.error_code}: {report.decision_reason}", file=sys.stderr)
        else:
            print(f"[benchmark_agy_sdk] {report.decision_reason}")

    return 0 if report.passed else 2


if __name__ == "__main__":
    raise SystemExit(main())
