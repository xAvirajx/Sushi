"""Antigravity CLI subprocess adapter (`shell=False`), RSS preflight & tree cleanup."""

from __future__ import annotations

import asyncio
import codecs
import contextlib
import json
import logging
import os
import sys
import time
import uuid
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from sushi.body.os_primitives import resolve_safe_executable
from sushi.body.safety import ExecutionRequest, SafetyError, SafetyGate, SafetyTier
from sushi.body.watchdog import kill_proc_tree, process_tree_rss_mb
from sushi.bridge.models import (
    BridgeBusyError,
    BridgeMemoryBudgetError,
    BridgeSafetyError,
    BridgeTimeoutError,
    BridgeUnavailableError,
    DelegationMode,
    DelegationRequest,
    DelegationResult,
)
from sushi.bridge.safety_guard import (
    GitCommandRunner,
    capture_git_diff_stat,
    classify_delegation_tier,
    inspect_git_state,
    validate_workspace_paths,
)
from sushi.core.config import SushiConfig
from sushi.verification import (
    AttemptFeedback,
    VerificationPipeline,
    VerificationResult,
    VerificationSpec,
    capture_evidence,
    truncate_excerpt,
)

logger = logging.getLogger(__name__)

_IS_WIN = sys.platform == "win32"
_CREATE_NO_WINDOW = 0x08000000 if _IS_WIN else 0
_MAX_STREAM_STDOUT_CHARS = 4000
_MAX_STREAM_STDERR_CHARS = 2000
MAX_PROCESS_OUTPUT_BYTES = 4 * 1024 * 1024
MAX_STREAM_EVENTS = 256
_READ_CHUNK_BYTES = 65_536
_DANGEROUS_BIN_EXTENSIONS = frozenset(
    {".cmd", ".bat", ".ps1", ".vbs", ".vbe", ".js", ".jse", ".wsf", ".wsh", ".hta"}
)
_TIER_RANK: dict[SafetyTier, int] = {
    SafetyTier.GREEN: 0,
    SafetyTier.YELLOW: 1,
    SafetyTier.RED: 2,
}


class _StreamOverflowError(Exception):
    """Internal marker raised when subprocess stdout/stderr exceeds memory cap."""


@dataclass(frozen=True, slots=True)
class BackendExecutionResult:
    """Normalized execution output emitted by an `AntigravityBackend` transport."""

    ok: bool
    exit_code: int
    summary: str
    events: tuple[dict[str, Any], ...] = ()
    stdout_excerpt: str = ""
    stderr_excerpt: str = ""


class AntigravityBackend(Protocol):
    """Thin mockable Transport interface for Antigravity CLI or future native SDK."""

    async def execute(
        self,
        request: DelegationRequest,
        *,
        resolved_root: Path,
        timeout_s: float,
    ) -> BackendExecutionResult:
        """Execute a validated delegation request inside `resolved_root`."""
        ...


# Alias emphasizing thin pluggable Transport abstraction
Transport = AntigravityBackend


def _is_explicit_path(candidate: str) -> bool:
    return "/" in candidate or "\\" in candidate or Path(candidate).is_absolute()


def _reject_dangerous_windows_shim(resolved: str) -> None:
    if _IS_WIN and Path(resolved).suffix.lower() in _DANGEROUS_BIN_EXTENSIONS:
        raise BridgeSafetyError(
            f"Refusing to execute Windows batch/script wrapper '{resolved}' "
            "via Antigravity bridge (cmd.exe metacharacter injection risk)."
        )


