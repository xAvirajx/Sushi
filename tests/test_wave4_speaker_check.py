"""TDD tests for Phase 8 (#15): local pure-NumPy speaker verification in wakeword & AudioBus."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

import numpy as np

SAMPLE_RATE = 16_000


def _synth_voice(
    *,
    f0_hz: float,
    harmonics: tuple[tuple[int, float], ...],
    duration_s: float = 0.8,
    gain: float = 0.5,
) -> bytes:
    """Synthesize a deterministic harmonic vocal-like PCM16 signal."""
    n = int(SAMPLE_RATE * duration_s)
    t = np.arange(n, dtype=np.float32) / SAMPLE_RATE
    sig = np.zeros(n, dtype=np.float32)
    for mult, amp in harmonics:
        sig += amp * np.sin(2.0 * math.pi * (f0_hz * mult) * t)
    max_abs = float(np.max(np.abs(sig))) or 1.0
    sig = (sig / max_abs) * gain
    return (sig * 32767.0).astype(np.int16).tobytes()


def _owner_pcm(duration_s: float = 0.8, gain: float = 0.5) -> bytes:
    return _synth_voice(
        f0_hz=145.0,
        harmonics=((1, 1.0), (2, 0.7), (3, 0.45), (5, 0.25), (8, 0.15)),
        duration_s=duration_s,
        gain=gain,
    )


def _imposter_pcm(duration_s: float = 0.8, gain: float = 0.5) -> bytes:
    return _synth_voice(
        f0_hz=310.0,
        harmonics=((1, 0.3), (4, 0.9), (7, 0.8), (11, 0.75), (14, 0.6)),
        duration_s=duration_s,
        gain=gain,
    )


class _AlwaysWakeClassifier:
    """Stub ONNX classifier session that always outputs a high wake score."""

    def get_inputs(self) -> list[Any]:
        return []

    def run(self, output_names: Any, input_feed: dict[str, Any]) -> list[np.ndarray]:
        return [np.array([[0.95]], dtype=np.float32)]


def test_speaker_verifier_disabled_or_unenrolled_allows_wake(tmp_path: Path) -> None:
    """Opt-in invariant: unconfigured or disabled verifier never blocks legitimate wakes."""
    from sushi.voice.speaker_profile import SpeakerProfileVerifier

    verifier = SpeakerProfileVerifier(profile_path=tmp_path / "speaker.json")
    res = verifier.verify(_owner_pcm())
    assert res.verified is True
    assert res.enabled is False
    assert res.enrolled is False

    verifier.enroll([_owner_pcm()])
    res_still_off = verifier.verify(_imposter_pcm())
    assert res_still_off.enrolled is True
    assert res_still_off.enabled is False
    assert res_still_off.verified is True


def test_speaker_verifier_enforces_voiceprint_and_rejects_imposter_or_silence(
    tmp_path: Path,
) -> None:
    """When enrolled and enabled, matching voice passes while imposter/silence fail closed."""
    from sushi.voice.speaker_profile import SpeakerProfileVerifier

    profile_path = tmp_path / "speaker.json"
    verifier = SpeakerProfileVerifier(profile_path=profile_path, threshold=0.82)
    meta = verifier.enroll([_owner_pcm(gain=0.45), _owner_pcm(gain=0.7)], label="Owner")
    assert meta["enrolled"] is True
    assert meta["label"] == "Owner"
    assert profile_path.is_file()

    # Must NOT store raw PCM audio on disk (only numeric embedding vector)
    saved = json.loads(profile_path.read_text(encoding="utf-8"))
    assert "embedding" in saved
    assert isinstance(saved["embedding"], list)
    assert "pcm" not in saved

    verifier.set_enabled(True)
    assert verifier.is_enforced is True

    # Volume-invariant match for owner voice
    ok_res = verifier.verify(_owner_pcm(gain=0.18))
    assert ok_res.verified is True
    assert ok_res.score >= 0.82

    # Different speaker spectral profile rejected
    bad_res = verifier.verify(_imposter_pcm())
    assert bad_res.verified is False
    assert bad_res.score < 0.82

    # Silence and truncated PCM fail closed
    silence = np.zeros(int(SAMPLE_RATE * 0.5), dtype=np.int16).tobytes()
    assert verifier.verify(silence).verified is False
    assert verifier.verify(b"\x00\x00" * 50).verified is False

    # Persists across reload
    reloaded = SpeakerProfileVerifier(profile_path=profile_path)
    assert reloaded.is_enforced is True
    assert reloaded.verify(_owner_pcm()).verified is True
    assert reloaded.verify(_imposter_pcm()).verified is False


def test_speaker_verifier_rejects_corrupted_profile_file(tmp_path: Path) -> None:
    """Corrupted/NaN profile files must fail gracefully and never crash."""
    from sushi.voice.speaker_profile import SpeakerProfileVerifier

    bad_file = tmp_path / "speaker.json"
    bad_file.write_text(
        json.dumps({"enabled": True, "threshold": 0.8, "embedding": [float("nan")] * 32}),
        encoding="utf-8",
    )
    verifier = SpeakerProfileVerifier(profile_path=bad_file)
    assert verifier.is_enrolled is False
    assert verifier.is_enforced is False


def test_wakeword_engine_suppresses_imposter_wake_and_allows_owner(tmp_path: Path) -> None:
    """WakeWordEngine checks enrolled speaker voiceprint before emitting WakeDetection."""
    from sushi.voice.speaker_profile import SpeakerProfileVerifier
    from sushi.voice.wakeword import WakeWordEngine

    now = [100.0]
    verifier = SpeakerProfileVerifier(profile_path=tmp_path / "speaker.json", threshold=0.82)
    verifier.enroll([_owner_pcm()])
    verifier.set_enabled(True)

    engine = WakeWordEngine(
        classifier_session=_AlwaysWakeClassifier(),
        threshold=0.5,
        cooldown_s=2.0,
        speaker_verifier=verifier,
        clock=lambda: now[0],
    )

    # Imposter audio crosses classifier threshold but is rejected by speaker check
    assert engine.process_speech_pcm(_imposter_pcm(duration_s=0.4)) is None
    assert engine.last_speaker_check is not None
    assert engine.last_speaker_check.verified is False
    assert engine.wakeword_status()["speaker_check"]["enforced"] is True

    # Reset buffer and feed owner speech -> detection emitted (imposter didn't eat cooldown)
    engine.reset()
    now[0] = 100.2
    det = engine.process_speech_pcm(_owner_pcm(duration_s=0.4))
    assert det is not None
    assert det.keyword == "hey_sushi"
    assert engine.last_speaker_check.verified is True


def test_audio_bus_verifies_wake_and_commands_and_emits_rejection(tmp_path: Path) -> None:
    """AudioBus gates wake callbacks and exposes verify_command_pcm with rejection callback."""
    from sushi.voice.audio_bus import AudioBus, _HeadlessOutputBackend
    from sushi.voice.speaker_profile import SpeakerCheckResult, SpeakerProfileVerifier
    from sushi.voice.wakeword import WakeWordEngine

    verifier = SpeakerProfileVerifier(profile_path=tmp_path / "speaker.json", threshold=0.82)
    verifier.enroll([_owner_pcm()])
    verifier.set_enabled(True)

    wakes: list[Any] = []
    rejected: list[SpeakerCheckResult] = []
    engine = WakeWordEngine(
        classifier_session=_AlwaysWakeClassifier(),
        threshold=0.5,
        cooldown_s=0.0,
    )
    bus = AudioBus(
        wake_engine=engine,
        output_backend=_HeadlessOutputBackend(),
        speaker_verifier=verifier,
        on_wake_word=wakes.append,
        on_speaker_rejected=rejected.append,
        rms_gate=0.0,
    )

    assert bus.verify_command_pcm(_imposter_pcm()).verified is False
    assert bus.verify_command_pcm(_owner_pcm()).verified is True

    # Feed imposter 512-sample blocks (~0.4s)
    imposter_arr = np.frombuffer(_imposter_pcm(duration_s=0.4), dtype=np.int16)
    for i in range(0, len(imposter_arr) - 511, 512):
        bus.process_input_block(imposter_arr[i : i + 512])
    assert bus.wait_wake_idle(timeout_s=2.0)
    assert len(wakes) == 0
    assert len(rejected) >= 1
    assert rejected[0].verified is False

    # Clear bus rolling buffer by feeding clean owner audio long enough to dominate window
    owner_arr = np.frombuffer(_owner_pcm(duration_s=1.8), dtype=np.int16)
    for i in range(0, len(owner_arr) - 511, 512):
        bus.process_input_block(owner_arr[i : i + 512])
    assert bus.wait_wake_idle(timeout_s=2.0)
    assert len(wakes) >= 1


def test_speaker_verifier_clear_removes_profile(tmp_path: Path) -> None:
    """clear() removes the persisted file and disables enforcement."""
    from sushi.voice.speaker_profile import SpeakerProfileVerifier

    path = tmp_path / "speaker.json"
    verifier = SpeakerProfileVerifier(profile_path=path)
    verifier.enroll([_owner_pcm()])
    verifier.set_enabled(True)
    assert verifier.clear() is True
    assert not path.exists()
    assert verifier.is_enrolled is False
    assert verifier.is_enforced is False
