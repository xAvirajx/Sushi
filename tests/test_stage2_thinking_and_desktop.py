"""Stage 2 TDD tests: real-time thinking stream, abort, shell fixes, DeckLauncher & Pill."""

from __future__ import annotations

import asyncio
import json
import queue
import threading
from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from sushi.body.cua_mcp import CuaMcpBridge
from sushi.body.fast_path import FastPathRouter, OSHandlers
from sushi.body.safety import SafetyGate
from sushi.core.config import SushiConfig
from sushi.core.memory import MemoryStore
from sushi.core.router import ChatMessage, LLMRouter, StreamChunk, TaskProfile
from sushi.presence.tray import PresenceState
from sushi.server.app import create_app


def _recv_json_bounded(ws: Any, timeout_s: float = 1.0) -> dict[str, Any]:
    """Receive one WS JSON frame with a hard non-blocking daemon timeout."""
    q: queue.Queue[tuple[bool, Any]] = queue.Queue(maxsize=1)

    def _reader() -> None:
        try:
            q.put((True, ws.receive_json()))
        except BaseException as exc:
            q.put((False, exc))

    t = threading.Thread(target=_reader, daemon=True)
    t.start()
    try:
        ok, payload = q.get(timeout=timeout_s)
    except queue.Empty as exc:
        raise TimeoutError(f"Timed out waiting {timeout_s}s for WS frame") from exc
    if not ok:
        raise payload
    res: dict[str, Any] = payload
    return res


class _FakePill:
    def __init__(self) -> None:
        self.states: list[tuple[PresenceState, str]] = []
        self.closed = False

    def show_state(self, state: PresenceState, label: str = "") -> None:
        self.states.append((state, label))

    def focus(self) -> None:
        return None

    def await_text(self, timeout_s: float) -> str:
        del timeout_s
        return ""

    def request_dictation_focus(self, timeout_s: float) -> str:
        del timeout_s
        return ""

    def hide_input(self) -> None:
        return None

    def destroy(self) -> None:
        return None

    def close(self) -> None:
        self.closed = True


