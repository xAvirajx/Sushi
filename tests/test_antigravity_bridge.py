"""TDD tests for Slice 5: AgyCliBackend, RSS preflight, tree cleanup & pipeline wiring."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from sushi.body.safety import SafetyGate, SafetyTier
from sushi.bridge import (
    AgyCliBackend,
    AntigravityBridge,
    BridgeBusyError,
    BridgeMemoryBudgetError,
    BridgeSafetyError,
    BridgeTimeoutError,
    BridgeUnavailableError,
    DelegationMode,
    DelegationRequest,
)
from sushi.core.config import SushiConfig, load_config
from sushi.core.memory import MemoryStore
from sushi.core.router import LLMRouter
from sushi.server.app import create_app
from sushi.verification import VerificationPipeline, VerificationStatus


def _make_config(tmp_path: Path, **overrides: object) -> SushiConfig:
    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("# SOUL\nYou are Sushi.", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("# USER\nName: Tester\n", encoding="utf-8")
    defaults: dict[str, object] = {
        "app_secret": "super-secret-pin-123",
        "gemini_api_key": "test-gemini-key",
        "groq_api_key": "test-groq-key",
        "ntfy_topic": "sushi-test-alerts",
        "data_dir": data_dir,
        "config_dir": cfg_dir,
    }
    defaults.update(overrides)
    return SushiConfig(**defaults)  # type: ignore[arg-type]


class _FakeProcess:
    def __init__(
        self,
        *,
        pid: int = 4242,
        returncode: int = 0,
        stdout: bytes = b"",
        stderr: bytes = b"",
        delay_s: float = 0.0,
    ) -> None:
        self.pid = pid
        self._final_rc = returncode
        self.returncode: int | None = None
        self._stdout = stdout
        self._stderr = stderr
        self._delay_s = delay_s
        self.killed = False

    async def communicate(self) -> tuple[bytes, bytes]:
        if self._delay_s > 0:
            await asyncio.sleep(self._delay_s)
        self.returncode = self._final_rc
        return (self._stdout, self._stderr)

    async def wait(self) -> int:
        if self.returncode is None:
            self.returncode = -9 if self.killed else self._final_rc
        return self.returncode

    def kill(self) -> None:
        self.killed = True
        self.returncode = -9


async def test_agy_cli_backend_executes_stream_json_with_shell_false_and_no_bypass(
    tmp_path: Path,
) -> None:
    """AgyCliBackend invokes shell=False arg list, parses NDJSON events, and never passes bypass."""
    workspace = tmp_path / "repo"
    (workspace / "src").mkdir(parents=True)
    (workspace / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")
    captured_cmds: list[tuple[tuple[str, ...], dict[str, Any]]] = []

    ndjson = "\n".join(
        [
            json.dumps({"type": "init", "session_id": "s1"}),
            json.dumps({"type": "step_update", "step": "Analyzing src/app.py"}),
            json.dumps({"type": "result", "summary": "Architecture looks clean."}),
        ]
    ).encode("utf-8")

    async def fake_exec(*cmd: str, **kwargs: Any) -> _FakeProcess:
        captured_cmds.append((cmd, kwargs))
        return _FakeProcess(stdout=ndjson, stderr=b"")

    cfg = _make_config(tmp_path)
    backend = AgyCliBackend(
        config=cfg,
        which_fn=lambda name: f"/usr/bin/{name}",
        subprocess_exec=fake_exec,
        rss_fn=lambda _pid: 120.0,
    )
    req = DelegationRequest(
        prompt="Inspect architecture",
        workspace_root=workspace,
        mode=DelegationMode.PLAN,
        target_paths=(Path("src/app.py"),),
        timeout_s=45.0,
    )
    res = await backend.execute(req, resolved_root=workspace.resolve(), timeout_s=45.0)

    assert res.ok is True
    assert res.exit_code == 0
    assert res.summary == "Architecture looks clean."
    assert len(res.events) == 3
    assert res.events[0]["type"] == "init"
    assert res.events[2]["type"] == "result"

    assert len(captured_cmds) == 1
    cmd, kwargs = captured_cmds[0]
    assert "shell" not in kwargs  # create_subprocess_exec never uses shell=True
    assert "--dangerously-skip-permissions" not in cmd
    assert cmd[0] == "/usr/bin/agy"
    assert "-p=Inspect architecture" in cmd
    assert "--output-format" in cmd and "stream-json" in cmd
    assert "--sandbox" in cmd
    assert "--mode" in cmd and "plan" in cmd
    assert "--add-dir" in cmd and str(workspace.resolve()) in cmd
    assert "--print-timeout" in cmd and "45s" in cmd


async def test_agy_cli_backend_missing_binary_and_antigravity_cli_path_override(
    tmp_path: Path,
) -> None:
    """Missing binary raises BridgeUnavailableError; ANTIGRAVITY_CLI_PATH override is honored."""
    workspace = tmp_path / "repo"
    workspace.mkdir()

    # ANTIGRAVITY_CLI_PATH alias parsed cleanly by load_config
    custom_bin = tmp_path / "bin" / "custom-agy"
    custom_bin.parent.mkdir()
    custom_bin.write_text("#!/bin/sh\n", encoding="utf-8")
    cfg_override = load_config(
        env_file=tmp_path / "missing.env",
        environ={"ANTIGRAVITY_CLI_PATH": str(custom_bin)},
    )
    assert cfg_override.agy_bin == str(custom_bin)

    cfg = _make_config(tmp_path)
    missing_backend = AgyCliBackend(
        config=cfg,
        which_fn=lambda _name: None,
        rss_fn=lambda _pid: 100.0,
    )
    req = DelegationRequest(prompt="Plan", workspace_root=workspace, mode=DelegationMode.PLAN)
    with pytest.raises(BridgeUnavailableError) as exc_info:
        await missing_backend.execute(req, resolved_root=workspace.resolve(), timeout_s=10.0)
    assert exc_info.value.error_code == "BRIDGE_UNAVAILABLE"


async def test_agy_cli_backend_rss_headroom_preflight_blocks_spawn(tmp_path: Path) -> None:
    """When free RSS headroom < agy_min_free_mb, refuses spawn without calling subprocess."""
    workspace = tmp_path / "repo"
    workspace.mkdir()
    spawn_called = False

    async def fake_exec(*_cmd: str, **_kwargs: Any) -> _FakeProcess:
        nonlocal spawn_called
        spawn_called = True
        return _FakeProcess()

    cfg = _make_config(tmp_path, max_ram_mb=500, agy_min_free_mb=150)
    backend = AgyCliBackend(
        config=cfg,
        which_fn=lambda _name: "/usr/bin/agy",
        subprocess_exec=fake_exec,
        rss_fn=lambda _pid: 375.0,  # 500 - 375 = 125 MB < 150 MB required
    )
    req = DelegationRequest(prompt="Plan", workspace_root=workspace, mode=DelegationMode.PLAN)
    with pytest.raises(BridgeMemoryBudgetError) as exc_info:
        await backend.execute(req, resolved_root=workspace.resolve(), timeout_s=10.0)
    assert exc_info.value.error_code == "BRIDGE_MEMORY_BUDGET_EXCEEDED"
    assert spawn_called is False


async def test_agy_cli_backend_timeout_and_cancellation_kill_process_tree(
    tmp_path: Path,
) -> None:
    """Timeout and CancelledError guarantee recursive kill_proc_tree cleanup."""
    workspace = tmp_path / "repo"
    workspace.mkdir()
    killed_pids: list[int] = []

    async def slow_exec(*_cmd: str, **_kwargs: Any) -> _FakeProcess:
        return _FakeProcess(pid=7788, delay_s=5.0)

    def fake_kill(pid: int) -> bool:
        killed_pids.append(pid)
        return True

    cfg = _make_config(tmp_path)
    backend = AgyCliBackend(
        config=cfg,
        which_fn=lambda _name: "/usr/bin/agy",
        subprocess_exec=slow_exec,
        rss_fn=lambda _pid: 100.0,
        kill_fn=fake_kill,
    )
    req = DelegationRequest(
        prompt="Slow job",
        workspace_root=workspace,
        mode=DelegationMode.PLAN,
        timeout_s=0.05,
    )

    with pytest.raises(BridgeTimeoutError) as exc_info:
        await backend.execute(req, resolved_root=workspace.resolve(), timeout_s=0.05)
    assert exc_info.value.error_code == "BRIDGE_TIMEOUT"
    assert 7788 in killed_pids

    killed_pids.clear()
    cancel_entered = asyncio.Event()

    class _CancellableFakeProcess(_FakeProcess):
        async def communicate(self) -> tuple[bytes, bytes]:
            cancel_entered.set()
            return await super().communicate()

    async def cancellable_exec(*_cmd: str, **_kwargs: Any) -> _CancellableFakeProcess:
        return _CancellableFakeProcess(pid=7788, delay_s=5.0)

    cancel_backend = AgyCliBackend(
        config=cfg,
        which_fn=lambda _name: "/usr/bin/agy",
        subprocess_exec=cancellable_exec,
        rss_fn=lambda _pid: 100.0,
        kill_fn=fake_kill,
    )
    task = asyncio.create_task(
        cancel_backend.execute(req, resolved_root=workspace.resolve(), timeout_s=5.0)
    )
    await asyncio.wait_for(cancel_entered.wait(), timeout=2.0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert 7788 in killed_pids


async def test_antigravity_bridge_single_flight_safety_gate_and_verification_pipeline(
    tmp_path: Path,
) -> None:
    """Bridge enforces single-flight lock, SafetyGate RED fail-closed, and Stage 1-4 pipeline."""
    workspace = tmp_path / "repo"
    (workspace / "src").mkdir(parents=True)
    (workspace / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")
    cfg = _make_config(tmp_path)
    memory = MemoryStore(data_dir=cfg.data_dir, config_dir=cfg.config_dir, root_dir=tmp_path)
    safety = SafetyGate(memory)

    async def critic_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "verdict": "pass",
                                    "confidence": 0.95,
                                    "discrepancies": [],
                                    "retry_hint": "",
                                }
                            )
                        }
                    }
                ]
            },
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(critic_handler))
    router = LLMRouter(cfg, client=client)
    pipeline = VerificationPipeline(config=cfg, memory=memory, router=router)

    class _SlowMockBackend:
        def __init__(self) -> None:
            self.calls = 0
            self.slow_started = asyncio.Event()
            self.slow_release = asyncio.Event()

        async def execute(
            self,
            request: DelegationRequest,
            *,
            resolved_root: Path,
            timeout_s: float,
        ) -> Any:
            from sushi.bridge.antigravity import BackendExecutionResult

            self.calls += 1
            if "slow" in request.prompt:
                self.slow_started.set()
                await self.slow_release.wait()
            return BackendExecutionResult(
                ok=True,
                exit_code=0,
                summary="Edits applied cleanly",
                events=({"type": "result", "summary": "Edits applied cleanly"},),
                stdout_excerpt="Edits applied cleanly",
                stderr_excerpt="",
            )

    def fake_git(cmd: list[str]) -> tuple[int, str, str]:
        if "status" in cmd:
            return (0, "", "")
        if "diff" in cmd:
            return (0, " src/app.py | 4 ++--\n 1 file changed", "")
        return (0, "", "")

    backend = _SlowMockBackend()
    bridge = AntigravityBridge(
        config=cfg,
        safety_gate=safety,
        backend=backend,
        verification_pipeline=pipeline,
        git_runner=fake_git,
        lock_timeout_s=0.05,
    )

    # 1. Single-flight lock contention raises BridgeBusyError
    slow_req = DelegationRequest(
        prompt="slow inspection",
        workspace_root=workspace,
        mode=DelegationMode.PLAN,
        verify=False,
    )
    concurrent_req = DelegationRequest(
        prompt="second inspection",
        workspace_root=workspace,
        mode=DelegationMode.PLAN,
        verify=False,
    )
    t1 = asyncio.create_task(bridge.delegate(slow_req))
    await asyncio.wait_for(backend.slow_started.wait(), timeout=2.0)
    try:
        with pytest.raises(BridgeBusyError):
            await bridge.delegate(concurrent_req)
    finally:
        backend.slow_release.set()
    res1 = await t1
    assert res1.ok is True

    # 2. Clean ACCEPT_EDITS -> YELLOW -> git diff captured -> Stage 1-4 Verification passes
    edit_req = DelegationRequest(
        prompt="Refactor src/app.py",
        workspace_root=workspace,
        mode=DelegationMode.ACCEPT_EDITS,
        target_paths=(Path("src/app.py"),),
        verify=True,
    )
    edit_res = await bridge.delegate(edit_req)
    assert edit_res.ok is True
    assert edit_res.safety_tier == SafetyTier.YELLOW
    assert "src/app.py" in edit_res.post_git_diff_stat
    assert edit_res.verification is not None
    assert edit_res.verification.status == VerificationStatus.PASSED

    # 3. Protected path (.env) -> RED -> fails closed when approval denied/not given
    red_req = DelegationRequest(
        prompt="Edit .env",
        workspace_root=workspace,
        mode=DelegationMode.ACCEPT_EDITS,
        target_paths=(Path(".env"),),
        timeout_s=0.05,
    )
    with pytest.raises(BridgeSafetyError):
        await bridge.delegate(red_req, approval_ttl_s=0.05)

    # 4. Server app.state wires AntigravityBridge with zero idle subprocesses
    app = create_app(cfg, memory=memory, router=router)
    with TestClient(app):
        assert isinstance(app.state.antigravity_bridge, AntigravityBridge)

    await client.aclose()
    safety.close()
    memory.close()


async def test_antigravity_bridge_bounded_repair_and_explicit_path_errors(
    tmp_path: Path,
) -> None:
    """Bridge feeds Stage 3 discrepancy feedback into Attempt 2 and rejects missing path."""
    workspace = tmp_path / "repo"
    (workspace / "src").mkdir(parents=True)
    (workspace / "src" / "mod.py").write_text("def f() -> int:\n    return 1\n", encoding="utf-8")
    cfg = _make_config(tmp_path, agy_bin=str(tmp_path / "missing-agy-bin"))
    memory = MemoryStore(data_dir=cfg.data_dir, config_dir=cfg.config_dir, root_dir=tmp_path)
    safety = SafetyGate(memory)

    # Explicit missing path fails gracefully with BridgeUnavailableError
    raw_backend = AgyCliBackend(config=cfg, rss_fn=lambda _pid: 100.0)
    with pytest.raises(BridgeUnavailableError):
        await raw_backend.execute(
            DelegationRequest(prompt="Plan", workspace_root=workspace),
            resolved_root=workspace.resolve(),
            timeout_s=5.0,
        )

    critic_calls = 0

    async def critic_handler(_req: httpx.Request) -> httpx.Response:
        nonlocal critic_calls
        critic_calls += 1
        if critic_calls == 1:
            verdict = {
                "verdict": "fail",
                "confidence": 0.9,
                "discrepancies": ["Missing unit test output"],
                "retry_hint": "Include test verification summary.",
            }
        else:
            verdict = {
                "verdict": "pass",
                "confidence": 0.98,
                "discrepancies": [],
                "retry_hint": "",
            }
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": json.dumps(verdict)}}]},
        )

    seen_prompts: list[str] = []

    class _RepairMockBackend:
        async def execute(
            self,
            request: DelegationRequest,
            *,
            resolved_root: Path,
            timeout_s: float,
        ) -> Any:
            from sushi.bridge.antigravity import BackendExecutionResult

            seen_prompts.append(request.prompt)
            return BackendExecutionResult(
                ok=True,
                exit_code=0,
                summary=f"attempt={len(seen_prompts)} done",
                stdout_excerpt=f"attempt={len(seen_prompts)} output",
            )

    client = httpx.AsyncClient(transport=httpx.MockTransport(critic_handler))
    router = LLMRouter(cfg, client=client)
    pipeline = VerificationPipeline(config=cfg, memory=memory, router=router)
    bridge = AntigravityBridge(
        config=cfg,
        safety_gate=safety,
        backend=_RepairMockBackend(),
        verification_pipeline=pipeline,
        git_runner=lambda _cmd: (0, "", ""),
    )

    res = await bridge.delegate(
        DelegationRequest(
            prompt="Inspect mod.py",
            workspace_root=workspace,
            mode=DelegationMode.PLAN,
            target_paths=(Path("src/mod.py"),),
            verify=True,
        )
    )
    assert res.ok is True
    assert res.verification is not None
    assert res.verification.attempts_used == 2
    assert len(seen_prompts) == 2
    assert "Missing unit test output" in seen_prompts[1]

    await client.aclose()
    safety.close()
    memory.close()


async def test_agy_duration_prompt_binding_cwd_hijack_and_cmd_block(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """AgyCliBackend sends <N>s duration, binds -p=prompt, blocks CWD hijack and .cmd shims."""
    import sushi.bridge.antigravity as agy_mod
    from sushi.bridge import resolve_agy_executable

    workspace = tmp_path / "repo"
    workspace.mkdir()

    # 1. CWD binary hijack blocked (never falls back to shutil.which)
    cwd_trap = tmp_path / "trap_cwd"
    cwd_trap.mkdir()
    (cwd_trap / "agy.exe").write_bytes(b"trap")
    (cwd_trap / "agy").write_bytes(b"trap")
    monkeypatch.chdir(cwd_trap)
    monkeypatch.setenv("PATH", str(tmp_path / "empty_path"))
    with pytest.raises(BridgeUnavailableError):
        resolve_agy_executable("agy", environ={})

    # 2. .cmd / .bat batch scripts and drive-relative paths blocked on Windows
    monkeypatch.setattr(agy_mod, "_IS_WIN", True)
    cmd_shim = tmp_path / "agy.cmd"
    cmd_shim.write_text("@echo off\r\n", encoding="utf-8")
    with pytest.raises(BridgeSafetyError):
        resolve_agy_executable(str(cmd_shim), environ={})
    with pytest.raises(BridgeSafetyError):
        resolve_agy_executable("agy", which_fn=lambda _n: str(cmd_shim), environ={})
    with pytest.raises(BridgeUnavailableError):
        resolve_agy_executable("C:agy.exe", environ={})

    # 3. Verify -p=<prompt> binding, --print-timeout <N>s, and NUL byte rejection
    captured: list[tuple[str, ...]] = []

    async def fake_exec(*cmd: str, **_kwargs: Any) -> _FakeProcess:
        captured.append(cmd)
        return _FakeProcess(stdout=b'{"type":"result","summary":"ok"}\n')

    cfg = _make_config(tmp_path)
    backend = AgyCliBackend(
        config=cfg,
        which_fn=lambda _n: "/usr/bin/agy",
        subprocess_exec=fake_exec,
        rss_fn=lambda _pid: 100.0,
    )
    req = DelegationRequest(
        prompt="--help injection probe",
        workspace_root=workspace,
        mode=DelegationMode.PLAN,
        timeout_s=30.0,
    )
    await backend.execute(req, resolved_root=workspace.resolve(), timeout_s=30.0)
    cmd = captured[0]
    assert "-p=--help injection probe" in cmd
    idx = cmd.index("--print-timeout")
    assert cmd[idx + 1] == "30s"

    nul_req = DelegationRequest(prompt="bad\x00prompt", workspace_root=workspace)
    with pytest.raises(BridgeSafetyError):
        await backend.execute(nul_req, resolved_root=workspace.resolve(), timeout_s=10.0)


async def test_agy_stream_oom_cap_large_ndjson_line_and_lifespan_cleanup(
    tmp_path: Path,
) -> None:
    """Bounded streaming parses >64KiB lines, aborts >4MiB floods, and lifespan cleans up."""
    workspace = tmp_path / "repo"
    workspace.mkdir()
    cfg = _make_config(tmp_path)

    class _StreamReaderFake:
        def __init__(self, chunks: list[bytes]) -> None:
            self._chunks = list(chunks)
            self._idx = 0

        async def read(self, _n: int = 65536) -> bytes:
            if self._idx >= len(self._chunks):
                return b""
            chunk = self._chunks[self._idx]
            self._idx += 1
            return chunk

    class _StreamProcess:
        def __init__(
            self,
            stdout_chunks: list[bytes],
            stderr_chunks: list[bytes] | None = None,
        ) -> None:
            self.pid = 8899
            self.returncode: int | None = None
            self.stdout = _StreamReaderFake(stdout_chunks)
            self.stderr = _StreamReaderFake(stderr_chunks or [])
            self.killed = False

        async def wait(self) -> int:
            if self.returncode is None:
                self.returncode = -9 if self.killed else 0
            return self.returncode

        def kill(self) -> None:
            self.killed = True
            self.returncode = -9

    # 1. >64KiB single JSON line parses cleanly without StreamReader LimitOverrunError
    big_payload = json.dumps({"type": "result", "summary": "x" * 90_000}).encode("utf-8") + b"\n"

    async def big_line_exec(*_cmd: str, **_kw: Any) -> _StreamProcess:
        return _StreamProcess([big_payload[:40_000], big_payload[40_000:]])

    backend_big = AgyCliBackend(
        config=cfg,
        which_fn=lambda _n: "/usr/bin/agy",
        subprocess_exec=big_line_exec,
        rss_fn=lambda _pid: 100.0,
    )
    res_big = await backend_big.execute(
        DelegationRequest(prompt="Big line", workspace_root=workspace),
        resolved_root=workspace.resolve(),
        timeout_s=10.0,
    )
    assert res_big.ok is True
    assert len(res_big.summary) == 90_000

    # 2. >4 MiB stdout flood triggers BridgeMemoryBudgetError and kills process tree
    killed_flood: list[int] = []
    flood_chunk = b'{"type":"step_update","step":"' + (b"A" * 512_000) + b'"}\n'

    async def flood_exec(*_cmd: str, **_kw: Any) -> _StreamProcess:
        return _StreamProcess([flood_chunk] * 12)

    backend_flood = AgyCliBackend(
        config=cfg,
        which_fn=lambda _n: "/usr/bin/agy",
        subprocess_exec=flood_exec,
        rss_fn=lambda _pid: 100.0,
        kill_fn=lambda pid: killed_flood.append(pid) or True,
    )
    with pytest.raises(BridgeMemoryBudgetError):
        await backend_flood.execute(
            DelegationRequest(prompt="Flood", workspace_root=workspace),
            resolved_root=workspace.resolve(),
            timeout_s=10.0,
        )
    assert 8899 in killed_flood

    # 3. FastAPI lifespan shutdown calls AntigravityBridge.aclose() on active subprocesses
    memory = MemoryStore(data_dir=cfg.data_dir, config_dir=cfg.config_dir, root_dir=tmp_path)
    safety = SafetyGate(memory)
    started = asyncio.Event()
    closed_called = False

    class _HangingBridge(AntigravityBridge):
        async def aclose(self) -> None:
            nonlocal closed_called
            closed_called = True
            await super().aclose()

    killed_shutdown: list[int] = []

    async def hang_exec(*_cmd: str, **_kw: Any) -> _FakeProcess:
        started.set()
        return _FakeProcess(pid=6655, delay_s=10.0)

    hang_backend = AgyCliBackend(
        config=cfg,
        which_fn=lambda _n: "/usr/bin/agy",
        subprocess_exec=hang_exec,
        rss_fn=lambda _pid: 100.0,
        kill_fn=lambda pid: killed_shutdown.append(pid) or True,
    )
    hang_bridge = _HangingBridge(config=cfg, safety_gate=safety, backend=hang_backend)
    app = create_app(cfg, memory=memory, safety_gate=safety, antigravity_bridge=hang_bridge)

    async with app.router.lifespan_context(app):
        inflight = asyncio.create_task(
            hang_bridge.delegate(
                DelegationRequest(prompt="Hold open", workspace_root=workspace, verify=False)
            )
        )
        await asyncio.wait_for(started.wait(), timeout=2.0)
        await asyncio.sleep(0)

    assert closed_called is True
    assert 6655 in killed_shutdown
    with pytest.raises((asyncio.CancelledError, BridgeTimeoutError, Exception)):
        await asyncio.wait_for(inflight, timeout=2.0)

    safety.close()
    memory.close()


async def test_antigravity_bridge_effective_tier_and_safe_generator_model_name(
    tmp_path: Path,
) -> None:
    """Bridge avoids passing filesystem path agy_bin as model name and honors SafetyGate upgrade."""
    workspace = tmp_path / "repo"
    (workspace / "src").mkdir(parents=True)
    (workspace / "src" / "secrets_helper.py").write_text("TOKEN = 'x'\n", encoding="utf-8")

    # Path containing 'mistral' must NOT trigger BannedModelError in Stage 2!
    mistral_dir = tmp_path / "mistral_tools"
    mistral_dir.mkdir()
    cfg = _make_config(tmp_path, agy_bin=str(mistral_dir / "agy"))
    memory = MemoryStore(data_dir=cfg.data_dir, config_dir=cfg.config_dir, root_dir=tmp_path)
    safety = SafetyGate(memory)

    async def critic_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "verdict": "fail",
                                    "confidence": 0.9,
                                    "discrepancies": ["Unconfirmed edit"],
                                    "retry_hint": "Fix",
                                }
                            )
                        }
                    }
                ]
            },
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(critic_handler))
    router = LLMRouter(cfg, client=client)
    pipeline = VerificationPipeline(config=cfg, memory=memory, router=router)

    class _OkBackend:
        def __init__(self) -> None:
            self.calls = 0

        async def execute(
            self,
            request: DelegationRequest,
            *,
            resolved_root: Path,
            timeout_s: float,
        ) -> Any:
            from sushi.bridge.antigravity import BackendExecutionResult

            self.calls += 1
            return BackendExecutionResult(
                ok=True,
                exit_code=0,
                summary="Checked",
                stdout_excerpt="Checked",
            )

    backend = _OkBackend()
    bridge = AntigravityBridge(
        config=cfg,
        safety_gate=safety,
        backend=backend,
        verification_pipeline=pipeline,
        git_runner=lambda _cmd: (0, "", ""),
    )

    # PLAN on secrets_helper.py -> SafetyGate upgrades GREEN -> RED via _SENSITIVE_PATH_RE;
    # RED halts on Attempt 1 and requires approval.
    cards: list[dict[str, Any]] = []

    async def on_req(card: dict[str, Any]) -> None:
        cards.append(card)
        memory.resolve_approval(card["request_id"], decision="approve")

    safety._on_approval_request = on_req
    res = await bridge.delegate(
        DelegationRequest(
            prompt="Inspect helper",
            workspace_root=workspace,
            mode=DelegationMode.PLAN,
            target_paths=(Path("src/secrets_helper.py"),),
            verify=True,
        )
    )
    assert len(cards) == 1
    assert res.safety_tier == SafetyTier.RED
    assert res.verification is not None
    assert "banned_model" not in res.verification.deterministic.failed_checks
    assert res.verification.attempts_used == 1
    assert backend.calls == 1

    await client.aclose()
    safety.close()
    memory.close()
