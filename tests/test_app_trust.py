"""Red-first TDD tests for Phase 6A Trust Profiles Per App (#5)."""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any

import pytest


def _make_memory(tmp_path: Path) -> Any:
    from sushi.core.memory import MemoryStore

    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("# SOUL\nTest", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("# USER\nOwner", encoding="utf-8")
    return MemoryStore(data_dir=data_dir, config_dir=cfg_dir, root_dir=tmp_path)


def test_config_immutable_exclude_apps_helpers() -> None:
    from sushi.core.config import (
        DEFAULT_EXCLUDE_APPS,
        IMMUTABLE_EXCLUDE_APPS,
        is_immutable_exclude_app,
        normalize_app_process_name,
    )

    assert set(DEFAULT_EXCLUDE_APPS) == {
        "KeePass.exe",
        "Bitwarden.exe",
        "1Password.exe",
        "KeePassXC.exe",
    }
    expected_immutable = frozenset(
        {"keepass.exe", "bitwarden.exe", "1password.exe", "keepassxc.exe"}
    )
    assert expected_immutable == IMMUTABLE_EXCLUDE_APPS

    assert normalize_app_process_name(r"C:\Program Files\KeePass\KeePass.exe") == "keepass.exe"
    assert normalize_app_process_name("  Bitwarden.EXE ") == "bitwarden.exe"

    assert is_immutable_exclude_app("KeePass.exe") is True
    assert is_immutable_exclude_app("keepass") is True
    assert is_immutable_exclude_app(r"C:\Apps\1Password.exe") is True
    assert is_immutable_exclude_app("chrome.exe", "Bitwarden Password Manager") is True
    assert is_immutable_exclude_app("", "1Password — Vault") is True
    assert is_immutable_exclude_app("notepad.exe", "notes.txt - Notepad") is False
    assert is_immutable_exclude_app("outlook.exe", "Inbox - Outlook") is False


def test_memory_store_seeds_immutable_floor_and_persists_rules(tmp_path: Path) -> None:
    from sushi.core.memory import MemoryStore

    mem = _make_memory(tmp_path)
    try:
        rules = mem.list_app_trust_rules()
        builtin_procs = {r.process_name for r in rules if r.locked}
        assert {"keepass.exe", "bitwarden.exe", "1password.exe", "keepassxc.exe"} <= builtin_procs
        for rule in rules:
            if rule.locked:
                assert rule.trust_level == "never_capture"
                assert rule.block_capture is True
                assert rule.block_act is True

        created = mem.upsert_app_trust_rule(
            process_name=r"C:\Program Files\Microsoft Office\OUTLOOK.EXE",
            trust_level="always_ask",
            notes="Email client",
        )
        assert created.process_name == "outlook.exe"
        assert created.trust_level == "always_ask"
        assert created.always_ask is True
        assert created.block_capture is False
        assert created.block_act is False
        assert created.locked is False

        # Upsert on same process/title updates in place
        updated = mem.upsert_app_trust_rule(
            process_name="outlook.exe",
            trust_level="never_act",
            notes="Locked down",
        )
        assert updated.rule_id == created.rule_id
        assert updated.trust_level == "never_act"
        assert updated.block_act is True

        # SQL injection resilience via parameterized SQLite queries
        evil = mem.upsert_app_trust_rule(
            process_name="evil'; DROP TABLE app_trust_rules; --",
            title_pattern="'); DELETE FROM app_trust_rules; --",
            trust_level="never_capture",
        )
        assert mem.get_app_trust_rule(evil.rule_id) is not None
    finally:
        mem.close()

    # Re-open from disk and confirm persistence
    mem2 = MemoryStore(
        data_dir=tmp_path / "data",
        config_dir=tmp_path / "config",
        root_dir=tmp_path,
    )
    try:
        fetched = mem2.get_app_trust_rule(created.rule_id)
        assert fetched is not None
        assert fetched.trust_level == "never_act"
        assert mem2.delete_app_trust_rule(created.rule_id) is True
        assert mem2.get_app_trust_rule(created.rule_id) is None
        assert mem2.delete_app_trust_rule("nonexistent-id") is False
    finally:
        mem2.close()


def test_memory_store_validation_and_immutable_floor_cannot_be_weakened(tmp_path: Path) -> None:
    mem = _make_memory(tmp_path)
    try:
        with pytest.raises(ValueError):
            mem.upsert_app_trust_rule(process_name="", title_pattern="", trust_level="always_ask")
        with pytest.raises(ValueError):
            mem.upsert_app_trust_rule(process_name="notepad.exe", trust_level="super_admin")
        with pytest.raises(ValueError):
            mem.upsert_app_trust_rule(
                process_name="chrome.exe",
                title_pattern=".*(a+)+$",
                match_mode="regex",
                trust_level="always_ask",
            )
        with pytest.raises(ValueError):
            mem.upsert_app_trust_rule(
                process_name="chrome.exe",
                title_pattern="x" * 300,
                trust_level="always_ask",
            )

        # Immutable floor cannot be downgraded or deleted via store methods
        immutable_procs = (
            "KeePass.exe",
            "keepass.exe",
            "bitwarden",
            r"C:\Apps\1Password.exe",
            "KeePassXC.exe",
        )
        for proc in immutable_procs:
            for target_level in ("normal", "always_ask", "never_act"):
                with pytest.raises(ValueError):
                    mem.upsert_app_trust_rule(process_name=proc, trust_level=target_level)

        with pytest.raises(ValueError):
            mem.upsert_app_trust_rule(
                rule_id="builtin:keepass.exe",
                process_name="keepass.exe",
                trust_level="normal",
            )
        with pytest.raises(ValueError):
            mem.upsert_app_trust_rule(
                process_name="chrome.exe",
                title_pattern="1Password",
                trust_level="normal",
            )
        with pytest.raises(ValueError):
            mem.delete_app_trust_rule("builtin:keepass.exe")
        with pytest.raises(ValueError):
            mem.delete_app_trust_rule("Bitwarden.exe")
    finally:
        mem.close()


def test_app_trust_manager_evaluation_matching_and_redos_safety(tmp_path: Path) -> None:
    from sushi.safety.app_trust import (
        AppTrustActionBlockedError,
        AppTrustCaptureBlockedError,
        AppTrustImmutableError,
        AppTrustLevel,
        AppTrustManager,
        AppTrustMatchMode,
    )

    mem = _make_memory(tmp_path)
    try:
        mgr = AppTrustManager(mem, extra_exclude_apps=("MyVault.exe",))

        # Built-in password manager floor -> never_capture + never_act + locked
        kp = mgr.evaluate(process_name="KeePass.exe", window_title="Vault - KeePass")
        assert kp.trust_level == AppTrustLevel.NEVER_CAPTURE
        assert kp.capture_allowed is False
        assert kp.act_allowed is False
        assert kp.locked is True
        with pytest.raises(AppTrustCaptureBlockedError):
            mgr.check_capture_allowed(process_name="KeePass.exe")
        with pytest.raises(AppTrustActionBlockedError):
            mgr.check_action_allowed(process_name="KeePass.exe")

        # Cannot downgrade or delete via AppTrustManager
        with pytest.raises(AppTrustImmutableError):
            mgr.set_rule(process_name="1Password.exe", trust_level=AppTrustLevel.NORMAL)
        with pytest.raises(AppTrustImmutableError):
            mgr.delete_rule("builtin:1password.exe")

        # Extra env exclude app blocks capture
        vault = mgr.evaluate(process_name="MyVault.exe", window_title="MyVault")
        assert vault.capture_allowed is False
        assert "myvault.exe" in {a.casefold() for a in mgr.effective_exclude_apps()}

        # Unlisted app -> normal
        normal = mgr.evaluate(process_name="notepad.exe", window_title="notes.txt")
        assert normal.trust_level == AppTrustLevel.NORMAL
        assert normal.capture_allowed is True
        assert normal.act_allowed is True
        assert normal.always_ask is False

        # Title substring & glob & exact matching
        mgr.set_rule(
            process_name="outlook.exe",
            trust_level=AppTrustLevel.ALWAYS_ASK,
        )
        mgr.set_rule(
            process_name="chrome.exe",
            title_pattern="*Chase*Transfer*",
            match_mode=AppTrustMatchMode.GLOB,
            trust_level=AppTrustLevel.NEVER_ACT,
        )
        mgr.set_rule(
            process_name="",
            title_pattern="HDFC NetBanking",
            match_mode=AppTrustMatchMode.EXACT,
            trust_level=AppTrustLevel.ALWAYS_ASK,
        )
        mgr.set_rule(
            process_name="signal.exe",
            trust_level=AppTrustLevel.NEVER_CAPTURE,
        )

        # Case-insensitive process match
        out_pol = mgr.evaluate(process_name="OUTLOOK.EXE", window_title="Re: Budget")
        assert out_pol.trust_level == AppTrustLevel.ALWAYS_ASK
        assert out_pol.capture_allowed is True
        assert out_pol.act_allowed is True
        assert out_pol.always_ask is True

        # Chrome Chase Transfer matches glob -> never_act (capture still allowed)
        chase_pol = mgr.evaluate(
            process_name="chrome.exe",
            window_title="Chase - Wire Transfer - Google Chrome",
        )
        assert chase_pol.trust_level == AppTrustLevel.NEVER_ACT
        assert chase_pol.capture_allowed is True
        assert chase_pol.act_allowed is False

        # Unrelated Chrome tab stays normal
        wiki_pol = mgr.evaluate(process_name="chrome.exe", window_title="Wikipedia")
        assert wiki_pol.trust_level == AppTrustLevel.NORMAL

        # Exact title match across any process
        assert (
            mgr.requires_red_approval(process_name="msedge.exe", window_title="HDFC NetBanking")
            is True
        )
        assert (
            mgr.requires_red_approval(
                process_name="msedge.exe", window_title="HDFC NetBanking Login"
            )
            is False
        )

        # Signal never_capture blocks capture
        assert mgr.is_capture_allowed(process_name="Signal.exe") is False

        # Most-restrictive-wins: normal title rule cannot downgrade process-wide always_ask
        mgr.set_rule(
            process_name="outlook.exe",
            title_pattern="Calendar",
            trust_level=AppTrustLevel.NORMAL,
        )
        assert (
            mgr.requires_red_approval(process_name="outlook.exe", window_title="Calendar") is True
        )

        # ReDoS immunity check on pathological glob pattern
        mgr.set_rule(
            process_name="stress.exe",
            title_pattern="*a*a*a*a*a*a*a*a*b",
            match_mode=AppTrustMatchMode.GLOB,
            trust_level=AppTrustLevel.NEVER_ACT,
        )
        t0 = time.perf_counter()
        stress_pol = mgr.evaluate(process_name="stress.exe", window_title=("a" * 80) + "c")
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        assert stress_pol.act_allowed is True
        assert elapsed_ms < 50.0
    finally:
        mem.close()


def test_app_trust_tampered_sqlite_still_enforces_immutable_floor(tmp_path: Path) -> None:
    from sushi.core.memory import MemoryStore
    from sushi.safety.app_trust import AppTrustLevel, AppTrustManager

    mem = _make_memory(tmp_path)
    try:
        # Simulate external SQLite tampering trying to weaken builtin:keepass.exe
        with mem._lock:
            mem._conn.execute(
                "UPDATE app_trust_rules SET trust_level='normal', "
                "block_capture=0, block_act=0, locked=0 "
                "WHERE id='builtin:keepass.exe'"
            )
            mem._conn.commit()
        mgr = AppTrustManager(mem)
        pol = mgr.evaluate(process_name="KeePass.exe")
        assert pol.trust_level == AppTrustLevel.NEVER_CAPTURE
        assert pol.capture_allowed is False
        assert pol.act_allowed is False
        assert pol.locked is True
    finally:
        mem.close()

    # Reopening MemoryStore restores locked row in SQLite
    mem2 = MemoryStore(
        data_dir=tmp_path / "data",
        config_dir=tmp_path / "config",
        root_dir=tmp_path,
    )
    try:
        row = mem2.get_app_trust_rule("builtin:keepass.exe")
        assert row is not None
        assert row.locked is True
        assert row.block_capture is True
        assert row.block_act is True
    finally:
        mem2.close()


async def test_safety_gate_enforces_never_act_and_always_ask_and_fails_closed(
    tmp_path: Path,
) -> None:
    from sushi.safety.app_trust import AppTrustLevel, AppTrustManager
    from sushi.safety.gate import (
        ApprovalDeniedError,
        AppTrustBlockedError,
        ExecutionRequest,
        GuiControlContext,
        SafetyError,
        SafetyGate,
        SafetyTier,
    )

    mem = _make_memory(tmp_path)
    try:
        trust = AppTrustManager(mem)
        trust.set_rule(process_name="outlook.exe", trust_level=AppTrustLevel.ALWAYS_ASK)
        trust.set_rule(
            process_name="chrome.exe",
            title_pattern="Banking",
            trust_level=AppTrustLevel.NEVER_ACT,
        )

        active_win: list[tuple[str, str]] = [("notepad.exe", "notes.txt")]
        approvals: list[dict[str, Any]] = []

        async def _on_req(payload: dict[str, Any]) -> None:
            approvals.append(payload)

        gate = SafetyGate(
            mem,
            app_trust=trust,
            active_window_provider=lambda: active_win[0],
            on_approval_request=_on_req,
            default_ttl_seconds=2.0,
            gui_confirmation_timeout_s=2.0,
        )

        ran = 0

        def _exec() -> str:
            nonlocal ran
            ran += 1
            return "ok"

        # 1. Immutable password manager -> hard-blocked (never_act), no approval card
        with pytest.raises(AppTrustBlockedError) as exc_kp:
            await gate.gate_and_execute(
                ExecutionRequest(
                    tool_name="click",
                    tier_level=2,
                    args={"process_name": "KeePass.exe", "control_name": "Copy"},
                ),
                _exec,
            )
        assert exc_kp.value.error_code == "APP_TRUST_BLOCKED"
        assert ran == 0
        assert approvals == []

        # 2. User-configured never_act (chrome.exe + Banking) -> hard-blocked
        with pytest.raises(AppTrustBlockedError):
            await gate.gate_and_execute(
                ExecutionRequest(
                    tool_name="click",
                    tier_level=2,
                    args={"process_name": "chrome.exe", "window_title": "Acme Banking"},
                ),
                _exec,
            )
        assert ran == 0

        # 3. never_act via active_window_provider when request omits app/window
        active_win[0] = ("Bitwarden.exe", "Bitwarden Vault")
        with pytest.raises(AppTrustBlockedError):
            await gate.gate_and_execute(
                ExecutionRequest(tool_name="click", tier_level=2, args={"x": 10, "y": 20}),
                _exec,
            )
        assert ran == 0

        # 4. always_ask forces Red approval even on a GREEN/YELLOW tool inside outlook.exe
        active_win[0] = ("notepad.exe", "notes.txt")
        req_outlook = ExecutionRequest(
            tool_name="get_desktop_state",
            tier_level=2,
            args={"process_name": "outlook.exe", "window_title": "Inbox - Outlook"},
        )
        assert gate.classify(req_outlook) == SafetyTier.RED

        approvals.clear()
        task = asyncio.create_task(gate.gate_and_execute(req_outlook, _exec))
        while not approvals:
            await asyncio.sleep(0.005)
        assert ran == 0
        gate.resolve_approval(approvals[0]["request_id"], decision="approve")
        res = await task
        assert res.ok is True
        assert res.safety_tier == SafetyTier.RED
        assert ran == 1

        # Denying always_ask blocks execution
        approvals.clear()
        task_deny = asyncio.create_task(
            gate.gate_and_execute(
                ExecutionRequest(
                    tool_name="click",
                    tier_level=2,
                    args={"process_name": "outlook.exe", "control_name": "Inbox"},
                ),
                _exec,
            )
        )
        while not approvals:
            await asyncio.sleep(0.005)
        gate.resolve_approval(approvals[0]["request_id"], decision="deny")
        with pytest.raises(ApprovalDeniedError):
            await task_deny
        assert ran == 1

        # 5. gate_gui_action: never_act hard-blocks, always_ask forces Red confirmation
        with pytest.raises(AppTrustBlockedError):
            await gate.gate_gui_action(
                GuiControlContext(
                    action_name="click",
                    control_name="Play",
                    window_title="KeePassXC",
                    process_name="KeePassXC.exe",
                ),
                _exec,
            )
        assert ran == 1

        prompts: list[dict[str, Any]] = []

        async def _on_prompt(p: dict[str, Any]) -> None:
            prompts.append(p)

        benign_outlook_ctx = GuiControlContext(
            action_name="click",
            control_name="Inbox",
            control_type="Button",
            window_title="Inbox - Outlook",
            process_name="outlook.exe",
        )
        gui_task = asyncio.create_task(
            gate.gate_gui_action(benign_outlook_ctx, _exec, on_confirmation_prompt=_on_prompt)
        )
        while not prompts:
            await asyncio.sleep(0.005)
        assert ran == 1
        gate.confirm_gui_action(prompts[0]["request_id"], approved=True, source="ui")
        gui_res = await gui_task
        assert gui_res.ok is True
        assert gui_res.safety_tier == SafetyTier.RED
        assert ran == 2

        # 6. stage_gui_confirmation: never_act hard-blocks, always_ask stages Red card
        with pytest.raises(AppTrustBlockedError):
            await gate.stage_gui_confirmation(
                GuiControlContext(
                    action_name="click",
                    control_name="Copy",
                    process_name="KeePass.exe",
                    window_title="Vault",
                )
            )
        staged = await gate.stage_gui_confirmation(benign_outlook_ctx)
        assert staged["tier"] == "red"
        assert staged["state"] == "PENDING_CONFIRMATION"
        gate.confirm_gui_action(staged["request_id"], approved=False, source="ui")

        # 7. Fail-closed when active_window_provider errors or app_trust is missing
        def _boom() -> tuple[str, str]:
            raise RuntimeError("win32 failure")

        gate.set_active_window_provider(_boom)
        with pytest.raises(SafetyError) as exc_fail:
            await gate.gate_and_execute(
                ExecutionRequest(tool_name="click", tier_level=2, args={"x": 5, "y": 5}),
                _exec,
            )
        assert exc_fail.value.error_code == "APP_TRUST_CHECK_FAILED"
        assert ran == 2

        gate.set_active_window_provider(None)
        gate.set_app_trust(None)
        with pytest.raises(SafetyError) as exc_missing:
            await gate.gate_and_execute(
                ExecutionRequest(tool_name="click", tier_level=2, args={"x": 5, "y": 5}),
                _exec,
            )
        assert exc_missing.value.error_code == "APP_TRUST_CHECK_FAILED"
        assert ran == 2
    finally:
        mem.close()


async def test_app_trust_stub_memory_enforces_floor_and_preserves_fail_closed_errors() -> None:
    from sushi.safety.app_trust import AppTrustLevel, AppTrustManager
    from sushi.safety.gate import (
        AppTrustBlockedError,
        ExecutionRequest,
        SafetyError,
        SafetyGate,
        SafetyTier,
    )

    class _LegacyStubMemory:
        def register_approval_listener(self, _cb: Any) -> Any:
            return lambda: None

        def log_audit(self, *_args: Any, **_kwargs: Any) -> None:
            return None

    stub = _LegacyStubMemory()
    mgr = AppTrustManager(stub, extra_exclude_apps=("MyVault.exe",))  # type: ignore[arg-type]
    assert mgr.list_rules() == []
    # Immutable floor & extra_exclude_apps still enforced on stubs
    kp = mgr.evaluate(process_name="KeePass.exe")
    assert kp.trust_level == AppTrustLevel.NEVER_CAPTURE
    assert kp.act_allowed is False
    assert kp.locked is True
    assert mgr.is_capture_allowed(process_name="MyVault.exe") is False
    assert mgr.evaluate(process_name="notepad.exe").trust_level == AppTrustLevel.NORMAL

    gate = SafetyGate(stub)  # type: ignore[arg-type]
    assert (
        gate.classify(ExecutionRequest(tool_name="coach_text", tier_level=0, args={"text": "hi"}))
        == SafetyTier.GREEN
    )
    res = await gate.gate_and_execute(
        ExecutionRequest(tool_name="set_action_speed", tier_level=0, args={"speed": "fast"}),
        lambda: "switched",
    )
    assert res.ok is True
    assert res.output == "switched"
    with pytest.raises(AppTrustBlockedError):
        await gate.gate_and_execute(
            ExecutionRequest(
                tool_name="click", tier_level=2, args={"process_name": "1Password.exe"}
            ),
            lambda: "nope",
        )

    # A stub/store whose list_app_trust_rules() raises MUST still fail closed
    class _BrokenRulesMemory(_LegacyStubMemory):
        def list_app_trust_rules(self) -> list[Any]:
            raise RuntimeError("db corrupt")

    broken_gate = SafetyGate(_BrokenRulesMemory())  # type: ignore[arg-type]
    with pytest.raises(SafetyError) as exc_broken:
        await broken_gate.gate_and_execute(
            ExecutionRequest(tool_name="click", tier_level=2, args={"x": 1, "y": 2}),
            lambda: "nope",
        )
    assert exc_broken.value.error_code == "APP_TRUST_CHECK_FAILED"
