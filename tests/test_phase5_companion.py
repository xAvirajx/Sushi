"""Phase 5 TDD tests: virtual pointer, numbered controls, Amber voice Allow, i18n, audit fixes."""

from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from fastapi.testclient import TestClient

from sushi.body.fast_path import FastPathRouter, OSHandlers
from sushi.body.modes import DesktopAction, ExecutionMode
from sushi.body.safety import ExecutionRequest, SafetyGate
from sushi.core.config import SushiConfig
from sushi.core.memory import MemoryStore
from sushi.presence.annotation_overlay import OVERLAY_EX_STYLE, AnnotationOverlay
from sushi.presence.pill import WDA_EXCLUDEFROMCAPTURE


class _RecordingOverlayBackend:
    """In-memory layered overlay backend capturing rendered BGRA frames."""

    def __init__(self, width: int = 800, height: int = 600, dpi: float = 1.0) -> None:
        self.width = width
        self.height = height
        self.dpi = dpi
        self.ex_style: int = 0
        self.wda_affinity: int = 0
        self.frames: list[tuple[int, int, bytes]] = []
        self.visible: list[bool] = []
        self.destroyed = False

    def get_monitor_metrics(self) -> tuple[int, int, int, int, float]:
        return (0, 0, self.width, self.height, self.dpi)

    def get_cursor_pos(self) -> tuple[int, int]:
        return (self.width // 2, self.height // 2)

    def create_overlay_window(self, ex_style: int, x: int, y: int, w: int, h: int) -> int:
        self.ex_style = ex_style
        return 0xCAFE

    def set_window_display_affinity(self, hwnd: int, affinity: int) -> bool:
        self.wda_affinity = affinity
        return True

    def update_layered_bitmap(
        self, hwnd: int, width: int, height: int, premul_bgra: bytes
    ) -> bool:
        self.frames.append((width, height, premul_bgra))
        return True

    def set_visible(self, hwnd: int, visible: bool) -> None:
        self.visible.append(visible)

    def destroy_window(self, hwnd: int) -> None:
        self.destroyed = True


def _make_memory(tmp_path: Path) -> MemoryStore:
    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("# SOUL\nTest", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("# USER\nOwner", encoding="utf-8")
    return MemoryStore(data_dir=data_dir, config_dir=cfg_dir, root_dir=tmp_path)


# ---------------------------------------------------------------------------
# 1. Optional Virtual Pointer Overlay
# ---------------------------------------------------------------------------


def test_annotation_overlay_virtual_pointer_renders_and_clears() -> None:
    backend = _RecordingOverlayBackend(800, 600)
    overlay = AnnotationOverlay(backend=backend)
    assert overlay.virtual_pointer_enabled is False
    overlay.set_virtual_pointer_enabled(True)
    assert overlay.virtual_pointer_enabled is True

    msg = overlay.show_virtual_pointer(500, 500, label="Sushi")
    assert "pointer" in msg.lower()
    assert backend.ex_style == OVERLAY_EX_STYLE
    assert backend.wda_affinity == WDA_EXCLUDEFROMCAPTURE
    assert backend.frames
    w, h, bgra = backend.frames[-1]
    assert (w, h) == (800, 600)
    assert any(b != 0 for b in bgra)
    assert backend.visible[-1] is True

    # Tool action dispatch
    overlay.handle_tool_action("virtual_pointer", {"x": 250, "y": 300, "label": "Click"})
    assert len(backend.frames) >= 2

    overlay.clear_virtual_pointer()
    assert overlay.primitive_count == 0
    assert backend.visible[-1] is False


@pytest.mark.asyncio
async def test_executor_virtual_pointer_updates_overlay_without_moving_mouse(
    tmp_path: Path,
) -> None:
    from sushi.body.executor import ActionExecutor
    from sushi.vision.observer import ActiveWindowMeta, DesktopObservation, UiaControlRecord

    mem = _make_memory(tmp_path)
    gate = SafetyGate(memory=mem, default_ttl_seconds=0.2)
    backend = _RecordingOverlayBackend(1000, 1000)
    overlay = AnnotationOverlay(backend=backend)
    mouse_moves: list[tuple[int, int]] = []

    class _FakeUia:
        def uia_invoke(
            self,
            *,
            runtime_id: list[int] | None = None,
            hwnd: int | None = None,
            automation_id: str | None = None,
            timeout_ms: int = 150,
        ) -> dict[str, Any]:
            return {"ok": True, "pattern": "Invoke"}

    obs = DesktopObservation(
        timestamp=0.0,
        window=ActiveWindowMeta(
            hwnd=1234,
            pid=99,
            process_name="notepad.exe",
            title="Notes",
            bbox_screen=(0, 0, 1000, 1000),
            dpi_scale=1.0,
        ),
        frame_hash=0,
        frame_unchanged=False,
        raw_frame=b"",
        som_frame=b"",
        image_format="png",
        width=1000,
        height=1000,
        source_width=1000,
        source_height=1000,
        origin_x=0,
        origin_y=0,
        dpi_scale=1.0,
        controls=(
            UiaControlRecord(
                id=2,
                hwnd=1234,
                runtime_id=(1, 2),
                name="Save",
                control_type="Button",
                automation_id="btn_save",
                class_name="Button",
                value=None,
                bbox_screen=(100, 200, 220, 260),
                bbox_normalized=(0.1, 0.2, 0.22, 0.26),
                is_enabled=True,
                is_offscreen=False,
                is_password=False,
                supported_patterns=("Invoke",),
                has_keyboard_focus=False,
            ),
        ),
        controls_text="#2 [Button] Save",
    )

    executor = ActionExecutor(
        safety_gate=gate,
        observe_fn=lambda: obs,
        uia_actions_backend=_FakeUia(),
        overlay=overlay,
        mouse_move_fn=lambda x, y, **kw: mouse_moves.append((x, y)),
        mouse_click_fn=lambda x, y, **kw: mouse_moves.append((x, y)),
        virtual_pointer_enabled=True,
        default_mode=ExecutionMode.BACKGROUND,
    )
    try:
        res = await executor.execute(
            DesktopAction(action_type="click", target_id=2),
            mode=ExecutionMode.BACKGROUND,
        )
        assert res.ok is True
        assert mouse_moves == []
        assert backend.frames, "Virtual pointer should have rendered on overlay"
    finally:
        mem.close()


# ---------------------------------------------------------------------------
# 2. Numbered UI Controls ("show numbers", "click 2")
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_fast_path_show_hide_and_click_numbered_controls_via_safety_gate(
    tmp_path: Path,
) -> None:
    mem = _make_memory(tmp_path)
    gate = SafetyGate(memory=mem, default_ttl_seconds=0.2)
    calls: list[Any] = []

    async def _label_cb() -> str:
        calls.append("show")
        return "Showing 3 numbered controls."

    async def _hide_cb() -> str:
        calls.append("hide")
        return "Numbered controls hidden."

    async def _click_cb(num: int) -> str:
        calls.append(("click", num))
        return f"Clicked control #{num}."

    router = FastPathRouter(
        safety_gate=gate,
        handlers=OSHandlers(
            label_fn=_label_cb,
            hide_label_fn=_hide_cb,
            click_number_fn=_click_cb,
            resolve_number_label_fn=lambda n: "Delete Account" if n == 9 else f"Button {n}",
        ),
    )
    try:
        r_show = await router.handle("show numbers")
        assert r_show.matched is True
        assert r_show.intent == "show_labels"
        assert "show" in calls

        r_click = await router.handle("click 2")
        assert r_click.matched is True
        assert r_click.intent == "click_number"
        assert ("click", 2) in calls
        assert r_click.data["number"] == 2

        r_hash = await router.handle("click #3")
        assert r_hash.matched is True
        assert ("click", 3) in calls

        r_hide = await router.handle("hide numbers")
        assert r_hide.matched is True
        assert r_hide.intent == "hide_labels"
        assert "hide" in calls

        # Destructive numbered target MUST escalate to Red gate (never auto-execute)
        from sushi.body.safety import ApprovalTimeoutError

        with pytest.raises((ApprovalTimeoutError, Exception)):
            await asyncio.wait_for(router.handle("click 9"), timeout=0.4)
        assert ("click", 9) not in calls
    finally:
        mem.close()


# ---------------------------------------------------------------------------
# 3. Voice "Allow" for Amber Countdown ONLY (Red Strictly Click/Key-Only)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_safety_gate_confirm_event_accelerates_amber_only_never_red(
    tmp_path: Path,
) -> None:
    mem = _make_memory(tmp_path)
    gate = SafetyGate(memory=mem, default_ttl_seconds=0.35)
    try:
        # Amber countdown executes immediately when confirm_event is set
        confirm_ev = asyncio.Event()
        abort_ev = asyncio.Event()
        loop = asyncio.get_running_loop()
        loop.call_later(0.05, confirm_ev.set)

        req_amber = ExecutionRequest(
            tool_name="scroll",
            tier_level=1,
            args={"direction": "down"},
            session_id="s1",
            source="sidepanel",
            summary="Scroll down",
        )
        t0 = loop.time()
        res = await gate.gate_and_execute(
            req_amber,
            lambda: "scrolled",
            countdown_s=5.0,
            abort_event=abort_ev,
            confirm_event=confirm_ev,
        )
        elapsed = loop.time() - t0
        assert res.ok is True
        assert res.output == "scrolled"
        assert elapsed < 1.5

        # Abort ALWAYS wins over confirm_event if already set
        confirm_ev2 = asyncio.Event()
        abort_ev2 = asyncio.Event()
        abort_ev2.set()
        confirm_ev2.set()
        from sushi.body.safety import ApprovalDeniedError

        with pytest.raises(ApprovalDeniedError):
            await gate.gate_and_execute(
                req_amber,
                lambda: "should-not-run",
                countdown_s=2.0,
                abort_event=abort_ev2,
                confirm_event=confirm_ev2,
            )

        # Red tier MUST strictly ignore confirm_event and time out / require click/key
        red_confirm = asyncio.Event()
        red_confirm.set()
        req_red = ExecutionRequest(
            tool_name="delete_file",
            tier_level=0,
            args={"path": "important.txt"},
            session_id="s1",
            source="voice",
            summary="Delete important.txt",
        )
        from sushi.body.safety import ApprovalTimeoutError

        with pytest.raises(ApprovalTimeoutError):
            await gate.gate_and_execute(
                req_red,
                lambda: "DELETED",
                confirm_event=red_confirm,
                ttl_seconds=0.15,
            )
    finally:
        mem.close()


@pytest.mark.asyncio
async def test_server_voice_allow_confirms_amber_and_blocks_red(tmp_path: Path) -> None:
    from sushi.server.app import create_app

    mem = _make_memory(tmp_path)
    cfg = SushiConfig(
        data_dir=tmp_path / "data",
        config_dir=tmp_path / "config",
        app_secret="phase5-secret-123",
        amber_countdown_s=5.0,
        tray_enabled=False,
        wake_enabled=False,
        cron_enabled=False,
    )
    app = create_app(cfg, memory=mem)
    try:
        with TestClient(app) as client:
            headers = {"Authorization": "Bearer phase5-secret-123"}

            # 1. Start Amber countdown
            resp = client.post(
                "/api/sidepanel/amber",
                headers=headers,
                json={
                    "tab_id": 1,
                    "origin": "https://example.com",
                    "url": "https://example.com",
                    "action": "scroll",
                    "args": {"direction": "down"},
                    "user_trusted": True,
                },
            )
            assert resp.status_code == 200
            action_id = resp.json()["action_id"]

            # 2. Confirm via HTTP endpoint
            c_resp = client.post(
                f"/api/sidepanel/amber/{action_id}/confirm",
                headers=headers,
            )
            assert c_resp.status_code == 200
            assert c_resp.json()["confirmed"] is True

            # 3. Unknown ID returns confirmed=False
            c_miss = client.post(
                "/api/sidepanel/amber/nonexistent-id/confirm",
                headers=headers,
            )
            assert c_miss.status_code == 200
            assert c_miss.json()["confirmed"] is False

            # 4. Create a pending Red approval and ensure voice "allow" refuses it
            rec = mem.create_pending_approval(
                session_id="s1",
                tier="red",
                action="delete_file",
                summary="Delete critical report",
                details={"path": "report.pdf"},
                ttl_seconds=120.0,
            )
            fp_res = await app.state.fast_path.handle("allow")
            assert fp_res.matched is True
            assert fp_res.data.get("blocked_red") is True
            pending_ids = {p.request_id for p in mem.list_pending_approvals()}
            assert rec.request_id in pending_ids
    finally:
        mem.close()


# ---------------------------------------------------------------------------
# 4. UI & Voice Language Selection (i18n + STT/TTS config)
# ---------------------------------------------------------------------------


def test_language_settings_persistence_and_api(tmp_path: Path) -> None:
    from sushi.server.app import create_app
    from sushi.voice.stt_worker import resolve_stt_language_arg
    from sushi.voice.tts_engine import recommend_tts_backend

    assert resolve_stt_language_arg("en") == "en"
    assert resolve_stt_language_arg("hi") == "hi"
    assert resolve_stt_language_arg("hinglish") is None
    assert resolve_stt_language_arg("auto") is None

    mem = _make_memory(tmp_path)
    assert mem.get_language_settings() == {"ui_language": "en", "voice_language": "en"}
    saved = mem.set_language_settings(ui_language="hi", voice_language="hinglish")
    assert saved == {"ui_language": "hi", "voice_language": "hinglish"}
    assert mem.get_language_settings() == {"ui_language": "hi", "voice_language": "hinglish"}
    with pytest.raises(ValueError):
        mem.set_language_settings(ui_language="xx-invalid")

    cfg = SushiConfig(
        data_dir=tmp_path / "data",
        config_dir=tmp_path / "config",
        app_secret="lang-secret-123",
        tts_cloud_provider="fish",
        tts_cloud_api_key="dummy-key",
        tts_voice_id="voice-1",
        tray_enabled=False,
        wake_enabled=False,
        cron_enabled=False,
    )
    assert recommend_tts_backend("hello", cfg, voice_language="hi") == "cloud_clone"
    assert recommend_tts_backend("hello", cfg, voice_language="hinglish") == "cloud_clone"

    app = create_app(cfg, memory=mem)
    try:
        with TestClient(app) as client:
            headers = {"Authorization": "Bearer lang-secret-123"}
            get_r = client.get("/api/settings/language", headers=headers)
            assert get_r.status_code == 200
            data = get_r.json()
            assert data["ui_language"] == "hi"
            assert data["voice_language"] == "hinglish"
            assert data["stt_language_code"] is None

            post_r = client.post(
                "/api/settings/language",
                headers=headers,
                json={"ui_language": "hinglish", "voice_language": "hi"},
            )
            assert post_r.status_code == 200
            assert post_r.json()["ui_language"] == "hinglish"
            assert post_r.json()["voice_language"] == "hi"
            assert post_r.json()["stt_language_code"] == "hi"

            bad_r = client.post(
                "/api/settings/language",
                headers=headers,
                json={"ui_language": "klingon"},
            )
            assert bad_r.status_code == 400
    finally:
        mem.close()


def test_ui_html_and_js_have_language_selectors_i18n_and_csp_clean() -> None:
    repo_root = Path(__file__).resolve().parent.parent
    html = (repo_root / "src/sushi/server/static/index.html").read_text(encoding="utf-8")
    js = (repo_root / "src/sushi/server/static/app.js").read_text(encoding="utf-8")

    assert 'id="voice-nums-btn"' in html
    assert 'id="settings-ui-language-select"' in html
    assert 'id="settings-voice-language-select"' in html
    assert "I18N_MESSAGES" in js
    assert "voice_number_click" in js
    assert "innerHTML" not in js
    assert "outerHTML" not in js
    assert "insertAdjacentHTML" not in js
    assert "document.write" not in js
    assert ".style." not in js


@pytest.mark.asyncio
async def test_wispr_bridge_forwards_voice_language_and_skips_silent_wav(tmp_path: Path) -> None:
    from sushi.voice.clap_vad import pcm_to_wav_bytes
    from sushi.voice.wispr_bridge import WisprBridge

    mem = _make_memory(tmp_path)
    gate = SafetyGate(memory=mem, default_ttl_seconds=0.2)
    seen_langs: list[str] = []

    class _FakeStt:
        async def transcribe(self, wav_bytes: bytes, *, language: str = "en") -> str:
            seen_langs.append(language)
            return "time now"

        async def unload(self) -> None:
            return None

    cfg = SushiConfig(
        data_dir=tmp_path / "data",
        config_dir=tmp_path / "config",
        voice_backend="local_whisper",
        voice_language="hi",
    )
    bridge = WisprBridge(
        config=cfg,
        fast_path=FastPathRouter(safety_gate=gate),
        offline_stt_engine=_FakeStt(),
    )
    try:
        # 1. Silent all-zero PCM short-circuits cleanly without calling STT
        silent_wav = pcm_to_wav_bytes(np.zeros(1600, dtype=np.int16), sample_rate=16_000)
        silent_res = await bridge.capture_and_route(wav_bytes=silent_wav)
        assert silent_res.silent_noop is True
        assert seen_langs == []

        # 2. Non-silent PCM forwards configured voice_language="hi"
        tone = (np.sin(np.linspace(0, 100, 1600)) * 8000).astype(np.int16)
        tone_wav = pcm_to_wav_bytes(tone, sample_rate=16_000)
        res = await bridge.capture_and_route(wav_bytes=tone_wav)
        assert seen_langs == ["hi"]
        assert res.text == "time now"
    finally:
        mem.close()


# ---------------------------------------------------------------------------
# 5. Audit Fixes: hey_sushi.onnx verification, Realtek/stereo-mix, CORS OPTIONS
# ---------------------------------------------------------------------------


def test_wakeword_model_verification_and_status(tmp_path: Path) -> None:
    import importlib.util

    from sushi.voice.wakeword import WakeWordEngine

    script_path = Path(__file__).resolve().parent.parent / "scripts" / "download_voice_models.py"
    spec = importlib.util.spec_from_file_location("download_voice_models", script_path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    import sys

    sys.modules["download_voice_models"] = mod
    spec.loader.exec_module(mod)

    missing = tmp_path / "hey_sushi.onnx"
    assert mod.verify_wakeword_model(missing)["status"] == "optional_untrained"

    tiny = tmp_path / "tiny.onnx"
    tiny.write_bytes(b"abc")
    assert mod.verify_wakeword_model(tiny)["status"] == "too_small"

    blob = b"\x08\x07\x12\x00" + (b"x" * 2048)
    valid = tmp_path / "valid.onnx"
    valid.write_bytes(blob)
    good_sha = hashlib.sha256(blob).hexdigest()
    assert mod.verify_wakeword_model(valid, expected_sha256="0" * 64)["status"] == "sha256_mismatch"
    ok_res = mod.verify_wakeword_model(valid, expected_sha256=good_sha)
    assert ok_res["status"] == "ok"
    assert ok_res["sha256"] == good_sha

    engine = WakeWordEngine(model_path=missing)
    st = engine.wakeword_status()
    assert st["loaded"] is False
    assert st["status"] == "degraded_missing"
    assert st["fallback"] == "double_clap"
    assert "hey_sushi_wakeword_training.md" in st["guide"]


def test_realtek_stereo_mix_skip_best_channel_and_silence_detection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sushi.voice import clap_vad
    from sushi.voice.audio_bus import AudioBus, _HeadlessOutputBackend

    assert clap_vad._is_loopback_or_stereo_mix("Stereo Mix (Realtek High Definition Audio)") is True
    assert clap_vad._is_loopback_or_stereo_mix("What U Hear") is True
    assert clap_vad._is_loopback_or_stereo_mix("Microphone Array (Realtek(R) Audio)") is False

    # Dead left channel, active right channel -> pick right channel without halving
    left = np.zeros(512, dtype=np.int16)
    right = np.full(512, 10_000, dtype=np.int16)
    stereo = np.stack([left, right], axis=1)
    mono = clap_vad.stereo_to_mono_best_channel(stereo)
    assert mono.shape == (512,)
    assert int(np.mean(np.abs(mono))) >= 9_500

    # Silence detection
    assert clap_vad.is_silent_audio_pcm(np.zeros(512, dtype=np.int16)) is True
    assert clap_vad.is_silent_audio_pcm(mono) is False

    # Device selection skips Stereo Mix and chooses real mic array
    devices = [
        {
            "index": 0,
            "name": "Stereo Mix (Realtek Audio)",
            "max_input_channels": 2,
            "default_samplerate": 48000.0,
        },
        {
            "index": 1,
            "name": "Microphone Array (Realtek(R) Audio)",
            "max_input_channels": 2,
            "default_samplerate": 48000.0,
        },
    ]
    monkeypatch.setattr(
        clap_vad, "_pick_wasapi_default_input", lambda: (0, devices[0]["name"], 48000.0)
    )
    monkeypatch.setattr(
        clap_vad.sd,
        "query_devices",
        lambda dev=None, kind=None: devices if dev is None else devices[int(dev)],
    )
    monkeypatch.setattr(clap_vad.sd, "check_input_settings", lambda **kw: None)

    _sr, dev_idx, dev_name, _def_sr, _ch = clap_vad.select_input_stream_params_ex(device=None)
    assert dev_idx == 1
    assert "Microphone Array" in dev_name

    # AudioBus silent capture counter
    bus = AudioBus(output_backend=_HeadlessOutputBackend())
    for _ in range(10):
        bus.process_input_block(np.zeros(512, dtype=np.int16))
    assert bus.silent_block_count >= 10
    assert bus.is_capture_silent is True
    bus.process_input_block(mono)
    assert bus.is_capture_silent is False


def test_sidepanel_cors_options_preflight_edge_cases(tmp_path: Path) -> None:
    from sushi.server.app import create_app

    pinned_id = "gnpgmfhdlkepjppdkkjiieabkoibnhdb"
    chrome_origin = f"chrome-extension://{pinned_id}"
    edge_origin = f"extension://{pinned_id}"
    mem = _make_memory(tmp_path)
    cfg = SushiConfig(
        data_dir=tmp_path / "data",
        config_dir=tmp_path / "config",
        app_secret="cors-edge-secret-123",
        extension_id=pinned_id,
        tray_enabled=False,
        wake_enabled=False,
        cron_enabled=False,
    )
    app = create_app(cfg, memory=mem)
    try:
        with TestClient(app) as client:
            # 1. Chrome Private Network Access preflight on /api/sidepanel/* and /api/presence/*
            for path in ("/api/sidepanel/context", "/api/sidepanel/amber", "/api/presence/status"):
                pna = client.options(
                    path,
                    headers={
                        "Origin": chrome_origin,
                        "Access-Control-Request-Method": "POST",
                        "Access-Control-Request-Headers": (
                            "authorization, content-type, x-requested-with"
                        ),
                        "Access-Control-Request-Private-Network": "true",
                    },
                )
                assert pna.status_code == 204
                assert pna.headers.get("access-control-allow-origin") == chrome_origin
                assert pna.headers.get("access-control-allow-private-network") == "true"
                assert pna.headers.get("access-control-max-age") == "600"
                allow_hdrs = pna.headers.get("access-control-allow-headers", "").lower()
                assert "x-requested-with" in allow_hdrs

            # 2. Pinned extension with query/fragment Referer succeeds
            q_ref = client.options(
                "/api/sidepanel/context",
                headers={
                    "Origin": edge_origin,
                    "Referer": f"{edge_origin}?tab=4",
                    "Access-Control-Request-Method": "POST",
                },
            )
            assert q_ref.status_code == 204
            assert q_ref.headers.get("access-control-allow-origin") == edge_origin

            # 3. Null origin, lookalike extension, and evil origins stay strictly 403
            for bad_origin in (
                "null",
                f"chrome-extension://{pinned_id}-evil",
                "https://evil.example",
            ):
                bad = client.options(
                    "/api/sidepanel/context",
                    headers={
                        "Origin": bad_origin,
                        "Access-Control-Request-Private-Network": "true",
                    },
                )
                assert bad.status_code == 403
                assert "access-control-allow-origin" not in bad.headers
                assert "access-control-allow-private-network" not in bad.headers
    finally:
        mem.close()