def resolve_agy_executable(
    configured_bin: str,
    *,
    which_fn: Callable[[str], str | None] | None = None,
    environ: Mapping[str, str] | None = None,
) -> str:
    """Resolve the Antigravity CLI binary cross-platform via override or safe PATH lookup."""
    env = os.environ if environ is None else environ
    override = env.get("ANTIGRAVITY_CLI_PATH", "").strip()
    candidate = override if (override and configured_bin.strip() == "agy") else configured_bin
    candidate = candidate.strip()
    if not candidate or "\x00" in candidate:
        raise BridgeUnavailableError("Antigravity CLI executable name is empty or invalid.")

    cand_path = Path(candidate)
    if cand_path.drive and not cand_path.is_absolute():
        raise BridgeUnavailableError(
            f"Drive-relative Antigravity CLI path '{candidate}' is not permitted."
        )

    if _is_explicit_path(candidate):
        bin_path = cand_path.expanduser()
        _reject_dangerous_windows_shim(str(bin_path))
        if not bin_path.is_file():
            raise BridgeUnavailableError(
                f"Configured Antigravity CLI '{candidate}' does not exist or is not a file."
            )
        if not _IS_WIN and not os.access(bin_path, os.X_OK):
            raise BridgeUnavailableError(
                f"Configured Antigravity CLI '{candidate}' is not executable."
            )
        return str(bin_path)

    resolved = (
        which_fn(candidate)
        if which_fn is not None
        else resolve_safe_executable(candidate, environ=environ)
    )
    if not resolved:
        raise BridgeUnavailableError(
            f"Antigravity CLI '{candidate}' was not found on safe PATH. "
            "Install `agy` or set ANTIGRAVITY_CLI_PATH / SUSHI_AGY_BIN."
        )
    _reject_dangerous_windows_shim(resolved)
    return resolved


def _extract_event_summary(parsed: dict[str, Any]) -> tuple[bool, str]:
    ev_type = str(parsed.get("type") or parsed.get("event") or "").strip().lower()
    keys: tuple[str, ...] = ("summary", "result", "text", "message")
    if ev_type != "result":
        keys = (*keys, "step")
    for key in keys:
        val = parsed.get(key)
        if val is not None and str(val).strip():
            return (ev_type == "result", str(val).strip())
    return (False, "")


def parse_stream_json_events(stdout_text: str) -> tuple[tuple[dict[str, Any], ...], str]:
    """Parse bounded NDJSON `stream-json` events and extract the final human summary."""
    events: deque[dict[str, Any]] = deque(maxlen=MAX_STREAM_EVENTS)
    text_lines: list[str] = []
    text_chars = 0
    result_summary = ""
    fallback_summary = ""

    for raw_line in stdout_text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        try:
            parsed = json.loads(line)
        except ValueError:
            if text_chars < _MAX_STREAM_STDOUT_CHARS:
                text_lines.append(line)
                text_chars += len(line) + 1
            continue
        if isinstance(parsed, dict):
            events.append(parsed)
            is_res, cand = _extract_event_summary(parsed)
            if cand:
                if is_res:
                    result_summary = cand
                else:
                    fallback_summary = cand
        elif text_chars < _MAX_STREAM_STDOUT_CHARS:
            text_lines.append(line)
            text_chars += len(line) + 1

    summary = result_summary or fallback_summary
    if not summary and text_lines:
        summary = "\n".join(text_lines)

    return tuple(events), summary


