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


class _StreamReaderFake:
    def __init__(self, chunks: list[bytes], *, hang_forever: bool = False) -> None:
        self._chunks = list(chunks)
        self._idx = 0
        self._hang = hang_forever
        self.cancelled = False

    async def read(self, _n: int = 65536) -> bytes:
        if self._idx >= len(self._chunks):
            if self._hang:
                try:
                    await asyncio.sleep(30.0)
                except asyncio.CancelledError:
                    self.cancelled = True
                    raise
            return b""
        chunk = self._chunks[self._idx]
        self._idx += 1
        return chunk


class _StreamProcess:
    def __init__(
        self,
        stdout_chunks: list[bytes] | _StreamReaderFake,
        stderr_chunks: list[bytes] | _StreamReaderFake | None = None,
        *,
        pid: int = 8899,
        returncode: int | None = None,
        stdin: Any = None,
    ) -> None:
        self.pid = pid
        self.returncode: int | None = returncode
        self.stdout = (
            stdout_chunks
            if isinstance(stdout_chunks, _StreamReaderFake)
            else _StreamReaderFake(stdout_chunks)
        )
        self.stderr = (
            stderr_chunks
            if isinstance(stderr_chunks, _StreamReaderFake)
            else _StreamReaderFake(stderr_chunks or [])
        )
        self.stdin = stdin
        self.killed = False

    async def wait(self) -> int:
        if self.returncode is None:
            self.returncode = -9 if self.killed else 0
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


