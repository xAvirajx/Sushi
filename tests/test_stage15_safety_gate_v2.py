"""Stage 15 Slice 3 tests: GUI-Level Irreversibility Gate (`sushi.safety.gate`)."""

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


def test_gui_irreversibility_classifier_covers_all_five_categories() -> None:
    from sushi.safety.gate import (
        GuiControlContext,
        GuiRiskCategory,
        classify_gui_irreversibility,
    )

    cases: list[tuple[GuiControlContext, GuiRiskCategory]] = [
        (
            GuiControlContext(
                action_name="invoke",
                control_name="Send Email",
                control_type="Button",
                automation_id="btn_send",
                window_title="Compose - Gmail",
                process_name="msedge.exe",
            ),
            GuiRiskCategory.SEND_COMMUNICATION,
        ),
        (
            GuiControlContext(
                action_name="click",
                control_name="Delete Forever",
                control_type="Button",
                automation_id="perm_delete",
                window_title="Trash - Proton Drive",
                process_name="chrome.exe",
            ),
            GuiRiskCategory.DESTRUCTIVE_DELETE,
        ),
        (
            GuiControlContext(
                action_name="click",
                control_name="Pay ₹4,999",
                control_type="Button",
                automation_id="checkout_pay",
                window_title="Order Checkout",
                process_name="chrome.exe",
            ),
            GuiRiskCategory.FINANCIAL_TRANSACTION,
        ),
        (
            GuiControlContext(
                action_name="set_value",
                control_name="Account Password",
                control_type="Edit",
                automation_id="pwd_field",
                is_password=True,
                window_title="Sign In",
                process_name="msedge.exe",
                payload_text="super-secret",
            ),
            GuiRiskCategory.ACCOUNT_CREDENTIALS,
        ),
        (
            GuiControlContext(
                action_name="set_value",
                control_name="Enter 2FA OTP Code",
                control_type="Edit",
                automation_id="otp_input",
                is_password=False,
                window_title="Verify Identity",
                process_name="msedge.exe",
                payload_text="482910",
            ),
            GuiRiskCategory.ACCOUNT_CREDENTIALS,
        ),
        (
            GuiControlContext(
                action_name="invoke",
                control_name="Disable Firewall",
                control_type="Button",
                automation_id="fw_disable",
                window_title="Windows Security",
                process_name="SecHealthUI.exe",
            ),
            GuiRiskCategory.SYSTEM_SECURITY,
        ),
    ]

    for ctx, expected_cat in cases:
        assessment = classify_gui_irreversibility(ctx)
        assert assessment.is_irreversible is True, f"Expected irreversible for {ctx}"
        assert assessment.category == expected_cat
        assert assessment.target_app
        assert assessment.control_label
        assert assessment.reason
        assert (
            ctx.control_name in assessment.prompt
            or assessment.control_label in assessment.prompt
        )

    # Benign non-destructive control must NOT trigger irreversibility gate
    safe_res = classify_gui_irreversibility(
        GuiControlContext(
            action_name="invoke",
            control_name="Play",
            control_type="Button",
            automation_id="btn_play",
            window_title="Spotify",
            process_name="Spotify.exe",
        )
    )
    assert safe_res.is_irreversible is False
    assert safe_res.category is None


def test_dangerous_command_denylist_blocks_destructive_commands() -> None:
    from sushi.safety.gate import SafetyError, check_dangerous_command, is_dangerous_command

    dangerous = (
        "sudo apt remove python",
        "rm -rf /",
        "format C: /fs:NTFS",
        "del /s /q C:\\Users",
        "reg delete HKLM\\Software\\Test /f",
        "powershell -EncodedCommand SQBFAFgA",
    )
    for cmd in dangerous:
        assert is_dangerous_command(cmd) is True
        with pytest.raises(SafetyError) as exc_info:
            check_dangerous_command(cmd)
        assert exc_info.value.error_code == "DANGEROUS_COMMAND_BLOCKED"

    assert is_dangerous_command("echo hello world") is False
    assert is_dangerous_command("dir") is False


