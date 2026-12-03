"""Red-first TDD tests for Phase 6 Slice 1: Tier 3 Cloud Vision Grounding & Multimodal Router."""

from __future__ import annotations

import base64
import json
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest

from sushi.core.config import BannedModelError, ConfigError, SushiConfig, load_config


def _make_config(**overrides: object) -> SushiConfig:
    defaults: dict[str, object] = {
        "gemini_api_key": "test-gemini-key",
        "groq_api_key": "test-groq-key",
        "openrouter_api_key": "test-openrouter-key",
        "nvidia_nim_api_key": "test-nim-key",
    }
    defaults.update(overrides)
    return SushiConfig(**defaults)  # type: ignore[arg-type]


def test_config_loads_phase6_defaults_and_rejects_invalid_bounds(tmp_path: Path) -> None:
    """SushiConfig parses Phase 6 defaults/overrides and enforces positive bounds."""
    cfg = load_config(env_file=tmp_path / "missing.env", environ={})
    assert cfg.vision_max_steps == 5
    assert cfg.amber_countdown_s == 3.0
    assert cfg.night_watch_lock_on_exit is True
    assert cfg.clipboard_watch_enabled is False
    assert cfg.disk_low_mb == 1024

    override_cfg = load_config(
        env_file=tmp_path / "missing.env",
        environ={
            "SUSHI_VISION_MAX_STEPS": "3",
            "SUSHI_AMBER_COUNTDOWN_S": "1.5",
            "SUSHI_NIGHT_WATCH_LOCK_ON_EXIT": "false",
            "SUSHI_CLIPBOARD_WATCH_ENABLED": "true",
            "SUSHI_DISK_LOW_MB": "2048",
        },
    )
    assert override_cfg.vision_max_steps == 3
    assert override_cfg.amber_countdown_s == 1.5
    assert override_cfg.night_watch_lock_on_exit is False
    assert override_cfg.clipboard_watch_enabled is True
    assert override_cfg.disk_low_mb == 2048

    with pytest.raises(ConfigError, match="SUSHI_VISION_MAX_STEPS"):
        load_config(env_file=tmp_path / "missing.env", environ={"SUSHI_VISION_MAX_STEPS": "0"})
    with pytest.raises(ConfigError, match="SUSHI_AMBER_COUNTDOWN_S"):
        load_config(
            env_file=tmp_path / "missing.env", environ={"SUSHI_AMBER_COUNTDOWN_S": "-0.5"}
        )
    with pytest.raises(ConfigError, match="SUSHI_DISK_LOW_MB"):
        load_config(env_file=tmp_path / "missing.env", environ={"SUSHI_DISK_LOW_MB": "0"})


