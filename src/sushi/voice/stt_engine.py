"""Offline faster-whisper tiny.en INT8 client backed by IdleModelReaper."""

from __future__ import annotations

import asyncio
import base64
import gc
import inspect
import json
from collections.abc import Awaitable, Callable
from typing import Any, Protocol

from sushi.core.config import SushiConfig
from sushi.voice.reaper import IdleModelReaper, SpeechWorkerKind


class SpeechWorkerError(RuntimeError):
    """Structured error raised when an offline STT or TTS subprocess fails."""

    error_code = "SPEECH_WORKER_FAILED"

    def __init__(self, message: str) -> None:
        self.message = message
        super().__init__(f"[{self.error_code}] {message}")


class OfflineSttEngineProtocol(Protocol):
    """Offline Speech-to-Text protocol."""

    async def transcribe(self, wav_bytes: bytes, *, language: str = "en") -> str: ...

    async def unload(self) -> None: ...


class OfflineSttEngine:
    """Lazy subprocess-isolated `faster-whisper tiny.en` INT8 STT engine."""

    def __init__(
        self,
        *,
        config: SushiConfig,
        reaper: IdleModelReaper | None = None,
        worker_transcribe_fn: Callable[[bytes, str], Awaitable[str] | str] | None = None,
        on_unload: Callable[[], None] | None = None,
        timeout_s: float = 45.0,
    ) -> None:
        self._config = config
        self._reaper = reaper or IdleModelReaper(idle_ttl_s=config.speech_idle_ttl_s)
        self._worker_transcribe_fn = worker_transcribe_fn
        self._on_unload = on_unload
        self._timeout_s = float(timeout_s)
        self._io_lock = asyncio.Lock()

    def _call_proc_sync(self, proc: Any, wav_bytes: bytes, language: str) -> str:
        payload = json.dumps(
            {
                "wav_b64": base64.b64encode(wav_bytes).decode("ascii"),
                "language": language,
            }
        ).encode("utf-8") + b"\n"
        if proc.stdin is None or proc.stdout is None:
            raise SpeechWorkerError("STT worker stdio pipes unavailable.")
        proc.stdin.write(payload)
        proc.stdin.flush()
        raw_resp = proc.stdout.readline()
        if not raw_resp:
            raise SpeechWorkerError("STT worker closed stdout unexpectedly.")
        data = json.loads(raw_resp.decode("utf-8"))
        if not data.get("ok"):
            raise SpeechWorkerError(str(data.get("error") or "Unknown STT worker error."))
        return str(data.get("text") or "").strip()

    async def transcribe(self, wav_bytes: bytes, *, language: str = "en") -> str:
        """Transcribe WAV bytes via ephemeral `stt_worker.py` (0 MB idle RSS)."""
        if not wav_bytes:
            raise SpeechWorkerError("Cannot transcribe empty WAV payload.")
        if self._worker_transcribe_fn is not None:
            res = self._worker_transcribe_fn(wav_bytes, language)
            if inspect.isawaitable(res):
                return str(await res).strip()
            return str(res).strip()

        async with self._io_lock:
            proc = await self._reaper.acquire(SpeechWorkerKind.STT)
            try:
                text = await asyncio.wait_for(
                    asyncio.to_thread(self._call_proc_sync, proc, wav_bytes, language),
                    timeout=self._timeout_s,
                )
            except TimeoutError as exc:
                await self._reaper.kill(SpeechWorkerKind.STT)
                raise SpeechWorkerError("Offline STT worker timed out.") from exc
            except SpeechWorkerError:
                raise
            except Exception as exc:
                await self._reaper.kill(SpeechWorkerKind.STT)
                raise SpeechWorkerError(f"Offline STT worker failed: {exc}") from exc
            self._reaper.touch()
            return text

    async def unload(self) -> None:
        """Terminate the STT worker subprocess and run `gc.collect()`."""
        await self._reaper.kill(SpeechWorkerKind.STT)
        if self._on_unload is not None:
            self._on_unload()
        gc.collect()