async def test_agy_cli_backend_enforces_api_key_auth_and_scrubs_subprocess_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Enforces GEMINI_API_KEY under api_key auth mode and scrubs child env."""
    from sushi.bridge import BridgeAuthError

    workspace = tmp_path / "repo"
    workspace.mkdir()
    monkeypatch.setenv("SUSHI_APP_SECRET", "leak-app-secret")
    monkeypatch.setenv("SUSHI_RELAY_SECRET", "leak-relay-secret")
    monkeypatch.setenv("GROQ_API_KEY", "leak-groq-key")
    monkeypatch.setenv("NODE_OPTIONS", "--require=/evil.js")
    monkeypatch.setenv("PYTHONPATH", "/evil/python")

    # 1. Missing GEMINI_API_KEY under default api_key mode fails closed without spawning
    spawn_called = False

    async def fail_if_spawned(*_cmd: str, **_kwargs: Any) -> _FakeProcess:
        nonlocal spawn_called
        spawn_called = True
        return _FakeProcess()

    no_key_cfg = _make_config(tmp_path, gemini_api_key="")
    assert no_key_cfg.agy_auth_mode == "api_key"
    blocked_backend = AgyCliBackend(
        config=no_key_cfg,
        which_fn=lambda _n: "/usr/bin/agy",
        subprocess_exec=fail_if_spawned,
        rss_fn=lambda _pid: 100.0,
    )
    req = DelegationRequest(prompt="Plan repo", workspace_root=workspace)
    with pytest.raises(BridgeAuthError) as exc_info:
        await blocked_backend.execute(req, resolved_root=workspace.resolve(), timeout_s=10.0)
    assert exc_info.value.error_code == "BRIDGE_AUTH_REQUIRED"
    assert spawn_called is False

    # 2. Explicit consumer_override allows spawn without GEMINI_API_KEY
    captured_envs: list[dict[str, str]] = []

    async def capture_exec(*_cmd: str, **kwargs: Any) -> _FakeProcess:
        captured_envs.append(dict(kwargs.get("env") or {}))
        return _FakeProcess(stdout=b'{"type":"result","summary":"ok"}\n')

    override_cfg = load_config(
        env_file=tmp_path / "missing.env",
        environ={"SUSHI_AGY_AUTH_MODE": "consumer_override", "GEMINI_API_KEY": ""},
    )
    override_backend = AgyCliBackend(
        config=override_cfg,
        which_fn=lambda _n: "/usr/bin/agy",
        subprocess_exec=capture_exec,
        rss_fn=lambda _pid: 100.0,
    )
    await override_backend.execute(req, resolved_root=workspace.resolve(), timeout_s=10.0)
    assert len(captured_envs) == 1
    assert "SUSHI_APP_SECRET" not in captured_envs[0]

    # 3. Default api_key mode passes GEMINI_API_KEY in minimal scrubbed env without Sushi secrets
    captured_envs.clear()
    secret_gemini = "gem-super-secret-xyz-999"
    keyed_cfg = _make_config(tmp_path, gemini_api_key=secret_gemini)
    keyed_backend = AgyCliBackend(
        config=keyed_cfg,
        which_fn=lambda _n: "/usr/bin/agy",
        subprocess_exec=capture_exec,
        rss_fn=lambda _pid: 100.0,
    )
    await keyed_backend.execute(req, resolved_root=workspace.resolve(), timeout_s=10.0)
    env_passed = captured_envs[0]
    assert env_passed.get("GEMINI_API_KEY") == secret_gemini
    for forbidden_var in (
        "SUSHI_APP_SECRET",
        "SUSHI_RELAY_SECRET",
        "GROQ_API_KEY",
        "NODE_OPTIONS",
        "PYTHONPATH",
    ):
        assert forbidden_var not in env_passed


async def test_agy_cli_backend_detects_headless_soft_denial_on_exit_zero(
    tmp_path: Path,
) -> None:
    """Headless stderr soft-denial or permission_denials with exit_code=0 fails Verification."""
    workspace = tmp_path / "repo"
    workspace.mkdir()
    cfg = _make_config(tmp_path)

    # Case A: Denial notice in stderr AFTER 2000-byte excerpt cap, exit code 0
    long_stderr = ("INFO startup warning\n" * 150) + "Permission denied: tool write_file blocked\n"

    async def stderr_denial_exec(*_cmd: str, **_kw: Any) -> _StreamProcess:
        return _StreamProcess(
            [b'{"type":"result","summary":"Could not modify file."}\n'],
            [long_stderr.encode("utf-8")],
            pid=5151,
        )

    backend = AgyCliBackend(
        config=cfg,
        which_fn=lambda _n: "/usr/bin/agy",
        subprocess_exec=stderr_denial_exec,
        rss_fn=lambda _pid: 100.0,
    )
    res_stderr = await backend.execute(
        DelegationRequest(prompt="Edit", workspace_root=workspace),
        resolved_root=workspace.resolve(),
        timeout_s=10.0,
    )
    assert res_stderr.exit_code == 0
    assert res_stderr.ok is False
    assert res_stderr.error_code == "BRIDGE_SOFT_DENIAL"

    # Case B: Structured permission_denials in JSON event + VerificationPipeline never passes
    json_denial = json.dumps(
        {
            "type": "result",
            "summary": "Completed partial scan.",
            "permission_denials": [{"tool": "run_command", "reason": "Blocked in sandbox"}],
        }
    ).encode("utf-8")

    async def json_denial_exec(*_cmd: str, **_kw: Any) -> _FakeProcess:
        return _FakeProcess(returncode=0, stdout=json_denial, stderr=b"")

    memory = MemoryStore(data_dir=cfg.data_dir, config_dir=cfg.config_dir, root_dir=tmp_path)
    safety = SafetyGate(memory)
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda _r: httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "message": {
                                "content": json.dumps(
                                    {
                                        "verdict": "pass",
                                        "confidence": 0.99,
                                        "discrepancies": [],
                                        "retry_hint": "",
                                    }
                                )
                            }
                        }
                    ]
                },
            )
        )
    )
    router = LLMRouter(cfg, client=client)
    pipeline = VerificationPipeline(config=cfg, memory=memory, router=router)
    bridge = AntigravityBridge(
        config=cfg,
        safety_gate=safety,
        backend=AgyCliBackend(
            config=cfg,
            which_fn=lambda _n: "/usr/bin/agy",
            subprocess_exec=json_denial_exec,
            rss_fn=lambda _pid: 100.0,
        ),
        verification_pipeline=pipeline,
        git_runner=lambda _c: (0, "", ""),
    )
    try:
        d_res = await bridge.delegate(
            DelegationRequest(
                prompt="Run check",
                workspace_root=workspace,
                mode=DelegationMode.PLAN,
                verify=True,
            )
        )
        assert d_res.ok is False
        assert d_res.error_code == "BRIDGE_SOFT_DENIAL"
        assert d_res.verification is not None
        assert d_res.verification.ok is False
    finally:
        await client.aclose()
        safety.close()
        memory.close()


async def test_agy_cli_backend_pins_model_runs_cached_version_preflight_and_supports_json_schema(
    tmp_path: Path,
) -> None:
    """Pins --model, caches agy --version preflight, and supports json + --json-schema."""
    workspace = tmp_path / "repo"
    workspace.mkdir()
    schema_file = workspace / "out_schema.json"
    schema_file.write_text('{"type": "object"}', encoding="utf-8")
    outside_schema = tmp_path / "outside.json"
    outside_schema.write_text('{"type": "object"}', encoding="utf-8")

    version_calls = 0
    seen_cmds: list[tuple[str, ...]] = []

    async def fake_version_exec(*cmd: str, **_kw: Any) -> _FakeProcess:
        nonlocal version_calls
        version_calls += 1
        assert "--version" in cmd
        return _FakeProcess(returncode=0, stdout=b"1.5.20\n")

    async def fake_exec(*cmd: str, **_kw: Any) -> _FakeProcess:
        seen_cmds.append(cmd)
        payload = json.dumps(
            {
                "session_id": "conv-json-1",
                "structured_output": {"status": "ok"},
                "result": '{"status": "ok"}',
            }
        ).encode("utf-8")
        return _FakeProcess(returncode=0, stdout=payload)

    cfg = _make_config(tmp_path)
    backend = AgyCliBackend(
        config=cfg,
        which_fn=lambda _n: "/usr/bin/agy",
        subprocess_exec=fake_exec,
        version_exec=fake_version_exec,
        rss_fn=lambda _pid: 100.0,
    )

    req = DelegationRequest(
        prompt="Return structured status",
        workspace_root=workspace,
        mode=DelegationMode.PLAN,
        output_format="json",
        json_schema_path=Path("out_schema.json"),
    )
    res1 = await backend.execute(req, resolved_root=workspace.resolve(), timeout_s=15.0)
    res2 = await backend.execute(req, resolved_root=workspace.resolve(), timeout_s=15.0)

    assert version_calls == 1  # cached per exe_path
    assert res1.ok is True and res2.ok is True
    cmd = seen_cmds[0]
    assert "--model" in cmd and cfg.primary_model in cmd
    assert "--output-format" in cmd and cmd[cmd.index("--output-format") + 1] == "json"
    assert "--json-schema" in cmd
    assert Path(cmd[cmd.index("--json-schema") + 1]) == schema_file.resolve()

    # Outside-workspace json_schema_path is jailed and rejected
    bad_req = DelegationRequest(
        prompt="Bad schema",
        workspace_root=workspace,
        output_format="json",
        json_schema_path=outside_schema,
    )
    with pytest.raises(BridgeSafetyError):
        await backend.execute(bad_req, resolved_root=workspace.resolve(), timeout_s=10.0)


async def test_agy_cli_backend_validates_strips_extra_args_and_guards_long_prompts(
    tmp_path: Path,
) -> None:
    """Enforces flag allowlist in execute(), strips extra_args, and guards >24KiB prompts."""
    workspace = tmp_path / "repo"
    workspace.mkdir()
    seen: list[tuple[tuple[str, ...], dict[str, Any]]] = []

    class _StdinProc(_FakeProcess):
        def __init__(self, **kw: Any) -> None:
            super().__init__(**kw)
            self.stdin_received: bytes = b""

        async def communicate(self, input: bytes | None = None) -> tuple[bytes, bytes]:  # noqa: A002
            if input is not None:
                self.stdin_received = input
            return await super().communicate()

    procs: list[_StdinProc] = []

    async def fake_exec(*cmd: str, **kw: Any) -> _StdinProc:
        p = _StdinProc(stdout=b'{"type":"result","summary":"ok"}\n')
        procs.append(p)
        seen.append((cmd, kw))
        return p

    cfg = _make_config(tmp_path)
    backend = AgyCliBackend(
        config=cfg,
        which_fn=lambda _n: "/usr/bin/agy",
        subprocess_exec=fake_exec,
        rss_fn=lambda _pid: 100.0,
    )

    # 1. Direct execute() blocks forbidden flags without needing AntigravityBridge
    for bad_args in (("--mode=auto",), ("--dangerously-skip-permissions",), ("--sandbox=false",)):
        with pytest.raises(BridgeSafetyError):
            await backend.execute(
                DelegationRequest(prompt="Hi", workspace_root=workspace, extra_args=bad_args),
                resolved_root=workspace.resolve(),
                timeout_s=10.0,
            )

    # 2. Extra args are normalized/stripped before exec
    await backend.execute(
        DelegationRequest(
            prompt="Hi",
            workspace_root=workspace,
            extra_args=(" --model ", " gemini-3.8-flash ", " --disable-slash-commands "),
        ),
        resolved_root=workspace.resolve(),
        timeout_s=10.0,
    )
    cmd0, _ = seen[0]
    assert "--model" in cmd0 and "gemini-3.8-flash" in cmd0
    assert "--disable-slash-commands" in cmd0
    assert all(a == a.strip() for a in cmd0)

    # 3. Huge >24 KiB prompt routes safely via stdin stream-json (avoids Windows WinError 206)
    huge_prompt = "X" * 28_000
    await backend.execute(
        DelegationRequest(prompt=huge_prompt, workspace_root=workspace),
        resolved_root=workspace.resolve(),
        timeout_s=10.0,
    )
    cmd1, kw1 = seen[1]
    assert not any(len(arg) > 20_000 for arg in cmd1)
    assert "--input-format" in cmd1 and "stream-json" in cmd1
    assert kw1.get("stdin") == asyncio.subprocess.PIPE
    assert huge_prompt.encode("utf-8") in procs[1].stdin_received


async def test_agy_stream_bounds_summary_events_and_cancels_sibling_pump_on_overflow(
    tmp_path: Path,
) -> None:
    """Bounds multi-MB summary/events in RAM and cancels sibling stderr pump on overflow."""
    workspace = tmp_path / "repo"
    workspace.mkdir()
    cfg = _make_config(tmp_path)

    # 1. 2 MiB JSON summary under 4 MiB wire cap must be bounded on DelegationResult/BackendResult
    huge_json = json.dumps({"type": "result", "summary": "Z" * 2_000_000}).encode("utf-8") + b"\n"
    out_r = _StreamReaderFake([huge_json[i : i + 65536] for i in range(0, len(huge_json), 65536)])
    err_r = _StreamReaderFake([])

    async def big_exec(*_c: str, **_kw: Any) -> _StreamProcess:
        return _StreamProcess(out_r, err_r, pid=7979)

    backend = AgyCliBackend(
        config=cfg,
        which_fn=lambda _n: "/usr/bin/agy",
        subprocess_exec=big_exec,
        rss_fn=lambda _pid: 100.0,
    )
    res_big = await backend.execute(
        DelegationRequest(prompt="Big summary", workspace_root=workspace),
        resolved_root=workspace.resolve(),
        timeout_s=10.0,
    )
    assert len(res_big.summary) <= 262_144
    assert len(str(res_big.events[0].get("summary", ""))) <= 262_144

    # 2. >4 MiB stdout flood must cancel hanging stderr sibling pump via TaskGroup
    flood_chunks = [b"A" * 524_288 for _ in range(10)]
    hang_err = _StreamReaderFake([], hang_forever=True)

    async def overflow_exec(*_c: str, **_kw: Any) -> _StreamProcess:
        return _StreamProcess(_StreamReaderFake(flood_chunks), hang_err, pid=7979)

    backend_overflow = AgyCliBackend(
        config=cfg,
        which_fn=lambda _n: "/usr/bin/agy",
        subprocess_exec=overflow_exec,
        rss_fn=lambda _pid: 100.0,
        kill_fn=lambda _pid: True,
    )
    with pytest.raises(BridgeMemoryBudgetError):
        await backend_overflow.execute(
            DelegationRequest(prompt="Overflow", workspace_root=workspace),
            resolved_root=workspace.resolve(),
            timeout_s=10.0,
        )
    assert hang_err.cancelled is True


async def test_bridge_lock_timeout_race_aclose_order_and_backend_headroom_serialization(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Lock timeout never leaks lock, aclose stops new delegates, and direct executes serialize."""
    workspace = tmp_path / "repo"
    workspace.mkdir()
    cfg = _make_config(tmp_path)
    memory = MemoryStore(data_dir=cfg.data_dir, config_dir=cfg.config_dir, root_dir=tmp_path)
    safety = SafetyGate(memory)

    class _NoopBackend:
        async def execute(
            self,
            request: DelegationRequest,
            *,
            resolved_root: Path,
            timeout_s: float,
        ) -> Any:
            from sushi.bridge.antigravity import BackendExecutionResult

            return BackendExecutionResult(ok=True, exit_code=0, summary="ok", stdout_excerpt="ok")

    bridge = AntigravityBridge(
        config=cfg,
        safety_gate=safety,
        backend=_NoopBackend(),
        git_runner=lambda _c: (0, "", ""),
        lock_timeout_s=0.05,
    )

    # 1. Deterministic lock contention + timeout: lock must not remain wedged after release
    acquiring = asyncio.Event()
    orig_acquire = bridge._lock.acquire

    async def tracked_acquire() -> Any:
        acquiring.set()
        return await orig_acquire()

    monkeypatch.setattr(bridge._lock, "acquire", tracked_acquire)
    await orig_acquire()
    try:
        waiter = asyncio.create_task(
            bridge.delegate(
                DelegationRequest(prompt="Contend", workspace_root=workspace, verify=False)
            )
        )
        await asyncio.wait_for(acquiring.wait(), timeout=5.0)
        with pytest.raises(BridgeBusyError):
            await waiter
    finally:
        bridge._lock.release()
    assert bridge._lock.locked() is False

    # 2. aclose() prevents new spawns cleanly
    await bridge.aclose()
    with pytest.raises(BridgeUnavailableError):
        await bridge.delegate(
            DelegationRequest(prompt="After close", workspace_root=workspace, verify=False)
        )

    # 3. Direct concurrent AgyCliBackend.execute() calls serialize headroom preflight
    in_flight = 0
    max_concurrent = 0

    async def slow_exec(*_c: str, **_kw: Any) -> _FakeProcess:
        nonlocal in_flight, max_concurrent
        in_flight += 1
        max_concurrent = max(max_concurrent, in_flight)
        await asyncio.sleep(0.05)
        in_flight -= 1
        return _FakeProcess(stdout=b'{"type":"result","summary":"ok"}\n')

    serial_backend = AgyCliBackend(
        config=cfg,
        which_fn=lambda _n: "/usr/bin/agy",
        subprocess_exec=slow_exec,
        rss_fn=lambda _pid: 100.0,
    )
    await asyncio.gather(
        serial_backend.execute(
            DelegationRequest(prompt="one", workspace_root=workspace),
            resolved_root=workspace.resolve(),
            timeout_s=5.0,
        ),
        serial_backend.execute(
            DelegationRequest(prompt="two", workspace_root=workspace),
            resolved_root=workspace.resolve(),
            timeout_s=5.0,
        ),
    )
    assert max_concurrent == 1

    safety.close()
    memory.close()


