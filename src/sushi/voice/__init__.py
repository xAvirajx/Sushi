"""Hands-free audio wake, AudioBus, ONNX WakeWord, and offline STT/TTS engines."""

from sushi.voice.audio_bus import AudioBus, AudioBusMode, BargeInEvent
from sushi.voice.clap_vad import (
    AudioDeviceUnavailableError,
    BlockTelemetry,
    DoubleClapDetector,
    SileroVadGate,
    VoiceWakeWorker,
    WakeEvent,
    pcm_to_wav_bytes,
    run_mic_diagnostic,
)
from sushi.voice.reaper import IdleModelReaper, SpeechWorkerKind
from sushi.voice.stt_engine import OfflineSttEngine, SpeechWorkerError
from sushi.voice.tts_engine import LocalTtsEngine, PcmChunk, TtsBackend
from sushi.voice.wakeword import WakeDetection, WakeWordEngine
from sushi.voice.wispr_bridge import (
    DictationResult,
    VoiceBackendError,
    WisprBridge,
    send_hotkey,
    transcribe_groq_wav,
)

__all__ = [
    "AudioBus",
    "AudioBusMode",
    "AudioDeviceUnavailableError",
    "BargeInEvent",
    "BlockTelemetry",
    "DictationResult",
    "DoubleClapDetector",
    "IdleModelReaper",
    "LocalTtsEngine",
    "OfflineSttEngine",
    "PcmChunk",
    "SileroVadGate",
    "SpeechWorkerError",
    "SpeechWorkerKind",
    "TtsBackend",
    "VoiceBackendError",
    "VoiceWakeWorker",
    "WakeDetection",
    "WakeEvent",
    "WakeWordEngine",
    "WisprBridge",
    "pcm_to_wav_bytes",
    "run_mic_diagnostic",
    "send_hotkey",
    "transcribe_groq_wav",
]
