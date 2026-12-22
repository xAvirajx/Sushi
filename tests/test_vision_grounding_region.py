"""Red-first TDD tests for Screen-Region Actions in VisionGroundingEngine."""

from __future__ import annotations

import io
import json
import sys
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from sushi.body.safety import ApprovalDeniedError, SafetyError, SafetyGate
from sushi.core.config import SushiConfig
from sushi.core.memory import MemoryStore
from sushi.core.outbound_log import OutboundPayloadLog
from sushi.core.router import ChatMessage, RouterResponse, TaskProfile


def _make_config(tmp_path: Path | None = None, **overrides: object) -> SushiConfig:
    defaults: dict[str, object] = {
        "gemini_api_key": "test-gemini-key",
        "openrouter_api_key": "test-openrouter-key",
    }
    if tmp_path is not None:
        data_dir = tmp_path / "data"
        cfg_dir = tmp_path / "config"
        data_dir.mkdir(parents=True, exist_ok=True)
        cfg_dir.mkdir(parents=True, exist_ok=True)
        defaults["data_dir"] = data_dir
        defaults["config_dir"] = cfg_dir
    defaults.update(overrides)
    return SushiConfig(**defaults)  # type: ignore[arg-type]


def _make_png_bytes(
    width: int = 320,
    height: int = 180,
    color: tuple[int, int, int] = (24, 32, 48),
) -> bytes:
    Image.preinit()
    if "PNG" not in Image.SAVE:
        import importlib

        from PIL import PngImagePlugin

        importlib.reload(PngImagePlugin)
    buf = io.BytesIO()
    with Image.new("RGB", (width, height), color) as img:
        img.save(buf, format="PNG")
    return buf.getvalue()


class _FakeRegionRouter:
    def __init__(self, reply_text: str = "Explained region.") -> None:
        self.reply_text = reply_text
        self.calls: list[dict[str, Any]] = []

    async def complete(
        self,
        messages: list[ChatMessage],
        *,
        profile: TaskProfile = TaskProfile.FAST,
        model_override: str | None = None,
        exclude_providers: tuple[str, ...] = (),
        requires_vision: bool = False,
    ) -> RouterResponse:
        self.calls.append(
            {
                "messages": list(messages),
                "profile": profile,
                "model_override": model_override,
                "exclude_providers": exclude_providers,
                "requires_vision": requires_vision,
            }
        )
        return RouterResponse(
            text=self.reply_text,
            provider="gemini",
            model=model_override or "gemini-3.8-flash",
            latency_ms=12.0,
        )


def test_vision_grounding_lazy_imports_preserved_with_region_helpers() -> None:
    saved = {
        k: sys.modules.pop(k)
        for k in ("mss", "PIL", "PIL.Image")
        if k in sys.modules
    }
    try:
        import sushi.body.vision_grounding as vg  # noqa: F401

        assert "mss" not in sys.modules
        assert "PIL" not in sys.modules
        assert "PIL.Image" not in sys.modules
    finally:
        sys.modules.update(saved)