async def test_bridge_resumes_conversation_with_tail_logs_extracts_usage_and_trips_3_strike(
    tmp_path: Path,
) -> None:
    """Resumes via --conversation, extracts token usage, and isolates dirty state on 3-strike."""
    from sushi.bridge import TokenUsage

    workspace = tmp_path / "repo"
    (workspace / "src").mkdir(parents=True)
    target_file = workspace / "src" / "mod.py"
    target_file.write_bytes(b"def val() -> int:\n    return 1\n")

    cfg = _make_config(tmp_path)
    memory = MemoryStore(data_dir=cfg.data_dir, config_dir=cfg.config_dir, root_dir=tmp_path)
    safety = SafetyGate(memory)

    seen_cmds: list[tuple[str, ...]] = []
    call_idx = 0

    async def fake_exec(*cmd: str, **_kw: Any) -> _FakeProcess:
        nonlocal call_idx
        call_idx += 1
        seen_cmds.append(cmd)
        if call_idx == 1:
            # Attempt 1 emits conversation_id, token usage, and exits 1 with 70-line stderr
            err_lines = "\n".join(f"err_line_{i}" for i in range(1, 71)).encode("utf-8")
            out = (
                json.dumps({"type": "init", "conversation_id": "conv-abc-123"})
                + "\n"
                + json.dumps(
                    {
                        "type": "result",
                        "summary": "Tests failed",
                        "usage": {
                            "input_tokens": 120,
                            "output_tokens": 45,
                            "thinking_tokens": 300,
                            "cache_read_tokens": 80,
                        },
                    }
                )
                + "\n"
            ).encode("utf-8")
            return _FakeProcess(returncode=1, stdout=out, stderr=err_lines)

        # Attempts 2 and 3 edit file cleanly, pass exit 0, but Critic keeps failing -> 3-strike stop
        target_file.write_bytes(b"def val() -> int:\n    return 2\n")
        out = json.dumps(
            {
                "type": "result",
                "session_id": "conv-abc-123",
                "summary": "Edited mod.py",
                "usage": {
                    "input_tokens": 200,
                    "output_tokens": 60,
                    "thinking_tokens": 150,
                    "cache_read_tokens": 100,
                },
            }
        ).encode("utf-8")
        return _FakeProcess(returncode=0, stdout=out, stderr=b"")

    async def fail_critic(_req: httpx.Request) -> httpx.Response:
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
                                    "discrepancies": ["Still missing edge-case test"],
                                    "retry_hint": "Add regression test",
                                }
                            )
                        }
                    }
                ]
            },
        )

    git_calls: list[list[str]] = []
    dirty_after_edit = False

    def fake_git(cmd: list[str]) -> tuple[int, str, str]:
        nonlocal dirty_after_edit
        git_calls.append(cmd)
        if "status" in cmd:
            return (0, " M src/mod.py\n" if dirty_after_edit else "", "")
        if "diff" in cmd:
            return (0, " src/mod.py | 2 +-\n 1 file changed", "")
        if "stash" in cmd:
            dirty_after_edit = False
            return (0, "Saved working directory and index state", "")
        return (0, "", "")

    # Wrap fake_exec so Attempt 2+ marks dirty_after_edit=True
    async def tracked_exec(*cmd: str, **kw: Any) -> _FakeProcess:
        nonlocal dirty_after_edit
        proc = await fake_exec(*cmd, **kw)
        if call_idx >= 2:
            dirty_after_edit = True
        return proc

    client = httpx.AsyncClient(transport=httpx.MockTransport(fail_critic))
    router = LLMRouter(cfg, client=client)
    pipeline = VerificationPipeline(config=cfg, memory=memory, router=router)
    backend = AgyCliBackend(
        config=cfg,
        which_fn=lambda _n: "/usr/bin/agy",
        subprocess_exec=tracked_exec,
        rss_fn=lambda _pid: 100.0,
    )
    bridge = AntigravityBridge(
        config=cfg,
        safety_gate=safety,
        backend=backend,
        verification_pipeline=pipeline,
        git_runner=fake_git,
    )

    try:
        res = await bridge.delegate(
            DelegationRequest(
                prompt="Fix mod.py",
                workspace_root=workspace,
                mode=DelegationMode.ACCEPT_EDITS,
                target_paths=(Path("src/mod.py"),),
                verify=True,
            )
        )
        assert res.ok is False
        assert res.verification is not None
        assert res.verification.attempts_used == 3
        assert res.verification.status == VerificationStatus.CIRCUIT_OPEN
        assert res.conversation_id == "conv-abc-123"
        assert isinstance(res.token_usage, TokenUsage)
        assert res.token_usage.thinking_tokens == 150
        assert res.token_usage.cache_read_tokens == 100
        # Attempt 2 & 3 resumed via --conversation conv-abc-123 and included tail log lines
        assert len(seen_cmds) == 3
        assert "--conversation" not in seen_cmds[0]
        assert "--conversation" in seen_cmds[1] and "conv-abc-123" in seen_cmds[1]
        assert "--conversation" in seen_cmds[2] and "conv-abc-123" in seen_cmds[2]
        p2 = next(a for a in seen_cmds[1] if a.startswith("-p="))
        assert "err_line_70" in p2
        assert "err_line_1\n" not in p2  # head lines truncated, tail 40-60 kept
        # 3-strike stop isolated newly dirtied state via git stash
        assert any("stash" in c for c in git_calls)
        assert "src/mod.py" in res.isolated_dirty_paths
    finally:
        await client.aclose()
        safety.close()
        memory.close()