async def test_router_encodes_image_parts_for_gemini_and_openrouter_and_blocks_non_vision() -> None:
    """ImagePart serializes to Gemini inlineData / OpenRouter image_url and skips text-only Ergo."""
    from sushi.core.router import ChatMessage, ImagePart, LLMRouter, RouterError, TaskProfile

    sample_b64 = base64.b64encode(b"\x89PNG\r\n\x1a\nfake").decode("ascii")
    img = ImagePart(mime_type="image/png", data_b64=sample_b64, detail="high")
    msgs = [ChatMessage(role="user", content="Find the Save button", images=(img,))]

    captured_requests: list[tuple[str, dict[str, Any]]] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        captured_requests.append((str(request.url), body))
        url = str(request.url)
        if "generativelanguage.googleapis.com" in url:
            return httpx.Response(
                200,
                json={"candidates": [{"content": {"parts": [{"text": '{"ok": true}'}]}}]},
            )
        if "openrouter.ai" in url:
            return httpx.Response(
                200,
                json={"choices": [{"message": {"content": '{"ok": true}'}}]},
            )
        return httpx.Response(500, text="unexpected provider")

    cfg = _make_config(bedrock_enabled=True, aws_bearer_token_bedrock="test-ergo-token")
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    router = LLMRouter(cfg, client=client)

    # Gemini FAST encodes inlineData
    res_gem = await router.complete(msgs, profile=TaskProfile.FAST)
    assert res_gem.provider == "gemini"
    assert res_gem.model == "gemini-3.8-flash"
    gem_url, gem_body = captured_requests[-1]
    assert "gemini-3.8-flash" in gem_url
    parts = gem_body["contents"][0]["parts"]
    assert parts[0] == {"text": "Find the Save button"}
    assert parts[1] == {"inlineData": {"mimeType": "image/png", "data": sample_b64}}

    # OpenRouter encodes image_url data URI
    res_or = await router.complete(msgs, profile=TaskProfile.FAST, provider_override="openrouter")
    assert res_or.provider == "openrouter"
    _, or_body = captured_requests[-1]
    or_content = or_body["messages"][0]["content"]
    assert or_content[0] == {"type": "text", "text": "Find the Save button"}
    assert or_content[1] == {
        "type": "image_url",
        "image_url": {"url": f"data:image/png;base64,{sample_b64}", "detail": "high"},
    }

    # Non-vision providers (Groq, NIM, Cloudflare, text-only Ergo) MUST be rejected
    for non_vision in ("groq", "nvidia_nim", "bedrock"):
        with pytest.raises(RouterError):
            await router.complete(msgs, provider_override=non_vision)


def test_vision_grounding_lazy_imports_and_zero_eager_pil_mss() -> None:
    """Importing vision_grounding MUST NOT eagerly import mss or PIL into sys.modules."""
    sys.modules.pop("mss", None)
    sys.modules.pop("PIL", None)
    sys.modules.pop("PIL.Image", None)

    import sushi.body.vision_grounding as vg  # noqa: F401

    assert "mss" not in sys.modules
    assert "PIL" not in sys.modules
    assert "PIL.Image" not in sys.modules


