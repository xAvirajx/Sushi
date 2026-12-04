"""Targeted Phase 8 tests for presence Win32/IPC, AudioBus, Reaper, and STT/TTS workers."""

from __future__ import annotations

import asyncio
import base64
import io
import json
import sys
import types
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import numpy as np
import pytest

from sushi.core.config import SushiConfig
from sushi.presence.dpi_and_dll import (
    OrtShadowingError,
    init_dpi_and_ort_dll_guard,
    init_per_monitor_dpi_v2,
    register_ort_dll_directories,
    validate_ort_dll_path,
)
from sushi.presence.ipc_client import LoopbackIpcClient
from sushi.presence.pill import PresencePill, _parse_hotkey, _Win32PillBackend
from sushi.presence.red_modal import NativeRedModal, _Win32RedModalBackend
from sushi.presence.tray import PresenceState, TrayController, _Win32TrayBackend
from sushi.voice.audio_bus import AudioBus, _HeadlessOutputBackend, _MiniaudioOutputBackend
from sushi.voice.clap_vad import BLOCK_SAMPLES, SAMPLE_RATE
from sushi.voice.reaper import IdleModelReaper, SpeechWorkerKind, reap_all_active_speech_workers
from sushi.voice.stt_engine import OfflineSttEngine, SpeechWorkerError
from sushi.voice.tts_engine import LocalTtsEngine, PcmChunk
from sushi.voice.wakeword import WAKE_FRAME_SAMPLES, WakeWordEngine


async def test_loopback_ipc_client_roundtrip_and_non_loopback_reject() -> None:
    """LoopbackIpcClient rejects non-loopback URLs and sends Bearer auth headers."""
    with pytest.raises(ValueError, match="loopback"):
        LoopbackIpcClient(app_secret="sec", base_url="https://remote.example.com")

    seen: list[tuple[str, str, str]] = []

    def _handler(req: httpx.Request) -> httpx.Response:
        seen.append((req.method, req.url.path, req.headers.get("authorization", "")))
        if req.url.path == "/api/presence/status":
            return httpx.Response(200, json={"state": "idle"})
        if req.url.path == "/api/presence/action":
            return httpx.Response(200, json={"ok": True})
        if req.url.path == "/api/presence/pair/create":
            return httpx.Response(200, json={"code": "123456"})
        if req.url.path == "/api/presence/pair/claim":
            return httpx.Response(200, json={"secret": "sec"})
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as http_client:
        client = LoopbackIpcClient(
            app_secret="my-secret",
            base_url="http://127.0.0.1:8090",
            http_client=http_client,
        )
        assert "secret='***'" in repr(client)
        assert (await client.get_status())["state"] == "idle"
        assert (await client.send_action("pill_command", text="time"))["ok"] is True
        assert (await client.create_pairing_code())["code"] == "123456"
        assert (await client.claim_pairing_code("123456"))["secret"] == "sec"
        await client.aclose()

    owned = LoopbackIpcClient(app_secret="")
    assert owned._auth_headers() == {}
    await owned.aclose()
    assert seen[0] == ("GET", "/api/presence/status", "Bearer my-secret")