async def test_antigravity_backend_protocol_supports_sdk_dropin_and_no_runtime_asserts(
    tmp_path: Path,
) -> None:
    """AntigravityBackend supports future AgySdkBackend with safety_tier/aclose without asserts."""
    from sushi.bridge import BackendExecutionResult, TokenUsage, create_antigravity_backend

    workspace = tmp_path / "repo"
    workspace.mkdir()
    cfg = _make_config(tmp_path)
    memory = MemoryStore(data_dir=cfg.data_dir, config_dir=cfg.config_dir, root_dir=tmp_path)
    safety = SafetyGate(memory)

    # 1. Factory returns AgyCliBackend by default (zero extra dependencies)
    default_backend = create_antigravity_backend(cfg)
    assert isinstance(default_backend, AgyCliBackend)

    # 2. Fake AgySdkBackend accepts safety_tier + pre_tool_hook + aclose
    seen_tiers: list[SafetyTier] = []

    class _FakeSdkBackend:
        def __init__(self) -> None:
            self.closed = False

        async def execute(
            self,
            request: DelegationRequest,
            *,
            resolved_root: Path,
            timeout_s: float,
            safety_tier: SafetyTier = SafetyTier.GREEN,
        ) -> BackendExecutionResult:
            seen_tiers.append(safety_tier)
            return BackendExecutionResult(
                ok=True,
                exit_code=0,
                summary="SDK ok",
                conversation_id="sdk-conv-1",
                token_usage=TokenUsage(input_tokens=10, output_tokens=20, thinking_tokens=5),
            )

        async def aclose(self) -> None:
            self.closed = True

    sdk_backend = _FakeSdkBackend()
    bridge = AntigravityBridge(
        config=cfg,
        safety_gate=safety,
        backend=sdk_backend,
        git_runner=lambda _c: (0, "", ""),
    )
    res = await bridge.delegate(
        DelegationRequest(
            prompt="Inspect via SDK",
            workspace_root=workspace,
            mode=DelegationMode.PLAN,
            verify=False,
        )
    )
    assert res.ok is True
    assert res.conversation_id == "sdk-conv-1"
    assert res.token_usage == TokenUsage(input_tokens=10, output_tokens=20, thinking_tokens=5)
    assert seen_tiers == [SafetyTier.GREEN]
    await bridge.aclose()
    assert sdk_backend.closed is True

    safety.close()
    memory.close()


