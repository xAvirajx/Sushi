"""RED-first regression tests for live Windows 11 Session 1 voice wake and PresencePill."""

from __future__ import annotations

import asyncio
import contextlib
import ctypes
import logging
import threading
import time
from collections import deque
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest

from sushi.body.fast_path import FastPathRouter, OSHandlers
from sushi.body.safety import SafetyGate
from sushi.core.config import SushiConfig
from sushi.core.memory import MemoryStore

SAMPLE_RATE = 16_000


def _make_memory(tmp_path: Path) -> MemoryStore:
    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("# SOUL\nTest", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("# USER\nOwner", encoding="utf-8")
    return MemoryStore(data_dir=data_dir, config_dir=cfg_dir, root_dir=tmp_path)


def _make_clap_impulse(duration_ms: float = 30.0, peak: float = 0.8) -> np.ndarray:
    n = int(SAMPLE_RATE * duration_ms / 1000.0)
    rng = np.random.default_rng(7)
    env = np.hanning(n)
    sig = rng.uniform(-1.0, 1.0, size=n) * env
    sig = (sig / (float(np.max(np.abs(sig))) or 1.0)) * peak
    return (sig * 32767.0).astype(np.int16)


def _silence(duration_ms: float) -> np.ndarray:
    return np.zeros(int(SAMPLE_RATE * duration_ms / 1000.0), dtype=np.int16)


def _voiced_speech(duration_ms: float = 250.0, peak: float = 0.35) -> np.ndarray:
    n = int(SAMPLE_RATE * duration_ms / 1000.0)
    t = np.arange(n, dtype=np.float32) / SAMPLE_RATE
    return (peak * np.sin(2.0 * np.pi * 220.0 * t) * 32767.0).astype(np.int16)


def test_presence_pill_focus_blocks_until_ui_thread_clears_noactivate_and_bypasses_bg_lock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """PresencePill.focus() awaits UI-thread activation and unlocks Win11 background focus."""
    import sushi.presence.pill as pill_mod

    state = {
        "ex_style": pill_mod.PILL_EX_STYLE_IDLE,
        "edit_visible": False,
        "fg_unlocked": False,
        "fg_hwnd": 999,
        "focus_hwnd": 0,
        "topmost_shown": False,
        "bring_to_top": 0,
        "set_fg_calls": 0,
        "send_input_calls": 0,
    }
    pending_q: deque[tuple[int, int, int, int]] = deque()
    q_cv = threading.Condition()
    stop_ev = threading.Event()
    wndproc_box: list[Any] = [None]

    class _Fn:
        def __init__(self, call: Any) -> None:
            self._call = call
            self.argtypes: Any = None
            self.restype: Any = None

        def __call__(self, *args: Any) -> Any:
            return self._call(*args)

    def _reg_class(wc_ptr: Any) -> int:
        with contextlib.suppress(Exception):
            wndproc_box[0] = wc_ptr._obj.lpfnWndProc
        return 1

    create_calls = [0]

    def _create_win(*_args: Any) -> int:
        create_calls[0] += 1
        return 101 if create_calls[0] == 1 else 202

    def _post_msg(hwnd: int, msg: int, wp: int, lp: int) -> int:
        with q_cv:
            # Delay UI-thread dispatch slightly to expose async focus() races
            pending_q.append((int(hwnd or 0), int(msg), int(wp or 0), int(lp or 0)))
            q_cv.notify_all()
        return 1

    def _get_msg(msg_ptr: Any, *_args: Any) -> int:
        with q_cv:
            while not pending_q and not stop_ev.is_set():
                q_cv.wait(timeout=0.05)
            if not pending_q:
                return 0
            hwnd, msg, wp, lp = pending_q.popleft()
            if msg == 0x0012:
                return 0
            # Simulate 35ms UI-thread latency before processing WM_APP_PILL_RENDER/NOACTIVATE
            if msg in (pill_mod.WM_APP_PILL_RENDER, pill_mod.WM_APP_PILL_NOACTIVATE):
                time.sleep(0.035)
            obj = msg_ptr._obj
            obj.hWnd = hwnd
            obj.message = msg
            obj.wParam = wp
            obj.lParam = lp
            return 1

    def _dispatch_msg(msg_ptr: Any) -> int:
        obj = msg_ptr._obj
        if wndproc_box[0] is not None and int(obj.hWnd or 0):
            return int(wndproc_box[0](obj.hWnd, obj.message, obj.wParam, obj.lParam) or 0)
        return 0

    def _show_window(hwnd: int, cmd: int) -> int:
        if int(hwnd) == 202:
            state["edit_visible"] = cmd != pill_mod.SW_HIDE
        return 1

    def _set_win_long(hwnd: int, idx: int, val: int) -> int:
        del hwnd, idx
        old = int(state["ex_style"])
        state["ex_style"] = int(val)
        return old

    def _set_win_pos(hwnd: int, insert_after: Any, *_args: Any) -> int:
        del hwnd
        flags = int(_args[-1])
        ia_val = getattr(insert_after, "value", insert_after)
        if ia_val in (-1, ctypes.c_void_p(-1).value) and (flags & pill_mod.SWP_NOACTIVATE) == 0:
            state["topmost_shown"] = True
        return 1

    def _send_input(count: int, inputs: Any, cb_size: int) -> int:
        del count, inputs
        expected_sz = 40 if ctypes.sizeof(ctypes.c_void_p) == 8 else 28
        assert cb_size == expected_sz
        state["send_input_calls"] = int(state["send_input_calls"]) + 1
        state["fg_unlocked"] = True
        return 1

    def _bring_to_top(hwnd: int) -> int:
        del hwnd
        state["bring_to_top"] = int(state["bring_to_top"]) + 1
        return 1

    def _set_foreground(hwnd: int) -> int:
        state["set_fg_calls"] = int(state["set_fg_calls"]) + 1
        if not state["fg_unlocked"]:
            return 0  # Reject first background attempt to exercise VK_MENU unlock fallback
        state["fg_hwnd"] = int(hwnd)
        return 1

    def _set_focus(hwnd: int) -> int:
        if state["edit_visible"] and state["fg_hwnd"] == 101:
            state["focus_hwnd"] = int(hwnd)
            return int(hwnd)
        return 0

    u32 = SimpleNamespace(
        RegisterClassExW=_Fn(_reg_class),
        UnregisterClassW=_Fn(lambda *_a: 1),
        CreateWindowExW=_Fn(_create_win),
        DefWindowProcW=_Fn(lambda *_a: 0),
        PostMessageW=_Fn(_post_msg),
        PostQuitMessage=_Fn(lambda _code: _post_msg(0, 0x0012, 0, 0)),
        DestroyWindow=_Fn(lambda hwnd: _post_msg(int(hwnd), 0x0002, 0, 0)),
        GetMessageW=_Fn(_get_msg),
        TranslateMessage=_Fn(lambda *_a: 1),
        DispatchMessageW=_Fn(_dispatch_msg),
        ShowWindow=_Fn(_show_window),
        GetWindowLongPtrW=_Fn(lambda *_a: int(state["ex_style"])),
        SetWindowLongPtrW=_Fn(_set_win_long),
        SetWindowPos=_Fn(_set_win_pos),
        GetForegroundWindow=_Fn(lambda: int(state["fg_hwnd"])),
        GetWindowThreadProcessId=_Fn(lambda *_a: 99999),
        AttachThreadInput=_Fn(lambda *_a: 1),
        BringWindowToTop=_Fn(_bring_to_top),
        SendInput=_Fn(_send_input),
        SetForegroundWindow=_Fn(_set_foreground),
        SetFocus=_Fn(_set_focus),
        GetWindowTextLengthW=_Fn(lambda *_a: 0),
        GetWindowTextW=_Fn(lambda *_a: 0),
        SetWindowTextW=_Fn(lambda *_a: 1),
        RegisterHotKey=_Fn(lambda *_a: 1),
        UnregisterHotKey=_Fn(lambda *_a: 1),
        GetSystemMetrics=_Fn(lambda *_a: 1920),
        GetDC=_Fn(lambda *_a: 303),
        ReleaseDC=_Fn(lambda *_a: 1),
        UpdateLayeredWindow=_Fn(lambda *_a: 1),
    )
    g32 = SimpleNamespace(
        CreateCompatibleDC=_Fn(lambda *_a: 404),
        DeleteDC=_Fn(lambda *_a: 1),
        CreateDIBSection=_Fn(lambda _dc, _b, _u, ptr, *_a: setattr(ptr._obj, "value", 0) or 0),
        SelectObject=_Fn(lambda *_a: 1),
        DeleteObject=_Fn(lambda *_a: 1),
    )
    k32 = SimpleNamespace(
        GetModuleHandleW=_Fn(lambda *_a: 505),
        GetCurrentThreadId=_Fn(lambda: 1234),
    )
    monkeypatch.setattr(pill_mod, "_IS_WIN", True)
    monkeypatch.setattr(ctypes, "windll", SimpleNamespace(user32=u32, gdi32=g32, kernel32=k32))

    pill = pill_mod.PresencePill(headless=False)
    try:
        pill.show_state(pill_mod.PresenceState.IDLE, "Ready")
        pill.focus()

        # Immediately upon focus() return: WS_EX_NOACTIVATE is cleared and edit is active
        assert (int(state["ex_style"]) & pill_mod.WS_EX_NOACTIVATE) == 0
        assert state["edit_visible"] is True
        assert state["send_input_calls"] >= 1
        assert state["topmost_shown"] is True
        assert state["fg_hwnd"] == 101
        assert state["focus_hwnd"] == 202
    finally:
        stop_ev.set()
        with q_cv:
            q_cv.notify_all()
        pill.close()


async def test_wispr_bridge_restores_pill_hide_input_on_hotkey_error_and_falls_back_on_empty_wispr(
    tmp_path: Path,
) -> None:
    """WisprBridge cleans Pill on error and runs STT fallback on empty Wispr."""
    from sushi.presence.pill import PresencePill, PresenceState
    from sushi.voice.wispr_bridge import VoiceBackendError, WisprBridge

    mem = _make_memory(tmp_path)
    gate = SafetyGate(mem)
    try:
        fp = FastPathRouter(
            safety_gate=gate,
            handlers=OSHandlers(now_fn=lambda: datetime(2026, 12, 4, 12, 0, tzinfo=UTC)),
        )
        pill = PresencePill(headless=True)
        cfg = SushiConfig(
            data_dir=tmp_path / "data",
            config_dir=tmp_path / "config",
            voice_backend="wispr",
        )

        # 1. Hotkey exception MUST still restore hide_input() (WS_EX_NOACTIVATE=True)
        def _boom(_hk: str) -> None:
            raise VoiceBackendError("SendInput blocked by UAC")

        bridge_err = WisprBridge(
            config=cfg,
            fast_path=fp,
            presence_pill=pill,
            is_wispr_running_fn=lambda: True,
            hotkey_fn=_boom,
            focus_settle_s=0.0,
        )
        with pytest.raises(VoiceBackendError, match="UAC"):
            await bridge_err.capture_and_route()
        assert pill._backend.noactivate is True  # type: ignore[attr-defined]
        assert pill._input_visible is False

        # 2. Empty Wispr pill timeout falls back cleanly via wav_supplier -> OfflineSttEngine
        class _StubFastPathOfflineStt:
            def __init__(self) -> None:
                self.calls = 0

            async def transcribe(self, wav_bytes: bytes, *, language: str = "en") -> str:
                assert len(wav_bytes) > 44
                assert language == "en"
                self.calls += 1
                return "what is the current time"

            async def unload(self) -> None:
                return None

        bridge_fb = WisprBridge(
            config=cfg,
            fast_path=fp,
            presence_pill=pill,
            is_wispr_running_fn=lambda: True,
            offline_stt_engine=_StubFastPathOfflineStt(),
            hotkey_fn=lambda _hk: None,
            pill_timeout_s=0.08,
            focus_settle_s=0.0,
        )
        pill.show_state(PresenceState.IDLE, "Ready")
        res = await bridge_fb.capture_and_route(wav_supplier=lambda: b"RIFF" + b"\x01\x00" * 500)
        assert res.backend == "local_whisper"
        assert res.fallback_used is True
        assert res.text == "what is the current time"
        assert res.fast_path is not None and res.fast_path.matched is True
        pill.close()
    finally:
        gate.close()
        mem.close()


async def test_voice_wake_worker_prevents_overlapping_dispatch_and_handles_empty_cancel_cleanly(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Concurrent double-claps do not stomp active Wispr capture, and empty timeout logs INFO."""
    import sushi.voice.clap_vad as clap_mod
    from sushi.voice.audio_bus import AudioBus, _HeadlessOutputBackend
    from sushi.voice.wispr_bridge import WisprBridge

    mem = _make_memory(tmp_path)
    gate = SafetyGate(mem)
    try:
        fp = FastPathRouter(safety_gate=gate)
        cfg = SushiConfig(
            data_dir=tmp_path / "data",
            config_dir=tmp_path / "config",
            voice_backend="wispr",
        )
        focus_calls = 0
        first_focus_ev = threading.Event()
        release_pill_ev = threading.Event()

        class _SlowEmptyPill:
            def focus(self) -> None:
                nonlocal focus_calls
                focus_calls += 1
                first_focus_ev.set()

            def await_text(self, _timeout_s: float) -> str:
                release_pill_ev.wait(timeout=1.5)
                return ""

            def hide_input(self) -> None:
                return None

            def destroy(self) -> None:
                return None

        pill = _SlowEmptyPill()
        bridge = WisprBridge(
            config=cfg,
            fast_path=fp,
            presence_pill=pill,  # type: ignore[arg-type]
            is_wispr_running_fn=lambda: True,
            hotkey_fn=lambda _hk: None,
            focus_settle_s=0.0,
        )
        bus = AudioBus(output_backend=_HeadlessOutputBackend(), block_source=lambda: iter(()))

        # Two separate double-claps emitted while the first pill wait is still active
        clap_pair = np.concatenate(
            [
                _silence(64),
                _make_clap_impulse(30, 0.8),
                _silence(240),
                _make_clap_impulse(30, 0.8),
                _silence(96),
            ]
        )
        blocks_1 = [
            clap_pair[i : i + clap_mod.BLOCK_SAMPLES]
            for i in range(0, clap_pair.size, clap_mod.BLOCK_SAMPLES)
        ]
        idx = [0]

        def _mic_gen(**_kw: Any) -> Any:
            while True:
                if idx[0] < len(blocks_1):
                    blk = blocks_1[idx[0]]
                    idx[0] += 1
                elif idx[0] == len(blocks_1):
                    # Wait until first dispatch is in focus(), then feed a second double-clap
                    first_focus_ev.wait(timeout=1.5)
                    idx[0] += 1
                    blk = _silence(32)
                elif idx[0] - (len(blocks_1) + 1) < len(blocks_1):
                    blk = blocks_1[idx[0] - (len(blocks_1) + 1)]
                    idx[0] += 1
                else:
                    time.sleep(0.02)
                    blk = np.zeros(clap_mod.BLOCK_SAMPLES, dtype=np.int16)
                if blk.size < clap_mod.BLOCK_SAMPLES:
                    blk = np.pad(blk, (0, clap_mod.BLOCK_SAMPLES - blk.size))
                yield blk

        monkeypatch.setattr(clap_mod, "iter_microphone_blocks", _mic_gen)
        caplog.set_level(logging.INFO, logger="sushi.voice.clap_vad")

        worker = clap_mod.VoiceWakeWorker(
            bridge=bridge,
            audio_bus=bus,
            detector_factory=lambda: clap_mod.DoubleClapDetector(cooldown_s=0.0),
        )
        worker.start()
        try:
            assert await asyncio.to_thread(first_focus_ev.wait, 2.0)
            # Let second double-clap pass through detector while dispatch is still busy
            deadline = asyncio.get_running_loop().time() + 0.35
            while asyncio.get_running_loop().time() < deadline:
                await asyncio.sleep(0.02)
            release_pill_ev.set()
            # Wait for in-flight dispatch task to settle
            for t in list(worker._dispatch_tasks):
                await asyncio.wait_for(t, timeout=2.0)
        finally:
            release_pill_ev.set()
            await worker.stop()
            await bus.stop()

        assert focus_calls == 1
        warn_msgs = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
        assert not any("dispatch_failed" in m for m in warn_msgs)
        info_msgs = [r.getMessage() for r in caplog.records if r.levelno == logging.INFO]
        assert any("dictation_empty_or_cancelled" in m for m in info_msgs)
    finally:
        gate.close()
        mem.close()


async def test_voice_wake_worker_respects_audio_bus_muted_and_gemini_live_modes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """VoiceWakeWorker suppresses clap wakes while AudioBus is MUTED or GEMINI_LIVE."""
    import sushi.voice.clap_vad as clap_mod
    from sushi.voice.audio_bus import AudioBus, AudioBusMode, _HeadlessOutputBackend
    from sushi.voice.wispr_bridge import WisprBridge

    mem = _make_memory(tmp_path)
    gate = SafetyGate(mem)
    try:
        fp = FastPathRouter(safety_gate=gate)
        cfg = SushiConfig(data_dir=tmp_path / "data", config_dir=tmp_path / "config")
        bridge = WisprBridge(config=cfg, fast_path=fp)
        bus = AudioBus(output_backend=_HeadlessOutputBackend(), block_source=lambda: iter(()))
        bus.set_mode(AudioBusMode.MUTED)

        clap_pair = np.concatenate(
            [
                _silence(64),
                _make_clap_impulse(30, 0.8),
                _silence(240),
                _make_clap_impulse(30, 0.8),
                _silence(96),
            ]
        )
        blocks = [
            clap_pair[i : i + clap_mod.BLOCK_SAMPLES]
            for i in range(0, clap_pair.size, clap_mod.BLOCK_SAMPLES)
        ]
        wakes: list[Any] = []
        muted_fed = threading.Event()
        phase = [0]

        def _mic_gen(**_kw: Any) -> Any:
            idx = 0
            last_phase = -1
            while True:
                cur_phase = phase[0]
                if cur_phase != last_phase:
                    last_phase = cur_phase
                    idx = 0
                if cur_phase in (0, 1):
                    if idx < len(blocks):
                        blk = blocks[idx]
                        idx += 1
                    else:
                        muted_fed.set()
                        time.sleep(0.02)
                        blk = _silence(32)
                else:
                    time.sleep(0.02)
                    blk = _silence(32)
                if blk.size < clap_mod.BLOCK_SAMPLES:
                    blk = np.pad(blk, (0, clap_mod.BLOCK_SAMPLES - blk.size))
                yield blk

        monkeypatch.setattr(clap_mod, "iter_microphone_blocks", _mic_gen)
        worker = clap_mod.VoiceWakeWorker(
            bridge=bridge,
            audio_bus=bus,
            detector_factory=lambda: clap_mod.DoubleClapDetector(cooldown_s=0.0),
            on_wake=wakes.append,
        )
        worker.start()
        try:
            assert await asyncio.to_thread(muted_fed.wait, 2.0)
            phase[0] = 2
            await asyncio.sleep(0.03)
            bus.set_mode(AudioBusMode.GEMINI_LIVE)
            muted_fed.clear()
            phase[0] = 1
            assert await asyncio.to_thread(muted_fed.wait, 2.0)
            await asyncio.sleep(0.05)
            assert wakes == []
        finally:
            await worker.stop()
            await bus.stop()
    finally:
        gate.close()
        mem.close()


async def test_voice_wake_worker_wispr_empty_with_spoken_audio_falls_back_via_audio_bus_to_stt(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Empty Wispr pill timeout falls back via AudioBus audio to STT when user spoke."""
    import sushi.voice.clap_vad as clap_mod
    from sushi.voice.audio_bus import AudioBus, _HeadlessOutputBackend
    from sushi.voice.wispr_bridge import WisprBridge

    mem = _make_memory(tmp_path)
    gate = SafetyGate(mem)
    try:
        fp = FastPathRouter(
            safety_gate=gate,
            handlers=OSHandlers(now_fn=lambda: datetime(2026, 12, 4, 15, 0, tzinfo=UTC)),
        )
        dispatched_texts: list[str] = []
        pill_opened = threading.Event()
        speech_done = threading.Event()
        dispatched_done = asyncio.Event()

        class _SilentWisprPill:
            def focus(self) -> None:
                pill_opened.set()

            def await_text(self, _timeout_s: float) -> str:
                speech_done.wait(timeout=1.5)
                return ""  # Simulate Wispr Flow failing to paste into pill!

            def hide_input(self) -> None:
                return None

            def destroy(self) -> None:
                return None

        class _StubOfflineStt:
            def __init__(self) -> None:
                self.calls = 0

            async def transcribe(self, wav_bytes: bytes, *, language: str = "en") -> str:
                assert len(wav_bytes) > 44
                assert language == "en"
                self.calls += 1
                return "summarize live fallback"

            async def unload(self) -> None:
                return None

        async def _agent_cb(txt: str) -> str:
            dispatched_texts.append(txt)
            return txt

        offline_stt = _StubOfflineStt()
        cfg = SushiConfig(
            data_dir=tmp_path / "data",
            config_dir=tmp_path / "config",
            voice_backend="wispr",
        )
        bridge = WisprBridge(
            config=cfg,
            fast_path=fp,
            presence_pill=_SilentWisprPill(),  # type: ignore[arg-type]
            is_wispr_running_fn=lambda: True,
            offline_stt_engine=offline_stt,
            agent_fallback_fn=_agent_cb,
            hotkey_fn=lambda _hk: None,
            focus_settle_s=0.0,
        )
        bus = AudioBus(output_backend=_HeadlessOutputBackend(), block_source=lambda: iter(()))

        clap_pair = np.concatenate(
            [
                _silence(64),
                _make_clap_impulse(30, 0.8),
                _silence(240),
                _make_clap_impulse(30, 0.8),
                _silence(64),
            ]
        )
        speech_pcm = _voiced_speech(300, 0.35)
        clap_blocks = [
            clap_pair[i : i + clap_mod.BLOCK_SAMPLES]
            for i in range(0, clap_pair.size, clap_mod.BLOCK_SAMPLES)
        ]
        speech_blocks = [
            speech_pcm[i : i + clap_mod.BLOCK_SAMPLES]
            for i in range(0, speech_pcm.size, clap_mod.BLOCK_SAMPLES)
        ]

        def _mic_gen(**_kw: Any) -> Any:
            for blk in clap_blocks:
                yield np.pad(blk, (0, max(0, clap_mod.BLOCK_SAMPLES - blk.size)))
            # Wait for pill dispatch subscriber to attach, then feed voiced speech!
            pill_opened.wait(timeout=1.5)
            time.sleep(0.05)
            for blk in speech_blocks:
                yield np.pad(blk, (0, max(0, clap_mod.BLOCK_SAMPLES - blk.size)))
            speech_done.set()
            while True:
                time.sleep(0.02)
                yield np.zeros(clap_mod.BLOCK_SAMPLES, dtype=np.int16)

        monkeypatch.setattr(clap_mod, "iter_microphone_blocks", _mic_gen)
        worker = clap_mod.VoiceWakeWorker(
            bridge=bridge,
            audio_bus=bus,
            detector_factory=lambda: clap_mod.DoubleClapDetector(cooldown_s=0.0),
        )
        worker.start()
        try:
            deadline = asyncio.get_running_loop().time() + 2.5
            while asyncio.get_running_loop().time() < deadline:
                if not pill_opened.is_set():
                    await asyncio.sleep(0.02)
                    continue
                if speech_done.is_set() and not worker._dispatch_tasks:
                    dispatched_done.set()
                    break
                await asyncio.sleep(0.02)
            for t in list(worker._dispatch_tasks):
                await asyncio.wait_for(t, timeout=2.0)
        finally:
            speech_done.set()
            await worker.stop()
            await bus.stop()

        assert offline_stt.calls == 1
        assert dispatched_texts == ["summarize live fallback"]
        assert dispatched_done.is_set()
    finally:
        gate.close()
        mem.close()


async def test_empty_wispr_audio_bus_quiet_fallback_groq_to_local_and_silent_noop(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Empty Wispr falls back via AudioBus (quiet speech) -> Groq -> OfflineStt or noop."""
    import httpx

    import sushi.voice.clap_vad as clap_mod
    import sushi.voice.stt_engine as stt_mod
    from sushi.body.fast_path import FastPathRouter, OSHandlers
    from sushi.body.safety import SafetyGate
    from sushi.presence.pill import PresencePill, PresenceState
    from sushi.voice.audio_bus import AudioBus, AudioBusMode, _HeadlessOutputBackend
    from sushi.voice.wispr_bridge import WisprBridge

    mem = _make_memory(tmp_path)
    gate = SafetyGate(mem)
    try:
        fp = FastPathRouter(safety_gate=gate, handlers=OSHandlers())

        # 1. Lazy OfflineSttEngine init when groq_api_key="" or Groq fails
        lazy_inits: list[str] = []

        class _LazyOfflineStub:
            def __init__(self, *, config: SushiConfig, **_kw: Any) -> None:
                lazy_inits.append(str(config.speech_idle_ttl_s))

            async def transcribe(self, wav_bytes: bytes, *, language: str = "en") -> str:
                assert len(wav_bytes) > 44
                assert language == "en"
                return "what is the current time"

        monkeypatch.setattr(stt_mod, "OfflineSttEngine", _LazyOfflineStub)

        # 1a. Groq fails (503) + offline_stt_engine=None -> lazy-inited OfflineSttEngine succeeds
        pill = PresencePill(headless=True)
        cfg_groq_fail = SushiConfig(
            data_dir=tmp_path / "data",
            config_dir=tmp_path / "config",
            voice_backend="wispr",
            groq_api_key="gsk-fail-key",
        )
        bridge_1a = WisprBridge(
            config=cfg_groq_fail,
            fast_path=fp,
            presence_pill=pill,
            is_wispr_running_fn=lambda: True,
            hotkey_fn=lambda _hk: None,
            http_client_factory=lambda: httpx.AsyncClient(
                transport=httpx.MockTransport(lambda _r: httpx.Response(503, text="down"))
            ),
            pill_timeout_s=0.05,
            focus_settle_s=0.0,
        )
        res_1a = await bridge_1a.capture_and_route(wav_bytes=b"RIFF" + b"\x01\x00" * 500)
        assert res_1a.backend == "local_whisper"
        assert res_1a.fallback_used is True
        assert res_1a.text == "what is the current time"
        assert len(lazy_inits) == 1

        # 1b. Empty groq_api_key + empty Wispr + wav_bytes -> lazy OfflineSttEngine succeeds
        cfg_nokey = SushiConfig(
            data_dir=tmp_path / "data",
            config_dir=tmp_path / "config",
            voice_backend="wispr",
            groq_api_key="",
        )
        bridge_1b = WisprBridge(
            config=cfg_nokey,
            fast_path=fp,
            presence_pill=pill,
            is_wispr_running_fn=lambda: True,
            hotkey_fn=lambda _hk: None,
            pill_timeout_s=0.05,
            focus_settle_s=0.0,
        )
        res_1b = await bridge_1b.capture_and_route(wav_bytes=b"RIFF" + b"\x01\x00" * 500)
        assert res_1b.backend == "local_whisper"
        assert res_1b.fallback_used is True
        assert len(lazy_inits) == 2

        # 2. Genuine silence -> benign silent no-op, pill reset to IDLE, zero VOICE_BACKEND_ERROR
        pill.show_state(PresenceState.LISTENING, "Listening...")
        res_noop = await bridge_1b.capture_and_route()
        assert res_noop.silent_noop is True
        assert res_noop.text == ""
        assert pill._backend.state == PresenceState.IDLE  # type: ignore[attr-defined]

        # 3. VoiceWakeWorker + AudioBus with quiet speech (rms~0.004 < old 0.015 threshold) -> Groq
        pill_opened = threading.Event()
        speech_done = threading.Event()
        groq_reqs: list[bytes] = []

        class _SilentEmptyPill:
            def focus(self) -> None:
                pill_opened.set()

            def await_text(self, timeout_s: float, **_kw: Any) -> str:
                del timeout_s
                speech_done.wait(timeout=1.5)
                return ""

            def hide_input(self) -> None:
                return None

            def show_state(self, state: PresenceState, status_text: str = "") -> None:
                pill.show_state(state, status_text)

            def destroy(self) -> None:
                return None

        t_blk = np.arange(clap_mod.BLOCK_SAMPLES, dtype=np.float32) / 16_000
        # Quiet 0.006 peak (~0.0042 RMS) speech: below 0.015 old floor, well above 0.003 quiet floor
        quiet_speech_blk = (0.006 * np.sin(2.0 * np.pi * 220.0 * t_blk) * 32767.0).astype(
            np.int16
        )
        clap_pair = np.concatenate(
            [
                _silence(64),
                _make_clap_impulse(30, 0.8),
                _silence(240),
                _make_clap_impulse(30, 0.8),
                _silence(96),
            ]
        )
        clap_blocks = [
            clap_pair[i : i + clap_mod.BLOCK_SAMPLES]
            for i in range(0, clap_pair.size, clap_mod.BLOCK_SAMPLES)
        ]

        cfg_groq_ok = SushiConfig(
            data_dir=tmp_path / "data",
            config_dir=tmp_path / "config",
            voice_backend="wispr",
            groq_api_key="gsk-ok-key",
        )
        bridge_quiet = WisprBridge(
            config=cfg_groq_ok,
            fast_path=fp,
            presence_pill=_SilentEmptyPill(),  # type: ignore[arg-type]
            is_wispr_running_fn=lambda: True,
            hotkey_fn=lambda _hk: None,
            http_client_factory=lambda: httpx.AsyncClient(
                transport=httpx.MockTransport(
                    lambda req: (
                        groq_reqs.append(req.content),
                        httpx.Response(200, json={"text": "what is the current time"}),
                    )[1]
                )
            ),
            focus_settle_s=0.0,
        )
        bus = AudioBus(output_backend=_HeadlessOutputBackend(), block_source=lambda: iter(()))
        bus.set_mode(AudioBusMode.PASSIVE_WAKE)

        def _mic_gen(**_kw: Any) -> Any:
            for blk in clap_blocks:
                yield np.pad(blk, (0, max(0, clap_mod.BLOCK_SAMPLES - blk.size)))
            pill_opened.wait(timeout=1.5)
            time.sleep(0.05)
            for _ in range(5):
                yield np.zeros(clap_mod.BLOCK_SAMPLES, dtype=np.int16)
            for _ in range(4):
                yield quiet_speech_blk
            speech_done.set()
            while True:
                time.sleep(0.02)
                yield np.zeros(clap_mod.BLOCK_SAMPLES, dtype=np.int16)

        monkeypatch.setattr(clap_mod, "iter_microphone_blocks", _mic_gen)
        caplog.set_level(logging.INFO, logger="sushi.voice.clap_vad")
        worker = clap_mod.VoiceWakeWorker(
            bridge=bridge_quiet,
            audio_bus=bus,
            detector_factory=lambda: clap_mod.DoubleClapDetector(cooldown_s=0.0),
        )
        worker.start()
        try:
            deadline = asyncio.get_running_loop().time() + 2.5
            while asyncio.get_running_loop().time() < deadline:
                if pill_opened.is_set() and speech_done.is_set() and not worker._dispatch_tasks:
                    break
                await asyncio.sleep(0.02)
            for t in list(worker._dispatch_tasks):
                await asyncio.wait_for(t, timeout=2.0)
        finally:
            speech_done.set()
            await worker.stop()
            await bus.stop()

        assert len(groq_reqs) == 1
        assert not any(
            "VOICE_BACKEND_ERROR" in r.getMessage() or "dispatch_failed" in r.getMessage()
            for r in caplog.records
        )
        pill.close()
    finally:
        gate.close()
        mem.close()

