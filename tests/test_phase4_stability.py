"""Red-First tests for Phase 4 Slice 2: SQLite WAL bounds, orphan sweep & leak hygiene."""

from __future__ import annotations

import asyncio
import gc
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

from sushi.core.config import SushiConfig
from sushi.core.memory import MemoryStore
from sushi.core.router import LLMRouter
from sushi.server.app import create_app


def _make_store(
    tmp_path: Path,
    *,
    wal_threshold_bytes: int = 4 * 1024 * 1024,
    wal_write_interval: int = 250,
    now_box: list[datetime] | None = None,
) -> MemoryStore:
    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("# SOUL\nSushi", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("# USER\nOwner", encoding="utf-8")
    clock = (lambda: now_box[0]) if now_box is not None else (lambda: datetime.now(UTC))
    return MemoryStore(
        data_dir=data_dir,
        config_dir=cfg_dir,
        root_dir=tmp_path,
        now_fn=clock,
        wal_checkpoint_threshold_bytes=wal_threshold_bytes,
        wal_checkpoint_write_interval=wal_write_interval,
    )


def test_memory_bounded_wal_checkpoint_truncate_and_integrity_check(tmp_path: Path) -> None:
    """MemoryStore bounds -wal growth via PRAGMA wal_checkpoint(TRUNCATE) and checks integrity."""
    # Set low threshold (32 KiB) to prove automatic TRUNCATE fires deterministically
    store = _make_store(tmp_path, wal_threshold_bytes=32 * 1024, wal_write_interval=1000)
    try:
        ok, msgs = store.integrity_check()
        assert ok is True
        assert msgs == ["ok"]

        max_wal_seen = 0
        payload = "x" * 2048
        for idx in range(60):
            store.add_message("soak", "user", f"turn-{idx} {payload}")
            max_wal_seen = max(max_wal_seen, store.wal_size_bytes())

        # Periodic automatic TRUNCATE must keep -wal well under 8 MB (and bounded near threshold)
        assert store.wal_size_bytes() <= 8 * 1024 * 1024
        assert max_wal_seen < 512 * 1024

        # Explicit forced checkpoint truncates -wal down to 0 bytes
        ran, post_bytes = store.maybe_checkpoint_wal(force=True)
        assert ran is True
        assert post_bytes == 0
        assert store.wal_size_bytes() == 0

        ok_after, msgs_after = store.integrity_check()
        assert ok_after is True
        assert msgs_after == ["ok"]
    finally:
        store.close()


def test_startup_orphan_approval_sweep_preserves_tier3_replay(tmp_path: Path) -> None:
    """create_app() expires stale non-tier3 pending rows while keeping tier3_markdown_write."""
    now_box = [datetime(2026, 12, 2, 12, 0, tzinfo=UTC)]
    store = _make_store(tmp_path, now_box=now_box)
    try:
        # 1. Non-tier3 actions whose SafetyGate Event waiter died with prior process
        orphan_del = store.create_pending_approval(
            session_id="s1",
            tier="red",
            action="delete_file",
            summary="Delete draft.txt",
            details={"path": "draft.txt"},
            ttl_seconds=120,
        )
        orphan_shell = store.create_pending_approval(
            session_id="s1",
            tier="red",
            action="run_shell",
            summary="Run dir",
            details={"cmd": "dir"},
            ttl_seconds=120,
        )
        # 2. Tier-3 markdown write MUST survive startup for reconnect replay
        tier3_active = store.propose_tier3_write(
            session_id="s1",
            target_file="USER.md",
            new_content="# USER\nUpdated",
            summary="Update USER.md",
            ttl_seconds=600,
        )
        # 3. Expired tier3_markdown_write row should also be finalized on sweep
        tier3_expired = store.propose_tier3_write(
            session_id="s1",
            target_file="SOUL.md",
            new_content="# SOUL\nOld",
            summary="Old expired SOUL edit",
            ttl_seconds=10,
        )
        now_box[0] += timedelta(seconds=15)

        cfg = SushiConfig(
            app_secret="stability-secret-123",
            data_dir=tmp_path / "data",
            config_dir=tmp_path / "config",
        )
        client_http = httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _r: httpx.Response(500))
        )
        router = LLMRouter(cfg, client=client_http)
        app = create_app(cfg, memory=store, router=router, stt_client=client_http)

        pending = store.list_pending_approvals()
        assert [rec.request_id for rec in pending] == [tier3_active.request_id]

        for expired_id in (
            orphan_del.request_id,
            orphan_shell.request_id,
            tier3_expired.request_id,
        ):
            row = store._conn.execute(
                "SELECT status, resolved_at FROM pending_approvals WHERE request_id = ?",
                (expired_id,),
            ).fetchone()
            assert row is not None
            assert row["status"] == "expired"
            assert row["resolved_at"] is not None

        with TestClient(app) as tc:
            assert tc.post("/api/auth/login", json={"secret": cfg.app_secret}).status_code == 200
            with tc.websocket_connect("/ws", headers={"Origin": "http://testserver"}) as ws:
                replayed = ws.receive_json()
                assert replayed["type"] == "approval_request"
                assert replayed["request_id"] == tier3_active.request_id
    finally:
        store.close()