async def test_agy_cli_backend_rejects_invalid_auth_mode_and_redacts_events(
    tmp_path: Path,
) -> None:
    """Invalid SUSHI_AGY_AUTH_MODE fails closed; GEMINI_API_KEY is redacted in events."""
    from sushi.bridge import BridgeAuthError

    workspace = tmp_path / "repo"
    workspace.mkdir()
    secret_key = "gem-secret-event-987654"

    bad_cfg = _make_config(tmp_path, agy_auth_mode="oauth", gemini_api_key=secret_key)

    async def fail_if_spawned(*_cmd: str, **_kw: Any) -> _FakeProcess:
        raise AssertionError("Must fail closed before spawning subprocess")

    bad_backend = AgyCliBackend(
        config=bad_cfg,
        which_fn=lambda _n: "/usr/bin/agy",
        subprocess_exec=fail_if_spawned,
        rss_fn=lambda _pid: 100.0,
    )
    with pytest.raises(BridgeAuthError):
        await bad_backend.execute(
            DelegationRequest(prompt="Plan", workspace_root=workspace),
            resolved_root=workspace.resolve(),
            timeout_s=5.0,
        )

    ndjson = (
        json.dumps(
            {
                "type": "result",
                "summary": f"Used key {secret_key}",
                "meta": {"nested": [f"Bearer {secret_key}"]},
            }
        ).encode("utf-8")
        + b"\n"
    )

    async def leak_exec(*_cmd: str, **_kw: Any) -> _FakeProcess:
        return _FakeProcess(returncode=0, stdout=ndjson, stderr=b"")

    good_cfg = _make_config(tmp_path, gemini_api_key=secret_key)
    backend = AgyCliBackend(
        config=good_cfg,
        which_fn=lambda _n: "/usr/bin/agy",
        subprocess_exec=leak_exec,
        rss_fn=lambda _pid: 100.0,
    )
    res = await backend.execute(
        DelegationRequest(prompt="Plan", workspace_root=workspace),
        resolved_root=workspace.resolve(),
        timeout_s=5.0,
    )
    assert secret_key not in res.summary
    assert secret_key not in json.dumps(res.events)
    assert "[REDACTED]" in json.dumps(res.events)


