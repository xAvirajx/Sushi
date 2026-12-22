"""Regression tests for Brutal Live Audit fixes (AUD-01..AUD-12, excluding AUD-03)."""

from __future__ import annotations

import logging
import re
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

from sushi.body.path_jail import targets_protected_prefix_or_file
from sushi.core.config import (
    DEFAULT_MAX_RAM_MB,
    DEFAULT_PROTECTED_PREFIXES,
    DEFAULT_TARGET_RAM_MB,
    SushiConfig,
    load_config,
)
from sushi.core.memory import MemoryStore
from sushi.safety.gate import (
    ExecutionRequest,
    GuiControlContext,
    GuiRiskCategory,
    SafetyError,
    SafetyGate,
    SafetyTier,
    check_dangerous_command,
    is_dangerous_command,
)
from sushi.server.app import create_app
from sushi.voice.audio_bus import AudioBus

REPO_ROOT = Path(__file__).resolve().parent.parent
STATIC_DIR = REPO_ROOT / "src" / "sushi" / "server" / "static"


def _make_gate(tmp_path: Path) -> tuple[MemoryStore, SafetyGate]:
    mem = MemoryStore(data_dir=tmp_path / "data", config_dir=tmp_path / "config")
    return mem, SafetyGate(mem)


def test_aud01_unnamed_coordinate_clicks_fail_closed(tmp_path: Path) -> None:
    mem, gate = _make_gate(tmp_path)
    try:
        # Completely unnamed coordinate click -> UNKNOWN_TARGET (Red)
        res = gate.classify_gui_action(
            GuiControlContext(action_name="click", coordinates=(500, 500))
        )
        assert res.is_irreversible is True
        assert res.category == GuiRiskCategory.UNKNOWN_TARGET

        # Known app, missing label/automation_id -> UNKNOWN_TARGET
        res_no_label = gate.classify_gui_action(
            GuiControlContext(
                action_name="click",
                window_title="Untitled - Notepad",
                process_name="notepad.exe",
                coordinates=(500, 500),
            )
        )
        assert res_no_label.is_irreversible is True
        assert res_no_label.category == GuiRiskCategory.UNKNOWN_TARGET

        # Named control, missing active app -> UNKNOWN_TARGET
        res_no_app = gate.classify_gui_action(
            GuiControlContext(
                action_name="click",
                control_name="Text Editor",
                automation_id="RichEditD2DPT",
                coordinates=(500, 500),
            )
        )
        assert res_no_app.is_irreversible is True
        assert res_no_app.category == GuiRiskCategory.UNKNOWN_TARGET

        # Named safe control in known app -> reversible (safe)
        safe_res = gate.classify_gui_action(
            GuiControlContext(
                action_name="click",
                control_name="Text Editor",
                control_type="Document",
                automation_id="RichEditD2DPT",
                window_title="Untitled - Notepad",
                process_name="notepad.exe",
                coordinates=(220, 180),
            )
        )
        assert safe_res.is_irreversible is False
        assert safe_res.category is None

        # Explicit scoped session/app opt-out permits unnamed coordinate click ONLY there
        gate.allow_unnamed_coordinate_clicks(session_id="sess-canvas", process_name="canvas.exe")
        opted_out = gate.classify_gui_action(
            GuiControlContext(
                action_name="click",
                session_id="sess-canvas",
                process_name="canvas.exe",
                window_title="Canvas",
                coordinates=(100, 100),
            )
        )
        assert opted_out.is_irreversible is False
        other_sess = gate.classify_gui_action(
            GuiControlContext(
                action_name="click",
                session_id="sess-other",
                process_name="canvas.exe",
                window_title="Canvas",
                coordinates=(100, 100),
            )
        )
        assert other_sess.is_irreversible is True
        assert other_sess.category == GuiRiskCategory.UNKNOWN_TARGET

        # SafetyGate.classify elevates raw click_at_xy without verified named target to RED
        assert (
            gate.classify(ExecutionRequest("click_at_xy", 1, {"x": 500, "y": 500}))
            == SafetyTier.RED
        )
        assert (
            gate.classify(
                ExecutionRequest(
                    "click_at_xy",
                    1,
                    {"x": 500, "y": 500, "label": "Next", "process_name": "chrome.exe"},
                )
            )
            == SafetyTier.YELLOW
        )
    finally:
        mem.close()


