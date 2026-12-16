"""Mutually exclusive ephemeral speech subprocess reaper (0 MB idle STT/TTS RSS)."""

from __future__ import annotations

import asyncio
import contextlib
import gc
import logging
import subprocess
import sys
import weakref
from collections.abc import Callable
from enum import StrEnum
from typing import Any

import psutil

from sushi.body.watchdog import kill_proc_tree
from sushi.core.redaction import scrub_child_env

logger = logging.getLogger(__name__)


class SpeechWorkerKind(StrEnum):
    """Mutually exclusive offline speech subprocess roles."""

    NONE = "none"
    STT = "stt"
    TTS = "tts"


_ACTIVE_REAPERS: weakref.WeakSet[IdleModelReaper] = weakref.WeakSet()


def find_speech_worker_child_pids(root_pid: int) -> list[int]:
    """Return child PIDs under `root_pid` running `stt_worker` or `tts_worker`."""
    pids: list[int] = []
    try:
        parent = psutil.Process(int(root_pid))
        children = parent.children(recursive=True)
    except (psutil.NoSuchProcess, psutil.AccessDenied, ValueError):
        return pids
    for child in children:
        try:
            cmdline = " ".join(child.cmdline()).lower()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
        if "sushi.voice.stt_worker" in cmdline or "sushi.voice.tts_worker" in cmdline:
            pids.append(int(child.pid))
    return pids


def reap_all_active_speech_workers() -> None:
    """Best-effort synchronous reap called by `WatchdogSupervisor._run_soft_reap()`."""
    for reaper in list(_ACTIVE_REAPERS):
        with contextlib.suppress(Exception):
            reaper.kill_all_sync()


def _default_spawn_worker(
    kind: SpeechWorkerKind, *, stt_model: str = "tiny.en"
) -> subprocess.Popen[bytes]:
    module = "sushi.voice.stt_worker" if kind == SpeechWorkerKind.STT else "sushi.voice.tts_worker"
    extra_env = {"SUSHI_STT_MODEL": stt_model} if kind == SpeechWorkerKind.STT else None
    return subprocess.Popen(
        [sys.executable, "-m", module],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        shell=False,
        env=scrub_child_env(extra_allowed=extra_env),
    )


class IdleModelReaper:
    """Enforces mutual exclusion and idle TTL termination across STT and TTS workers."""

    def __init__(
        self,
        *,
        idle_ttl_s: float = 75.0,
        stt_model: str = "tiny.en",
        process_factory: Callable[[SpeechWorkerKind], Any] | None = None,
        kill_fn: Callable[[int], bool] | None = None,
    ) -> None:
        self._idle_ttl_s = max(0.01, float(idle_ttl_s))
        self._stt_model = stt_model.strip() or "tiny.en"
        self._process_factory = process_factory or (
            lambda kind: _default_spawn_worker(kind, stt_model=self._stt_model)
        )
        self._kill_fn = kill_fn or kill_proc_tree
        self._lock = asyncio.Lock()
        self._active_kind = SpeechWorkerKind.NONE
        self._active_proc: Any = None
        self._idle_task: asyncio.Task[None] | None = None
        _ACTIVE_REAPERS.add(self)

    @property
    def active_kind(self) -> SpeechWorkerKind:
        """Currently alive speech subprocess role (`none`, `stt`, or `tts`)."""
        proc = self._active_proc
        if proc is not None and proc.poll() is not None:
            return SpeechWorkerKind.NONE
        return self._active_kind

    @property
    def active_pid(self) -> int | None:
        """PID of the currently alive speech worker, or None."""
        proc = self._active_proc
        if proc is None or proc.poll() is not None:
            return None
        return int(proc.pid)

    def _cancel_timer(self) -> None:
        try:
            current = asyncio.current_task()
        except RuntimeError:
            current = None
        if (
            self._idle_task is not None
            and not self._idle_task.done()
            and self._idle_task is not current
        ):
            self._idle_task.cancel()
        self._idle_task = None

    def _schedule_idle_reap(self) -> None:
        self._cancel_timer()
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return

        async def _reap_after_ttl() -> None:
            await asyncio.sleep(self._idle_ttl_s)
            await self.kill_all()

        self._idle_task = loop.create_task(_reap_after_ttl(), name="sushi-speech-idle-reap")

    def _terminate_proc(self, proc: Any) -> None:
        if proc is None:
            return
        pid = int(getattr(proc, "pid", 0) or 0)
        if pid > 0:
            with contextlib.suppress(Exception):
                self._kill_fn(pid)
        if hasattr(proc, "poll") and proc.poll() is None:
            with contextlib.suppress(Exception):
                proc.terminate()
            if hasattr(proc, "wait"):
                with contextlib.suppress(Exception):
                    proc.wait(timeout=1.0)
            if proc.poll() is None and hasattr(proc, "kill"):
                with contextlib.suppress(Exception):
                    proc.kill()
        for stream_name in ("stdin", "stdout", "stderr"):
            stream = getattr(proc, stream_name, None)
            if stream is not None and hasattr(stream, "close"):
                with contextlib.suppress(Exception):
                    stream.close()

    async def acquire(self, kind: SpeechWorkerKind) -> Any:
        """Return an active worker of `kind`, killing the opposite worker first if alive."""
        if kind == SpeechWorkerKind.NONE:
            raise ValueError("Cannot acquire SpeechWorkerKind.NONE")
        async with self._lock:
            if (
                self._active_kind == kind
                and self._active_proc is not None
                and self._active_proc.poll() is None
            ):
                self._schedule_idle_reap()
                return self._active_proc

            # Strict mutual exclusion: kill opposite or stale worker before spawning
            if self._active_proc is not None:
                stale_proc = self._active_proc
                try:
                    await asyncio.to_thread(self._terminate_proc, stale_proc)
                finally:
                    self._active_proc = None
                    self._active_kind = SpeechWorkerKind.NONE
                gc.collect()

            proc = await asyncio.to_thread(self._process_factory, kind)
            self._active_proc = proc
            self._active_kind = kind
            self._schedule_idle_reap()
            return proc

    def touch(self) -> None:
        """Reset the idle TTL timer after active synthesis/transcription."""
        if self._active_proc is not None and self._active_proc.poll() is None:
            self._schedule_idle_reap()

    async def kill(self, kind: SpeechWorkerKind) -> None:
        """Terminate the active worker if it matches `kind`."""
        async with self._lock:
            if self._active_kind == kind:
                self._cancel_timer()
                proc = self._active_proc
                try:
                    if proc is not None:
                        await asyncio.to_thread(self._terminate_proc, proc)
                finally:
                    self._active_proc = None
                    self._active_kind = SpeechWorkerKind.NONE
                if proc is not None:
                    gc.collect()

    def kill_all_sync(self) -> None:
        """Synchronously terminate any active speech worker."""
        self._cancel_timer()
        proc = self._active_proc
        self._active_proc = None
        self._active_kind = SpeechWorkerKind.NONE
        if proc is not None:
            self._terminate_proc(proc)
            gc.collect()

    async def kill_all(self) -> None:
        """Terminate all speech workers and reclaim OS memory immediately."""
        async with self._lock:
            self._cancel_timer()
            proc = self._active_proc
            try:
                if proc is not None:
                    await asyncio.to_thread(self._terminate_proc, proc)
            finally:
                self._active_proc = None
                self._active_kind = SpeechWorkerKind.NONE
            if proc is not None:
                gc.collect()
