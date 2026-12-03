"""Red-first TDD tests for Phase 6 Slice 4: Night Watch Controller."""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import patch

import httpx
import pytest

from sushi.body.night_watch import (
    ES_CONTINUOUS,
    ES_DISPLAY_REQUIRED,
    ES_SYSTEM_REQUIRED,
    NightWatchController,
)
from sushi.core.config import SushiConfig


def _make_config(**overrides: object) -> SushiConfig:
    defaults: dict[str, object] = {
        "gemini_api_key": "test-gemini-key",
        "groq_api_key": "test-groq-key",
        "app_secret": "test-secret-value-12345",
        "ntfy_server": "https://ntfy.example.com",
        "ntfy_topic": "sushi-night-test",
        "night_watch_lock_on_exit": True,
    }
    defaults.update(overrides)
    return SushiConfig(**defaults)  # type: ignore[arg-type]


async def test_night_watch_keeps_system_awake_dim_display_pushes_summary_and_locks() -> None:
    """NightWatch sets ES_CONTINUOUS|ES_SYSTEM_REQUIRED, restores on exit, notifies, and locks."""
    exec_calls: list[int] = []
    display_calls: list[bool] = []
    lock_cmds: list[tuple[list[str], bool]] = []
    pwa_events: list[dict[str, Any]] = []
    ntfy_posts: list[tuple[str, dict[str, str], str]] = []

    def _exec_state(flags: int) -> int:
        exec_calls.append(flags)
        return flags

    def _display_off() -> bool:
        display_calls.append(True)
        return True

    def _runner(cmd: list[str], *, shell: bool = False, check: bool = False, **_: Any) -> Any:
        lock_cmds.append((list(cmd), bool(shell)))
        return type("Proc", (), {"returncode": 0})()

    async def _pwa_emit(event: dict[str, Any]) -> None:
        pwa_events.append(event)

    def _handler(request: httpx.Request) -> httpx.Response:
        ntfy_posts.append(
            (str(request.url), dict(request.headers), request.content.decode("utf-8"))
        )
        return httpx.Response(200, json={"id": "ok"})

    cfg = _make_config(night_watch_lock_on_exit=True)
    async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as http_client:
        ctrl = NightWatchController(
            cfg,
            job_name="Overnight Batch Sync",
            dim_display=True,
            execution_state_fn=_exec_state,
            display_off_fn=_display_off,
            rundll_exe="C:\\Windows\\System32\\rundll32.exe",
            runner_fn=_runner,
            pwa_emit_fn=_pwa_emit,
            http_client=http_client,
        )
        async with ctrl as state:
            assert state.active is True
            assert exec_calls == [ES_CONTINUOUS | ES_SYSTEM_REQUIRED]
            assert (ES_CONTINUOUS | ES_SYSTEM_REQUIRED) & ES_DISPLAY_REQUIRED == 0
            assert display_calls == [True]
            ctrl.set_summary("Processed 42 receipts cleanly.")

    assert exec_calls == [ES_CONTINUOUS | ES_SYSTEM_REQUIRED, ES_CONTINUOUS]
    assert state.active is False
    assert state.sleep_restored is True
    assert state.summary_pushed is True
    assert state.locked_on_exit is True
    assert len(pwa_events) == 1
    assert pwa_events[0]["type"] == "night_watch_summary"
    assert "42 receipts" in pwa_events[0]["summary"]
    assert len(ntfy_posts) == 1
    assert "Processed 42 receipts cleanly." in ntfy_posts[0][2]
    assert lock_cmds == [
        (["C:\\Windows\\System32\\rundll32.exe", "user32.dll,LockWorkStation"], False)
    ]


