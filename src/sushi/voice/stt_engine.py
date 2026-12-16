"""Configurable offline faster-whisper INT8 STT client & speculative voice pipeline."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import gc
import inspect
import json
import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol, cast

from sushi.brain.line_parser import LineParseError, LineParser, ParsedCommand, format_dsl_guide
from sushi.brain.providers.base import ModelProvider, ProviderMessage
from sushi.core.config import SushiConfig
from sushi.voice.reaper import IdleModelReaper, SpeechWorkerKind

if TYPE_CHECKING:
    from sushi.brain.decision import DecisionBrain
    from sushi.vision.observer import DesktopObservation

logger = logging.getLogger(__name__)

_NORM_PUNCT_RE = re.compile(r"[^\w\s]+")
_WAKE_STRIP_RE = re.compile(r"^(?:(?:hey|hi|ok|okay)\s+)?sushi\b[\s,.:!-]*", re.IGNORECASE)
_BENIGN_SUFFIX_WORDS = frozenset({"please", "now", "thanks", "thank", "you", "sushi"})
_ACTION_LEAD_RE = re.compile(
    r"^(?:open|launch|start|click|double\s+click|right\s+click|type|press|hit|"
    r"scroll|zoom|focus|switch|close|save|find|search|play|pause|resume|mute|unmute|"
    r"volume|lock|stop|cancel|check|read|write|create|delete|run|show)\b",
    re.IGNORECASE,
)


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
    """Lazy subprocess-isolated `faster-whisper` INT8 STT engine with configurable model."""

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
        self._stt_model = config.stt_model.strip() or "tiny.en"
        self._reaper = reaper or IdleModelReaper(
            idle_ttl_s=config.speech_idle_ttl_s,
            stt_model=self._stt_model,
        )
        self._worker_transcribe_fn = worker_transcribe_fn
        self._on_unload = on_unload
        self._timeout_s = float(timeout_s)
        self._io_lock = asyncio.Lock()

    def _call_proc_sync(
        self,
        proc: Any,
        wav_bytes: bytes,
        language: str,
        *,
        is_partial: bool = False,
    ) -> str:
        payload = json.dumps(
            {
                "wav_b64": base64.b64encode(wav_bytes).decode("ascii"),
                "language": language,
                "model": self._stt_model,
                "is_partial": bool(is_partial),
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

    async def transcribe(
        self,
        wav_bytes: bytes,
        *,
        language: str = "en",
        is_partial: bool = False,
    ) -> str:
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
                    asyncio.to_thread(
                        self._call_proc_sync, proc, wav_bytes, language, is_partial=is_partial
                    ),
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


def _normalize_for_reconcile(text: str) -> list[str]:
    stripped = _WAKE_STRIP_RE.sub("", (text or "").strip())
    cleaned = _NORM_PUNCT_RE.sub(" ", stripped).strip().lower()
    return [tok for tok in cleaned.split() if tok]


def score_intent_confidence(partial_text: str) -> float:
    """Estimate intent confidence `[0.0, 1.0]` for speculative pre-warming."""
    raw = (partial_text or "").strip()
    if not raw:
        return 0.0
    tokens = _normalize_for_reconcile(raw)
    has_wake = bool(_WAKE_STRIP_RE.match(raw))
    has_action_lead = bool(tokens and _ACTION_LEAD_RE.match(" ".join(tokens[:2])))
    if has_wake and len(tokens) >= 2:
        return 0.90 if has_action_lead else 0.78
    if has_action_lead and len(tokens) >= 2:
        return 0.72
    if len(tokens) >= 4:
        return 0.65
    if has_wake and len(tokens) == 1:
        return 0.55
    return 0.25


def transcripts_compatible(partial_text: str, final_text: str) -> bool:
    """Return True if `final_text` preserves the same intent as `partial_text`."""
    p_toks = _normalize_for_reconcile(partial_text)
    f_toks = _normalize_for_reconcile(final_text)
    if not p_toks or not f_toks:
        return False
    if p_toks == f_toks:
        return True
    if len(f_toks) > len(p_toks) and f_toks[: len(p_toks)] == p_toks:
        extra = f_toks[len(p_toks) :]
        return all(tok in _BENIGN_SUFFIX_WORDS for tok in extra)
    return False


@dataclass(frozen=True, slots=True)
class SpeculativeState:
    """Snapshot emitted while processing partial speech transcripts."""

    partial_text: str
    confidence: float
    prewarmed: bool
    speculative_started: bool


@dataclass(frozen=True, slots=True)
class SpeculativeFinalResult:
    """Reconciled final utterance result with pre-warmed observation and speculative commands."""

    final_text: str
    addressed: bool
    reused_speculative: bool
    diverged: bool
    observation: DesktopObservation | None = None
    speculative_commands: tuple[ParsedCommand, ...] = ()


class SpeculativeVoicePipeline:
    """Pre-warms DesktopObservation and speculative Planner stream on high-confidence partials."""

    def __init__(
        self,
        *,
        stt_engine: OfflineSttEngineProtocol,
        observer: Any,
        decision: DecisionBrain | None = None,
        planner: ModelProvider | None = None,
        intent_confidence_threshold: float = 0.65,
        on_partial_transcript: Callable[[str, float], Awaitable[None] | None] | None = None,
    ) -> None:
        self._stt = stt_engine
        self._observer = observer
        self._decision = decision
        self._planner = planner
        self._threshold = max(0.0, min(1.0, float(intent_confidence_threshold)))
        self._on_partial = on_partial_transcript

        self._prewarmed_obs: DesktopObservation | None = None
        self._obs_task: asyncio.Task[DesktopObservation] | None = None
        self._spec_task: asyncio.Task[list[ParsedCommand]] | None = None
        self._spec_text: str = ""
        self._spec_commands: list[ParsedCommand] = []

    async def _observe_async(self) -> DesktopObservation:
        obs_fn = getattr(self._observer, "observe", None)
        if not callable(obs_fn):
            raise RuntimeError("Observer does not implement observe().")
        if inspect.iscoroutinefunction(obs_fn):
            return cast("DesktopObservation", await obs_fn())
        return cast("DesktopObservation", await asyncio.to_thread(obs_fn))

    async def _run_speculative_planner(self, goal: str) -> list[ParsedCommand]:
        assert self._planner is not None
        obs = self._prewarmed_obs
        if obs is None and self._obs_task is not None:
            obs = await self._obs_task
            self._prewarmed_obs = obs
        if obs is None:
            obs = await self._observe_async()
            self._prewarmed_obs = obs

        parser = LineParser(
            frame_width=max(1, obs.source_width),
            frame_height=max(1, obs.source_height),
        )
        msg = ProviderMessage(
            role="user",
            content=f"User goal: {goal}\nWindow: {obs.window.title!r}",
        )
        collected: list[ParsedCommand] = []
        async for chunk in self._planner.stream([msg], system_prompt=format_dsl_guide()):
            if chunk.delta:
                try:
                    parsed = parser.feed(chunk.delta)
                except LineParseError:
                    break
                collected.extend(parsed)
                self._spec_commands.extend(parsed)
        with contextlib.suppress(LineParseError):
            trailing = parser.flush()
            collected.extend(trailing)
            self._spec_commands.extend(trailing)
        return collected

    async def process_partial_text(self, partial_text: str) -> SpeculativeState:
        """Evaluate a partial transcript and pre-warm observation/Planner when confident."""
        cleaned = (partial_text or "").strip()
        conf = score_intent_confidence(cleaned)
        if self._decision is not None and cleaned:
            verdict = await self._decision.evaluate_addressed(cleaned)
            if verdict.addressed:
                conf = max(conf, verdict.confidence if len(cleaned.split()) >= 3 else conf)

        if self._on_partial is not None:
            cb_res = self._on_partial(cleaned, conf)
            if inspect.isawaitable(cb_res):
                await cb_res

        if conf < self._threshold:
            return SpeculativeState(
                partial_text=cleaned,
                confidence=conf,
                prewarmed=self._obs_task is not None,
                speculative_started=self._spec_task is not None,
            )

        if self._obs_task is None:
            self._obs_task = asyncio.create_task(
                self._observe_async(), name="sushi-speculative-observe"
            )
            self._prewarmed_obs = await self._obs_task

        if self._planner is not None:
            if self._spec_task is None:
                self._spec_text = cleaned
                self._spec_commands.clear()
                self._spec_task = asyncio.create_task(
                    self._run_speculative_planner(cleaned),
                    name="sushi-speculative-planner",
                )
                await asyncio.sleep(0)
            elif not transcripts_compatible(self._spec_text, cleaned):
                await self._cancel_speculative_planner()
                self._spec_text = cleaned
                self._spec_commands.clear()
                self._spec_task = asyncio.create_task(
                    self._run_speculative_planner(cleaned),
                    name="sushi-speculative-planner",
                )
                await asyncio.sleep(0)

        return SpeculativeState(
            partial_text=cleaned,
            confidence=conf,
            prewarmed=True,
            speculative_started=self._spec_task is not None,
        )

    async def process_partial_audio(
        self, wav_bytes: bytes, *, language: str = "en"
    ) -> SpeculativeState:
        """Transcribe a mid-utterance WAV snapshot and trigger speculative pre-warming."""
        if isinstance(self._stt, OfflineSttEngine):
            partial_text = await self._stt.transcribe(wav_bytes, language=language, is_partial=True)
        else:
            partial_text = await self._stt.transcribe(wav_bytes, language=language)
        return await self.process_partial_text(partial_text)

    async def _cancel_speculative_planner(self) -> None:
        task = self._spec_task
        self._spec_task = None
        if task is not None and not task.done():
            task.cancel()
        if task is not None:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        self._spec_commands.clear()

    async def finalize_text(self, final_text: str) -> SpeculativeFinalResult:
        """Reconcile final transcript against speculative Planner work and return ready context."""
        cleaned = (final_text or "").strip()
        if not cleaned:
            await self._cancel_speculative_planner()
            return SpeculativeFinalResult(
                final_text="",
                addressed=False,
                reused_speculative=False,
                diverged=bool(self._spec_text),
            )

        addressed = True
        if self._decision is not None:
            addressed = await self._decision.is_addressed(cleaned)
        if not addressed:
            await self._cancel_speculative_planner()
            return SpeculativeFinalResult(
                final_text=cleaned,
                addressed=False,
                reused_speculative=False,
                diverged=bool(self._spec_text),
            )

        obs = self._prewarmed_obs
        if obs is None and self._obs_task is not None:
            obs = await self._obs_task
            self._prewarmed_obs = obs
        elif obs is None:
            obs = await self._observe_async()
            self._prewarmed_obs = obs

        if self._spec_task is not None:
            if transcripts_compatible(self._spec_text, cleaned):
                cmds: list[ParsedCommand] = []
                with contextlib.suppress(Exception):
                    cmds = await self._spec_task
                if not cmds and self._spec_commands:
                    cmds = list(self._spec_commands)
                self._spec_task = None
                return SpeculativeFinalResult(
                    final_text=cleaned,
                    addressed=True,
                    reused_speculative=True,
                    diverged=False,
                    observation=obs,
                    speculative_commands=tuple(cmds),
                )

            # Diverged: cancel speculative stream and restart cleanly on final_text
            await self._cancel_speculative_planner()
            if self._planner is not None:
                fresh_cmds = await self._run_speculative_planner(cleaned)
                return SpeculativeFinalResult(
                    final_text=cleaned,
                    addressed=True,
                    reused_speculative=False,
                    diverged=True,
                    observation=obs,
                    speculative_commands=tuple(fresh_cmds),
                )
            return SpeculativeFinalResult(
                final_text=cleaned,
                addressed=True,
                reused_speculative=False,
                diverged=True,
                observation=obs,
            )

        return SpeculativeFinalResult(
            final_text=cleaned,
            addressed=True,
            reused_speculative=False,
            diverged=False,
            observation=obs,
        )

    async def finalize_audio(
        self, wav_bytes: bytes, *, language: str = "en"
    ) -> SpeculativeFinalResult:
        """Transcribe final utterance audio and reconcile against speculative state."""
        final_text = await self._stt.transcribe(wav_bytes, language=language)
        return await self.finalize_text(final_text)

    def reset(self) -> None:
        """Synchronously clear cached observation and speculative state between utterances."""
        if self._spec_task is not None and not self._spec_task.done():
            self._spec_task.cancel()
        if self._obs_task is not None and not self._obs_task.done():
            self._obs_task.cancel()
        self._spec_task = None
        self._obs_task = None
        self._prewarmed_obs = None
        self._spec_text = ""
        self._spec_commands.clear()

    async def aclose(self) -> None:
        """Cancel and await any pending speculative background tasks cleanly."""
        await self._cancel_speculative_planner()
        obs_task = self._obs_task
        self._obs_task = None
        if obs_task is not None and not obs_task.done():
            obs_task.cancel()
        if obs_task is not None:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await obs_task
        self._prewarmed_obs = None
        self._spec_text = ""


__all__ = [
    "OfflineSttEngine",
    "OfflineSttEngineProtocol",
    "SpeculativeFinalResult",
    "SpeculativeState",
    "SpeculativeVoicePipeline",
    "SpeechWorkerError",
    "score_intent_confidence",
    "transcripts_compatible",
]