def test_capture_downscale_byte_cap_and_gdi_handle_cleanup() -> None:
    """Capture enforces bounded resolution/bytes and cleans Win32 GDI handles in finally."""
    from sushi.body.vision_grounding import VisionGroundingEngine, VisionGroundingError

    gdi_events: list[str] = []

    class _FakeGdiBackend:
        def get_window_rect(self, hwnd: int) -> tuple[int, int, int, int]:
            return (100, 50, 2660, 1490)  # 2560x1440 oversized window

        def get_dpi_for_window(self, hwnd: int) -> int:
            return 144  # 150% DPI

        def get_window_dc(self, hwnd: int) -> int:
            gdi_events.append("GetDC")
            return 11

        def release_dc(self, hwnd: int, hdc: int) -> int:
            gdi_events.append("ReleaseDC")
            return 1

        def create_compatible_dc(self, hdc: int) -> int:
            gdi_events.append("CreateCompatibleDC")
            return 22

        def delete_dc(self, hdc: int) -> int:
            gdi_events.append("DeleteDC")
            return 1

        def create_compatible_bitmap(self, hdc: int, width: int, height: int) -> int:
            gdi_events.append("CreateCompatibleBitmap")
            return 33

        def select_object(self, hdc: int, obj: int) -> int:
            gdi_events.append("SelectObject")
            return 44

        def delete_object(self, obj: int) -> int:
            gdi_events.append("DeleteObject")
            return 1

        def print_window(self, hwnd: int, hdc: int, flags: int) -> int:
            gdi_events.append(f"PrintWindow:{flags}")
            return 1

        def read_bitmap_rgb(self, hdc: int, hbmp: int, width: int, height: int) -> bytes:
            return b"\x10\x20\x30" * (width * height)

    # Encode via deterministic mock encoder verifying downscale <= 1280px and byte cap
    encoded_sizes: list[tuple[int, int, int]] = []

    def _mock_encode(
        rgb: bytes, width: int, height: int, *, max_edge_px: int, max_bytes: int
    ) -> tuple[str, bytes, int, int]:
        scale = min(1.0, max_edge_px / max(width, height))
        out_w = max(1, int(round(width * scale)))
        out_h = max(1, int(round(height * scale)))
        encoded_sizes.append((out_w, out_h, max_bytes))
        payload = b"\xff\xd8\xff\xe0" + b"J" * 256
        assert len(payload) <= max_bytes
        return ("image/jpeg", payload, out_w, out_h)

    router = object()
    engine = VisionGroundingEngine(
        config=_make_config(),
        router=router,  # type: ignore[arg-type]
        gdi_backend=_FakeGdiBackend(),
        image_encoder=_mock_encode,
        dpi_awareness_fn=lambda: True,
        foreground_title_fn=lambda: ("Notepad", 555),
    )

    frame = engine.capture(hwnd=555, window_title="Notepad")
    assert frame.mime_type == "image/jpeg"
    assert frame.width <= 1280
    assert frame.height <= 1280
    assert frame.capture_width == 2560
    assert frame.capture_height == 1440
    assert frame.dpi_scale == 1.5
    assert "PrintWindow:2" in gdi_events  # PW_RENDERFULLCONTENT=2
    # All GDI handles MUST be cleaned up in reverse order
    assert "DeleteObject" in gdi_events
    assert "DeleteDC" in gdi_events
    assert "ReleaseDC" in gdi_events

    # Even if PrintWindow fails/raises, GDI handles are STILL cleaned up
    gdi_events.clear()

    class _FailingPrintWindow(_FakeGdiBackend):
        def print_window(self, hwnd: int, hdc: int, flags: int) -> int:
            gdi_events.append("PrintWindow:fail")
            return 0

    failing_engine = VisionGroundingEngine(
        config=_make_config(),
        router=router,  # type: ignore[arg-type]
        gdi_backend=_FailingPrintWindow(),
        image_encoder=_mock_encode,
        dpi_awareness_fn=lambda: True,
        foreground_title_fn=lambda: ("Notepad", 555),
    )
    with pytest.raises(VisionGroundingError):
        failing_engine.capture(hwnd=555, window_title="Notepad")
    assert "DeleteObject" in gdi_events
    assert "DeleteDC" in gdi_events
    assert "ReleaseDC" in gdi_events

    # Oversized payload exceeding byte cap is rejected cleanly
    def _huge_encode(
        _rgb: bytes, width: int, height: int, *, max_edge_px: int, max_bytes: int
    ) -> tuple[str, bytes, int, int]:
        return ("image/png", b"X" * (max_bytes + 1), width, height)

    huge_engine = VisionGroundingEngine(
        config=_make_config(),
        router=router,  # type: ignore[arg-type]
        gdi_backend=_FakeGdiBackend(),
        image_encoder=_huge_encode,
        dpi_awareness_fn=lambda: True,
        foreground_title_fn=lambda: ("Notepad", 555),
    )
    with pytest.raises(VisionGroundingError, match="byte cap"):
        huge_engine.capture(hwnd=555, window_title="Notepad")


