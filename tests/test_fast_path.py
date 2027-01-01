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


async def test_fast_path_opensky_commands_and_follow_up_context(tmp_path: Path) -> None:
    """Opensky-style <50ms commands: label, screenshot, record, scroll + more, press, open."""
    import pytest

    from sushi.body.fast_path import FastPathError, FastPathRouter, OSHandlers
    from sushi.body.safety import ApprovalDeniedError

    mem = _make_memory(tmp_path)
    try:
        pushed_cards: list[dict[str, Any]] = []

        async def _on_req(card: dict[str, Any]) -> None:
            pushed_cards.append(card)

        gate = SafetyGate(mem, on_approval_request=_on_req)
        labels_called: list[bool] = []
        shots_called: list[bool] = []
        records_called: list[int] = []
        scrolls_called: list[tuple[str, int]] = []
        keys_called: list[str] = []
        apps_called: list[str] = []
        active_title = ["Desktop - Notes"]

        handlers = OSHandlers(
            label_fn=lambda: labels_called.append(True) or "Numbered labels active.",
            screenshot_fn=lambda: shots_called.append(True)
            or {"path": "screenshots/cap.png", "message": "Saved screenshot."},
            record_fn=lambda secs: records_called.append(secs)
            or {"seconds": secs, "message": f"Recorded {secs}s snippet."},
            scroll_fn=lambda d, n: scrolls_called.append((d, n)) or f"Scrolled {d} {n}.",
            press_key_fn=lambda k: keys_called.append(k) or f"Pressed {k}.",
            launch_app_fn=lambda a: apps_called.append(a) or f"Launched {a}.",
            active_window_title_fn=lambda: active_title[0],
        )
        router = FastPathRouter(safety_gate=gate, handlers=handlers)

        # 1. label / show labels (GREEN)
        r_label = await router.handle("label")
        assert r_label.matched and r_label.intent == "show_labels"
        assert r_label.tier == SafetyTier.GREEN
        r_show_labels = await router.handle("show labels")
        assert r_show_labels.matched and r_show_labels.intent == "show_labels"
        assert len(labels_called) == 2

        # 2. screenshot (GREEN) + sensitive window block
        r_shot = await router.handle("screenshot")
        assert r_shot.matched and r_shot.intent == "screenshot"
        assert r_shot.tier == SafetyTier.GREEN
        assert r_shot.data["path"] == "screenshots/cap.png"
        assert len(shots_called) == 1

        active_title[0] = "1Password - Vault"
        with pytest.raises(FastPathError, match="PRIVACY_BLOCKED"):
            await router.handle("screenshot")
        active_title[0] = "Desktop - Notes"

        # 3. record <N> bounded (YELLOW)
        r_rec = await router.handle("record 3")
        assert r_rec.matched and r_rec.intent == "record_snippet"
        assert r_rec.tier == SafetyTier.YELLOW
        assert r_rec.data["seconds"] == 3
        r_rec_unit = await router.handle("record 5 seconds")
        assert r_rec_unit.matched and r_rec_unit.data["seconds"] == 5
        assert records_called == [3, 5]

        with pytest.raises(FastPathError):
            await router.handle("record 99")

        # 4. scroll + "a little more" stateful follow-up context
        r_miss_more = await router.handle("a little more", session_id="s-fresh")
        assert r_miss_more.matched is False

        r_scroll = await router.handle("scroll down 6", session_id="s-scroll")
        assert r_scroll.matched and r_scroll.intent == "scroll"
        r_more = await router.handle("a little more", session_id="s-scroll")
        assert r_more.matched and r_more.intent == "scroll"
        assert scrolls_called == [("down", 6), ("down", 3)]

        r_more2 = await router.handle("scroll a bit more", session_id="s-scroll")
        assert r_more2.matched and scrolls_called[-1] == ("down", 1)

        # 5. press <key/combo> (YELLOW for safe keys, RED for dangerous hotkeys)
        r_press = await router.handle("press enter")
        assert r_press.matched and r_press.intent == "press_key"
        assert r_press.tier == SafetyTier.YELLOW
        r_combo = await router.handle("press ctrl c")
        assert r_combo.matched and r_combo.intent == "press_key"
        assert keys_called == ["enter", "ctrl+c"]

        async def _deny_next() -> None:
            while not pushed_cards:
                await asyncio.sleep(0.005)
            mem.resolve_approval(pushed_cards[-1]["request_id"], decision="deny")

        deny_task = asyncio.create_task(_deny_next())
        with pytest.raises(ApprovalDeniedError):
            await router.handle("press alt+f4", session_id="s-press-red")
        await deny_task
        assert pushed_cards[-1]["tier"] == "red"

        # Non-command prose starting with "press" must fall through
        r_prose = await router.handle("press on the issue of climate change")
        assert r_prose.matched is False

        # 6. open friendly aliases (while powershell remains blocked)
        r_notes = await router.handle("open notes")
        assert r_notes.matched and r_notes.intent == "launch_app"
        assert r_notes.data["app"] == "notepad"
        r_files = await router.handle("open files")
        assert r_files.matched and r_files.data["app"] == "explorer"
        assert apps_called == ["notepad", "explorer"]
        r_ps = await router.handle("open powershell")
        assert r_ps.matched is False
    finally:
        mem.close()


