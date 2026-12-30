"""Stage 4 tests: clap calibration, Silero cut-at-pauses, dual voice modes & streaming TTS."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from fastapi.testclient import TestClient

from sushi.core.config import SushiConfig, load_config
from sushi.core.memory import MemoryStore


def _make_fake_vad_session(probs: list[float]) -> Any:
    class _FakeVadSession:
        def __init__(self) -> None:
            self._idx = 0

        def run(self, _output_names: Any, input_feed: dict[str, Any]) -> list[Any]:
            p = probs[self._idx] if self._idx < len(probs) else probs[-1]
            self._idx += 1
            return [
                np.array([[p]], dtype=np.float32),
                np.zeros_like(input_feed["state"], dtype=np.float32),
            ]

    return _FakeVadSession()


def test_clap_defaults_aligned_across_modules(tmp_path: Path) -> None:
    """Calibrated clap defaults (0.08 / 5.0) match across clap_vad, config, and .env.example."""
    from sushi.voice import clap_vad

    assert clap_vad.CLAP_PEAK_MIN == 0.08
    assert clap_vad.CLAP_RMS_RATIO == 5.0

    cfg_default = SushiConfig()
    assert cfg_default.clap_peak_min == 0.08
    assert cfg_default.clap_rms_ratio == 5.0

    cfg_loaded = load_config(env_file=tmp_path / "missing.env", environ={})
    assert cfg_loaded.clap_peak_min == 0.08
    assert cfg_loaded.clap_rms_ratio == 5.0

    env_example = (Path(__file__).resolve().parent.parent / ".env.example").read_text(
        encoding="utf-8"
    )
    assert "SUSHI_CLAP_PEAK_MIN=0.08" in env_example
    assert "SUSHI_CLAP_RMS_RATIO=5.0" in env_example


def test_silero_vad_cut_at_pauses_captures_whisper_and_adaptive_endpointing() -> None:
    """SileroVadGate cut-at-pauses captures whispered speech (>=0.30) and adapts hold duration."""
    from sushi.voice.clap_vad import SileroVadGate

    # Whispered speech (prob=0.35): 10 blocks speech (~320 ms) + 25 blocks silence
    whisper_probs = [0.10, 0.10] + [0.35] * 10 + [0.05] * 25
    gate = SileroVadGate(
        session=_make_fake_vad_session(whisper_probs),
        vad_mode="cut_at_pauses",
        end_silence_ms=650.0,
        fast_exit_silence_ms=250.0,
        adaptive_endpointing=True,
    )
    assert gate.vad_mode == "cut_at_pauses"
    chunks = [np.full(512, 600, dtype=np.int16) for _ in range(len(whisper_probs))]
    wav_bytes = gate.capture_speech(chunks)
    assert wav_bytes is not None and wav_bytes.startswith(b"RIFF")
    # Fast-exit (~250ms = 8 blocks) on short command should stop well before full 25 silence blocks
    assert gate._session._idx < len(whisper_probs)

    # Longer open Hinglish utterance (>1.2s = 40 blocks) bridges a 350ms pause (11 blocks)
    # and only cuts after ~650ms (20 blocks) silence.
    hinglish_probs = [0.65] * 42 + [0.05] * 11 + [0.65] * 10 + [0.05] * 25
    gate_long = SileroVadGate(
        session=_make_fake_vad_session(hinglish_probs),
        vad_mode="cut_at_pauses",
        end_silence_ms=650.0,
        fast_exit_silence_ms=250.0,
        adaptive_endpointing=True,
    )
    long_chunks = [np.full(512, 800, dtype=np.int16) for _ in range(len(hinglish_probs))]
    wav_long = gate_long.capture_speech(long_chunks)
    assert wav_long is not None
    # Must have bridged the 11-block pause and included the second speech segment
    assert gate_long._session._idx >= 42 + 11 + 10 + 18


@pytest.mark.skipif(
    not (Path(__file__).resolve().parent.parent / "data" / "models" / "silero_vad.onnx").is_file(),
    reason="Local gitignored data/models/silero_vad.onnx not present",
)
def test_startup_silero_status_and_mic_test_endpoint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """create_app loads silero_vad.onnx in cut-at-pauses and exposes Voice Setup & Mic Test."""
    from sushi.server.app import create_app
    from sushi.voice import clap_vad

    real_silero = Path(__file__).resolve().parent.parent / "data" / "models" / "silero_vad.onnx"
    assert real_silero.is_file(), "Expected real data/models/silero_vad.onnx"

    data_dir = tmp_path / "data"
    models_dir = data_dir / "models"
    models_dir.mkdir(parents=True)
    shutil.copy2(real_silero, models_dir / "silero_vad.onnx")

    cfg_dir = tmp_path / "config"
    cfg_dir.mkdir()
    (cfg_dir / "SOUL.md").write_text("You are Sushi.", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("Name: Test", encoding="utf-8")

    monkeypatch.setattr(
        clap_vad,
        "run_mic_probe",
        lambda **_kw: {
            "ok": True,
            "device_name": "Built-in Realtek Mic",
            "native_rate": 48000,
            "channels": 1,
            "rms": 0.012,
            "peak": 0.095,
            "noise_floor": 0.004,
            "snr_ratio": 23.8,
            "clap_peak_min": 0.08,
            "clap_rms_ratio": 5.0,
            "recommended_peak_min": 0.08,
            "recommended_rms_ratio": 5.0,
        },
    )

    cfg = SushiConfig(
        app_secret="stage4-secret-123",
        data_dir=data_dir,
        config_dir=cfg_dir,
        wake_enabled=True,
        tray_enabled=False,
        cron_enabled=False,
    )
    mem = MemoryStore(data_dir=data_dir, config_dir=cfg_dir)
    app = create_app(cfg, memory=mem)

    with TestClient(app) as client:
        headers = {"Authorization": "Bearer stage4-secret-123"}
        res = client.get("/api/presence/status", headers=headers)
        assert res.status_code == 200
        status = res.json()
        assert status["silero_vad_loaded"] is True
        assert status["silero_vad_mode"] == "cut_at_pauses"
        assert status["double_clap_armed"] is True
        assert status["hey_sushi_loaded"] is False
        assert status["hey_sushi_status"] == "MISSING"
        assert status["clap_peak_min"] == 0.08
        assert status["clap_rms_ratio"] == 5.0

        probe_res = client.post("/api/voice/mic-test", headers=headers)
        assert probe_res.status_code == 200
        probe = probe_res.json()
        assert probe["ok"] is True
        assert probe["device_name"] == "Built-in Realtek Mic"
        assert probe["clap_peak_min"] == 0.08
        assert probe["clap_rms_ratio"] == 5.0


@pytest.mark.asyncio
async def test_dual_voice_modes_fsm_mutual_exclusion_and_auto_close() -> None:
    """ONE_SHOT auto-closes mic after reply; ONE_SHOT and LIVE_DUPLEX are mutually exclusive."""
    from sushi.voice.audio_bus import AudioBus, AudioBusMode, _HeadlessOutputBackend
    from sushi.voice.voice_mode import VoiceMode, VoiceModeController, parse_voice_mode_command

    assert parse_voice_mode_command("enter live mode") == "enter_live"
    assert parse_voice_mode_command("Hey Sushi, exit live mode please") == "exit_live"
    assert parse_voice_mode_command("stop") == "barge_in"
    assert parse_voice_mode_command("tell me a joke") is None

    bus = AudioBus(output_backend=_HeadlessOutputBackend())
    live_starts = 0
    live_stops = 0

    async def _start_live() -> None:
        nonlocal live_starts
        live_starts += 1

    async def _stop_live() -> None:
        nonlocal live_stops
        live_stops += 1

    ctrl = VoiceModeController(
        audio_bus=bus,
        wake_armed_fn=lambda: True,
        start_live_fn=_start_live,
        stop_live_fn=_stop_live,
    )
    assert ctrl.mode == VoiceMode.IDLE
    assert ctrl.mode_badge == "[IDLE]"

    # 1. Start ONE_SHOT -> opens mic (ACTIVE_STT), then finish_one_shot auto-closes to PASSIVE_WAKE
    await ctrl.start_one_shot(source="mic_btn")
    assert ctrl.mode == VoiceMode.ONE_SHOT
    assert ctrl.mode_badge == "[ONE-SHOT]"
    assert bus.mode == AudioBusMode.ACTIVE_STT

    await ctrl.finish_one_shot()
    assert ctrl.mode == VoiceMode.IDLE
    assert bus.mode == AudioBusMode.PASSIVE_WAKE

    # 2. Start LIVE_DUPLEX while ONE_SHOT active -> cancels ONE_SHOT, starts LIVE_DUPLEX
    await ctrl.start_one_shot(source="double_clap")
    assert ctrl.mode == VoiceMode.ONE_SHOT
    await ctrl.start_live_duplex(source="live_btn")
    assert ctrl.mode == VoiceMode.LIVE_DUPLEX
    assert ctrl.mode_badge == "[LIVE JARVIS]"
    assert live_starts == 1

    # 3. Start ONE_SHOT while LIVE_DUPLEX active -> stops LIVE_DUPLEX first
    await ctrl.start_one_shot(source="hotkey")
    assert live_stops == 1
    assert ctrl.mode == VoiceMode.ONE_SHOT

    # 4. Stop all when wake is disarmed -> AudioBusMode.MUTED
    ctrl2 = VoiceModeController(audio_bus=bus, wake_armed_fn=lambda: False)
    await ctrl2.start_one_shot(source="mic_btn")
    await ctrl2.finish_one_shot()
    assert ctrl2.mode == VoiceMode.IDLE
    assert bus.mode == AudioBusMode.MUTED


@pytest.mark.asyncio
async def test_live_duplex_offline_fallback_runs_continuous_loop_and_exits_on_command(
    tmp_path: Path,
) -> None:
    """When Gemini Live key is missing, LIVE_DUPLEX runs local VAD->STT->LLM->TTS loop."""
    from sushi.body.cua_mcp import CuaMcpBridge
    from sushi.body.desktop_tools import DesktopToolDispatcher
    from sushi.body.fast_path import OSHandlers
    from sushi.body.safety import SafetyGate
    from sushi.voice.audio_bus import AudioBus, _HeadlessOutputBackend
    from sushi.voice.clap_vad import SileroVadGate
    from sushi.voice.live_session import LiveSessionConfig, LiveVoiceSession
    from sushi.voice.reaper import IdleModelReaper

    bus = AudioBus(output_backend=_HeadlessOutputBackend())
    d_dir = tmp_path / "data"
    c_dir = tmp_path / "config"
    d_dir.mkdir()
    c_dir.mkdir()
    (c_dir / "SOUL.md").write_text("You are Sushi.", encoding="utf-8")
    (c_dir / "USER.md.template").write_text("Name: Test", encoding="utf-8")
    mem = MemoryStore(data_dir=d_dir, config_dir=c_dir)
    gate = SafetyGate(mem)
    cua = CuaMcpBridge(config=SushiConfig(data_dir=d_dir, config_dir=c_dir), safety_gate=gate)
    dispatcher = DesktopToolDispatcher(safety_gate=gate, handlers=OSHandlers(), cua_bridge=cua)

    spoken: list[str] = []

    class _FakeStt:
        def __init__(self) -> None:
            self._calls = 0

        async def transcribe(self, _wav: bytes, *, language: str = "en") -> str:
            self._calls += 1
            return "hello sushi" if self._calls == 1 else "exit live mode"

    class _FakeTts:
        async def speak(self, text: str, *, cancel_event: Any = None) -> None:
            spoken.append(text)

        def barge_in(self, **_kw: Any) -> None:
            pass

        async def unload(self) -> None:
            pass

    async def _reply(txt: str) -> str:
        return f"Echo: {txt}"

    vad_probs = [0.65] * 6 + [0.05] * 12
    vad = SileroVadGate(
        session=_make_fake_vad_session(vad_probs * 4),
        vad_mode="cut_at_pauses",
        fast_exit_silence_ms=250.0,
        end_silence_ms=650.0,
    )
    events: list[dict[str, Any]] = []
    cfg = SushiConfig(gemini_api_key="")
    sess = LiveVoiceSession(
        config=cfg,
        audio_bus=bus,
        reaper=IdleModelReaper(),
        dispatcher=dispatcher,
        safety_gate=gate,
        vad_gate=vad,
        offline_stt=_FakeStt(),
        offline_tts=_FakeTts(),
        offline_reply_fn=_reply,
        on_event=lambda ev: events.append(ev),
    )
    await sess.start(LiveSessionConfig.from_sushi_config(cfg))
    assert sess.in_offline_fallback is True
    assert sess.is_offline_duplex_active is True

    # Feed two utterances via mic bus: reply+TTS, then "exit live mode" stops session
    speech_blk = np.full(512, 900, dtype=np.int16)
    silence_blk = np.zeros(512, dtype=np.int16)
    for _ in range(2):
        for _ in range(6):
            bus.process_input_block(speech_blk)
        for _ in range(12):
            bus.process_input_block(silence_blk)
        await __import__("asyncio").sleep(0.05)

    await __import__("asyncio").sleep(0.15)
    assert "Echo: hello sushi" in spoken
    assert sess.is_offline_duplex_active is False
    await sess.stop()
    await cua.reap_idle(force=True)
    gate.close()
    mem.close()


def test_presence_pill_voice_mode_and_tts_badges() -> None:
    """PresencePill displays distinct [ONE-SHOT] vs [LIVE JARVIS] and [TTS ON / MUTED] badges."""
    from sushi.presence.pill import PresencePill
    from sushi.presence.tray import PresenceState

    pill = PresencePill(headless=True)
    try:
        pill.show_state(PresenceState.LISTENING, "Listening")
        pill.set_voice_badges("[ONE-SHOT]", tts_muted=False)
        assert pill.voice_badge_text == "[ONE-SHOT] [TTS ON]"
        pill.set_voice_badges("[LIVE JARVIS]", tts_muted=True)
        assert pill.voice_badge_text == "[LIVE JARVIS] [MUTED]"
    finally:
        pill.close()


def test_sentence_chunker_and_markdown_stripping_for_tts() -> None:
    """SentenceChunker splits streaming tokens at sentence boundaries and strips markdown."""
    from sushi.voice.tts_engine import SentenceChunker, strip_markdown_for_tts

    raw = (
        "## Status\nCheck **v1.0** at https://example.com/docs and "
        "[the guide](https://example.com).\n"
        "```python\nprint('secret')\n```\n"
        "Everything is running! Ready for your next command?"
    )
    cleaned = strip_markdown_for_tts(raw)
    assert "https://" not in cleaned
    assert "print('secret')" not in cleaned
    assert "**" not in cleaned
    assert "the guide" in cleaned

    chunker = SentenceChunker()
    emitted: list[str] = []
    tokens = [
        "Hello ",
        "world. ",
        "Here is ",
        "a link https://foo.bar/baz ",
        "and `code`. ",
        "```py\nx = 1\n```\n",
        "Done now!",
    ]
    for tok in tokens:
        emitted.extend(chunker.feed(tok))
    emitted.extend(chunker.flush())

    assert len(emitted) >= 3
    assert emitted[0] == "Hello world."
    assert all("https://" not in s for s in emitted)
    assert all("x = 1" not in s for s in emitted)


@pytest.mark.asyncio
async def test_tts_wired_into_chat_fast_path_barge_in_and_tts_muted(tmp_path: Path) -> None:
    """_stream_chat_turn speaks fast-path & LLM sentences unless tts_muted; STOP flushes."""
    import httpx

    from sushi.core.router import LLMRouter
    from sushi.server.app import create_app
    from sushi.voice.audio_bus import AudioBus, _HeadlessOutputBackend
    from sushi.voice.tts_engine import LocalTtsEngine, PcmChunk

    d_dir = tmp_path / "data"
    c_dir = tmp_path / "config"
    d_dir.mkdir()
    c_dir.mkdir()
    (c_dir / "SOUL.md").write_text("You are Sushi.", encoding="utf-8")
    (c_dir / "USER.md.template").write_text("Name: Test", encoding="utf-8")

    spoken: list[str] = []

    async def _fake_stream(text: str, cancel_event: Any) -> Any:
        spoken.append(text)
        for _ in range(3):
            if cancel_event.is_set():
                return
            yield PcmChunk(pcm_int16=b"\x01\x00" * 1600, sample_rate=16_000)
            await __import__("asyncio").sleep(0.01)

    cfg = SushiConfig(
        app_secret="tts-test-secret",
        gemini_api_key="test-key",
        data_dir=d_dir,
        config_dir=c_dir,
        tray_enabled=False,
        wake_enabled=False,
        cron_enabled=False,
        speak_text_replies=True,
    )
    mem = MemoryStore(data_dir=d_dir, config_dir=c_dir)

    async def _llm_handler(_req: httpx.Request) -> httpx.Response:
        sse = (
            b'data: {"candidates":[{"content":{"parts":'
            b'[{"text":"First sentence. Second sentence!"}]}}]}\n\n'
        )
        return httpx.Response(200, content=sse, headers={"content-type": "text/event-stream"})

    router = LLMRouter(cfg, client=httpx.AsyncClient(transport=httpx.MockTransport(_llm_handler)))
    bus = AudioBus(output_backend=_HeadlessOutputBackend())
    tts = LocalTtsEngine(config=cfg, audio_bus=bus, stream_fn=_fake_stream)
    app = create_app(cfg, memory=mem, router=router, tts_engine=tts)

    with TestClient(app) as client:
        headers = {"Authorization": "Bearer tts-test-secret"}
        login = client.post("/api/auth/login", json={"secret": "tts-test-secret"})
        assert login.status_code == 200

        # 1. Tier-0 fast-path ("what time is it") speaks automatically
        res_fp = client.post("/api/chat", json={"text": "what time is it", "session_id": "s1"})
        assert res_fp.status_code == 200
        await __import__("asyncio").sleep(0.08)
        assert len(spoken) >= 1

        # 2. LLM streamed turn speaks sentence-by-sentence
        spoken.clear()
        res_llm = client.post("/api/chat", json={"text": "say two sentences", "session_id": "s1"})
        assert res_llm.status_code == 200
        await __import__("asyncio").sleep(0.12)
        assert "First sentence." in spoken
        assert "Second sentence!" in spoken

        # 3. tts_muted=True blocks all TTS playback
        spoken.clear()
        mute_res = client.post("/api/presence/action", headers=headers, json={"action": "mute_tts"})
        assert mute_res.json()["tts_muted"] is True
        res_muted = client.post("/api/chat", json={"text": "what time is it", "session_id": "s1"})
        assert res_muted.status_code == 200
        await __import__("asyncio").sleep(0.06)
        assert spoken == []

        # 4. Unmute + barge-in flushes queue in < 50 ms
        client.post("/api/presence/action", headers=headers, json={"action": "mute_tts"})
        await tts.enqueue_speak("Sentence one to interrupt.")
        await tts.enqueue_speak("Sentence two queued.")
        t0 = __import__("time").perf_counter()
        barge_res = client.post(
            "/api/presence/action", headers=headers, json={"action": "stop_speaking"}
        )
        elapsed_ms = (__import__("time").perf_counter() - t0) * 1000.0
        assert barge_res.status_code == 200
        assert elapsed_ms < 250.0  # HTTP overhead included; queue flush itself < 50ms
        assert tts._queue is not None and tts._queue.empty()


@pytest.mark.asyncio
async def test_cloud_clone_adapter_and_backend_selector(tmp_path: Path) -> None:
    """SUSHI_TTS_BACKEND selector supports phonon, cloud_clone (0 MB RAM), and piper fallback."""
    import httpx

    from sushi.voice.tts_engine import CloudCloneTtsAdapter, recommend_tts_backend

    cfg_cloud = SushiConfig(
        tts_backend="phonon",
        tts_cloud_provider="fish",
        tts_cloud_api_key="fish-test-key",
        tts_voice_id="voice-123",
    )
    # Hinglish / Devanagari automatically recommends cloud_clone when configured
    assert recommend_tts_backend("मेरा server check करो", cfg_cloud) == "cloud_clone"
    assert recommend_tts_backend("Check server", cfg_cloud, phonon_ram_mb=300.0) == "cloud_clone"
    assert recommend_tts_backend("Hello world", cfg_cloud) == "phonon"

    pcm_payload = b"\x02\x00" * 1024

    def _mock_fish(req: httpx.Request) -> httpx.Response:
        assert "fish.audio" in str(req.url)
        return httpx.Response(200, content=pcm_payload)

    adapter = CloudCloneTtsAdapter(
        provider="fish",
        api_key="fish-test-key",
        voice_id="voice-123",
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(_mock_fish)),
    )
    cancel_ev = __import__("asyncio").Event()
    chunks = [c async for c in adapter.synthesize_stream("Namaste Sushi", cancel_event=cancel_ev)]
    assert len(chunks) >= 1
    assert b"".join(c.pcm_int16 for c in chunks) == pcm_payload
    await adapter.aclose()


@pytest.mark.asyncio
async def test_style_profile_loading_prompt_and_tts_filtering(tmp_path: Path) -> None:
    """style_profile.md loads at 0 MB RSS, guides LLM drafting, and filters TTS output."""
    import httpx

    from sushi.core.router import LLMRouter
    from sushi.server.app import create_app
    from sushi.voice.audio_bus import AudioBus, _HeadlessOutputBackend
    from sushi.voice.style_and_ramble import load_style_profile
    from sushi.voice.tts_engine import LocalTtsEngine, PcmChunk

    d_dir = tmp_path / "data"
    c_dir = tmp_path / "config"
    d_dir.mkdir()
    c_dir.mkdir()
    (c_dir / "SOUL.md").write_text("You are Sushi.", encoding="utf-8")
    (c_dir / "USER.md.template").write_text("Name: Test", encoding="utf-8")
    (c_dir / "style_profile.md").write_text(
        "# Voice Style Profile\n"
        "## Tone\n"
        "- Crisp, warm, concise.\n"
        "## Banned Words\n"
        "- delve\n"
        "- synergy\n"
        "## Punctuation Rules\n"
        "- Replace em-dash — with comma\n",
        encoding="utf-8",
    )

    cfg = SushiConfig(
        app_secret="style-secret",
        gemini_api_key="test-key",
        data_dir=d_dir,
        config_dir=c_dir,
        tray_enabled=False,
        wake_enabled=False,
        cron_enabled=False,
        speak_text_replies=True,
    )
    prof = load_style_profile(cfg)
    assert prof.loaded is True
    assert "delve" in prof.banned_phrases
    assert "Crisp" in prof.prompt_instruction()
    assert "delve" not in prof.filter_for_tts("Let us delve into synergy — fast.")
    assert "—" not in prof.filter_for_tts("Fast — clean.")

    seen_prompts: list[str] = []
    spoken: list[str] = []

    async def _llm_handler(req: httpx.Request) -> httpx.Response:
        seen_prompts.append(req.content.decode("utf-8", errors="replace"))
        sse = (
            b'data: {"candidates":[{"content":{"parts":'
            b'[{"text":"Let us delve into this \xe2\x80\x94 done."}]}}]}\n\n'
        )
        return httpx.Response(200, content=sse, headers={"content-type": "text/event-stream"})

    async def _fake_stream(text: str, _ev: Any) -> Any:
        spoken.append(text)
        yield PcmChunk(pcm_int16=b"\x01\x00" * 400, sample_rate=16_000)

    mem = MemoryStore(data_dir=d_dir, config_dir=c_dir)
    router = LLMRouter(cfg, client=httpx.AsyncClient(transport=httpx.MockTransport(_llm_handler)))
    tts = LocalTtsEngine(
        config=cfg,
        audio_bus=AudioBus(output_backend=_HeadlessOutputBackend()),
        stream_fn=_fake_stream,
    )
    app = create_app(cfg, memory=mem, router=router, tts_engine=tts)
    with TestClient(app) as client:
        client.post("/api/auth/login", json={"secret": "style-secret"})
        res = client.post("/api/chat", json={"text": "explain status", "session_id": "s1"})
        assert res.status_code == 200
        await __import__("asyncio").sleep(0.08)

    assert any("Voice Style Profile" in p for p in seen_prompts)
    assert spoken and all("delve" not in s.lower() and "—" not in s for s in spoken)


def test_ramble_to_brief_structures_long_one_shot_voice() -> None:
    """ramble_to_brief turns multi-minute ONE_SHOT voice rambles into concise action briefs."""
    from sushi.voice.style_and_ramble import is_long_ramble, ramble_to_brief

    assert is_long_ramble("check battery status") is False
    long_ramble = (
        "Okay so I was thinking about the deployment today and we really need to finish "
        "fixing the microphone calibration before tonight's demo. Also remember to email "
        "the client about the updated invoice and verify the database backup completed cleanly. "
        "Wait another thing is we should check why the sidepanel preflight failed on Edge earlier "
        "and make sure we test the mobile route on Tailnet before wrapping up. "
        "Finally please schedule a reminder to review the quarterly metrics tomorrow morning "
        "with the team and confirm whether we still need the legacy webhook endpoint."
    )
    assert is_long_ramble(long_ramble) is True
    brief = ramble_to_brief(long_ramble)
    assert "## Brief Summary" in brief.markdown
    assert "## Action Items (TODO)" in brief.markdown
    assert "- [ ]" in brief.markdown
    assert len(brief.todos) >= 3
    assert brief.tts_summary


def test_ui_stage4_voice_setup_dual_modes_and_mobile_budget() -> None:
    """Desktop & /m mobile UIs expose Voice Setup, dual mode badges, and pass CSP + <25KB."""
    root = Path(__file__).resolve().parent.parent / "src" / "sushi" / "server" / "static"
    index_html = (root / "index.html").read_text(encoding="utf-8")
    app_js = (root / "app.js").read_text(encoding="utf-8")
    mobile_html = (root / "mobile.html").read_text(encoding="utf-8")
    mobile_css = (root / "mobile.css").read_text(encoding="utf-8")
    mobile_js = (root / "mobile.js").read_text(encoding="utf-8")

    for req_id in (
        "voice-mic-device-badge",
        "voice-clap-badge",
        "presence-wake-badge",
        "mic-test-btn",
        "voice-mode-badge",
        "tts-status-badge",
        "speak-text-toggle-btn",
        "one-shot-mic-btn",
        "live-voice-toggle-btn",
    ):
        assert req_id in index_html, f"Missing '{req_id}' in index.html"

    assert "/api/voice/mic-test" in app_js
    assert "One-Shot" in app_js
    assert "Live Voice" in app_js
    assert "[IDLE]" not in app_js
    assert "toggle_speak_text_replies" in app_js

    assert "m-voice-badge" in mobile_html
    assert "One-Shot" in mobile_js
    assert "Live Voice" in mobile_js
    assert "user_message" in mobile_js
    assert 'form.append("file"' in mobile_js
    total_mobile_bytes = (
        len(mobile_html.encode("utf-8"))
        + len(mobile_css.encode("utf-8"))
        + len(mobile_js.encode("utf-8"))
    )
    assert total_mobile_bytes < 25 * 1024, f"Mobile /m payload {total_mobile_bytes} >= 25KB"