async def test_safety_gate_v2_pauses_in_pending_confirmation_and_defaults_deny_on_timeout(
    tmp_path: Path,
) -> None:
    from sushi.safety.gate import (
        ApprovalDeniedError,
        ApprovalTimeoutError,
        ConfirmationState,
        GuiControlContext,
        SafetyGate,
    )

    mem = _make_memory(tmp_path)
    try:
        prompts: list[dict[str, Any]] = []

        async def _on_prompt(payload: dict[str, Any]) -> None:
            prompts.append(payload)

        gate = SafetyGate(mem, gui_confirmation_timeout_s=0.06)

        for label, is_pw in (
            ("Send Email", False),
            ("Delete Forever", False),
            ("Pay ₹4,999", False),
            ("Password", True),
        ):
            ran = False

            def _act() -> str:
                nonlocal ran
                ran = True
                return "executed"

            ctx = GuiControlContext(
                action_name="set_value" if is_pw else "invoke",
                control_name=label,
                control_type="Edit" if is_pw else "Button",
                is_password=is_pw,
                window_title="Test App Window",
                process_name="testapp.exe",
                payload_text="secret" if is_pw else "",
            )

            prompts.clear()
            task = asyncio.create_task(
                gate.gate_gui_action(
                    ctx,
                    _act,
                    mode="background",
                    on_confirmation_prompt=_on_prompt,
                )
            )
            while not prompts:
                await asyncio.sleep(0.005)

            req_id = prompts[0]["request_id"]
            assert gate.confirmation_state(req_id) == ConfirmationState.PENDING_CONFIRMATION
            assert prompts[0]["state"] == ConfirmationState.PENDING_CONFIRMATION.value
            assert "Test App Window" in prompts[0]["prompt"]
            assert label in prompts[0]["prompt"]
            assert ran is False

            # Explicit timeout -> fail-closed DENY (ApprovalTimeoutError), action never runs
            with pytest.raises(ApprovalTimeoutError):
                await task
            assert ran is False
            assert gate.confirmation_state(req_id) == ConfirmationState.TIMED_OUT
            assert len(gate.pending_confirmations) == 0

        # Explicit voice/UI confirmation approves and executes once
        prompts.clear()
        executed_count = 0

        def _approved_act() -> str:
            nonlocal executed_count
            executed_count += 1
            return "sent-ok"

        send_ctx = GuiControlContext(
            action_name="invoke",
            control_name="Send Email",
            control_type="Button",
            window_title="Mail Client",
            process_name="thunderbird.exe",
        )
        task_ok = asyncio.create_task(
            gate.gate_gui_action(
                send_ctx,
                _approved_act,
                mode="drive",
                timeout_s=2.0,
                on_confirmation_prompt=_on_prompt,
            )
        )
        while not prompts:
            await asyncio.sleep(0.005)
        req_id = prompts[0]["request_id"]
        assert gate.confirmation_state(req_id) == ConfirmationState.PENDING_CONFIRMATION
        gate.confirm_gui_action(req_id, approved=True, source="voice")
        res = await task_ok
        assert res.ok is True
        assert res.output == "sent-ok"
        assert executed_count == 1
        assert gate.confirmation_state(req_id) == ConfirmationState.APPROVED

        # Explicit denial blocks execution cleanly
        prompts.clear()
        task_deny = asyncio.create_task(
            gate.gate_gui_action(
                send_ctx,
                _approved_act,
                mode="background",
                timeout_s=2.0,
                on_confirmation_prompt=_on_prompt,
            )
        )
        while not prompts:
            await asyncio.sleep(0.005)
        gate.confirm_gui_action(prompts[0]["request_id"], approved=False, source="ui")
        with pytest.raises(ApprovalDeniedError):
            await task_deny
        assert executed_count == 1
    finally:
        gate.close()
        mem.close()
