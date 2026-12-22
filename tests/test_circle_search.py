"""Tests for Stage 7 Freehand Circle-to-Search overlay, privacy guard, and vision streaming."""

from __future__ import annotations

import json
import time
from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from sushi.body.safety import SafetyGate
from sushi.body.vision_grounding import VisionGroundingEngine, VisionPrivacyBlockedError
from sushi.core.config import SushiConfig, SushiMode
from sushi.core.memory import MemoryStore
from sushi.core.outbound_log import OutboundPayloadLog
from sushi.core.router import ChatMessage, RouterResponse, StreamChunk, TaskProfile
from sushi.presence.circle_search import (
    CIRCLE_QUICK_ACTIONS,
    SCREEN_REGION_CHIPS,
    CircleCaptureResult,
    CircleToSearchController,
    RegionCaptureResult,
    _HeadlessCircleOverlayBackend,
    check_circle_privacy,
    compute_region_chip_anchor,
    compute_stroke_bbox,
    crop_screenshot_bytes,
    normalize_region_bbox,
)
from sushi.presence.pill import PresencePill
from sushi.presence.tray import DEFAULT_TRAY_MENU, TrayController
from sushi.server.app import create_app


def _make_config(tmp_path: Path) -> SushiConfig:
    data_dir = tmp_path / "data"
    cfg_dir = tmp_path / "config"
    data_dir.mkdir(parents=True, exist_ok=True)
    cfg_dir.mkdir(parents=True, exist_ok=True)
    return SushiConfig(
        mode=SushiMode.LOCAL,
        port=8090,
        app_secret="test-secret-circle-1234567890",
        data_dir=data_dir,
        config_dir=cfg_dir,
        gemini_api_key="test-gemini-key",
        tts_backend="piper",
        wake_enabled=False,
        tray_enabled=False,
    )


def test_compute_stroke_bbox_applies_16px_padding_and_clamps_to_screen() -> None:
    bbox = compute_stroke_bbox([(5, 10), (1905, 1070)], 1920, 1080, padding=16)
    assert bbox == (0, 0, 1920, 1080)

    inner = compute_stroke_bbox([(100, 200), (250, 300)], 1920, 1080, padding=16)
    assert inner == (84, 184, 266, 316)

    with pytest.raises(ValueError, match="empty stroke"):
        compute_stroke_bbox([], 1920, 1080)


def test_crop_screenshot_bytes_produces_bounded_in_memory_png() -> None:
    img = Image.new("RGB", (400, 300), (18, 24, 32))
    try:
        raw, mime = crop_screenshot_bytes(img, (50, 40, 200, 180), max_bytes=128 * 1024)
        assert mime == "image/png"
        assert raw.startswith(b"\x89PNG\r\n\x1a\n")
        assert len(raw) <= 128 * 1024
    finally:
        img.close()


def test_check_circle_privacy_blocks_sensitive_windows_and_allows_safe() -> None:
    check_circle_privacy(window_titles=["Sushi Pill", "README.md - Notepad", "GitHub - Chrome"])

    for sensitive in (
        "1Password — Vault",
        "Bitwarden Password Manager",
        ".env - Visual Studio Code",
        "KeePassXC",
    ):
        with pytest.raises(VisionPrivacyBlockedError):
            check_circle_privacy(window_titles=["GitHub - Chrome", sensitive])


def test_circle_controller_happy_path_cancel_and_privacy_fail_closed() -> None:
    queries: list[CircleCaptureResult] = []
    backend = _HeadlessCircleOverlayBackend(
        fake_bounds=(0, 0, 800, 600),
        fake_points=[(100, 120), (200, 120), (200, 220), (100, 120)],
        fake_prompt=("fix_error", CIRCLE_QUICK_ACTIONS[1].prompt),
    )
    ctrl = CircleToSearchController(
        headless=True,
        backend=backend,
        on_query=queries.append,
    )
    assert ctrl.is_active is False

    # Privacy block must abort before lasso or prompt
    blocked_msgs: list[str] = []
    ctrl_blocked = CircleToSearchController(
        headless=True,
        backend=backend,
        on_privacy_blocked=blocked_msgs.append,
    )
    with pytest.raises(VisionPrivacyBlockedError):
        ctrl_blocked.trigger(window_titles=["1Password"])
    assert backend.lasso_calls == 0
    assert len(blocked_msgs) == 1
    assert ctrl_blocked.is_active is False

    # Happy path
    res = ctrl.trigger(window_titles=["Visual Studio Code - main.py"])
    assert res is not None
    assert res.bbox == (84, 104, 216, 236)
    assert res.action_id == "fix_error"
    assert res.mime_type == "image/png"
    assert res.image_bytes.startswith(b"\x89PNG")
    assert len(queries) == 1
    assert ctrl.is_active is False
    assert backend.active_overlay_open is False

    # Cancel on Esc / empty prompt
    cancel_backend = _HeadlessCircleOverlayBackend(fake_prompt=None)
    ctrl_cancel = CircleToSearchController(headless=True, backend=cancel_backend)
    assert ctrl_cancel.trigger(window_titles=["Notepad"]) is None
    assert ctrl_cancel.is_active is False