def test_dpi_and_dll_guard_branches(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """DPI init, ORT DLL directory registration, and shadowing checks handle Win32/non-Win32."""
    scripts_dir = tmp_path / "Scripts"
    capi_dir = tmp_path / "Lib" / "site-packages" / "onnxruntime" / "capi"
    scripts_dir.mkdir(parents=True)
    capi_dir.mkdir(parents=True)

    assert init_per_monitor_dpi_v2(is_windows=False) is False
    assert init_per_monitor_dpi_v2(is_windows=True, set_dpi_fn=lambda ctx: ctx == -4) is True
    assert register_ort_dll_directories(is_windows=False) == []

    added: list[str] = []
    dirs = register_ort_dll_directories(
        is_windows=True,
        prefix_dir=tmp_path,
        add_dll_dir_fn=lambda d: added.append(d) or object(),
    )
    assert len(dirs) >= 2

    def _raising_add(_d: str) -> Any:
        raise OSError("denied")

    assert (
        register_ort_dll_directories(
            is_windows=True, prefix_dir=tmp_path, add_dll_dir_fn=_raising_add
        )
        == []
    )

    with monkeypatch.context() as mp:
        mp.setattr(
            "sushi.presence.dpi_and_dll._IS_WIN", True
        )
        fake_u32 = SimpleNamespace(
            SetProcessDpiAwarenessContext=SimpleNamespace(
                argtypes=None, restype=None, __call__=lambda *_a: 1
            )
        )
        fake_u32.SetProcessDpiAwarenessContext = lambda _c: 1  # type: ignore[assignment]
        fake_k32 = SimpleNamespace(
            GetModuleHandleW=lambda _n: 123,
            GetModuleFileNameW=lambda _h, buf, _n: setattr(
                buf, "value", str(capi_dir / "onnxruntime.dll")
            )
            or 20,
        )
        mp.setattr(
            "sushi.presence.dpi_and_dll.ctypes.windll",
            SimpleNamespace(user32=fake_u32, kernel32=fake_k32),
            raising=False,
        )
        assert init_per_monitor_dpi_v2(is_windows=True) is True
        report = init_dpi_and_ort_dll_guard(
            is_windows=True,
            prefix_dir=tmp_path,
            add_dll_dir_fn=lambda _d: object(),
        )
        assert report.dpi_aware is True

    with pytest.raises(OrtShadowingError):
        validate_ort_dll_path(["C:\\Windows\\System32\\onnxruntime.dll"])

    report = init_dpi_and_ort_dll_guard(
        is_windows=True,
        prefix_dir=tmp_path,
        set_dpi_fn=lambda _c: True,
        add_dll_dir_fn=lambda _d: object(),
        loaded_dll_paths=[str(capi_dir / "onnxruntime.dll")],
    )
    assert report.dpi_aware is True
    assert report.ort_dll_path == capi_dir / "onnxruntime.dll"


def _make_fake_windll() -> Any:
    class _FakeFn:
        def __init__(self, name: str, ret: Any = 1, *, require_argtypes: bool = True) -> None:
            self.name = name
            self.ret = ret
            self.require_argtypes = require_argtypes
            self.calls: list[tuple[Any, ...]] = []
            self.argtypes: Any = None
            self.restype: Any = None

        def __call__(self, *args: Any) -> Any:
            if self.require_argtypes:
                assert self.argtypes is not None, f"Win32 API '{self.name}' missing argtypes"
                assert len(args) == len(self.argtypes), (
                    f"Win32 API '{self.name}' arity mismatch: {len(args)} != {len(self.argtypes)}"
                )
            self.calls.append(args)
            return self.ret(args) if callable(self.ret) else self.ret

    u32 = SimpleNamespace(
        RegisterWindowMessageW=_FakeFn("RegisterWindowMessageW", 0xC123),
        RegisterClassExW=_FakeFn("RegisterClassExW", 1),
        UnregisterClassW=_FakeFn("UnregisterClassW", 1),
        CreateWindowExW=_FakeFn("CreateWindowExW", 101),
        DefWindowProcW=_FakeFn("DefWindowProcW", 0),
        PostMessageW=_FakeFn("PostMessageW", 1),
        PostQuitMessage=_FakeFn("PostQuitMessage", None),
        DestroyWindow=_FakeFn("DestroyWindow", 1),
        GetMessageW=_FakeFn("GetMessageW", 0),
        TranslateMessage=_FakeFn("TranslateMessage", 1),
        DispatchMessageW=_FakeFn("DispatchMessageW", 0),
        CreatePopupMenu=_FakeFn("CreatePopupMenu", 55),
        AppendMenuW=_FakeFn("AppendMenuW", 1),
        TrackPopupMenu=_FakeFn("TrackPopupMenu", 1),
        DestroyMenu=_FakeFn("DestroyMenu", 1),
        GetCursorPos=_FakeFn("GetCursorPos", 1),
        SetForegroundWindow=_FakeFn("SetForegroundWindow", 1),
        CreateIconIndirect=_FakeFn("CreateIconIndirect", 77),
        DestroyIcon=_FakeFn("DestroyIcon", 1),
        ShowWindow=_FakeFn("ShowWindow", 1),
        GetWindowLongPtrW=_FakeFn("GetWindowLongPtrW", 0x08000000),
        SetWindowLongPtrW=_FakeFn("SetWindowLongPtrW", 0),
        SetWindowPos=_FakeFn("SetWindowPos", 1),
        GetForegroundWindow=_FakeFn("GetForegroundWindow", 202),
        GetWindowThreadProcessId=_FakeFn("GetWindowThreadProcessId", 999),
        AttachThreadInput=_FakeFn("AttachThreadInput", 1),
        SetFocus=_FakeFn("SetFocus", 1),
        GetWindowTextLengthW=_FakeFn("GetWindowTextLengthW", 4),
        GetWindowTextW=_FakeFn(
            "GetWindowTextW",
            lambda args: setattr(args[1], "value", "ping") or 4,
        ),
        SetWindowTextW=_FakeFn("SetWindowTextW", 1),
        RegisterHotKey=_FakeFn("RegisterHotKey", 1),
        UnregisterHotKey=_FakeFn("UnregisterHotKey", 1),
        GetSystemMetrics=_FakeFn("GetSystemMetrics", 1920),
        GetDC=_FakeFn("GetDC", 303),
        ReleaseDC=_FakeFn("ReleaseDC", 1),
        UpdateLayeredWindow=_FakeFn("UpdateLayeredWindow", 1),
        MessageBoxW=_FakeFn("MessageBoxW", 6),  # IDYES
        EnumThreadWindows=_FakeFn("EnumThreadWindows", 1),
        GetClassNameW=_FakeFn("GetClassNameW", 6),
    )
    s32 = SimpleNamespace(Shell_NotifyIconW=_FakeFn("Shell_NotifyIconW", 1))
    g32 = SimpleNamespace(
        CreateBitmap=_FakeFn("CreateBitmap", 88),
        CreateCompatibleDC=_FakeFn("CreateCompatibleDC", 404),
        DeleteDC=_FakeFn("DeleteDC", 1),
        CreateDIBSection=_FakeFn(
            "CreateDIBSection",
            lambda args: setattr(args[3]._obj, "value", 0) or 0,
        ),
        SelectObject=_FakeFn("SelectObject", 1),
        DeleteObject=_FakeFn("DeleteObject", 1),
    )
    k32 = SimpleNamespace(
        GetModuleHandleW=_FakeFn("GetModuleHandleW", 12),
        GetCurrentThreadId=_FakeFn("GetCurrentThreadId", 111),
    )
    return SimpleNamespace(user32=u32, shell32=s32, gdi32=g32, kernel32=k32)


async def test_win32_tray_pill_and_red_modal_backends(monkeypatch: pytest.MonkeyPatch) -> None:
    """Exercise Win32 ctypes Tray, Pill, and NativeRedModal backends deterministically."""
    import sushi.presence.pill as pill_mod
    import sushi.presence.red_modal as modal_mod
    import sushi.presence.tray as tray_mod

    fake_windll = _make_fake_windll()
    assert _parse_hotkey("ctrl+alt+s") == (0x0002 | 0x0001, ord("S"))
    assert _parse_hotkey("win+shift+space") == (0x0008 | 0x0004, 0x20)

    with monkeypatch.context() as mp:
        mp.setattr(tray_mod, "_IS_WIN", True)
        mp.setattr(tray_mod.ctypes, "windll", fake_windll, raising=False)
        tray_b = _Win32TrayBackend()
        actions: list[str] = []
        hwnd = tray_b.create_tray_icon(
            "Sushi",
            PresenceState.IDLE,
            [tray_mod.TrayMenuItem("open_pwa", "Open")],
            actions.append,
            lambda: None,
            lambda: None,
        )
        tray_b.update_tray_icon(hwnd, PresenceState.LISTENING, "Listening")
        tray_b.show_balloon(hwnd, "Code", "123456")
        tray_b._show_context_menu(hwnd)
        tray_b.delete_tray_icon(hwnd)
        assert fake_windll.shell32.Shell_NotifyIconW.calls

        mp.setattr(pill_mod, "_IS_WIN", True)
        mp.setattr(pill_mod.ctypes, "windll", fake_windll, raising=False)
        pill_b = _Win32PillBackend()
        p_hwnd = pill_b.create_pill_window(
            pill_mod.PILL_EX_STYLE_IDLE,
            260,
            44,
            lambda _s: None,
            lambda: None,
            lambda: None,
            lambda: None,
            "ctrl+alt+s",
        )
        pill_b.render_pill(p_hwnd, PresenceState.SPEAKING, "Speaking", False, 1.0)
        pill_b.set_noactivate(p_hwnd, False)
        assert pill_b.get_edit_text(p_hwnd) == "ping"
        pill_b.clear_edit_text(p_hwnd)
        pill_b.destroy_pill_window(p_hwnd)
        assert fake_windll.user32.AttachThreadInput.calls

        mp.setattr(modal_mod, "_IS_WIN", True)
        mp.setattr(modal_mod.ctypes, "windll", fake_windll, raising=False)
        win_modal = NativeRedModal(backend=_Win32RedModalBackend())
        res = await win_modal.prompt_approval("req-1", action="delete_file", summary="Delete")
        assert res.decision == "approve"

    # Headless Tray + Pill callbacks and timeout/error fail-closed NativeRedModal
    clicks: list[str] = []
    tray = TrayController(
        headless=True,
        on_action=lambda a: clicks.append(a),
        on_click=lambda: clicks.append("click"),
    )
    tray.start()
    tray._handle_command("open_pwa")
    tray._handle_click()
    tray._handle_taskbar_created()
    tray.show_pairing_code("654321", 120.0)
    tray.stop()
    assert clicks == ["open_pwa", "click"]

    pill = PresencePill(headless=True, on_barge_in=lambda: clicks.append("barge"))
    pill.show_state(PresenceState.SPEAKING, "Speak")
    pill._handle_click()
    pill._handle_hotkey()
    pill._handle_escape()
    pill.destroy()
    pill.close()
    assert "barge" in clicks

    class _ErrModal:
        def show_red_modal(self, **_kw: Any) -> str:
            raise RuntimeError("boom")

    err_res = await NativeRedModal(backend=_ErrModal()).prompt_approval(
        "r2", action="run_shell", summary="boom"
    )
    assert err_res.decision == "deny"


async def test_audio_bus_miniaudio_and_wakeword_full_pipeline(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Exercise AudioBus subscribe/play/start/stop, _MiniaudioOutputBackend, and WakeWordEngine."""
    # 1. _HeadlessOutputBackend + _MiniaudioOutputBackend with mocked miniaudio
    headless_out = _HeadlessOutputBackend()
    headless_out.start(16_000)
    headless_out.write(b"\x01\x00" * 160)
    assert headless_out.flush() == pytest.approx(10.0)
    headless_out.close()

    started_devices: list[Any] = []
    gen_holder: list[Any] = []

    class _FakePlaybackDevice:
        def __init__(self, **_kw: Any) -> None:
            self.closed = False

        def start(self, gen: Any) -> None:
            gen_holder.append(gen)
            started_devices.append(gen.send(8))

        def close(self) -> None:
            self.closed = True

    fake_miniaudio = SimpleNamespace(
        SampleFormat=SimpleNamespace(SIGNED16=1),
        PlaybackDevice=_FakePlaybackDevice,
    )
    with monkeypatch.context() as mp:
        mp.setitem(sys.modules, "miniaudio", fake_miniaudio)
        ma_out = _MiniaudioOutputBackend()
        ma_out.write(b"")  # no-op
        ma_out.start(24_000)
        ma_out.write(b"\x02\x00" * 32)
        partial = gen_holder[0].send(8)
        assert len(partial) == 16
        assert len(started_devices) == 1
        assert len(started_devices[0]) == 16
        assert ma_out.flush() > 0.0
        ma_out.close()

    # 2. AudioBus subscribe_mic + start/stop + play_pcm
    t = np.arange(BLOCK_SAMPLES, dtype=np.float32) / SAMPLE_RATE
    blk = (0.3 * np.sin(2.0 * np.pi * 220.0 * t) * 32767.0).astype(np.int16)

    class _FakeVad:
        def step_prob(self, _blk: np.ndarray) -> float:
            return 0.9

    bus = AudioBus(
        vad_gate=_FakeVad(),  # type: ignore[arg-type]
        output_backend=_HeadlessOutputBackend(),
        block_source=lambda: iter([blk, blk]),
    )
    received: list[bytes] = []

    async def _consume() -> None:
        async for chunk in bus.subscribe_mic("test-consumer"):
            received.append(chunk)
            if len(received) >= 2:
                break

    sub_task = asyncio.create_task(_consume())
    deadline = asyncio.get_running_loop().time() + 1.0
    while "test-consumer" not in bus._subscribers and asyncio.get_running_loop().time() < deadline:
        await asyncio.sleep(0.005)
    bus.start()
    await asyncio.wait_for(sub_task, timeout=2.0)
    await bus.stop()
    assert len(received) == 2

    # 3. WakeWordEngine 3-stage ORT path with fake sessions
    model_dir = tmp_path / "models"
    model_dir.mkdir()
    for fname in ("melspectrogram.onnx", "embedding_model.onnx", "hey_sushi.onnx"):
        (model_dir / fname).write_bytes(b"fake-onnx")

    class _FakeSession:
        def __init__(self, output: np.ndarray) -> None:
            self._output = output

        def get_inputs(self) -> list[Any]:
            return [SimpleNamespace(name="x")]

        def run(self, _names: Any, _feed: dict[str, Any]) -> list[np.ndarray]:
            return [self._output]

    sessions = iter(
        [
            _FakeSession(np.ones((1, 1, 16, 32), dtype=np.float32)),
            _FakeSession(np.ones((1, 1, 1, 96), dtype=np.float32)),
            _FakeSession(np.array([[0.95]], dtype=np.float32)),
        ]
    )
    now_t = [10.0]
    ww = WakeWordEngine(
        model_path=model_dir / "hey_sushi.onnx",
        threshold=0.5,
        cooldown_s=2.0,
        melspec_session=next(sessions),
        embedding_session=next(sessions),
        classifier_session=next(sessions),
        clock=lambda: now_t[0],
    )
    assert ww.is_model_loaded is True
    # Feed enough speech frames (>= 76 mel frames -> ~5 frames of 1280 samples)
    pcm = (np.ones(WAKE_FRAME_SAMPLES, dtype=np.int16) * 500).tobytes()
    dets = [ww.process_speech_pcm(pcm) for _ in range(8)]
    hits = [d for d in dets if d is not None]
    assert len(hits) == 1
    assert hits[0].confidence == pytest.approx(0.95)
    # Cooldown suppresses immediate second detection
    assert ww.process_speech_pcm(pcm) is None
    ww.reset()

    # Single-stage classifier fallback (no melspec/embedding) + play_pcm cancel mid-stream
    single_ww = WakeWordEngine(
        classifier_session=_FakeSession(np.array([[0.8]], dtype=np.float32)),
        clock=lambda: 50.0,
    )
    assert single_ww.process_speech_pcm(pcm) is not None

    cancel_ev = asyncio.Event()

    async def _chunk_stream() -> Any:
        yield b"\x01\x00" * 64
        cancel_ev.set()
        yield b"\x02\x00" * 64

    await bus.play_pcm(_chunk_stream(), sample_rate=16_000, cancel_event=cancel_ev)


async def test_reaper_stt_tts_engines_and_workers(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Exercise IdleModelReaper, OfflineSttEngine, LocalTtsEngine, stt_worker & tts_worker."""
    # 1. IdleModelReaper kill, touch, kill_all_sync, global reap
    class _Proc:
        def __init__(self, pid: int, stdout_lines: list[bytes]) -> None:
            self.pid = pid
            self._alive = True
            self.stdin = io.BytesIO()
            self.stdout = io.BytesIO(b"".join(stdout_lines))
            self.stderr = io.BytesIO()

        def poll(self) -> int | None:
            return None if self._alive else 0

        def terminate(self) -> None:
            self._alive = False

        def wait(self, timeout: float = 1.0) -> int:
            del timeout
            return 0

    reaper = IdleModelReaper(
        idle_ttl_s=0.05,
        process_factory=lambda k: _Proc(
            101 if k == SpeechWorkerKind.STT else 202,
            [json.dumps({"ok": True, "text": "hello world"}).encode() + b"\n"]
            if k == SpeechWorkerKind.STT
            else [
                json.dumps(
                    {
                        "ok": True,
                        "chunk_b64": base64.b64encode(b"\x01\x00" * 80).decode(),
                        "sample_rate": 16000,
                        "done": False,
                    }
                ).encode()
                + b"\n",
                json.dumps({"ok": True, "done": True}).encode() + b"\n",
            ],
        ),
        kill_fn=lambda _pid: True,
    )
    cfg = SushiConfig(data_dir=tmp_path)

    stt = OfflineSttEngine(config=cfg, reaper=reaper)
    with pytest.raises(SpeechWorkerError):
        await stt.transcribe(b"")
    txt = await stt.transcribe(b"RIFFwav")
    assert txt == "hello world"

    # Exercise OfflineSttEngine error JSON and timeout kill paths
    err_reaper = IdleModelReaper(
        process_factory=lambda _k: _Proc(
            303, [json.dumps({"ok": False, "error": "decode fail"}).encode() + b"\n"]
        ),
        kill_fn=lambda _pid: True,
    )
    err_stt = OfflineSttEngine(config=cfg, reaper=err_reaper)
    with pytest.raises(SpeechWorkerError, match="decode fail"):
        await err_stt.transcribe(b"RIFFwav")

    eof_reaper = IdleModelReaper(
        process_factory=lambda _k: _Proc(304, []),
        kill_fn=lambda _pid: True,
    )
    with pytest.raises(SpeechWorkerError, match="closed stdout"):
        await OfflineSttEngine(config=cfg, reaper=eof_reaper).transcribe(b"RIFFwav")

    async def _slow_to_thread(*_a: Any, **_kw: Any) -> str:
        await asyncio.sleep(0.2)
        return "late"

    with monkeypatch.context() as mp:
        mp.setattr("sushi.voice.stt_engine.asyncio.to_thread", _slow_to_thread)
        with pytest.raises(SpeechWorkerError, match="timed out"):
            await OfflineSttEngine(
                config=cfg, reaper=reaper, timeout_s=0.01
            ).transcribe(b"RIFFwav")
    await err_reaper.kill_all()
    await eof_reaper.kill_all()
    reaper.touch()
    await stt.unload()
    assert reaper.active_kind == SpeechWorkerKind.NONE

    bus = AudioBus(output_backend=_HeadlessOutputBackend())
    tts = LocalTtsEngine(config=cfg, reaper=reaper, audio_bus=bus)
    chunks: list[PcmChunk] = []
    async for ch in tts.synthesize_stream("Hello", cancel_event=asyncio.Event()):
        chunks.append(ch)
    assert len(chunks) == 1
    await tts.enqueue_speak("Queued hello")
    await asyncio.sleep(0.05)
    barge = tts.barge_in(reason="pill_stop")
    assert barge.reason == "pill_stop"
    await tts.unload()
    reap_all_active_speech_workers()

    # 2. stt_worker.main() and tts_worker.main() in-process with fake libraries
    import sushi.voice.stt_worker as stt_worker
    import sushi.voice.tts_worker as tts_worker

    fake_fw = types.ModuleType("faster_whisper")

    class _FakeWhisperModel:
        def __init__(self, *_a: Any, **_kw: Any) -> None:
            pass

        def transcribe(self, *_a: Any, **_kw: Any) -> tuple[list[Any], Any]:
            return [SimpleNamespace(text="transcribed")], None

    fake_fw.WhisperModel = _FakeWhisperModel  # type: ignore[attr-defined]

    model_file = tmp_path / "en_US-lessac-low.onnx"
    model_file.write_bytes(b"piper")
    fake_piper_pkg = types.ModuleType("piper")
    fake_piper_voice = types.ModuleType("piper.voice")

    class _FakePiperVoice:
        config = SimpleNamespace(sample_rate=16_000)

        @classmethod
        def load(cls, _path: str) -> _FakePiperVoice:
            return cls()

        def synthesize_stream_raw(self, _text: str) -> list[bytes]:
            return [b"\x01\x00\x02\x00"]

    fake_piper_voice.PiperVoice = _FakePiperVoice  # type: ignore[attr-defined]

    fake_kokoro_mod = types.ModuleType("kokoro_onnx")

    class _FakeKokoro:
        def __init__(self, *_a: Any) -> None:
            pass

        def create(self, *_a: Any, **_kw: Any) -> tuple[np.ndarray, int]:
            return np.array([0.1, -0.1], dtype=np.float32), 24_000

    fake_kokoro_mod.Kokoro = _FakeKokoro  # type: ignore[attr-defined]

    with monkeypatch.context() as mp:
        mp.setitem(sys.modules, "faster_whisper", fake_fw)
        mp.setattr(
            stt_worker.sys,
            "stdin",
            io.StringIO(
                json.dumps({"wav_b64": base64.b64encode(b"wav").decode()})
                + "\n{bad-json\n"
            ),
        )
        out_buf = io.StringIO()
        mp.setattr(stt_worker.sys, "stdout", out_buf)
        assert stt_worker.main() == 0
        stt_lines = [json.loads(ln) for ln in out_buf.getvalue().strip().splitlines()]
        assert stt_lines[0]["text"] == "transcribed"
        assert stt_lines[1]["ok"] is False

        mp.setitem(sys.modules, "piper", fake_piper_pkg)
        mp.setitem(sys.modules, "piper.voice", fake_piper_voice)
        mp.setitem(sys.modules, "kokoro_onnx", fake_kokoro_mod)
        mp.setattr(
            tts_worker.sys,
            "stdin",
            io.StringIO(
                json.dumps(
                    {
                        "text": "Hi",
                        "backend": "piper",
                        "voice": "en_US-lessac-low",
                        "models_dir": str(tmp_path),
                    }
                )
                + "\n"
                + json.dumps(
                    {
                        "text": "Hi",
                        "backend": "kokoro",
                        "voice": "af_heart",
                        "models_dir": str(tmp_path),
                    }
                )
                + "\n"
                + json.dumps(
                    {
                        "text": "Hi",
                        "backend": "piper",
                        "voice": "missing-voice",
                        "models_dir": str(tmp_path),
                    }
                )
                + "\n"
            ),
        )
        tts_out = io.StringIO()
        mp.setattr(tts_worker.sys, "stdout", tts_out)
        assert tts_worker.main() == 0
        lines = [json.loads(ln) for ln in tts_out.getvalue().strip().splitlines()]
        assert lines[0]["ok"] is True
        assert any(ln.get("done") is True for ln in lines)
        assert lines[-1]["ok"] is False


def test_win32_register_class_ex_shared_user32_no_argtypes_collision(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Tray, Pill, and ConsentOverlay must share user32.RegisterClassExW via c_void_p."""
    import ctypes

    import sushi.body.consent_overlay as consent_mod
    import sushi.presence.pill as pill_mod
    import sushi.presence.tray as tray_mod

    fake_windll = _make_fake_windll()
    with monkeypatch.context() as mp:
        mp.setattr(tray_mod, "_IS_WIN", True)
        mp.setattr(pill_mod, "_IS_WIN", True)
        mp.setattr(tray_mod.ctypes, "windll", fake_windll, raising=False)
        mp.setattr(pill_mod.ctypes, "windll", fake_windll, raising=False)
        tray_mod._Win32TrayBackend()
        assert fake_windll.user32.RegisterClassExW.argtypes == [ctypes.c_void_p]
        pill_mod._Win32PillBackend()
        assert fake_windll.user32.RegisterClassExW.argtypes == [ctypes.c_void_p]

    if sys.platform == "win32":
        import ctypes.wintypes as wintypes

        tray_mod._Win32TrayBackend()
        pill_mod._Win32PillBackend()
        consent_mod._Win32LayeredOverlayBackend()
        assert ctypes.windll.user32.RegisterClassExW.argtypes == [ctypes.c_void_p]

        fn = ctypes.WINFUNCTYPE(wintypes.ATOM, ctypes.c_void_p)(lambda _p: 1)
        fn.argtypes = [ctypes.c_void_p]
        for struct_cls in (
            tray_mod._WNDCLASSEXW,
            pill_mod._WNDCLASSEXW,
            consent_mod._WNDCLASSEXW,
        ):
            wc = struct_cls()
            assert fn(ctypes.byref(wc)) == 1

