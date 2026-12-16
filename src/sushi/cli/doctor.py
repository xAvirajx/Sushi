"""One-shot Windows 10 environment preflight diagnostic (`uv run sushi doctor`)."""

from __future__ import annotations

import importlib
import importlib.metadata as md
import json
import os
import shutil
import subprocess
import sys
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Literal

from sushi.core.config import SushiConfig, load_config
from sushi.telemetry.run_log import current_rss_mib

DoctorStatus = Literal["PASS", "WARN", "FAIL"]

_REQUIRED_PACKAGES: tuple[str, ...] = (
    "google-genai",
    "faster-whisper",
    "av",
    "mcp",
    "sqlite-vec",
)
_REQUIRED_NATIVE_MODULES: tuple[str, ...] = (
    "screen_streamer",
    "audio_dsp",
    "input_guard",
    "uia_tree",
    "uia_actions",
    "hud_overlay",
)
_UIA_PROBE_BUDGET_MS = 150.0
_IDLE_RSS_TARGET_MIB = 1024.0
_PEAK_RSS_CEILING_MIB = 1536.0


@dataclass(slots=True)
class DoctorCheckResult:
    """Single preflight check outcome."""

    name: str
    status: DoctorStatus
    required: bool
    detail: str
    duration_ms: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _check_runtime_packages() -> DoctorCheckResult:
    t0 = time.perf_counter()
    uv_bin = shutil.which("uv")
    uv_ver = "missing"
    if uv_bin:
        proc = subprocess.run(
            [uv_bin, "--version"],
            shell=False,
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if proc.returncode == 0:
            uv_ver = proc.stdout.strip()

    versions: list[str] = []
    missing: list[str] = []
    for pkg in _REQUIRED_PACKAGES:
        try:
            versions.append(f"{pkg}={md.version(pkg)}")
        except md.PackageNotFoundError:
            missing.append(pkg)

    py_ver = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    elapsed = (time.perf_counter() - t0) * 1000.0
    if missing:
        return DoctorCheckResult(
            name="runtime_packages",
            status="FAIL",
            required=True,
            detail=f"Python {py_ver} ({uv_ver}); missing: {', '.join(missing)}",
            duration_ms=round(elapsed, 2),
        )
    return DoctorCheckResult(
        name="runtime_packages",
        status="PASS",
        required=True,
        detail=f"Python {py_ver} ({uv_ver}); " + ", ".join(versions),
        duration_ms=round(elapsed, 2),
    )


def _check_rust_sushi_native() -> DoctorCheckResult:
    t0 = time.perf_counter()
    try:
        native = importlib.import_module("sushi_native")
    except Exception as exc:
        return DoctorCheckResult(
            name="rust_sushi_native",
            status="FAIL",
            required=True,
            detail=f"Import failed: {exc}",
            duration_ms=round((time.perf_counter() - t0) * 1000.0, 2),
        )

    present = [m for m in _REQUIRED_NATIVE_MODULES if hasattr(native, m)]
    missing = [m for m in _REQUIRED_NATIVE_MODULES if not hasattr(native, m)]
    native_mod = getattr(native, "_native", None)
    ver = getattr(native_mod, "__version__", None) or getattr(native, "__version__", "pyo3")
    has_pyd = native_mod is not None
    elapsed = round((time.perf_counter() - t0) * 1000.0, 2)
    if missing:
        return DoctorCheckResult(
            name="rust_sushi_native",
            status="FAIL",
            required=True,
            detail=f"Missing modules: {', '.join(missing)}",
            duration_ms=elapsed,
        )
    backend = "compiled _native.pyd" if has_pyd else "pure-python fallback"
    return DoctorCheckResult(
        name="rust_sushi_native",
        status="PASS" if has_pyd else "WARN",
        required=True,
        detail=f"v{ver} ({backend}); modules={len(present)}/{len(_REQUIRED_NATIVE_MODULES)}",
        duration_ms=elapsed,
    )


def _check_uia_com_probe() -> DoctorCheckResult:
    t0 = time.perf_counter()
    try:
        native = importlib.import_module("sushi_native")
        uia_tree = native.uia_tree
        info = uia_tree.get_active_window_info()
        elapsed = round((time.perf_counter() - t0) * 1000.0, 2)
        if info is None:
            return DoctorCheckResult(
                name="uia_com_probe",
                status="FAIL",
                required=True,
                detail=f"get_active_window_info() returned None ({elapsed:.1f}ms)",
                duration_ms=elapsed,
            )
        proc_name = getattr(info, "process_name", "unknown")
        hwnd = getattr(info, "hwnd", 0)
        status: DoctorStatus = "PASS" if elapsed <= _UIA_PROBE_BUDGET_MS else "FAIL"
        return DoctorCheckResult(
            name="uia_com_probe",
            status=status,
            required=True,
            detail=f"foreground={proc_name} hwnd={hwnd} in {elapsed:.1f}ms (<150ms)",
            duration_ms=elapsed,
        )
    except Exception as exc:
        return DoctorCheckResult(
            name="uia_com_probe",
            status="FAIL",
            required=True,
            detail=f"UIA COM probe error: {exc}",
            duration_ms=round((time.perf_counter() - t0) * 1000.0, 2),
        )


def _check_input_guard_hooks() -> DoctorCheckResult:
    t0 = time.perf_counter()
    try:
        native = importlib.import_module("sushi_native")
        input_guard = native.input_guard
        guard = input_guard.NativeInputGuard()
        guard.start(lambda _reason, _delta: None)
        active = bool(guard.hooks_active)
        alive = bool(guard.hooks_alive())
        guard.stop()
        stopped = not bool(guard.hooks_active)
        elapsed = round((time.perf_counter() - t0) * 1000.0, 2)
        if active and alive and stopped:
            return DoctorCheckResult(
                name="input_guard_hooks",
                status="PASS",
                required=True,
                detail="WH_MOUSE_LL + WH_KEYBOARD_LL bind & clean unbind OK",
                duration_ms=elapsed,
            )
        return DoctorCheckResult(
            name="input_guard_hooks",
            status="FAIL",
            required=True,
            detail=f"Hook state unexpected (active={active}, alive={alive}, stopped={stopped})",
            duration_ms=elapsed,
        )
    except Exception as exc:
        return DoctorCheckResult(
            name="input_guard_hooks",
            status="FAIL",
            required=True,
            detail=f"input_guard probe error: {exc}",
            duration_ms=round((time.perf_counter() - t0) * 1000.0, 2),
        )


def _check_audio_and_clap_vad(cfg: SushiConfig) -> DoctorCheckResult:
    t0 = time.perf_counter()
    try:
        import sounddevice as sd

        from sushi.voice.audio_bus import AudioBusMode

        devices = sd.query_devices()
        input_count = sum(1 for d in devices if int(d.get("max_input_channels", 0)) > 0)
        modes = [m.value for m in AudioBusMode]
        elapsed = round((time.perf_counter() - t0) * 1000.0, 2)
        detail = (
            f"inputs={input_count}, AudioBus={len(modes)} modes, "
            f"SUSHI_CLAP_PEAK_MIN={cfg.clap_peak_min}, "
            f"SUSHI_CLAP_RMS_RATIO={cfg.clap_rms_ratio}"
        )
        return DoctorCheckResult(
            name="audio_and_clap_vad",
            status="PASS" if input_count > 0 else "WARN",
            required=False,
            detail=detail,
            duration_ms=elapsed,
        )
    except Exception as exc:
        return DoctorCheckResult(
            name="audio_and_clap_vad",
            status="WARN",
            required=False,
            detail=f"Audio probe warning: {exc}",
            duration_ms=round((time.perf_counter() - t0) * 1000.0, 2),
        )


def _check_process_memory() -> DoctorCheckResult:
    t0 = time.perf_counter()
    rss_mib = current_rss_mib()
    elapsed = round((time.perf_counter() - t0) * 1000.0, 2)
    if rss_mib <= 0.0:
        return DoctorCheckResult(
            name="process_memory",
            status="WARN",
            required=False,
            detail="psutil unavailable; cannot measure RSS",
            duration_ms=elapsed,
        )
    status: DoctorStatus = "PASS" if rss_mib <= _IDLE_RSS_TARGET_MIB else "FAIL"
    return DoctorCheckResult(
        name="process_memory",
        status=status,
        required=True,
        detail=(
            f"RSS={rss_mib:.1f} MiB "
            f"(idle target <= {_IDLE_RSS_TARGET_MIB:.0f} MiB, "
            f"peak cap <= {_PEAK_RSS_CEILING_MIB:.0f} MiB)"
        ),
        duration_ms=elapsed,
    )


def _check_tailscale_privacy(cfg: SushiConfig) -> DoctorCheckResult:
    t0 = time.perf_counter()
    ts_bin = shutil.which("tailscale")
    if not ts_bin:
        return DoctorCheckResult(
            name="tailscale_privacy",
            status="WARN",
            required=False,
            detail="tailscale CLI not found on PATH; local loopback only",
            duration_ms=round((time.perf_counter() - t0) * 1000.0, 2),
        )

    serve_proc = subprocess.run(
        [ts_bin, "serve", "status"],
        shell=False,
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    )
    funnel_proc = subprocess.run(
        [ts_bin, "funnel", "status"],
        shell=False,
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    )
    serve_out = (serve_proc.stdout + "\n" + serve_proc.stderr).strip()
    funnel_out = (funnel_proc.stdout + "\n" + funnel_proc.stderr).strip()
    elapsed = round((time.perf_counter() - t0) * 1000.0, 2)

    funnel_on = "funnel on" in funnel_out.lower() or "0.0.0.0" in funnel_out
    if funnel_on:
        return DoctorCheckResult(
            name="tailscale_privacy",
            status="FAIL",
            required=True,
            detail="Public Tailscale Funnel appears ENABLED (must be OFF)",
            duration_ms=elapsed,
        )

    expected_target = f"http://127.0.0.1:{cfg.port}"
    has_proxy = expected_target in serve_out and "tailnet only" in serve_out.lower()
    if has_proxy:
        return DoctorCheckResult(
            name="tailscale_privacy",
            status="PASS",
            required=True,
            detail=f"Funnel OFF; private Tailnet proxy -> {expected_target}",
            duration_ms=elapsed,
        )
    return DoctorCheckResult(
        name="tailscale_privacy",
        status="WARN",
        required=False,
        detail=f"Funnel OFF; Tailnet serve proxy for {expected_target} not active",
        duration_ms=elapsed,
    )


def _check_providers_and_accounts(cfg: SushiConfig, repo_root: Path) -> DoctorCheckResult:
    t0 = time.perf_counter()
    try:
        import keyring

        kr_name = type(keyring.get_keyring()).__name__
    except Exception as exc:
        kr_name = f"unavailable ({exc})"

    # Load 3-account cooldown summary from scripts/agy_accounts.py without printing secrets
    acct_summary = "unavailable"
    try:
        if str(repo_root) not in sys.path:
            sys.path.insert(0, str(repo_root))
        agy_accounts = importlib.import_module("scripts.agy_accounts")

        accounts = agy_accounts.list_accounts()
        parts: list[str] = []
        for acc in accounts:
            name = str(acc.get("name", "?"))
            in_cd = agy_accounts.is_account_in_quota_cooldown(name)
            state = "cooldown" if in_cd else "ready"
            parts.append(f"{name}={state}")
        acct_summary = ", ".join(parts) if parts else "none"
    except Exception as exc:
        acct_summary = f"error ({exc})"

    elapsed = round((time.perf_counter() - t0) * 1000.0, 2)
    detail = (
        f"planner={cfg.planner_provider}:{cfg.planner_model}, "
        f"decision={cfg.decision_provider}:{cfg.decision_model}, "
        f"voice={cfg.voice_provider}:{cfg.voice_model} (stt={cfg.stt_model}), "
        f"keyring={kr_name}; accounts=[{acct_summary}]"
    )
    return DoctorCheckResult(
        name="providers_and_accounts",
        status="PASS",
        required=True,
        detail=detail,
        duration_ms=elapsed,
    )


def _check_agentshield_ast01_skills(repo_root: Path) -> DoctorCheckResult:
    t0 = time.perf_counter()
    skill_files = sorted((repo_root / ".agents" / "skills").glob("*/SKILL.md"))
    crlf_files = [
        str(p.relative_to(repo_root))
        for p in skill_files
        if b"\r\n" in p.read_bytes()
    ]
    if crlf_files:
        return DoctorCheckResult(
            name="agentshield_ast01_skills",
            status="FAIL",
            required=True,
            detail=f"CRLF line endings in SKILL.md: {', '.join(crlf_files)}",
            duration_ms=round((time.perf_counter() - t0) * 1000.0, 2),
        )

    try:
        if str(repo_root) not in sys.path:
            sys.path.insert(0, str(repo_root))
        audit_mod = importlib.import_module("scripts.audit_agentshield")
        findings: list[dict[str, str]] = []
        audit_mod._check_ast01_supply_chain_and_secrets(repo_root, findings, frozen_lockfile=True)
        ast01_bad = [
            a
            for a in findings
            if a.get("control_id") == "AST01" and a.get("severity") in ("critical", "high")
        ]
        elapsed = round((time.perf_counter() - t0) * 1000.0, 2)
        if ast01_bad:
            return DoctorCheckResult(
                name="agentshield_ast01_skills",
                status="FAIL",
                required=True,
                detail=f"AST01 alerts: {len(ast01_bad)} ({ast01_bad[0].get('detail', '')})",
                duration_ms=elapsed,
            )
        return DoctorCheckResult(
            name="agentshield_ast01_skills",
            status="PASS",
            required=True,
            detail=f"AST01 green; {len(skill_files)} SKILL.md pure-LF + lockfile verified",
            duration_ms=elapsed,
        )
    except Exception as exc:
        return DoctorCheckResult(
            name="agentshield_ast01_skills",
            status="FAIL",
            required=True,
            detail=f"AgentShield audit error: {exc}",
            duration_ms=round((time.perf_counter() - t0) * 1000.0, 2),
        )


def _check_mcp_readiness(cfg: SushiConfig) -> DoctorCheckResult:
    t0 = time.perf_counter()
    try:
        from sushi.mcp_server.security import validate_bind_host
        from sushi.mcp_server.server import run_mcp_cli

        validate_bind_host(cfg.mcp_host, allow_non_loopback=False)
        callable_ok = callable(run_mcp_cli)
        elapsed = round((time.perf_counter() - t0) * 1000.0, 2)
        return DoctorCheckResult(
            name="mcp_readiness",
            status="PASS" if callable_ok else "FAIL",
            required=True,
            detail=f"bind={cfg.mcp_host}:{cfg.mcp_port}, allow_drive={cfg.mcp_allow_drive}",
            duration_ms=elapsed,
        )
    except Exception as exc:
        return DoctorCheckResult(
            name="mcp_readiness",
            status="FAIL",
            required=True,
            detail=f"MCP config error: {exc}",
            duration_ms=round((time.perf_counter() - t0) * 1000.0, 2),
        )


def run_doctor_checks(
    *,
    env_file: str = ".env",
    repo_root: Path | None = None,
) -> list[DoctorCheckResult]:
    """Run all 10 Stage 19 Windows 10 preflight checks."""
    root = (repo_root or Path.cwd()).resolve()
    cfg = load_config(env_file=env_file)
    return [
        _check_runtime_packages(),
        _check_rust_sushi_native(),
        _check_uia_com_probe(),
        _check_input_guard_hooks(),
        _check_audio_and_clap_vad(cfg),
        _check_process_memory(),
        _check_tailscale_privacy(cfg),
        _check_providers_and_accounts(cfg, root),
        _check_agentshield_ast01_skills(root),
        _check_mcp_readiness(cfg),
    ]


def format_doctor_table(
    results: list[DoctorCheckResult],
    *,
    use_color: bool | None = None,
) -> str:
    """Render a color-coded Windows 10 diagnostic table."""
    if use_color is None:
        use_color = sys.stdout.isatty() and os.environ.get("NO_COLOR", "") == ""

    colors = {
        "PASS": "\x1b[32m",
        "WARN": "\x1b[33m",
        "FAIL": "\x1b[31m",
    }
    reset = "\x1b[0m"

    lines = [
        f"{'Check':<26} {'Status':<8} {'Time(ms)':>8}  Details",
        "-" * 96,
    ]
    for res in results:
        tag = res.status
        tag_rendered = (
            f"{colors.get(tag, '')}{tag:<8}{reset}" if use_color else f"{tag:<8}"
        )
        lines.append(
            f"{res.name:<26} {tag_rendered} {res.duration_ms:>8.1f}  {res.detail}"
        )
    passed = sum(1 for r in results if r.status == "PASS")
    warned = sum(1 for r in results if r.status == "WARN")
    failed = sum(1 for r in results if r.status == "FAIL")
    lines.append("-" * 96)
    lines.append(
        f"Summary: {passed} PASS, {warned} WARN, {failed} FAIL (total {len(results)} checks)"
    )
    return "\n".join(lines)


def run_doctor_cli(
    *,
    env_file: str = ".env",
    as_json: bool = False,
    repo_root: Path | None = None,
) -> int:
    """Execute `sushi doctor` and return 0 iff all required checks pass."""
    results = run_doctor_checks(env_file=env_file, repo_root=repo_root)
    ok = not any(r.status == "FAIL" for r in results)
    if as_json:
        payload = {
            "ok": ok,
            "checks": [r.to_dict() for r in results],
        }
        print(json.dumps(payload, indent=2))
    else:
        print(format_doctor_table(results))
    return 0 if ok else 1