@pytest.mark.parametrize(
    ("dpi_scale", "logical_coords", "origin", "size", "norm_xy", "expected_xy"),
    [
        # 100% DPI on primary monitor
        (1.0, False, (0, 0), (1920, 1080), (500.0, 500.0), (960, 540)),
        # 125% DPI logical region mapped to physical pixels
        (1.25, True, (100, 80), (800, 600), (500.0, 250.0), (625, 288)),
        # 150% DPI on negative-offset secondary monitor
        (1.5, False, (-1920, 120), (1920, 1080), (250.0, 500.0), (-1440, 660)),
        # Out-of-bounds clamping in transform helper keeps click strictly inside region
        (1.0, False, (100, 200), (400, 300), (1200.0, -50.0), (499, 200)),
    ],
)
def test_dpi_scaling_and_monitor_origin_coordinate_transform(
    dpi_scale: float,
    logical_coords: bool,
    origin: tuple[int, int],
    size: tuple[int, int],
    norm_xy: tuple[float, float],
    expected_xy: tuple[int, int],
) -> None:
    """Coordinate transform handles 100%/125%/150% DPI, negative monitor offsets, and clamping."""
    from sushi.body.vision_grounding import map_normalized_point_to_physical

    dpi_calls: list[int] = []

    def _fake_set_dpi(ctx: int) -> bool:
        dpi_calls.append(ctx)
        return True

    from sushi.body.vision_grounding import enable_per_monitor_v2_dpi

    assert enable_per_monitor_v2_dpi(set_context_fn=_fake_set_dpi) is True
    assert dpi_calls == [-4]  # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2

    px, py = map_normalized_point_to_physical(
        norm_xy[0],
        norm_xy[1],
        origin_left=origin[0],
        origin_top=origin[1],
        region_width=size[0],
        region_height=size[1],
        dpi_scale=dpi_scale,
        logical_coords=logical_coords,
    )
    assert (px, py) == expected_xy


def test_strict_json_coordinate_extraction_rejects_malformed_or_oob() -> None:
    """JSON parser extracts valid [0..1000] targets and rejects malformed/hallucinated ones."""
    from sushi.body.vision_grounding import VisionGroundingError, parse_vision_target_json

    # Valid fenced box_2d response ([ymin, xmin, ymax, xmax] on [0..1000])
    valid_raw = (
        '```json\n{"found": true, "label": "Save", '
        '"box_2d": [200, 400, 300, 600], "confidence": 0.92}\n```'
    )
    parsed = parse_vision_target_json(valid_raw)
    assert parsed.label == "Save"
    assert parsed.norm_x == pytest.approx(500.0)
    assert parsed.norm_y == pytest.approx(250.0)
    assert parsed.confidence == pytest.approx(0.92)

    # Valid direct x/y response
    direct = parse_vision_target_json(
        '{"found": true, "label": "Play", "x": 120, "y": 840, '
        '"width": 80, "height": 40, "confidence": 0.88}'
    )
    assert (direct.norm_x, direct.norm_y) == (120.0, 840.0)

    bad_payloads = [
        "Click around the middle please",  # not JSON
        '{"found": false, "label": "Missing"}',  # explicitly not found
        '{"found": true, "x": 1500, "y": 500, "confidence": 0.9}',  # OOB > 1000
        '{"found": true, "x": -10, "y": 500, "confidence": 0.9}',  # OOB < 0
        '{"found": true, "box_2d": [100, 200, 50, 300], "confidence": 0.9}',  # inverted box
        '{"found": true, "x": 500, "y": 500, "confidence": 0.1}',  # low confidence hallucination
        '{"found": true, "x": "NaN", "y": 500, "confidence": 0.9}',  # non-numeric
    ]
    for bad in bad_payloads:
        with pytest.raises(VisionGroundingError) as exc_info:
            parse_vision_target_json(bad)
        assert exc_info.value.error_code == "VISION_GROUNDING_FAILED"


