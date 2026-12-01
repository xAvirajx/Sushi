"""Hands-free audio wake, Silero VAD ONNX, and Wispr/Groq dictation bridge."""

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
from sushi.voice.wispr_bridge import (
    DictationResult,
    VoiceBackendError,
    WisprBridge,
    send_hotkey,
    transcribe_groq_wav,
)

__all__ = [
    "AudioDeviceUnavailableError",
    "BlockTelemetry",
    "DictationResult",
    "DoubleClapDetector",
    "SileroVadGate",
    "VoiceBackendError",
    "VoiceWakeWorker",
    "WakeEvent",
    "WisprBridge",
    "pcm_to_wav_bytes",
    "run_mic_diagnostic",
    "send_hotkey",
    "transcribe_groq_wav",
]