async def test_agy_cli_backend_plain_stdout_denial_usage_metadata_and_wedged_stdin_timeout(
    tmp_path: Path,
) -> None:
    """Catches plain stdout soft-denials, merges usageMetadata, and bounds stdin.drain()."""
    from sushi.bridge import TokenUsage

    workspace = tmp_path / "repo"
    workspace.mkdir()
    cfg = _make_config(tmp_path)

    # 1. Plain-text stdout soft-denial on exit_code=0 (streamed and non-streamed)
    async def plain_denial_exec(*_c: str, **_kw: Any) -> _StreamProcess:
        return _StreamProcess(
            [b"Permission denied: tool edit_file blocked\n"], pid=3131
        )

    denial_backend = AgyCliBackend(
        config=cfg,
        which_fn=lambda _n: "/usr/bin/agy",
        subprocess_exec=plain_denial_exec,
        rss_fn=lambda _pid: 100.0,
    )
    res_plain = await denial_backend.execute(
        DelegationRequest(prompt="Edit", workspace_root=workspace),
        resolved_root=workspace.resolve(),
        timeout_s=5.0,
    )
    assert res_plain.ok is False
    assert res_plain.error_code == "BRIDGE_SOFT_DENIAL"

    # 1b. Structured status="permission_denied" event on exit_code=0 -> BRIDGE_SOFT_DENIAL
    async def status_denial_exec(*_c: str, **_kw: Any) -> _FakeProcess:
        payload = json.dumps({"status": "permission_denied", "message": "Access denied"}).encode()
        return _FakeProcess(returncode=0, stdout=payload + b"\n")

    status_backend = AgyCliBackend(
        config=cfg,
        which_fn=lambda _n: "/usr/bin/agy",
        subprocess_exec=status_denial_exec,
        rss_fn=lambda _pid: 100.0,
    )
    res_status = await status_backend.execute(
        DelegationRequest(prompt="Edit", workspace_root=workspace),
        resolved_root=workspace.resolve(),
        timeout_s=5.0,
    )
    assert res_status.ok is False
    assert res_status.error_code == "BRIDGE_SOFT_DENIAL"

    # 2. Gemini usageMetadata (camelCase) + multi-event merge
    ev1 = json.dumps(
        {
            "type": "message_start",
            "usageMetadata": {"promptTokenCount": 400, "cachedContentTokenCount": 250},
        }
    )
    ev2 = json.dumps(
        {
            "type": "result",
            "summary": "Done",
            "usageMetadata": {"candidatesTokenCount": 75, "thoughtsTokenCount": 40},
        }
    )
    multi_out = f"{ev1}\n{ev2}\n".encode()

    async def usage_exec(*_c: str, **_kw: Any) -> _FakeProcess:
        return _FakeProcess(returncode=0, stdout=multi_out)

    usage_backend = AgyCliBackend(
        config=cfg,
        which_fn=lambda _n: "/usr/bin/agy",
        subprocess_exec=usage_exec,
        rss_fn=lambda _pid: 100.0,
    )
    res_usage = await usage_backend.execute(
        DelegationRequest(prompt="Plan", workspace_root=workspace),
        resolved_root=workspace.resolve(),
        timeout_s=5.0,
    )
    assert res_usage.token_usage == TokenUsage(
        input_tokens=400,
        output_tokens=75,
        thinking_tokens=40,
        cache_read_tokens=250,
    )

    # 3. Large >20KB prompt where stdin.drain() wedges MUST timeout and kill_proc_tree
    killed: list[int] = []

    class _WedgedStdin:
        def write(self, _data: bytes) -> None:
            return None

        async def drain(self) -> None:
            await asyncio.sleep(5.0)

        def close(self) -> None:
            return None

    async def wedged_exec(*_c: str, **_kw: Any) -> _StreamProcess:
        return _StreamProcess([], pid=4545, stdin=_WedgedStdin())

    wedged_backend = AgyCliBackend(
        config=cfg,
        which_fn=lambda _n: "/usr/bin/agy",
        subprocess_exec=wedged_exec,
        rss_fn=lambda _pid: 100.0,
        kill_fn=lambda pid: killed.append(pid) or True,
    )
    with pytest.raises(BridgeTimeoutError):
        await wedged_backend.execute(
            DelegationRequest(prompt="X" * 25_000, workspace_root=workspace, timeout_s=0.05),
            resolved_root=workspace.resolve(),
            timeout_s=0.05,
        )
    assert 4545 in killed