async def test_fast_path_undo_grammar_and_journal_integration(tmp_path: Path) -> None:
    """Natural undo phrases match <50ms, run through SafetyGate(YELLOW), and avoid prose misses."""
    from sushi.body.fast_path import FastPathRouter
    from sushi.body.undo_journal import UndoJournal

    mem = _make_memory(tmp_path)
    try:
        toasts: list[str] = []
        gate = SafetyGate(mem, on_toast=lambda msg, _tier: toasts.append(msg))
        vol_box = [70]
        journal = UndoJournal(
            handlers={
                "set_volume": lambda e: vol_box.__setitem__(
                    0, int(e.inverse_payload["previous_value"])
                )
            }
        )
        router = FastPathRouter(safety_gate=gate, undo_journal=journal)

        for idx, phrase in enumerate(
            (
                "undo",
                "undo that",
                "undo last action",
                "Hey Sushi, undo the last action!",
                "please undo my last action",
                "can you undo that",
            )
        ):
            prior_val = 20 + idx
            journal.record(
                action_type="set_volume",
                reversible=True,
                inverse_payload={"previous_value": prior_val},
            )
            res = await router.handle(phrase, session_id="fp-undo")
            assert res.matched is True, f"Expected undo match for: {phrase}"
            assert res.intent == "undo"
            assert res.tier == SafetyTier.YELLOW
            assert res.latency_ms < 50.0
            assert res.data["ok"] is True
            assert vol_box[0] == prior_val

        # Irreversible action reports refusal cleanly via fast-path
        journal.record(action_type="whatsapp_send", reversible=False)
        res_irrev = await router.handle("undo that", session_id="fp-undo")
        assert res_irrev.matched is True
        assert res_irrev.intent == "undo"
        assert res_irrev.data["ok"] is False
        assert res_irrev.data["error_code"] == "IRREVERSIBLE_ACTION"

        # Non-command / compound / scoped undo phrases must fall through to LLM
        for non_fast in (
            "undo git commit",
            "undo that and open notepad",
            "how do I undo in photoshop",
            "undo changes in config.py",
            "undoable action",
        ):
            miss = await router.handle(non_fast, session_id="fp-undo")
            assert miss.matched is False, f"Expected miss for: {non_fast}"

        # OSHandlers.undo_fn override + unconfigured fallback
        from sushi.body.fast_path import FastPathRouter, OSHandlers

        router_cb = FastPathRouter(
            safety_gate=gate,
            handlers=OSHandlers(undo_fn=lambda: {"ok": True, "message": "Custom undo ok."}),
        )
        res_cb = await router_cb.handle("undo", session_id="fp-undo-cb")
        assert res_cb.matched is True
        assert res_cb.intent == "undo"
        assert res_cb.reply == "Custom undo ok."

        router_none = FastPathRouter(safety_gate=gate)
        res_none = await router_none.handle("undo", session_id="fp-undo-none")
        assert res_none.matched is True
        assert res_none.data["ok"] is False
        assert res_none.data["error_code"] == "UNDO_UNAVAILABLE"
    finally:
        mem.close()


async def test_allow_amber_forwards_source_and_supports_passthrough(tmp_path: Path) -> None:
    """FIX 1.4: FastPathRouter passes source to allow_amber_fn and skips match on passthrough."""
    from sushi.body.fast_path import FastPathRouter, OSHandlers

    seen_sources: list[str] = []

    def _amber_cb(source: str = "") -> dict[str, object]:
        seen_sources.append(source)
        if source == "passthrough":
            return {"confirmed": False, "passthrough": True}
        return {"confirmed": True, "message": f"ok:{source}"}

    mem = MemoryStore(data_dir=tmp_path)
    try:
        router = FastPathRouter(
            safety_gate=SafetyGate(memory=mem),
            handlers=OSHandlers(allow_amber_fn=_amber_cb),
        )
        r_pass = await router.handle("approve", source="passthrough")
        assert r_pass.matched is False
        r_desk = await router.handle("approve", source="pwa_desktop")
        assert r_desk.matched is True
        assert r_desk.reply == "ok:pwa_desktop"
        assert seen_sources == ["passthrough", "pwa_desktop"]
    finally:
        mem.close()