def test_aud02_protected_prefixes_and_dangerous_command_hardening(tmp_path: Path) -> None:
    assert any("sushi-v1-archive" in p.lower() for p in DEFAULT_PROTECTED_PREFIXES)
    cfg = load_config(env_file=tmp_path / "missing.env", environ={})
    assert any("sushi-v1-archive" in p.lower() for p in cfg.protected_prefixes)

    assert targets_protected_prefix_or_file(r"D:\sushi-v1-archive\foo.txt") is True
    assert targets_protected_prefix_or_file("d:/SUSHI-V1-ARCHIVE/sub/bar.py") is True
    assert targets_protected_prefix_or_file(r"D:\sushi-v1-archive") is True
    assert targets_protected_prefix_or_file(r"D:\notes\..\sushi-v1-archive\foo.txt") is True
    assert targets_protected_prefix_or_file(r"D:\sushi-v1-archive-backup\foo.txt") is False

    dangerous_cmds = (
        "rm -f foo.txt",
        "rm -rf /tmp/something",
        "rm --force foo.txt",
        "del /f /q C:\\Temp\\foo.txt",
        "del /f foo.txt",
        "del /q C:\\Temp\\*",
        "rd /s /q C:\\Temp\\dir",
        "rmdir /s C:\\Temp\\dir",
        'Remove-Item "D:\\sushi-v1-archive\\foo.txt" -Recurse -Force',
        'Remove-Item "D:\\sushi-v1-archive\\foo.txt" -Force',
        "Remove-Item C:\\Temp\\* -Recurse",
    )
    for cmd in dangerous_cmds:
        assert is_dangerous_command(cmd) is True, f"Expected blocked: {cmd}"
        with pytest.raises(SafetyError) as exc_info:
            check_dangerous_command(cmd)
        assert exc_info.value.error_code == "DANGEROUS_COMMAND_BLOCKED"

    assert is_dangerous_command("echo safe") is False
    assert is_dangerous_command("Get-ChildItem D:\\notes") is False


def test_aud09_audio_bus_dedupes_silent_capture_logs(caplog: pytest.LogCaptureFixture) -> None:
    now = [100.0]
    bus = AudioBus(clock=lambda: now[0])
    silent_block = np.zeros(512, dtype=np.int16)
    loud_block = np.full(512, 4000, dtype=np.int16)

    with caplog.at_level(logging.INFO, logger="sushi.voice.audio_bus"):
        # Transition into silence (10+ blocks) logs ONCE
        for _ in range(25):
            bus.process_input_block(silent_block)
        silent_warns = [
            r for r in caplog.records if "audio_bus.silent_capture_detected" in r.message
        ]
        assert len(silent_warns) == 1

        # Persisting silence within 5 minutes is suppressed
        now[0] += 60.0
        for _ in range(10):
            bus.process_input_block(silent_block)
        silent_warns = [
            r for r in caplog.records if "audio_bus.silent_capture_detected" in r.message
        ]
        assert len(silent_warns) == 1

        # Persisting silence >= 5 minutes (300s) emits at most one rate-limited warning
        now[0] += 245.0
        bus.process_input_block(silent_block)
        silent_warns = [
            r for r in caplog.records if "audio_bus.silent_capture_detected" in r.message
        ]
        assert len(silent_warns) == 2

        # Non-silent audio resumes -> logs recovery ONCE
        bus.process_input_block(loud_block)
        bus.process_input_block(loud_block)
        resumed_logs = [
            r for r in caplog.records if "audio_bus.audio_resumed" in r.message
        ]
        assert len(resumed_logs) == 1


def test_aud12_health_endpoint_sources_config_ram_budget(tmp_path: Path) -> None:
    cfg = SushiConfig(
        data_dir=tmp_path / "data",
        config_dir=tmp_path / "config",
        target_ram_mb=900,
        max_ram_mb=1400,
    )
    mem = MemoryStore(data_dir=tmp_path / "data", config_dir=tmp_path / "config")
    app = create_app(cfg, memory=mem)
    try:
        with TestClient(app) as client:
            resp = client.get("/api/health")
            assert resp.status_code == 200
            data = resp.json()
            assert data["target_ram_mb"] == 900
            assert data["max_ram_mb"] == 1400
    finally:
        mem.close()

    assert DEFAULT_TARGET_RAM_MB == 1024
    assert DEFAULT_MAX_RAM_MB == 1536


def test_aud07_html_no_empty_style_and_passwords_inside_forms() -> None:
    for name in ("index.html", "mobile.html"):
        html = (STATIC_DIR / name).read_text(encoding="utf-8")
        assert 'style="' not in html, f"Found inline style attr in {name}"
        for match in re.finditer(r'<input\b[^>]*type="password"[^>]*>', html):
            pos = match.start()
            before = html[:pos]
            last_open = before.rfind("<form")
            last_close = before.rfind("</form>")
            assert last_open > last_close, (
                f"Password input in {name} is not wrapped inside a <form>: {match.group(0)}"
            )


def test_aud05_aud08_aud11_aud04_static_guards() -> None:
    app_js = (STATIC_DIR / "app.js").read_text(encoding="utf-8")
    styles_css = (STATIC_DIR / "styles.css").read_text(encoding="utf-8")

    # AUD-05: no unconditional top-level GET /api/settings/language before auth/showApp
    assert "initLanguageSettings();" in app_js
    start = app_js.index("function initLanguageSettings()")
    end = app_js.index("initLanguageSettings();")
    init_fn = app_js[start:end]
    assert 'fetch("/api/settings/language")' not in init_fn
    assert "hydrateLanguageSettings();" in app_js

    # AUD-04: drawer-open class toggled on appView and handled in CSS
    assert "drawer-open" in app_js
    assert ".app-shell.drawer-open" in styles_css

    # AUD-08: hidden/closed glass surfaces drop backdrop-filter
    assert ".workspace-drawer:not(.is-open)" in styles_css
    assert "backdrop-filter: none" in styles_css

    # AUD-11: dynamic theme suggestion never recommends active accent
    assert "welcome-hero-hint" in app_js
    assert "pickAlternativeAccent" in app_js