async def test_agy_cli_backend_handles_stdin_oserror_on_early_exit_and_oversized_json_retry(
    tmp_path: Path,
) -> None:
    """Pipe OSError on drain keeps stderr denial; oversized repair switches format."""
    from unittest.mock import MagicMock

    from sushi.bridge.antigravity import _MAX_CLI_PROMPT_CHARS
    from sushi.verification.pipeline import VerificationPipeline

    workspace = tmp_path / "repo"
    workspace.mkdir()
    cfg = _make_config(tmp_path)

    closed = False

    class _BrokenPipeStdin:
        def write(self, _data: bytes) -> None:
            return None

        async def drain(self) -> None:
            raise OSError(22, "Invalid argument")

        def close(self) -> None:
            nonlocal closed
            closed = True

    async def pipe_oserr_exec(*_c: str, **_kw: Any) -> _StreamProcess:
        return _StreamProcess(
            [],
            [b"Error: permission denied for tool\n"],
            pid=4646,
            returncode=0,
            stdin=_BrokenPipeStdin(),
        )

    pipe_backend = AgyCliBackend(
        config=cfg,
        which_fn=lambda _n: "/usr/bin/agy",
        subprocess_exec=pipe_oserr_exec,
        rss_fn=lambda _pid: 100.0,
    )
    res_pipe = await pipe_backend.execute(
        DelegationRequest(
            prompt="Y" * (_MAX_CLI_PROMPT_CHARS + 50),
            workspace_root=workspace,
            output_format="stream-json",
        ),
        resolved_root=workspace.resolve(),
        timeout_s=5.0,
    )
    assert closed is True
    assert res_pipe.ok is False
    assert res_pipe.error_code == "BRIDGE_SOFT_DENIAL"

    # 2. Repair prompt > 20KB without conversation_id when initial request used output_format="json"
    observed_formats: list[str] = []

    class _RetryProc(_FakeProcess):
        pass

    async def retry_json_exec(*cmd: str, **_kw: Any) -> _RetryProc:
        if "--output-format" in cmd:
            observed_formats.append(cmd[cmd.index("--output-format") + 1])
        payload = json.dumps({"summary": "attempted fix"}).encode()
        return _RetryProc(returncode=0, stdout=payload + b"\n")

    retry_backend = AgyCliBackend(
        config=cfg,
        which_fn=lambda _n: "/usr/bin/agy",
        subprocess_exec=retry_json_exec,
        rss_fn=lambda _pid: 100.0,
    )
    mem = MagicMock()
    gate = SafetyGate(mem)
    pipe = VerificationPipeline(config=cfg, memory=mem, router=MagicMock())
    bridge = AntigravityBridge(
        config=cfg,
        safety_gate=gate,
        backend=retry_backend,
        verification_pipeline=pipe,
    )
    big_prompt = "Fix bug " + ("Z" * (_MAX_CLI_PROMPT_CHARS - 50))
    req = DelegationRequest(
        prompt=big_prompt,
        workspace_root=workspace,
        mode=DelegationMode.ACCEPT_EDITS,
        target_paths=(workspace / "missing.py",),
        output_format="json",
        verify=True,
        goal="create missing.py",
    )
    res_retry = await bridge._execute_locked(
        request=req,
        resolved_root=workspace.resolve(),
        resolved_targets=(workspace / "missing.py",),
        safety_tier=SafetyTier.YELLOW,
        pre_git_status="",
        pre_dirty_paths=(),
        is_git_repo=False,
        timeout_s=10.0,
        started=0.0,
    )
    assert res_retry.ok is False
    assert res_retry.error_code == "VERIFICATION_CIRCUIT_OPEN"
    assert observed_formats[0] == "json"
    assert "stream-json" in observed_formats[1:]


