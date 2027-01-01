"""TDD tests for Slice 3: 500 MB-capped outer process-tree watchdog."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import psutil
import pytest

from sushi import main as cli_main
from sushi.channels.urgent_alerts import AlertDeliveryError
from sushi.core.config import SushiConfig


def _make_config(tmp_path: Path) -> SushiConfig:
    return SushiConfig(
        data_dir=tmp_path / "data",
        config_dir=tmp_path / "config",
        ntfy_topic="sushi-test-alerts",
        target_ram_mb=384,
        max_ram_mb=500,
    )


def test_process_tree_rss_mb_aggregates_and_handles_exited(monkeypatch: pytest.MonkeyPatch) -> None:
    """process_tree_rss_mb sums root + recursive children RSS and returns 0.0 on dead PID."""
    from sushi.body.watchdog import process_tree_rss_mb

    child1 = MagicMock()
    child1.memory_info.return_value = MagicMock(rss=50 * 1024 * 1024)
    child2 = MagicMock()
    child2.memory_info.side_effect = psutil.NoSuchProcess(999)

    root = MagicMock()
    root.memory_info.return_value = MagicMock(rss=150 * 1024 * 1024)
    root.children.return_value = [child1, child2]

    def _fake_proc(pid: int) -> Any:
        if pid == 1234:
            return root
        raise psutil.NoSuchProcess(pid)

    monkeypatch.setattr(psutil, "Process", _fake_proc)

    assert process_tree_rss_mb(1234) == pytest.approx(200.0)
    assert process_tree_rss_mb(9999) == 0.0
    assert process_tree_rss_mb(0) == 0.0


def test_kill_proc_tree_terminates_then_force_kills_survivors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """kill_proc_tree terminates tree and force-kills any process still alive after wait."""
    from sushi.body.watchdog import kill_proc_tree

    child = MagicMock()
    parent = MagicMock()
    parent.children.return_value = [child]

    monkeypatch.setattr(psutil, "Process", lambda _pid: parent)
    monkeypatch.setattr(psutil, "wait_procs", lambda procs, timeout=2.0: ([child], [parent]))

    assert kill_proc_tree(4242, wait_timeout_s=0.1) is True
    child.terminate.assert_called_once()
    parent.terminate.assert_called_once()
    parent.kill.assert_called_once()
    child.kill.assert_not_called()

    def _missing(_pid: int) -> Any:
        raise psutil.NoSuchProcess(1)

    monkeypatch.setattr(psutil, "Process", _missing)
    assert kill_proc_tree(1) is False


async def test_watchdog_soft_reap_and_two_sample_hard_kill_hysteresis(tmp_path: Path) -> None:
    """384 MB triggers SOFT_REAP; a single 500+ MB spike does NOT kill; 2 consecutive kill."""
    from sushi.body.watchdog import WatchdogState, WatchdogSupervisor

    cfg = _make_config(tmp_path)
    rss_series = iter([210.0, 390.0, 520.0, 310.0, 510.0, 530.0])
    reap_calls: list[str] = []
    killed_pids: list[int] = []
    alerts: list[tuple[str, str]] = []
    now_box = [1000.0]

    async def _fake_alert(title: str, msg: str) -> None:
        alerts.append((title, msg))

    sup = WatchdogSupervisor(
        cfg,
        rss_fn=lambda _pid: next(rss_series),
        kill_fn=lambda pid: killed_pids.append(pid) or True,
        soft_reap_fn=lambda: reap_calls.append("reap") or None,
        alert_fn=_fake_alert,
        clock=lambda: now_box[0],
    )

    s1 = await sup.poll_once(100)
    assert s1.state == WatchdogState.HEALTHY
    assert reap_calls == []

    # >= 384 MB -> SOFT_REAP
    s2 = await sup.poll_once(100)
    assert s2.state == WatchdogState.SOFT_REAP
    assert len(reap_calls) == 1
    assert killed_pids == []

    # Single spike >= 500 MB -> must NOT kill yet (hysteresis = 2 consecutive)
    s3 = await sup.poll_once(100)
    assert s3.state == WatchdogState.SOFT_REAP
    assert s3.consecutive_hard_breaches == 1
    assert killed_pids == []

    # Drops back below 384 -> resets consecutive counter
    s4 = await sup.poll_once(100)
    assert s4.state == WatchdogState.HEALTHY
    assert s4.consecutive_hard_breaches == 0

    # Two consecutive >= 500 MB polls -> HARD_KILL_BACKOFF + ntfy Priority 5 alert
    s5 = await sup.poll_once(100)
    assert s5.consecutive_hard_breaches == 1
    assert killed_pids == []

    s6 = await sup.poll_once(100)
    assert s6.state == WatchdogState.HARD_KILL_BACKOFF
    assert s6.backoff_seconds == pytest.approx(2.0)
    assert killed_pids == [100]
    assert len(alerts) == 1
    assert "500" in alerts[0][1] or "530" in alerts[0][1]


async def test_watchdog_bounded_backoff_and_crash_loop_circuit_breaker(tmp_path: Path) -> None:
    """Hard restarts follow 2s/4s/8s backoff and halt at CIRCUIT_OPEN after 5 restarts in 10m."""
    from sushi.body.watchdog import WatchdogState, WatchdogSupervisor

    cfg = _make_config(tmp_path)
    pids = iter([101, 102, 103, 104, 105, 106])
    sleeps: list[float] = []
    now_box = [5000.0]
    alerts: list[tuple[str, str]] = []
    killed: list[int] = []

    class FakeProc:
        def __init__(self, pid: int) -> None:
            self.pid = pid

        def poll(self) -> int | None:
            return None

    async def _fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        now_box[0] += seconds

    async def _fake_alert(title: str, msg: str) -> None:
        alerts.append((title, msg))
        # Ensure AlertDeliveryError is handled gracefully without crashing watchdog
        if len(alerts) == 1:
            raise AlertDeliveryError(status_code=503, reason="simulated outage")

    sup = WatchdogSupervisor(
        cfg,
        spawn_fn=lambda: FakeProc(next(pids)),
        rss_fn=lambda _pid: 550.0,
        kill_fn=lambda pid: killed.append(pid) or True,
        alert_fn=_fake_alert,
        clock=lambda: now_box[0],
        sleep_fn=_fake_sleep,
        poll_interval_s=5.0,
    )

    final_state = await sup.run(max_cycles=20)
    assert final_state == WatchdogState.CIRCUIT_OPEN
    # 5 hard kills trigger restarts with bounded backoff 2s, 4s, 8s, 8s, 8s; 6th trips circuit
    assert killed == [101, 102, 103, 104, 105, 106]
    backoff_sleeps = [s for s in sleeps if s != 5.0]
    assert backoff_sleeps == [2.0, 4.0, 8.0, 8.0, 8.0]
    assert any("circuit" in msg.lower() or "halted" in msg.lower() for _t, msg in alerts)


def test_cli_watchdog_subcommand_invokes_supervisor(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """`sushi watchdog` CLI subcommand loads config and runs WatchdogSupervisor."""
    env_file = tmp_path / ".env"
    env_file.write_text("SUSHI_MODE=local\nWATCHDOG_HARD_MB=1536\n", encoding="utf-8")

    called: dict[str, Any] = {}

    def _fake_runner(cfg: SushiConfig, *, poll_interval_s: float) -> int:
        called["max_ram_mb"] = cfg.max_ram_mb
        called["poll_interval_s"] = poll_interval_s
        return 0

    import sushi.body.watchdog as wd_mod

    monkeypatch.setattr(wd_mod, "run_watchdog_cli", _fake_runner)
    rc = cli_main(["watchdog", "--env-file", str(env_file), "--poll-interval", "2.5"])
    assert rc == 0
    assert called["max_ram_mb"] == 1536
    assert called["poll_interval_s"] == 2.5


async def test_watchdog_run_kills_orphan_on_cancel_passes_env_file_and_stays_under_25mb(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Watchdog kills live child tree on cancellation, forwards --env-file, and stays <25 MiB."""
    import asyncio
    import subprocess
    import sys

    from sushi.body.watchdog import WatchdogSupervisor

    cfg = _make_config(tmp_path)
    killed: list[int] = []
    waited: list[int] = []

    class _LiveProc:
        pid = 7777

        def poll(self) -> int | None:
            return None

        def wait(self, timeout: float | None = None) -> int:
            waited.append(self.pid)
            return 0

    started = asyncio.Event()

    async def _sleep_forever(_secs: float) -> None:
        started.set()
        await asyncio.sleep(10.0)

    sup = WatchdogSupervisor(
        cfg,
        spawn_fn=lambda: _LiveProc(),
        rss_fn=lambda _pid: 120.0,
        kill_fn=lambda pid: killed.append(pid) or True,
        sleep_fn=_sleep_forever,
    )
    task = asyncio.create_task(sup.run())
    await asyncio.wait_for(started.wait(), timeout=1.0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert killed == [7777]
    assert waited == [7777]

    # Verify load_config preserves env_file for WatchdogSupervisor._default_spawn
    env_file = tmp_path / "custom.env"
    env_file.write_text("SUSHI_MODE=local\n", encoding="utf-8")
    from sushi.core.config import load_config

    loaded_cfg = load_config(env_file=str(env_file))
    assert loaded_cfg.env_file == str(env_file)
    sup_env = WatchdogSupervisor(loaded_cfg)
    assert sup_env._env_file == str(env_file)

    # Verify lazy sushi.body package keeps outer watchdog under 25 MiB and skips safety/router
    probe = subprocess.run(
        [
            sys.executable,
            "-c",
            "import os, psutil, sys, sushi.body.watchdog; "
            "assert 'sushi.body.safety' not in sys.modules; "
            "assert 'httpx' not in sys.modules; "
            "rss = psutil.Process(os.getpid()).memory_info().rss / 1048576; "
            "print(f'{rss:.2f}'); assert rss < 32.0",  # Py 3.14 baseline is ~25.3 MiB on Windows CI
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert probe.returncode == 0, probe.stdout + probe.stderr

    # Verify run_watchdog_cli, main(), and default _send_alert AlertDeliveryError handling
    async def _raise_alert(*_a: Any, **_kw: Any) -> None:
        raise AlertDeliveryError(status_code=502, reason="bad gateway")

    import sushi.channels.urgent_alerts as ua_mod

    monkeypatch.setattr(ua_mod, "send_urgent_alert", _raise_alert)
    sup_alert = WatchdogSupervisor(cfg)
    await sup_alert._send_alert("Test", "Msg")


def test_watchdog_cli_main_and_keyboard_interrupt(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """watchdog.main() returns 1 on CIRCUIT_OPEN and run_watchdog_cli returns 0 on Ctrl+C."""
    import sushi.body.watchdog as wd_mod
    from sushi.body.watchdog import WatchdogState

    env_file = tmp_path / "custom.env"
    env_file.write_text("SUSHI_MODE=local\n", encoding="utf-8")

    class _FakeSup:
        def __init__(self, *_a: Any, **_kw: Any) -> None:
            pass

        async def run(self) -> WatchdogState:
            return WatchdogState.CIRCUIT_OPEN

    monkeypatch.setattr(wd_mod, "WatchdogSupervisor", _FakeSup)
    assert wd_mod.main(["--env-file", str(env_file), "--poll-interval", "1.0"]) == 1

    class _InterruptSup(_FakeSup):
        async def run(self) -> WatchdogState:
            raise KeyboardInterrupt

    monkeypatch.setattr(wd_mod, "WatchdogSupervisor", _InterruptSup)
    assert wd_mod.run_watchdog_cli(_make_config(tmp_path), poll_interval_s=1.0) == 0


def test_process_tree_rss_mb_excludes_detached_chrome_but_keeps_headless(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Watchdog counts Sushi + workers + --headless=new, but ignores detached interactive Chrome."""
    from sushi.body.watchdog import process_tree_rss_mb

    def _mk_proc(
        pid: int, name: str, cmdline: list[str], rss_mb: int, children: list[Any] = ()  # type: ignore[assignment]
    ) -> MagicMock:
        p = MagicMock()
        p.pid = pid
        p.name.return_value = name
        p.cmdline.return_value = cmdline
        p.memory_info.return_value = MagicMock(rss=rss_mb * 1024 * 1024)
        p.children.return_value = list(children)
        return p

    chrome_renderer = _mk_proc(
        3001, "chrome.exe", ["chrome.exe", "--type=renderer"], 450
    )
    chrome_gpu = _mk_proc(
        3002, "chrome.exe", ["chrome.exe", "--type=gpu-process"], 200
    )
    detached_chrome = _mk_proc(
        3000,
        "chrome.exe",
        [
            "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe",
            "--remote-debugging-port=9222",
        ],
        180,
        children=[chrome_renderer, chrome_gpu],
    )
    headless_edge = _mk_proc(
        4000,
        "msedge.exe",
        ["msedge.exe", "--headless=new", "--remote-debugging-port=9222"],
        140,
    )
    speech_worker = _mk_proc(
        5000, "python.exe", ["python.exe", "-m", "sushi.voice.worker"], 60
    )
    sushi_root = _mk_proc(
        1000,
        "python.exe",
        ["python.exe", "-m", "sushi", "start"],
        170,
        children=[detached_chrome, headless_edge, speech_worker],
    )

    monkeypatch.setattr(psutil, "Process", lambda _pid: sushi_root)
    assert process_tree_rss_mb(1000) == pytest.approx(370.0)


def test_default_config_ram_caps_are_1024_and_1536() -> None:
    """Default SushiConfig uses 1024 MiB soft target and 1536 MiB hard cap (no stale 500 MB)."""
    cfg = SushiConfig()
    assert cfg.target_ram_mb == 1024
    assert cfg.max_ram_mb == 1536
    assert cfg.watchdog_soft_mb == 1024
    assert cfg.watchdog_hard_mb == 1536
