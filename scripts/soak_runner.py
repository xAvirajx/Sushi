"""72-hour Session 1 soak runner, chaos drill, and ADR-008 telemetry analyzer."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import gc
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import psutil
import uvicorn
import websockets

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from sushi.body.safety import ApprovalTimeoutError, ExecutionRequest, SafetyGate  # noqa: E402
from sushi.body.watchdog import (  # noqa: E402
    WatchdogState,
    WatchdogSupervisor,
    kill_proc_tree,
    process_tree_rss_mb,
)
from sushi.core.config import SushiConfig  # noqa: E402
from sushi.core.memory import MemoryStore  # noqa: E402
from sushi.core.router import LLMRouter  # noqa: E402
from sushi.server.app import create_app  # noqa: E402

DEFAULT_SOAK_DURATION_HOURS = 72.0
DEFAULT_SOAK_INTERVAL_S = 60.0
DEFAULT_WARMUP_MINUTES = 15.0
DEFAULT_MAX_TELEMETRY_BYTES = 10 * 1024 * 1024
DEFAULT_MAX_TELEMETRY_BACKUPS = 3

STEADY_RSS_MAX_MB = 1024.0
HARD_RSS_PEAK_MB = 1536.0
MAX_RSS_SLOPE_MB_PER_HR = 0.5
MAX_ACCELERATED_RSS_DELTA_MB = 2.0
MAX_WAL_SIZE_MB = 8.0
MAX_HANDLE_TASK_DELTA = 2
MAX_LOOP_LAG_MS = 250.0


@dataclass(frozen=True, slots=True)
class TelemetrySample:
    """Single periodic soak telemetry snapshot."""

    timestamp: str
    elapsed_s: float
    rss_mb: float
    vms_mb: float
    db_mb: float
    wal_mb: float
    open_handles: int
    asyncio_tasks: int
    loop_lag_ms: float


@dataclass(frozen=True, slots=True)
class SoakAnalysis:
    """ADR-008 pass/fail evaluation across collected soak telemetry."""

    ok: bool
    sample_count: int
    duration_s: float
    steady_rss_mb: float
    peak_rss_mb: float
    rss_slope_mb_per_hr: float
    rss_delta_mb: float
    max_wal_mb: float
    handles_delta: int
    tasks_delta: int
    max_loop_lag_ms: float
    failures: tuple[str, ...]


class RotatingJsonlWriter:
    """Bounded size-rotating JSONL telemetry writer."""

    def __init__(
        self,
        path: Path,
        *,
        max_bytes: int = DEFAULT_MAX_TELEMETRY_BYTES,
        backup_count: int = DEFAULT_MAX_TELEMETRY_BACKUPS,
    ) -> None:
        self._path = Path(path)
        self._max_bytes = max(128, int(max_bytes))
        self._backup_count = max(1, int(backup_count))
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._fh = self._path.open("a", encoding="utf-8")

    def _rotate_if_needed(self, next_bytes: int) -> None:
        self._fh.flush()
        try:
            current_size = self._path.stat().st_size
        except OSError:
            current_size = 0
        if current_size + next_bytes <= self._max_bytes or current_size == 0:
            return
        self._fh.close()
        for idx in range(self._backup_count, 0, -1):
            src = (
                self._path
                if idx == 1
                else self._path.with_name(f"{self._path.name}.{idx - 1}")
            )
            dst = self._path.with_name(f"{self._path.name}.{idx}")
            if idx == self._backup_count and dst.exists():
                dst.unlink()
            if src.exists():
                if dst.exists():
                    dst.unlink()
                src.replace(dst)
        self._fh = self._path.open("a", encoding="utf-8")

    def write_record(self, payload: Mapping[str, Any]) -> None:
        """Append one JSONL line, rotating backups if size exceeds `max_bytes`."""
        line = json.dumps(dict(payload), ensure_ascii=False) + "\n"
        self._rotate_if_needed(len(line.encode("utf-8")))
        self._fh.write(line)
        self._fh.flush()

    def close(self) -> None:
        """Close the active log file handle."""
        if not self._fh.closed:
            self._fh.flush()
            self._fh.close()


def _pick_free_port(preferred: int = 8190) -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        if sock.connect_ex(("127.0.0.1", preferred)) != 0:
            return preferred
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _process_tree_stats(pid: int) -> tuple[float, float, int]:
    """Return `(rss_mb, vms_mb, open_handles)` across `pid` and descendants."""
    try:
        root = psutil.Process(pid)
        procs = [root, *root.children(recursive=True)]
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        return 0.0, 0.0, 0

    rss_bytes = 0
    vms_bytes = 0
    handles = 0
    for proc in procs:
        try:
            mem = proc.memory_info()
            rss_bytes += int(mem.rss)
            vms_bytes += int(mem.vms)
            if hasattr(proc, "num_handles"):
                handles += int(proc.num_handles())
            elif hasattr(proc, "num_fds"):
                handles += int(proc.num_fds())
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return (
        round(rss_bytes / (1024.0 * 1024.0), 3),
        round(vms_bytes / (1024.0 * 1024.0), 3),
        handles,
    )


def _linear_slope_mb_per_hr(samples: Sequence[tuple[float, float]]) -> float:
    """Compute ordinary least-squares RSS growth slope in MiB/hour."""
    if len(samples) < 2:
        return 0.0
    xs = [t / 3600.0 for t, _ in samples]
    ys = [r for _, r in samples]
    mean_x = sum(xs) / len(xs)
    mean_y = sum(ys) / len(ys)
    denom = sum((x - mean_x) ** 2 for x in xs)
    if denom <= 0.0:
        return 0.0
    numer = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys, strict=True))
    return numer / denom


def analyze_telemetry_records(
    records: Sequence[Mapping[str, Any]],
    *,
    warmup_s: float = DEFAULT_WARMUP_MINUTES * 60.0,
    accelerated: bool | None = None,
) -> SoakAnalysis:
    """Evaluate soak telemetry against locked ADR-008 thresholds."""
    if not records:
        return SoakAnalysis(
            ok=False,
            sample_count=0,
            duration_s=0.0,
            steady_rss_mb=0.0,
            peak_rss_mb=0.0,
            rss_slope_mb_per_hr=0.0,
            rss_delta_mb=0.0,
            max_wal_mb=0.0,
            handles_delta=0,
            tasks_delta=0,
            max_loop_lag_ms=0.0,
            failures=("No telemetry samples recorded.",),
        )

    parsed: list[TelemetrySample] = [
        TelemetrySample(
            timestamp=str(r.get("timestamp", "")),
            elapsed_s=float(r.get("elapsed_s", 0.0)),
            rss_mb=float(r.get("rss_mb", 0.0)),
            vms_mb=float(r.get("vms_mb", 0.0)),
            db_mb=float(r.get("db_mb", 0.0)),
            wal_mb=float(r.get("wal_mb", 0.0)),
            open_handles=int(r.get("open_handles", 0)),
            asyncio_tasks=int(r.get("asyncio_tasks", 0)),
            loop_lag_ms=float(r.get("loop_lag_ms", 0.0)),
        )
        for r in records
    ]
    parsed.sort(key=lambda s: s.elapsed_s)

    first_t = parsed[0].elapsed_s
    last_t = parsed[-1].elapsed_s
    duration_s = max(0.0, last_t - first_t)
    is_accel: bool
    if accelerated is not None:
        is_accel = accelerated
    else:
        mode_vals = {
            str(r.get("mode", "")).strip().lower()
            for r in records
            if isinstance(r.get("mode"), str) and str(r.get("mode", "")).strip()
        }
        if "live" in mode_vals:
            is_accel = False
        elif "accelerated" in mode_vals or "live_smoke" in mode_vals:
            is_accel = True
        else:
            is_accel = duration_s < 3600.0

    effective_warmup = warmup_s if any(s.elapsed_s >= warmup_s for s in parsed[:-1]) else 0.0
    post_warmup = [s for s in parsed if s.elapsed_s >= effective_warmup]
    if len(post_warmup) < 2:
        post_warmup = parsed

    steady_rss_mb = max(s.rss_mb for s in post_warmup)
    peak_rss_mb = max(s.rss_mb for s in parsed)
    slope = _linear_slope_mb_per_hr([(s.elapsed_s, s.rss_mb) for s in post_warmup])
    rss_delta_mb = post_warmup[-1].rss_mb - post_warmup[0].rss_mb
    max_wal_mb = max(s.wal_mb for s in parsed)
    handles_delta = post_warmup[-1].open_handles - post_warmup[0].open_handles
    tasks_delta = post_warmup[-1].asyncio_tasks - post_warmup[0].asyncio_tasks
    max_loop_lag_ms = max(s.loop_lag_ms for s in parsed)

    failures: list[str] = []
    if steady_rss_mb > STEADY_RSS_MAX_MB:
        failures.append(
            f"Steady RSS {steady_rss_mb:.2f} MB exceeded {STEADY_RSS_MAX_MB:.1f} MB."
        )
    if peak_rss_mb >= HARD_RSS_PEAK_MB:
        failures.append(
            f"Peak RSS {peak_rss_mb:.2f} MB reached hard cap {HARD_RSS_PEAK_MB:.1f} MB."
        )
    if is_accel:
        if rss_delta_mb > MAX_ACCELERATED_RSS_DELTA_MB:
            failures.append(
                f"Accelerated RSS delta {rss_delta_mb:.2f} MB exceeded "
                f"{MAX_ACCELERATED_RSS_DELTA_MB:.1f} MB."
            )
    elif slope > MAX_RSS_SLOPE_MB_PER_HR:
        failures.append(
            f"Linear RSS slope {slope:.3f} MB/hr exceeded {MAX_RSS_SLOPE_MB_PER_HR:.2f} MB/hr."
        )
    if max_wal_mb > MAX_WAL_SIZE_MB:
        failures.append(
            f"SQLite WAL size {max_wal_mb:.2f} MB exceeded {MAX_WAL_SIZE_MB:.1f} MB."
        )
    if handles_delta > MAX_HANDLE_TASK_DELTA:
        failures.append(
            f"Open handle delta +{handles_delta} exceeded +{MAX_HANDLE_TASK_DELTA}."
        )
    if tasks_delta > MAX_HANDLE_TASK_DELTA:
        failures.append(
            f"Asyncio task delta +{tasks_delta} exceeded +{MAX_HANDLE_TASK_DELTA}."
        )
    if max_loop_lag_ms >= MAX_LOOP_LAG_MS:
        failures.append(
            f"Max event-loop lag {max_loop_lag_ms:.2f} ms >= {MAX_LOOP_LAG_MS:.1f} ms."
        )

    return SoakAnalysis(
        ok=not failures,
        sample_count=len(parsed),
        duration_s=round(duration_s, 3),
        steady_rss_mb=round(steady_rss_mb, 3),
        peak_rss_mb=round(peak_rss_mb, 3),
        rss_slope_mb_per_hr=round(slope, 4),
        rss_delta_mb=round(rss_delta_mb, 3),
        max_wal_mb=round(max_wal_mb, 3),
        handles_delta=handles_delta,
        tasks_delta=tasks_delta,
        max_loop_lag_ms=round(max_loop_lag_ms, 3),
        failures=tuple(failures),
    )


async def _run_soak_tick(
    *,
    http_client: httpx.AsyncClient,
    ws_url: str,
    app_secret: str,
    memory: MemoryStore | None,
    safety_gate: SafetyGate | None,
    cycle: int,
    wal_churn_writes: int,
) -> tuple[float, int | None]:
    """Execute one zero-quota soak tick and return `(loop_lag_ms, child_asyncio_tasks)`."""
    # 1. Measure event-loop lag across a short scheduled yield
    target_sleep = 0.005
    t_sched = time.perf_counter()
    await asyncio.sleep(target_sleep)
    loop_lag_ms = max(0.0, (time.perf_counter() - t_sched - target_sleep) * 1000.0)

    # 2. HTTP /api/health
    health_resp = await http_client.get("/api/health")
    if health_resp.status_code != 200:
        raise RuntimeError(f"/api/health returned HTTP {health_resp.status_code}")
    health_body = health_resp.json()
    raw_tasks = health_body.get("asyncio_tasks")
    child_tasks = int(raw_tasks) if isinstance(raw_tasks, int) else None

    # 3. WebSocket connect/auth/ping/fast-path/disconnect churn
    async with websockets.connect(ws_url, open_timeout=5.0, close_timeout=2.0) as ws:
        await ws.send(json.dumps({"type": "auth", "secret": app_secret}))
        await ws.send(json.dumps({"type": "ping"}))
        pong = json.loads(await asyncio.wait_for(ws.recv(), timeout=5.0))
        if pong.get("type") != "pong":
            raise RuntimeError(f"Expected pong, got {pong}")

        async def _recv_non_progress() -> dict[str, Any]:
            while True:
                frame: dict[str, Any] = json.loads(await asyncio.wait_for(ws.recv(), timeout=5.0))
                if frame.get("type") not in {"turn_stage", "thinking_delta"}:
                    return frame

        await ws.send(
            json.dumps(
                {
                    "type": "user_message",
                    "session_id": "soak",
                    "text": "time now",
                }
            )
        )
        chunk = await _recv_non_progress()
        done = await _recv_non_progress()
        if chunk.get("provider") != "fast_path" or done.get("type") != "assistant_done":
            raise RuntimeError(f"Unexpected fast-path soak frames: {chunk} / {done}")

        if memory is None:
            # Live out-of-process soak: drive Red-card deny directly against child server API
            await ws.send(
                json.dumps(
                    {
                        "type": "user_message",
                        "session_id": "soak",
                        "text": f"delete soak_nonexistent_{cycle}.txt",
                    }
                )
            )
            card = await _recv_non_progress()
            if card.get("type") != "approval_request":
                raise RuntimeError(f"Expected approval_request in soak, got {card}")
            deny_live = await http_client.post(
                f"/api/approvals/{card['request_id']}",
                json={"decision": "deny"},
            )
            if deny_live.status_code != 200:
                raise RuntimeError(f"Live Red-card deny failed: HTTP {deny_live.status_code}")

    # 4. In-process accelerated WAL churn & Red-card deny/expire checks
    if memory is not None:
        for idx in range(wal_churn_writes):
            memory.add_message("soak_wal", "user", f"cycle-{cycle}-row-{idx} " + ("w" * 128))
        memory.recall("cycle")
        memory.maybe_checkpoint_wal()

        pending_deny = memory.create_pending_approval(
            session_id="soak",
            tier="red",
            action="delete_file",
            summary=f"Soak deny cycle {cycle}",
            details={"path": "nonexistent_soak.txt"},
            ttl_seconds=30,
        )
        deny_res = await http_client.post(
            f"/api/approvals/{pending_deny.request_id}",
            json={"decision": "deny"},
        )
        if deny_res.status_code != 200:
            raise RuntimeError(f"Red-card deny failed: HTTP {deny_res.status_code}")

    if safety_gate is not None:
        with contextlib.suppress(ApprovalTimeoutError):
            await safety_gate.gate_and_execute(
                ExecutionRequest("delete_file", 0, {"path": "soak_expire_noop.txt"}),
                lambda: "never",
                ttl_seconds=0.005,
            )

    return loop_lag_ms, child_tasks


def _collect_sample(
    *,
    pid: int,
    elapsed_s: float,
    db_path: Path,
    loop_lag_ms: float,
    child_asyncio_tasks: int | None = None,
) -> TelemetrySample:
    rss_mb, vms_mb, open_handles = _process_tree_stats(pid)
    wal_path = Path(f"{db_path}-wal")
    try:
        db_mb = round(db_path.stat().st_size / (1024.0 * 1024.0), 4)
    except OSError:
        db_mb = 0.0
    try:
        wal_mb = round(wal_path.stat().st_size / (1024.0 * 1024.0), 4)
    except OSError:
        wal_mb = 0.0
    task_count = (
        int(child_asyncio_tasks)
        if child_asyncio_tasks is not None
        else len(asyncio.all_tasks())
    )
    return TelemetrySample(
        timestamp=datetime.now(UTC).isoformat(),
        elapsed_s=round(elapsed_s, 3),
        rss_mb=rss_mb,
        vms_mb=vms_mb,
        db_mb=db_mb,
        wal_mb=wal_mb,
        open_handles=open_handles,
        asyncio_tasks=task_count,
        loop_lag_ms=round(loop_lag_ms, 3),
    )


async def run_accelerated_soak(
    *,
    cycles: int = 10,
    telemetry_path: Path,
    work_dir: Path | None = None,
    wal_churn_writes: int = 25,
    warmup_cycles: int = 2,
) -> SoakAnalysis:
    """Run an accelerated deterministic soak against an isolated live loopback server."""
    tmp_ctx: tempfile.TemporaryDirectory[str] | None = None
    if work_dir is None:
        tmp_ctx = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        root_dir = Path(tmp_ctx.name)
    else:
        root_dir = Path(work_dir)
        root_dir.mkdir(parents=True, exist_ok=True)

    cfg_dir = root_dir / "config"
    data_dir = root_dir / "data"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    data_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("# SOUL\nSushi Soak", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("# USER\nSoak Runner", encoding="utf-8")

    cfg = SushiConfig(
        app_secret="soak-runner-secret-123",
        data_dir=data_dir,
        config_dir=cfg_dir,
        speak_text_replies=False,
    )
    memory = MemoryStore(data_dir=data_dir, config_dir=cfg_dir, root_dir=root_dir)
    http_mock = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _r: httpx.Response(500))
    )
    router = LLMRouter(cfg, client=http_mock)
    app = create_app(cfg, memory=memory, router=router, stt_client=http_mock)

    port = _pick_free_port()
    uv_cfg = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=port,
        log_level="warning",
        access_log=False,
    )
    server = uvicorn.Server(uv_cfg)
    server_task = asyncio.create_task(server.serve())
    writer = RotatingJsonlWriter(telemetry_path)
    records: list[dict[str, Any]] = []

    try:
        base_url = f"http://127.0.0.1:{port}"
        ws_url = f"ws://127.0.0.1:{port}/ws"
        async with httpx.AsyncClient(
            base_url=base_url,
            timeout=5.0,
            trust_env=False,
        ) as client:
            deadline = time.monotonic() + 10.0
            while not server.started:
                if time.monotonic() >= deadline:
                    raise TimeoutError("Timed out waiting for soak uvicorn server.")
                await asyncio.sleep(0.02)

            login_res = await client.post(
                "/api/auth/login", json={"secret": cfg.app_secret}
            )
            if login_res.status_code != 200:
                raise RuntimeError(f"Soak login failed: HTTP {login_res.status_code}")

            for _ in range(warmup_cycles):
                await _run_soak_tick(
                    http_client=client,
                    ws_url=ws_url,
                    app_secret=cfg.app_secret,
                    memory=memory,
                    safety_gate=app.state.safety_gate,
                    cycle=-1,
                    wal_churn_writes=wal_churn_writes,
                )
            await asyncio.sleep(0.02)
            gc.collect()

            pid = os.getpid()
            db_path = data_dir / "sushi.db"
            started = time.monotonic()
            for cycle in range(cycles):
                lag_ms, child_tasks = await _run_soak_tick(
                    http_client=client,
                    ws_url=ws_url,
                    app_secret=cfg.app_secret,
                    memory=memory,
                    safety_gate=app.state.safety_gate,
                    cycle=cycle,
                    wal_churn_writes=wal_churn_writes,
                )
                gc.collect()
                sample = _collect_sample(
                    pid=pid,
                    elapsed_s=time.monotonic() - started,
                    db_path=db_path,
                    loop_lag_ms=lag_ms,
                    child_asyncio_tasks=child_tasks,
                )
                rec = asdict(sample)
                rec["mode"] = "accelerated"
                writer.write_record(rec)
                records.append(rec)

        ok_db, db_msgs = memory.integrity_check()
        analysis = analyze_telemetry_records(records, warmup_s=0.0, accelerated=True)
        if not ok_db:
            return SoakAnalysis(
                ok=False,
                sample_count=analysis.sample_count,
                duration_s=analysis.duration_s,
                steady_rss_mb=analysis.steady_rss_mb,
                peak_rss_mb=analysis.peak_rss_mb,
                rss_slope_mb_per_hr=analysis.rss_slope_mb_per_hr,
                rss_delta_mb=analysis.rss_delta_mb,
                max_wal_mb=analysis.max_wal_mb,
                handles_delta=analysis.handles_delta,
                tasks_delta=analysis.tasks_delta,
                max_loop_lag_ms=analysis.max_loop_lag_ms,
                failures=(*analysis.failures, f"DB integrity_check failed: {db_msgs}"),
            )
        return analysis
    finally:
        writer.close()
        server.should_exit = True
        with contextlib.suppress(Exception):
            await asyncio.wait_for(server_task, timeout=5.0)
        await http_mock.aclose()
        memory.close()
        gc.collect()
        if tmp_ctx is not None:
            tmp_ctx.cleanup()


async def run_live_soak(
    *,
    duration_hours: float,
    interval_s: float,
    warmup_minutes: float,
    telemetry_path: Path,
    max_telemetry_bytes: int = DEFAULT_MAX_TELEMETRY_BYTES,
    max_telemetry_backups: int = DEFAULT_MAX_TELEMETRY_BACKUPS,
) -> SoakAnalysis:
    """Run an out-of-process Windows Session 1 soak test under `WatchdogSupervisor`."""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        root_dir = Path(tmp)
        cfg_dir = root_dir / "config"
        data_dir = root_dir / "data"
        cfg_dir.mkdir(parents=True, exist_ok=True)
        data_dir.mkdir(parents=True, exist_ok=True)
        (cfg_dir / "SOUL.md").write_text("# SOUL\nSushi Live Soak", encoding="utf-8")
        (cfg_dir / "USER.md.template").write_text("# USER\nOwner", encoding="utf-8")

        port = _pick_free_port()
        app_secret = "live-soak-secret-123"
        runner_code = (
            "import uvicorn\n"
            "from sushi.core.config import SushiConfig\n"
            "from sushi.server.app import create_app\n"
            f"cfg = SushiConfig(data_dir={repr(str(data_dir))}, "
            f"config_dir={repr(str(cfg_dir))}, app_secret={repr(app_secret)}, "
            "speak_text_replies=False)\n"
            "app = create_app(cfg)\n"
            f"uvicorn.run(app, host='127.0.0.1', port={port}, log_level='warning')\n"
        )
        child_env = dict(os.environ)
        child_env["NO_PROXY"] = "127.0.0.1,localhost"
        child_env["no_proxy"] = "127.0.0.1,localhost"

        proc_box: list[subprocess.Popen[bytes]] = []

        def _spawn_live_child() -> subprocess.Popen[bytes]:
            p = subprocess.Popen(
                [sys.executable, "-c", runner_code],
                cwd=REPO_ROOT,
                env=child_env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            proc_box[:] = [p]
            return p

        cfg = SushiConfig(
            data_dir=data_dir,
            config_dir=cfg_dir,
            app_secret=app_secret,
            target_ram_mb=int(STEADY_RSS_MAX_MB),
            max_ram_mb=int(HARD_RSS_PEAK_MB),
        )
        supervisor = WatchdogSupervisor(
            cfg,
            spawn_fn=_spawn_live_child,
            rss_fn=lambda pid: float(process_tree_rss_mb(pid) or 0.0),
            kill_fn=kill_proc_tree,
            poll_interval_s=max(1.0, min(5.0, interval_s)),
        )
        watchdog_task = asyncio.create_task(supervisor.run())
        writer = RotatingJsonlWriter(
            telemetry_path,
            max_bytes=max_telemetry_bytes,
            backup_count=max_telemetry_backups,
        )
        records: list[dict[str, Any]] = []
        try:
            base_url = f"http://127.0.0.1:{port}"
            ws_url = f"ws://127.0.0.1:{port}/ws"
            async with httpx.AsyncClient(
                base_url=base_url,
                timeout=5.0,
                trust_env=False,
            ) as client:
                ready_deadline = time.monotonic() + 20.0
                while True:
                    try:
                        res = await client.get("/api/health")
                        if res.status_code == 200:
                            break
                    except httpx.HTTPError:
                        pass
                    if watchdog_task.done() or supervisor.state == WatchdogState.CIRCUIT_OPEN:
                        raise RuntimeError("Soak child failed under WatchdogSupervisor.")
                    if time.monotonic() >= ready_deadline:
                        raise TimeoutError("Timed out waiting for soak child server.")
                    await asyncio.sleep(0.2)

                login_res = await client.post(
                    "/api/auth/login", json={"secret": app_secret}
                )
                if login_res.status_code != 200:
                    raise RuntimeError(f"Live soak login failed: HTTP {login_res.status_code}")

                end_at = time.monotonic() + max(0.05, duration_hours * 3600.0)
                started = time.monotonic()
                cycle = 0
                is_short_smoke = duration_hours < 1.0
                sample_mode = "live_smoke" if is_short_smoke else "live"
                while True:
                    if watchdog_task.done() or supervisor.state == WatchdogState.CIRCUIT_OPEN:
                        raise RuntimeError("WatchdogSupervisor halted during live soak.")
                    lag_ms, child_tasks = await _run_soak_tick(
                        http_client=client,
                        ws_url=ws_url,
                        app_secret=app_secret,
                        memory=None,
                        safety_gate=None,
                        cycle=cycle,
                        wal_churn_writes=0,
                    )
                    active_pid = (
                        int(proc_box[0].pid)
                        if proc_box and proc_box[0].poll() is None
                        else os.getpid()
                    )
                    sample = _collect_sample(
                        pid=active_pid,
                        elapsed_s=time.monotonic() - started,
                        db_path=data_dir / "sushi.db",
                        loop_lag_ms=lag_ms,
                        child_asyncio_tasks=child_tasks,
                    )
                    rec = asdict(sample)
                    rec["mode"] = sample_mode
                    writer.write_record(rec)
                    records.append(rec)
                    cycle += 1

                    remaining = end_at - time.monotonic()
                    if remaining <= 0:
                        break
                    await asyncio.sleep(min(interval_s, remaining))

            return analyze_telemetry_records(
                records,
                warmup_s=warmup_minutes * 60.0,
                accelerated=is_short_smoke,
            )
        finally:
            writer.close()
            watchdog_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await watchdog_task
            for proc in proc_box:
                if proc.poll() is None:
                    kill_proc_tree(int(proc.pid))
                    with contextlib.suppress(subprocess.TimeoutExpired, OSError):
                        proc.wait(timeout=3.0)


async def run_chaos_drill(*, work_dir: Path | None = None) -> dict[str, Any]:
    """Drive a >=500 MB spike under WatchdogSupervisor and verify kill, alert, recovery & DB."""
    tmp_ctx: tempfile.TemporaryDirectory[str] | None = None
    if work_dir is None:
        tmp_ctx = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        root_dir = Path(tmp_ctx.name)
    else:
        root_dir = Path(work_dir)
        root_dir.mkdir(parents=True, exist_ok=True)

    cfg_dir = root_dir / "config"
    data_dir = root_dir / "data"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    data_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("# SOUL\nChaos Drill", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("# USER\nOwner", encoding="utf-8")

    cfg = SushiConfig(
        data_dir=data_dir,
        config_dir=cfg_dir,
        ntfy_topic="sushi-chaos-drill",
        target_ram_mb=384,
        max_ram_mb=500,
    )
    mem = MemoryStore(data_dir=data_dir, config_dir=cfg_dir, root_dir=root_dir)
    spawned: list[subprocess.Popen[bytes]] = []
    alerts: list[tuple[str, str]] = []
    restarted_polls: list[int] = []

    def _spawn_sleeper() -> subprocess.Popen[bytes]:
        proc = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(60)"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        spawned.append(proc)
        return proc

    def _rss_probe(pid: int) -> float:
        if spawned and pid == int(spawned[0].pid):
            return 540.0
        if len(spawned) >= 2 and pid == int(spawned[1].pid):
            restarted_polls.append(pid)
        return float(process_tree_rss_mb(pid) or 90.0)

    async def _capture_alert(title: str, message: str) -> None:
        alerts.append((title, message))

    try:
        mem.add_message("chaos", "user", "pre-chaos persistence check")
        supervisor = WatchdogSupervisor(
            cfg,
            spawn_fn=_spawn_sleeper,
            rss_fn=_rss_probe,
            kill_fn=kill_proc_tree,
            alert_fn=_capture_alert,
            poll_interval_s=0.01,
            backoff_schedule=(0.05, 0.1, 0.2),
        )
        final_state = await supervisor.run(max_cycles=5)

        first_dead = len(spawned) >= 2 and spawned[0].poll() is not None
        recovered = (
            first_dead
            and len(restarted_polls) >= 1
            and final_state == WatchdogState.HEALTHY
        )
        integrity_ok, _ = mem.integrity_check()
        ok = (
            supervisor.hard_kill_count == 1
            and len(alerts) >= 1
            and recovered
            and integrity_ok
        )
        return {
            "ok": ok,
            "hard_kills": supervisor.hard_kill_count,
            "alerts_sent": len(alerts),
            "recovered": recovered,
            "integrity_ok": integrity_ok,
            "final_state": final_state.value,
        }
    finally:
        for proc in spawned:
            if proc.poll() is None:
                kill_proc_tree(int(proc.pid))
                with contextlib.suppress(subprocess.TimeoutExpired, OSError):
                    proc.wait(timeout=2.0)
        mem.close()
        if tmp_ctx is not None:
            tmp_ctx.cleanup()


def _load_jsonl_records(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        raise FileNotFoundError(f"Telemetry file not found: {path}")
    records: list[dict[str, Any]] = []
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        cleaned = raw_line.strip()
        if not cleaned:
            continue
        parsed = json.loads(cleaned)
        if isinstance(parsed, dict):
            records.append(parsed)
    return records


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="soak-runner",
        description="Project Sushi 72-hour RAM/stability soak runner and analyzer.",
    )
    parser.add_argument(
        "--duration-hours",
        type=float,
        default=DEFAULT_SOAK_DURATION_HOURS,
        help="Total soak duration in hours (default: 72.0).",
    )
    parser.add_argument(
        "--interval-s",
        type=float,
        default=DEFAULT_SOAK_INTERVAL_S,
        help="Telemetry sampling interval in seconds (default: 60.0).",
    )
    parser.add_argument(
        "--warmup-minutes",
        type=float,
        default=DEFAULT_WARMUP_MINUTES,
        help="Warmup window excluded from slope calculation (default: 15.0).",
    )
    parser.add_argument(
        "--telemetry-path",
        type=Path,
        default=Path("data/soak_telemetry.jsonl"),
        help="Rotating JSONL telemetry output path.",
    )
    parser.add_argument(
        "--max-telemetry-bytes",
        type=int,
        default=DEFAULT_MAX_TELEMETRY_BYTES,
        help="Maximum telemetry file size before rotation.",
    )
    parser.add_argument(
        "--max-telemetry-backups",
        type=int,
        default=DEFAULT_MAX_TELEMETRY_BACKUPS,
        help="Maximum rotated JSONL backup files to retain.",
    )
    parser.add_argument(
        "--chaos-drill",
        action="store_true",
        help="Run >=500 MB watchdog tree-kill & integrity recovery drill.",
    )
    parser.add_argument(
        "--analyze",
        type=Path,
        default=None,
        help="Analyze an existing telemetry JSONL file against ADR-008 thresholds.",
    )
    parser.add_argument(
        "--accelerated-cycles",
        type=int,
        default=0,
        help="Run deterministic accelerated soak for N cycles instead of live duration.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint for 72h soak, accelerated soak, chaos drill, and analysis."""
    args = _build_parser().parse_args(list(argv) if argv is not None else None)

    if args.analyze is not None:
        records = _load_jsonl_records(args.analyze)
        analysis = analyze_telemetry_records(
            records,
            warmup_s=args.warmup_minutes * 60.0,
        )
        print(json.dumps(asdict(analysis), indent=2))
        return 0 if analysis.ok else 1

    if args.chaos_drill:
        result = asyncio.run(run_chaos_drill())
        print(json.dumps(result, indent=2))
        return 0 if result["ok"] else 1

    if args.accelerated_cycles > 0:
        analysis = asyncio.run(
            run_accelerated_soak(
                cycles=args.accelerated_cycles,
                telemetry_path=args.telemetry_path,
            )
        )
        print(json.dumps(asdict(analysis), indent=2))
        return 0 if analysis.ok else 1

    analysis = asyncio.run(
        run_live_soak(
            duration_hours=args.duration_hours,
            interval_s=args.interval_s,
            warmup_minutes=args.warmup_minutes,
            telemetry_path=args.telemetry_path,
            max_telemetry_bytes=args.max_telemetry_bytes,
            max_telemetry_backups=args.max_telemetry_backups,
        )
    )
    print(json.dumps(asdict(analysis), indent=2))
    return 0 if analysis.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