async def test_analyze_region_supports_read_only_modes_and_logs_outbound() -> None:
    from sushi.body.vision_grounding import VisionGroundingEngine, VisionGroundingError

    router = _FakeRegionRouter(reply_text="Summary of selected panel.")
    outbound = OutboundPayloadLog()
    engine = VisionGroundingEngine(
        config=_make_config(),
        router=router,  # type: ignore[arg-type]
        foreground_title_fn=lambda: ("VS Code", 101),
        dpi_awareness_fn=lambda: True,
        outbound_log=outbound,
    )
    png = _make_png_bytes(200, 120)

    res_explain = await engine.analyze_region(
        png,
        action="explain",
        window_title="Terminal",
        dpi_scale=1.5,
    )
    assert res_explain.ok is True
    assert res_explain.action == "explain"
    assert res_explain.text == "Summary of selected panel."
    assert res_explain.provider == "gemini"
    assert res_explain.width == 200
    assert res_explain.height == 120
    assert res_explain.dpi_scale == 1.5
    assert res_explain.outbound_entry is not None
    assert res_explain.outbound_entry["role"] == "vision_region_explain"
    assert res_explain.outbound_entry["thumbnail_data_url"].startswith("data:image/")

    res_translate = await engine.analyze_region(
        png,
        action="translate",
        target_language="Japanese",
        window_title="Browser",
    )
    assert res_translate.ok is True
    assert "Japanese" in router.calls[-1]["messages"][1].content

    res_ask = await engine.analyze_region(
        png,
        action="ask",
        prompt="What does error E42 mean?",
        window_title="Terminal",
    )
    assert res_ask.ok is True
    assert "E42" in router.calls[-1]["messages"][1].content

    with pytest.raises(VisionGroundingError, match="Prompt is required"):
        await engine.analyze_region(png, action="ask", prompt="   ", window_title="Terminal")

    with pytest.raises(ValueError, match="Unsupported region action"):
        await engine.analyze_region(png, action="delete_all", window_title="Terminal")  # type: ignore[arg-type]

    assert len(outbound.list_entries()) == 3


async def test_analyze_region_downscales_oversized_png_and_respects_bounds() -> None:
    from sushi.body.vision_grounding import VisionGroundingEngine

    router = _FakeRegionRouter(reply_text="Bounded OK")
    engine = VisionGroundingEngine(
        config=_make_config(),
        router=router,  # type: ignore[arg-type]
        foreground_title_fn=lambda: ("Notepad", 1),
        dpi_awareness_fn=lambda: True,
        max_edge_px=256,
        max_image_bytes=32 * 1024,
    )
    big_png = _make_png_bytes(800, 400)
    res = await engine.analyze_region(big_png, action="summarize", window_title="Notepad")
    assert res.ok is True
    assert max(res.width, res.height) <= 256
    sent_img = router.calls[-1]["messages"][1].images[0]
    assert len(sent_img.data_b64) * 3 // 4 <= 32 * 1024


async def test_analyze_region_blocks_sensitive_window_app_trust_and_prompt_secrets() -> None:
    from sushi.body.vision_grounding import VisionGroundingEngine, VisionPrivacyBlockedError

    class _StrictAppTrust:
        def __init__(self) -> None:
            self.checked: list[tuple[str, str]] = []

        def is_capture_allowed(self, process_name: str = "", window_title: str = "") -> bool:
            self.checked.append((process_name, window_title))
            return "bank" not in window_title.lower() and "vault" not in process_name.lower()

    router = _FakeRegionRouter()
    outbound = OutboundPayloadLog()
    trust = _StrictAppTrust()
    engine = VisionGroundingEngine(
        config=_make_config(),
        router=router,  # type: ignore[arg-type]
        foreground_title_fn=lambda: ("Safe Editor", 1),
        dpi_awareness_fn=lambda: True,
        outbound_log=outbound,
        app_trust=trust,
    )
    png = _make_png_bytes()

    with pytest.raises(VisionPrivacyBlockedError):
        await engine.analyze_region(png, action="explain", window_title="1Password Vault")

    with pytest.raises(VisionPrivacyBlockedError):
        await engine.analyze_region(
            png,
            action="explain",
            window_title="My Bank Portal",
            process_name="chrome.exe",
        )

    with pytest.raises(VisionPrivacyBlockedError):
        await engine.analyze_region(
            png,
            action="ask",
            prompt="Check [private] API token",
            window_title="Safe Editor",
        )

    assert router.calls == []
    assert outbound.list_entries() == []


