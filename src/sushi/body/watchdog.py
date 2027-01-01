"""Outer <25 MiB process-tree watchdog enforcing 1024 MiB soft reap and 1536 MiB hard ceiling."""

from __future__ import annotations

import argparse
import asyncio
import collections
import contextlib
import gc
import logging
import subprocess
import sys
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Any

import psutil

if TYPE_CHECKING:
    from sushi.body.proactive_monitor import ProactiveMonitor
    from sushi.core.config import SushiConfig

logger = logging.getLogger(__name__)

DEFAULT_POLL_INTERVAL_S = 5.0
DEFAULT_DISK_CHECK_INTERVAL_S = 60.0
DEFAULT_HARD_CONSECUTIVE_LIMIT = 2
DEFAULT_MAX_RESTARTS = 5
DEFAULT_RESTART_WINDOW_S = 600.0
DEFAULT_BACKOFF_SCHEDULE: tuple[float, ...] = (2.0, 4.0, 8.0)


class WatchdogState(StrEnum):
    """Operational states of the outer process-tree watchdog."""

    HEALTHY = "healthy"
    SOFT_REAP = "soft_reap"
    HARD_KILL_BACKOFF = "hard_kill_backoff"
    RESTARTING = "restarting"
    CIRCUIT_OPEN = "circuit_open"


class WatchdogCapExceededError(RuntimeError):
    """Structured exception representing a hard watchdog RAM cap breach."""

    error_code = "WATCHDOG_HARD_CAP_EXCEEDED"

    def __init__(self, tree_rss_mb: float, cap_mb: float) -> None:
        self.tree_rss_mb = tree_rss_mb
        self.cap_mb = cap_mb
        super().__init__(
            f"[{self.error_code}] Process tree RSS {tree_rss_mb:.2f} MiB "
            f"exceeded hard cap {cap_mb:.2f} MiB."
        )


@dataclass(frozen=True, slots=True)
class WatchdogSnapshot:
    """Single-poll telemetry and action result from `WatchdogSupervisor`."""

    state: WatchdogState
    tree_rss_mb: float
    consecutive_hard_breaches: int
    restarts_in_window: int
    backoff_seconds: float | None = None
    action_taken: str = ""


_DETACHED_BROWSER_NAMES: frozenset[str] = frozenset(
    {"chrome.exe", "chrome", "msedge.exe", "msedge", "brave.exe", "brave"}
)


def _is_detached_browser_proc(proc: psutil.Process) -> bool:
    """Return True for interactive non-headless browser roots detached from Sushi."""
    try:
        name = str(proc.name() or "").strip().casefold()
        if name not in _DETACHED_BROWSER_NAMES:
            return False
        cmdline = [str(arg).casefold() for arg in (proc.cmdline() or ())]
    except (psutil.NoSuchProcess, psutil.AccessDenied) as exc:
        logger.debug("watchdog.browser_probe_skipped err=%s", exc)
        return False
    return not any(arg.startswith("--headless") for arg in cmdline)


def process_tree_rss_mb(pid: int) -> float:
    """Return total RSS in MiB across `pid` and its own children (excluding detached Chrome)."""
    if pid <= 0:
        return 0.0
    try:
        root = psutil.Process(pid)
    except (psutil.NoSuchProcess, psutil.AccessDenied) as exc:
        logger.debug("watchdog.process_lookup_ended pid=%s err=%s", pid, exc)
        return 0.0

    queue: collections.deque[tuple[psutil.Process, bool]] = collections.deque([(root, True)])
    seen_pids: set[int] = set()
    total_bytes = 0
    while queue:
        proc, is_root = queue.popleft()
        raw_pid = getattr(proc, "pid", None)
        if isinstance(raw_pid, int) and not isinstance(raw_pid, bool):
            if raw_pid in seen_pids:
                continue
            seen_pids.add(raw_pid)
        if not is_root and _is_detached_browser_proc(proc):
            continue
        try:
            total_bytes += int(proc.memory_info().rss)
        except (psutil.NoSuchProcess, psutil.AccessDenied) as exc:
            logger.debug("watchdog.child_rss_skipped err=%s", exc)
            continue
        try:
            children = proc.children(recursive=False)
        except (psutil.NoSuchProcess, psutil.AccessDenied) as exc:
            logger.debug("watchdog.children_lookup_skipped err=%s", exc)
            continue
        for child in children:
            queue.append((child, False))
    return total_bytes / (1024.0 * 1024.0)