def _make_base_app(
    tmp_path: Path,
    *,
    router: Any = None,
    llm_handler: Any = None,
    pill: _FakePill | None = None,
    desktop_launch_spy: list[str] | None = None,
) -> tuple[TestClient, MemoryStore, _FakePill]:
    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("# SOUL\nYou are Sushi.", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("# USER\nOwner", encoding="utf-8")

    cfg = SushiConfig(
        app_secret="stage2-secret-123",
        gemini_api_key="test-gemini",
        data_dir=data_dir,
        config_dir=cfg_dir,
        tray_enabled=False,
        wake_enabled=False,
        cron_enabled=False,
    )
    mem = MemoryStore(data_dir=data_dir, config_dir=cfg_dir, root_dir=tmp_path)
    gate = SafetyGate(mem)
    handlers = OSHandlers(
        workspace_dir=data_dir / "workspace",
        launch_app_fn=lambda app: (
            desktop_launch_spy.append(app) if desktop_launch_spy is not None else None
        )
        or f"Launched {app}",
    )
    fp = FastPathRouter(safety_gate=gate, handlers=handlers)
    cua = CuaMcpBridge(
        config=cfg,
        safety_gate=gate,
        which_fn=lambda _n: None,
        amber_countdown_s=0.0,
    )
    if router is None:
        if llm_handler is None:
            sse = (
                "data: "
                + json.dumps(
                    {
                        "candidates": [
                            {
                                "content": {
                                    "parts": [
                                        {"text": "Checking reasoning step.", "thought": True},
                                        {"text": "Hello from Gemini."},
                                    ]
                                }
                            }
                        ]
                    }
                )
                + "\n\n"
            ).encode()

            async def _default_llm(_req: httpx.Request) -> httpx.Response:
                return httpx.Response(
                    200,
                    headers={"content-type": "text/event-stream"},
                    content=sse,
                )

            llm_handler = _default_llm
        client_http = httpx.AsyncClient(transport=httpx.MockTransport(llm_handler))
        router = LLMRouter(cfg, client=client_http)

    fake_pill = pill or _FakePill()
    app = create_app(
        cfg,
        memory=mem,
        router=router,
        safety_gate=gate,
        fast_path=fp,
        cua_bridge=cua,
        os_handlers=handlers,
        presence_pill=fake_pill,
    )
    return TestClient(app), mem, fake_pill


def test_ws_emits_turn_stage_and_thinking_delta_and_mirrors_pill(tmp_path: Path) -> None:
    """Slice 1: /ws emits structured turn_stage + thinking_delta (model thought & desktop steps)."""
    client, mem, fake_pill = _make_base_app(tmp_path)
    try:
        login_res = client.post("/api/auth/login", json={"secret": "stage2-secret-123"})
        assert login_res.status_code == 200
        with client.websocket_connect("/ws", headers={"Origin": "http://testserver"}) as ws:
            ws.send_json(
                {
                    "type": "user_message",
                    "session_id": "s2-1",
                    "text": "Explain why the sky is blue",
                    "profile": "fast",
                }
            )
            events: list[dict[str, Any]] = []
            for _ in range(20):
                try:
                    ev = _recv_json_bounded(ws, timeout_s=2.0)
                except TimeoutError:
                    break
                events.append(ev)
                if ev.get("type") == "turn_stage" and ev.get("stage") in {"DONE", "ERROR"}:
                    break
                if ev.get("type") == "error":
                    break

        stages = [e for e in events if e.get("type") == "turn_stage"]
        thoughts = [e for e in events if e.get("type") == "thinking_delta"]
        chunks = [e for e in events if e.get("type") == "assistant_chunk"]
        done = next((e for e in events if e.get("type") == "assistant_done"), None)

        assert any(s["stage"] == "ROUTING" for s in stages)
        assert any(s["stage"] == "THINKING" for s in stages)
        assert any(s["stage"] == "DONE" for s in stages)
        assert all(isinstance(s.get("elapsed_ms"), int) and s["elapsed_ms"] >= 0 for s in stages)
        assert all(s.get("turn_id") for s in stages)
        assert any("Checking reasoning step." in t["text"] for t in thoughts)
        assert done is not None and "Hello from Gemini." in done["full_text"]
        assert not any("Checking reasoning step." in c["delta"] for c in chunks)

        # Pill mirrored active thinking and returned to IDLE
        assert any(st == PresenceState.THINKING for st, _ in fake_pill.states)
        assert fake_pill.states[-1][0] == PresenceState.IDLE
    finally:
        mem.close()


def test_desktop_intent_streams_acting_stage_and_thinking_deltas(tmp_path: Path) -> None:
    """Slice 1: desktop_intent=True still streams thinking_delta + ACTING turn_stage immediately."""
    launched: list[str] = []

    class _DesktopRouter:
        def __init__(self) -> None:
            self.step = 0

        async def stream(
            self,
            messages: Sequence[ChatMessage],
            *,
            profile: TaskProfile = TaskProfile.FAST,
            **_kwargs: Any,
        ) -> AsyncIterator[StreamChunk]:
            del messages, profile
            self.step += 1
            if self.step == 1:
                yield StreamChunk(
                    delta="",
                    provider="gemini",
                    model="gemini-3.8-flash",
                    thinking_delta="Need to launch Spotify first.",
                )
                yield StreamChunk(
                    delta=json.dumps({"tool": "launch_app", "args": {"app": "spotify"}}),
                    provider="gemini",
                    model="gemini-3.8-flash",
                )
            else:
                yield StreamChunk(
                    delta="Opened Spotify.",
                    provider="gemini",
                    model="gemini-3.8-flash",
                )

        async def aclose(self) -> None:
            return None

    client, mem, fake_pill = _make_base_app(
        tmp_path, router=_DesktopRouter(), desktop_launch_spy=launched
    )
    try:
        login_res = client.post("/api/auth/login", json={"secret": "stage2-secret-123"})
        assert login_res.status_code == 200
        with client.websocket_connect("/ws", headers={"Origin": "http://testserver"}) as ws:
            ws.send_json(
                {
                    "type": "user_message",
                    "session_id": "s2-desk",
                    "text": "open spotify and play music",
                    "profile": "fast",
                }
            )
            events: list[dict[str, Any]] = []
            for _ in range(30):
                try:
                    ev = _recv_json_bounded(ws, timeout_s=2.0)
                except TimeoutError:
                    break
                events.append(ev)
                if ev.get("type") == "turn_stage" and ev.get("stage") in {"DONE", "ERROR"}:
                    break
                if ev.get("type") == "error":
                    break

        assert launched == ["spotify"]
        stages = [e for e in events if e.get("type") == "turn_stage"]
        thoughts = [e for e in events if e.get("type") == "thinking_delta"]
        assert any(s["stage"] == "ACTING" and "launch_app" in s["label"] for s in stages)
        assert any("Need to launch Spotify first." in t["text"] for t in thoughts)
        assert any("launch_app" in t["text"] for t in thoughts)
        assert any(
            st == PresenceState.THINKING and "Opening Spotify" in lbl
            for st, lbl in fake_pill.states
        )
    finally:
        mem.close()


def test_ws_turn_abort_cancels_active_turn_and_resets_pill(tmp_path: Path) -> None:
    """Slice 1: turn_abort cancels an in-flight turn task and resets Pill to IDLE."""

    class _SlowRouter:
        async def stream(
            self,
            messages: Sequence[ChatMessage],
            *,
            profile: TaskProfile = TaskProfile.FAST,
            **_kwargs: Any,
        ) -> AsyncIterator[StreamChunk]:
            del messages, profile
            yield StreamChunk(
                delta="",
                provider="gemini",
                model="gemini-3.8-flash",
                thinking_delta="Thinking slowly...",
            )
            await asyncio.sleep(4.0)
            yield StreamChunk(
                delta="Should never arrive",
                provider="gemini",
                model="gemini-3.8-flash",
            )

        async def aclose(self) -> None:
            return None

    client, mem, fake_pill = _make_base_app(tmp_path, router=_SlowRouter())
    try:
        login_res = client.post("/api/auth/login", json={"secret": "stage2-secret-123"})
        assert login_res.status_code == 200
        with client.websocket_connect("/ws", headers={"Origin": "http://testserver"}) as ws:
            ws.send_json(
                {
                    "type": "user_message",
                    "turn_id": "turn-abort-1",
                    "session_id": "s2-abort",
                    "text": "write a long essay",
                }
            )
            seen: list[dict[str, Any]] = []
            for _ in range(10):
                ev = _recv_json_bounded(ws, timeout_s=1.5)
                seen.append(ev)
                if ev.get("type") == "thinking_delta":
                    break
            assert any(e.get("turn_id") == "turn-abort-1" for e in seen)

            ws.send_json({"type": "turn_abort", "turn_id": "turn-abort-1"})
            terminal: dict[str, Any] | None = None
            for _ in range(10):
                ev = _recv_json_bounded(ws, timeout_s=2.0)
                seen.append(ev)
                if ev.get("type") == "turn_stage" and ev.get("stage") == "ERROR":
                    terminal = ev
                    break

        assert terminal is not None
        assert "abort" in terminal["label"].lower() or "cancel" in terminal["label"].lower()
        assert fake_pill.states[-1][0] == PresenceState.IDLE
    finally:
        mem.close()


def test_tray_action_open_pwa_invokes_deck_launcher_without_injected_tray(
    tmp_path: Path,
) -> None:
    """Slice 2: _handle_tray_action('open_pwa') uses active_tray, not tray_controller param."""
    launch_urls: list[str] = []

    class _DeckSpy:
        def launch_or_focus(self, url: str) -> Any:
            launch_urls.append(url)
            return None

        def close_deck(self) -> None:
            return None

    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("# SOUL\nYou are Sushi.", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("# USER\nOwner", encoding="utf-8")
    cfg = SushiConfig(
        app_secret="stage2-secret-123",
        data_dir=data_dir,
        config_dir=cfg_dir,
        tray_enabled=False,
        wake_enabled=False,
        cron_enabled=False,
    )
    mem = MemoryStore(data_dir=data_dir, config_dir=cfg_dir, root_dir=tmp_path)
    try:
        app = create_app(cfg, memory=mem, deck_launcher=_DeckSpy())
        with TestClient(app):
            on_action = getattr(app.state.tray_controller, "_on_action", None)
            assert callable(on_action)
            on_action("open_pwa")
        assert launch_urls == [f"http://127.0.0.1:{cfg.port}/"]
    finally:
        mem.close()


def test_pill_submit_falls_through_to_llm_and_mirrors_status(tmp_path: Path) -> None:
    """Slice 2: _handle_pill_submit runs _stream_chat_turn for non-fast-path queries."""
    import time

    client, mem, fake_pill = _make_base_app(tmp_path)
    try:
        with client:
            assert (
                client.post("/api/auth/login", json={"secret": "stage2-secret-123"}).status_code
                == 200
            )
            on_submit = getattr(client.app.state.presence_pill, "_on_submit_cb", None)
            if on_submit is None:
                # _FakePill passed directly; use app.state.handle_pill_submit
                on_submit = client.app.state.handle_pill_submit
            assert callable(on_submit)
            with client.websocket_connect("/ws", headers={"Origin": "http://testserver"}) as ws:
                on_submit("Explain why the sky is blue")
                events: list[dict[str, Any]] = []
                deadline = time.monotonic() + 3.0
                while time.monotonic() < deadline:
                    try:
                        ev = _recv_json_bounded(ws, timeout_s=0.5)
                    except TimeoutError:
                        break
                    events.append(ev)
                    if ev.get("type") == "turn_stage" and ev.get("stage") in {"DONE", "ERROR"}:
                        break

        assert any(e.get("type") == "assistant_done" for e in events), f"got {events}"
        assert any(st == PresenceState.THINKING for st, _ in fake_pill.states)
        assert fake_pill.states[-1][0] == PresenceState.IDLE
        history = mem.get_tier1_window("pill")
        assert any(m.role == "assistant" and "Hello from Gemini." in m.content for m in history)
    finally:
        mem.close()


def test_deck_launcher_450mb_threshold_chromeless_below_450mb_and_force_isolated(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Slice 2: <450MB always uses chromeless --app=; --isolated forces Path B."""
    from types import SimpleNamespace

    import sushi.presence.deck_launcher as dl_mod

    assert dl_mod.LOW_MEMORY_THRESHOLD_MB == 450

    env_map: dict[str, str] = {}
    popen_calls: list[list[str]] = []
    fallback_urls: list[str] = []

    def _fake_popen(args: list[str], **_kwargs: Any) -> Any:
        popen_calls.append(list(args))
        return SimpleNamespace(pid=5555)

    with monkeypatch.context() as mp:
        mp.setattr(dl_mod.subprocess, "Popen", _fake_popen)
        launcher = dl_mod.DeckLauncher(
            deck_profile_dir=tmp_path / "profile",
            free_ram_mb_fn=lambda: 407.0,
            browser_finder_fn=lambda: r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            is_browser_running_fn=lambda: False,
            fallback_open_fn=lambda u: fallback_urls.append(u) or True,
            env=env_map,
        )
        res = launcher.launch_or_focus("http://127.0.0.1:8090/")

    assert res.mode == "path_a_shared"
    assert "--app=http://127.0.0.1:8090/" in res.args
    assert fallback_urls == []
    assert popen_calls and "--app=http://127.0.0.1:8090/" in popen_calls[0]
    assert "chrome.exe" in env_map.get("WINDOWS_MCP_EXCLUDE_PROCESSES", "").lower()

    # force_isolated=True uses Path B even when free_ram_mb is 407.0 MB
    spawned: list[list[str]] = []

    def _fake_path_b(
        _self: Any, _exe: str, args: list[str]
    ) -> tuple[int, int, int, int]:
        spawned.append(list(args))
        return 1234, 2001, 2002, 2003

    with monkeypatch.context() as mp:
        mp.setattr(dl_mod.DeckLauncher, "_spawn_path_b_job", _fake_path_b)
        iso = dl_mod.DeckLauncher(
            deck_profile_dir=tmp_path / "iso-profile",
            free_ram_mb_fn=lambda: 407.0,
            browser_finder_fn=lambda: r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            force_isolated=True,
        )
        res_iso = iso.launch_or_focus("http://127.0.0.1:8090/")

    assert res_iso.mode == "path_b_isolated"
    assert any(a.startswith("--user-data-dir=") for a in spawned[0])


def test_tray_menu_label_open_workbench_and_cli_flags() -> None:
    """Slice 2: Tray label is 'Open Workbench' and `sushi start` accepts --open-app/--isolated."""
    from sushi import _build_parser
    from sushi.presence.tray import DEFAULT_TRAY_MENU

    open_item = next((m for m in DEFAULT_TRAY_MENU if m.action == "open_pwa"), None)
    assert open_item is not None
    assert open_item.label == "Open Workbench"

    parsed = _build_parser().parse_args(["start", "--with-tray", "--open-app", "--isolated"])
    assert parsed.command == "start"
    assert parsed.tray_override is True
    assert parsed.open_app is True
    assert parsed.isolated is True


def test_install_desktop_shortcut_script_dry_run_and_ico() -> None:
    """Slice 2: sushi.ico exists and install_desktop_shortcut.py plans hidden launcher."""
    import subprocess
    import sys

    repo_root = Path(__file__).resolve().parent.parent
    ico_path = repo_root / "src" / "sushi" / "server" / "static" / "sushi.ico"
    script_path = repo_root / "scripts" / "install_desktop_shortcut.py"
    assert ico_path.is_file()
    assert script_path.is_file()

    proc = subprocess.run(
        [sys.executable, str(script_path), "--dry-run"],
        capture_output=True,
        text=True,
        shell=False,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert "--with-tray" in proc.stdout
    assert "--open-app" in proc.stdout
    assert "sushi.ico" in proc.stdout


def test_pill_dormant_180x28_expands_on_active_stage_and_stop_hit_test(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Slice 3: Pill defaults to 160x38 dormant, expands on THINKING with [STOP] hit-test."""
    from types import SimpleNamespace

    import sushi.presence.pill as pill_mod

    pill = pill_mod.PresencePill(headless=True)
    assert (pill._width, pill._height) == (160, 38)
    pill.close()

    # Exercise _Win32PillBackend geometry & [STOP] hit-test without real Win32 HWND
    class _WinFn:
        def __init__(self, fn: Any) -> None:
            self._fn = fn
            self.argtypes: Any = None
            self.restype: Any = None

        def __call__(self, *args: Any, **kwargs: Any) -> Any:
            return self._fn(*args, **kwargs)

    sizes: list[tuple[int, int]] = []
    fake_u32 = SimpleNamespace(
        GetModuleHandleW=_WinFn(lambda _n: 10),
        GetSystemMetrics=_WinFn(lambda _i: 1920),
        RegisterClassExW=_WinFn(lambda _wc: 1),
        UnregisterClassW=_WinFn(lambda _c, _h: 1),
        CreateWindowExW=_WinFn(lambda *a: 202 if a[1] == "EDIT" else 101),
        SetLayeredWindowAttributes=_WinFn(lambda *_a: 1),
        SetWindowDisplayAffinity=_WinFn(lambda *_a: 1),
        RegisterHotKey=_WinFn(lambda *_a: 1),
        UnregisterHotKey=_WinFn(lambda *_a: 1),
        ShowWindow=_WinFn(lambda *_a: 1),
        SetWindowPos=_WinFn(
            lambda _h, _a, _x, _y, w, h, _f: (sizes.append((w, h)) or 1) if (w > 0 and h > 0) else 1
        ),
        GetDC=_WinFn(lambda _h: 303),
        ReleaseDC=_WinFn(lambda _h, _d: 1),
        DestroyWindow=_WinFn(lambda _h: 1),
        PostQuitMessage=_WinFn(lambda _c: None),
        DefWindowProcW=_WinFn(lambda *_a: 0),
        GetWindowLongPtrW=_WinFn(lambda *_a: 0),
        SetWindowLongPtrW=_WinFn(lambda *_a: 0),
        GetForegroundWindow=_WinFn(lambda: 0),
        GetWindowThreadProcessId=_WinFn(lambda *_a: 0),
        AttachThreadInput=_WinFn(lambda *_a: 1),
        SetForegroundWindow=_WinFn(lambda _h: 1),
        SetFocus=_WinFn(lambda _h: 0),
        GetWindowTextLengthW=_WinFn(lambda _h: 0),
        GetWindowTextW=_WinFn(lambda *_a: 0),
        SetWindowTextW=_WinFn(lambda *_a: 1),
        GetMessageW=_WinFn(lambda *_a: 0),
        TranslateMessage=_WinFn(lambda *_a: 1),
        DispatchMessageW=_WinFn(lambda *_a: 0),
        PostMessageW=_WinFn(lambda *_a: 1),
        UpdateLayeredWindow=_WinFn(lambda *_a: 1),
    )
    fake_g32 = SimpleNamespace(
        CreateCompatibleDC=_WinFn(lambda _h: 404),
        CreateDIBSection=_WinFn(lambda *_a: 0),
        SelectObject=_WinFn(lambda *_a: 0),
        BitBlt=_WinFn(lambda *_a: 1),
        DeleteObject=_WinFn(lambda _o: 1),
        DeleteDC=_WinFn(lambda _h: 1),
    )
    fake_k32 = SimpleNamespace(
        GetModuleHandleW=_WinFn(lambda _n: 10),
        GetCurrentThreadId=_WinFn(lambda: 1),
    )
    fake_windll = SimpleNamespace(user32=fake_u32, gdi32=fake_g32, kernel32=fake_k32)

    with monkeypatch.context() as mp:
        mp.setattr(pill_mod, "_IS_WIN", True)
        mp.setattr(pill_mod.ctypes, "windll", fake_windll, raising=False)
        backend = pill_mod._Win32PillBackend()
        stops: list[str] = []
        backend.set_on_stop(lambda: stops.append("stop"))
        hwnd = backend.create_pill_window(
            pill_mod.PILL_EX_STYLE_IDLE,
            180,
            28,
            lambda _t: None,
            lambda: None,
            lambda: None,
            lambda: None,
            "ctrl+alt+s",
        )
        backend.render_pill(hwnd, PresenceState.IDLE, "Ready", False, 1.0)
        dormant_w, dormant_h, _ = backend._last_surface[hwnd]
        assert (dormant_w, dormant_h) == (180, 28)
        assert backend.get_stop_rect(hwnd) is None

        backend.render_pill(hwnd, PresenceState.THINKING, "ACTING · Playing Spotify", False, 1.0)
        active_w, active_h, _ = backend._last_surface[hwnd]
        assert active_w > 180
        assert active_h >= 34
        assert backend.idle_redraw_hz == 0
        stop_rect = backend.get_stop_rect(hwnd)
        assert stop_rect is not None
        sx1, sy1, sx2, sy2 = stop_rect
        assert backend.hit_test_stop(hwnd, (sx1 + sx2) // 2, (sy1 + sy2) // 2) is True
        assert backend.hit_test_stop(hwnd, 10, 10) is False
        backend._trigger_stop_if_hit(hwnd, (sx1 + sx2) // 2, (sy1 + sy2) // 2)
        assert stops == ["stop"]
        backend.destroy_pill_window(hwnd)


def test_pill_stop_callback_cancels_active_turn_in_app(tmp_path: Path) -> None:
    """Slice 3: Clicking Pill [STOP] cancels active turn and resets Pill to IDLE."""
    import time

    class _SlowTurnRouter:
        async def stream(
            self,
            messages: Sequence[ChatMessage],
            *,
            profile: TaskProfile = TaskProfile.FAST,
            **_kwargs: Any,
        ) -> AsyncIterator[StreamChunk]:
            del messages, profile
            yield StreamChunk(
                delta="",
                provider="gemini",
                model="gemini-3.8-flash",
                thinking_delta="Working...",
            )
            await asyncio.sleep(4.0)
            yield StreamChunk(delta="Never", provider="gemini", model="gemini-3.8-flash")

        async def aclose(self) -> None:
            return None

    client, mem, fake_pill = _make_base_app(tmp_path, router=_SlowTurnRouter())
    try:
        with client:
            assert (
                client.post("/api/auth/login", json={"secret": "stage2-secret-123"}).status_code
                == 200
            )
            with client.websocket_connect("/ws", headers={"Origin": "http://testserver"}) as ws:
                ws.send_json(
                    {
                        "type": "user_message",
                        "turn_id": "pill-stop-1",
                        "session_id": "s-stop",
                        "text": "long reasoning task",
                    }
                )
                for _ in range(10):
                    ev = _recv_json_bounded(ws, timeout_s=1.5)
                    if ev.get("type") == "thinking_delta":
                        break

                client.app.state.handle_pill_stop()
                terminal: dict[str, Any] | None = None
                deadline = time.monotonic() + 2.0
                while time.monotonic() < deadline:
                    ev = _recv_json_bounded(ws, timeout_s=1.5)
                    if ev.get("type") == "turn_stage" and ev.get("stage") == "ERROR":
                        terminal = ev
                        break

            assert terminal is not None
            assert fake_pill.states[-1][0] == PresenceState.IDLE
    finally:
        mem.close()


def test_pwa_thinking_strip_csp_and_guardrails() -> None:
    """Slice 4: app.js/styles.css implement minimal Thinking strip with strict CSP."""
    repo_root = Path(__file__).resolve().parent.parent
    app_js = (repo_root / "src" / "sushi" / "server" / "static" / "app.js").read_text(
        encoding="utf-8"
    )
    styles_css = (repo_root / "src" / "sushi" / "server" / "static" / "styles.css").read_text(
        encoding="utf-8"
    )

    assert "handleTurnStageEvent" in app_js
    assert "handleThinkingDeltaEvent" in app_js
    assert "turn_abort" in app_js
    assert "thinking-strip" in app_js
    assert "Thought & acted in " in app_js
    assert "innerHTML" not in app_js
    assert ".style." not in app_js
    assert ".thinking-strip" in styles_css
    assert ".tool-step-pill" in styles_css
    assert "backdrop-filter" in styles_css
    assert '[data-reduce-transparency="true"]' in styles_css
