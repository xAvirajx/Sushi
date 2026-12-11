"""TDD tests and p99 latency benchmark for Slice 2: <50 ms regex fast-path."""

from __future__ import annotations

import asyncio
import math
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

from fastapi.testclient import TestClient

from sushi.body.safety import SafetyGate, SafetyTier
from sushi.core.config import SushiConfig
from sushi.core.memory import MemoryStore
from sushi.core.router import LLMRouter
from sushi.server.app import create_app


def _make_memory(tmp_path: Path) -> MemoryStore:
    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("# SOUL\nTest", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("# USER\nOwner", encoding="utf-8")
    return MemoryStore(data_dir=data_dir, config_dir=cfg_dir, root_dir=tmp_path)


async def test_fast_path_green_intents_and_timers(tmp_path: Path) -> None:
    """Green intents (time, date, battery, status, math, timers) resolve deterministically."""
    from sushi.body.fast_path import FastPathRouter, OSHandlers

    mem = _make_memory(tmp_path)
    try:
        gate = SafetyGate(mem)
        handlers = OSHandlers(
            now_fn=lambda: datetime(2026, 12, 1, 14, 30, tzinfo=UTC),
            battery_fn=lambda: (82, True, None),
            cpu_percent_fn=lambda: 18.0,
            ram_percent_fn=lambda: 41.0,
        )
        router = FastPathRouter(safety_gate=gate, handlers=handlers)

        res_time = await router.handle("Hey Sushi, what is the current time?")
        assert res_time.matched is True
        assert res_time.intent == "time"
        assert res_time.tier == SafetyTier.GREEN
        assert "2:30 PM" in res_time.reply

        res_date = await router.handle("Sushi, today's date!")
        assert res_date.matched is True
        assert res_date.intent == "date"
        assert "2026" in res_date.reply

        res_bat = await router.handle("what's my battery status")
        assert res_bat.matched is True
        assert res_bat.intent == "battery"
        assert "82%" in res_bat.reply

        res_stat = await router.handle("system status")
        assert res_stat.matched is True
        assert res_stat.intent == "system_status"
        assert "18%" in res_stat.reply and "41%" in res_stat.reply

        res_math = await router.handle("what is 144 / 12")
        assert res_math.matched is True
        assert res_math.intent == "math"
        assert res_math.reply == "12"

        res_div0 = await router.handle("10 / 0")
        assert res_div0.matched is True
        assert "zero" in res_div0.reply.lower()

        res_timer = await router.handle("set a timer for 0.05 seconds")
        assert res_timer.matched is True
        assert res_timer.intent == "timer_set"
        assert router.timers.active_count == 1
        for _ in range(40):
            if router.timers.active_count == 0:
                break
            await asyncio.sleep(0.01)
        assert router.timers.active_count == 0

        res_timer2 = await router.handle("set timer for 5 minutes")
        assert res_timer2.matched is True
        assert router.timers.active_count == 1
        res_cancel = await router.handle("cancel timer")
        assert res_cancel.matched is True
        assert res_cancel.intent == "timer_cancel"
        assert router.timers.active_count == 0
    finally:
        mem.close()


async def test_fast_path_timer_bounds_and_cancel_all(tmp_path: Path) -> None:
    """TimerManager rejects huge/non-finite durations and cancels all active timers on shutdown."""
    import pytest

    from sushi.body.fast_path import FastPathError, FastPathRouter

    mem = _make_memory(tmp_path)
    try:
        gate = SafetyGate(mem)
        router = FastPathRouter(safety_gate=gate)

        with pytest.raises(FastPathError):
            await router.handle("set timer for 999999999999 minutes")

        await router.handle("set timer for 10 seconds")
        await router.handle("set timer for 20 seconds")
        assert router.timers.active_count == 2
        cancelled = router.timers.cancel_all()
        assert cancelled == 2
        assert router.timers.active_count == 0
    finally:
        mem.close()


async def test_fast_path_yellow_intents_and_compound_fallthrough(tmp_path: Path) -> None:
    """Yellow intents audit-log + toast; compound/ambiguous prompts fall through."""
    from sushi.body.fast_path import FastPathRouter, OSHandlers

    mem = _make_memory(tmp_path)
    try:
        toasts: list[str] = []
        gate = SafetyGate(mem, on_toast=lambda msg, _tier: toasts.append(msg))
        vol_box = [40]
        mute_box = [False]
        launched: list[str] = []
        focused: list[str] = []
        locked: list[bool] = []

        handlers = OSHandlers(
            get_volume_fn=lambda: vol_box[0],
            set_volume_fn=lambda v: vol_box.__setitem__(0, v) or v,
            set_mute_fn=lambda m: mute_box.__setitem__(0, m) or m,
            lock_screen_fn=lambda: locked.append(True) or True,
            launch_app_fn=lambda app: launched.append(app) or f"Launched {app}",
            focus_window_fn=lambda title: focused.append(title) or f"Focused {title}",
        )
        router = FastPathRouter(safety_gate=gate, handlers=handlers)

        r_mute = await router.handle("mute")
        assert r_mute.matched and r_mute.intent == "mute" and r_mute.tier == SafetyTier.YELLOW
        assert mute_box[0] is True

        r_unmute = await router.handle("unmute volume")
        assert r_unmute.matched and r_unmute.intent == "unmute"
        assert mute_box[0] is False

        r_up = await router.handle("volume up")
        assert r_up.matched and r_up.intent == "volume_up" and vol_box[0] == 50

        r_down = await router.handle("volume down")
        assert r_down.matched and r_down.intent == "volume_down" and vol_box[0] == 40

        r_set = await router.handle("set volume to 75%")
        assert r_set.matched and r_set.intent == "set_volume" and vol_box[0] == 75

        r_lock = await router.handle("lock screen")
        assert r_lock.matched and r_lock.intent == "lock_screen" and locked == [True]

        r_open = await router.handle("open notepad")
        assert r_open.matched and r_open.intent == "launch_app" and launched == ["notepad"]

        r_focus = await router.handle("focus Visual Studio Code")
        assert r_focus.matched and r_focus.intent == "focus_window"
        assert focused == ["Visual Studio Code"]

        assert len(toasts) == 8

        # Compound, destructive, non-allowlisted, or open-ended prompts MUST fall through
        for non_fast in (
            "open notepad and delete secrets",
            "explain quantum computing",
            "open powershell",
            "focus notepad and lock screen",
            "delete my old files",
        ):
            miss = await router.handle(non_fast)
            assert miss.matched is False, f"Expected miss for: {non_fast}"
    finally:
        mem.close()


def test_stream_chat_turn_uses_fast_path_before_llm(tmp_path: Path) -> None:
    """Fast-path hits in /ws and POST /api/chat resolve without calling LLMRouter.stream()."""
    from sushi.body.fast_path import FastPathRouter, OSHandlers

    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("# SOUL\nSushi", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("# USER\nOwner", encoding="utf-8")

    cfg = SushiConfig(
        app_secret="test-secret-xyz",
        data_dir=data_dir,
        config_dir=cfg_dir,
    )
    mem = MemoryStore(data_dir=data_dir, config_dir=cfg_dir, root_dir=tmp_path)
    mock_router = MagicMock(spec=LLMRouter)

    async def _fail_if_called(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("LLMRouter.stream() must NOT be called on fast-path hit!")
        yield  # pragma: no cover

    mock_router.stream = _fail_if_called
    gate = SafetyGate(mem)
    fp = FastPathRouter(
        safety_gate=gate,
        handlers=OSHandlers(now_fn=lambda: datetime(2026, 12, 1, 9, 5, tzinfo=UTC)),
    )

    app = create_app(cfg, memory=mem, router=mock_router, fast_path=fp, safety_gate=gate)
    client = TestClient(app)
    try:
        assert client.post("/api/auth/login", json={"secret": "test-secret-xyz"}).status_code == 200
        with client.websocket_connect("/ws", headers={"Origin": "http://testserver"}) as ws:
            ws.send_json({"type": "user_message", "session_id": "fp1", "text": "time now"})
            frames: list[dict[str, Any]] = []
            for _ in range(10):
                ev = ws.receive_json()
                if ev.get("type") not in {"turn_stage", "thinking_delta"}:
                    frames.append(ev)
                if ev.get("type") == "turn_stage" and ev.get("stage") == "DONE":
                    break
            chunk, done = frames[0], frames[1]
            assert chunk["type"] == "assistant_chunk"
            assert chunk["provider"] == "fast_path"
            assert "9:05 AM" in chunk["delta"]
            assert done["type"] == "assistant_done"
            assert done["provider"] == "fast_path"

        history = mem.get_tier1_window("fp1")
        assert [m.role for m in history] == ["user", "assistant"]
        assert "9:05 AM" in history[1].content
    finally:
        mem.close()


async def test_fast_path_1000_query_p99_under_50ms(tmp_path: Path) -> None:
    """Benchmark 1,000 mixed fast-path queries (mocked OS) and assert p99 < 50 ms."""
    from sushi.body.fast_path import FastPathRouter, OSHandlers

    mem = _make_memory(tmp_path)
    try:
        gate = SafetyGate(mem)
        handlers = OSHandlers(
            now_fn=lambda: datetime(2026, 12, 1, 14, 0, tzinfo=UTC),
            battery_fn=lambda: (90, True, None),
            cpu_percent_fn=lambda: 12.0,
            ram_percent_fn=lambda: 35.0,
            get_volume_fn=lambda: 50,
            set_volume_fn=lambda v: v,
            set_mute_fn=lambda m: m,
            lock_screen_fn=lambda: True,
            launch_app_fn=lambda app: f"Launched {app}",
            focus_window_fn=lambda title: f"Focused {title}",
        )
        router = FastPathRouter(safety_gate=gate, handlers=handlers)

        queries = [
            "what time is it",
            "today's date",
            "battery status",
            "system status",
            "what is 25 * 4",
            "mute",
            "set volume 60",
            "open notepad",
            "focus notepad",
            "explain quantum physics in detail",
        ]
        latencies_ms: list[float] = []
        for i in range(1000):
            res = await router.handle(queries[i % len(queries)])
            latencies_ms.append(res.latency_ms)

        latencies_ms.sort()
        p99_index = min(len(latencies_ms) - 1, math.ceil(0.99 * len(latencies_ms)) - 1)
        p99_ms = latencies_ms[p99_index]
        p50_ms = latencies_ms[len(latencies_ms) // 2]
        print(f"\n[FAST_PATH BENCHMARK] n=1000 p50={p50_ms:.3f}ms p99={p99_ms:.3f}ms")
        assert p99_ms < 50.0
    finally:
        mem.close()


async def test_fast_path_red_delete_and_shell_routes_through_safety_gate(tmp_path: Path) -> None:
    """Red-tier OS intents (`delete <path>`, `run powershell ...`) gate on SafetyGate."""
    import pytest

    from sushi.body.fast_path import FastPathRouter, OSHandlers
    from sushi.body.os_primitives import create_workspace_item
    from sushi.body.safety import ApprovalDeniedError

    mem = _make_memory(tmp_path)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    create_workspace_item("secret.txt", kind="file", workspace_dir=workspace, content="keep")

    try:
        pushed_cards: list[dict[str, Any]] = []

        async def _on_req(card: dict[str, Any]) -> None:
            pushed_cards.append(card)

        gate = SafetyGate(mem, on_approval_request=_on_req)
        shell_calls: list[tuple[str, str]] = []
        handlers = OSHandlers(
            workspace_dir=workspace,
            run_shell_fn=lambda engine, cmd: shell_calls.append((engine, cmd)) or f"{engine}:ok",
        )
        router = FastPathRouter(safety_gate=gate, handlers=handlers)

        # 1. Deny leaves workspace file untouched
        async def _deny_next() -> None:
            while not pushed_cards:
                await asyncio.sleep(0.005)
            mem.resolve_approval(pushed_cards[-1]["request_id"], decision="deny")

        deny_task = asyncio.create_task(_deny_next())
        with pytest.raises(ApprovalDeniedError):
            await router.handle("delete secret.txt", session_id="fp-red")
        await deny_task
        assert (workspace / "secret.txt").is_file()
        assert pushed_cards[-1]["tier"] == "red"
        assert pushed_cards[-1]["action"] == "delete_file"

        # 2. Approve deletes workspace file
        prev_count = len(pushed_cards)

        async def _approve_next() -> None:
            while len(pushed_cards) == prev_count:
                await asyncio.sleep(0.005)
            mem.resolve_approval(pushed_cards[-1]["request_id"], decision="approve")

        approve_task = asyncio.create_task(_approve_next())
        res = await router.handle("delete secret.txt", session_id="fp-red")
        await approve_task
        assert res.matched is True
        assert res.tier == SafetyTier.RED
        assert res.intent == "delete_file"
        assert not (workspace / "secret.txt").exists()

        # 3. `run powershell <cmd>` routes through SafetyGate RED
        prev_count = len(pushed_cards)
        approve_ps = asyncio.create_task(_approve_next())
        res_ps = await router.handle("run powershell Get-Date", session_id="fp-red")
        await approve_ps
        assert res_ps.matched is True
        assert res_ps.tier == SafetyTier.RED
        assert pushed_cards[-1]["action"] == "powershell"
        assert shell_calls == [("powershell", "Get-Date")]
    finally:
        mem.close()


async def test_fast_path_natural_workspace_delete_phrases_route_to_red_gate(
    tmp_path: Path,
) -> None:
    """Natural workspace delete phrasings route through SafetyGate(RED) instead of plain chat."""
    from sushi.body.fast_path import FastPathRouter, OSHandlers
    from sushi.body.os_primitives import create_workspace_item

    mem = _make_memory(tmp_path)
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    try:
        pushed_cards: list[dict[str, Any]] = []

        async def _on_req(card: dict[str, Any]) -> None:
            pushed_cards.append(card)

        gate = SafetyGate(mem, on_approval_request=_on_req)
        router = FastPathRouter(
            safety_gate=gate,
            handlers=OSHandlers(workspace_dir=workspace),
        )

        phrases = [
            ("delete workspace file alpha.txt", "alpha.txt"),
            ("please delete the file beta.txt from workspace", "beta.txt"),
            ("can you erase gamma.txt", "gamma.txt"),
            ("remove 'notes/delta.txt' from my workspace", "notes/delta.txt"),
        ]
        create_workspace_item("notes", kind="folder", workspace_dir=workspace)
        for idx, (phrase, fname) in enumerate(phrases):
            if "/" in fname:
                folder, leaf = fname.split("/", 1)
                create_workspace_item(leaf, kind="file", workspace_dir=workspace, folder=folder)
            else:
                create_workspace_item(fname, kind="file", workspace_dir=workspace)

            async def _approve(target_len: int = idx + 1) -> None:
                while len(pushed_cards) < target_len:
                    await asyncio.sleep(0.005)
                mem.resolve_approval(pushed_cards[-1]["request_id"], decision="approve")

            task = asyncio.create_task(_approve())
            try:
                res = await asyncio.wait_for(
                    router.handle(phrase, session_id="fp-nat"), timeout=1.0
                )
                assert res.matched is True, f"Expected fast-path match for: {phrase}"
                await asyncio.wait_for(task, timeout=1.0)
            finally:
                if not task.done():
                    task.cancel()
            assert res.tier == SafetyTier.RED
            assert res.intent == "delete_file"
            assert not (workspace / fname).exists()
    finally:
        mem.close()


async def test_fast_path_ambiguous_natural_delete_and_extensionless_workspace_targets(
    tmp_path: Path,
) -> None:
    """Ambiguous natural delete phrasings and workspace-scoped extensionless files hit RED gate."""
    from sushi.body.fast_path import FastPathRouter, OSHandlers
    from sushi.body.os_primitives import create_workspace_item

    mem = _make_memory(tmp_path)
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    try:
        pushed_cards: list[dict[str, Any]] = []

        async def _on_req(card: dict[str, Any]) -> None:
            pushed_cards.append(card)

        gate = SafetyGate(mem, on_approval_request=_on_req)
        router = FastPathRouter(
            safety_gate=gate,
            handlers=OSHandlers(workspace_dir=workspace),
        )
        create_workspace_item("notes", kind="folder", workspace_dir=workspace)

        phrases = [
            ("delete my draft.txt", "draft.txt"),
            ("remove this file beta.txt", "beta.txt"),
            ("can you delete that notes/gamma.txt", "notes/gamma.txt"),
            ("delete `delta.txt`", "delta.txt"),
            ("delete README from workspace", "README"),
            ("delete file: epsilon.txt please", "epsilon.txt"),
            ("delete ./zeta.txt", "zeta.txt"),
            ("can you please delete eta.txt", "eta.txt"),
            ("could you please delete notes/theta.txt", "notes/theta.txt"),
            ("delete the iota.txt file", "iota.txt"),
            ("delete my kappa.txt file from workspace", "kappa.txt"),
        ]
        for idx, (phrase, fname) in enumerate(phrases):
            clean = fname.removeprefix("./")
            if "/" in clean:
                folder, leaf = clean.split("/", 1)
                create_workspace_item(leaf, kind="file", workspace_dir=workspace, folder=folder)
            else:
                create_workspace_item(clean, kind="file", workspace_dir=workspace)

            async def _approve(target_len: int = idx + 1) -> None:
                while len(pushed_cards) < target_len:
                    await asyncio.sleep(0.005)
                mem.resolve_approval(pushed_cards[-1]["request_id"], decision="approve")

            task = asyncio.create_task(_approve())
            try:
                res = await asyncio.wait_for(
                    router.handle(phrase, session_id="fp-amb"), timeout=1.0
                )
                assert res.matched is True, f"Expected fast-path match for: {phrase}"
                await asyncio.wait_for(task, timeout=1.0)
            finally:
                if not task.done():
                    task.cancel()
            assert res.tier == SafetyTier.RED
            assert res.intent == "delete_file"
            assert not (workspace / clean).exists()

        # Open-ended non-file delete phrases must STILL fall through
        for non_fast in ("delete my old files", "open notepad and delete secrets"):
            miss = await router.handle(non_fast)
            assert miss.matched is False, f"Expected miss for: {non_fast}"
    finally:
        mem.close()


async def test_fast_path_rejects_vague_delete_fillers_without_hitting_red_gate(
    tmp_path: Path,
) -> None:
    """Vague fillers like 'delete this file please' never trigger Red-gate for bogus filenames."""
    from sushi.body.fast_path import FastPathRouter, OSHandlers
    from sushi.body.os_primitives import create_workspace_item

    mem = _make_memory(tmp_path)
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    try:
        pushed_cards: list[dict[str, Any]] = []

        async def _on_req(card: dict[str, Any]) -> None:
            pushed_cards.append(card)

        gate = SafetyGate(mem, on_approval_request=_on_req)
        router = FastPathRouter(
            safety_gate=gate,
            handlers=OSHandlers(workspace_dir=workspace),
        )
        for vague in (
            "delete this file please",
            "delete the file please",
            "delete file from workspace",
            "delete this please",
            "delete the file in workspace",
            "remove the files please",
        ):
            res = await asyncio.wait_for(router.handle(vague, session_id="fp-vague"), timeout=0.5)
            assert res.matched is False, f"Should not match vague phrase: {vague}"
        assert pushed_cards == []

        # Explicitly quoted literal filename still routes cleanly to RED gate
        create_workspace_item("please", kind="file", workspace_dir=workspace)

        async def _approve() -> None:
            while not pushed_cards:
                await asyncio.sleep(0.005)
            mem.resolve_approval(pushed_cards[-1]["request_id"], decision="approve")

        task = asyncio.create_task(_approve())
        try:
            res_quoted = await asyncio.wait_for(
                router.handle('delete file "please"', session_id="fp-vague"), timeout=1.0
            )
            await asyncio.wait_for(task, timeout=1.0)
        finally:
            if not task.done():
                task.cancel()
        assert res_quoted.matched is True
        assert res_quoted.tier == SafetyTier.RED
        assert not (workspace / "please").exists()
    finally:
        mem.close()


