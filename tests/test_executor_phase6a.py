"""TDD tests for Phase 6A ActionExecutor hooks: UndoJournal + AppTrustManager."""

from __future__ import annotations

import asyncio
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


def _obs_for(
    *,
    hwnd: int = 5050,
    process_name: str = "notepad.exe",
    title: str = "Draft - Editor",
    is_password: bool = False,
    control_name: str = "Editor Input",
) -> Any:
    from sushi.vision.observer import ActiveWindowMeta, DesktopObservation, UiaControlRecord

    controls = (
        UiaControlRecord(
            id=1,
            hwnd=hwnd,
            runtime_id=(42, 1),
            name=control_name,
            control_type="Edit",
            automation_id="edit_main",
            class_name="Edit",
            value="prior-toggle" if control_name == "Dark Mode Toggle" else None,
            bbox_screen=(100, 200, 320, 240),
            bbox_normalized=(0.1, 0.2, 0.32, 0.24),
            is_enabled=True,
            is_offscreen=False,
            is_password=is_password,
            supported_patterns=("Invoke", "Value", "Toggle"),
        ),
        UiaControlRecord(
            id=2,
            hwnd=hwnd,
            runtime_id=(42, 2),
            name="Send Email",
            control_type="Button",
            automation_id="btn_send",
            class_name="Button",
            value=None,
            bbox_screen=(400, 500, 480, 540),
            bbox_normalized=(0.4, 0.5, 0.48, 0.54),
            is_enabled=True,
            is_offscreen=False,
            is_password=False,
            supported_patterns=("Invoke",),
        ),
    )
    return DesktopObservation(
        timestamp=1.0,
        window=ActiveWindowMeta(
            hwnd=hwnd,
            pid=999,
            process_name=process_name,
            title=title,
            bbox_screen=(0, 0, 1920, 1080),
            dpi_scale=1.0,
        ),
        frame_hash=123456,
        frame_unchanged=False,
        raw_frame=b"",
        som_frame=b"",
        image_format="png",
        width=1920,
        height=1080,
        source_width=1920,
        source_height=1080,
        origin_x=0,
        origin_y=0,
        dpi_scale=1.0,
        controls=controls,
        controls_text="",
    )


class _SpyUia:
    def __init__(self, *, ok: bool = True) -> None:
        self.ok = ok
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def uia_invoke(self, **kw: Any) -> dict[str, Any]:
        self.calls.append(("invoke", kw))
        return {"ok": self.ok, "message": "invoked" if self.ok else "failed"}

    def uia_set_value(self, **kw: Any) -> dict[str, Any]:
        self.calls.append(("set_value", kw))
        return {"ok": self.ok, "message": "typed" if self.ok else "failed"}

    def uia_toggle(self, **kw: Any) -> dict[str, Any]:
        self.calls.append(("toggle", kw))
        return {"ok": self.ok, "message": "toggled" if self.ok else "failed"}


class _FakeGuard:
    def __init__(self) -> None:
        self.abort_flag = False
        self.armed = False

    def hooks_alive(self) -> bool:
        return self.armed

    def start(self, *_a: Any, **_kw: Any) -> bool:
        self.armed = True
        return True

    def stop(self) -> None:
        self.armed = False

    def reset_trigger(self) -> None:
        self.abort_flag = False

    def set_expected_cursor(self, _x: int, _y: int) -> None:
        return None

    def set_execution_active(self, _active: bool) -> None:
        return None


