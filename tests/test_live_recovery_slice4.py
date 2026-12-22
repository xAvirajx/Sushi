"""Red-first tests for Live Recovery Slice 4: Live Voice tools, Tailscale /m & AudioBus."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest
from fastapi.testclient import TestClient

from sushi.body.desktop_tools import DesktopToolDispatcher
from sushi.body.fast_path import OSHandlers
from sushi.body.safety import SafetyGate
from sushi.core.config import SushiConfig, load_config
from sushi.core.memory import MemoryStore
from sushi.server.app import create_app
from sushi.voice.audio_bus import AudioBus, _HeadlessOutputBackend
from sushi.voice.live_session import (
    LiveSessionConfig,
    LiveVoiceSession,
    _live_tool_schemas,
)
from sushi.voice.reaper import IdleModelReaper


def test_live_tool_schemas_and_action_first_prompt() -> None:
    names = {d["name"] for d in _live_tool_schemas()}
    for required in (
        "execute_desktop_task",
        "guide_on_screen",
        "set_execution_mode",
        "respond_to_confirmation",
        "emergency_stop",
    ):
        assert required in names, f"Missing live tool {required}"

    cfg = LiveSessionConfig()
    prompt_low = cfg.system_instruction.lower()
    assert "execute_desktop_task" in prompt_low
    assert "never" in prompt_low and ("can't" in prompt_low or "cannot" in prompt_low)


@pytest.mark.asyncio
async def test_live_session_executes_all_five_skydive_tools_nonblocking(tmp_path: Path) -> None:
    mem = MemoryStore(data_dir=tmp_path / "data", config_dir=tmp_path / "config", root_dir=tmp_path)
    try:
        gate = SafetyGate(mem)
        cfg = SushiConfig(
            app_secret="live-secret-1234",
            gemini_api_key="AIza-test",
            data_dir=tmp_path / "data",
            config_dir=tmp_path / "config",
        )
        bus = AudioBus(output_backend=_HeadlessOutputBackend())
        reaper = IdleModelReaper()
        dispatcher = DesktopToolDispatcher(
            safety_gate=gate,
            handlers=OSHandlers(workspace_dir=tmp_path / "ws"),
            cua_bridge=SimpleNamespace(),  # type: ignore[arg-type]
        )

        called: list[tuple[str, Any]] = []
        sent_tool_responses: list[Any] = []
        ui_events: list[dict[str, Any]] = []

        class _FakeTransport:
            async def send_realtime_input(self, **_kw: Any) -> None:
                return None

            async def send_tool_response(self, *, function_responses: Any) -> None:
                sent_tool_responses.extend(function_responses)

            async def send_client_content(self, **_kw: Any) -> None:
                return None

            async def receive(self) -> Any:
                if False:
                    yield None

        async def _exec_task(instruction: str, mode: str | None = None) -> dict[str, Any]:
            called.append(("execute_desktop_task", (instruction, mode)))
            return {"ok": True, "summary": f"Ran {instruction}"}

        async def _guide(instruction: str) -> dict[str, Any]:
            called.append(("guide_on_screen", instruction))
            return {"ok": True, "guided": True}

        async def _set_mode(mode: str, private_app: str | None = None) -> dict[str, Any]:
            called.append(("set_execution_mode", (mode, private_app)))
            return {"ok": True, "execution_mode": mode}

        async def _confirm(approved: bool) -> dict[str, Any]:
            called.append(("respond_to_confirmation", approved))
            return {"ok": True, "approved": approved}

        async def _estop() -> dict[str, Any]:
            called.append(("emergency_stop", True))
            return {"ok": True, "aborted": True}

        sess = LiveVoiceSession(
            config=cfg,
            audio_bus=bus,
            reaper=reaper,
            dispatcher=dispatcher,
            safety_gate=gate,
            on_event=lambda ev: ui_events.append(ev),
            execute_desktop_task_fn=_exec_task,
            guide_on_screen_fn=_guide,
            set_execution_mode_fn=_set_mode,
            respond_to_confirmation_fn=_confirm,
            emergency_stop_fn=_estop,
        )
        sess._transport = _FakeTransport()
        sess._running = True

        msg = SimpleNamespace(
            session_resumption_update=None,
            server_content=None,
            go_away=None,
            tool_call_cancellation=None,
            tool_call=SimpleNamespace(
                function_calls=[
                    SimpleNamespace(
                        id="c1",
                        name="execute_desktop_task",
                        args={"instruction": "open calculator", "mode": "drive"},
                    ),
                    SimpleNamespace(
                        id="c2", name="guide_on_screen", args={"instruction": "click File"}
                    ),
                    SimpleNamespace(
                        id="c3",
                        name="set_execution_mode",
                        args={"mode": "take over"},
                    ),
                    SimpleNamespace(
                        id="c4", name="respond_to_confirmation", args={"approved": True}
                    ),
                    SimpleNamespace(id="c5", name="emergency_stop", args={}),
                ]
            ),
        )
        await sess._handle_server_message(msg)
        await asyncio.sleep(0.05)

        names_called = {c[0] for c in called}
        assert names_called == {
            "execute_desktop_task",
            "guide_on_screen",
            "set_execution_mode",
            "respond_to_confirmation",
            "emergency_stop",
        }
        assert len(sent_tool_responses) == 5
        assert any(ev.get("type") == "live_tool_status" for ev in ui_events)
    finally:
        mem.close()


def test_tailscale_serve_mobile_200_and_evil_host_403_in_local_mode(tmp_path: Path) -> None:
    cfg = SushiConfig(
        app_secret="ts-secret-1234",
        gemini_api_key="AIza-test",
        data_dir=tmp_path / "data",
        config_dir=tmp_path / "config",
    )
    mem = MemoryStore(data_dir=cfg.data_dir, config_dir=cfg.config_dir, root_dir=tmp_path)
    try:
        app = create_app(cfg, memory=mem)
        client = TestClient(app)

        ts_headers = {"Host": "desktop-6cj1f44.tail5469ba.ts.net"}
        assert client.get("/m", headers=ts_headers).status_code == 200
        assert client.get("/sw.js", headers=ts_headers).status_code == 200
        assert client.get("/favicon.ico", headers=ts_headers).status_code in {200, 204}
        assert client.get("/api/health", headers=ts_headers).status_code == 200

        ts_ip_headers = {"Host": "100.87.167.74:8090"}
        assert client.get("/m", headers=ts_ip_headers).status_code == 200

        # Evil Host and Origin MUST stay 403 Forbidden
        assert client.get("/m", headers={"Host": "evil.example:8090"}).status_code == 403
        assert (
            client.get(
                "/api/health",
                headers={"Host": "127.0.0.1:8090", "Origin": "https://evil.example"},
            ).status_code
            == 403
        )
    finally:
        mem.close()


def test_sushi_tailscale_hostname_env_alias(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TAILSCALE_HOSTNAME", raising=False)
    monkeypatch.setenv("SUSHI_TAILSCALE_HOSTNAME", "my-box.tail1234.ts.net")
    cfg = load_config(env_file=None)
    assert cfg.tailscale_hostname == "my-box.tail1234.ts.net"


def test_audio_bus_silent_warning_logs_device_and_ignores_single_block_flicker(
    caplog: pytest.LogCaptureFixture,
) -> None:
    now = [100.0]
    bus = AudioBus(
        device=2,
        clock=lambda: now[0],
        device_info_fn=lambda dev: (2, "Microphone Array (Realtek)"),
    )
    silent = np.zeros(512, dtype=np.int16)
    flicker = np.full(512, 800, dtype=np.int16)

    with caplog.at_level(logging.INFO, logger="sushi.voice.audio_bus"):
        for _ in range(12):
            bus.process_input_block(silent)
        # Single flicker block must NOT reset warning cooldown and cause spam!
        now[0] += 5.0
        bus.process_input_block(flicker)
        for _ in range(12):
            bus.process_input_block(silent)

        warns = [r.message for r in caplog.records if "silent_capture_detected" in r.message]
        assert len(warns) == 1
        assert "device_name=Microphone Array (Realtek)" in warns[0]
        assert "device_index=2" in warns[0]

        # 2 consecutive non-silent blocks emit resume ONCE
        bus.process_input_block(flicker)
        bus.process_input_block(flicker)
        resumed = [r.message for r in caplog.records if "audio_bus.audio_resumed" in r.message]
        assert len(resumed) == 1