@pytest.mark.parametrize(
    "blocked_title",
    [
        "1Password — Vault",
        "Bitwarden Password Manager",
        "KeePassXC - passwords.kdbx",
        "Windows Security",
        "Credential Manager",
        "Registry Editor",
        ".env - Visual Studio Code",
        "New Incognito Tab - Google Chrome",
    ],
)
async def test_privacy_guard_blocks_sensitive_windows_before_capture_and_rejects_banned_models(
    blocked_title: str,
) -> None:
    """Sensitive windows fail closed BEFORE capture; banned/Ergo models cannot run vision."""
    from sushi.body.vision_grounding import VisionGroundingEngine, VisionPrivacyBlockedError
    from sushi.core.router import LLMRouter

    capture_called = False

    def _fail_if_captured(**_kwargs: Any) -> Any:
        nonlocal capture_called
        capture_called = True
        raise AssertionError("Capture must not execute on blocked sensitive window")

    async def _never_called(_request: httpx.Request) -> httpx.Response:
        raise AssertionError("HTTP router must not be called on privacy-blocked window")

    router = LLMRouter(
        _make_config(),
        client=httpx.AsyncClient(transport=httpx.MockTransport(_never_called)),
    )
    engine = VisionGroundingEngine(
        config=_make_config(),
        router=router,
        capture_fn=_fail_if_captured,
        foreground_title_fn=lambda: (blocked_title, 999),
        dpi_awareness_fn=lambda: True,
    )

    with pytest.raises(VisionPrivacyBlockedError) as exc_info:
        await engine.ground_and_act("Click Unlock", hwnd=999, window_title=blocked_title)
    assert exc_info.value.error_code == "VISION_PRIVACY_BLOCKED"
    assert capture_called is False

    # Banned model override in ground_and_act raises BannedModelError before routing
    safe_engine = VisionGroundingEngine(
        config=_make_config(),
        router=router,
        capture_fn=lambda **_kw: None,
        foreground_title_fn=lambda: ("Calculator", 10),
        dpi_awareness_fn=lambda: True,
    )
    with pytest.raises(BannedModelError):
        await safe_engine.ground_target(
            "Click 7",
            window_title="Calculator",
            model_override="gemini-2.0-flash",
        )


