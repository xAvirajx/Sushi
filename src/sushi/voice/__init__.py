"""Hands-free audio wake, Silero VAD ONNX, and Wispr/Groq dictation bridge."""

from sushi.voice.clap_vad import (
    AudioDeviceUnavailableError,
    DoubleClapDetector,
    SileroVadGate,
    WakeEvent,
    pcm_to_wav_bytes,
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
    "DictationResult",
    "DoubleClapDetector",
    "SileroVadGate",
    "VoiceBackendError",
    "WakeEvent",
    "WisprBridge",
    "pcm_to_wav_bytes",
    "send_hotkey",
    "transcribe_groq_wav",
]
