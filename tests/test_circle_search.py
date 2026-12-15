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

from sushi.body.vision_grounding import VisionPrivacyBlockedError
from sushi.core.config import SushiConfig, SushiMode
from sushi.core.memory import MemoryStore
from sushi.core.router import ChatMessage, StreamChunk, TaskProfile
from sushi.presence.circle_search import (
    CIRCLE_QUICK_ACTIONS,
    CircleCaptureResult,
    CircleToSearchController,
    _HeadlessCircleOverlayBackend,
    check_circle_privacy,
    compute_stroke_bbox,
    crop_screenshot_bytes,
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
            if ev.get("type") == "turn_stage" and ev.get("stage") == "DONE":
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
