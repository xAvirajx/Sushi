"""Scoped `gh` CLI wrapper (`shell=False`, scrubbed env, token redaction)."""

from __future__ import annotations

import asyncio
import contextlib
import os
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass

from sushi.body.os_primitives import resolve_safe_executable
from sushi.body.safety import ExecutionRequest, SafetyGate, SafetyTier
from sushi.core.config import SushiConfig
from sushi.core.redaction import redact_secrets, scrub_child_env
from sushi.verification.evidence import wrap_untrusted_block


class GitHubCliError(RuntimeError):
    """Raised when `gh` CLI is missing or returns an error."""


@dataclass(frozen=True, slots=True)
class GitHubCliResult:
    """Structured result from a `gh` CLI invocation."""

    ok: bool
    exit_code: int
    raw_output: str
    wrapped_output: str


CommandRunner = Callable[..., Awaitable[tuple[int, str, str]]]


async def _default_gh_runner(
    argv: list[str], *, env: dict[str, str], shell: bool = False
) -> tuple[int, str, str]:
    if shell:
        raise ValueError("shell=True is strictly forbidden in GitHubCliConnector.")
    proc = await asyncio.create_subprocess_exec(
        *argv,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=env,
    )
    try:
        stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=30.0)
    except BaseException:
        if proc.returncode is None:
            with contextlib.suppress(ProcessLookupError, OSError):
                proc.kill()
        with contextlib.suppress(Exception):
            await asyncio.wait_for(proc.wait(), timeout=2.0)
        raise
    return (
        int(proc.returncode or 0),
        stdout_b.decode("utf-8", errors="replace"),
        stderr_b.decode("utf-8", errors="replace"),
    )


class GitHubCliConnector:
    """Read-only/draft-default `gh` CLI wrapper with `shell=False` & secret scrubbing."""

    def __init__(
        self,
        *,
        safety_gate: SafetyGate,
        gh_bin: str = "gh",
        command_runner: CommandRunner | None = None,
        environ: Mapping[str, str] | None = None,
        config: SushiConfig | None = None,
    ) -> None:
        self._safety_gate = safety_gate
        self._gh_bin = gh_bin
        self._runner = command_runner or _default_gh_runner
        self._environ = environ
        self._config = config

    def _build_env(self) -> dict[str, str]:
        src = os.environ if self._environ is None else self._environ
        extra: dict[str, str] = {}
        for key in ("GH_TOKEN", "GITHUB_TOKEN", "GH_HOST"):
            val = src.get(key)
            if isinstance(val, str) and val.strip() and "\x00" not in val:
                extra[key] = val.strip()
        return scrub_child_env(environ=src, extra_allowed=extra)

    def _resolve_gh(self) -> str:
        if self._runner is not _default_gh_runner:
            return self._gh_bin
        resolved = resolve_safe_executable(self._gh_bin)
        if not resolved:
            raise GitHubCliError(f"`{self._gh_bin}` executable not found on sanitized PATH.")
        return resolved

    async def _run_gh(
        self,
        args: list[str],
        *,
        gate_tool: str,
        tier: SafetyTier,
        summary: str,
        session_id: str = "default",
    ) -> GitHubCliResult:
        req = ExecutionRequest(
            tool_name=gate_tool,
            tier_level=0,
            args={"args": args},
            session_id=session_id,
            source="connector:github_cli",
            summary=summary,
        )

        async def _exec() -> GitHubCliResult:
            exe = self._resolve_gh()
            env = self._build_env()
            code, out, err = await self._runner([exe, *args], env=env, shell=False)
            safe_out = redact_secrets(out, config=self._config)
            safe_err = redact_secrets(err, config=self._config)
            if code != 0:
                raise GitHubCliError(
                    f"`gh {' '.join(args[:2])}` failed (exit={code}): {safe_err[:300]}"
                )
            wrapped = wrap_untrusted_block("github", safe_out)
            return GitHubCliResult(
                ok=True,
                exit_code=code,
                raw_output=safe_out,
                wrapped_output=wrapped,
            )

        res = await self._safety_gate.gate_and_execute(req, _exec, min_tier=tier)
        if not isinstance(res.output, GitHubCliResult):
            raise GitHubCliError("Unexpected GitHub CLI execution result.")
        return res.output

    async def list_prs(
        self, repo: str, *, state: str = "open", limit: int = 10, session_id: str = "default"
    ) -> GitHubCliResult:
        """List pull requests for `repo` (Green read-only)."""
        return await self._run_gh(
            [
                "pr",
                "list",
                "--repo",
                repo,
                "--state",
                state,
                "--limit",
                str(max(1, min(limit, 50))),
                "--json",
                "number,title,state,url,author",
            ],
            gate_tool="github_read",
            tier=SafetyTier.GREEN,
            summary=f"List PRs in {repo}",
            session_id=session_id,
        )

    async def list_issues(
        self, repo: str, *, state: str = "open", limit: int = 10, session_id: str = "default"
    ) -> GitHubCliResult:
        """List issues for `repo` (Green read-only)."""
        return await self._run_gh(
            [
                "issue",
                "list",
                "--repo",
                repo,
                "--state",
                state,
                "--limit",
                str(max(1, min(limit, 50))),
                "--json",
                "number,title,state,url,author",
            ],
            gate_tool="github_read",
            tier=SafetyTier.GREEN,
            summary=f"List issues in {repo}",
            session_id=session_id,
        )

    async def view_pr(
        self, repo: str, number: int, *, session_id: str = "default"
    ) -> GitHubCliResult:
        """View pull request metadata (Green read-only)."""
        return await self._run_gh(
            [
                "pr",
                "view",
                str(number),
                "--repo",
                repo,
                "--json",
                "number,title,body,state,url,reviews",
            ],
            gate_tool="github_read",
            tier=SafetyTier.GREEN,
            summary=f"View PR #{number} in {repo}",
            session_id=session_id,
        )

    async def create_draft_pr(
        self,
        repo: str,
        *,
        title: str,
        body: str,
        base: str = "main",
        head: str = "",
        session_id: str = "default",
    ) -> GitHubCliResult:
        """Create a draft pull request (Amber/Yellow tier)."""
        args = [
            "pr",
            "create",
            "--draft",
            "--repo",
            repo,
            "--title",
            title,
            "--body",
            body,
            "--base",
            base,
        ]
        if head:
            args.extend(["--head", head])
        return await self._run_gh(
            args,
            gate_tool="github_draft",
            tier=SafetyTier.YELLOW,
            summary=f"Create draft PR '{title}' in {repo}",
            session_id=session_id,
        )

    async def merge_pr(
        self,
        repo: str,
        number: int,
        *,
        method: str = "squash",
        session_id: str = "default",
    ) -> GitHubCliResult:
        """Merge a pull request — strictly Red-tier SafetyGate approval."""
        flag = {"merge": "--merge", "rebase": "--rebase"}.get(method, "--squash")
        return await self._run_gh(
            ["pr", "merge", str(number), "--repo", repo, flag],
            gate_tool="github_merge",
            tier=SafetyTier.RED,
            summary=f"Merge PR #{number} in {repo}",
            session_id=session_id,
        )
