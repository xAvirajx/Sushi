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
from sushi.voice.style_and_ramble import (
    RambleBrief,
    StyleProfile,
    is_long_ramble,
    load_style_profile,
    ramble_to_brief,
)
from sushi.voice.tts_engine import (
    CloudCloneTtsAdapter,
    LocalTtsEngine,
    PcmChunk,
    SentenceChunker,
    TtsBackend,
    recommend_tts_backend,
    strip_markdown_for_tts,
)
from sushi.voice.voice_mode import VoiceMode, VoiceModeController, parse_voice_mode_command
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
    "CloudCloneTtsAdapter",
    "DictationResult",
    "DoubleClapDetector",
    "IdleModelReaper",
    "LocalTtsEngine",
    "OfflineSttEngine",
    "PcmChunk",
    "RambleBrief",
    "SentenceChunker",
    "SileroVadGate",
    "SpeechWorkerError",
    "SpeechWorkerKind",
    "StyleProfile",
    "TtsBackend",
    "VoiceBackendError",
    "VoiceMode",
    "VoiceModeController",
    "VoiceWakeWorker",
    "WakeDetection",
    "WakeEvent",
    "WakeWordEngine",
    "WisprBridge",
    "is_long_ramble",
    "load_style_profile",
    "parse_voice_mode_command",
    "pcm_to_wav_bytes",
    "ramble_to_brief",
    "recommend_tts_backend",
    "run_mic_diagnostic",
    "send_hotkey",
    "strip_markdown_for_tts",
    "transcribe_groq_wav",
]
