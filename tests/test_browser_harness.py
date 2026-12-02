"""TDD tests for Slice 5: Lightweight CDP Browser Harness (`browser_harness.py`)."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

from sushi.body.safety import ApprovalTimeoutError, SafetyGate, SafetyTier
from sushi.body.watchdog import WatchdogCapExceededError
from sushi.core.config import SushiConfig
from sushi.core.memory import MemoryStore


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
        now_fn=lambda: datetime(2026, 12, 1, 12, 0, tzinfo=UTC),
    )


class _FakeCdpWebSocket:
    """In-memory mock CDP WebSocket responding to JSON-RPC commands."""

    def __init__(self, *, fail_method: str | None = None) -> None:
        self.sent: list[dict[str, Any]] = []
        self.closed = False
        self._fail_method = fail_method

    async def send(self, payload: str) -> None:
        msg = json.loads(payload)
        self.sent.append(msg)

    async def recv(self) -> str:
        last = self.sent[-1]
        method = last["method"]
        if self._fail_method and method == self._fail_method:
            return json.dumps(
                {"id": last["id"], "error": {"code": -32000, "message": f"boom:{method}"}}
            )
        if method == "Page.captureScreenshot":
            result: dict[str, Any] = {"data": "iVBORw0KGgo="}
        elif method == "Runtime.evaluate":
            result = {"result": {"value": {"title": "Example", "url": "https://example.com"}}}
        elif method == "Page.navigate":
            result = {"frameId": "frame-1"}
        else:
            result = {"ok": True}
        return json.dumps({"id": last["id"], "result": result})

    async def close(self) -> None:
        self.closed = True


def _mock_cdp_transport(*, reachable: bool = True) -> httpx.MockTransport:
    def _handler(request: httpx.Request) -> httpx.Response:
        if not reachable:
            raise httpx.ConnectError("Connection refused", request=request)
        if request.url.path == "/json/version":
            return httpx.Response(
                200,
                json={
                    "Browser": "Chrome/132.0",
                    "webSocketDebuggerUrl": "ws://127.0.0.1:9222/devtools/browser/abc",
                },
            )
        if request.url.path == "/json/list":
            return httpx.Response(
                200,
                json=[
                    {
                        "id": "tab-1",
                        "type": "page",
                        "title": "Example",
                        "url": "https://example.com",
                        "webSocketDebuggerUrl": "ws://127.0.0.1:9222/devtools/page/tab-1",
                    }
                ],
            )
        return httpx.Response(404, json={"error": "not found"})

    return httpx.MockTransport(_handler)


async def test_browser_harness_attach_only_cdp_operations(tmp_path: Path) -> None:
    """Attach-only mode uses existing CDP endpoint without launching any browser process."""
    from sushi.body.browser_harness import BrowserHarness

    mem = _make_memory(tmp_path)
    try:
        gate = SafetyGate(mem)
        cfg = SushiConfig(
            data_dir=tmp_path / "data",
            config_dir=tmp_path / "config",
            browser_cdp_url="http://127.0.0.1:9222",
        )
        ws = _FakeCdpWebSocket()
        spawned_procs: list[int] = []

        harness = BrowserHarness(
            config=cfg,
            safety_gate=gate,
            http_client_factory=lambda: httpx.AsyncClient(
                transport=_mock_cdp_transport(reachable=True)
            ),
            ws_factory=lambda _url: asyncio.sleep(0, result=ws),
            popen_fn=lambda *_a, **_kw: spawned_procs.append(999),
            amber_countdown_s=0.0,
        )

        tabs = await harness.list_tabs()
        assert tabs.ok is True and tabs.safety_tier == SafetyTier.GREEN
        assert tabs.output[0]["id"] == "tab-1"

        info = await harness.page_info()
        assert info.ok is True and info.output["title"] == "Example"

        shot = await harness.browser_screenshot()
        assert shot.ok is True and shot.output["data"] == "iVBORw0KGgo="

        nav = await harness.goto_url("https://example.com/docs")
        assert nav.ok is True and nav.safety_tier == SafetyTier.YELLOW

        click = await harness.click_at_xy(120, 240, label="Docs Link")
        assert click.ok is True and click.safety_tier == SafetyTier.YELLOW

        typed = await harness.type_text("sushi", selector="input[name='q']")
        assert typed.ok is True and typed.safety_tier == SafetyTier.YELLOW

        assert spawned_procs == []
        await harness.close()
        assert ws.closed is True
    finally:
        mem.close()


async def test_browser_harness_unreachable_cdp_fails_fast_without_spawning(
    tmp_path: Path,
) -> None:
    """Default attach-only mode raises BrowserCdpUnreachableError and spawns 0 MB."""
    from sushi.body.browser_harness import BrowserCdpUnreachableError, BrowserHarness

    mem = _make_memory(tmp_path)
    try:
        gate = SafetyGate(mem)
        cfg = SushiConfig(data_dir=tmp_path / "data", config_dir=tmp_path / "config")
        spawn_called = False

        def _fail_popen(*_a: Any, **_kw: Any) -> Any:
            nonlocal spawn_called
            spawn_called = True
            raise AssertionError("Must not spawn browser in attach-only mode")

        harness = BrowserHarness(
            config=cfg,
            safety_gate=gate,
            http_client_factory=lambda: httpx.AsyncClient(
                transport=_mock_cdp_transport(reachable=False)
            ),
            popen_fn=_fail_popen,
            amber_countdown_s=0.0,
        )

        with pytest.raises(BrowserCdpUnreachableError) as exc_info:
            await harness.list_tabs()
        assert exc_info.value.error_code == "BROWSER_CDP_UNREACHABLE"
        assert spawn_called is False
    finally:
        mem.close()


async def test_browser_harness_bounded_headless_headroom_and_cleanup(tmp_path: Path) -> None:
    """Bounded headless checks RSS headroom and always runs kill_proc_tree in try/finally."""
    from sushi.body.browser_harness import BrowserHarness

    mem = _make_memory(tmp_path)
    try:
        gate = SafetyGate(mem)
        cfg = SushiConfig(
            data_dir=tmp_path / "data",
            config_dir=tmp_path / "config",
            max_ram_mb=500,
            bridge_idle_ttl_s=60,
        )

        # Insufficient RSS headroom (300 + 220 >= 500) rejects launch before Popen
        harness_full = BrowserHarness(
            config=cfg,
            safety_gate=gate,
            allow_bounded_headless=True,
            rss_fn=lambda _pid: 300.0,
            which_fn=lambda _name: "C:\\mock\\msedge.exe",
            amber_countdown_s=0.0,
        )
        with pytest.raises(WatchdogCapExceededError):
            await harness_full.page_info()

        # Sufficient RSS headroom (120 + 220 < 500) spawns, then cleans up in finally on error
        class _FakeProc:
            pid = 43210

        killed: list[int] = []
        now_box = [1000.0]
        probe_calls = 0

        def _headless_transport() -> httpx.AsyncClient:
            def _handler(request: httpx.Request) -> httpx.Response:
                nonlocal probe_calls
                probe_calls += 1
                if probe_calls == 1:
                    raise httpx.ConnectError("No existing CDP", request=request)
                if request.url.path == "/json/list":
                    return httpx.Response(
                        200,
                        json=[
                            {
                                "id": "t1",
                                "type": "page",
                                "url": "about:blank",
                                "webSocketDebuggerUrl": "ws://127.0.0.1:9222/devtools/page/t1",
                            }
                        ],
                    )
                return httpx.Response(
                    200,
                    json={"webSocketDebuggerUrl": "ws://127.0.0.1:9222/devtools/browser/h1"},
                )

            return httpx.AsyncClient(transport=httpx.MockTransport(_handler))

        failing_ws = _FakeCdpWebSocket(fail_method="Runtime.evaluate")
        harness_ok = BrowserHarness(
            config=cfg,
            safety_gate=gate,
            allow_bounded_headless=True,
            rss_fn=lambda _pid: 120.0,
            kill_fn=lambda pid: killed.append(pid) or True,
            which_fn=lambda name: "C:\\mock\\msedge.exe" if name == "msedge" else None,
            popen_fn=lambda *_a, **_kw: _FakeProc(),
            http_client_factory=_headless_transport,
            ws_factory=lambda _url: asyncio.sleep(0, result=failing_ws),
            clock=lambda: now_box[0],
            amber_countdown_s=0.0,
        )

        # Action raises CDP error inside bounded_session -> try/finally MUST still kill proc tree
        with pytest.raises(RuntimeError, match="boom:Runtime.evaluate"):
            async with harness_ok.bounded_session():
                await harness_ok.page_info()
        assert killed == [43210]
        assert failing_ws.closed is True

        # Also verify 60s idle reap terminates a live bounded headless child
        probe_calls = 0
        ok_ws = _FakeCdpWebSocket()
        harness_idle = BrowserHarness(
            config=cfg,
            safety_gate=gate,
            allow_bounded_headless=True,
            rss_fn=lambda _pid: 120.0,
            kill_fn=lambda pid: killed.append(pid) or True,
            which_fn=lambda name: "C:\\mock\\msedge.exe" if name == "msedge" else None,
            popen_fn=lambda *_a, **_kw: _FakeProc(),
            http_client_factory=_headless_transport,
            ws_factory=lambda _url: asyncio.sleep(0, result=ok_ws),
            clock=lambda: now_box[0],
            amber_countdown_s=0.0,
        )
        res = await harness_idle.page_info()
        assert res.ok is True
        now_box[0] = 1061.0
        assert await harness_idle.reap_idle() is True
        assert killed[-1] == 43210
    finally:
        mem.close()


async def test_browser_harness_red_tier_blocks_submit_auth_and_downloads(tmp_path: Path) -> None:
    """Sensitive browser actions (submit, password/auth, downloads, mutating js) fail closed."""
    from sushi.body.browser_harness import BrowserHarness

    mem = _make_memory(tmp_path)
    try:
        cards: list[dict[str, Any]] = []
        card_ready = asyncio.Event()

        async def _on_card(payload: dict[str, Any]) -> None:
            cards.append(payload)
            if len(cards) >= 2:
                card_ready.set()

        gate = SafetyGate(mem, on_approval_request=_on_card)
        cfg = SushiConfig(data_dir=tmp_path / "data", config_dir=tmp_path / "config")
        ws = _FakeCdpWebSocket()
        harness = BrowserHarness(
            config=cfg,
            safety_gate=gate,
            http_client_factory=lambda: httpx.AsyncClient(
                transport=_mock_cdp_transport(reachable=True)
            ),
            ws_factory=lambda _url: asyncio.sleep(0, result=ws),
            amber_countdown_s=0.0,
        )

        # Password field typing escalates to Red and fails closed on timeout
        with pytest.raises(ApprovalTimeoutError):
            await harness.type_text(
                "hunter2",
                selector="input[type='password']",
                field_type="password",
                ttl_seconds=0.03,
            )

        # Form submit & download exec escalate to Red; approve succeeds cleanly
        task = asyncio.create_task(
            harness.submit_form("form#checkout", ttl_seconds=1.0)
        )
        await asyncio.wait_for(card_ready.wait(), timeout=2.0)
        assert len(cards) == 2
        mem.resolve_approval(cards[1]["request_id"], decision="approve")
        res = await task
        assert res.ok is True
        assert res.safety_tier == SafetyTier.RED

        with pytest.raises(ApprovalTimeoutError):
            await harness.download_file("https://example.com/setup.exe", ttl_seconds=0.03)

        assert gate.pending_event_count == 0
    finally:
        gate.close()
        mem.close()


async def test_browser_harness_dom_text_version_fallback_and_reap(tmp_path: Path) -> None:
    """Covers dom_text, /json/version ws fallback, idle reap early-return, and module reap_idle."""
    from sushi.body.browser_harness import BrowserCdpUnreachableError, BrowserHarness, reap_idle

    mem = _make_memory(tmp_path)
    try:
        gate = SafetyGate(mem)
        cfg = SushiConfig(data_dir=tmp_path / "data", config_dir=tmp_path / "config")
        ws = _FakeCdpWebSocket()
        now_box = [100.0]

        def _version_only_transport() -> httpx.AsyncClient:
            def _handler(request: httpx.Request) -> httpx.Response:
                if request.url.path == "/json/list":
                    return httpx.Response(200, json=[])
                return httpx.Response(
                    200,
                    json={"webSocketDebuggerUrl": "ws://127.0.0.1:9222/devtools/browser/v1"},
                )

            return httpx.AsyncClient(transport=httpx.MockTransport(_handler))

        harness = BrowserHarness(
            config=cfg,
            safety_gate=gate,
            http_client_factory=_version_only_transport,
            ws_factory=lambda _url: asyncio.sleep(0, result=ws),
            clock=lambda: now_box[0],
            amber_countdown_s=0.0,
        )
        assert await reap_idle(harness) is False
        dom_res = await harness.dom_text()
        assert dom_res.ok is True
        now_box[0] = 110.0
        assert await reap_idle(harness) is False
        assert await reap_idle(harness, force=True) is True

        harness_missing_bin = BrowserHarness(
            config=cfg,
            safety_gate=gate,
            allow_bounded_headless=True,
            rss_fn=lambda _pid: 100.0,
            which_fn=lambda _name: None,
            http_client_factory=lambda: httpx.AsyncClient(
                transport=_mock_cdp_transport(reachable=False)
            ),
        )
        with pytest.raises(BrowserCdpUnreachableError, match="No browser executable"):
            await harness_missing_bin.list_tabs()
    finally:
        mem.close()


async def test_browser_harness_dead_ws_recovery_timeout_and_loopback_validation(
    tmp_path: Path,
) -> None:
    """Dead/timed-out CDP sockets clear self._ws for recovery; non-loopback CDP is rejected."""
    from sushi.body.browser_harness import BrowserCdpUnreachableError, BrowserHarness
    from sushi.core.config import ConfigError

    with pytest.raises(ConfigError, match="loopback"):
        SushiConfig(
            data_dir=tmp_path / "data",
            config_dir=tmp_path / "config",
            browser_cdp_url="http://evil.example:9222",
        ).validate()

    mem = _make_memory(tmp_path)
    try:
        gate = SafetyGate(mem)
        cfg = SushiConfig(data_dir=tmp_path / "data", config_dir=tmp_path / "config")

        class _HangingOrBrokenWs:
            def __init__(self, *, hang: bool) -> None:
                self.hang = hang
                self.closed = False

            async def send(self, _payload: str) -> None:
                return None

            async def recv(self) -> str:
                if self.hang:
                    await asyncio.sleep(5.0)
                return json.dumps(
                    {"id": 1, "result": {"result": {"value": {"title": "OK", "url": "https://x"}}}}
                )

            async def close(self) -> None:
                self.closed = True

        sockets: list[Any] = [_HangingOrBrokenWs(hang=True), _FakeCdpWebSocket()]
        ws_iter = iter(sockets)

        harness = BrowserHarness(
            config=cfg,
            safety_gate=gate,
            http_client_factory=lambda: httpx.AsyncClient(
                transport=_mock_cdp_transport(reachable=True)
            ),
            ws_factory=lambda _url: asyncio.sleep(0, result=next(ws_iter)),
            cdp_timeout_s=0.05,
            amber_countdown_s=0.0,
        )

        # First call times out -> clears dead self._ws and closes it
        with pytest.raises(TimeoutError):
            await harness.page_info()
        assert sockets[0].closed is True

        # Second call reconnects cleanly to fresh socket
        res = await harness.page_info()
        assert res.ok is True and res.output["title"] == "Example"

        # Bounded headless exits fast if spawned process terminates immediately
        class _DeadProc:
            pid = 99991

            def poll(self) -> int:
                return 1

        killed: list[int] = []
        harness_dead = BrowserHarness(
            config=cfg,
            safety_gate=gate,
            allow_bounded_headless=True,
            rss_fn=lambda _p: 100.0,
            kill_fn=lambda pid: killed.append(pid) or True,
            which_fn=lambda name: "C:\\mock\\msedge.exe" if name == "msedge" else None,
            popen_fn=lambda *_a, **_kw: _DeadProc(),
            http_client_factory=lambda: httpx.AsyncClient(
                transport=_mock_cdp_transport(reachable=False)
            ),
            amber_countdown_s=0.0,
        )
        with pytest.raises(BrowserCdpUnreachableError, match="exited early"):
            await harness_dead.list_tabs()
        assert killed == [99991]
    finally:
        mem.close()


async def test_browser_harness_file_backed_dom_snapshot_and_cleanup(tmp_path: Path) -> None:
    """Large DOM snapshots spill to a bounded temp file, return a compact summary, and clean up."""
    from sushi.body.browser_harness import MAX_INLINE_DOM_EXCERPT_CHARS, BrowserHarness

    mem = _make_memory(tmp_path)
    try:
        gate = SafetyGate(mem)
        cfg = SushiConfig(data_dir=tmp_path / "data", config_dir=tmp_path / "config")

        huge_text = "Header Banner\n" + ("Very long accessibility tree node text. " * 6000)
        interactive = [
            {"tag": "button", "text": f"Action {i}", "id": f"btn-{i}"} for i in range(40)
        ]

        class _HugeDomWs(_FakeCdpWebSocket):
            async def recv(self) -> str:
                last = self.sent[-1]
                if last["method"] == "Runtime.evaluate":
                    return json.dumps(
                        {
                            "id": last["id"],
                            "result": {
                                "result": {
                                    "value": {
                                        "title": "Massive App",
                                        "url": "https://app.example.com/dashboard",
                                        "text": huge_text,
                                        "interactive": interactive,
                                    }
                                }
                            },
                        }
                    )
                return await super().recv()

        ws = _HugeDomWs()
        harness = BrowserHarness(
            config=cfg,
            safety_gate=gate,
            http_client_factory=lambda: httpx.AsyncClient(
                transport=_mock_cdp_transport(reachable=True)
            ),
            ws_factory=lambda _url: asyncio.sleep(0, result=ws),
            amber_countdown_s=0.0,
        )

        snap_path: Path | None = None
        async with harness.bounded_session():
            res = await harness.dom_snapshot()
            assert res.ok is True
            assert res.safety_tier == SafetyTier.GREEN
            out = res.output
            assert out["url"] == "https://app.example.com/dashboard"
            assert out["title"] == "Massive App"
            assert len(out["excerpt"]) <= MAX_INLINE_DOM_EXCERPT_CHARS
            assert 1 <= len(out["interactive_elements"]) <= 25
            assert out["full_bytes"] > 10_000
            snap_path = Path(out["snapshot_path"])
            assert snap_path.is_file()
            dumped = json.loads(snap_path.read_text(encoding="utf-8"))
            assert dumped["title"] == "Massive App"
            assert len(dumped["text"]) > MAX_INLINE_DOM_EXCERPT_CHARS

        # Bounded session exit must clean up temp snapshot artifacts
        assert snap_path is not None
        assert not snap_path.exists()
    finally:
        mem.close()


async def test_browser_harness_snapshot_multibyte_and_oversized_fields_stay_valid_json(
    tmp_path: Path,
) -> None:
    """Multibyte UTF-8 and oversized title/url/interactive fields stay valid JSON under cap."""
    from sushi.body.browser_harness import MAX_SNAPSHOT_DUMP_BYTES, BrowserHarness

    mem = _make_memory(tmp_path)
    try:
        gate = SafetyGate(mem)
        cfg = SushiConfig(data_dir=tmp_path / "data", config_dir=tmp_path / "config")
        emoji_text = "🚀" * 200_000  # 800 KB UTF-8
        huge_title = "T" * 10_000
        huge_url = "https://example.com/" + ("u" * 10_000)
        huge_interactive = [
            {"tag": "button", "text": "B" * 5000, "id": f"id-{i}", "href": "https://x/" * 200}
            for i in range(30)
        ]

        class _WeirdDomWs(_FakeCdpWebSocket):
            async def recv(self) -> str:
                last = self.sent[-1]
                if last["method"] == "Runtime.evaluate":
                    return json.dumps(
                        {
                            "id": last["id"],
                            "result": {
                                "result": {
                                    "value": {
                                        "title": huge_title,
                                        "url": huge_url,
                                        "text": emoji_text,
                                        "interactive": huge_interactive,
                                    }
                                }
                            },
                        }
                    )
                return await super().recv()

        ws = _WeirdDomWs()
        harness = BrowserHarness(
            config=cfg,
            safety_gate=gate,
            http_client_factory=lambda: httpx.AsyncClient(
                transport=_mock_cdp_transport(reachable=True)
            ),
            ws_factory=lambda _url: asyncio.sleep(0, result=ws),
            amber_countdown_s=0.0,
        )

        async with harness.bounded_session():
            res = await harness.dom_snapshot()
            assert res.ok is True
            out = res.output
            assert len(out["title"]) <= 512
            assert len(out["url"]) <= 2048
            snap_path = Path(out["snapshot_path"])
            raw = snap_path.read_bytes()
            assert len(raw) <= MAX_SNAPSHOT_DUMP_BYTES
            parsed = json.loads(raw.decode("utf-8"))
            assert parsed["truncated"] is True
    finally:
        mem.close()


async def test_browser_harness_snapshot_blocks_symlink_and_reap_idle_cleans_after_dead_ws(
    tmp_path: Path,
) -> None:
    """Snapshot writer blocks symlink/junction hijacks and reap_idle cleans leaked temp dirs."""
    import os
    import sys

    from sushi.body.browser_harness import BrowserHarness

    mem = _make_memory(tmp_path)
    try:
        gate = SafetyGate(mem)
        cfg = SushiConfig(data_dir=tmp_path / "data", config_dir=tmp_path / "config")
        ws = _FakeCdpWebSocket()
        harness = BrowserHarness(
            config=cfg,
            safety_gate=gate,
            http_client_factory=lambda: httpx.AsyncClient(
                transport=_mock_cdp_transport(reachable=True)
            ),
            ws_factory=lambda _url: asyncio.sleep(0, result=ws),
            amber_countdown_s=0.0,
        )

        res = await harness.dom_snapshot()
        snap_path = Path(res.output["snapshot_path"])
        snap_dir = snap_path.parent
        assert snap_path.is_file()

        # 1. Pre-planted outside file via symlink/junction swap must be rejected
        outside_file = tmp_path / "outside_target.json"
        outside_file.write_text("UNTOUCHED", encoding="utf-8")
        next_snap = snap_dir / f"snapshot_{harness._snapshot_seq + 1}.json"
        try:
            os.symlink(outside_file, next_snap)
            symlink_planted = True
        except OSError:
            # Windows without symlink privilege: test directory junction swap instead
            symlink_planted = False

        if symlink_planted:
            with pytest.raises((OSError, RuntimeError)):
                harness._write_snapshot_artifact({"text": "hijack"})
            assert outside_file.read_text(encoding="utf-8") == "UNTOUCHED"
            next_snap.unlink(missing_ok=True)
        elif sys.platform == "win32":
            import _winapi
            import shutil

            outside_dir = tmp_path / "outside_dir"
            outside_dir.mkdir()
            shutil.rmtree(snap_dir)
            _winapi.CreateJunction(str(outside_dir), str(snap_dir))
            try:
                with pytest.raises((OSError, RuntimeError)):
                    harness._write_snapshot_artifact({"text": "hijack"})
                assert list(outside_dir.iterdir()) == []
            finally:
                os.rmdir(snap_dir)

        # 2. Even after dead WS reset (_ws is None), reap_idle(force=True) cleans snapshot artifacts
        await harness._reset_dead_ws(ws)
        assert harness._ws is None and harness._spawned_pid is None
        reaped = await harness.reap_idle(force=True)
        assert reaped is True
        assert not snap_path.exists()
        assert not snap_dir.exists()
    finally:
        mem.close()