async def test_agy_cli_backend_preflight_cancel_kills_proc_and_nested_tool_result_denials(
    tmp_path: Path,
) -> None:
    """F-04/F-06/F-14: Preflight cancel kills tree; nested tool_result denials fail."""
    workspace = tmp_path / "repo"
    workspace.mkdir()
    cfg = _make_config(tmp_path)

    # 1. Cancellation during agy --version preflight MUST kill proc tree (F-04)
    preflight_entered = asyncio.Event()
    killed_preflight: list[int] = []

    class _HangVersionProc(_FakeProcess):
        async def communicate(self) -> tuple[bytes, bytes]:
            preflight_entered.set()
            await asyncio.sleep(5.0)
            return (b"", b"")

    async def hang_version_exec(*_c: str, **_kw: Any) -> _HangVersionProc:
        return _HangVersionProc(pid=6161)

    backend_v = AgyCliBackend(
        config=cfg,
        which_fn=lambda _n: "/usr/bin/agy",
        version_exec=hang_version_exec,
        rss_fn=lambda _pid: 100.0,
        kill_fn=lambda pid: killed_preflight.append(pid) or True,
    )
    t = asyncio.create_task(
        backend_v.execute(
            DelegationRequest(prompt="Plan", workspace_root=workspace),
            resolved_root=workspace.resolve(),
            timeout_s=5.0,
        )
    )
    await asyncio.wait_for(preflight_entered.wait(), timeout=2.0)
    t.cancel()
    with pytest.raises(asyncio.CancelledError):
        await t
    assert 6161 in killed_preflight
    assert len(backend_v._active_procs) == 0

    # 2. Nested tool_result denial & JSON result.error without is_error=true (F-06)
    nested_stream = (
        json.dumps(
            {
                "type": "user",
                "message": {
                    "content": [
                        {
                            "type": "tool_result",
                            "is_error": True,
                            "content": "Permission denied: blocked by sandbox",
                        }
                    ]
                },
            }
        ).encode("utf-8")
        + b"\n"
    )

    async def nested_exec(*_c: str, **_kw: Any) -> _FakeProcess:
        return _FakeProcess(returncode=0, stdout=nested_stream)

    b_nested = AgyCliBackend(
        config=cfg,
        which_fn=lambda _n: "/usr/bin/agy",
        subprocess_exec=nested_exec,
        rss_fn=lambda _pid: 100.0,
    )
    res_nested = await b_nested.execute(
        DelegationRequest(prompt="Edit", workspace_root=workspace, output_format="stream-json"),
        resolved_root=workspace.resolve(),
        timeout_s=5.0,
    )
    assert res_nested.ok is False
    assert res_nested.error_code == "BRIDGE_SOFT_DENIAL"

    json_err = json.dumps(
        {
            "type": "result",
            "subtype": "error_during_execution",
            "error": "Tool write_file requires user approval",
        }
    ).encode("utf-8")

    async def json_err_exec(*_c: str, **_kw: Any) -> _FakeProcess:
        return _FakeProcess(returncode=0, stdout=json_err)

    b_json = AgyCliBackend(
        config=cfg,
        which_fn=lambda _n: "/usr/bin/agy",
        subprocess_exec=json_err_exec,
        rss_fn=lambda _pid: 100.0,
    )
    res_json = await b_json.execute(
        DelegationRequest(prompt="Edit", workspace_root=workspace, output_format="json"),
        resolved_root=workspace.resolve(),
        timeout_s=5.0,
    )
    assert res_json.ok is False
    assert res_json.error_code == "BRIDGE_SOFT_DENIAL"

    # 3. Cancellation during main execution calls kill_fn exactly once (F-14)
    exec_entered = asyncio.Event()
    kill_calls: list[int] = []

    class _CancelProc(_FakeProcess):
        async def communicate(self) -> tuple[bytes, bytes]:
            exec_entered.set()
            await asyncio.sleep(5.0)
            return (b"", b"")

    async def cancel_exec(*_c: str, **_kw: Any) -> _CancelProc:
        return _CancelProc(pid=7272)

    b_cancel = AgyCliBackend(
        config=cfg,
        which_fn=lambda _n: "/usr/bin/agy",
        subprocess_exec=cancel_exec,
        rss_fn=lambda _pid: 100.0,
        kill_fn=lambda pid: kill_calls.append(pid) or True,
    )
    task = asyncio.create_task(
        b_cancel.execute(
            DelegationRequest(prompt="Run", workspace_root=workspace),
            resolved_root=workspace.resolve(),
            timeout_s=5.0,
        )
    )
    await asyncio.wait_for(exec_entered.wait(), timeout=2.0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert kill_calls == [7272]


