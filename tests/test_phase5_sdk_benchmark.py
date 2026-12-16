"""Red-first TDD tests for Phase 5 Slice 3: Opt-In AgySdkBackend & RSS Benchmark Gate."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from sushi.body.safety import SafetyGate, SafetyTier
from sushi.bridge import (
    AgyCliBackend,
    AntigravityBridge,
    BridgeAuthError,
    BridgeSafetyError,
    BridgeTimeoutError,
    BridgeUnavailableError,
    DelegationMode,
    DelegationRequest,
    create_antigravity_backend,
)
from sushi.core.config import BannedModelError, ConfigError, SushiConfig, load_config
from sushi.core.memory import MemoryStore

REPO_ROOT = Path(__file__).resolve().parent.parent


def _make_config(tmp_path: Path, **overrides: object) -> SushiConfig:
    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("# SOUL\nYou are Sushi.", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("# USER\nName: Tester\n", encoding="utf-8")
    defaults: dict[str, object] = {
        "app_secret": "sdk-test-secret",
        "gemini_api_key": "AIzaSySdkTestSecretKey123456",
        "groq_api_key": "gsk_sdktestsecret123456",
        "ntfy_topic": "sushi-sdk-alerts",
        "data_dir": data_dir,
        "config_dir": cfg_dir,
    }
    defaults.update(overrides)
    return SushiConfig(**defaults)  # type: ignore[arg-type]


def _make_fake_sdk_module(
    *,
    response_text: str = "SDK completed analysis",
    conversation_id: str = "sdk-conv-42",
    tool_calls_to_fire: list[dict[str, Any]] | None = None,
    delay_s: float = 0.0,
) -> tuple[ModuleType, dict[str, Any]]:
    state: dict[str, Any] = {
        "configs": [],
        "hook_decisions": [],
        "closed": 0,
        "chat_prompts": [],
    }

    sdk_mod = ModuleType("google.antigravity")
    hooks_mod = ModuleType("google.antigravity.hooks")
    types_mod = ModuleType("google.antigravity.types")

    class _HookResult:
        def __init__(self, *, allow: bool, message: str = "") -> None:
            self.allow = allow
            self.message = message

    class _ToolCall:
        def __init__(
            self,
            *,
            name: str,
            args: dict[str, Any],
            canonical_path: str | None = None,
        ) -> None:
            self.name = name
            self.args = args
            self.canonical_path = canonical_path
            self.id = "call-1"
            self.step_id = "step-1"
            self.server_name = None

    class _HooksDecorator:
        @staticmethod
        def pre_tool_call_decide(fn: Any) -> Any:
            return fn

    class _LocalAgentConfig:
        def __init__(self, **kwargs: Any) -> None:
            self.kwargs = kwargs
            state["configs"].append(kwargs)

    class _Response:
        def __init__(self, text_val: str) -> None:
            self._text = text_val
            self.usage = {
                "input_tokens": 120,
                "output_tokens": 45,
                "thinking_tokens": 10,
                "cache_read_tokens": 30,
            }

        async def text(self) -> str:
            return self._text

    class _Agent:
        def __init__(self, config: _LocalAgentConfig) -> None:
            self.config = config
            self.conversation_id = conversation_id

        async def __aenter__(self) -> _Agent:
            return self

        async def __aexit__(self, *_args: object) -> None:
            state["closed"] += 1

        async def aclose(self) -> None:
            state["closed"] += 1

        async def chat(self, prompt: str) -> _Response:
            state["chat_prompts"].append(prompt)
            if delay_s > 0:
                await asyncio.sleep(delay_s)
            hooks_list = self.config.kwargs.get("hooks", [])
            for tc_spec in tool_calls_to_fire or []:
                tc = _ToolCall(
                    name=tc_spec["name"],
                    args=tc_spec.get("args", {}),
                    canonical_path=tc_spec.get("canonical_path"),
                )
                for hook in hooks_list:
                    decision = await hook(tc)
                    state["hook_decisions"].append((tc.name, decision.allow, decision.message))
            return _Response(response_text)

    types_mod.HookResult = _HookResult  # type: ignore[attr-defined]
    types_mod.ToolCall = _ToolCall  # type: ignore[attr-defined]
    hooks_mod.hooks = _HooksDecorator  # type: ignore[attr-defined]
    sdk_mod.Agent = _Agent  # type: ignore[attr-defined]
    sdk_mod.LocalAgentConfig = _LocalAgentConfig  # type: ignore[attr-defined]
    sdk_mod.types = types_mod  # type: ignore[attr-defined]
    sdk_mod.hooks = hooks_mod  # type: ignore[attr-defined]
    return sdk_mod, state


def test_pyproject_env_example_and_config_agy_backend_selection(tmp_path: Path) -> None:
    """google-antigravity stays optional extra; SUSHI_AGY_BACKEND defaults to cli."""
    pyproject_text = (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert "agy-sdk" in pyproject_text
    assert "google-antigravity>=0.1.24" in pyproject_text
    deps_section = pyproject_text.split("[project.optional-dependencies]", 1)[0]
    assert "google-antigravity" not in deps_section

    env_example = (REPO_ROOT / ".env.example").read_text(encoding="utf-8")
    assert "SUSHI_AGY_BACKEND=cli" in env_example
    assert "SUSHI_BATCH_TIMEOUT_S=900" in env_example

    cfg_default = load_config(env_file=None, environ={})
    assert cfg_default.agy_backend == "cli"
    assert isinstance(create_antigravity_backend(cfg_default), AgyCliBackend)

    cfg_sdk = load_config(env_file=None, environ={"SUSHI_AGY_BACKEND": "SDK"})
    assert cfg_sdk.agy_backend == "sdk"

    with pytest.raises(ConfigError, match="SUSHI_AGY_BACKEND"):
        load_config(env_file=None, environ={"SUSHI_AGY_BACKEND": "grpc"})

    # Requesting sdk without google-antigravity installed fails with BridgeUnavailableError
    with pytest.raises(BridgeUnavailableError, match="google-antigravity"):
        create_antigravity_backend(_make_config(tmp_path, agy_backend="sdk"))


async def test_agy_sdk_backend_auth_save_dir_redaction_and_pre_tool_jail(tmp_path: Path) -> None:
    """AgySdkBackend enforces api_key auth, data_dir save_dir, and canonical pre-tool jail."""
    from sushi.bridge import AgySdkBackend

    workspace = tmp_path / "repo"
    (workspace / "src").mkdir(parents=True)
    (workspace / "src" / "ok.py").write_text("X = 1\n", encoding="utf-8")
    outside = tmp_path / "outside.txt"
    outside.write_text("secret", encoding="utf-8")

    # 1. Fail closed without GEMINI_API_KEY under api_key mode
    no_key_cfg = _make_config(tmp_path, gemini_api_key="", agy_backend="sdk")
    sdk_mod, _ = _make_fake_sdk_module()
    no_key_backend = AgySdkBackend(no_key_cfg, sdk_loader=lambda: sdk_mod)
    with pytest.raises(BridgeAuthError, match="GEMINI_API_KEY"):
        await no_key_backend.execute(
            DelegationRequest(prompt="Inspect", workspace_root=workspace),
            resolved_root=workspace.resolve(),
            timeout_s=10.0,
        )

    # 2. Reject banned model
    bad_model_cfg = _make_config(tmp_path, agy_model="gemini-2.0-flash", agy_backend="sdk")
    with pytest.raises(BannedModelError):
        bad_model_cfg.validate()

    # 3. Valid execution sets save_dir under data_dir/agy_sdk_sessions & redacts secrets
    cfg = _make_config(tmp_path, agy_backend="sdk")
    mem = MemoryStore(data_dir=cfg.data_dir, config_dir=cfg.config_dir, root_dir=tmp_path)
    gate = SafetyGate(mem)
    try:
        leaked_mod, state = _make_fake_sdk_module(
            response_text=f"Done with {cfg.gemini_api_key}",
            tool_calls_to_fire=[
                {
                    "name": "view_file",
                    "args": {"AbsolutePath": str((workspace / "src" / "ok.py").resolve())},
                    "canonical_path": str((workspace / "src" / "ok.py").resolve()),
                }
            ],
        )
        backend = AgySdkBackend(
            cfg,
            safety_gate=gate,
            sdk_loader=lambda: leaked_mod,
            rss_fn=lambda _pid: 120.0,
        )
        res = await backend.execute(
            DelegationRequest(
                prompt="Read src/ok.py",
                workspace_root=workspace,
                mode=DelegationMode.PLAN,
            ),
            resolved_root=workspace.resolve(),
            timeout_s=10.0,
            safety_tier=SafetyTier.GREEN,
        )
        assert res.ok is True
        assert res.exit_code == 0
        assert cfg.gemini_api_key not in res.summary
        assert res.conversation_id == "sdk-conv-42"
        assert res.token_usage is not None
        assert res.token_usage.input_tokens == 120

        saved_cfg = state["configs"][0]
        expected_sessions_dir = (cfg.data_dir / "agy_sdk_sessions").resolve()
        assert Path(saved_cfg["save_dir"]).resolve() == expected_sessions_dir
        assert saved_cfg["api_key"] == cfg.gemini_api_key
        assert state["hook_decisions"] == [("view_file", True, "")]

        # 4. Pre-tool hook blocks escape outside workspace, protected .env, and run_command
        escape_mod, escape_state = _make_fake_sdk_module(
            tool_calls_to_fire=[
                {
                    "name": "view_file",
                    "args": {"AbsolutePath": str(outside.resolve())},
                    "canonical_path": str(outside.resolve()),
                },
                {
                    "name": "edit_file",
                    "args": {"TargetFile": ".env"},
                },
                {
                    "name": "run_command",
                    "args": {"CommandLine": "whoami"},
                },
            ]
        )
        escape_backend = AgySdkBackend(
            cfg,
            safety_gate=gate,
            sdk_loader=lambda: escape_mod,
            rss_fn=lambda _pid: 120.0,
        )
        denied_res = await escape_backend.execute(
            DelegationRequest(
                prompt="Edit workspace",
                workspace_root=workspace,
                mode=DelegationMode.ACCEPT_EDITS,
            ),
            resolved_root=workspace.resolve(),
            timeout_s=10.0,
            safety_tier=SafetyTier.YELLOW,
        )
        assert denied_res.ok is False
        assert denied_res.error_code == "BRIDGE_SOFT_DENIAL"
        assert len(denied_res.soft_denials) == 3
        assert all(allow is False for _, allow, _ in escape_state["hook_decisions"])
    finally:
        gate.close()
        mem.close()


async def test_agy_sdk_backend_timeout_aclose_and_bridge_integration(tmp_path: Path) -> None:
    """AgySdkBackend cleans up deterministically on timeout and via AntigravityBridge.aclose()."""
    from sushi.bridge import AgySdkBackend

    workspace = tmp_path / "repo"
    workspace.mkdir()
    cfg = _make_config(tmp_path, agy_backend="sdk")
    mem = MemoryStore(data_dir=cfg.data_dir, config_dir=cfg.config_dir, root_dir=tmp_path)
    gate = SafetyGate(mem)
    try:
        slow_mod, slow_state = _make_fake_sdk_module(delay_s=2.0)
        backend = AgySdkBackend(
            cfg,
            safety_gate=gate,
            sdk_loader=lambda: slow_mod,
            rss_fn=lambda _pid: 120.0,
        )
        with pytest.raises(BridgeTimeoutError):
            await backend.execute(
                DelegationRequest(prompt="Slow op", workspace_root=workspace),
                resolved_root=workspace.resolve(),
                timeout_s=0.05,
            )
        assert slow_state["closed"] >= 1

        ok_mod, ok_state = _make_fake_sdk_module(response_text="ok")
        sdk_backend = AgySdkBackend(
            cfg,
            safety_gate=gate,
            sdk_loader=lambda: ok_mod,
            rss_fn=lambda _pid: 120.0,
        )
        bridge = AntigravityBridge(
            config=cfg,
            safety_gate=gate,
            backend=sdk_backend,
            git_runner=lambda _c: (0, "", ""),
        )
        res = await bridge.delegate(
            DelegationRequest(
                prompt="Plan",
                workspace_root=workspace,
                mode=DelegationMode.PLAN,
                verify=False,
            )
        )
        assert res.ok is True
        await bridge.aclose()
        assert ok_state["closed"] >= 1

        # Reject NUL bytes & forbidden flags just like AgyCliBackend
        with pytest.raises(BridgeSafetyError):
            await sdk_backend.execute(
                DelegationRequest(
                    prompt="Bad",
                    workspace_root=workspace,
                    extra_args=("--mode", "auto"),
                ),
                resolved_root=workspace.resolve(),
                timeout_s=5.0,
            )
    finally:
        gate.close()
        mem.close()


def test_benchmark_agy_sdk_enforces_1024mb_and_idle_delta_gate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """benchmark_agy_sdk.py raises SDK_RSS_GATE_FAILED on >1024 MiB or unjustified idle delta."""
    from sushi.bridge import SdkRssGateError

    script = REPO_ROOT / "scripts" / "benchmark_agy_sdk.py"
    assert script.is_file(), "scripts/benchmark_agy_sdk.py does not exist"
    spec = importlib.util.spec_from_file_location("benchmark_agy_sdk", script)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, "benchmark_agy_sdk", mod)
    spec.loader.exec_module(mod)

    # 1. Over 1024 MiB live RSS -> raises SdkRssGateError (SDK_RSS_GATE_FAILED) & locks CLI
    with pytest.raises(SdkRssGateError, match="SDK_RSS_GATE_FAILED"):
        mod.evaluate_sdk_rss_gate(
            cli_idle_rss_mb=0.0,
            cli_peak_rss_mb=72.0,
            sdk_idle_delta_mb=12.0,
            sdk_peak_rss_mb=1030.5,
            sdk_cleanup_ok=True,
            raise_on_fail=True,
        )

    # 2. Unjustified idle delta (> 20 MB) -> raises SdkRssGateError & locks CLI default
    report_fail = mod.evaluate_sdk_rss_gate(
        cli_idle_rss_mb=0.0,
        cli_peak_rss_mb=72.0,
        sdk_idle_delta_mb=45.0,
        sdk_peak_rss_mb=210.0,
        sdk_cleanup_ok=True,
        raise_on_fail=False,
    )
    assert report_fail.passed is False
    assert report_fail.error_code == "SDK_RSS_GATE_FAILED"
    assert report_fail.default_backend == "cli"

    # 3. Within <= 384 MB and <= 20 MB idle delta + clean -> passes
    report_ok = mod.evaluate_sdk_rss_gate(
        cli_idle_rss_mb=0.0,
        cli_peak_rss_mb=72.0,
        sdk_idle_delta_mb=10.0,
        sdk_peak_rss_mb=150.0,
        sdk_cleanup_ok=True,
        raise_on_fail=False,
    )
    assert report_ok.passed is True
    assert report_ok.error_code is None

    # 4. CLI invocation emits structured JSON locking cli when [agy-sdk] is absent,
    #    and exits non-zero with SDK_RSS_GATE_FAILED when simulated RSS breaches 1024 MiB
    ok_proc = subprocess.run(
        [sys.executable, str(script), "--json"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        shell=False,
        check=False,
    )
    assert ok_proc.returncode == 0, ok_proc.stderr
    payload = json.loads(ok_proc.stdout)
    assert payload["default_backend"] == "cli"
    assert payload["sdk_installed"] is False
    assert payload["cli_idle_rss_mb"] == 0.0

    fail_proc = subprocess.run(
        [
            sys.executable,
            str(script),
            "--json",
            "--simulate-sdk-peak-mb",
            "1050.0",
            "--simulate-sdk-idle-delta-mb",
            "35.0",
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        shell=False,
        check=False,
    )
    assert fail_proc.returncode != 0
    assert "SDK_RSS_GATE_FAILED" in (fail_proc.stdout + fail_proc.stderr)
    fail_payload = json.loads(fail_proc.stdout)
    assert fail_payload["default_backend"] == "cli"
    assert fail_payload["error_code"] == "SDK_RSS_GATE_FAILED"


async def test_agy_sdk_backend_fails_closed_without_safety_gate_and_catches_nested_path_keys(
    tmp_path: Path,
) -> None:
    """F-03: AgySdkBackend fails closed when safety_gate=None and checks nested/alias path keys."""
    from sushi.bridge import AgySdkBackend

    workspace = tmp_path / "repo"
    workspace.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("secret", encoding="utf-8")

    cfg = _make_config(tmp_path, agy_backend="sdk")
    sdk_mod, state = _make_fake_sdk_module(
        tool_calls_to_fire=[
            {"name": "run_in_terminal", "args": {"command": "whoami"}},
            {"name": "apply_patch", "args": {"patch": "..."}},
            {"name": "edit_file", "args": {"options": {"file": str(outside.resolve())}}},
        ]
    )
    backend_no_gate = AgySdkBackend(
        cfg,
        safety_gate=None,
        sdk_loader=lambda: sdk_mod,
        rss_fn=lambda _pid: 100.0,
    )
    res_plan = await backend_no_gate.execute(
        DelegationRequest(prompt="Inspect", workspace_root=workspace, mode=DelegationMode.PLAN),
        resolved_root=workspace.resolve(),
        timeout_s=10.0,
        safety_tier=SafetyTier.GREEN,
    )
    assert res_plan.ok is False
    assert res_plan.error_code == "BRIDGE_SOFT_DENIAL"
    assert len(state["hook_decisions"]) == 3
    assert all(allow is False for _, allow, _ in state["hook_decisions"])

    # Nested protected path (.env) with SafetyGate must also be blocked
    mem = MemoryStore(data_dir=cfg.data_dir, config_dir=cfg.config_dir, root_dir=tmp_path)
    gate = SafetyGate(mem)
    try:
        nested_mod, nested_state = _make_fake_sdk_module(
            tool_calls_to_fire=[
                {"name": "edit_file", "args": {"nested": {"file": ".env"}}},
            ]
        )
        backend_gated = AgySdkBackend(
            cfg,
            safety_gate=gate,
            sdk_loader=lambda: nested_mod,
            rss_fn=lambda _pid: 100.0,
        )
        res_edit = await backend_gated.execute(
            DelegationRequest(
                prompt="Edit", workspace_root=workspace, mode=DelegationMode.ACCEPT_EDITS
            ),
            resolved_root=workspace.resolve(),
            timeout_s=10.0,
            safety_tier=SafetyTier.YELLOW,
        )
        assert res_edit.ok is False
        assert nested_state["hook_decisions"][0][1] is False
    finally:
        gate.close()
        mem.close()


async def test_agy_sdk_backend_aenter_handle_tracking_timeout_and_aexit_error_preservation(
    tmp_path: Path,
) -> None:
    """F-05: Track __aenter__ handles, bound __aenter__, keep timeout, block post-aclose."""
    from types import SimpleNamespace

    from sushi.bridge import AgySdkBackend

    workspace = tmp_path / "repo"
    workspace.mkdir()
    cfg = _make_config(tmp_path, agy_backend="sdk")

    # 1. Distinct handle returned by __aenter__ + raising __aexit__ on timeout
    inner_closed = 0

    class _InnerAgent:
        conversation_id = "inner-conv-1"

        async def chat(self, _prompt: str) -> Any:
            return SimpleNamespace(text="ok", usage=None)

        async def __aexit__(self, *_a: object) -> None:
            nonlocal inner_closed
            inner_closed += 1

    class _OuterWrapper:
        def __init__(self, _cfg: Any) -> None:
            pass

        async def __aenter__(self) -> _InnerAgent:
            return _InnerAgent()

    sdk_distinct, _ = _make_fake_sdk_module()
    sdk_distinct.Agent = _OuterWrapper  # type: ignore[attr-defined]
    b1 = AgySdkBackend(cfg, sdk_loader=lambda: sdk_distinct, rss_fn=lambda _p: 100.0)
    res = await b1.execute(
        DelegationRequest(prompt="Plan", workspace_root=workspace),
        resolved_root=workspace.resolve(),
        timeout_s=5.0,
    )
    assert res.ok is True
    assert inner_closed == 1
    assert len(b1._active_agents) == 0

    # 2. Hung __aenter__ must raise BridgeTimeoutError (not hang forever)
    class _HungEnterAgent:
        def __init__(self, _cfg: Any) -> None:
            pass

        async def __aenter__(self) -> _HungEnterAgent:
            await asyncio.sleep(5.0)
            return self

        async def __aexit__(self, *_a: object) -> None:
            return None

    sdk_hung, _ = _make_fake_sdk_module()
    sdk_hung.Agent = _HungEnterAgent  # type: ignore[attr-defined]
    b2 = AgySdkBackend(cfg, sdk_loader=lambda: sdk_hung, rss_fn=lambda _p: 100.0)
    with pytest.raises(BridgeTimeoutError):
        await b2.execute(
            DelegationRequest(prompt="Hang", workspace_root=workspace),
            resolved_root=workspace.resolve(),
            timeout_s=0.05,
        )
    assert len(b2._active_agents) == 0

    # 3. __aexit__ raising during chat TimeoutError must NOT mask BridgeTimeoutError
    class _CrashExitAgent:
        def __init__(self, _cfg: Any) -> None:
            pass

        async def __aenter__(self) -> _CrashExitAgent:
            return self

        async def chat(self, _prompt: str) -> Any:
            await asyncio.sleep(5.0)
            return SimpleNamespace(text="never")

        async def __aexit__(self, *_a: object) -> None:
            raise RuntimeError("cleanup boom")

    sdk_crash, _ = _make_fake_sdk_module()
    sdk_crash.Agent = _CrashExitAgent  # type: ignore[attr-defined]
    b3 = AgySdkBackend(cfg, sdk_loader=lambda: sdk_crash, rss_fn=lambda _p: 100.0)
    with pytest.raises(BridgeTimeoutError):
        await b3.execute(
            DelegationRequest(prompt="Crash exit", workspace_root=workspace),
            resolved_root=workspace.resolve(),
            timeout_s=0.05,
        )
    assert len(b3._active_agents) == 0

    # 4. aclose() prevents future execute() calls
    await b3.aclose()
    with pytest.raises(BridgeUnavailableError):
        await b3.execute(
            DelegationRequest(prompt="After close", workspace_root=workspace),
            resolved_root=workspace.resolve(),
            timeout_s=5.0,
        )


async def test_benchmark_agy_sdk_closes_real_backend_on_error_and_verifies_timeout_cleanup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """F-12: _measure_live_sdk_backend closes real_backend on error and checks timeout cleanup."""
    import sushi.bridge.sdk_backend as sdk_mod_pkg

    script = REPO_ROOT / "scripts" / "benchmark_agy_sdk.py"
    spec = importlib.util.spec_from_file_location("benchmark_agy_sdk_f12", script)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    with monkeypatch.context() as mp:
        mp.setitem(sys.modules, "benchmark_agy_sdk_f12", mod)
        spec.loader.exec_module(mod)

        fake_sdk, fake_state = _make_fake_sdk_module(delay_s=5.0)
        mp.setitem(sys.modules, "google.antigravity", fake_sdk)
        mp.setenv("GEMINI_API_KEY", "AIzaSyBenchTestKey123456")

        closed_backends = 0
        orig_aclose = sdk_mod_pkg.AgySdkBackend.aclose

        async def tracked_aclose(self: Any) -> None:
            nonlocal closed_backends
            closed_backends += 1
            await orig_aclose(self)

        mp.setattr(sdk_mod_pkg.AgySdkBackend, "aclose", tracked_aclose)

        # Force real_backend.execute to fail with BridgeTimeoutError; real_backend must still close
        async def fail_exec(*_a: Any, **_kw: Any) -> Any:
            raise BridgeTimeoutError("proxy timeout")

        mp.setattr(sdk_mod_pkg.AgySdkBackend, "execute", fail_exec)
        with pytest.raises(BridgeTimeoutError):
            await mod._measure_live_sdk_backend(30.0)
        assert closed_backends >= 2  # both idle backend and real_backend closed in finally
        _ = fake_state