async def test_click_reverify_loop_step_cap_and_pyramid_escalation() -> None:
    """Verify-after-click confirms UI delta, step cap works, and Tier 1/2 skips Tier 3."""
    from sushi.body.vision_grounding import (
        CapturedFrame,
        VisionGroundingEngine,
        VisionStepLimitError,
        pyramid_escalate_tier3,
    )
    from sushi.core.router import LLMRouter

    frame_seq = [
        CapturedFrame(
            mime_type="image/jpeg",
            data_b64=base64.b64encode(b"before-pixels").decode("ascii"),
            width=1000,
            height=500,
            left=100,
            top=200,
            capture_width=1000,
            capture_height=500,
            dpi_scale=1.25,
            monitor_id=1,
            window_title="Spotify",
            hwnd=42,
        ),
        CapturedFrame(
            mime_type="image/jpeg",
            data_b64=base64.b64encode(b"after-pixels-changed").decode("ascii"),
            width=1000,
            height=500,
            left=100,
            top=200,
            capture_width=1000,
            capture_height=500,
            dpi_scale=1.25,
            monitor_id=1,
            window_title="Spotify",
            hwnd=42,
        ),
    ]
    capture_idx = [0]

    def _capture(**_kw: Any) -> CapturedFrame:
        idx = min(capture_idx[0], len(frame_seq) - 1)
        capture_idx[0] += 1
        return frame_seq[idx]

    clicked_points: list[tuple[int, int]] = []

    def _click(x: int, y: int) -> None:
        clicked_points.append((x, y))

    vision_calls: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        vision_calls.append(str(request.url))
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {
                                    "text": json.dumps(
                                        {
                                            "found": True,
                                            "label": "Play Button",
                                            "box_2d": [400, 450, 600, 550],
                                            "confidence": 0.95,
                                        }
                                    )
                                }
                            ]
                        }
                    }
                ]
            },
        )

    cfg = _make_config(vision_max_steps=1)
    router = LLMRouter(cfg, client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    engine = VisionGroundingEngine(
        config=cfg,
        router=router,
        capture_fn=_capture,
        click_fn=_click,
        foreground_title_fn=lambda: ("Spotify", 42),
        dpi_awareness_fn=lambda: True,
    )

    # 1. Tier 1/2 succeeds with non-empty DOM/UIA match -> Tier 3 Vision MUST NOT run
    healthy_res = await pyramid_escalate_tier3(
        tier_lookup_fn=lambda: {"ok": True, "elements": [{"name": "Play"}], "output": "clicked"},
        instruction="Click Play Button",
        vision_engine=engine,
        window_title="Spotify",
    )
    assert healthy_res["tier_used"] == "tier_1_2"
    assert vision_calls == []
    assert clicked_points == []

    # 2. Tier 1/2 returns empty tree -> escalates to Tier 3 Vision, clicks & reverifies delta
    escalated_res = await pyramid_escalate_tier3(
        tier_lookup_fn=lambda: {"ok": True, "elements": []},
        instruction="Click Play Button",
        vision_engine=engine,
        window_title="Spotify",
    )
    assert escalated_res["tier_used"] == "tier_3_vision"
    grounding = escalated_res["vision_result"]
    assert grounding.ok is True
    assert grounding.verified_delta is True
    assert grounding.steps_used == 1
    assert grounding.target is not None
    assert (grounding.target.x, grounding.target.y) == (600, 450)
    assert clicked_points == [(600, 450)]
    assert len(vision_calls) == 1
    assert "gemini-3.8-flash" in vision_calls[0]

    # 3. Exceeding max_steps (1) raises VisionStepLimitError cleanly
    with pytest.raises(VisionStepLimitError) as exc_limit:
        await engine.ground_and_act("Click Pause", window_title="Spotify")
    assert exc_limit.value.error_code == "VISION_STEP_LIMIT_EXCEEDED"


async def test_real_pillow_downscale_and_gemini_25_pro_vision_fallback() -> None:
    """Real Pillow encoder downscales >1280px images under byte cap; 429 falls back to 2.5-pro."""
    from sushi.body.vision_grounding import VisionGroundingEngine, _encode_rgb_bounded
    from sushi.core.router import LLMRouter, TaskProfile

    # 1600x800 gradient RGB -> downscaled to 1280x640 JPEG <= 512 KB
    rgb = bytes(
        ((x * 7 + y * 13) % 256)
        for y in range(800)
        for x in range(1600)
        for _ in range(3)
    )
    mime, encoded, out_w, out_h = _encode_rgb_bounded(
        rgb, 1600, 800, max_edge_px=1280, max_bytes=512 * 1024
    )
    assert mime == "image/jpeg"
    assert (out_w, out_h) == (1280, 640)
    assert len(encoded) <= 512 * 1024

    seen_models: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        seen_models.append(url)
        if "gemini-2.5-pro" in url:
            return httpx.Response(429, text="rate limited")
        if "gemini-3.8-flash" in url:
            return httpx.Response(
                200,
                json={
                    "candidates": [
                        {
                            "content": {
                                "parts": [
                                    {
                                        "text": (
                                            '{"found": true, "label": "OK", '
                                            '"x": 500, "y": 500, "confidence": 0.9}'
                                        )
                                    }
                                ]
                            }
                        }
                    ]
                },
            )
        return httpx.Response(500, text="unexpected")

    cfg = _make_config()
    router = LLMRouter(cfg, client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    engine = VisionGroundingEngine(
        config=cfg,
        router=router,
        foreground_title_fn=lambda: ("Notepad", 1),
        dpi_awareness_fn=lambda: True,
    )
    from sushi.body.vision_grounding import CapturedFrame

    frame = CapturedFrame(
        mime_type="image/jpeg",
        data_b64=base64.b64encode(encoded).decode("ascii"),
        width=out_w,
        height=out_h,
        left=0,
        top=0,
        capture_width=1600,
        capture_height=800,
        dpi_scale=1.0,
        window_title="Notepad",
    )
    target, _ = await engine.ground_target(
        "Click OK", frame=frame, window_title="Notepad", profile=TaskProfile.REASONING
    )
    assert (target.x, target.y) == (800, 400)
    assert any("gemini-2.5-pro" in u for u in seen_models)
    assert any("gemini-3.8-flash" in u for u in seen_models)