async def test_executor_records_reversible_actions_in_undo_journal(tmp_path: Path) -> None:
    """Successful BACKGROUND/DRIVE executions record undo metadata; DRY_RUN/GUIDE/failed do not."""
    from sushi.body.executor import ActionExecutor
    from sushi.body.modes import DesktopAction, ExecutionMode
    from sushi.body.undo_journal import UndoJournal
    from sushi.safety.gate import SafetyGate

    mem = _make_memory(tmp_path)
    try:
        gate = SafetyGate(mem, gui_confirmation_timeout_s=0.2)
        obs = _obs_for(hwnd=5050, process_name="notepad.exe", title="Draft - Editor")
        uia = _SpyUia(ok=True)
        hotkeys: list[str] = []
        fg_win: list[tuple[int | None, str]] = [(5050, "Draft - Editor")]
        typed_calls: list[str] = []

        journal = UndoJournal(
            get_foreground_window_fn=lambda: fg_win[0],
            send_hotkey_fn=lambda k: hotkeys.append(k) or k,
        )
        executor = ActionExecutor(
            safety_gate=gate,
            observe_fn=lambda: obs,
            uia_actions_backend=uia,
            refresh_bbox_fn=lambda _rid, _hwnd: (100, 200, 320, 240),
            mouse_click_fn=lambda *a, **kw: "clicked",
            type_text_fn=lambda text, **_kw: typed_calls.append(text) or text,
            input_guard_factory=lambda **_kw: _FakeGuard(),
            undo_journal=journal,
        )
        assert executor.undo_journal is journal

        # DRY_RUN and GUIDE must NOT record into UndoJournal
        await executor.execute(
            DesktopAction(action_type="type_text", target_id=1, value="dry"),
            mode=ExecutionMode.DRY_RUN,
        )
        await executor.execute(
            DesktopAction(action_type="type_text", target_id=1, value="guide"),
            mode=ExecutionMode.GUIDE,
        )
        assert journal.list_entries() == []

        # BACKGROUND type_text records char_count + hwnd + window_title
        res_bg = await executor.execute(
            DesktopAction(action_type="type_text", target_id=1, value="hello world"),
            mode=ExecutionMode.BACKGROUND,
        )
        assert res_bg.ok is True
        entries = journal.list_entries()
        assert len(entries) == 1
        assert entries[0].action_type == "type_text"
        assert entries[0].hwnd == 5050
        assert entries[0].window_title == "Draft - Editor"
        assert entries[0].reversible is True
        assert entries[0].inverse_payload["char_count"] == 11

        # Undo via journal sends 11 backspaces after verifying window
        undo_res = await journal.undo_last()
        assert undo_res.ok is True
        assert hotkeys == ["backspace"] * 11

        # DRIVE type_text records char_count too
        res_drv = await executor.execute(
            DesktopAction(action_type="type_text", target_id=1, value="abc"),
            mode=ExecutionMode.DRIVE,
        )
        assert res_drv.ok is True
        assert typed_calls == ["abc"]
        latest = journal.peek_latest()
        assert latest is not None
        assert latest.hwnd == 5050
        assert latest.inverse_payload["char_count"] == 3

        # Failed execution does NOT record in UndoJournal
        count_before_fail = len(journal.list_entries())
        uia.ok = False
        res_fail = await executor.execute(
            DesktopAction(action_type="invoke", target_id=1),
            mode=ExecutionMode.BACKGROUND,
        )
        assert res_fail.ok is False
        assert len(journal.list_entries()) == count_before_fail
    finally:
        mem.close()


async def test_executor_marks_password_and_irreversible_actions_non_reversible(
    tmp_path: Path,
) -> None:
    """Password inputs and irreversible Red-approved actions record reversible=False."""
    from sushi.body.executor import ActionExecutor
    from sushi.body.modes import DesktopAction, ExecutionMode
    from sushi.body.undo_journal import UndoJournal
    from sushi.safety.gate import SafetyGate

    mem = _make_memory(tmp_path)
    try:
        prompts: list[dict[str, Any]] = []

        async def _on_prompt(card: dict[str, Any]) -> None:
            prompts.append(card)

        gate = SafetyGate(mem, gui_confirmation_timeout_s=1.0)
        uia = _SpyUia(ok=True)
        journal = UndoJournal()

        # 1. Password field (approved via Red gate) -> reversible=False, no char_count
        obs_pw = _obs_for(is_password=True, control_name="Password Field")
        ex = ActionExecutor(
            safety_gate=gate,
            observe_fn=lambda: obs_pw,
            uia_actions_backend=uia,
            refresh_bbox_fn=lambda _rid, _hwnd: (100, 200, 320, 240),
            on_confirmation_prompt=_on_prompt,
            undo_journal=journal,
        )

        async def _approve_next(target_len: int) -> None:
            while len(prompts) < target_len:
                await asyncio.sleep(0.005)
            gate.confirm_gui_action(prompts[-1]["request_id"], approved=True, source="ui")

        t1 = asyncio.create_task(_approve_next(1))
        res_pw = await ex.execute(
            DesktopAction(action_type="type_text", target_id=1, value="my-secret-pw"),
            mode=ExecutionMode.BACKGROUND,
        )
        await t1
        assert res_pw.ok is True
        pw_entry = journal.peek_latest()
        assert pw_entry is not None
        assert pw_entry.reversible is False
        assert "char_count" not in pw_entry.inverse_payload

        # 2. Irreversible Send Email button (approved) -> reversible=False & refused on undo
        t2 = asyncio.create_task(_approve_next(2))
        res_send = await ex.execute(
            DesktopAction(action_type="click", target_id=2),
            mode=ExecutionMode.BACKGROUND,
        )
        await t2
        assert res_send.ok is True
        send_entry = journal.peek_latest()
        assert send_entry is not None
        assert send_entry.reversible is False

        undo_refused = await journal.undo_last()
        assert undo_refused.ok is False
        assert undo_refused.error_code == "IRREVERSIBLE_ACTION"
    finally:
        mem.close()