async def test_act_on_region_maps_dpi_bbox_and_enforces_safety_gate(tmp_path: Path) -> None:
    from sushi.body.vision_grounding import VisionGroundingEngine

    grounding_json = json.dumps(
        {
            "found": True,
            "label": "Submit",
            "box_2d": [400, 400, 600, 600],
            "confidence": 0.94,
        }
    )
    router = _FakeRegionRouter(reply_text=grounding_json)
    outbound = OutboundPayloadLog()
    clicks: list[tuple[int, int]] = []
    cfg = _make_config(tmp_path)
    mem = MemoryStore(data_dir=cfg.data_dir, config_dir=cfg.config_dir)

    try:
        gate: SafetyGate

        def _approve_red(payload: dict[str, Any]) -> None:
            gate.resolve_approval(
                payload["request_id"],
                decision="approve",
            )

        gate = SafetyGate(mem, on_approval_request=_approve_red)

        engine = VisionGroundingEngine(
            config=cfg,
            router=router,  # type: ignore[arg-type]
            foreground_title_fn=lambda: ("Chrome", 55),
            dpi_awareness_fn=lambda: True,
            safety_gate=gate,
            click_fn=lambda x, y: clicks.append((x, y)),
            outbound_log=outbound,
            amber_countdown_s=0.0,
        )
        png = _make_png_bytes(300, 300)

        # Logical bbox (100, 200, 300, 400) at 1.5x DPI -> physical (150, 300), size (300, 300)
        # Normalized center (500, 500) -> physical (300, 450)
        res = await engine.act_on_region(
            png,
            prompt="Click Submit",
            bbox=(100, 200, 300, 400),
            dpi_scale=1.5,
            logical_coords=True,
            window_title="Chrome",
            hwnd=55,
        )
        assert res.ok is True
        assert res.action == "click_act"
        assert res.target is not None
        assert (res.target.x, res.target.y) == (300, 450)
        assert clicks == [(300, 450)]
        assert engine.steps_used == 1
        assert res.outbound_entry is not None

        # Denied by SafetyGate -> fail closed, no click
        deny_gate: SafetyGate

        def _deny_red(payload: dict[str, Any]) -> None:
            deny_gate.resolve_approval(
                payload["request_id"],
                decision="deny",
            )

        deny_gate = SafetyGate(mem, on_approval_request=_deny_red)
        deny_engine = VisionGroundingEngine(
            config=cfg,
            router=router,  # type: ignore[arg-type]
            foreground_title_fn=lambda: ("Chrome", 55),
            dpi_awareness_fn=lambda: True,
            safety_gate=deny_gate,
            click_fn=lambda x, y: clicks.append((x, y)),
            amber_countdown_s=0.0,
        )
        with pytest.raises((ApprovalDeniedError, SafetyError)):
            await deny_engine.act_on_region(
                png,
                prompt="Click Submit",
                bbox=(100, 200, 300, 400),
                window_title="Chrome",
            )
        assert clicks == [(300, 450)]

        # Missing SafetyGate when click_fn is None -> fail closed
        unprotected_engine = VisionGroundingEngine(
            config=cfg,
            router=router,  # type: ignore[arg-type]
            foreground_title_fn=lambda: ("Chrome", 55),
            dpi_awareness_fn=lambda: True,
        )
        with pytest.raises(SafetyError, match="SAFETY_GATE_REQUIRED"):
            await unprotected_engine.act_on_region(
                png,
                prompt="Click Submit",
                bbox=(0, 0, 300, 300),
                window_title="Chrome",
            )
    finally:
        mem.close()


