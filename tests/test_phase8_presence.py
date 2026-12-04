"""Red-first TDD tests for Phase 8 Slice 1: Native Windows Presence, DPI/ORT guard & Config."""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from sushi import main as sushi_main
from sushi.core.config import BannedModelError, ConfigError, SushiConfig, load_config
from sushi.core.memory import MemoryStore


def _make_memory(tmp_path: Path) -> MemoryStore:
    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("# SOUL\nTest", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("# USER\nOwner", encoding="utf-8")
    return MemoryStore(data_dir=data_dir, config_dir=cfg_dir, root_dir=tmp_path)


def test_phase8_config_defaults_validation_and_env_example_parity(tmp_path: Path) -> None:
    """SushiConfig parses/validates all Phase 8 keys and matches .env.example."""
    cfg = load_config(env_file=tmp_path / "missing.env", environ={})
    assert cfg.tray_enabled is True
    assert cfg.pill_hotkey == "ctrl+alt+s"
    assert cfg.extension_id == ""
    assert cfg.wakeword_model == "data/models/hey_sushi.onnx"
    assert cfg.wakeword_threshold == pytest.approx(0.5)
    assert cfg.wakeword_cooldown_s == pytest.approx(2.0)
    assert cfg.speech_idle_ttl_s == pytest.approx(75.0)
    assert cfg.tts_backend == "piper"
    assert cfg.piper_voice == "en_US-lessac-low"
    assert cfg.live_model == "gemini-3.8-live"
    assert cfg.live_duplex is False
    assert cfg.live_screen_fps == pytest.approx(1.0)

    custom = load_config(
        env_file=tmp_path / "missing.env",
        environ={
            "SUSHI_TRAY_ENABLED": "false",
            "SUSHI_PILL_HOTKEY": "ctrl+shift+space",
            "SUSHI_EXTENSION_ID": "abcdefghijklmnopabcdefghijklmnop",
            "SUSHI_WAKEWORD_MODEL": "data/models/custom.onnx",
            "SUSHI_WAKEWORD_THRESHOLD": "0.65",
            "SUSHI_WAKEWORD_COOLDOWN_S": "3.0",
            "SUSHI_SPEECH_IDLE_TTL_S": "90.0",
            "SUSHI_TTS_BACKEND": "kokoro",
            "SUSHI_PIPER_VOICE": "en_GB-alan-medium",
            "SUSHI_LIVE_MODEL": "gemini-3.8-live",
            "SUSHI_LIVE_DUPLEX": "true",
            "SUSHI_LIVE_SCREEN_FPS": "0.5",
            "VOICE_BACKEND": "local_whisper",
        },
    )
    assert custom.tray_enabled is False
    assert custom.tts_backend == "kokoro"
    assert custom.live_duplex is True
    assert custom.voice_backend == "local_whisper"
    assert custom.live_screen_fps == pytest.approx(0.5)

    with pytest.raises(ConfigError, match="SUSHI_TTS_BACKEND"):
        load_config(env_file=tmp_path / "missing.env", environ={"SUSHI_TTS_BACKEND": "coqui"})
    with pytest.raises(ConfigError, match="SUSHI_SPEECH_IDLE_TTL_S"):
        load_config(env_file=tmp_path / "missing.env", environ={"SUSHI_SPEECH_IDLE_TTL_S": "0"})
    with pytest.raises(ConfigError, match="SUSHI_LIVE_SCREEN_FPS"):
        load_config(env_file=tmp_path / "missing.env", environ={"SUSHI_LIVE_SCREEN_FPS": "15"})
    with pytest.raises(BannedModelError):
        load_config(
            env_file=tmp_path / "missing.env",
            environ={"SUSHI_LIVE_MODEL": "gemini-2.0-flash-exp"},
        )

    env_example = (Path(__file__).resolve().parent.parent / ".env.example").read_text(
        encoding="utf-8"
    )
    for key in (
        "SUSHI_TRAY_ENABLED",
        "SUSHI_PILL_HOTKEY",
        "SUSHI_EXTENSION_ID",
        "SUSHI_WAKEWORD_MODEL",
        "SUSHI_SPEECH_IDLE_TTL_S",
        "SUSHI_TTS_BACKEND",
        "SUSHI_PIPER_VOICE",
        "SUSHI_LIVE_MODEL",
        "SUSHI_LIVE_DUPLEX",
        "SUSHI_LIVE_SCREEN_FPS",
    ):
        assert f"{key}=" in env_example


def test_pyproject_phase8_deps_and_zero_torch() -> None:
    """pyproject.toml declares Phase 8 zero-torch dependencies and kokoro extra."""
    pyproject_text = (Path(__file__).resolve().parent.parent / "pyproject.toml").read_text(
        encoding="utf-8"
    )
    for pkg in (
        "pillow>=13.0.0",
        "google-genai>=3.7.0",
        "websockets>=17.4",
        "miniaudio>=1.73",
        "faster-whisper>=1.2.1",
        "ctranslate2>=4.9.1",
        "piper-tts>=1.8.0",
        "kokoro-onnx>=0.6.1",
    ):
        assert pkg in pyproject_text
    for banned in ("torch", "torchaudio", "tflite-runtime", "scikit-learn", "openwakeword"):
        assert banned not in pyproject_text.lower()


def test_dpi_and_ort_dll_preflight_and_shadowing_guard(tmp_path: Path) -> None:
    """dpi_and_dll sets Per-Monitor v2 DPI, adds DLL dirs, and rejects System32 ORT shadowing."""
    from sushi.presence.dpi_and_dll import (
        OrtShadowingError,
        init_dpi_and_ort_dll_guard,
        validate_ort_dll_path,
    )

    dpi_calls: list[int] = []
    dll_dirs: list[Path] = []
    fake_venv = tmp_path / ".venv"
    (fake_venv / "Scripts").mkdir(parents=True)
    (fake_venv / "Lib" / "site-packages" / "onnxruntime" / "capi").mkdir(parents=True)

    report = init_dpi_and_ort_dll_guard(
        is_windows=True,
        prefix_dir=fake_venv,
        set_dpi_fn=lambda ctx: dpi_calls.append(ctx) or True,
        add_dll_dir_fn=lambda p: dll_dirs.append(Path(p)),
        loaded_dll_paths=[
            str(fake_venv / "Lib" / "site-packages" / "onnxruntime" / "capi" / "onnxruntime.dll")
        ],
    )
    assert dpi_calls == [-4]
    assert report.dpi_aware is True
    assert any(p.name == "Scripts" for p in dll_dirs)
    assert any(p.name == "capi" for p in dll_dirs)
    assert report.ort_dll_path is not None

    with pytest.raises(OrtShadowingError) as exc_info:
        validate_ort_dll_path([r"C:\Windows\System32\onnxruntime.dll"])
    assert exc_info.value.error_code == "WIN11_ORT_DLL_SHADOWED"


def test_tray_and_pill_headless_focus_discipline_taskbar_recovery_and_nim_delete() -> None:
    """TrayController & PresencePill preserve WS_EX_NOACTIVATE, recover icon, and NIM_DELETE."""
    from sushi.presence.pill import WS_EX_NOACTIVATE, PresencePill, PresenceState
    from sushi.presence.tray import TrayController

    tray_events: list[tuple[str, Any]] = []

    class _FakeTrayBackend:
        def __init__(self) -> None:
            self._on_taskbar: Any = None
            self._on_cmd: Any = None

        def create_tray_icon(
            self,
            tooltip: str,
            state: PresenceState,
            menu_items: Any,
            on_command: Any,
            on_taskbar_created: Any,
            on_click: Any,
        ) -> int:
            del menu_items, on_click
            self._on_cmd = on_command
            self._on_taskbar = on_taskbar_created
            tray_events.append(("create", (tooltip, state)))
            return 101

        def update_tray_icon(self, handle: int, state: PresenceState, tooltip: str) -> None:
            tray_events.append(("update", (handle, state, tooltip)))

        def show_balloon(self, handle: int, title: str, message: str) -> None:
            tray_events.append(("balloon", (handle, title, message)))

        def pump_messages(self, handle: int, stop_event: threading.Event) -> None:
            del handle
            stop_event.wait(timeout=2.0)

        def delete_tray_icon(self, handle: int) -> None:
            tray_events.append(("nim_delete", handle))

    pill_events: list[tuple[str, Any]] = []

    class _FakePillBackend:
        def __init__(self) -> None:
            self.noactivate = True
            self.edit_text = "what is the current time"
            self._on_submit: Any = None

        def create_pill_window(
            self,
            ex_style: int,
            width: int,
            height: int,
            on_submit: Any,
            on_click: Any,
            on_escape: Any,
            on_hotkey: Any,
            hotkey: str,
        ) -> int:
            del width, height, on_click, on_escape, on_hotkey, hotkey
            self._on_submit = on_submit
            pill_events.append(("create", ex_style))
            return 202

        def render_pill(
            self,
            hwnd: int,
            state: PresenceState,
            label: str,
            input_visible: bool,
            dpi_scale: float,
        ) -> None:
            pill_events.append(("render", (hwnd, state, label, input_visible, dpi_scale)))

        noactivate_false_ev = threading.Event()

        def set_noactivate(self, hwnd: int, noactivate: bool) -> None:
            self.noactivate = noactivate
            pill_events.append(("noactivate", (hwnd, noactivate)))
            if not noactivate:
                self.noactivate_false_ev.set()

        def get_edit_text(self, hwnd: int) -> str:
            del hwnd
            return self.edit_text

        def clear_edit_text(self, hwnd: int) -> None:
            del hwnd

        def pump_until_closed(self, hwnd: int, stop_event: threading.Event) -> None:
            del hwnd
            stop_event.wait(timeout=2.0)

        def destroy_pill_window(self, hwnd: int) -> None:
            pill_events.append(("destroy", hwnd))

    actions_triggered: list[str] = []
    tray_backend = _FakeTrayBackend()
    tray = TrayController(
        backend=tray_backend,
        on_action=lambda act: actions_triggered.append(act),
    )
    pill_backend = _FakePillBackend()
    pill = PresencePill(backend=pill_backend)

    tray.start()
    pill.show_state(PresenceState.IDLE, "Ready")
    pill.show_state(PresenceState.LISTENING, "Listening...")
    pill.show_state(PresenceState.THINKING, "Thinking...")
    pill.show_state(PresenceState.SPEAKING, "Speaking...")

    # Idle/voice transitions must NEVER clear WS_EX_NOACTIVATE
    assert pill_events[0][0] == "create"
    assert (pill_events[0][1] & WS_EX_NOACTIVATE) == WS_EX_NOACTIVATE
    assert pill_backend.noactivate is True
    assert not any(ev[0] == "noactivate" and ev[1][1] is False for ev in pill_events)

    # TaskbarCreated recovery re-registers the tray icon
    assert tray_backend._on_taskbar is not None
    tray_backend._on_taskbar()
    assert sum(1 for ev in tray_events if ev[0] == "create") >= 2

    # Quick action dispatch works cleanly
    assert tray_backend._on_cmd is not None
    tray_backend._on_cmd("toggle_wake")
    assert actions_triggered == ["toggle_wake"]

    # Explicit dictation clears NOACTIVATE, captures text, and restores NOACTIVATE
    def _submit_soon() -> None:
        pill_backend.noactivate_false_ev.wait(timeout=1.5)
        pill_backend._on_submit("what is the current time")

    threading.Thread(target=_submit_soon, daemon=True).start()
    captured = pill.request_dictation_focus(timeout_s=1.0)
    assert captured == "what is the current time"
    noact_changes = [ev[1][1] for ev in pill_events if ev[0] == "noactivate"]
    assert False in noact_changes
    assert noact_changes[-1] is True

    tray.stop()
    pill.close()
    assert ("nim_delete", 101) in tray_events
    assert ("destroy", 202) in pill_events


async def test_native_red_modal_approve_deny_and_fail_closed_timeout() -> None:
    """NativeRedModal resolves Approve/Deny and fails closed on 120s/short timeout."""
    from sushi.presence.red_modal import NativeRedModal

    class _FakeModalBackend:
        def __init__(self, decision: str, delay_s: float = 0.0) -> None:
            self._decision = decision
            self._delay_s = delay_s

        def show_red_modal(
            self,
            *,
            request_id: str,
            action: str,
            summary: str,
            timeout_s: float,
        ) -> str:
            del request_id, action, summary, timeout_s
            if self._delay_s > 0:
                time.sleep(self._delay_s)
            return self._decision

    approve_modal = NativeRedModal(backend=_FakeModalBackend("approve"))
    res_ok = await approve_modal.prompt_approval("req-1", action="delete_file", summary="Delete x")
    assert res_ok.decision == "approve"

    deny_modal = NativeRedModal(backend=_FakeModalBackend("deny"))
    res_no = await deny_modal.prompt_approval("req-2", action="delete_file", summary="Delete x")
    assert res_no.decision == "deny"

    timeout_modal = NativeRedModal(backend=_FakeModalBackend("approve", delay_s=0.3))
    res_to = await timeout_modal.prompt_approval(
        "req-3", action="delete_file", summary="Delete x", timeout_s=0.05
    )
    assert res_to.decision == "timeout"


def test_presence_endpoints_pairing_status_action_and_ipc_client(tmp_path: Path) -> None:
    """Pairing claim enforces single-use + lockout; status/action require auth & route fast-path."""
    from sushi.presence.ipc_client import LoopbackIpcClient
    from sushi.presence.pill import PresencePill
    from sushi.presence.tray import TrayController
    from sushi.server.app import create_app

    class _NoopTray(TrayController):
        def __init__(self) -> None:
            super().__init__(headless=True)
            self.codes: list[str] = []

        def show_pairing_code(self, code: str, ttl_s: float) -> None:
            self.codes.append(code)
            super().show_pairing_code(code, ttl_s)

    cfg = SushiConfig(
        data_dir=tmp_path / "data",
        config_dir=tmp_path / "config",
        app_secret="super-secret-presence-token",
        extension_id="abcdefghijklmnopabcdefghijklmnop",
        tray_enabled=False,
    )
    mem = _make_memory(tmp_path)
    tray = _NoopTray()
    pill = PresencePill(headless=True)
    app = create_app(
        cfg,
        memory=mem,
        tray_controller=tray,
        presence_pill=pill,
    )

    try:
        with TestClient(app, client=("127.0.0.1", 50000)) as client:
            # Unauthenticated status/action rejected
            assert client.get("/api/presence/status").status_code == 401
            assert (
                client.post("/api/presence/action", json={"action": "toggle_wake"}).status_code
                == 401
            )

            # Create pairing ticket with Bearer auth
            auth_headers = {"Authorization": f"Bearer {cfg.app_secret}"}
            create_resp = client.post("/api/presence/pair/create", headers=auth_headers)
            assert create_resp.status_code == 200
            code = create_resp.json()["code"]
            assert len(code) == 6 and code.isdigit()
            assert code in tray.codes

            # Wrong code fails 401; correct code claims once and immediately invalidates
            bad_claim = client.post("/api/presence/pair/claim", json={"code": "000000"})
            assert bad_claim.status_code == 401

            good_claim = client.post(
                "/api/presence/pair/claim",
                json={"code": code},
                headers={"Origin": f"chrome-extension://{cfg.extension_id}"},
            )
            assert good_claim.status_code == 200
            assert good_claim.json()["secret"] == cfg.app_secret
            assert good_claim.json()["extension_id"] == cfg.extension_id

            # Replay of claimed code fails 401
            replay_claim = client.post("/api/presence/pair/claim", json={"code": code})
            assert replay_claim.status_code == 401

            # Authenticated status + Pill command fast-path (< 50 ms)
            status_resp = client.get("/api/presence/status", headers=auth_headers)
            assert status_resp.status_code == 200
            body = status_resp.json()
            assert body["state"] == "idle"
            assert body["active_speech_worker"] == "none"
            assert body["tree_rss_mb"] > 0

            t0 = time.perf_counter()
            cmd_resp = client.post(
                "/api/presence/action",
                headers=auth_headers,
                json={"action": "pill_command", "text": "what is the current time"},
            )
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            assert cmd_resp.status_code == 200
            cmd_json = cmd_resp.json()
            assert cmd_json["fast_path_matched"] is True
            assert elapsed_ms < 50.0

            # Lockout after repeated failed claims
            for _ in range(5):
                client.post("/api/presence/pair/claim", json={"code": "999999"})
            locked_resp = client.post("/api/presence/pair/claim", json={"code": "999999"})
            assert locked_resp.status_code == 429

        # Non-loopback client cannot claim pairing codes (403)
        with TestClient(app, client=("203.0.113.55", 50000)) as remote_client:
            assert (
                remote_client.post("/api/presence/pair/claim", json={"code": "123456"}).status_code
                == 403
            )

        # LoopbackIpcClient never leaks secret in logs/repr
        ipc = LoopbackIpcClient(app_secret=cfg.app_secret)
        assert cfg.app_secret not in repr(ipc)
    finally:
        mem.close()


def test_cli_with_tray_flag_and_isolated_presence_rss_under_25mb(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """`sushi start --with-tray` sets tray_enabled=True, and Tray+Pill RSS delta <= 25 MB."""
    captured: dict[str, Any] = {}

    def _fake_run_server(cfg: SushiConfig, *, host: str, port: int) -> int:
        captured["cfg"] = cfg
        captured["host"] = host
        captured["port"] = port
        return 0

    monkeypatch.setattr("sushi._run_server", _fake_run_server)
    env_path = tmp_path / ".env"
    env_path.write_text("SUSHI_TRAY_ENABLED=false\n", encoding="utf-8")
    rc = sushi_main(["start", "--with-tray", "--env-file", str(env_path)])
    assert rc == 0
    assert captured["cfg"].tray_enabled is True

    # Measure isolated RSS delta of importing & running headless TrayController + PresencePill
    probe_code = (
        "import json, psutil; "
        "p = psutil.Process(); "
        "base = p.memory_info().rss / (1024*1024); "
        "from sushi.presence import TrayController, PresencePill, PresenceState; "
        "t = TrayController(headless=True); pill = PresencePill(headless=True); "
        "t.start(); pill.show_state(PresenceState.IDLE, 'Ready'); "
        "after = p.memory_info().rss / (1024*1024); "
        "t.stop(); pill.close(); "
        "print(json.dumps({'delta_mb': round(after - base, 3)}))"
    )
    proc = subprocess.run(
        [sys.executable, "-c", probe_code],
        capture_output=True,
        text=True,
        check=True,
    )
    delta_mb = float(json.loads(proc.stdout.strip())["delta_mb"])
    assert delta_mb <= 25.0


def test_loopback_ipc_client_authenticates_without_secret_leaks() -> None:
    """LoopbackIpcClient enforces loopback URL and authenticates with Bearer secret."""
    import httpx

    from sushi.presence.ipc_client import LoopbackIpcClient

    with pytest.raises(ValueError, match="loopback"):
        LoopbackIpcClient(app_secret="sec", base_url="http://example.com:8090")

    seen_headers: dict[str, str] = {}

    def _handler(request: httpx.Request) -> httpx.Response:
        seen_headers.update(dict(request.headers))
        return httpx.Response(200, json={"state": "idle", "tree_rss_mb": 70.0})

    transport = httpx.MockTransport(_handler)
    client = LoopbackIpcClient(
        app_secret="my-secret-xyz",
        http_client=httpx.AsyncClient(transport=transport),
    )

    async def _run() -> dict[str, Any]:
        try:
            return await client.get_status()
        finally:
            await client.aclose()

    data = asyncio.run(_run())
    assert data["state"] == "idle"
    assert seen_headers.get("authorization") == "Bearer my-secret-xyz"