def kill_proc_tree(pid: int, *, wait_timeout_s: float = 2.0) -> bool:
    """Gracefully terminate `pid` and all descendants, then force-kill survivors."""
    if pid <= 0:
        return False
    try:
        parent = psutil.Process(pid)
        children = parent.children(recursive=True)
    except (psutil.NoSuchProcess, psutil.AccessDenied) as exc:
        logger.debug("watchdog.kill_lookup_skipped pid=%s err=%s", pid, exc)
        return False

    targets = [*children, parent]
    for proc in targets:
        try:
            proc.terminate()
        except (psutil.NoSuchProcess, psutil.AccessDenied) as exc:
            logger.debug("watchdog.terminate_skipped err=%s", exc)

    _, alive = psutil.wait_procs(targets, timeout=wait_timeout_s)
    for proc in alive:
        try:
            proc.kill()
        except (psutil.NoSuchProcess, psutil.AccessDenied) as exc:
            logger.debug("watchdog.kill_skipped err=%s", exc)
    return True


def _default_spawn(env_file: str | None = None) -> subprocess.Popen[bytes]:
    cmd = [sys.executable, "-m", "sushi", "start"]
    if env_file:
        cmd.extend(["--env-file", env_file])
    return subprocess.Popen(cmd)


class WatchdogSupervisor:
    """Outer <25 MiB process-tree supervisor enforcing soft/hard RAM budgets."""

    def __init__(
        self,
        config: SushiConfig,
        *,
        spawn_fn: Callable[[], Any] | None = None,
        rss_fn: Callable[[int], float] | None = None,
        kill_fn: Callable[[int], bool] | None = None,
        soft_reap_fn: Callable[[], Awaitable[None] | None] | None = None,
        child_pids_fn: Callable[[int], list[int]] | None = None,
        kill_speech_pid_fn: Callable[[int], bool] | None = None,
        alert_fn: Callable[[str, str], Awaitable[Any]] | None = None,
        clock: Callable[[], float] | None = None,
        sleep_fn: Callable[[float], Awaitable[None]] | None = None,
        poll_interval_s: float = DEFAULT_POLL_INTERVAL_S,
        soft_mb: float | None = None,
        hard_mb: float | None = None,
        hard_consec_limit: int = DEFAULT_HARD_CONSECUTIVE_LIMIT,
        max_restarts: int = DEFAULT_MAX_RESTARTS,
        restart_window_s: float = DEFAULT_RESTART_WINDOW_S,
        backoff_schedule: tuple[float, ...] = DEFAULT_BACKOFF_SCHEDULE,
        env_file: str | None = None,
        proactive_monitor: ProactiveMonitor | None = None,
        disk_check_interval_s: float = DEFAULT_DISK_CHECK_INTERVAL_S,
    ) -> None:
        self._config = config
        self._env_file = env_file if env_file is not None else config.env_file
        self._spawn_fn = spawn_fn or (lambda: _default_spawn(env_file=self._env_file))
        self._rss_fn = rss_fn or process_tree_rss_mb
        self._kill_fn = kill_fn or kill_proc_tree
        self._soft_reap_fn = soft_reap_fn
        self._child_pids_fn = child_pids_fn
        self._kill_speech_pid_fn = kill_speech_pid_fn or kill_proc_tree
        self._alert_fn = alert_fn
        self._clock = clock or time.monotonic
        self._sleep_fn = sleep_fn or asyncio.sleep
        self._poll_interval_s = poll_interval_s
        self._soft_mb = float(config.watchdog_soft_mb if soft_mb is None else soft_mb)
        self._hard_mb = float(config.watchdog_hard_mb if hard_mb is None else hard_mb)
        self._hard_consec_limit = hard_consec_limit
        self._max_restarts = max_restarts
        self._restart_window_s = restart_window_s
        self._backoff_schedule = backoff_schedule

        self._consecutive_hard = 0
        self._restart_timestamps: collections.deque[float] = collections.deque()
        self.state = WatchdogState.HEALTHY
        self.soft_reap_count = 0
        self.hard_kill_count = 0
        self._proactive_monitor = proactive_monitor
        self._disk_check_interval_s = float(disk_check_interval_s)
        self._last_disk_check_at = self._clock()

    async def _check_disk_if_due(self) -> None:
        if self._disk_check_interval_s <= 0.0:
            return
        now = self._clock()
        if (now - self._last_disk_check_at) < self._disk_check_interval_s:
            return
        self._last_disk_check_at = now
        monitor = self._proactive_monitor
        if monitor is None:
            from sushi.body.proactive_monitor import ProactiveMonitor

            monitor = ProactiveMonitor(self._config, alert_fn=self._send_alert)
            self._proactive_monitor = monitor
        try:
            await monitor.check_disk_space()
        except Exception as exc:
            logger.warning("watchdog.disk_check_failed err=%s", exc)

    def _prune_restart_window(self, now: float) -> None:
        cutoff = now - self._restart_window_s
        while self._restart_timestamps and self._restart_timestamps[0] < cutoff:
            self._restart_timestamps.popleft()

    async def _send_alert(self, title: str, message: str) -> None:
        if self._alert_fn is not None:
            try:
                await self._alert_fn(title, message)
            except Exception as exc:
                if type(exc).__name__ == "AlertDeliveryError":
                    logger.error("watchdog.alert_delivery_failed title=%s err=%s", title, exc)
                    return
                raise
            return
        from sushi.channels.urgent_alerts import AlertDeliveryError, send_urgent_alert

        try:
            await send_urgent_alert(self._config, title=title, message=message)
        except AlertDeliveryError as exc:
            logger.error("watchdog.alert_delivery_failed title=%s err=%s", title, exc)

    async def _run_soft_reap(
        self, tree_rss_mb: float, *, root_pid: int | None = None
    ) -> None:
        self.soft_reap_count += 1
        logger.warning(
            "watchdog.soft_reap tree_rss_mb=%.2f soft_mb=%.1f",
            tree_rss_mb,
            self._soft_mb,
        )
        if self._soft_reap_fn is not None:
            try:
                res = self._soft_reap_fn()
                if isinstance(res, Awaitable):
                    await res
            except Exception as exc:
                logger.exception("watchdog.soft_reap_failed err=%s", exc)
        try:
            from sushi.voice.reaper import (
                find_speech_worker_child_pids,
                reap_all_active_speech_workers,
            )

            reap_all_active_speech_workers()
            if root_pid is not None:
                find_fn = self._child_pids_fn or find_speech_worker_child_pids
                for child_pid in find_fn(root_pid):
                    with contextlib.suppress(Exception):
                        self._kill_speech_pid_fn(child_pid)
        except Exception as exc:
            logger.debug("watchdog.speech_reap_note err=%s", exc)
        gc.collect()

    async def _register_restart_or_open_circuit(
        self, reason: str
    ) -> tuple[WatchdogState, float | None]:
        now = self._clock()
        self._prune_restart_window(now)
        if len(self._restart_timestamps) >= self._max_restarts:
            self.state = WatchdogState.CIRCUIT_OPEN
            logger.error(
                "watchdog.circuit_open restarts=%d window_s=%.0f reason=%s",
                len(self._restart_timestamps),
                self._restart_window_s,
                reason,
            )
            await self._send_alert(
                "Sushi Watchdog Circuit Open",
                (
                    f"Halted restarts after {self._max_restarts} failures in "
                    f"{int(self._restart_window_s // 60)} min ({reason})."
                ),
            )
            return WatchdogState.CIRCUIT_OPEN, None

        self._restart_timestamps.append(now)
        idx = min(len(self._restart_timestamps) - 1, len(self._backoff_schedule) - 1)
        backoff_s = self._backoff_schedule[idx]
        self.state = WatchdogState.HARD_KILL_BACKOFF
        return WatchdogState.HARD_KILL_BACKOFF, backoff_s

    async def poll_once(self, pid: int) -> WatchdogSnapshot:
        """Sample `pid` tree RSS once and enforce soft reap or 2-sample hard kill."""
        rss_mb = self._rss_fn(pid)

        if rss_mb >= self._hard_mb:
            self._consecutive_hard += 1
            if self._consecutive_hard < self._hard_consec_limit:
                await self._run_soft_reap(rss_mb, root_pid=pid)
                self.state = WatchdogState.SOFT_REAP
                return WatchdogSnapshot(
                    state=WatchdogState.SOFT_REAP,
                    tree_rss_mb=rss_mb,
                    consecutive_hard_breaches=self._consecutive_hard,
                    restarts_in_window=len(self._restart_timestamps),
                    action_taken="soft_reap_hard_warning",
                )

            logger.error(
                "watchdog.hard_cap_breached pid=%s rss_mb=%.2f cap_mb=%.1f",
                pid,
                rss_mb,
                self._hard_mb,
            )
            self.hard_kill_count += 1
            self._kill_fn(pid)
            await self._send_alert(
                "Sushi Watchdog Hard Kill",
                (
                    f"Killed Sushi tree (pid={pid}) at {rss_mb:.1f} MiB "
                    f"(hard cap {self._hard_mb:.0f} MiB)."
                ),
            )
            next_state, backoff_s = await self._register_restart_or_open_circuit(
                f"RSS {rss_mb:.1f} MiB >= {self._hard_mb:.0f} MiB"
            )
            action = (
                "circuit_open"
                if next_state == WatchdogState.CIRCUIT_OPEN
                else "hard_kill_and_restart"
            )
            return WatchdogSnapshot(
                state=next_state,
                tree_rss_mb=rss_mb,
                consecutive_hard_breaches=self._consecutive_hard,
                restarts_in_window=len(self._restart_timestamps),
                backoff_seconds=backoff_s,
                action_taken=action,
            )

        self._consecutive_hard = 0
        if rss_mb >= self._soft_mb:
            await self._run_soft_reap(rss_mb, root_pid=pid)
            self.state = WatchdogState.SOFT_REAP
            return WatchdogSnapshot(
                state=WatchdogState.SOFT_REAP,
                tree_rss_mb=rss_mb,
                consecutive_hard_breaches=0,
                restarts_in_window=len(self._restart_timestamps),
                action_taken="soft_reap",
            )

        self.state = WatchdogState.HEALTHY
        return WatchdogSnapshot(
            state=WatchdogState.HEALTHY,
            tree_rss_mb=rss_mb,
            consecutive_hard_breaches=0,
            restarts_in_window=len(self._restart_timestamps),
            action_taken="none",
        )

    def _reap_proc_handle(self, proc: Any) -> None:
        if proc is None or not hasattr(proc, "wait"):
            return
        try:
            proc.wait(timeout=2.0)
        except (subprocess.TimeoutExpired, OSError) as exc:
            logger.debug("watchdog.proc_reap_note err=%s", exc)

    async def run(self, *, max_cycles: int | None = None) -> WatchdogState:
        """Run the outer supervisor loop until `CIRCUIT_OPEN` or `max_cycles`."""
        proc: Any = self._spawn_fn()
        proc_alive = True
        cycles = 0
        try:
            while max_cycles is None or cycles < max_cycles:
                cycles += 1
                exit_code = proc.poll()
                if exit_code is not None:
                    proc_alive = False
                    self._reap_proc_handle(proc)
                    logger.warning("watchdog.child_exited code=%s", exit_code)
                    next_state, backoff_s = await self._register_restart_or_open_circuit(
                        f"child exited with code {exit_code}"
                    )
                    if next_state == WatchdogState.CIRCUIT_OPEN:
                        return WatchdogState.CIRCUIT_OPEN
                    assert backoff_s is not None
                    await self._sleep_fn(backoff_s)
                    self.state = WatchdogState.RESTARTING
                    self._consecutive_hard = 0
                    proc = self._spawn_fn()
                    proc_alive = True
                    continue

                snapshot = await self.poll_once(int(proc.pid))
                if snapshot.state in {WatchdogState.CIRCUIT_OPEN, WatchdogState.HARD_KILL_BACKOFF}:
                    proc_alive = False
                    self._reap_proc_handle(proc)
                if snapshot.state == WatchdogState.CIRCUIT_OPEN:
                    return WatchdogState.CIRCUIT_OPEN
                if snapshot.state == WatchdogState.HARD_KILL_BACKOFF:
                    assert snapshot.backoff_seconds is not None
                    await self._sleep_fn(snapshot.backoff_seconds)
                    self.state = WatchdogState.RESTARTING
                    self._consecutive_hard = 0
                    proc = self._spawn_fn()
                    proc_alive = True
                    continue

                await self._check_disk_if_due()
                await self._sleep_fn(self._poll_interval_s)

            return self.state
        finally:
            if proc is not None and proc_alive and proc.poll() is None:
                self._kill_fn(int(proc.pid))
                self._reap_proc_handle(proc)