def test_tray_menu_and_pill_circle_trigger() -> None:
    actions = [item.action for item in DEFAULT_TRAY_MENU]
    assert "circle_search" in actions

    triggered: list[str] = []
    pill = PresencePill(
        headless=True,
        circle_hotkey="ctrl+alt+c",
        on_circle=lambda: triggered.append("circle"),
    )
    try:
        pill.trigger_circle()
        assert triggered == ["circle"]
    finally:
        pill.close()


class _FakeVisionRouter:
    def __init__(self) -> None:
        self.seen_messages: list[ChatMessage] = []

    async def stream(
        self,
        messages: Sequence[ChatMessage],
        *,
        profile: TaskProfile = TaskProfile.FAST,
    ) -> AsyncIterator[StreamChunk]:
        del profile
        self.seen_messages = list(messages)
        yield StreamChunk(
            delta="This is a Python KeyError ",
            provider="gemini",
            model="gemini-3.8-flash",
        )
        yield StreamChunk(
            delta="caused by a missing key.",
            provider="gemini",
            model="gemini-3.8-flash",
        )


class _FakeTtsEngine:
    def __init__(self) -> None:
        self.spoken: list[str] = []

    async def enqueue_speak(self, text: str) -> None:
        self.spoken.append(text)

    def barge_in(self, *, reason: str = "") -> None:
        del reason

    async def unload(self) -> None:
        return None


def test_circle_to_search_streams_vision_and_tts_without_base64_ws_leak(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path)
    mem = MemoryStore(data_dir=cfg.data_dir, config_dir=cfg.config_dir)
    fake_router = _FakeVisionRouter()
    fake_tts = _FakeTtsEngine()

    app = create_app(
        cfg,
        memory=mem,
        router=fake_router,  # type: ignore[arg-type]
        tts_engine=fake_tts,
        tray_controller=TrayController(headless=True),
        presence_pill=PresencePill(headless=True),
    )

    with TestClient(app) as client, client.websocket_connect("/ws") as ws:
        ws.send_json({"type": "auth", "secret": cfg.app_secret})
        time.sleep(0.05)
        res = app.state.circle_controller.trigger(
            window_titles=["Terminal"],
            override_prompt="Explain this error.",
            override_action_id="explain",
        )
        assert res is not None

        events: list[dict[str, Any]] = []
        for _ in range(15):
            raw = ws.receive_text()
            ev = json.loads(raw)
            events.append(ev)
            if ev.get("type") == "turn_stage" and ev.get("stage") in ("DONE", "ERROR"):
                break

    stages = [e.get("stage") for e in events if e.get("type") == "turn_stage"]
    assert "ROUTING" in stages
    assert "THINKING" in stages
    assert "DONE" in stages

    chunks = "".join(
        str(e.get("delta", "")) for e in events if e.get("type") == "assistant_chunk"
    )
    assert "KeyError" in chunks

    # Verify zero Base64 image leak in WS events or MemoryStore
    serialized_ws = json.dumps(events)
    assert "data:image/" not in serialized_ws
    assert "iVBORw0KGgo" not in serialized_ws

    # Verify ImagePart reached Gemini vision router
    assert any(m.has_image and m.images for m in fake_router.seen_messages)
    # Verify TTS voice reply was enqueued
    assert any("KeyError" in s for s in fake_tts.spoken)

    mem.close()


def test_normalize_region_bbox_handles_reverse_drag_dpi_scaling_and_clamping() -> None:
    # Reverse drag (x2 < x1, y2 < y1)
    assert normalize_region_bbox(300, 250, 100, 50, 1920, 1080) == (100, 50, 300, 250)

    # Logical coords scaled at 1.5x DPI and clamped to physical screen
    scaled = normalize_region_bbox(
        100,
        100,
        200,
        200,
        1920,
        1080,
        dpi_scale=1.5,
        coords_are_logical=True,
    )
    assert scaled == (150, 150, 300, 300)

    # Out-of-bounds clamping
    clamped = normalize_region_bbox(-50, -20, 2400, 1500, 1920, 1080)
    assert clamped == (0, 0, 1920, 1080)

    with pytest.raises(ValueError, match="Screen dimensions"):
        normalize_region_bbox(0, 0, 10, 10, 0, 1080)