def test_lifespan_shutdown_leaves_zero_leaked_tasks_locks_or_waiters(tmp_path: Path) -> None:
    """Clean server shutdown cancels ws_tasks, clears socket_locks, and drains SafetyGate."""
    store = _make_store(tmp_path)
    cfg = SushiConfig(
        app_secret="shutdown-secret-123",
        data_dir=tmp_path / "data",
        config_dir=tmp_path / "config",
    )

    async def slow_llm(_req: httpx.Request) -> httpx.Response:
        await asyncio.sleep(0.05)
        return httpx.Response(
            200,
            json={"candidates": [{"content": {"parts": [{"text": "ok"}]}}]},
        )

    http = httpx.AsyncClient(transport=httpx.MockTransport(slow_llm))
    router = LLMRouter(cfg, client=http)
    app = create_app(cfg, memory=store, router=router, stt_client=http)

    try:
        with TestClient(app) as tc:
            assert tc.post("/api/auth/login", json={"secret": cfg.app_secret}).status_code == 200
            for idx in range(5):
                with tc.websocket_connect("/ws", headers={"Origin": "http://testserver"}) as ws:
                    ws.send_json({"type": "ping"})
                    assert ws.receive_json() == {"type": "pong"}
                    ws.send_json(
                        {"type": "user_message", "session_id": f"s{idx}", "text": "time now"}
                    )
                    for _ in range(10):
                        ev = ws.receive_json()
                        if ev.get("type") == "turn_stage" and ev.get("stage") == "DONE":
                            break

            assert len(app.state.active_sockets) == 0
            assert len(app.state.socket_locks) == 0
            assert len(app.state.ws_tasks) == 0

        gc.collect()
        assert len(app.state.active_sockets) == 0
        assert len(app.state.socket_locks) == 0
        assert len(app.state.ws_tasks) == 0
        assert app.state.safety_gate.pending_event_count == 0
    finally:
        store.close()


async def test_watchdog_hard_kill_ntfy_backoff_soft_reap_isolation_and_circuit_open(
    tmp_path: Path,
) -> None:
    """Watchdog survives failing soft_reap, kills >=500MB x2 with ntfy P5, and opens at 5."""
    from sushi.body.watchdog import WatchdogState, WatchdogSupervisor

    cfg = SushiConfig(
        data_dir=tmp_path / "data",
        config_dir=tmp_path / "config",
        ntfy_topic="sushi-watchdog-test",
        target_ram_mb=384,
        max_ram_mb=500,
    )

    # 1. Failing soft_reap_fn must be logged and isolated without crashing poll_once
    def _broken_soft_reap() -> None:
        raise RuntimeError("transient soft reap error")

    sup_soft = WatchdogSupervisor(
        cfg,
        rss_fn=lambda _pid: 400.0,
        soft_reap_fn=_broken_soft_reap,
    )
    snap = await sup_soft.poll_once(123)
    assert snap.state == WatchdogState.SOFT_REAP
    assert sup_soft.soft_reap_count == 1

    # 2. 500 MB x2 hard kill -> ntfy P5 -> bounded backoff recovery -> CIRCUIT_OPEN at 5 restarts
    pids = iter([101, 102, 103, 104, 105, 106])
    killed: list[int] = []
    alerts: list[tuple[str, str]] = []
    sleeps: list[float] = []
    now_box = [10_000.0]

    class _FakeProc:
        def __init__(self, pid: int) -> None:
            self.pid = pid

        def poll(self) -> int | None:
            return None

        def wait(self, timeout: float | None = None) -> int:
            return 0

    async def _fake_alert(title: str, msg: str) -> None:
        alerts.append((title, msg))

    async def _fake_sleep(secs: float) -> None:
        sleeps.append(secs)
        now_box[0] += secs

    def _kill_pid(pid: int) -> bool:
        killed.append(pid)
        return True

    sup = WatchdogSupervisor(
        cfg,
        spawn_fn=lambda: _FakeProc(next(pids)),
        rss_fn=lambda _pid: 525.0,
        kill_fn=_kill_pid,
        alert_fn=_fake_alert,
        clock=lambda: now_box[0],
        sleep_fn=_fake_sleep,
        poll_interval_s=5.0,
    )
    final_state = await sup.run(max_cycles=20)
    assert final_state == WatchdogState.CIRCUIT_OPEN
    assert sup.hard_kill_count == 6
    assert killed == [101, 102, 103, 104, 105, 106]
    assert len(alerts) == 7  # 6 hard-kill alerts + 1 circuit-open alert
    assert [s for s in sleeps if s != 5.0] == [2.0, 4.0, 8.0, 8.0, 8.0]


