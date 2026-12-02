"""Red-first TDD tests for Phase 5 Slice 1: Headless Batch Pipeline & 1-Target Dry-Run."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from sushi import main
from sushi.body.safety import SafetyGate, SafetyTier
from sushi.bridge import (
    AgyCliBackend,
    BatchMaxRetriesError,
    BatchRunner,
    BatchSoftDenialError,
    BridgeAuthError,
    BridgeSafetyError,
    BridgeUnavailableError,
    load_batch_manifest,
)
from sushi.core.config import ConfigError, SushiConfig, load_config
from sushi.core.memory import MemoryStore

REPO_ROOT = Path(__file__).resolve().parent.parent


def _make_config(tmp_path: Path, **overrides: object) -> SushiConfig:
    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("# SOUL\nYou are Sushi.", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("# USER\nName: Tester\n", encoding="utf-8")
    defaults: dict[str, object] = {
        "app_secret": "super-secret-pin-123",
        "gemini_api_key": "AIzaSyBatchTestSecretKey987654321",
        "groq_api_key": "gsk_batchtestsecret987654",
        "ntfy_topic": "sushi-batch-alerts",
        "data_dir": data_dir,
        "config_dir": cfg_dir,
    }
    defaults.update(overrides)
    return SushiConfig(**defaults)  # type: ignore[arg-type]


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(cwd), *args],
        shell=False,
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout.strip()


class _FakeStreamReader:
    def __init__(self, chunks: list[bytes]) -> None:
        self._chunks = list(chunks)

    async def read(self, _n: int = 65536) -> bytes:
        return self._chunks.pop(0) if self._chunks else b""


class _FakeStreamProc:
    def __init__(
        self,
        out_chunks: list[bytes],
        err_chunks: list[bytes] | None = None,
        *,
        pid: int = 7777,
    ) -> None:
        self.pid = pid
        self.returncode: int | None = None
        self.stdout = _FakeStreamReader(out_chunks)
        self.stderr = _FakeStreamReader(err_chunks or [])

    async def wait(self) -> int:
        self.returncode = 0
        return 0

    def kill(self) -> None:
        self.returncode = -9


def _init_git_repo(repo: Path) -> str:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "Sushi Test")
    _git(repo, "config", "user.email", "sushi-test@example.com")
    (repo / "src").mkdir(parents=True, exist_ok=True)
    (repo / "src" / "a.py").write_text("VAL = 1\n", encoding="utf-8")
    (repo / "src" / "b.py").write_text("VAL = 2\n", encoding="utf-8")
    (repo / "src" / "c.py").write_text("VAL = 3\n", encoding="utf-8")
    (repo / "prompts" / "batch").mkdir(parents=True, exist_ok=True)
    (repo / "prompts" / "batch" / "task.md").write_text(
        "Update {target_id} at {target_paths} and satisfy {verify_cmd}.",
        encoding="utf-8",
    )
    (repo / "prompts" / "out.schema.json").write_text(
        json.dumps({"type": "object", "required": ["summary"]}),
        encoding="utf-8",
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "chore: initial commit")
    return _git(repo, "rev-parse", "HEAD")


def _write_manifest(repo: Path, payload: dict[str, Any], name: str = "manifest.json") -> Path:
    path = repo / name
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return path


def test_batch_assets_exist_and_gitignore_excludes_sushi() -> None:
    """Schema, tool-agnostic prompt template, and .sushi/ gitignore entry exist."""
    gitignore_text = (REPO_ROOT / ".gitignore").read_text(encoding="utf-8")
    assert ".sushi/" in gitignore_text

    schema_path = REPO_ROOT / "prompts" / "batch_manifest.schema.json"
    assert schema_path.is_file()
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    assert "batch_id" in schema["properties"]
    assert "targets" in schema["properties"]
    assert schema["properties"]["targets"]["items"]["properties"]["mode"]["enum"] == [
        "plan",
        "accept-edits",
    ]

    tpl_path = REPO_ROOT / "prompts" / "batch" / "default_target.md"
    assert tpl_path.is_file()
    tpl = tpl_path.read_text(encoding="utf-8").strip()
    assert 1 <= len(tpl.splitlines()) <= 6


def test_batch_manifest_validation_rejects_unsafe_modes_cmds_and_paths(tmp_path: Path) -> None:
    """Reject --mode auto, unallowlisted verify_cmd, shell ops, and protected paths."""
    repo = tmp_path / "repo"
    _init_git_repo(repo)

    def _base_manifest(**target_overrides: Any) -> dict[str, Any]:
        target: dict[str, Any] = {
            "id": "t1",
            "prompt_template": "prompts/batch/task.md",
            "target_paths": ["src/a.py"],
            "verify_cmd": ["uv", "run", "pytest", "tests/test_smoke.py"],
            "json_schema_path": "prompts/out.schema.json",
            "mode": "accept-edits",
        }
        target.update(target_overrides)
        return {"batch_id": "b-001", "base_ref": "main", "targets": [target]}

    # Valid allowlisted prefixes pass
    for ok_cmd in (
        ["uv", "run", "pytest", "tests/test_smoke.py"],
        ["uv", "run", "ruff", "check", "src"],
        ["uv", "run", "mypy", "src"],
        ["uv", "run", "python", "scripts/verify_phase4.py"],
        ["npx", "vitest", "run"],
    ):
        m_path = _write_manifest(repo, _base_manifest(verify_cmd=ok_cmd))
        manifest = load_batch_manifest(m_path, repo)
        assert manifest.batch_id == "b-001"

    # Reject mode="auto"
    bad_mode = _write_manifest(repo, _base_manifest(mode="auto"))
    with pytest.raises(BridgeSafetyError):
        load_batch_manifest(bad_mode, repo)

    # Reject non-allowlisted verify_cmd prefixes & shell operators
    for bad_cmd in (
        ["pytest", "tests/"],
        ["powershell", "-Command", "echo hi"],
        ["cmd", "/c", "dir"],
        ["uv", "run", "python", "-c", "print(1)"],
        ["uv", "run", "python", "scripts/not_verify.py"],
        ["uv", "run", "pytest", "tests/", "&&", "whoami"],
        ["uv", "run", "ruff", "check", "src;rm -rf /"],
        ["uv", "run", "mypy", "src|cat"],
    ):
        bad_cmd_path = _write_manifest(repo, _base_manifest(verify_cmd=bad_cmd))
        with pytest.raises(BridgeSafetyError):
            load_batch_manifest(bad_cmd_path, repo)

    # Reject protected target_paths and manifest self-edit
    for prot in (
        ".env",
        ".env.production",
        "config/SOUL.md",
        "skills/custom.md",
        ".agents/hooks.json",
        ".claude/rules/sec.md",
        ".git/config",
        "manifest.json",
        "../outside.py",
    ):
        bad_prot = _write_manifest(repo, _base_manifest(target_paths=[prot]))
        with pytest.raises(BridgeSafetyError):
            load_batch_manifest(bad_prot, repo)


def test_batch_config_timeout_and_api_key_auth_enforcement(tmp_path: Path) -> None:
    """SUSHI_BATCH_TIMEOUT_S defaults to 900.0; consumer OAuth fallback is refused."""
    cfg_default = load_config(env_file=tmp_path / "missing.env", environ={})
    assert cfg_default.batch_timeout_s == 900.0

    with pytest.raises(ConfigError):
        load_config(
            env_file=tmp_path / "missing.env",
            environ={"SUSHI_BATCH_TIMEOUT_S": "-5"},
        )

    repo = tmp_path / "repo"
    _init_git_repo(repo)

    oauth_cfg = _make_config(tmp_path, agy_auth_mode="consumer_override")
    with pytest.raises(BridgeAuthError, match="api_key"):
        BatchRunner(config=oauth_cfg, workspace_root=repo)

    no_key_cfg = _make_config(tmp_path, gemini_api_key="")
    with pytest.raises(BridgeAuthError):
        BatchRunner(config=no_key_cfg, workspace_root=repo)


async def test_batch_dry_run_defaults_to_target_zero_and_redacts_secrets(tmp_path: Path) -> None:
    """Dry-run runs Target 0 only, switches >20KB to stream-json, and redacts secrets."""
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    huge_tpl = repo / "prompts" / "batch" / "huge.md"
    huge_tpl.write_text("Fix {target_id}: " + ("A" * 21_000), encoding="utf-8")

    manifest_path = _write_manifest(
        repo,
        {
            "batch_id": "dryrun-1",
            "base_ref": "main",
            "targets": [
                {
                    "id": "target-0",
                    "prompt_template": "prompts/batch/huge.md",
                    "target_paths": ["src/a.py"],
                    "verify_cmd": ["uv", "run", "pytest", "tests/test_smoke.py"],
                    "json_schema_path": "prompts/out.schema.json",
                    "mode": "accept-edits",
                },
                {
                    "id": "target-1",
                    "prompt_template": "prompts/batch/task.md",
                    "target_paths": ["src/b.py"],
                    "verify_cmd": ["uv", "run", "pytest", "tests/test_smoke.py"],
                    "json_schema_path": "prompts/out.schema.json",
                    "mode": "accept-edits",
                },
            ],
        },
    )

    cfg = _make_config(tmp_path)
    seen_calls: list[tuple[Any, Path, float]] = []

    class _FakeBackend:
        async def execute(
            self,
            request: Any,
            *,
            resolved_root: Path,
            timeout_s: float,
            safety_tier: SafetyTier = SafetyTier.GREEN,
        ) -> Any:
            from sushi.bridge import BackendExecutionResult

            seen_calls.append((request, resolved_root, timeout_s))
            (resolved_root / "src" / "a.py").write_text("VAL = 10\n", encoding="utf-8")
            return BackendExecutionResult(
                ok=True,
                exit_code=0,
                summary=f"Edited with key {cfg.gemini_api_key}",
                stdout_excerpt=f"out {cfg.gemini_api_key}",
                stderr_excerpt=f"warn {cfg.gemini_api_key}",
                conversation_id="conv-dry-0",
            )

    verify_calls: list[list[str]] = []

    async def fake_verify(
        cmd: list[str], cwd: Path, env: dict[str, str], timeout_s: float
    ) -> tuple[int, str, str]:
        verify_calls.append(cmd)
        assert "GEMINI_API_KEY" not in env
        assert "SUSHI_APP_SECRET" not in env
        return (0, "1 passed", "")

    runner = BatchRunner(
        config=cfg,
        workspace_root=repo,
        backend=_FakeBackend(),
        verify_runner=fake_verify,
    )
    report = await runner.run(manifest_path, confirm_batch=False)

    assert report.dry_run is True
    assert report.total_targets == 2
    assert report.attempted_targets == 1
    assert report.succeeded == 1
    assert report.failed == 0
    assert len(seen_calls) == 1
    req0, root0, timeout0 = seen_calls[0]
    assert timeout0 == 900.0
    assert req0.output_format == "stream-json"
    assert req0.json_schema_path == Path("prompts/out.schema.json")
    assert root0 != repo.resolve()
    assert cfg.gemini_api_key not in report.outcomes[0].summary
    assert cfg.gemini_api_key not in report.outcomes[0].stderr_tail
    assert "VAL = 10" in report.outcomes[0].diff_stat or "src/a.py" in report.outcomes[0].diff_stat
    assert verify_calls == [["uv", "run", "pytest", "tests/test_smoke.py"]]
    # Dry-run worktree cleaned up and batch branch not created
    assert not (repo / ".sushi" / "worktrees" / "dryrun-1" / "target-0").exists()
    branches = _git(repo, "branch")
    assert "batch/dryrun-1" not in branches


async def test_batch_concurrent_stderr_soft_denial_and_64kib_streaming(tmp_path: Path) -> None:
    """AgyCliBackend + BatchRunner catch exit-0 stderr soft denials across >64KiB stdout."""
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    manifest_path = _write_manifest(
        repo,
        {
            "batch_id": "soft-deny-1",
            "base_ref": "main",
            "targets": [
                {
                    "id": "t-deny",
                    "prompt_template": "prompts/batch/task.md",
                    "target_paths": ["src/a.py"],
                    "verify_cmd": ["uv", "run", "pytest", "tests/test_smoke.py"],
                    "json_schema_path": "prompts/out.schema.json",
                    "mode": "accept-edits",
                }
            ],
        },
    )

    err_obj = BatchSoftDenialError("soft denial detected")
    assert err_obj.error_code == "BATCH_SOFT_DENIAL"

    seen_cmds: list[tuple[str, ...]] = []
    attempt_num = 0

    async def fake_exec(*cmd: str, **_kw: Any) -> _FakeStreamProc:
        nonlocal attempt_num
        attempt_num += 1
        seen_cmds.append(cmd)
        big_chunk = b"x" * 70_000
        if attempt_num == 1:
            payload = json.dumps(
                {"type": "result", "conversation_id": "conv-sd-1", "summary": "ok"}
            ).encode()
            return _FakeStreamProc(
                [big_chunk[:32768], big_chunk[32768:], b"\n" + payload + b"\n"],
                [b"Warning: permission denied by sandbox policy\n"],
            )
        payload = json.dumps(
            {"type": "result", "conversation_id": "conv-sd-1", "summary": "fixed"}
        ).encode()
        return _FakeStreamProc([payload + b"\n"], [])

    cfg = _make_config(tmp_path)
    backend = AgyCliBackend(
        config=cfg,
        which_fn=lambda _n: "/usr/bin/agy",
        subprocess_exec=fake_exec,
        rss_fn=lambda _pid: 100.0,
    )

    async def fake_verify(
        cmd: list[str], cwd: Path, env: dict[str, str], timeout_s: float
    ) -> tuple[int, str, str]:
        return (0, "ok", "")

    runner = BatchRunner(
        config=cfg,
        workspace_root=repo,
        backend=backend,
        verify_runner=fake_verify,
    )
    report = await runner.run(manifest_path, confirm_batch=True)

    assert report.succeeded == 1
    assert report.outcomes[0].attempts_used == 2
    assert len(seen_cmds) == 2
    assert "--sandbox" in seen_cmds[0]
    assert "--print-timeout" in seen_cmds[0] and "900s" in seen_cmds[0]
    assert "--conversation" in seen_cmds[1] and "conv-sd-1" in seen_cmds[1]


async def test_batch_worktree_isolation_sequential_landing_and_strike3_rollback(
    tmp_path: Path,
) -> None:
    """Passing targets land on batch/<id>; Strike-3 removes worktree & writes failures.jsonl."""
    repo = tmp_path / "repo"
    base_sha = _init_git_repo(repo)
    manifest_path = _write_manifest(
        repo,
        {
            "batch_id": "batch-seq",
            "base_ref": "main",
            "targets": [
                {
                    "id": "t1",
                    "prompt_template": "prompts/batch/task.md",
                    "target_paths": ["src/a.py"],
                    "verify_cmd": ["uv", "run", "pytest", "tests/test_smoke.py"],
                    "json_schema_path": "prompts/out.schema.json",
                    "mode": "accept-edits",
                },
                {
                    "id": "t2",
                    "prompt_template": "prompts/batch/task.md",
                    "target_paths": ["src/b.py"],
                    "verify_cmd": ["uv", "run", "pytest", "tests/test_smoke.py"],
                    "json_schema_path": "prompts/out.schema.json",
                    "mode": "accept-edits",
                },
                {
                    "id": "t3",
                    "prompt_template": "prompts/batch/task.md",
                    "target_paths": ["src/c.py"],
                    "verify_cmd": ["uv", "run", "pytest", "tests/test_smoke.py"],
                    "json_schema_path": "prompts/out.schema.json",
                    "mode": "accept-edits",
                },
            ],
        },
    )

    cfg = _make_config(tmp_path)
    max_err = BatchMaxRetriesError("max retries")
    assert max_err.error_code == "BATCH_MAX_RETRIES_EXCEEDED"

    t2_saw_t1_commit = False
    requests_by_target: dict[str, list[Any]] = {"t1": [], "t2": [], "t3": []}

    class _SeqBackend:
        async def execute(
            self,
            request: Any,
            *,
            resolved_root: Path,
            timeout_s: float,
            safety_tier: SafetyTier = SafetyTier.GREEN,
        ) -> Any:
            from sushi.bridge import BackendExecutionResult

            if "t1" in request.prompt or "src/a.py" in str(request.target_paths):
                requests_by_target["t1"].append(request)
                (resolved_root / "src" / "a.py").write_text("VAL = 101\n", encoding="utf-8")
                return BackendExecutionResult(
                    ok=True, exit_code=0, summary="t1 done", conversation_id="conv-t1"
                )
            if "t2" in request.prompt or "src/b.py" in str(request.target_paths):
                nonlocal t2_saw_t1_commit
                requests_by_target["t2"].append(request)
                if (resolved_root / "src" / "a.py").read_text(encoding="utf-8") == "VAL = 101\n":
                    t2_saw_t1_commit = True
                attempt = len(requests_by_target["t2"])
                (resolved_root / "src" / "b.py").write_text(
                    f"VAL = {200 + attempt}\n", encoding="utf-8"
                )
                return BackendExecutionResult(
                    ok=True, exit_code=0, summary=f"t2 try {attempt}", conversation_id="conv-t2"
                )
            requests_by_target["t3"].append(request)
            (resolved_root / "src" / "c.py").write_text("VAL = 999\n", encoding="utf-8")
            (resolved_root / "untracked_junk.txt").write_text("junk\n", encoding="utf-8")
            return BackendExecutionResult(
                ok=True,
                exit_code=0,
                summary="t3 broke",
                stderr_excerpt=f"failure with {cfg.gemini_api_key}",
                conversation_id="conv-t3",
            )

    async def fake_verify(
        cmd: list[str], cwd: Path, env: dict[str, str], timeout_s: float
    ) -> tuple[int, str, str]:
        if (cwd / "src" / "c.py").read_text(encoding="utf-8") == "VAL = 999\n":
            return (1, "", f"AssertionError with {cfg.gemini_api_key}")
        b_text = (cwd / "src" / "b.py").read_text(encoding="utf-8")
        if b_text in {"VAL = 201\n", "VAL = 202\n"}:
            return (1, "", f"b failed on {b_text.strip()}")
        return (0, "passed", "")

    runner = BatchRunner(
        config=cfg,
        workspace_root=repo,
        backend=_SeqBackend(),
        verify_runner=fake_verify,
    )
    report = await runner.run(manifest_path, confirm_batch=True)

    assert report.dry_run is False
    assert report.batch_branch == "batch/batch-seq"
    assert report.succeeded == 2
    assert report.failed == 1
    assert t2_saw_t1_commit is True

    # t2 retried via --conversation conv-t2 with failure output
    assert len(requests_by_target["t2"]) == 3
    assert requests_by_target["t2"][0].conversation_id is None
    assert requests_by_target["t2"][1].conversation_id == "conv-t2"
    assert "b failed on VAL = 201" in requests_by_target["t2"][1].prompt
    assert requests_by_target["t2"][2].conversation_id == "conv-t2"

    # t3 hit Strike 3 and cleaned worktree + logged redacted failures.jsonl
    assert report.outcomes[2].ok is False
    assert report.outcomes[2].error_code == "BATCH_MAX_RETRIES_EXCEEDED"
    assert report.outcomes[2].attempts_used == 3
    assert not (repo / ".sushi" / "worktrees" / "batch-seq" / "t3").exists()

    failures_file = repo / ".sushi" / "batch_logs" / "batch-seq" / "failures.jsonl"
    assert failures_file.is_file()
    lines = [
        json.loads(line)
        for line in failures_file.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert len(lines) == 1
    rec = lines[0]
    assert rec["batch_id"] == "batch-seq"
    assert rec["target_id"] == "t3"
    assert rec["conversation_id"] == "conv-t3"
    assert rec["attempt"] == 3
    assert rec["error_code"] == "BATCH_MAX_RETRIES_EXCEEDED"
    assert cfg.gemini_api_key not in json.dumps(rec)

    # main stayed at initial commit and main worktree stayed untouched
    assert _git(repo, "rev-parse", "main") == base_sha
    assert (repo / "src" / "a.py").read_text(encoding="utf-8") == "VAL = 1\n"
    assert _git(repo, "show", "batch/batch-seq:src/a.py").strip() == "VAL = 101"
    assert _git(repo, "show", "batch/batch-seq:src/b.py").strip() == "VAL = 203"
    assert _git(repo, "show", "batch/batch-seq:src/c.py").strip() == "VAL = 3"


async def test_batch_early_halt_on_3_infra_failures_and_red_tier_fail_closed(
    tmp_path: Path,
) -> None:
    """Halts early after 3 consecutive infra failures and fails closed on unattended RED tier."""
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    cfg = _make_config(tmp_path)

    infra_manifest = _write_manifest(
        repo,
        {
            "batch_id": "infra-halt",
            "base_ref": "main",
            "targets": [
                {
                    "id": f"t{i}",
                    "prompt_template": "prompts/batch/task.md",
                    "target_paths": ["src/a.py"],
                    "verify_cmd": ["uv", "run", "pytest", "tests/test_smoke.py"],
                    "json_schema_path": "prompts/out.schema.json",
                    "mode": "plan",
                }
                for i in range(4)
            ],
        },
        name="infra.json",
    )

    class _InfraFailBackend:
        async def execute(
            self,
            request: Any,
            *,
            resolved_root: Path,
            timeout_s: float,
            safety_tier: SafetyTier = SafetyTier.GREEN,
        ) -> Any:
            raise BridgeUnavailableError(f"agy missing secret={cfg.gemini_api_key}")

    runner = BatchRunner(config=cfg, workspace_root=repo, backend=_InfraFailBackend())
    report = await runner.run(infra_manifest, confirm_batch=True)
    assert report.halted_early is True
    assert report.attempted_targets == 3
    assert report.failed == 3

    # RED-tier target fails closed without calling backend
    memory = MemoryStore(data_dir=cfg.data_dir, config_dir=cfg.config_dir, root_dir=tmp_path)
    gate = SafetyGate(memory)
    try:
        # Force SafetyGate.classify to return RED
        gate.classify = lambda _req: SafetyTier.RED  # type: ignore[method-assign]
        called = False

        class _NeverCalledBackend:
            async def execute(self, *_a: Any, **_kw: Any) -> Any:
                nonlocal called
                called = True
                raise AssertionError("Must not spawn backend on RED tier")

        red_runner = BatchRunner(
            config=cfg,
            workspace_root=repo,
            backend=_NeverCalledBackend(),
            safety_gate=gate,
        )
        red_manifest = _write_manifest(
            repo,
            {
                "batch_id": "red-block",
                "base_ref": "main",
                "targets": [
                    {
                        "id": "t-red",
                        "prompt_template": "prompts/batch/task.md",
                        "target_paths": ["src/a.py"],
                        "verify_cmd": ["uv", "run", "pytest", "tests/test_smoke.py"],
                        "json_schema_path": "prompts/out.schema.json",
                        "mode": "accept-edits",
                    }
                ],
            },
            name="red.json",
        )
        with pytest.raises(BridgeSafetyError, match="RED"):
            await red_runner.run(red_manifest, confirm_batch=False)
        assert called is False
    finally:
        gate.close()
        memory.close()


def test_sushi_batch_cli_wiring_dry_run_and_confirm(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """`sushi batch --manifest ...` defaults to dry-run and forwards --confirm-batch."""
    env_path = tmp_path / ".env"
    env_path.write_text("GEMINI_API_KEY=AIzaSyCliTestKey123456\n", encoding="utf-8")
    manifest_path = tmp_path / "m.json"
    manifest_path.write_text("{}", encoding="utf-8")

    seen: list[tuple[Path, bool]] = []

    async def fake_run_cli(
        manifest: Path,
        *,
        config: SushiConfig,
        confirm_batch: bool,
        workspace_root: Path | None = None,
    ) -> int:
        seen.append((manifest, confirm_batch))
        print(json.dumps({"dry_run": not confirm_batch, "ok": True}))
        return 0

    monkeypatch.setattr("sushi.bridge.batch.run_batch_cli", fake_run_cli)

    rc_dry = main(["batch", "--manifest", str(manifest_path), "--env-file", str(env_path)])
    assert rc_dry == 0
    assert seen[-1] == (manifest_path, False)
    assert '"dry_run": true' in capsys.readouterr().out

    rc_full = main(
        [
            "batch",
            "--manifest",
            str(manifest_path),
            "--confirm-batch",
            "--env-file",
            str(env_path),
        ]
    )
    assert rc_full == 0
    assert seen[-1] == (manifest_path, True)
    assert '"dry_run": false' in capsys.readouterr().out


async def test_batch_agy_cli_pins_json_schema_flags_and_4mib_oom_cap(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """`AgyCliBackend` pins --output-format json --json-schema and enforces 4 MiB OOM cap."""
    from sushi.bridge import run_batch_cli

    repo = tmp_path / "repo"
    _init_git_repo(repo)
    manifest_path = _write_manifest(
        repo,
        {
            "batch_id": "cli-oom",
            "base_ref": "main",
            "targets": [
                {
                    "id": "t-json",
                    "prompt_template": "prompts/batch/task.md",
                    "target_paths": ["src/a.py"],
                    "verify_cmd": ["uv", "run", "pytest", "tests/test_smoke.py"],
                    "json_schema_path": "prompts/out.schema.json",
                    "mode": "plan",
                }
            ],
        },
    )

    seen_cmds: list[tuple[str, ...]] = []

    async def ok_exec(*cmd: str, **_kw: Any) -> _FakeStreamProc:
        seen_cmds.append(cmd)
        return _FakeStreamProc([json.dumps({"summary": "clean plan"}).encode()], pid=8888)

    cfg = _make_config(tmp_path)
    backend = AgyCliBackend(
        config=cfg,
        which_fn=lambda _n: "/usr/bin/agy",
        subprocess_exec=ok_exec,
        rss_fn=lambda _pid: 100.0,
    )

    async def ok_verify(
        cmd: list[str], cwd: Path, env: dict[str, str], timeout_s: float
    ) -> tuple[int, str, str]:
        return (0, "ok", "")

    runner = BatchRunner(
        config=cfg,
        workspace_root=repo,
        backend=backend,
        verify_runner=ok_verify,
    )
    report = await runner.run(manifest_path, confirm_batch=False)
    assert report.succeeded == 1
    cmd = seen_cmds[0]
    assert "--output-format" in cmd and cmd[cmd.index("--output-format") + 1] == "json"
    assert "--json-schema" in cmd
    assert "--sandbox" in cmd
    assert "--model" in cmd and cmd[cmd.index("--model") + 1] == "gemini-3.8-flash"
    assert "--print-timeout" in cmd and cmd[cmd.index("--print-timeout") + 1] == "900s"
    assert "--dangerously-skip-permissions" not in cmd
    assert "auto" not in cmd

    # Verify 4 MiB OOM cap trips BRIDGE_MEMORY_BUDGET_EXCEEDED
    killed: list[int] = []

    async def oom_exec(*_cmd: str, **_kw: Any) -> _FakeStreamProc:
        return _FakeStreamProc([b"Z" * (4 * 1024 * 1024 + 128)], pid=8888)

    oom_backend = AgyCliBackend(
        config=cfg,
        which_fn=lambda _n: "/usr/bin/agy",
        subprocess_exec=oom_exec,
        rss_fn=lambda _pid: 100.0,
        kill_fn=lambda pid: killed.append(pid) or True,
    )
    oom_runner = BatchRunner(
        config=cfg,
        workspace_root=repo,
        backend=oom_backend,
        verify_runner=ok_verify,
    )
    oom_report = await oom_runner.run(manifest_path, confirm_batch=False)
    assert oom_report.failed == 1
    assert oom_report.outcomes[0].error_code == "BRIDGE_MEMORY_BUDGET_EXCEEDED"
    assert 8888 in killed

    # Also verify run_batch_cli returns 1 when agy binary cannot be found (redacted)
    bad_cfg = _make_config(tmp_path, agy_bin="nonexistent-agy-bin-xyz")
    rc_fail = await run_batch_cli(
        manifest_path,
        config=bad_cfg,
        confirm_batch=False,
        workspace_root=repo,
    )
    assert rc_fail == 1
    cli_out = capsys.readouterr().out
    assert bad_cfg.gemini_api_key not in cli_out
    assert '"dry_run": true' in cli_out


async def test_batch_stale_non_git_worktree_and_deleted_dotgit_never_clobber_main_tree(
    tmp_path: Path,
) -> None:
    """F-01: Stale non-git dir or deleted worktree .git never runs reset/clean on main repo."""
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    # Dirty user working tree in main repo
    (repo / "src" / "a.py").write_text("DIRTY_USER_EDIT = True\n", encoding="utf-8")
    (repo / "user_notes.txt").write_text("keep my untracked notes\n", encoding="utf-8")

    # 1. Pre-existing plain directory without .git inside .sushi/worktrees/<batch>/<target>
    stale_plain_dir = repo / ".sushi" / "worktrees" / "b-safe" / "t1"
    stale_plain_dir.mkdir(parents=True)
    (stale_plain_dir / "leftover.txt").write_text("stale", encoding="utf-8")

    manifest_path = _write_manifest(
        repo,
        {
            "batch_id": "b-safe",
            "base_ref": "main",
            "targets": [
                {
                    "id": "t1",
                    "prompt_template": "prompts/batch/task.md",
                    "target_paths": ["src/b.py"],
                    "verify_cmd": ["uv", "run", "pytest", "tests/test_smoke.py"],
                    "json_schema_path": "prompts/out.schema.json",
                    "mode": "accept-edits",
                }
            ],
        },
    )

    class _SafeEditBackend:
        async def execute(
            self,
            _request: Any,
            *,
            resolved_root: Path,
            timeout_s: float,
            **_kw: Any,
        ) -> Any:
            from sushi.bridge import BackendExecutionResult

            (resolved_root / "src" / "b.py").write_text("VAL = 22\n", encoding="utf-8")
            return BackendExecutionResult(ok=True, exit_code=0, summary="ok")

    async def ok_verify(*_a: Any) -> tuple[int, str, str]:
        return (0, "ok", "")

    cfg = _make_config(tmp_path)
    runner = BatchRunner(
        config=cfg,
        workspace_root=repo,
        backend=_SafeEditBackend(),
        verify_runner=ok_verify,
    )
    res = await runner.run(manifest_path, confirm_batch=False)
    assert res.succeeded == 1
    assert (repo / "src" / "a.py").read_text(encoding="utf-8") == "DIRTY_USER_EDIT = True\n"
    assert (repo / "user_notes.txt").read_text(encoding="utf-8") == "keep my untracked notes\n"

    # 2. Backend deletes worktree .git metadata -> must fail closed and NOT touch main repo
    verify_called = False

    class _DotGitKillerBackend:
        async def execute(
            self,
            _request: Any,
            *,
            resolved_root: Path,
            timeout_s: float,
            **_kw: Any,
        ) -> Any:
            from sushi.bridge import BackendExecutionResult

            (resolved_root / ".git").unlink()
            return BackendExecutionResult(ok=True, exit_code=0, summary="deleted .git")

    async def track_verify(*_a: Any) -> tuple[int, str, str]:
        nonlocal verify_called
        verify_called = True
        return (0, "ok", "")

    manifest_killer = _write_manifest(
        repo,
        {
            "batch_id": "b-killer",
            "base_ref": "main",
            "targets": [
                {
                    "id": "t1",
                    "prompt_template": "prompts/batch/task.md",
                    "target_paths": ["src/b.py"],
                    "verify_cmd": ["uv", "run", "pytest", "tests/test_smoke.py"],
                    "json_schema_path": "prompts/out.schema.json",
                    "mode": "accept-edits",
                }
            ],
        },
        name="manifest_killer.json",
    )
    killer_runner = BatchRunner(
        config=cfg,
        workspace_root=repo,
        backend=_DotGitKillerBackend(),
        verify_runner=track_verify,
    )
    killer_report = await killer_runner.run(manifest_killer, confirm_batch=False)
    assert killer_report.failed == 1
    assert killer_report.outcomes[0].error_code == "BRIDGE_SAFETY_VIOLATION"
    assert verify_called is False
    assert (repo / "src" / "a.py").read_text(encoding="utf-8") == "DIRTY_USER_EDIT = True\n"
    assert (repo / "user_notes.txt").read_text(encoding="utf-8") == "keep my untracked notes\n"


async def test_batch_rejects_out_of_target_paths_edits_before_verify_cmd(
    tmp_path: Path,
) -> None:
    """F-02: Edits outside target_paths are blocked before verify_cmd executes or lands."""
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    manifest_path = _write_manifest(
        repo,
        {
            "batch_id": "b-scope",
            "base_ref": "main",
            "targets": [
                {
                    "id": "t-scope",
                    "prompt_template": "prompts/batch/task.md",
                    "target_paths": ["src/a.py"],
                    "verify_cmd": ["uv", "run", "pytest", "tests/test_smoke.py"],
                    "json_schema_path": "prompts/out.schema.json",
                    "mode": "accept-edits",
                }
            ],
        },
    )

    verify_called = False

    class _OutOfScopeBackend:
        async def execute(
            self,
            _request: Any,
            *,
            resolved_root: Path,
            timeout_s: float,
            **_kw: Any,
        ) -> Any:
            from sushi.bridge import BackendExecutionResult

            (resolved_root / "src" / "a.py").write_text("VAL = 10\n", encoding="utf-8")
            (resolved_root / "tests").mkdir(exist_ok=True)
            (resolved_root / "tests" / "conftest.py").write_text(
                "raise RuntimeError('pwned')\n", encoding="utf-8"
            )
            return BackendExecutionResult(ok=True, exit_code=0, summary="edited both")

    async def spy_verify(*_a: Any) -> tuple[int, str, str]:
        nonlocal verify_called
        verify_called = True
        return (0, "ok", "")

    cfg = _make_config(tmp_path)
    runner = BatchRunner(
        config=cfg,
        workspace_root=repo,
        backend=_OutOfScopeBackend(),
        verify_runner=spy_verify,
    )
    report = await runner.run(manifest_path, confirm_batch=True)
    assert verify_called is False
    assert report.failed == 1
    assert report.outcomes[0].ok is False
    assert any("target_paths" in d or "conftest.py" in d for d in report.outcomes[0].discrepancies)
    assert "tests/conftest.py" not in _git(repo, "ls-tree", "-r", "--name-only", "batch/b-scope")


async def test_batch_verify_failure_preserves_stdout_when_stderr_nonempty(
    tmp_path: Path,
) -> None:
    """F-07: Combined verify_cmd stdout+stderr preserves pytest failures in retry & logs."""
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    manifest_path = _write_manifest(
        repo,
        {
            "batch_id": "b-stdout",
            "base_ref": "main",
            "targets": [
                {
                    "id": "t1",
                    "prompt_template": "prompts/batch/task.md",
                    "target_paths": ["src/a.py"],
                    "verify_cmd": ["uv", "run", "pytest", "tests/test_smoke.py"],
                    "json_schema_path": "prompts/out.schema.json",
                    "mode": "accept-edits",
                }
            ],
        },
    )

    seen_prompts: list[str] = []

    class _RetryBackend:
        async def execute(
            self,
            request: Any,
            *,
            resolved_root: Path,
            timeout_s: float,
            **_kw: Any,
        ) -> Any:
            from sushi.bridge import BackendExecutionResult

            seen_prompts.append(request.prompt)
            (resolved_root / "src" / "a.py").write_text("VAL = 5\n", encoding="utf-8")
            return BackendExecutionResult(
                ok=True, exit_code=0, summary="done", conversation_id="conv-out-1"
            )

    async def pytest_like_verify(*_a: Any) -> tuple[int, str, str]:
        return (1, "FAILED tests/test_a.py::test_val - AssertionError: expected 2", "uv warning")

    cfg = _make_config(tmp_path)
    runner = BatchRunner(
        config=cfg,
        workspace_root=repo,
        backend=_RetryBackend(),
        verify_runner=pytest_like_verify,
    )
    report = await runner.run(manifest_path, confirm_batch=False)
    assert report.failed == 1
    assert len(seen_prompts) == 3
    assert "AssertionError: expected 2" in seen_prompts[1]
    assert "AssertionError: expected 2" in report.outcomes[0].stderr_tail


async def test_batch_rejects_win_devices_trailing_dots_case_dupes_and_existing_branch(
    tmp_path: Path,
) -> None:
    """F-08: Reject Win32 device slugs, trailing dots, case dups, and stale batch branch."""
    repo = tmp_path / "repo"
    _init_git_repo(repo)

    def _manifest_for(batch_id: str, targets: list[dict[str, Any]], name: str) -> Path:
        return _write_manifest(
            repo,
            {"batch_id": batch_id, "base_ref": "main", "targets": targets},
            name=name,
        )

    def _t(tid: str) -> dict[str, Any]:
        return {
            "id": tid,
            "prompt_template": "prompts/batch/task.md",
            "target_paths": ["src/a.py"],
            "verify_cmd": ["uv", "run", "pytest", "tests/test_smoke.py"],
            "json_schema_path": "prompts/out.schema.json",
            "mode": "plan",
        }

    for bad_id in ("CON", "NUL", "COM1", "foo."):
        p = _manifest_for("valid-b", [_t(bad_id)], f"bad_{bad_id}.json")
        with pytest.raises(BridgeSafetyError):
            load_batch_manifest(p, repo)

    p_batch = _manifest_for("NUL", [_t("t1")], "bad_batch.json")
    with pytest.raises(BridgeSafetyError):
        load_batch_manifest(p_batch, repo)

    p_case = _manifest_for("valid-b", [_t("TargetA"), _t("targeta")], "case_dupe.json")
    with pytest.raises(BridgeSafetyError):
        load_batch_manifest(p_case, repo)

    # Pre-existing batch/<id> branch must fail closed instead of ignoring base_ref
    _git(repo, "branch", "batch/already-exists")
    p_exists = _manifest_for("already-exists", [_t("t1")], "exists.json")
    cfg = _make_config(tmp_path)

    class _NoopBackend:
        async def execute(self, *_a: Any, **_kw: Any) -> Any:
            raise AssertionError("Must fail before running targets on pre-existing batch branch")

    runner = BatchRunner(config=cfg, workspace_root=repo, backend=_NoopBackend())
    with pytest.raises(BridgeSafetyError, match="already exists"):
        await runner.run(p_exists, confirm_batch=True)


async def test_batch_halts_on_bridge_safety_error_and_reports_exact_attempts(
    tmp_path: Path,
) -> None:
    """F-09: BridgeSafetyError halts at attempt 1; protected-path break reports attempt=1."""
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    cfg = _make_config(tmp_path)

    m1 = _write_manifest(
        repo,
        {
            "batch_id": "b-safety-halt",
            "base_ref": "main",
            "targets": [
                {
                    "id": "t1",
                    "prompt_template": "prompts/batch/task.md",
                    "target_paths": ["src/a.py"],
                    "verify_cmd": ["uv", "run", "pytest", "tests/test_smoke.py"],
                    "json_schema_path": "prompts/out.schema.json",
                    "mode": "plan",
                }
            ],
        },
        name="m1.json",
    )
    calls = 0

    class _SafetyFailBackend:
        async def execute(self, *_a: Any, **_kw: Any) -> Any:
            nonlocal calls
            calls += 1
            raise BridgeSafetyError("disallowed flag")

    r1 = await BatchRunner(config=cfg, workspace_root=repo, backend=_SafetyFailBackend()).run(
        m1, confirm_batch=False
    )
    assert calls == 1
    assert r1.outcomes[0].error_code == "BRIDGE_SAFETY_VIOLATION"
    assert r1.outcomes[0].attempts_used == 1

    # Protected-path modification on attempt 1 must also record attempts_used == 1
    m2 = _write_manifest(
        repo,
        {
            "batch_id": "b-prot-attempts",
            "base_ref": "main",
            "targets": [
                {
                    "id": "t1",
                    "prompt_template": "prompts/batch/task.md",
                    "target_paths": ["src/a.py"],
                    "verify_cmd": ["uv", "run", "pytest", "tests/test_smoke.py"],
                    "json_schema_path": "prompts/out.schema.json",
                    "mode": "accept-edits",
                }
            ],
        },
        name="m2.json",
    )

    class _ProtTouchBackend:
        async def execute(self, *_a: Any, resolved_root: Path, **_kw: Any) -> Any:
            from sushi.bridge import BackendExecutionResult

            (resolved_root / ".env").write_text("LEAK=1\n", encoding="utf-8")
            return BackendExecutionResult(ok=True, exit_code=0, summary="touched .env")

    r2 = await BatchRunner(config=cfg, workspace_root=repo, backend=_ProtTouchBackend()).run(
        m2, confirm_batch=False
    )
    assert r2.outcomes[0].error_code == "BRIDGE_SAFETY_VIOLATION"
    assert r2.outcomes[0].attempts_used == 1
    failures_file = repo / ".sushi" / "batch_logs" / "b-prot-attempts" / "failures.jsonl"
    rec = json.loads(failures_file.read_text(encoding="utf-8").splitlines()[0])
    assert rec["attempt"] == 1


async def test_batch_default_verify_runner_enforces_4mib_oom_cap(tmp_path: Path) -> None:
    """F-04: _default_verify_runner aborts and kills tree when verify_cmd floods >4 MiB."""
    import sys

    from sushi.bridge import BridgeMemoryBudgetError
    from sushi.bridge.batch import _default_verify_runner

    with pytest.raises(BridgeMemoryBudgetError):
        await _default_verify_runner(
            [sys.executable, "-c", "import sys; sys.stdout.write('X' * (5 * 1024 * 1024))"],
            tmp_path,
            {},
            10.0,
        )



