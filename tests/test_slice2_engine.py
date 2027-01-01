"""Tests for Slice 2: Hybrid Skydive Engine (CDP, SoM, paste, YouTube, Render, workflows)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from sushi.body.browser_harness import BrowserHarness
from sushi.body.desktop_tools import (
    ALLOWED_DESKTOP_TOOLS,
    DESKTOP_TOOL_DECLARATIONS,
    DESKTOP_TOOL_SCHEMAS,
    DesktopToolDispatcher,
)
from sushi.body.os_primitives import paste_text_win32
from sushi.body.safety import ApprovalTimeoutError, ExecutionRequest, SafetyGate, SafetyTier
from sushi.connectors.render_api import RenderApiClient, RenderApiError
from sushi.core.config import SushiConfig
from sushi.core.memory import MemoryStore
from sushi.core.router import ChatMessage, StreamChunk, TaskProfile
from sushi.learning.youtube_transcript import (
    TranscriptExtractionError,
    youtube_get_transcript,
    youtube_search,
)
from sushi.orchestra.engine import OrchestraEngine, load_workflow_checkpoint
from sushi.server.app import create_app


def _make_memory(tmp_path: Path) -> MemoryStore:
    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("# SOUL\nTest", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("# USER\nOwner", encoding="utf-8")
    return MemoryStore(
        data_dir=data_dir,
        config_dir=cfg_dir,
        root_dir=tmp_path,
        now_fn=lambda: datetime(2026, 12, 23, 9, 0, tzinfo=UTC),
    )


class _Slice2CdpWs:
    """In-memory CDP WebSocket supporting navigation, ref tagging, clicks, typing, and shots."""

    def __init__(
        self, *, url: str = "https://www.youtube.com/results?search_query=city+sushi"
    ) -> None:
        self.url = url
        self.title = "city sushi - YouTube"
        self.sent: list[dict[str, Any]] = []
        self.closed = False

    async def send(self, payload: str) -> None:
        self.sent.append(json.loads(payload))

    async def recv(self) -> str:
        last = self.sent[-1]
        method = last["method"]
        params = last.get("params", {})
        if method == "Page.navigate":
            self.url = str(params.get("url") or self.url)
            result: dict[str, Any] = {"frameId": "f1"}
        elif method == "Page.captureScreenshot":
            # Minimal JPEG header magic bytes base64-encoded
            result = {"data": "/9j/4AAQSkZJRgABAQEASABIAAD/2wBDAA=="}
        elif method == "Runtime.evaluate":
            expr = str(params.get("expression") or "")
            if "document.readyState" in expr:
                result = {
                    "result": {
                        "value": {"state": "complete", "url": self.url, "title": self.title}
                    }
                }
            elif "data-sushi-ref" in expr and "refs" in expr and "interactive" in expr:
                result = {
                    "result": {
                        "value": {
                            "title": self.title,
                            "url": self.url,
                            "text": "City Sushi Short video results",
                            "interactive": [
                                {
                                    "tag": "a",
                                    "text": "City Sushi",
                                    "id": "video-title",
                                    "href": "/shorts/abc12345678",
                                }
                            ],
                            "refs": [
                                {
                                    "ref": 1,
                                    "tag": "a",
                                    "text": "City Sushi Short",
                                    "href": "/shorts/abc12345678",
                                    "x": 420,
                                    "y": 310,
                                }
                            ],
                        }
                    }
                }
            elif "text_excerpt" in expr:
                result = {
                    "result": {
                        "value": {
                            "url": self.url,
                            "title": self.title,
                            "text_excerpt": "Fresh salmon sushi reel",
                        }
                    }
                }
            elif "is_whatsapp_send" in expr:
                is_wa = "whatsapp.com" in self.url
                result = {
                    "result": {
                        "value": {
                            "found": True,
                            "tag": "button" if "button" in expr or "send" in expr else "div",
                            "type": "text",
                            "role": "textbox" if is_wa else "",
                            "label": "Send" if is_wa and "send" in expr.lower() else "Message box",
                            "aria_label": "Send" if is_wa and "send" in expr.lower() else "",
                            "is_contenteditable": is_wa,
                            "is_whatsapp_send": is_wa and "btn-send" in expr,
                            "is_whatsapp_composer": is_wa and "btn-send" not in expr,
                            "url": self.url,
                            "x": 500,
                            "y": 600,
                        }
                    }
                }
            elif "window.__sushiConsoleErrors" in expr:
                result = {"result": {"value": []}}
            else:
                result = {"result": {"value": True}}
        else:
            result = {"ok": True}
        return json.dumps({"id": last["id"], "result": result})

    async def close(self) -> None:
        self.closed = True


def _cdp_http_factory(*, fail_first_n: int = 0) -> Any:
    count = [0]

    def _factory() -> httpx.AsyncClient:
        def _handler(request: httpx.Request) -> httpx.Response:
            count[0] += 1
            if count[0] <= fail_first_n:
                raise httpx.ConnectError("not running", request=request)
            if request.url.path == "/json/list":
                return httpx.Response(
                    200,
                    json=[
                        {
                            "id": "tab-1",
                            "type": "page",
                            "title": "New Tab",
                            "url": "about:blank",
                            "webSocketDebuggerUrl": "ws://127.0.0.1:9222/devtools/page/tab-1",
                        }
                    ],
                )
            return httpx.Response(404)

        return httpx.AsyncClient(transport=httpx.MockTransport(_handler))

    return _factory


def test_tool_declarations_and_schemas_sync_with_allowed_desktop_tools() -> None:
    """DESKTOP_TOOL_SCHEMAS and DESKTOP_TOOL_DECLARATIONS stay 1-to-1 with ALLOWED_DESKTOP_TOOLS."""
    schema_names = {s["function"]["name"] for s in DESKTOP_TOOL_SCHEMAS}
    assert schema_names - {"none"} == ALLOWED_DESKTOP_TOOLS

    decl_joined = "\n".join(DESKTOP_TOOL_DECLARATIONS)
    for tool_name in ALLOWED_DESKTOP_TOOLS:
        assert f"{tool_name}{{" in decl_joined, f"Missing declaration for {tool_name}"
    assert "Observe -> Act -> Verify" in decl_joined
    assert "memory_save" in decl_joined and "[Approve]" in decl_joined


def test_safety_tier_matrix_for_slice2_tools(tmp_path: Path) -> None:
    """Verify Green/Yellow/Red safety classifications for Slice 2 browser, paste & deploy tools."""
    mem = _make_memory(tmp_path)
    gate = SafetyGate(mem)
    try:
        assert gate.classify(
            ExecutionRequest("browser_open_url", 1, {"url": "https://www.youtube.com"})
        ) == SafetyTier.GREEN
        assert gate.classify(
            ExecutionRequest("browser_open_url", 1, {"url": "file:///C:/Windows/win.ini"})
        ) == SafetyTier.RED
        assert gate.classify(ExecutionRequest("browser_dom_snapshot", 1, {})) == SafetyTier.GREEN
        assert gate.classify(ExecutionRequest("browser_get_page_info", 1, {})) == SafetyTier.GREEN
        assert gate.classify(ExecutionRequest("browser_screenshot", 1, {})) == SafetyTier.GREEN
        assert gate.classify(
            ExecutionRequest(
                "browser_click",
                1,
                {"label": "Play Short", "url": "https://www.youtube.com"},
            )
        ) == SafetyTier.YELLOW
        assert gate.classify(
            ExecutionRequest(
                "browser_click",
                1,
                {
                    "label": "Send",
                    "selector": "[data-testid='compose-btn-send']",
                    "url": "https://web.whatsapp.com",
                    "whatsapp_send": True,
                },
            )
        ) == SafetyTier.RED
        assert gate.classify(
            ExecutionRequest(
                "browser_type",
                1,
                {
                    "label": "Search",
                    "selector": "input#search",
                    "url": "https://www.youtube.com",
                    "press_enter": True,
                },
            )
        ) == SafetyTier.YELLOW
        assert gate.classify(
            ExecutionRequest(
                "browser_type",
                1,
                {
                    "label": "Type a message",
                    "selector": "div[contenteditable='true']",
                    "url": "https://web.whatsapp.com",
                    "is_contenteditable": True,
                    "press_enter": True,
                },
            )
        ) == SafetyTier.RED
        assert gate.classify(ExecutionRequest("desktop_observe", 0, {})) == SafetyTier.GREEN
        assert gate.classify(
            ExecutionRequest("paste_text", 2, {"window_title": "Notepad", "press_enter": True})
        ) == SafetyTier.YELLOW
        assert gate.classify(
            ExecutionRequest("paste_text", 2, {"window_title": "WhatsApp", "press_enter": True})
        ) == SafetyTier.RED
        assert (
            gate.classify(ExecutionRequest("youtube_search", 0, {"query": "sushi"}))
            == SafetyTier.GREEN
        )
        assert (
            gate.classify(
                ExecutionRequest("youtube_get_transcript", 0, {"url_or_id": "abc12345678"})
            )
            == SafetyTier.GREEN
        )
        assert (
            gate.classify(ExecutionRequest("github_push", 0, {"branch": "main"}))
            == SafetyTier.RED
        )
        assert (
            gate.classify(ExecutionRequest("render_deploy_mutate", 0, {"service_id": "srv-1"}))
            == SafetyTier.RED
        )
    finally:
        gate.close()
        mem.close()


async def test_browser_harness_auto_launch_persistent_profile_and_cdp_tools(tmp_path: Path) -> None:
    """Auto-launch spawns Chrome with persistent profile and leaves it open on close."""
    mem = _make_memory(tmp_path)
    gate = SafetyGate(mem)
    cfg = SushiConfig(data_dir=tmp_path / "data", config_dir=tmp_path / "config")
    profile_dir = tmp_path / "BrowserProfile"
    spawned: list[tuple[list[str], bool]] = []
    killed: list[int] = []
    ws = _Slice2CdpWs()

    class _FakeProc:
        pid = 55111

        def poll(self) -> None:
            return None

    def _fake_popen(argv: list[str], *, shell: bool = False, **_kw: Any) -> _FakeProc:
        spawned.append((list(argv), shell))
        return _FakeProc()

    harness = BrowserHarness(
        config=cfg,
        safety_gate=gate,
        allow_auto_launch=True,
        persistent_profile_dir=profile_dir,
        http_client_factory=_cdp_http_factory(fail_first_n=1),
        ws_factory=lambda _url: asyncio.sleep(0, result=ws),
        rss_fn=lambda _pid: 120.0,
        kill_fn=lambda pid: killed.append(pid) or True,
        which_fn=lambda name: "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe"
        if "chrome" in name
        else None,
        popen_fn=_fake_popen,
        amber_countdown_s=0.0,
    )
    try:
        open_res = await harness.browser_cdp(
            action="open_url",
            url="https://www.youtube.com/results?search_query=city+sushi",
        )
        assert open_res.ok is True
        assert open_res.safety_tier == SafetyTier.GREEN
        assert open_res.output["ready_state"] == "complete"
        assert len(spawned) == 1
        argv, used_shell = spawned[0]
        assert used_shell is False
        assert "--remote-debugging-port=9222" in argv
        assert f"--user-data-dir={profile_dir}" in argv

        snap = await harness.browser_cdp(action="dom_snapshot", max_elements=10)
        assert snap.ok is True
        assert snap.output["formatted_refs"] == ['[1] a "City Sushi Short" (420, 310)']

        info = await harness.browser_cdp(action="get_page_info")
        assert info.ok is True and "sushi" in info.output["text_excerpt"].lower()

        click = await harness.browser_cdp(action="click", ref=1)
        assert click.ok is True and click.output["clicked"] is True

        typed = await harness.browser_cdp(
            action="type", selector="input#search", text="salmon", press_enter=True
        )
        assert typed.ok is True and typed.output["press_enter"] is True

        # WhatsApp send click escalates to Red-tier fail-closed timeout
        ws.url = "https://web.whatsapp.com"
        with pytest.raises(ApprovalTimeoutError):
            await harness.click_element(
                selector="[data-testid='compose-btn-send']", ttl_seconds=0.03
            )

        await harness.close()
        assert ws.closed is True
        assert killed == []  # Persistent Chrome stays alive for user logins!
    finally:
        gate.close()
        mem.close()


def test_paste_text_win32_saves_pastes_and_restores_clipboard() -> None:
    """paste_text_win32 saves prior clipboard, writes text, clicks, Ctrl+V+Enter, restores."""
    clip = ["ORIGINAL"]
    events: list[tuple[str, Any]] = []

    res = paste_text_win32(
        "Hello Sushi 🚀",
        x=250,
        y=340,
        window_title="Notepad",
        press_enter=True,
        read_clip_fn=lambda: clip[0],
        write_clip_fn=lambda val: clip.__setitem__(0, val),
        focus_fn=lambda title: events.append(("focus", title)) or title,
        click_fn=lambda x, y, **_kw: events.append(("click", (x, y))) or "ok",
        hotkey_fn=lambda keys: (events.append(("hotkey", (keys, clip[0]))) or "ok"),
        sleep_fn=lambda _s: None,
    )
    assert "Pasted" in res
    assert clip[0] == "ORIGINAL"
    assert events == [
        ("focus", "Notepad"),
        ("click", (250, 340)),
        ("hotkey", ("ctrl+v", "Hello Sushi 🚀")),
        ("hotkey", ("enter", "Hello Sushi 🚀")),
    ]


async def test_youtube_search_and_3tier_transcript_pipeline(tmp_path: Path) -> None:
    """Verifies Shorts search parsing, Groq Whisper + faster-whisper fallback, and temp cleanup."""
    fake_yt_json = "\n".join(
        [
            json.dumps(
                {
                    "id": "longvid1234",
                    "title": "Full 10 min doc",
                    "channel": "Chef",
                    "duration": 600,
                    "url": "https://www.youtube.com/watch?v=longvid1234",
                }
            ),
            json.dumps(
                {
                    "id": "short123456",
                    "title": "City Sushi Street Food",
                    "channel": "Foodie",
                    "duration": 45,
                    "url": "https://www.youtube.com/shorts/short123456",
                }
            ),
        ]
    )

    async def _search_runner(argv: list[str], **_kw: Any) -> tuple[int, str, str]:
        assert "--flat-playlist" in argv and "--dump-json" in argv
        return (0, fake_yt_json, "")

    shorts = await youtube_search(
        "city sushi", shorts_only=True, max_results=3, runner=_search_runner
    )
    assert len(shorts) == 1
    assert shorts[0]["video_id"] == "short123456"
    assert shorts[0]["is_short"] is True

    # No captions -> yt-dlp + ffmpeg -> Groq fails -> local faster-whisper succeeds
    def _no_caption_handler(request: httpx.Request) -> httpx.Response:
        if "watch?v=" in str(request.url):
            html = (
                "<html><script>var ytInitialPlayerResponse = "
                '{"videoDetails":{"title":"City Sushi Reel","author":"CityEats",'
                '"lengthSeconds":"38"}};'
                "var x=1;</script></html>"
            )
            return httpx.Response(200, text=html)
        return httpx.Response(404)

    created_dirs: list[Path] = []

    async def _media_runner(argv: list[str], **_kw: Any) -> tuple[int, str, str]:
        exe = argv[0]
        if exe == "yt-dlp":
            out_idx = argv.index("-o") + 1
            tpl = argv[out_idx]
            target = Path(tpl.replace("%(ext)s", "m4a"))
            created_dirs.append(target.parent)
            target.write_bytes(b"fake-audio")
            return (0, "", "")
        if exe == "ffmpeg":
            wav_path = Path(argv[-1])
            assert "-ar" in argv and "16000" in argv and "1" in argv
            wav_path.write_bytes(b"RIFFfakewav")
            return (0, "", "")
        return (1, "", "unexpected cmd")

    async def _fail_groq(_wav: Path) -> str:
        raise RuntimeError("Groq 429 rate limited")

    async with httpx.AsyncClient(transport=httpx.MockTransport(_no_caption_handler)) as client:
        res = await youtube_get_transcript(
            "short123456",
            client=client,
            runner=_media_runner,
            groq_transcribe_fn=_fail_groq,
            local_whisper_fn=lambda _wav: "Today we are trying spicy tuna at City Sushi.",
        )
    assert res["video_id"] == "short123456"
    assert res["title"] == "City Sushi Reel"
    assert res["transcript_source"] == "faster_whisper"
    assert "spicy tuna" in res["transcript_text"].lower()
    # Temp directory cleaned up in finally
    assert created_dirs and not created_dirs[0].exists()

    # All tiers failing raises loudly (never hallucinates transcript)
    async def _fail_dl(_argv: list[str], **_kw: Any) -> tuple[int, str, str]:
        return (1, "", "download blocked")

    async with httpx.AsyncClient(transport=httpx.MockTransport(_no_caption_handler)) as client:
        with pytest.raises(TranscriptExtractionError):
            await youtube_get_transcript("short123456", client=client, runner=_fail_dl)


async def test_render_api_actions_gating_redaction_and_cdp_fallback(tmp_path: Path) -> None:
    """RenderApiClient supports list/verify (Green), deploy (Red), redaction & CDP fallback."""
    mem = _make_memory(tmp_path)
    gate = SafetyGate(mem)
    try:
        def _render_handler(request: httpx.Request) -> httpx.Response:
            if request.url.host == "api.render.com" and request.url.path == "/v1/services":
                if request.method == "GET":
                    return httpx.Response(
                        200,
                        json=[
                            {
                                "service": {
                                    "id": "srv-123",
                                    "name": "sushi-web",
                                    "type": "web_service",
                                    "branch": "main",
                                    "serviceDetails": {"url": "https://sushi-web.onrender.com"},
                                }
                            }
                        ],
                    )
                return httpx.Response(401, text="bad token rnd_secret_key_999")
            if request.url.host == "sushi-web.onrender.com":
                return httpx.Response(200, text="ok")
            return httpx.Response(404)

        client = RenderApiClient(
            safety_gate=gate,
            api_key="rnd_secret_key_999",
            http_client_factory=lambda: httpx.AsyncClient(
                transport=httpx.MockTransport(_render_handler)
            ),
        )
        svcs = await client.list_services()
        assert svcs["ok"] is True and svcs["services"][0]["id"] == "srv-123"

        live = await client.verify_live("https://sushi-web.onrender.com")
        assert live["ok"] is True and live["status_code"] == 200

        with pytest.raises(RenderApiError):
            await client.verify_live("http://127.0.0.1:8090")

        # Mutation requires Red-tier approval (times out fail-closed without approve)
        with pytest.raises(ApprovalTimeoutError):
            await client.trigger_deploy("srv-123", ttl_seconds=0.03)

        # Missing API key falls back to opening Render Dashboard via BrowserHarness
        cfg = SushiConfig(data_dir=tmp_path / "data", config_dir=tmp_path / "config")
        ws = _Slice2CdpWs()
        harness = BrowserHarness(
            config=cfg,
            safety_gate=gate,
            http_client_factory=_cdp_http_factory(),
            ws_factory=lambda _u: asyncio.sleep(0, result=ws),
            amber_countdown_s=0.0,
        )
        no_key_client = RenderApiClient(
            safety_gate=gate,
            api_key="",
            browser_harness=harness,
        )
        fb = await no_key_client.list_services()
        assert fb["ok"] is False
        assert fb["error_code"] == "RENDER_API_KEY_MISSING"
        assert fb["fallback"] == "browser_cdp"
        assert fb["browser_opened"] is True
        await harness.close()
    finally:
        gate.close()
        mem.close()


async def test_orchestra_workflow_disk_checkpoints_and_resume(tmp_path: Path) -> None:
    """run_workflow persists checkpoints and skips completed phases on resume."""
    mem = _make_memory(tmp_path)
    gate = SafetyGate(mem)
    cfg = SushiConfig(data_dir=tmp_path / "data", config_dir=tmp_path / "config")
    ws_root = tmp_path / "data" / "workspace"
    ws_root.mkdir(parents=True, exist_ok=True)

    class _DummyBridge:
        async def delegate(self, _req: Any) -> Any:
            raise AssertionError("not called")

    engine = OrchestraEngine(
        config=cfg,
        memory=mem,
        safety_gate=gate,
        bridge=_DummyBridge(),  # type: ignore[arg-type]
    )
    called: list[str] = []

    async def _runner_halt(phase: str, _ctx: dict[str, Any]) -> dict[str, Any]:
        called.append(phase)
        if phase == "build":
            return {"ok": False, "error_code": "BUILD_ERR", "summary": "lint failed"}
        return {"ok": True, "summary": f"{phase} ok"}

    try:
        res1 = await engine.run_workflow(
            goal="Ship demo",
            phases=["research", "refine", "build", "github", "render"],
            workspace_root=ws_root,
            workflow_id="wf_demo_01",
            phase_runner=_runner_halt,
        )
        assert res1["ok"] is False
        assert res1["status"] == "halted"
        assert called == ["research", "refine", "build"]
        ckpt = load_workflow_checkpoint(ws_root / "workflows" / "wf_demo_01")
        assert ckpt is not None and ckpt["completed_phases"] == ["research", "refine"]

        called.clear()

        async def _runner_resume(phase: str, _ctx: dict[str, Any]) -> dict[str, Any]:
            called.append(phase)
            return {"ok": True, "summary": f"{phase} done"}

        res2 = await engine.run_workflow(
            goal="Ship demo",
            phases=["research", "refine", "build", "github", "render"],
            workspace_root=ws_root,
            workflow_id="wf_demo_01",
            phase_runner=_runner_resume,
        )
        assert res2["ok"] is True
        assert called == ["build", "github", "render"]
    finally:
        gate.close()
        mem.close()


def test_multimodal_observe_attaches_image_part_in_stream_chat_turn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Calling desktop_observe attaches captured JPEG ImagePart + require_vision=True to LLM."""

    class _VisionSpyRouter:
        def __init__(self) -> None:
            self.calls: list[tuple[list[ChatMessage], bool]] = []
            self._step = 0

        async def stream(
            self,
            messages: Sequence[ChatMessage],
            *,
            profile: TaskProfile = TaskProfile.FAST,
            require_vision: bool = False,
            **_kwargs: Any,
        ) -> AsyncIterator[StreamChunk]:
            self.calls.append((list(messages), require_vision))
            self._step += 1
            if self._step == 1:
                text = json.dumps({"tool": "desktop_observe", "args": {"include_screenshot": True}})
            else:
                text = "I can see the live Notepad screen."
            yield StreamChunk(delta=text, provider="gemini", model="gemini-3.8-flash")

        async def aclose(self) -> None:
            return None

    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("# SOUL\nTest", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("# USER\nOwner", encoding="utf-8")
    cfg = SushiConfig(app_secret="pin-1234", data_dir=data_dir, config_dir=cfg_dir)
    mem = MemoryStore(data_dir=data_dir, config_dir=cfg_dir, root_dir=tmp_path)
    spy = _VisionSpyRouter()
    app = create_app(cfg, memory=mem, router=spy)  # type: ignore[arg-type]

    async def _fake_observe(
        self: DesktopToolDispatcher, *, session_id: str, **_kw: Any
    ) -> dict[str, Any]:
        from sushi.core.router import ImagePart

        self.store_latest_image(
            session_id,
            ImagePart(mime_type="image/jpeg", data_b64="/9j/4AAQSkZJRg==", detail="high"),
        )
        return {
            "ok": True,
            "window_title": "Notepad",
            "process_name": "notepad.exe",
            "width": 1280,
            "height": 720,
            "image_format": "jpeg",
            "image_bytes_len": 12,
            "elements": ['[1] Edit "Text Editor" (300, 250)'],
        }

    monkeypatch.setattr(DesktopToolDispatcher, "capture_desktop_observe", _fake_observe)
    client = TestClient(app)
    try:
        assert client.post("/api/auth/login", json={"secret": "pin-1234"}).status_code == 200
        with client.websocket_connect("/ws", headers={"Origin": "http://testserver"}) as ws:
            ws.send_json(
                {
                    "type": "user_message",
                    "session_id": "vis1",
                    "text": "look at my screen",
                }
            )
            for _ in range(40):
                ev = ws.receive_json()
                if ev["type"] in {"assistant_done", "error"}:
                    break
        assert len(spy.calls) == 2
        assert spy.calls[0][1] is False
        second_msgs, second_vision = spy.calls[1]
        assert second_vision is True
        assert any(m.has_image and len(m.images) == 1 for m in second_msgs)
        assert second_msgs[-1].images[0].mime_type == "image/jpeg"
        assert "/9j/4AAQSkZJRg==" not in second_msgs[-1].content
    finally:
        mem.close()