def test_memory_tier1_lru_bounds_distinct_sessions_and_checkpoint_respects_busy(
    tmp_path: Path,
) -> None:
    """_tier1 LRU caps sessions over 72h and busy WAL checkpoint keeps counter."""
    from sushi.core.memory import MAX_TIER1_SESSIONS

    store = _make_store(tmp_path, wal_write_interval=1000)
    try:
        total_sessions = MAX_TIER1_SESSIONS + 25
        for idx in range(total_sessions):
            store.add_message(f"sess-{idx}", "user", f"msg-{idx}")
        assert len(store._tier1) <= MAX_TIER1_SESSIONS
        # Cold session still rehydrates accurately from SQLite
        cold = store.get_tier1_window("sess-0")
        assert len(cold) == 1
        assert cold[0].content == "msg-0"
        assert len(store._tier1) <= MAX_TIER1_SESSIONS

        # Busy PRAGMA wal_checkpoint(TRUNCATE) must NOT clear _writes_since_checkpoint
        class _BusyConnProxy:
            def __init__(self, real_conn: object) -> None:
                self._real = real_conn

            def execute(self, sql: str, *args: object, **kwargs: object) -> object:
                if "wal_checkpoint" in sql.lower():
                    return _BusyCursor()
                return self._real.execute(sql, *args, **kwargs)  # type: ignore[attr-defined]

            def __getattr__(self, name: str) -> object:
                return getattr(self._real, name)

        class _BusyCursor:
            def fetchone(self) -> tuple[int, int, int]:
                return (1, 12, 4)

        real_conn = store._conn
        store._writes_since_checkpoint = 42
        store._conn = _BusyConnProxy(real_conn)  # type: ignore[assignment]
        try:
            store._checkpoint_wal_unlocked()
            assert store._writes_since_checkpoint > 0
        finally:
            store._conn = real_conn
    finally:
        store.close()


def test_lifespan_shutdown_isolates_cleanup_errors_and_cancels_timers(
    tmp_path: Path,
) -> None:
    """A failing wake_worker.stop() during shutdown must not skip SafetyGate/Memory cleanup."""
    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir(exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("You are Sushi.", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("Name: Tester", encoding="utf-8")
    cfg = SushiConfig(app_secret="shutdown-isolate-secret", data_dir=data_dir, config_dir=cfg_dir)

    class _BrokenWakeWorker:
        def start(self) -> None:
            return None

        async def stop(self) -> None:
            raise RuntimeError("audio teardown crashed")

    mem = MemoryStore(data_dir=data_dir, config_dir=cfg_dir)
    app = create_app(cfg, memory=mem, wake_worker=_BrokenWakeWorker())

    try:
        try:
            with TestClient(app) as tc:
                login_res = tc.post("/api/auth/login", json={"secret": cfg.app_secret})
                assert login_res.status_code == 200
                with tc.websocket_connect("/ws", headers={"Origin": "http://testserver"}) as ws:
                    ws.send_json(
                        {"type": "user_message", "session_id": "tm", "text": "set timer for 30s"}
                    )
                    for _ in range(10):
                        ev = ws.receive_json()
                        if ev.get("type") == "turn_stage" and ev.get("stage") == "DONE":
                            break
                    assert app.state.fast_path.timers.active_count == 1
        except RuntimeError:
            pass
        assert app.state.fast_path.timers.active_count == 0
        assert app.state.safety_gate.pending_event_count == 0
        assert len(mem._approval_listeners) == 0
    finally:
        mem.close()
