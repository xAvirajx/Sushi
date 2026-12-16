"""Stage 16 Slice 4 tests: configurable offline STT worker & speculative voice pipeline."""

from __future__ import annotations

import asyncio
import io
import json
import sys
import wave
from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from sushi.brain.decision import DecisionBrain
from sushi.brain.providers.base import (
    JsonCompletionResult,
    ProviderMessage,
    ProviderStreamChunk,
    ProviderTelemetry,
)
from sushi.core.config import ConfigError, SushiConfig, load_config
from sushi.core.memory import MemoryStore
from sushi.safety.gate import SafetyGate
from sushi.vision.observer import ActiveWindowMeta, DesktopObservation
from sushi.voice.clap_vad import BLOCK_SAMPLES, SAMPLE_RATE, SileroVadGate
from sushi.voice.stt_engine import OfflineSttEngine, SpeculativeVoicePipeline
from sushi.voice.stt_worker import _patch_pyav_open_compat, resolve_stt_model_name


def _make_memory(tmp_path: Path) -> MemoryStore:
    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("# SOUL\nTest", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("# USER\nOwner", encoding="utf-8")
    return MemoryStore(data_dir=data_dir, config_dir=cfg_dir, root_dir=tmp_path)


def _make_obs() -> DesktopObservation:
    return DesktopObservation(
        timestamp=0.0,
        window=ActiveWindowMeta(hwnd=1, pid=1, process_name="explorer.exe", title="Desktop"),
        frame_hash=1234,
        frame_unchanged=False,
        raw_frame=b"",
        som_frame=b"",
        image_format="png",
        width=1920,
        height=1080,
        source_width=1920,
        source_height=1080,
        origin_x=0,
        origin_y=0,
        dpi_scale=1.0,
        controls=(),
        controls_text="",
    )


def _wav_bytes(num_blocks: int = 4) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(np.zeros(BLOCK_SAMPLES * num_blocks, dtype=np.int16).tobytes())
    return buf.getvalue()


def test_stt_worker_model_config_and_pyav_compat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """stt_worker supports configurable SUSHI_STT_MODEL (int8) and preserves PyAV compat."""
    assert resolve_stt_model_name("tiny.en") == "tiny.en"
    assert resolve_stt_model_name("base.en") == "base.en"
    assert resolve_stt_model_name("small.en") == "small.en"
    assert resolve_stt_model_name("medium") == "medium"

    with pytest.raises(ValueError, match="Unsupported"):
        resolve_stt_model_name("nonexistent-giant-v99")

    with pytest.raises(ConfigError, match="SUSHI_STT_MODEL"):
        load_config(
            env_file=tmp_path / "missing.env",
            environ={"SUSHI_STT_MODEL": "nonexistent-giant-v99"},
        )

    # Verify _patch_pyav_open_compat strips metadata_errors on PyAV 19 TypeError
    calls: list[dict[str, Any]] = []

    class _FakeAv:
        @staticmethod
        def open(*args: Any, **kwargs: Any) -> str:
            calls.append(dict(kwargs))
            if "metadata_errors" in kwargs:
                raise TypeError("open() got an unexpected keyword argument 'metadata_errors'")
            return "opened"

    monkeypatch.setitem(sys.modules, "av", _FakeAv)
    _patch_pyav_open_compat()
    assert _FakeAv.open("buf", metadata_errors="ignore") == "opened"
    assert len(calls) == 2

    # Verify stt_worker.main loads SUSHI_STT_MODEL with compute_type="int8" and handles is_partial
    loaded_models: list[tuple[str, str, str]] = []

    class _FakeSeg:
        def __init__(self, text: str) -> None:
            self.text = text

    class _FakeWhisperModel:
        def __init__(self, model_size: str, *, device: str, compute_type: str, **_: Any) -> None:
            loaded_models.append((model_size, device, compute_type))

        def transcribe(self, *_args: Any, **_kwargs: Any) -> tuple[list[_FakeSeg], dict[str, Any]]:
            return [_FakeSeg("open notepad")], {}

    fake_fw = type("FakeFasterWhisper", (), {"WhisperModel": _FakeWhisperModel})()
    monkeypatch.setitem(sys.modules, "faster_whisper", fake_fw)
    monkeypatch.setenv("SUSHI_STT_MODEL", "small.en")

    import base64

    from sushi.voice import stt_worker

    payload = json.dumps(
        {
            "wav_b64": base64.b64encode(_wav_bytes()).decode("ascii"),
            "language": "en",
            "is_partial": True,
        }
    )
    fake_in = io.StringIO(payload + "\n")
    fake_out = io.StringIO()
    monkeypatch.setattr(sys, "stdin", fake_in)
    monkeypatch.setattr(sys, "stdout", fake_out)

    assert stt_worker.main([]) == 0
    assert loaded_models == [("small.en", "cpu", "int8")]
    out_doc = json.loads(fake_out.getvalue().strip())
    assert out_doc["ok"] is True
    assert out_doc["text"] == "open notepad"
    assert out_doc["is_partial"] is True
    assert out_doc["model"] == "small.en"


@pytest.mark.asyncio
async def test_vad_emits_partial_wav_and_speculative_pipeline_reconciles(
    tmp_path: Path,
) -> None:
    """Partial transcripts pre-warm observation/planner and reconcile cleanly on divergence."""
    # 1. SileroVadGate emits partial WAV callbacks mid-utterance before silence endpoint
    class _FakeVadSession:
        def run(self, _names: Any, feed: dict[str, Any]) -> list[np.ndarray]:
            chunk = feed["input"][:, 64:]
            energy = float(np.sqrt(np.mean(chunk**2)))
            prob = 0.9 if energy > 0.1 else 0.02
            return [np.array([[prob]], dtype=np.float32), feed["state"]]

    speech_blk = (np.ones(BLOCK_SAMPLES, dtype=np.float32) * 0.5 * 32767.0).astype(np.int16)
    silent_blk = np.zeros(BLOCK_SAMPLES, dtype=np.int16)
    blocks = [speech_blk] * 12 + [silent_blk] * 25
    partials_wav: list[bytes] = []

    vad = SileroVadGate(session=_FakeVadSession())
    final_wav = vad.capture_speech(
        blocks,
        on_partial_wav=partials_wav.append,
        partial_interval_blocks=5,
    )
    assert final_wav is not None
    assert len(partials_wav) >= 2

    # 2. SpeculativeVoicePipeline pre-warms and reconciles matching vs diverging transcripts
    mem = _make_memory(tmp_path)
    try:
        gate = SafetyGate(mem)
        decision = DecisionBrain(safety_gate=gate, provider=None)
        obs_calls = 0

        class _CountingObserver:
            def observe(self) -> DesktopObservation:
                nonlocal obs_calls
                obs_calls += 1
                return _make_obs()

        cancelled_count = 0
        planner_goals: list[str] = []

        class _SpeculativePlanner:
            name = "mock"
            model = "mock-planner"
            supports_vision = True

            async def stream(
                self,
                messages: Sequence[ProviderMessage],
                *,
                system_prompt: str = "",
                temperature: float = 0.1,
                max_tokens: int | None = None,
            ) -> AsyncIterator[ProviderStreamChunk]:
                del system_prompt, temperature, max_tokens
                nonlocal cancelled_count
                planner_goals.append(messages[0].content)
                try:
                    yield ProviderStreamChunk(
                        delta="click_id 1\n", provider="mock", model="mock-planner"
                    )
                    await asyncio.sleep(0.05)
                    yield ProviderStreamChunk(
                        delta='done "Finished"\n',
                        provider="mock",
                        model="mock-planner",
                        done=True,
                        telemetry=ProviderTelemetry(provider="mock", model="mock-planner"),
                    )
                except asyncio.CancelledError:
                    cancelled_count += 1
                    raise

            async def complete_json(self, *args: Any, **kwargs: Any) -> JsonCompletionResult:
                raise NotImplementedError

            async def aclose(self) -> None:
                return None

        stt_outputs = iter(["uh", "Hey Sushi click save", "Hey Sushi click save"])
        stt = OfflineSttEngine(
            config=SushiConfig(stt_model="base.en"),
            worker_transcribe_fn=lambda _wav, _lang: next(stt_outputs),
        )
        partials_seen: list[tuple[str, float]] = []
        pipeline = SpeculativeVoicePipeline(
            stt_engine=stt,
            observer=_CountingObserver(),
            decision=decision,
            planner=_SpeculativePlanner(),
            intent_confidence_threshold=0.65,
            on_partial_transcript=lambda txt, conf: partials_seen.append((txt, conf)),
        )

        # Low-confidence partial ("uh") must NOT pre-warm observer or planner
        st1 = await pipeline.process_partial_audio(_wav_bytes(2))
        assert st1.prewarmed is False
        assert obs_calls == 0
        assert len(planner_goals) == 0

        # High-confidence partial pre-warms observer + speculative planner
        st2 = await pipeline.process_partial_audio(_wav_bytes(4))
        assert st2.prewarmed is True
        assert obs_calls == 1
        assert len(planner_goals) == 1
        assert len(partials_seen) == 2

        # Final transcript matches partial -> reuses pre-warmed observation & speculative lines!
        rec_match = await pipeline.finalize_audio(_wav_bytes(6))
        assert rec_match.reused_speculative is True
        assert rec_match.observation is not None
        assert len(rec_match.speculative_commands) >= 1
        assert obs_calls == 1
        assert len(planner_goals) == 1

        # New utterance where final transcript DIVERGES from partial
        pipeline.reset()
        stt_div = iter(["Hey Sushi open notepad", "Hey Sushi open calculator instead"])
        pipeline_div = SpeculativeVoicePipeline(
            stt_engine=OfflineSttEngine(
                config=SushiConfig(stt_model="base.en"),
                worker_transcribe_fn=lambda _wav, _lang: next(stt_div),
            ),
            observer=_CountingObserver(),
            decision=decision,
            planner=_SpeculativePlanner(),
            intent_confidence_threshold=0.65,
        )
        await pipeline_div.process_partial_audio(_wav_bytes(4))
        await asyncio.sleep(0.01)  # let speculative stream enter await sleep
        rec_div = await pipeline_div.finalize_audio(_wav_bytes(6))
        assert rec_div.reused_speculative is False
        assert rec_div.diverged is True
        assert rec_div.final_text == "Hey Sushi open calculator instead"
        assert cancelled_count >= 1
    finally:
        mem.close()