async def test_night_watch_restores_sleep_and_locks_on_exception_and_cancellation() -> None:
    """try/finally guarantees ES_CONTINUOUS restoration and safe cleanup on crash or cancel."""
    exec_calls: list[int] = []
    lock_calls = 0
    pwa_events: list[dict[str, Any]] = []

    def _exec_state(flags: int) -> int:
        exec_calls.append(flags)
        return 1

    def _lock_fn() -> bool:
        nonlocal lock_calls
        lock_calls += 1
        return True

    async def _pwa_emit(event: dict[str, Any]) -> None:
        pwa_events.append(event)

    cfg = _make_config(ntfy_topic="", night_watch_lock_on_exit=True)

    # 1) RuntimeError inside context
    ctrl1 = NightWatchController(
        cfg,
        job_name="CrashJob",
        execution_state_fn=_exec_state,
        lock_fn=_lock_fn,
        pwa_emit_fn=_pwa_emit,
    )
    with pytest.raises(RuntimeError, match="boom"):
        async with ctrl1:
            raise RuntimeError("boom")

    assert exec_calls == [ES_CONTINUOUS | ES_SYSTEM_REQUIRED, ES_CONTINUOUS]
    assert lock_calls == 1
    assert ctrl1.state.sleep_restored is True
    assert "boom" in ctrl1.state.last_error
    assert pwa_events[-1]["status"] == "failed"

    # 2) Task cancellation inside context + lock_on_exit=False opt-out for CI safety
    exec_calls.clear()
    ctrl2 = NightWatchController(
        cfg,
        job_name="CancelJob",
        lock_on_exit=False,
        execution_state_fn=_exec_state,
        lock_fn=_lock_fn,
        pwa_emit_fn=_pwa_emit,
    )

    async def _worker() -> None:
        async with ctrl2:
            await asyncio.sleep(10.0)

    task = asyncio.create_task(_worker())
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert exec_calls == [ES_CONTINUOUS | ES_SYSTEM_REQUIRED, ES_CONTINUOUS]
    assert lock_calls == 1  # lock_on_exit=False did NOT lock
    assert ctrl2.state.locked_on_exit is False
    assert pwa_events[-1]["status"] == "cancelled"


def test_sushi_night_watch_cli_respects_no_lock_flag() -> None:
    """CLI entrypoint wires `sushi night-watch --duration 0 --no-lock` cleanly."""
    from sushi import main

    calls: list[int] = []

    def _fake_exec(flags: int) -> int:
        calls.append(flags)
        return 1

    with patch("sushi.body.night_watch._win32_set_thread_execution_state", _fake_exec):
        rc = main(["night-watch", "--duration", "0.01", "--no-lock", "--summary", "CI done"])
    assert rc == 0
    assert calls == [ES_CONTINUOUS | ES_SYSTEM_REQUIRED, ES_CONTINUOUS]


async def test_night_watch_error_resilience_and_lock_fallback_branches() -> None:
    """Covers enter failure cleanup, ntfy/pwa error resilience, and rundll error branches."""
    from sushi.body.night_watch import (
        _default_lock_workstation_cmd,
        _resolve_rundll32,
        run_night_watch_cli,
    )

    assert _resolve_rundll32("C:\\custom\\rundll32.exe") == "C:\\custom\\rundll32.exe"
    assert "rundll32" in _resolve_rundll32().lower()

    def _os_error_runner(*_args: Any, **_kwargs: Any) -> Any:
        raise OSError("missing rundll32")

    assert _default_lock_workstation_cmd(runner_fn=_os_error_runner) is False
    assert (
        _default_lock_workstation_cmd(
            runner_fn=lambda *_a, **_kw: type("P", (), {"returncode": 5})()
        )
        is False
    )

    # __aenter__ failure still restores sleep state before re-raising
    restored: list[int] = []

    def _enter_fail_exec(flags: int) -> int:
        if flags != ES_CONTINUOUS:
            raise RuntimeError("power api unavailable")
        restored.append(flags)
        return flags

    cfg = _make_config(ntfy_topic="night-err", night_watch_lock_on_exit=True)
    ctrl = NightWatchController(
        cfg,
        job_name="EnterFail",
        execution_state_fn=_enter_fail_exec,
    )
    with pytest.raises(RuntimeError, match="power api unavailable"):
        async with ctrl:
            pass
    assert restored == [ES_CONTINUOUS]
    assert ctrl.state.sleep_restored is True

    # ntfy HTTP 500 + pwa_emit_fn raising + lock_fn raising must not mask __aexit__
    def _bad_ntfy(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="unavailable")

    async def _bad_pwa(_ev: dict[str, Any]) -> None:
        raise RuntimeError("socket gone")

    def _bad_lock() -> bool:
        raise RuntimeError("desktop locked")

    async with httpx.AsyncClient(transport=httpx.MockTransport(_bad_ntfy)) as client:
        ctrl2 = NightWatchController(
            cfg,
            job_name="ExitResilience",
            execution_state_fn=lambda f: f,
            lock_fn=_bad_lock,
            pwa_emit_fn=_bad_pwa,
            http_client=client,
        )
        async with ctrl2:
            pass
        assert ctrl2.state.locked_on_exit is False
        assert ctrl2.state.summary_pushed is False

    # run_night_watch_cli direct invocation with no duration
    with patch("sushi.body.night_watch._win32_set_thread_execution_state", return_value=1):
        rc = await run_night_watch_cli(
            _make_config(ntfy_topic="", night_watch_lock_on_exit=False),
            duration_s=0.0,
            summary="Done",
        )
    assert rc == 0