def test_screen_region_chips_and_anchor_clamping() -> None:
    assert [c.action_id for c in SCREEN_REGION_CHIPS] == [
        "explain",
        "summarize",
        "translate",
        "click_act",
        "ask",
    ]
    assert [c.label for c in SCREEN_REGION_CHIPS] == [
        "Explain",
        "Summarize",
        "Translate",
        "Click / Act",
        "Ask",
    ]
    click_chip = next(c for c in SCREEN_REGION_CHIPS if c.action_id == "click_act")
    assert click_chip.requires_safety_gate is True
    ask_chip = next(c for c in SCREEN_REGION_CHIPS if c.action_id == "ask")
    assert ask_chip.requires_input is True

    # Below placement when space exists
    anchor_below = compute_region_chip_anchor((100, 100, 300, 200), (0, 0, 1920, 1080))
    assert anchor_below.placement == "below"
    assert anchor_below.y == 208

    # Above placement when near bottom edge
    anchor_above = compute_region_chip_anchor((100, 950, 300, 1060), (0, 0, 1920, 1080))
    assert anchor_above.placement == "above"
    assert anchor_above.y < 950

    # Inside placement when box covers nearly entire height
    anchor_inside = compute_region_chip_anchor((100, 10, 300, 1070), (0, 0, 1920, 1080))
    assert anchor_inside.placement == "inside"
    assert 8 <= anchor_inside.y <= 1080 - anchor_inside.height - 8


def test_capture_region_enforces_privacy_and_app_trust_fail_closed() -> None:
    class _CountingBackend(_HeadlessCircleOverlayBackend):
        def __init__(self) -> None:
            super().__init__(fake_bounds=(0, 0, 1200, 900))
            self.capture_calls = 0

        def capture_screen(self) -> tuple[Any, tuple[int, int, int, int]]:
            self.capture_calls += 1
            return super().capture_screen()

    class _DenyBankAppTrust:
        def is_capture_allowed(self, process_name: str = "", window_title: str = "") -> bool:
            return "bank" not in window_title.lower() and "keepass" not in process_name.lower()

    backend = _CountingBackend()
    blocked_events: list[str] = []
    ctrl = CircleToSearchController(
        headless=True,
        backend=backend,
        app_trust=_DenyBankAppTrust(),
        on_privacy_blocked=blocked_events.append,
    )

    # 1. Sensitive window blocks BEFORE pixel capture
    with pytest.raises(VisionPrivacyBlockedError):
        ctrl.capture_region(10, 10, 200, 200, window_titles=["1Password — Vault"])
    assert backend.capture_calls == 0

    # 2. AppTrust blocks BEFORE pixel capture
    with pytest.raises(VisionPrivacyBlockedError):
        ctrl.capture_region(
            10,
            10,
            200,
            200,
            window_titles=["My Bank Portal"],
            process_names=["msedge.exe"],
        )
    assert backend.capture_calls == 0

    # 3. Unexpected exception inside app_trust fails closed BEFORE pixel capture
    def _broken_trust(*_args: Any, **_kwargs: Any) -> bool:
        raise RuntimeError("trust db corrupt")

    with pytest.raises(VisionPrivacyBlockedError):
        ctrl.capture_region(
            10,
            10,
            200,
            200,
            window_titles=["Safe Notepad"],
            app_trust=_broken_trust,
        )
    assert backend.capture_calls == 0
    assert len(blocked_events) == 3

    # 4. Happy path with DPI scaling normalization
    region = ctrl.capture_region(
        200,
        150,
        100,
        50,
        dpi_scale=1.5,
        coords_are_logical=True,
        window_titles=["README.md - Notepad"],
        window_title="README.md - Notepad",
        process_name="notepad.exe",
    )
    assert isinstance(region, RegionCaptureResult)
    assert backend.capture_calls == 1
    assert region.bbox == (150, 75, 300, 225)
    assert region.logical_bbox == (100, 50, 200, 150)
    assert region.dpi_scale == 1.5
    assert region.image_bytes.startswith(b"\x89PNG\r\n\x1a\n")
    desc = region.to_descriptor_dict()
    assert len(desc["chips"]) == 5
    assert "image_bytes" not in desc
    assert "data:image/" not in json.dumps(desc)


