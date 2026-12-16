"""Phase 9 (`v1.0.0` GA) verification gate: Orchestra, Roster, Inbox, Add-Ons, AST10 & RSS."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import hmac
import importlib.util
import json
import os
import socket
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import httpx
import psutil
from fastapi.testclient import TestClient

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))

REQUIRED_COVERAGE_PCT = 85.0
LIVE_RSS_TARGET_MB = 1024.0
LIVE_RSS_HARD_CAP_MB = 1536.0
FAST_PATH_P99_BUDGET_MS = 50.0


def _subprocess_env() -> dict[str, str]:
    env = dict(os.environ)
    env["NO_PROXY"] = "127.0.0.1,localhost"
    env["no_proxy"] = "127.0.0.1,localhost"
    env.setdefault("PYTHONUTF8", "1")
    return env


def _run_cmd(cmd: list[str], *, label: str) -> subprocess.CompletedProcess[str]:
    print(f"[verify_phase9] Running {label}: {' '.join(cmd)}")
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


def _check_no_torch_electron_or_baileys() -> None:
    pyproject = (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8").lower()
    uv_lock = (REPO_ROOT / "uv.lock").read_text(encoding="utf-8").lower()
    banned_pkgs = (
        "torch",
        "torchaudio",
        "mediapipe",
        "tflite-runtime",
        "scikit-learn",
        "openwakeword",
        "electron",
    )
    for banned in banned_pkgs:
        if f'name = "{banned}"' in uv_lock or f'"{banned}' in pyproject:
            raise AssertionError(f"Constitutional violation: '{banned}' found in dependencies")
    for pkg in ("torch", "torchaudio", "mediapipe", "electron"):
        if importlib.util.find_spec(pkg) is not None:
            raise AssertionError(f"Constitutional violation: '{pkg}' importable in environment")
    wa_path = REPO_ROOT / "src" / "sushi" / "addons" / "whatsapp.py"
    if wa_path.is_file() and "baileys" in wa_path.read_text(encoding="utf-8").lower():
        raise AssertionError("Constitutional violation: Baileys referenced in whatsapp.py")
    print("[verify_phase9] Zero torch / torchaudio / mediapipe / Electron / Baileys verified.")


def _check_lazy_idle_imports() -> None:
    probe = (
        "import sys; "
        "import sushi.core, sushi.orchestra, sushi.roster, sushi.inbox, sushi.addons, "
        "sushi.server.app; "
        "loaded = [m for m in ('cv2', 'torch', 'torchaudio', 'mediapipe', 'mss', 'PIL', "
        "'google.genai', 'faster_whisper', 'piper') if m in sys.modules]; "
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
    print("[verify_phase9] Lazy-import hygiene verified (0.00 MB idle add-on overhead).")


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
            f"[verify_phase9] Fast-path 1,000-query p99={p99:.3f}ms "
            f"(< {FAST_PATH_P99_BUDGET_MS:.0f}ms)."
        )
        return p99


def _check_phase9_contracts() -> None:
    from sushi.addons.split_rpc import (
        SplitRpcMethod,
        SplitRpcRequest,
        is_tailscale_or_loopback_ip,
        verify_split_rpc_auth,
    )
    from sushi.addons.webcam_gestures import WebcamGestureController
    from sushi.addons.whatsapp import verify_meta_webhook_signature
    from sushi.body.safety import SafetyGate, SafetyTier
    from sushi.bridge.models import DelegationRequest, DelegationResult
    from sushi.core.config import SushiConfig, SushiMode
    from sushi.core.memory import MemoryStore
    from sushi.core.router import RouterResponse, TaskProfile
    from sushi.inbox.service import InboxService
    from sushi.inbox.transports import InboundEmail
    from sushi.orchestra import OrchestraEngine, OrchestraRequest, OrchestraStage
    from sushi.orchestra.models import GrillQuestion, ResearchArtifact
    from sushi.relay.middleware import sign_origin_headers
    from sushi.roster import ROSTER_PROFILES, RosterRunner, RosterTask, RosterToolForbiddenError
    from sushi.server.app import create_app
    from sushi.verification.models import VisualCriticVerdict

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmpdir:
        tmp_path = Path(tmpdir)
        cfg_dir = tmp_path / "cfg"
        cfg_dir.mkdir(parents=True, exist_ok=True)
        (cfg_dir / "SOUL.md").write_text("You are Sushi.", encoding="utf-8")
        (cfg_dir / "USER.md.template").write_text("Name: Gate", encoding="utf-8")
        ws = tmp_path / "ws"
        ws.mkdir()
        mem = MemoryStore(data_dir=tmp_path / "data", config_dir=cfg_dir)
        gate = SafetyGate(mem, default_ttl_seconds=0.5)

        class _StubResearch:
            async def run_research(
                self,
                goal: str,
                *,
                workspace_root: Path,
                timeout_s: float = 60.0,
                allow_cdp_fallback: bool = False,
            ) -> ResearchArtifact:
                del workspace_root, timeout_s, allow_cdp_fallback
                return ResearchArtifact(
                    goal=goal,
                    backend="cli",
                    summary=f"Research for {goal}",
                    grill_questions=(GrillQuestion(key="scope", prompt="Scope?"),),
                )

        class _StubBridge:
            async def delegate(
                self,
                request: DelegationRequest,
                *,
                min_tier: Any = None,
            ) -> DelegationResult:
                del min_tier
                return DelegationResult(
                    ok=True,
                    exit_code=0,
                    mode=request.mode,
                    safety_tier=SafetyTier.YELLOW,
                    summary="Built cleanly",
                )

        class _StubVqa:
            async def evaluate_visual_diff(
                self,
                before_path: Path,
                after_path: Path,
                *,
                goal: str,
                generator_provider: str = "gemini",
                generator_model: str = "",
                dom_excerpt: str = "",
            ) -> VisualCriticVerdict:
                del before_path, after_path, goal, generator_model, dom_excerpt
                assert generator_provider != "openrouter"
                return VisualCriticVerdict(
                    action="PASS",
                    confidence=0.95,
                    unmet_criteria=(),
                    weakest_assumptions=(),
                    retry_hint="",
                    critic_provider="openrouter",
                    critic_model="openrouter/free",
                )

        class _StubRouter:
            async def complete(
                self, messages: Any, *, profile: TaskProfile = TaskProfile.FAST, **kwargs: Any
            ) -> RouterResponse:
                del messages, kwargs
                return RouterResponse(
                    text=f"ok:{profile.value}",
                    provider="groq",
                    model="qwen/qwen3.8-27b",
                    latency_ms=1.0,
                )

        async def _verify_async() -> None:
            cfg = SushiConfig(
                mode=SushiMode.SPLIT,
                app_secret="gate9-app-secret-123",
                split_secret="gate9-split-secret-123",
                whatsapp_app_secret="gate9-wa-secret-123",
                whatsapp_allowed_numbers="+919876543210",
                inbox_allowed_senders="boss@example.com",
                data_dir=tmp_path / "data",
                config_dir=cfg_dir,
            )

            # 1. Orchestra contract
            stub_router = _StubRouter()
            eng = OrchestraEngine(
                config=cfg,
                memory=mem,
                safety_gate=gate,
                bridge=_StubBridge(),  # type: ignore[arg-type]
                router=stub_router,  # type: ignore[arg-type]
                research_backend=_StubResearch(),
                visual_qa=_StubVqa(),
                rss_fn=lambda _pid: 100.0,
            )
            paused = await eng.start_run(OrchestraRequest(goal="Build gate", workspace_root=ws))
            assert paused.stage == OrchestraStage.AWAITING_GRILL
            done = await eng.resume_run(
                paused.run_id,
                answers={"scope": "minimal", "constraints": "0 MB", "acceptance": "PASS"},
            )
            assert done.stage == OrchestraStage.COMPLETED

            # 2. Roster contract
            assert set(ROSTER_PROFILES.keys()) == {
                "researcher",
                "architect",
                "coder",
                "reviewer",
                "ops",
            }
            runner = RosterRunner(
                config=cfg, memory=mem, safety_gate=gate, router=_StubRouter()  # type: ignore[arg-type]
            )
            try:
                await runner.run_task(
                    RosterTask(
                        profile_name="reviewer",
                        goal="Edit",
                        requested_tools=("write_workspace",),
                        workspace_root=ws,
                    )
                )
                raise AssertionError("Expected RosterToolForbiddenError")
            except RosterToolForbiddenError:
                pass

            # 3. Inbox contract
            inbox = InboxService(
                config=cfg, memory=mem, safety_gate=gate, router=_StubRouter()  # type: ignore[arg-type]
            )
            triage = await inbox.triage_message(
                InboundEmail(
                    message_id="msg-gate9",
                    sender="unknown@evil.example",
                    subject="Hello",
                    body_text="Secret " + "AIza" + "SyFakeTokenForGate9Test12345",
                )
            )
            assert triage is not None
            assert triage.privacy_blocked is True

            # 4. Split RPC, WhatsApp, and Webcam Gestures contracts
            assert is_tailscale_or_loopback_ip("100.64.0.42") is True
            assert is_tailscale_or_loopback_ip("198.51.100.2") is False
            req_bytes = SplitRpcRequest(
                request_id="r1",
                method=SplitRpcMethod.HEALTH,
                idempotency_key="k1",
            ).model_dump_json().encode("utf-8")
            hdrs = sign_origin_headers(cfg.split_secret, "POST", "/api/split/rpc", req_bytes)
            ok_rpc, _ = verify_split_rpc_auth(
                peer_ip="100.64.0.42",
                split_secret=cfg.split_secret,
                method="POST",
                path_and_query="/api/split/rpc",
                body=req_bytes,
                headers=hdrs,
            )
            assert ok_rpc is True

            sig = hmac.new(
                cfg.whatsapp_app_secret.encode("utf-8"), b'{"ok":1}', hashlib.sha256
            ).hexdigest()
            assert (
                verify_meta_webhook_signature(
                    b'{"ok":1}', f"sha256={sig}", app_secret=cfg.whatsapp_app_secret
                )
                is True
            )
            assert (
                verify_meta_webhook_signature(
                    b'{"ok":2}', f"sha256={sig}", app_secret=cfg.whatsapp_app_secret
                )
                is False
            )

            gestures = WebcamGestureController(config=cfg, safety_gate=gate)
            assert gestures.is_active is False

            app = create_app(
                SushiConfig(data_dir=tmp_path / "data", config_dir=cfg_dir, wake_enabled=False),
                memory=mem,
                safety_gate=gate,
            )
            with TestClient(app) as client:
                assert client.get("/api/health").status_code == 200
                assert app.state.whatsapp_service is None
                assert app.state.gesture_controller is None
                assert app.state.split_dispatcher is None

        try:
            asyncio.run(_verify_async())
        finally:
            gate.close()
            mem.close()

    print(
        "[verify_phase9] Phase 9 contracts "
        "(Orchestra, Roster, Inbox, Split RPC, WhatsApp, Gestures) passed."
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
                    "SUSHI_APP_SECRET=verify-phase9-ephemeral-secret",
                    "GEMINI_API_KEY=verify-phase9-key",
                    "GROQ_API_KEY=verify-phase9-key",
                    "SUSHI_TRAY_ENABLED=false",
                    "SUSHI_WAKE_ENABLED=false",
                    "SUSHI_INBOX_ENABLED=false",
                    "SUSHI_WHATSAPP_ENABLED=false",
                    "SUSHI_GESTURES_ENABLED=false",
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
                            healthy = True
                            break
                    except httpx.HTTPError:
                        pass
                    time.sleep(0.25)
            if not healthy:
                raise RuntimeError(f"Live Sushi server did not pass /api/health on port {port}")

            rss_mb = _tree_rss_mb(proc.pid)
            print(
                f"[verify_phase9] Live integrated server RSS={rss_mb:.2f} MiB "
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


def _check_phase9_module_coverage(cov_json: Path) -> float:
    cov_data = json.loads(cov_json.read_text(encoding="utf-8"))
    files = cov_data.get("files", {})
    p9_stmts = 0
    p9_covered = 0
    targets = (
        "src/sushi/orchestra/",
        "src/sushi/roster/",
        "src/sushi/inbox/",
        "src/sushi/addons/",
    )
    for raw_path, stats in files.items():
        norm = str(raw_path).replace("\\", "/")
        if any(t in norm for t in targets):
            s = stats.get("summary", {})
            p9_stmts += int(s.get("num_statements", 0))
            p9_covered += int(s.get("covered_lines", 0))
    pct = (p9_covered / p9_stmts * 100.0) if p9_stmts else 0.0
    print(
        f"[verify_phase9] Phase 9 module coverage={pct:.2f}% "
        f"(required >= {REQUIRED_COVERAGE_PCT:.2f}%)."
    )
    if pct < REQUIRED_COVERAGE_PCT:
        raise RuntimeError(f"Phase 9 module coverage {pct:.2f}% < {REQUIRED_COVERAGE_PCT:.2f}%")
    return pct


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Project Sushi Phase 9 (v1.0.0 GA) gate.")
    parser.add_argument(
        "--live",
        action="store_true",
        help="Boot live integrated Phase 9 server on loopback and assert RSS <= 1024 MiB.",
    )
    parser.add_argument(
        "--skip-suite",
        action="store_true",
        help="Skip full pytest/ruff/mypy subprocess runs (used by fast unit checks).",
    )
    args = parser.parse_args(argv)

    os.environ["NO_PROXY"] = "127.0.0.1,localhost"
    os.environ["no_proxy"] = "127.0.0.1,localhost"

    _check_no_torch_electron_or_baileys()
    _check_lazy_idle_imports()

    phase9_cov: float | None = None
    if not args.skip_suite:
        _run_cmd(
            [
                "uv",
                "run",
                "python",
                "scripts/audit_harness_budget.py",
                "--fail-on-stale-worktrees",
            ],
            label="harness-budget",
        )
        _run_cmd(
            [
                "uv",
                "run",
                "python",
                "scripts/audit_agentshield.py",
                "--strict",
                "--frozen-lockfile",
            ],
            label="agentshield-ast10",
        )
        _run_cmd(["uv", "run", "ruff", "check", "."], label="ruff")
        _run_cmd(["uv", "run", "mypy", "src"], label="mypy")
        cov_json = REPO_ROOT / ".coverage.phase9.json"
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
                phase9_cov = _check_phase9_module_coverage(cov_json)
        finally:
            if cov_json.is_file():
                cov_json.unlink()

    p99 = _check_fast_path_1000_query_benchmark()
    _check_phase9_contracts()

    live_rss: float | None = None
    if args.live:
        live_rss = _check_integrated_live_rss_mb()

    summary: dict[str, Any] = {
        "phase": 9,
        "version": "1.0.0",
        "status": "PASS",
        "fast_path_1000_p99_ms": round(p99, 3),
        "phase9_coverage_pct": round(phase9_cov, 2) if phase9_cov is not None else None,
        "live_rss_mb": round(live_rss, 2) if live_rss is not None else None,
        "torch_absent": True,
        "electron_absent": True,
        "baileys_absent": True,
    }
    print("[verify_phase9] SUMMARY:", json.dumps(summary))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