class AgyCliBackend:
    """Zero-idle-RAM subprocess CLI Transport (`agy -p --output-format stream-json --sandbox`)."""

    def __init__(
        self,
        config: SushiConfig,
        *,
        which_fn: Callable[[str], str | None] | None = None,
        subprocess_exec: Callable[..., Any] | None = None,
        rss_fn: Callable[[int], float] | None = None,
        kill_fn: Callable[[int], bool] | None = None,
        environ: Mapping[str, str] | None = None,
    ) -> None:
        self._config = config
        self._which_fn = which_fn
        self._subprocess_exec = subprocess_exec or asyncio.create_subprocess_exec
        self._rss_fn = rss_fn or process_tree_rss_mb
        self._kill_fn = kill_fn or kill_proc_tree
        self._environ = environ
        self._active_procs: set[Any] = set()

    def _check_rss_headroom(self) -> None:
        current_rss = float(self._rss_fn(os.getpid()))
        free_mb = float(self._config.max_ram_mb) - current_rss
        required_mb = float(self._config.agy_min_free_mb)
        if free_mb < required_mb:
            raise BridgeMemoryBudgetError(
                f"Insufficient RAM headroom to spawn Antigravity CLI: "
                f"rss={current_rss:.1f} MB, cap={self._config.max_ram_mb} MB, "
                f"free={free_mb:.1f} MB < required {required_mb:.1f} MB."
            )

    def _terminate_proc(self, proc: Any) -> None:
        pid = getattr(proc, "pid", None)
        if isinstance(pid, int) and pid > 0:
            self._kill_fn(pid)
        if getattr(proc, "returncode", None) is None and hasattr(proc, "kill"):
            with contextlib.suppress(ProcessLookupError, OSError):
                proc.kill()

    async def _terminate_proc_async(self, proc: Any) -> None:
        pid = getattr(proc, "pid", None)
        if isinstance(pid, int) and pid > 0:
            try:
                await asyncio.to_thread(self._kill_fn, pid)
            except BaseException:
                self._kill_fn(pid)
                raise
        if getattr(proc, "returncode", None) is None and hasattr(proc, "kill"):
            with contextlib.suppress(ProcessLookupError, OSError):
                proc.kill()

    async def aclose(self) -> None:
        """Terminate any in-flight subprocesses cleanly during server shutdown."""
        for proc in list(self._active_procs):
            await self._terminate_proc_async(proc)

    async def _read_streamed_output(
        self, proc: Any
    ) -> tuple[tuple[dict[str, Any], ...], str, str, str]:
        total_bytes = 0
        stdout_head: list[str] = []
        stdout_head_len = 0
        stderr_head: list[str] = []
        stderr_head_len = 0
        events: deque[dict[str, Any]] = deque(maxlen=MAX_STREAM_EVENTS)
        text_lines: list[str] = []
        text_chars = 0
        result_summary = ""
        fallback_summary = ""

        def _consume_line(raw_line: str) -> None:
            nonlocal text_chars, result_summary, fallback_summary
            line = raw_line.strip()
            if not line:
                return
            try:
                parsed = json.loads(line)
            except ValueError:
                if text_chars < _MAX_STREAM_STDOUT_CHARS:
                    text_lines.append(line)
                    text_chars += len(line) + 1
                return
            if isinstance(parsed, dict):
                events.append(parsed)
                is_res, cand = _extract_event_summary(parsed)
                if cand:
                    if is_res:
                        result_summary = cand
                    else:
                        fallback_summary = cand
            elif text_chars < _MAX_STREAM_STDOUT_CHARS:
                text_lines.append(line)
                text_chars += len(line) + 1

        async def _pump_stdout() -> None:
            nonlocal total_bytes, stdout_head_len
            decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
            line_buf = ""
            while True:
                chunk = await proc.stdout.read(_READ_CHUNK_BYTES)
                if not chunk:
                    break
                total_bytes += len(chunk)
                if total_bytes > MAX_PROCESS_OUTPUT_BYTES:
                    raise _StreamOverflowError("Subprocess stdout/stderr exceeded RAM safety cap.")
                decoded = decoder.decode(chunk, final=False)
                if decoded:
                    if stdout_head_len <= _MAX_STREAM_STDOUT_CHARS:
                        take = _MAX_STREAM_STDOUT_CHARS + 1 - stdout_head_len
                        stdout_head.append(decoded[:take])
                        stdout_head_len += min(len(decoded), take)
                    line_buf += decoded
                    if "\n" in line_buf:
                        parts = line_buf.splitlines()
                        line_buf = (
                            parts.pop() if not line_buf.endswith(("\n", "\r")) else ""
                        )
                        for part in parts:
                            _consume_line(part)
            tail = decoder.decode(b"", final=True)
            if tail:
                if stdout_head_len <= _MAX_STREAM_STDOUT_CHARS:
                    take = _MAX_STREAM_STDOUT_CHARS + 1 - stdout_head_len
                    stdout_head.append(tail[:take])
                line_buf += tail
            if line_buf:
                _consume_line(line_buf)

        async def _pump_stderr() -> None:
            nonlocal total_bytes, stderr_head_len
            decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
            while True:
                chunk = await proc.stderr.read(_READ_CHUNK_BYTES)
                if not chunk:
                    break
                total_bytes += len(chunk)
                if total_bytes > MAX_PROCESS_OUTPUT_BYTES:
                    raise _StreamOverflowError("Subprocess stdout/stderr exceeded RAM safety cap.")
                decoded = decoder.decode(chunk, final=False)
                if decoded and stderr_head_len <= _MAX_STREAM_STDERR_CHARS:
                    take = _MAX_STREAM_STDERR_CHARS + 1 - stderr_head_len
                    stderr_head.append(decoded[:take])
                    stderr_head_len += min(len(decoded), take)
            tail = decoder.decode(b"", final=True)
            if tail and stderr_head_len <= _MAX_STREAM_STDERR_CHARS:
                take = _MAX_STREAM_STDERR_CHARS + 1 - stderr_head_len
                stderr_head.append(tail[:take])

        await asyncio.gather(_pump_stdout(), _pump_stderr())
        await proc.wait()
        summary = result_summary or fallback_summary or "\n".join(text_lines)
        stdout_excerpt = truncate_excerpt("".join(stdout_head), _MAX_STREAM_STDOUT_CHARS)
        stderr_excerpt = truncate_excerpt("".join(stderr_head), _MAX_STREAM_STDERR_CHARS)
        return tuple(events), summary, stdout_excerpt, stderr_excerpt

    async def execute(
        self,
        request: DelegationRequest,
        *,
        resolved_root: Path,
        timeout_s: float,
    ) -> BackendExecutionResult:
        """Spawn `agy` cleanly (`shell=False`), stream-parse NDJSON, and reap on exit/cancel."""
        if "\x00" in request.prompt:
            raise BridgeSafetyError("Delegation prompt contains disallowed NUL byte.")

        exe_path = resolve_agy_executable(
            self._config.agy_bin,
            which_fn=self._which_fn,
            environ=self._environ,
        )
        self._check_rss_headroom()

        effective_timeout = max(0.01, float(timeout_s))
        print_timeout = max(1, int(effective_timeout))
        argv = [
            exe_path,
            f"-p={request.prompt}",
            "--output-format",
            "stream-json",
            "--sandbox",
            "--mode",
            request.mode.cli_flag_value,
            "--add-dir",
            str(resolved_root),
            "--print-timeout",
            f"{print_timeout}s",
            *request.extra_args,
        ]

        spawn_kwargs: dict[str, Any] = {
            "cwd": str(resolved_root),
            "stdin": asyncio.subprocess.DEVNULL,
            "stdout": asyncio.subprocess.PIPE,
            "stderr": asyncio.subprocess.PIPE,
        }
        if _IS_WIN:
            spawn_kwargs["creationflags"] = _CREATE_NO_WINDOW

        proc: Any = None
        try:
            proc = await self._subprocess_exec(*argv, **spawn_kwargs)
        except FileNotFoundError as exc:
            raise BridgeUnavailableError(
                f"Antigravity CLI '{exe_path}' could not be executed: {exc}"
            ) from exc
        except OSError as exc:
            raise BridgeUnavailableError(
                f"Failed to launch Antigravity CLI '{exe_path}': {exc}"
            ) from exc

        self._active_procs.add(proc)
        has_streams = hasattr(getattr(proc, "stdout", None), "read") and hasattr(
            getattr(proc, "stderr", None), "read"
        )
        try:
            if has_streams:
                events, summary, stdout_excerpt, stderr_excerpt = await asyncio.wait_for(
                    self._read_streamed_output(proc),
                    timeout=effective_timeout,
                )
            else:
                raw_stdout, raw_stderr = await asyncio.wait_for(
                    proc.communicate(),
                    timeout=effective_timeout,
                )
                out_bytes = raw_stdout or b""
                err_bytes = raw_stderr or b""
                if len(out_bytes) + len(err_bytes) > MAX_PROCESS_OUTPUT_BYTES:
                    raise _StreamOverflowError("Subprocess stdout/stderr exceeded RAM safety cap.")
                stdout_text = out_bytes.decode("utf-8", errors="replace")
                stderr_text = err_bytes.decode("utf-8", errors="replace")
                events, summary = parse_stream_json_events(stdout_text)
                stdout_excerpt = truncate_excerpt(stdout_text, _MAX_STREAM_STDOUT_CHARS)
                stderr_excerpt = truncate_excerpt(stderr_text, _MAX_STREAM_STDERR_CHARS)
        except _StreamOverflowError as exc:
            await self._terminate_proc_async(proc)
            with contextlib.suppress(Exception):
                await asyncio.wait_for(proc.wait(), timeout=2.0)
            raise BridgeMemoryBudgetError(
                "Antigravity CLI output exceeded 4 MiB RAM safety cap (tree killed)."
            ) from exc
        except TimeoutError as exc:
            await self._terminate_proc_async(proc)
            with contextlib.suppress(Exception):
                await asyncio.wait_for(proc.wait(), timeout=2.0)
            raise BridgeTimeoutError(
                f"Antigravity CLI timed out after {effective_timeout:.2f}s (tree killed)."
            ) from exc
        except asyncio.CancelledError:
            await self._terminate_proc_async(proc)
            with contextlib.suppress(Exception):
                await asyncio.wait_for(proc.wait(), timeout=2.0)
            raise
        finally:
            self._active_procs.discard(proc)
            if proc is not None and getattr(proc, "returncode", None) is None:
                self._terminate_proc(proc)

        exit_code = int(proc.returncode if proc.returncode is not None else 1)
        if not summary:
            summary = stderr_excerpt if exit_code != 0 else stdout_excerpt

        return BackendExecutionResult(
            ok=exit_code == 0,
            exit_code=exit_code,
            summary=summary,
            events=events,
            stdout_excerpt=stdout_excerpt,
            stderr_excerpt=stderr_excerpt,
        )