async def test_dispatch_region_action_routes_chips_with_outbound_log_and_privacy_guard(
    tmp_path: Path,
) -> None:
    class _FakeRegionEngineRouter:
        def __init__(self) -> None:
            self.calls: list[list[ChatMessage]] = []

        async def complete(
            self,
            messages: Sequence[ChatMessage],
            *,
            profile: TaskProfile = TaskProfile.FAST,
            model_override: str | None = None,
            exclude_providers: Sequence[str] = (),
            requires_vision: bool = False,
        ) -> RouterResponse:
            del profile, model_override, exclude_providers, requires_vision
            self.calls.append(list(messages))
            txt = messages[-1].content
            if isinstance(txt, str) and "Locate UI target" in txt:
                return RouterResponse(
                    text=json.dumps(
                        {
                            "found": True,
                            "label": "Run Button",
                            "box_2d": [200, 200, 400, 400],
                            "confidence": 0.92,
                        }
                    ),
                    provider="gemini",
                    model="gemini-3.8-flash",
                    latency_ms=8.0,
                )
            return RouterResponse(
                text="Region explained cleanly.",
                provider="gemini",
                model="gemini-3.8-flash",
                latency_ms=10.0,
            )

    cfg = _make_config(tmp_path)
    mem = MemoryStore(data_dir=cfg.data_dir, config_dir=cfg.config_dir)
    fake_router = _FakeRegionEngineRouter()
    outbound = OutboundPayloadLog()
    clicks: list[tuple[int, int]] = []
    gate = SafetyGate(mem)
    try:
        engine = VisionGroundingEngine(
            config=cfg,
            router=fake_router,  # type: ignore[arg-type]
            foreground_title_fn=lambda: ("VS Code", 12),
            dpi_awareness_fn=lambda: True,
            safety_gate=gate,
            click_fn=lambda x, y: clicks.append((x, y)),
            outbound_log=outbound,
            amber_countdown_s=0.0,
        )
        ctrl = CircleToSearchController(
            headless=True,
            backend=_HeadlessCircleOverlayBackend(fake_bounds=(0, 0, 1280, 720)),
            vision_engine=engine,
            outbound_log=outbound,
        )
        region = ctrl.capture_region(
            100,
            100,
            500,
            400,
            window_titles=["VS Code"],
            window_title="VS Code",
        )

        explain_res = await ctrl.dispatch_region_action(region, action_id="explain")
        assert explain_res.ok is True
        assert explain_res.text == "Region explained cleanly."

        translate_res = await ctrl.dispatch_region_action(
            region,
            action_id="translate",
            target_language="Hindi",
        )
        assert translate_res.ok is True
        assert "Hindi" in str(fake_router.calls[-1][-1].content)

        act_res = await ctrl.dispatch_region_action(
            region,
            action_id="click_act",
            prompt="Click Run Button",
        )
        assert act_res.ok is True
        assert act_res.target is not None
        # bbox=(100, 100, 500, 400), center=(300,300)/1000 -> (100 + 120, 100 + 90) = (220, 190)
        assert clicks == [(220, 190)]

        # PrivacyRouterGuard blocks [private] prompt before hitting router
        with pytest.raises(VisionPrivacyBlockedError):
            await ctrl.dispatch_region_action(
                region,
                action_id="ask",
                prompt="[private] explain my secret key",
            )

        assert len(outbound.list_entries()) == 3
    finally:
        mem.close()


def test_check_circle_privacy_checks_all_procs_beyond_titles_len(tmp_path: Path) -> None:
    """When len(procs) > len(non_sushi_titles), trailing processes still hit app_trust."""
    from sushi.body.vision_grounding import VisionPrivacyBlockedError
    from sushi.core.memory import MemoryStore
    from sushi.presence.circle_search import check_circle_privacy
    from sushi.safety.app_trust import AppTrustLevel, AppTrustManager

    cfg = _make_config(tmp_path)
    mem = MemoryStore(data_dir=cfg.data_dir, config_dir=cfg.config_dir)
    try:
        trust = AppTrustManager(mem)
        trust.set_rule(process_name="signal.exe", trust_level=AppTrustLevel.NEVER_CAPTURE)

        # 1 window title + 2 processes: second process must NOT skip app_trust check
        with pytest.raises(VisionPrivacyBlockedError):
            check_circle_privacy(
                window_titles=["VS Code"],
                process_names=["code.exe", "signal.exe"],
                app_trust=trust,
            )
    finally:
        mem.close()


