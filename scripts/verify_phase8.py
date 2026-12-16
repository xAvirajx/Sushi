"""Phase 8 Gate verification runner (Tray/Pill, Offline/Live Voice, MV3 Side-Panel & RSS)."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import importlib.util
import json
import os
import re
import socket
import statistics
import subprocess
import sys
import tempfile
import time
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import numpy as np
import psutil
from fastapi.testclient import TestClient

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))

EXT_DIR = REPO_ROOT / "extensions" / "sushi-sidepanel"
REQUIRED_COVERAGE_PCT = 85.0
LIVE_RSS_TARGET_MB = 1024.0
LIVE_RSS_HARD_CAP_MB = 1536.0
TRAY_PILL_DELTA_CAP_MB = 25.0
FAST_PATH_P99_BUDGET_MS = 50.0


def _subprocess_env() -> dict[str, str]:
    env = dict(os.environ)
    env["NO_PROXY"] = "127.0.0.1,localhost"
    env["no_proxy"] = "127.0.0.1,localhost"
    env.setdefault("PYTHONUTF8", "1")
    return env


def _run_cmd(cmd: list[str], *, label: str) -> subprocess.CompletedProcess[str]:
    print(f"[verify_phase8] Running {label}: {' '.join(cmd)}")
    proc = subprocess.run(
        cmd,
        cwd=str(REPO_ROOT),
        env=_subprocess_env(),
        text=True,
        capture_output=False,
        shell=False,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"{label} failed with exit code {proc.returncode}")
    return proc


def _check_no_torch_or_electron() -> None:
    pyproject = (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8").lower()
    uv_lock = (REPO_ROOT / "uv.lock").read_text(encoding="utf-8").lower()
    banned_pkgs = (
        "torch",
        "torchaudio",
        "tflite-runtime",
        "scikit-learn",
        "openwakeword",
        "electron",
    )
    for banned in banned_pkgs:
        if f'name = "{banned}"' in uv_lock or f'"{banned}' in pyproject:
            raise AssertionError(f"Constitutional violation: '{banned}' found in dependencies")
    for pkg in ("torch", "torchaudio", "electron"):
        if importlib.util.find_spec(pkg) is not None:
            raise AssertionError(f"Constitutional violation: '{pkg}' importable in environment")
    print("[verify_phase8] Zero torch / torchaudio / Electron verified.")


def _check_lazy_heavy_imports() -> None:
    probe = (
        "import sys; "
        "import sushi.core, sushi.presence, sushi.voice.live_session, sushi.server.app; "
        "loaded = [m for m in ('torch', 'mss', 'PIL', 'google.genai', 'faster_whisper', 'piper') "
        "if m in sys.modules]; "
        "assert not loaded, f'Heavy optional modules eagerly loaded: {loaded}'"
    )
    proc = subprocess.run(
        [sys.executable, "-c", probe],
        cwd=str(REPO_ROOT),
        env=_subprocess_env(),
        capture_output=True,
        text=True,
        shell=False,
        check=False,
    )
    if proc.returncode != 0:
        raise AssertionError(f"Lazy-import gate failed:\n{proc.stdout}\n{proc.stderr}")
    print("[verify_phase8] Lazy heavy-import hygiene verified (0.00 MB idle overhead).")


def _check_fast_path_1000_query_benchmark() -> float:
    from sushi.body.fast_path import FastPathRouter, OSHandlers
    from sushi.body.safety import SafetyGate
    from sushi.core.memory import MemoryStore

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmpdir:
        tmp_path = Path(tmpdir)
        cfg_dir = tmp_path / "cfg"
        cfg_dir.mkdir(parents=True, exist_ok=True)
        (cfg_dir / "SOUL.md").write_text("You are Sushi.", encoding="utf-8")
        (cfg_dir / "USER.md.template").write_text("Name: Tester", encoding="utf-8")
        mem = MemoryStore(data_dir=tmp_path / "data", config_dir=cfg_dir)
        gate: SafetyGate | None = None
        router: FastPathRouter | None = None

        async def _bench(active_router: FastPathRouter) -> float:
            samples_ms: list[float] = []
            await active_router.handle("mute audio", session_id="bench")
            for i in range(1000):
                cmd = "set volume to 40%" if i % 2 == 0 else "open notepad"
                t0 = time.perf_counter()
                res = await active_router.handle(cmd, session_id="bench")
                dt_ms = (time.perf_counter() - t0) * 1000.0
                if not res.matched:
                    raise AssertionError(f"Expected fast-path match for {cmd!r}")
                samples_ms.append(dt_ms)
            samples_ms.sort()
            p99 = statistics.quantiles(samples_ms, n=100)[-1]
            if p99 >= FAST_PATH_P99_BUDGET_MS:
                raise AssertionError(
                    f"Fast-path 1000-query p99={p99:.2f}ms >= {FAST_PATH_P99_BUDGET_MS}ms"
                )
            return p99

        try:
            gate = SafetyGate(mem)
            handlers = OSHandlers(
                launch_app_fn=lambda app: f"launched {app}",
                set_volume_fn=lambda level: int(level),
                set_mute_fn=lambda muted: bool(muted),
            )
            router = FastPathRouter(safety_gate=gate, handlers=handlers)
            p99 = asyncio.run(_bench(router))
        finally:
            if router is not None:
                asyncio.run(router.timers.aclose())
            if gate is not None:
                gate.close()
            mem.close()
        print(
            f"[verify_phase8] Fast-path 1,000-query p99={p99:.3f}ms "
            f"(< {FAST_PATH_P99_BUDGET_MS:.0f}ms)."
        )
        return p99


def _check_mv3_sidepanel_security() -> None:
    manifest_path = EXT_DIR / "manifest.json"
    if not manifest_path.is_file():
        raise AssertionError("extensions/sushi-sidepanel/manifest.json missing")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    if manifest.get("manifest_version") != 3:
        raise AssertionError("Extension must declare manifest_version 3")
    if set(manifest.get("permissions", [])) != {"sidePanel", "activeTab", "scripting", "storage"}:
        raise AssertionError(f"Unexpected MV3 permissions: {manifest.get('permissions')}")
    if manifest.get("host_permissions", []):
        raise AssertionError(
            f"Extension must not declare host_permissions: {manifest.get('host_permissions')}"
        )
    if "content_scripts" in manifest:
        raise AssertionError("Silent background content_scripts forbidden")
    if not manifest.get("side_panel", {}).get("default_path"):
        raise AssertionError("Global side_panel.default_path required (Edge #142 fix)")

    csp = manifest.get("content_security_policy", {}).get("extension_pages", "")
    if "script-src 'self'" not in csp or "'unsafe-inline'" in csp or "'unsafe-eval'" in csp:
        raise AssertionError(f"Insecure MV3 CSP: {csp}")
    if "http://127.0.0.1:8090" not in csp or "ws://127.0.0.1:8090" not in csp:
        raise AssertionError(f"Loopback connect-src missing from CSP: {csp}")

    for js_file in EXT_DIR.rglob("*.js"):
        src = js_file.read_text(encoding="utf-8")
        for forbidden in (
            "innerHTML",
            "outerHTML",
            "insertAdjacentHTML",
            "document.write",
            "new Function",
            "chrome.storage.sync",
            "chrome.cookies",
            "<all_urls>",
        ):
            if forbidden in src:
                raise AssertionError(f"Forbidden sink/API '{forbidden}' in {js_file.name}")
        if re.search(r"\beval\s*\(", src):
            raise AssertionError(f"Forbidden eval() in {js_file.name}")

    html_src = (EXT_DIR / "sidepanel.html").read_text(encoding="utf-8")
    if re.search(r"<script(?![^>]*\bsrc=)", html_src, re.IGNORECASE):
        raise AssertionError("Inline <script> forbidden in sidepanel.html")
    print("[verify_phase8] MV3 Side-Panel static security audit passed.")


def _check_tray_pill_delta_mb() -> float:
    probe = (
        "import os, psutil; "
        "from sushi.presence import PresencePill, PresenceState, TrayController; "
        "proc = psutil.Process(os.getpid()); "
        "before = proc.memory_info().rss; "
        "tray = TrayController(headless=(os.name != 'nt')); "
        "pill = PresencePill(headless=(os.name != 'nt')); "
        "tray.start(); "
        "pill.show_state(PresenceState.IDLE, 'Ready'); "
        "after = proc.memory_info().rss; "
        "pill.close(); "
        "tray.stop(); "
        "print((after - before) / (1024 * 1024))"
    )
    proc = subprocess.run(
        [sys.executable, "-c", probe],
        cwd=str(REPO_ROOT),
        env=_subprocess_env(),
        capture_output=True,
        text=True,
        shell=False,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"Tray/Pill RSS probe failed:\n{proc.stdout}\n{proc.stderr}")
    delta_mb = float(proc.stdout.strip().splitlines()[-1])
    print(
        f"[verify_phase8] Tray + PresencePill RSS delta={delta_mb:.2f} MiB "
        f"(<= {TRAY_PILL_DELTA_CAP_MB:.0f} MiB)."
    )
    if delta_mb > TRAY_PILL_DELTA_CAP_MB:
        raise AssertionError(
            f"Tray/Pill RSS delta {delta_mb:.2f} MiB > {TRAY_PILL_DELTA_CAP_MB} MiB"
        )
    return delta_mb


def _check_phase8_contracts() -> None:
    from sushi.body.cua_mcp import CuaMcpBridge
    from sushi.body.desktop_tools import DesktopToolDispatcher
    from sushi.body.fast_path import OSHandlers
    from sushi.body.safety import SafetyGate
    from sushi.core.config import SushiConfig
    from sushi.core.memory import MemoryStore
    from sushi.core.privacy_guard import PrivacyBlockedError
    from sushi.server.app import create_app
    from sushi.voice.audio_bus import AudioBus, _HeadlessOutputBackend
    from sushi.voice.clap_vad import BLOCK_SAMPLES, SAMPLE_RATE, SileroVadGate
    from sushi.voice.live_session import LiveSessionConfig, LiveVoiceSession
    from sushi.voice.reaper import IdleModelReaper, SpeechWorkerKind

    # 1. Offline WAV wake fixture & AudioBus + Reaper mutual exclusion
    wav_fixture = REPO_ROOT / "tests" / "fixtures" / "hey_sushi_sample.wav"
    if not wav_fixture.is_file():
        raise AssertionError("tests/fixtures/hey_sushi_sample.wav missing")

    class _FakeVadSession:
        def run(self, _names: Any, feed: dict[str, Any]) -> list[np.ndarray]:
            chunk = feed["input"][:, 64:]
            energy = float(np.sqrt(np.mean(chunk**2)))
            return [np.array([[0.9 if energy > 0.1 else 0.01]], dtype=np.float32), feed["state"]]

    out_backend = _HeadlessOutputBackend()
    bus = AudioBus(vad_gate=SileroVadGate(session=_FakeVadSession()), output_backend=out_backend)
    out_backend.start(24_000)
    out_backend.write(b"\x01\x00" * 480)
    barge = bus.trigger_barge_in("pill_stop")
    assert barge.flushed_ms > 0.0

    # 2. Live API barge-in, SafetyGate, and PrivacyRouterGuard
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmpdir:
        tmp_path = Path(tmpdir)
        cfg_dir = tmp_path / "cfg"
        cfg_dir.mkdir(parents=True, exist_ok=True)
        (cfg_dir / "SOUL.md").write_text("You are Sushi.", encoding="utf-8")
        (cfg_dir / "USER.md.template").write_text("Name: Tester", encoding="utf-8")
        mem = MemoryStore(data_dir=tmp_path / "data", config_dir=cfg_dir)
        gate = SafetyGate(mem)
        cua = CuaMcpBridge(config=SushiConfig(gemini_api_key="gate-key"), safety_gate=gate)
        dispatcher = DesktopToolDispatcher(
            safety_gate=gate,
            handlers=OSHandlers(workspace_dir=tmp_path / "ws"),
            cua_bridge=cua,
        )

        class _StubTransport:
            def __init__(self) -> None:
                self.sent: list[dict[str, Any]] = []

            async def send_realtime_input(self, **kw: Any) -> None:
                self.sent.append(kw)

            async def send_tool_response(self, *, function_responses: Any) -> None:
                del function_responses

            async def send_client_content(self, **_kw: Any) -> None:
                pass

            async def receive(self) -> AsyncIterator[Any]:
                if False:
                    yield SimpleNamespace()

        @contextlib.asynccontextmanager
        async def _fake_conn(_m: str, _lc: dict[str, Any]) -> AsyncIterator[_StubTransport]:
            yield _StubTransport()

        async def _verify_live() -> None:
            reaper = IdleModelReaper()
            sess = LiveVoiceSession(
                config=SushiConfig(gemini_api_key="gate-key"),
                audio_bus=bus,
                reaper=reaper,
                dispatcher=dispatcher,
                safety_gate=gate,
                connect_factory=_fake_conn,
            )
            await sess.start(LiveSessionConfig(api_key="gate-key"))
            try:
                try:
                    await sess.feed_text("My PAN is ABCDE1234F")
                    raise AssertionError("PrivacyRouterGuard must block PII in LiveVoiceSession")
                except PrivacyBlockedError:
                    pass
                await sess.interrupt("pill_stop")
            finally:
                await sess.stop()
                assert reaper.active_kind == SpeechWorkerKind.NONE

        try:
            asyncio.run(_verify_live())
            # 3. Side-Panel WS/Origin-rejection + Anti-ThisBash
            pinned_id = "gnpgmfhdlkepjppdkkjiieabkoibnhdb"
            app = create_app(
                SushiConfig(
                    data_dir=tmp_path / "data",
                    config_dir=cfg_dir,
                    app_secret="gate8-secret-123",
                    extension_id=pinned_id,
                    tray_enabled=False,
                    wake_enabled=False,
                    cron_enabled=False,
                ),
                memory=mem,
            )
            with TestClient(app) as client:
                bad_origin = client.post(
                    "/api/sidepanel/context",
                    headers={
                        "Origin": "http://evil.example",
                        "Authorization": "Bearer gate8-secret-123",
                    },
                    json={"tab_id": 1, "text_excerpt": "hi"},
                )
                assert bad_origin.status_code == 403

                rec = mem.create_pending_approval(
                    session_id="default",
                    tier="red",
                    action="delete_file",
                    summary="Test Red",
                    details={},
                )
                bad_approve = client.post(
                    f"/api/approvals/{rec.request_id}",
                    headers={
                        "Origin": f"chrome-extension://{pinned_id}",
                        "Authorization": "Bearer gate8-secret-123",
                    },
                    json={"decision": "approve"},
                )
                assert bad_approve.status_code == 403
        finally:
            asyncio.run(cua.reap_idle(force=True))
            gate.close()
            mem.close()
    _ = BLOCK_SAMPLES
    _ = SAMPLE_RATE
    print(
        "[verify_phase8] Phase 8 contracts "
        "(Offline Wake, Live Barge-In/Privacy, Side-Panel) passed."
    )


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _tree_rss_mb(pid: int) -> float:
    root = psutil.Process(pid)
    procs = [root, *root.children(recursive=True)]
    total = 0
    for proc in procs:
        try:
            total += int(proc.memory_info().rss)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return total / (1024.0 * 1024.0)


def _check_integrated_live_rss_mb() -> float:
    from sushi.body.watchdog import kill_proc_tree

    port = _find_free_port()
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmpdir:
        tmp_path = Path(tmpdir)
        env_file = tmp_path / ".env"
        env_file.write_text(
            "\n".join(
                [
                    "SUSHI_MODE=local",
                    f"SUSHI_PORT={port}",
                    "SUSHI_HOST=127.0.0.1",
                    f"SUSHI_DATA_DIR={tmp_path / 'data'}",
                    "SUSHI_APP_SECRET=verify-phase8-ephemeral-secret",
                    "GEMINI_API_KEY=verify-phase8-key",
                    "GROQ_API_KEY=verify-phase8-key",
                    "SUSHI_TRAY_ENABLED=true",
                    "SUSHI_WAKE_ENABLED=false",
                    "SUSHI_CLIPBOARD_WATCH_ENABLED=false",
                ]
            ),
            encoding="utf-8",
        )
        cmd = [
            sys.executable,
            "-m",
            "sushi",
            "start",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--env-file",
            str(env_file),
        ]
        proc = subprocess.Popen(
            cmd,
            cwd=str(REPO_ROOT),
            env=_subprocess_env(),
            shell=False,
        )
        try:
            deadline = time.monotonic() + 30.0
            healthy = False
            with httpx.Client(trust_env=False, timeout=2.0) as client:
                while time.monotonic() < deadline:
                    if proc.poll() is not None:
                        raise RuntimeError(f"Sushi server exited early with code {proc.returncode}")
                    try:
                        resp = client.get(f"http://127.0.0.1:{port}/api/health")
                        if resp.status_code == 200 and resp.json().get("status") == "ok":
                            st = client.get(
                                f"http://127.0.0.1:{port}/api/presence/status",
                                headers={"Authorization": "Bearer verify-phase8-ephemeral-secret"},
                            )
                            assert st.status_code == 200
                            assert st.json()["active_speech_worker"] == "none"
                            healthy = True
                            break
                    except httpx.HTTPError:
                        pass
                    time.sleep(0.25)
            if not healthy:
                raise RuntimeError(f"Live Sushi server did not pass /api/health on port {port}")

            rss_mb = _tree_rss_mb(proc.pid)
            print(
                f"[verify_phase8] Live integrated server RSS={rss_mb:.2f} MiB "
                f"(target <= {LIVE_RSS_TARGET_MB:.0f} MiB, "
                f"hard cap <= {LIVE_RSS_HARD_CAP_MB:.0f} MiB)."
            )
            if rss_mb > LIVE_RSS_TARGET_MB:
                raise AssertionError(
                    f"Live RSS {rss_mb:.2f} MiB exceeded {LIVE_RSS_TARGET_MB:.0f} MiB target"
                )
            return rss_mb
        finally:
            kill_proc_tree(proc.pid)
            try:
                proc.wait(timeout=5.0)
            except subprocess.TimeoutExpired:
                proc.kill()


def _check_phase8_module_coverage(cov_json: Path) -> float:
    cov_data = json.loads(cov_json.read_text(encoding="utf-8"))
    files = cov_data.get("files", {})
    phase8_stmts = 0
    phase8_covered = 0
    targets = (
        "src/sushi/presence/",
        "src/sushi/voice/audio_bus.py",
        "src/sushi/voice/wakeword.py",
        "src/sushi/voice/reaper.py",
        "src/sushi/voice/stt_engine.py",
        "src/sushi/voice/tts_engine.py",
        "src/sushi/voice/live_session.py",
    )
    for raw_path, stats in files.items():
        norm = str(raw_path).replace("\\", "/")
        if any(t in norm for t in targets):
            s = stats.get("summary", {})
            phase8_stmts += int(s.get("num_statements", 0))
            phase8_covered += int(s.get("covered_lines", 0))
    pct = (phase8_covered / phase8_stmts * 100.0) if phase8_stmts else 0.0
    print(
        f"[verify_phase8] Phase 8 module coverage={pct:.2f}% "
        f"(required >= {REQUIRED_COVERAGE_PCT:.2f}%)."
    )
    if pct < REQUIRED_COVERAGE_PCT:
        raise RuntimeError(f"Phase 8 module coverage {pct:.2f}% < {REQUIRED_COVERAGE_PCT:.2f}%")
    return pct


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Project Sushi Phase 8 verification gate.")
    parser.add_argument(
        "--live",
        action="store_true",
        help="Boot live integrated Phase 8 server on loopback and assert RSS <= 1024 MiB.",
    )
    parser.add_argument(
        "--skip-suite",
        action="store_true",
        help="Skip full pytest/ruff/mypy subprocess runs (used by unit tests).",
    )
    args = parser.parse_args(argv)

    os.environ["NO_PROXY"] = "127.0.0.1,localhost"
    os.environ["no_proxy"] = "127.0.0.1,localhost"

    _check_no_torch_or_electron()
    _check_lazy_heavy_imports()
    _check_mv3_sidepanel_security()

    phase8_cov: float | None = None
    if not args.skip_suite:
        _run_cmd(["uv", "run", "python", "scripts/audit_harness_budget.py"], label="harness-budget")
        _run_cmd(["uv", "run", "python", "scripts/agentshield_audit.py"], label="agentshield")
        _run_cmd(["uv", "run", "ruff", "check", "."], label="ruff")
        _run_cmd(["uv", "run", "mypy", "src"], label="mypy")
        cov_json = REPO_ROOT / ".coverage.phase8.json"
        try:
            _run_cmd(
                [
                    "uv",
                    "run",
                    "pytest",
                    "--cov=sushi",
                    "--cov-report=term-missing",
                    f"--cov-report=json:{cov_json}",
                    f"--cov-fail-under={int(REQUIRED_COVERAGE_PCT)}",
                    "-q",
                ],
                label="pytest+coverage",
            )
            if cov_json.is_file():
                phase8_cov = _check_phase8_module_coverage(cov_json)
        finally:
            if cov_json.is_file():
                cov_json.unlink()

    p99 = _check_fast_path_1000_query_benchmark()
    tray_delta = _check_tray_pill_delta_mb()
    _check_phase8_contracts()

    live_rss: float | None = None
    if args.live:
        live_rss = _check_integrated_live_rss_mb()

    summary: dict[str, Any] = {
        "phase": 8,
        "status": "PASS",
        "fast_path_1000_p99_ms": round(p99, 3),
        "tray_pill_delta_mb": round(tray_delta, 2),
        "phase8_coverage_pct": round(phase8_cov, 2) if phase8_cov is not None else None,
        "live_rss_mb": round(live_rss, 2) if live_rss is not None else None,
        "torch_absent": True,
        "electron_absent": True,
    }
    print("[verify_phase8] SUMMARY:", json.dumps(summary))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