async def test_analyze_region_integrates_real_app_trust_manager(tmp_path: Path) -> None:
    from sushi.body.vision_grounding import VisionGroundingEngine, VisionPrivacyBlockedError
    from sushi.safety.app_trust import AppTrustLevel, AppTrustManager

    cfg = _make_config(tmp_path)
    mem = MemoryStore(data_dir=cfg.data_dir, config_dir=cfg.config_dir)
    try:
        trust = AppTrustManager(mem)
        trust.set_rule(
            process_name="trading.exe",
            title_pattern="Brokerage",
            trust_level=AppTrustLevel.NEVER_CAPTURE,
        )
        router = _FakeRegionRouter(reply_text="Allowed window.")
        engine = VisionGroundingEngine(
            config=cfg,
            router=router,  # type: ignore[arg-type]
            foreground_title_fn=lambda: ("Notepad", 1),
            dpi_awareness_fn=lambda: True,
            app_trust=trust,
        )
        png = _make_png_bytes()

        # Immutable password-manager floor blocks fail-closed
        with pytest.raises(VisionPrivacyBlockedError):
            await engine.analyze_region(
                png,
                action="explain",
                process_name="1Password.exe",
                window_title="Main Window",
            )

        # Custom NEVER_CAPTURE rule blocks fail-closed
        with pytest.raises(VisionPrivacyBlockedError):
            await engine.analyze_region(
                png,
                action="explain",
                process_name="trading.exe",
                window_title="Brokerage Account",
            )

        # Normal app allowed
        res = await engine.analyze_region(
            png,
            action="explain",
            process_name="notepad.exe",
            window_title="notes.txt - Notepad",
        )
        assert res.ok is True
        assert res.text == "Allowed window."
    finally:
        mem.close()


async def test_act_on_region_enforces_process_name_never_act_and_always_ask(
    tmp_path: Path,
) -> None:
    """act_on_region enforces process-keyed never_act & always_ask via app_trust and SafetyGate."""
    from sushi.body.vision_grounding import VisionGroundingEngine
    from sushi.safety.app_trust import (
        AppTrustActionBlockedError,
        AppTrustLevel,
        AppTrustManager,
    )
    from sushi.safety.gate import ApprovalDeniedError, AppTrustBlockedError, SafetyGate

    cfg = _make_config(tmp_path)
    mem = MemoryStore(data_dir=cfg.data_dir, config_dir=cfg.config_dir)
    try:
        trust = AppTrustManager(mem)
        trust.set_rule(
            process_name="wireapp.exe",
            trust_level=AppTrustLevel.NEVER_ACT,
        )
        trust.set_rule(
            process_name="outlook.exe",
            trust_level=AppTrustLevel.ALWAYS_ASK,
        )

        gate: SafetyGate
        approvals: list[dict[str, Any]] = []

        def _deny(payload: dict[str, Any]) -> None:
            approvals.append(payload)
            gate.resolve_approval(payload["request_id"], decision="deny")

        gate = SafetyGate(mem, on_approval_request=_deny)
        clicks: list[tuple[int, int]] = []
        router = _FakeRegionRouter(
            reply_text='{"found": true, "label": "Next", "box_2d": [400, 400, 600, 600], '
            '"confidence": 0.95}'
        )
        engine = VisionGroundingEngine(
            config=cfg,
            router=router,  # type: ignore[arg-type]
            foreground_title_fn=lambda: ("Neutral Window", 10),
            dpi_awareness_fn=lambda: True,
            safety_gate=gate,
            click_fn=lambda x, y: clicks.append((x, y)),
            app_trust=trust,
            amber_countdown_s=0.0,
        )
        png = _make_png_bytes(300, 300)

        # 1. process_name-only NEVER_ACT (capture is allowed, action is blocked before click/LLM)
        with pytest.raises((AppTrustActionBlockedError, AppTrustBlockedError)):
            await engine.act_on_region(
                png,
                prompt="Click Next",
                process_name="wireapp.exe",
                window_title="Safe Title",
                bbox=(0, 0, 300, 300),
            )
        assert clicks == []
        assert len(router.calls) == 0

        # 2. process_name-only ALWAYS_ASK requires Red-tier approval (not Yellow!)
        # Even when SafetyGate does NOT have engine.app_trust attached directly,
        # act_on_region passes process_name & requires_red_approval -> Red approval card!
        gate.set_app_trust(trust)
        with pytest.raises(ApprovalDeniedError):
            await engine.act_on_region(
                png,
                prompt="Click Next",
                process_name="outlook.exe",
                window_title="Calendar",
                bbox=(0, 0, 300, 300),
            )
        assert len(approvals) == 1
        assert approvals[0]["tier"] == "red"
        assert clicks == []
    finally:
        mem.close()