def run_watchdog_cli(
    config: SushiConfig,
    *,
    poll_interval_s: float = DEFAULT_POLL_INTERVAL_S,
    env_file: str | None = None,
) -> int:
    """Execute `WatchdogSupervisor` synchronously for CLI entrypoints."""
    supervisor = WatchdogSupervisor(
        config, poll_interval_s=poll_interval_s, env_file=env_file
    )
    try:
        final_state = asyncio.run(supervisor.run())
    except KeyboardInterrupt:
        return 0
    return 1 if final_state == WatchdogState.CIRCUIT_OPEN else 0


def main(argv: Sequence[str] | None = None) -> int:
    """Module entrypoint (`python -m sushi.body.watchdog`)."""
    parser = argparse.ArgumentParser(
        prog="sushi-watchdog",
        description="Outer 1536 MiB-capped process-tree watchdog for Project Sushi.",
    )
    parser.add_argument("--env-file", default=".env", help="Path to .env file.")
    parser.add_argument(
        "--poll-interval",
        type=float,
        default=DEFAULT_POLL_INTERVAL_S,
        help="Polling interval in seconds (default: 5.0).",
    )
    args = parser.parse_args(list(argv) if argv is not None else None)
    from sushi.core.config import load_config

    cfg = load_config(env_file=args.env_file)
    return run_watchdog_cli(
        cfg, poll_interval_s=args.poll_interval, env_file=args.env_file
    )


if __name__ == "__main__":
    raise SystemExit(main())