async def test_executor_app_trust_never_act_and_password_managers_hard_block(
    tmp_path: Path,
) -> None:
    """never_act and immutable password managers hard-block before OS/UIA/vision execution."""
    from sushi.body.executor import ActionExecutor
    from sushi.body.modes import DesktopAction, ExecutionMode
    from sushi.safety.app_trust import AppTrustLevel, AppTrustManager
    from sushi.safety.gate import AppTrustBlockedError, SafetyGate, SafetyTier

    mem = _make_memory(tmp_path)
    try:
        trust = AppTrustManager(mem)
        trust.set_rule(
            process_name="chrome.exe",
            title_pattern="Banking",
            trust_level=AppTrustLevel.NEVER_ACT,
        )
        gate = SafetyGate(mem, gui_confirmation_timeout_s=0.2)
        uia = _SpyUia(ok=True)
        vision_calls = 0
        mouse_calls = 0
        guard = _FakeGuard()

        def _vision_fb(_act: Any, _obs: Any) -> tuple[int, int]:
            nonlocal vision_calls
            vision_calls += 1
            return (150, 220)

        def _mouse_click(*_a: Any, **_kw: Any) -> str:
            nonlocal mouse_calls
            mouse_calls += 1
            return "clicked"

        obs_kp = _obs_for(hwnd=9001, process_name="KeePass.exe", title="Vault - KeePass")
        executor = ActionExecutor(
            safety_gate=gate,
            observe_fn=lambda: obs_kp,
            uia_actions_backend=uia,
            refresh_bbox_fn=lambda _rid, _hwnd: (100, 200, 320, 240),
            vision_fallback_fn=_vision_fb,
            mouse_click_fn=_mouse_click,
            input_guard_factory=lambda **_kw: guard,
            app_trust=trust,
        )
        assert executor.app_trust is trust
        assert gate.app_trust is trust

        # 1. Immutable password manager blocks BACKGROUND and DRIVE before any UIA/mouse/vision
        with pytest.raises(AppTrustBlockedError):
            await executor.execute(
                DesktopAction(action_type="click", target_id=1),
                mode=ExecutionMode.BACKGROUND,
            )
        with pytest.raises(AppTrustBlockedError):
            await executor.execute(
                DesktopAction(
                    action_type="click",
                    process_name="1Password.exe",
                    window_title="1Password",
                    vision_coords=(100, 100),
                ),
                mode=ExecutionMode.DRIVE,
            )
        assert uia.calls == []
        assert mouse_calls == 0
        assert vision_calls == 0
        assert guard.armed is False

        # 2. User-configured never_act (chrome.exe + Banking) hard-blocks
        obs_bank = _obs_for(
            hwnd=9002,
            process_name="chrome.exe",
            title="Acme Banking - Google Chrome",
        )
        with pytest.raises(AppTrustBlockedError):
            await executor.execute(
                DesktopAction(action_type="click", target_id=1),
                mode=ExecutionMode.BACKGROUND,
                observation=obs_bank,
            )
        assert uia.calls == []

        # 3. DRY_RUN on never_act marks would_execute=False and RED tier
        dry = await executor.execute(
            DesktopAction(action_type="click", target_id=1),
            mode=ExecutionMode.DRY_RUN,
            observation=obs_bank,
        )
        assert dry.dry_run_event is not None
        assert dry.dry_run_event.would_execute is False
        assert dry.dry_run_event.safety_tier == SafetyTier.RED
    finally:
        mem.close()