class AntigravityBridge:
    """Safety-gated, single-flight Antigravity delegation bridge wired to 4-Stage Verification."""

    def __init__(
        self,
        *,
        config: SushiConfig,
        safety_gate: SafetyGate,
        backend: AntigravityBackend | None = None,
        verification_pipeline: VerificationPipeline | None = None,
        git_runner: GitCommandRunner | None = None,
        lock_timeout_s: float = 0.25,
    ) -> None:
        self._config = config
        self._safety_gate = safety_gate
        self._backend: AntigravityBackend = backend or AgyCliBackend(config)
        self._verification_pipeline = verification_pipeline
        self._git_runner = git_runner
        self._lock_timeout_s = max(0.01, float(lock_timeout_s))
        self._lock = asyncio.Lock()
        self._active_tasks: set[asyncio.Task[Any]] = set()

    async def aclose(self) -> None:
        """Abort active delegations and terminate any live backend child trees."""
        aclose_fn = getattr(self._backend, "aclose", None)
        if callable(aclose_fn):
            res = aclose_fn()
            if asyncio.iscoroutine(res):
                await res
        for task in list(self._active_tasks):
            if not task.done():
                task.cancel()
        if self._active_tasks:
            await asyncio.gather(*list(self._active_tasks), return_exceptions=True)

    async def delegate(
        self,
        request: DelegationRequest,
        *,
        approval_ttl_s: float = 120.0,
    ) -> DelegationResult:
        """Validate workspace & git state, enforce SafetyGate, run Transport, and verify."""
        current_task = asyncio.current_task()
        if current_task is not None:
            self._active_tasks.add(current_task)
        try:
            resolved_root, resolved_targets = validate_workspace_paths(
                request.workspace_root,
                request.target_paths,
            )
            pre_git_state = await asyncio.to_thread(
                inspect_git_state, resolved_root, runner=self._git_runner
            )
            guard_tier = classify_delegation_tier(
                request,
                git_state=pre_git_state,
                git_runner=self._git_runner,
            )
            rel_target_strs = [str(p.relative_to(resolved_root)) for p in resolved_targets]
            effective_timeout = (
                float(request.timeout_s)
                if request.timeout_s > 0
                else float(self._config.agy_timeout_s)
            )

            exec_req = ExecutionRequest(
                tool_name=f"antigravity_{request.mode.value}",
                tier_level=0,
                args={
                    "workspace_root": str(resolved_root),
                    "target_paths": rel_target_strs,
                    "dirty_git": bool(pre_git_state.dirty_paths),
                    "protected_path": guard_tier == SafetyTier.RED,
                    "mode": request.mode.value,
                },
                session_id=request.session_id,
                source="antigravity_bridge",
                summary=f"Antigravity {request.mode.cli_flag_value}: {request.prompt[:80]}",
            )
            gate_tier = self._safety_gate.classify(exec_req)
            effective_tier = (
                gate_tier if _TIER_RANK[gate_tier] > _TIER_RANK[guard_tier] else guard_tier
            )

            started = time.perf_counter()

            async def _guarded_exec() -> DelegationResult:
                try:
                    await asyncio.wait_for(self._lock.acquire(), timeout=self._lock_timeout_s)
                except TimeoutError as exc:
                    raise BridgeBusyError(
                        "Another Antigravity bridge task is already running (single-flight lock)."
                    ) from exc

                try:
                    # Re-validate paths & git state under lock to close approval/wait TOCTOU window
                    revalidated_root, revalidated_targets = validate_workspace_paths(
                        request.workspace_root,
                        request.target_paths,
                    )
                    locked_git_state = await asyncio.to_thread(
                        inspect_git_state, revalidated_root, runner=self._git_runner
                    )
                    if (
                        effective_tier != SafetyTier.RED
                        and request.mode is DelegationMode.ACCEPT_EDITS
                    ):
                        locked_tier = classify_delegation_tier(
                            request,
                            git_state=locked_git_state,
                            git_runner=self._git_runner,
                        )
                        if locked_tier == SafetyTier.RED:
                            raise BridgeSafetyError(
                                "Workspace git/path state escalated to RED before execution."
                            )

                    return await self._execute_locked(
                        request=request,
                        resolved_root=revalidated_root,
                        resolved_targets=revalidated_targets,
                        safety_tier=effective_tier,
                        pre_git_status=locked_git_state.porcelain,
                        timeout_s=effective_timeout,
                        started=started,
                    )
                finally:
                    self._lock.release()

            try:
                gate_res = await self._safety_gate.gate_and_execute(
                    exec_req,
                    _guarded_exec,
                    ttl_seconds=approval_ttl_s,
                    min_tier=effective_tier,
                )
            except SafetyError as exc:
                raise BridgeSafetyError(str(exc)) from exc

            output = gate_res.output
            assert isinstance(output, DelegationResult)
            return output
        finally:
            if current_task is not None:
                self._active_tasks.discard(current_task)

    async def _execute_locked(
        self,
        *,
        request: DelegationRequest,
        resolved_root: Path,
        resolved_targets: tuple[Path, ...],
        safety_tier: SafetyTier,
        pre_git_status: str,
        timeout_s: float,
        started: float,
    ) -> DelegationResult:
        if not request.verify or self._verification_pipeline is None:
            backend_res = await self._backend.execute(
                request,
                resolved_root=resolved_root,
                timeout_s=timeout_s,
            )
            post_diff = await asyncio.to_thread(
                capture_git_diff_stat, resolved_root, runner=self._git_runner
            )
            latency_ms = (time.perf_counter() - started) * 1000.0
            return DelegationResult(
                ok=backend_res.ok,
                exit_code=backend_res.exit_code,
                mode=request.mode,
                safety_tier=safety_tier,
                summary=backend_res.summary,
                events=backend_res.events,
                pre_git_status=pre_git_status,
                post_git_diff_stat=post_diff,
                latency_ms=latency_ms,
                error_code=None if backend_res.ok else "BRIDGE_EXECUTION_FAILED",
                stdout_excerpt=backend_res.stdout_excerpt,
                stderr_excerpt=backend_res.stderr_excerpt,
                verification=None,
            )

        last_backend: BackendExecutionResult | None = None
        last_post_diff = ""

        async def _verify_attempt(attempt: int, feedback: AttemptFeedback | None) -> Any:
            nonlocal last_backend, last_post_diff
            check_root, check_targets = validate_workspace_paths(
                resolved_root, request.target_paths
            )
            attempt_req = request
            if attempt > 1 and feedback is not None:
                repair_suffix = (
                    "\n\n[Verification Repair Feedback]\n"
                    f"Discrepancies: {'; '.join(feedback.discrepancies)}\n"
                    f"Hint: {feedback.retry_hint}"
                )
                attempt_req = DelegationRequest(
                    prompt=request.prompt + repair_suffix,
                    workspace_root=request.workspace_root,
                    mode=request.mode,
                    target_paths=request.target_paths,
                    timeout_s=request.timeout_s,
                    session_id=request.session_id,
                    critical=request.critical,
                    extra_args=request.extra_args,
                    verify=request.verify,
                    goal=request.goal,
                )

            last_backend = await self._backend.execute(
                attempt_req,
                resolved_root=check_root,
                timeout_s=timeout_s,
            )
            _, post_targets = validate_workspace_paths(check_root, request.target_paths)
            last_post_diff = await asyncio.to_thread(
                capture_git_diff_stat, check_root, runner=self._git_runner
            )
            return capture_evidence(
                attempt=attempt,
                exit_code=last_backend.exit_code,
                stdout=last_backend.stdout_excerpt or last_backend.summary,
                stderr=last_backend.stderr_excerpt,
                git_diff_stat=last_post_diff,
                paths=post_targets or check_targets,
            )

        spec = VerificationSpec(
            task_id=f"agy-{uuid.uuid4().hex[:12]}",
            session_id=request.session_id,
            goal=request.goal or request.prompt,
            safety_tier=safety_tier,
            critical=request.critical,
            expected_paths=resolved_targets,
            required_exit_code=0,
            generator_provider="antigravity",
            generator_model="agy-cli",
        )
        v_res: VerificationResult = await self._verification_pipeline.run(spec, _verify_attempt)
        latency_ms = (time.perf_counter() - started) * 1000.0
        assert last_backend is not None

        ok = last_backend.ok and v_res.ok
        err_code: str | None = None
        if not ok:
            err_code = (
                "BRIDGE_EXECUTION_FAILED"
                if not last_backend.ok
                else f"VERIFICATION_{v_res.status.value.upper()}"
            )

        return DelegationResult(
            ok=ok,
            exit_code=last_backend.exit_code,
            mode=request.mode,
            safety_tier=safety_tier,
            summary=last_backend.summary,
            events=last_backend.events,
            pre_git_status=pre_git_status,
            post_git_diff_stat=last_post_diff,
            latency_ms=latency_ms,
            error_code=err_code,
            stdout_excerpt=last_backend.stdout_excerpt,
            stderr_excerpt=last_backend.stderr_excerpt,
            verification=v_res,
        )
