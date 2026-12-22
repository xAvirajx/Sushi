"""Red-first TDD tests for Phase 2: Native Shell, Hold-to-Talk, Autostart, Settings & Updater."""

from __future__ import annotations

import hashlib
import subprocess
import sys
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import httpx
import pytest
from fastapi.testclient import TestClient

from sushi.config.keyring_store import CredentialKeyringStore
from sushi.core.config import SushiConfig
from sushi.core.memory import MemoryStore
from sushi.core.router import LLMRouter

REPO_ROOT = Path(__file__).resolve().parent.parent


class _InMemoryKeyringBackend:
    def __init__(self) -> None:
        self.secrets: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, account: str) -> str | None:
        return self.secrets.get((service, account))

    def set_password(self, service: str, account: str, secret: str) -> None:
        self.secrets[(service, account)] = secret

    def delete_password(self, service: str, account: str) -> None:
        self.secrets.pop((service, account), None)


def _make_memory(tmp_path: Path) -> MemoryStore:
    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    data_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("You are Sushi.", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("Name: Tester", encoding="utf-8")
    return MemoryStore(data_dir=data_dir, config_dir=cfg_dir)


def test_hold_to_talk_state_machine_default_ctrl_space_and_configurable() -> None:
    """HoldToTalkMonitor defaults to ctrl+space, ignores injected events, and rebinds live."""
    from sushi.presence.hold_to_talk import VK_LCONTROL, VK_MENU, VK_SPACE, HoldToTalkMonitor

    events: list[str] = []
    mon = HoldToTalkMonitor(
        headless=True,
        on_press=lambda: events.append("press"),
        on_release=lambda: events.append("release"),
    )
    assert mon.shortcut == "ctrl+space"

    # Injected Ctrl+Space must be ignored
    assert mon.process_key_event(VK_LCONTROL, is_key_down=True, is_injected=True) is None
    assert mon.process_key_event(VK_SPACE, is_key_down=True, is_injected=True) is None
    assert events == []

    # Physical Ctrl down -> Space down triggers start once; Space up triggers release
    assert mon.process_key_event(VK_LCONTROL, is_key_down=True, is_injected=False) is None
    assert mon.process_key_event(VK_SPACE, is_key_down=True, is_injected=False) == "start"
    assert mon.process_key_event(VK_SPACE, is_key_down=True, is_injected=False) is None
    assert mon.process_key_event(VK_SPACE, is_key_down=False, is_injected=False) == "release"
    assert mon.process_key_event(VK_LCONTROL, is_key_down=False, is_injected=False) is None

    # Releasing modifier before Space also triggers release
    assert mon.process_key_event(VK_LCONTROL, is_key_down=True, is_injected=False) is None
    assert mon.process_key_event(VK_SPACE, is_key_down=True, is_injected=False) == "start"
    assert mon.process_key_event(VK_LCONTROL, is_key_down=False, is_injected=False) == "release"
    assert mon.process_key_event(VK_SPACE, is_key_down=False, is_injected=False) is None

    # Rebind live to alt+space
    mon.update_shortcut("alt+space")
    assert mon.shortcut == "alt+space"
    assert mon.process_key_event(VK_MENU, is_key_down=True, is_injected=False) is None
    assert mon.process_key_event(VK_SPACE, is_key_down=True, is_injected=False) == "start"
    assert mon.process_key_event(VK_SPACE, is_key_down=False, is_injected=False) == "release"
    assert events == ["press", "release", "press", "release", "press", "release"]


def test_memory_app_settings_persists_shortcut_and_explicit_start_at_login(
    tmp_path: Path,
) -> None:
    """MemoryStore defaults start_at_login=False and ctrl+space in app_settings."""
    mem = _make_memory(tmp_path)
    try:
        assert mem.get_hold_to_talk_shortcut() == "ctrl+space"
        assert mem.get_start_at_login() is False

        mem.set_hold_to_talk_shortcut("ctrl+shift+space")
        mem.set_start_at_login(True)
    finally:
        mem.close()

    mem2 = _make_memory(tmp_path)
    try:
        assert mem2.get_hold_to_talk_shortcut() == "ctrl+shift+space"
        assert mem2.get_setup_state()["hold_to_talk_shortcut"] == "ctrl+shift+space"
        assert mem2.get_start_at_login() is True
    finally:
        mem2.close()


def test_autostart_explicit_toggle_uses_shell_false_and_never_silent(tmp_path: Path) -> None:
    """apply_start_at_login invokes install_session1_task.ps1 with shell=False only when called."""
    from sushi.presence.autostart import apply_start_at_login

    calls: list[tuple[list[str], bool]] = []

    def fake_runner(
        cmd: list[str], *, shell: bool = False, **_kwargs: Any
    ) -> subprocess.CompletedProcess[str]:
        calls.append((list(cmd), shell))
        return subprocess.CompletedProcess(cmd, 0, stdout="ok", stderr="")

    res_on = apply_start_at_login(
        True,
        repo_root=REPO_ROOT,
        dry_run=True,
        runner=fake_runner,
    )
    assert res_on.enabled is True
    assert res_on.ok is True
    assert len(calls) == 1
    cmd_on, shell_on = calls[0]
    assert shell_on is False
    assert cmd_on[0].lower().startswith("powershell")
    assert any("install_session1_task.ps1" in part for part in cmd_on)
    assert "-Uninstall" not in cmd_on
    assert "-DryRun" in cmd_on

    res_off = apply_start_at_login(
        False,
        repo_root=REPO_ROOT,
        dry_run=True,
        runner=fake_runner,
    )
    assert res_off.enabled is False
    assert res_off.ok is True
    assert len(calls) == 2
    cmd_off, shell_off = calls[1]
    assert shell_off is False
    assert "-Uninstall" in cmd_off


def test_tray_pill_red_modal_settings_and_server_startup_wiring(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Tray, Pill, RedModal, Settings dialog, and FastAPI startup/shutdown/HTT wire cleanly."""
    from sushi.presence.settings_dialog import NativeSettingsDialog
    from sushi.presence.tray import DEFAULT_TRAY_MENU
    from sushi.server.app import create_app

    actions = [item.action for item in DEFAULT_TRAY_MENU]
    assert "open_settings" in actions
    assert "open_setup" in actions
    assert "open_pwa" in actions
    assert "quit" in actions

    saved_calls: list[tuple[str, bool]] = []
    dlg = NativeSettingsDialog(
        headless=True,
        on_save=lambda shortcut, start_login: saved_calls.append((shortcut, start_login)),
    )
    dlg.open(current_shortcut="ctrl+space", start_at_login=False)
    dlg.submit(shortcut="alt+space", start_at_login=True)
    assert saved_calls == [("alt+space", True)]

    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    data_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("You are Sushi.", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("Name: Tester", encoding="utf-8")

    autostart_invocations: list[bool] = []
    monkeypatch.setattr(
        "sushi.server.app.apply_start_at_login",
        lambda enabled, **_kw: autostart_invocations.append(enabled)
        or MagicMock(ok=True, enabled=enabled, detail="mocked"),
    )

    kr = CredentialKeyringStore(backend=_InMemoryKeyringBackend())
    cfg = SushiConfig(
        app_secret="",
        local_auto_auth=True,
        data_dir=data_dir,
        config_dir=cfg_dir,
        tray_enabled=False,
    )
    memory = MemoryStore(data_dir=data_dir, config_dir=cfg_dir)
    mock_router = MagicMock(spec=LLMRouter)
    mock_router._config = cfg

    app = create_app(cfg, memory=memory, router=mock_router, keyring_store=kr)
    client = TestClient(app, base_url="http://127.0.0.1:8090", client=("127.0.0.1", 51234))
    try:
        with client:
            # Never silently invoked Start-at-login on server boot
            assert autostart_invocations == []

            assert client.get("/api/auth/me").status_code == 200
            startup = client.get("/api/settings/startup")
            assert startup.status_code == 200
            assert startup.json()["start_at_login"] is False
            assert startup.json()["hold_to_talk_shortcut"] == "ctrl+space"

            upd = client.post(
                "/api/settings/startup",
                json={"hold_to_talk_shortcut": "alt+space", "start_at_login": True},
            )
            assert upd.status_code == 200
            assert upd.json()["hold_to_talk_shortcut"] == "alt+space"
            assert upd.json()["start_at_login"] is True
            assert autostart_invocations == [True]
            assert app.state.hold_to_talk_monitor.shortcut == "alt+space"

            # Verify 127.0.0.1:8090 root and /api/health remain active and CSP-clean
            health = client.get("/api/health")
            assert health.status_code == 200
            assert health.json()["status"] == "ok"
            html = client.get("/").text
            assert "start-at-login-toggle" in html
            assert "settings-shortcut-select" in html
            assert "check-updates-btn" in html

            # Remote /api/lifecycle/shutdown is rejected (403); launcher token accepted on loopback
            remote = TestClient(
                app,
                base_url="http://127.0.0.1:8090",
                client=("198.51.100.10", 50000),
            )
            assert remote.post("/api/lifecycle/shutdown").status_code == 403

            monkeypatch.setenv("SUSHI_LAUNCHER_SHUTDOWN_TOKEN", "launch-tok-99")
            fake_srv = MagicMock()
            fake_srv.should_exit = False
            app.state.uvicorn_server = fake_srv
            shut = client.post(
                "/api/lifecycle/shutdown",
                headers={"X-Sushi-Launcher-Token": "launch-tok-99"},
            )
            assert shut.status_code == 200
            assert shut.json()["shutting_down"] is True
            assert fake_srv.should_exit is True
    finally:
        memory.close()


def test_quit_time_only_updater_verifies_sha256_and_refuses_mid_task(tmp_path: Path) -> None:
    """UpdateChecker verifies SHA-256, stages without restarting, and refuses mid-task apply."""
    from sushi.core.updater import QuitTimeUpdater, UpdateDeferredError

    mem = _make_memory(tmp_path)
    payload = b"MZ-sushi-installer-v1.2.0"
    good_sha = hashlib.sha256(payload).hexdigest()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/manifest.json":
            return httpx.Response(
                200,
                json={
                    "version": "1.2.0",
                    "url": "https://updates.example.test/SushiSetup-1.2.0.exe",
                    "sha256": good_sha,
                    "notes": "Phase 2 release",
                },
            )
        if request.url.path == "/SushiSetup-1.2.0.exe":
            return httpx.Response(200, content=payload)
        return httpx.Response(404)

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    updater = QuitTimeUpdater(
        current_version="1.0.0",
        data_dir=tmp_path / "data",
        memory=mem,
        manifest_url="https://updates.example.test/manifest.json",
        http_client=http_client,
    )
    try:
        res = updater.check_and_stage()
        assert res.update_available is True
        assert res.staged is True
        assert res.version == "1.2.0"
        assert Path(res.installer_path).is_file()
        assert mem.get_pending_update() is not None

        # Must refuse while active tasks exist (never restarts mid-task)
        with pytest.raises(UpdateDeferredError):
            updater.apply_staged_on_quit(active_tasks=1, runner=lambda *_a, **_k: None)

        # Applies cleanly at quit when active_tasks == 0 using shell=False
        launched: list[tuple[list[str], bool]] = []

        def fake_spawn(cmd: list[str], *, shell: bool = False, **_kw: Any) -> MagicMock:
            launched.append((list(cmd), shell))
            return MagicMock(pid=4321)

        applied = updater.apply_staged_on_quit(active_tasks=0, runner=fake_spawn)
        assert applied is True
        assert len(launched) == 1
        assert launched[0][1] is False
        assert launched[0][0][0] == res.installer_path
    finally:
        http_client.close()
        mem.close()


def test_windows_packaging_files_and_cli_serve_alias() -> None:
    """Windows .exe packaging files exist, autostart is opt-in, and `sushi serve` works."""
    from sushi import _build_parser

    parsed = _build_parser().parse_args(["serve", "--no-browser"])
    assert parsed.command == "serve"
    assert parsed.no_browser is True

    iss = (REPO_ROOT / "packaging" / "windows" / "SushiSetup.iss").read_text(encoding="utf-8")
    assert "SushiSetup" in iss
    assert "sushi_launcher.exe" in iss
    assert "unchecked" in iss

    assert (REPO_ROOT / "packaging" / "windows" / "build-exe.ps1").is_file()
    assert (REPO_ROOT / "packaging" / "windows" / "build_installer.py").is_file()
    assert (REPO_ROOT / "rust" / "sushi_launcher" / "src" / "bin" / "sushi_setup.rs").is_file()

    # Build dry-run stage manifest check
    res = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "packaging" / "windows" / "build_installer.py"),
            "--dry-run",
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stderr
    assert "sushi_launcher.exe" in res.stdout
    assert "SushiSetup.exe" in res.stdout