async def test_executor_app_trust_always_ask_requires_red_approval(tmp_path: Path) -> None:
    """always_ask app trust policy forces Red confirmation on otherwise-Yellow actions."""
    from sushi.body.executor import ActionExecutor
    from sushi.body.modes import DesktopAction, ExecutionMode
    from sushi.body.undo_journal import UndoJournal
    from sushi.safety.app_trust import AppTrustLevel, AppTrustManager
    from sushi.safety.gate import ApprovalTimeoutError, SafetyGate

    mem = _make_memory(tmp_path)
    try:
        trust = AppTrustManager(mem)
        trust.set_rule(process_name="outlook.exe", trust_level=AppTrustLevel.ALWAYS_ASK)
        prompts: list[dict[str, Any]] = []

        async def _on_prompt(card: dict[str, Any]) -> None:
            prompts.append(card)

        gate = SafetyGate(mem, gui_confirmation_timeout_s=0.05)
        uia = _SpyUia(ok=True)
        journal = UndoJournal()
        obs_outlook = _obs_for(hwnd=6001, process_name="outlook.exe", title="Inbox - Outlook")

        executor = ActionExecutor(
            safety_gate=gate,
            observe_fn=lambda: obs_outlook,
            uia_actions_backend=uia,
            refresh_bbox_fn=lambda _rid, _hwnd: (100, 200, 320, 240),
            on_confirmation_prompt=_on_prompt,
            app_trust=trust,
            undo_journal=journal,
        )

        # Benign "Save Draft" / "Editor Input" invoke requires Red approval under always_ask
        with pytest.raises(ApprovalTimeoutError):
            await executor.execute(
                DesktopAction(action_type="invoke", target_id=1),
                mode=ExecutionMode.BACKGROUND,
            )
        assert len(prompts) == 1
        assert uia.calls == []
        assert journal.list_entries() == []

        # Approving executes and records in undo journal
        gate._gui_confirmation_timeout_s = 1.0  # noqa: SLF001

        async def _approve() -> None:
            while len(prompts) < 2:
                await asyncio.sleep(0.005)
            gate.confirm_gui_action(prompts[-1]["request_id"], approved=True, source="ui")

        task = asyncio.create_task(_approve())
        res = await executor.execute(
            DesktopAction(action_type="invoke", target_id=1),
            mode=ExecutionMode.BACKGROUND,
        )
        await task
        assert res.ok is True
        assert len(uia.calls) == 1
        assert len(journal.list_entries()) == 1
    finally:
        mem.close()


async def test_executor_app_trust_fails_closed_when_removed(tmp_path: Path) -> None:
    """Missing AppTrustManager fails closed with SafetyError('APP_TRUST_CHECK_FAILED')."""
    from sushi.body.executor import ActionExecutor
    from sushi.body.modes import DesktopAction, ExecutionMode
    from sushi.safety.gate import SafetyError, SafetyGate

    mem = _make_memory(tmp_path)
    try:
        gate = SafetyGate(mem)
        uia = _SpyUia(ok=True)
        obs = _obs_for()
        executor = ActionExecutor(
            safety_gate=gate,
            observe_fn=lambda: obs,
            uia_actions_backend=uia,
        )
        executor.app_trust = None

        with pytest.raises(SafetyError) as exc_info:
            await executor.execute(
                DesktopAction(action_type="click", target_id=1),
                mode=ExecutionMode.BACKGROUND,
            )
        assert exc_info.value.error_code == "APP_TRUST_CHECK_FAILED"
        assert uia.calls == []
    finally:
        mem.close()
