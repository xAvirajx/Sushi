"""Pluggable Deep Research backend (`gemini-api` CLI -> `google-genai` -> CDP fallback)."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import sys
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from sushi.body.browser_harness import BrowserHarness
from sushi.body.os_primitives import resolve_safe_executable
from sushi.body.watchdog import kill_proc_tree
from sushi.core.config import SushiConfig
from sushi.core.redaction import redact_secrets, scrub_child_env
from sushi.core.router import ChatMessage, LLMRouter, TaskProfile
from sushi.orchestra.models import (
    OrchestraResearchError,
    ResearchArtifact,
    ResearchBackendProtocol,
)

logger = logging.getLogger(__name__)

_IS_WIN = sys.platform == "win32"
_CREATE_NO_WINDOW = 0x08000000 if _IS_WIN else 0
_DEEP_RESEARCH_AGENT = "deep-research-preview-04-2026"
_MAX_RESEARCH_SUMMARY_CHARS = 8000
_MAX_CLI_STREAM_BYTES = 2 * 1024 * 1024

CliRunner = Callable[..., Awaitable[tuple[int, str, str]]]
SdkRunner = Callable[..., Awaitable[str]]


async def _drain_stream_bounded(
    stream: asyncio.StreamReader | None, limit_bytes: int
) -> bytes:
    if stream is None:
        return b""
    buf = bytearray()
    while True:
        chunk = await stream.read(65_536)
        if not chunk:
            break
        remaining = limit_bytes - len(buf)
        if remaining > 0:
            buf.extend(chunk[:remaining])
    return bytes(buf)


async def _default_cli_runner(
    cmd: list[str],
    *,
    env: dict[str, str],
    timeout_s: float,
) -> tuple[int, str, str]:
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=env,
        creationflags=_CREATE_NO_WINDOW,
    )
    try:
        raw_out, raw_err = await asyncio.wait_for(
            asyncio.gather(
                _drain_stream_bounded(proc.stdout, _MAX_CLI_STREAM_BYTES),
                _drain_stream_bounded(proc.stderr, _MAX_CLI_STREAM_BYTES // 4),
            ),
            timeout=timeout_s,
        )
        await asyncio.wait_for(proc.wait(), timeout=2.0)
    except (TimeoutError, asyncio.CancelledError):
        if proc.pid:
            kill_proc_tree(proc.pid)
        with contextlib.suppress(Exception):
            await asyncio.wait_for(proc.wait(), timeout=2.0)
        raise
    return (
        int(proc.returncode or 0),
        raw_out.decode("utf-8", errors="replace"),
        raw_err.decode("utf-8", errors="replace"),
    )


def _extract_interaction_text(raw_payload: Any) -> tuple[str, str | None]:
    if isinstance(raw_payload, str):
        stripped = raw_payload.strip()
        if not stripped:
            return "", None
        try:
            parsed = json.loads(stripped)
        except ValueError:
            return stripped, None
    else:
        parsed = raw_payload

    if not isinstance(parsed, dict):
        return str(parsed).strip(), None

    interaction_id = str(parsed.get("id") or "") or None
    direct_text = parsed.get("text")
    if isinstance(direct_text, str) and direct_text.strip():
        return direct_text.strip(), interaction_id

    parts: list[str] = []
    for step in parsed.get("steps") or ():
        if not isinstance(step, dict):
            continue
        if step.get("type") not in (None, "model_output"):
            continue
        for item in step.get("content") or ():
            if isinstance(item, dict) and item.get("type") == "text":
                txt = str(item.get("text") or "").strip()
                if txt:
                    parts.append(txt)
    if parts:
        return "\n".join(parts), interaction_id

    for out_item in parsed.get("outputs") or ():
        if isinstance(out_item, dict):
            txt = str(out_item.get("text") or "").strip()
            if txt:
                parts.append(txt)
    return "\n".join(parts), interaction_id


class CompositeResearchBackend(ResearchBackendProtocol):
    """Deep Research adapter: `gemini-api` CLI -> `google-genai` / `LLMRouter` -> opt-in CDP."""

    def __init__(
        self,
        *,
        config: SushiConfig,
        router: LLMRouter | None = None,
        browser_harness: BrowserHarness | None = None,
        which_fn: Callable[[str], str | None] | None = None,
        cli_runner: CliRunner | None = None,
        sdk_runner: SdkRunner | None = None,
    ) -> None:
        self._config = config
        self._router = router
        self._browser = browser_harness
        self._which = which_fn or resolve_safe_executable
        self._cli_runner = cli_runner or _default_cli_runner
        self._sdk_runner = sdk_runner

    def _build_child_env(self) -> dict[str, str]:
        extra: dict[str, str] = {}
        if self._config.gemini_api_key.strip():
            extra["GEMINI_API_KEY"] = self._config.gemini_api_key.strip()
        return scrub_child_env(extra_allowed=extra)

    async def _run_cli(self, goal: str, *, timeout_s: float) -> ResearchArtifact | None:
        exe = self._which("gemini-api")
        if not exe:
            return None
        env = self._build_child_env()
        run_cmd = [
            exe,
            "agent",
            "run",
            goal,
            "--agent",
            _DEEP_RESEARCH_AGENT,
            "--background",
            "-o",
            "json",
        ]
        code, stdout, stderr = await self._cli_runner(run_cmd, env=env, timeout_s=timeout_s)
        if code != 0:
            raise RuntimeError(
                redact_secrets(
                    f"gemini-api agent run failed (exit={code}): {stderr.strip()}",
                    config=self._config,
                )
            )
        text, interaction_id = _extract_interaction_text(stdout)
        if text:
            return ResearchArtifact(
                goal=goal,
                summary=text[:_MAX_RESEARCH_SUMMARY_CHARS],
                backend="gemini_api_cli",
                interaction_id=interaction_id,
            )
        if not interaction_id:
            raise RuntimeError("gemini-api CLI returned neither text nor interaction ID.")

        status_cmd = [exe, "agent", "status", interaction_id, "-o", "json"]
        s_code, s_out, s_err = await self._cli_runner(status_cmd, env=env, timeout_s=timeout_s)
        if s_code != 0:
            raise RuntimeError(
                redact_secrets(
                    f"gemini-api agent status failed (exit={s_code}): {s_err.strip()}",
                    config=self._config,
                )
            )
        status_text, _ = _extract_interaction_text(s_out)
        if not status_text:
            raise RuntimeError("gemini-api agent status returned empty text.")
        return ResearchArtifact(
            goal=goal,
            summary=status_text[:_MAX_RESEARCH_SUMMARY_CHARS],
            backend="gemini_api_cli",
            interaction_id=interaction_id,
        )

    async def _default_sdk_or_router(self, goal: str, *, timeout_s: float) -> tuple[str, str]:
        if self._sdk_runner is not None:
            summary = await self._sdk_runner(goal, timeout_s=timeout_s)
            return summary, "google_genai_sdk"

        api_key = self._config.gemini_api_key.strip()
        if api_key:
            try:
                from google import genai

                client = genai.Client(api_key=api_key)
                try:
                    interaction = await asyncio.wait_for(
                        client.aio.interactions.create(
                            agent=_DEEP_RESEARCH_AGENT,
                            input=goal,
                            background=False,
                        ),
                        timeout=timeout_s,
                    )
                    text, _ = _extract_interaction_text(
                        interaction.model_dump()
                        if hasattr(interaction, "model_dump")
                        else interaction
                    )
                    if text:
                        return text, "google_genai_sdk"
                finally:
                    aio = getattr(client, "aio", None)
                    aclose = getattr(aio, "aclose", None)
                    if callable(aclose):
                        with contextlib.suppress(Exception):
                            await aclose()
                    sync_close = getattr(client, "close", None)
                    if callable(sync_close):
                        with contextlib.suppress(Exception):
                            sync_close()
            except Exception as exc:
                logger.warning(
                    "orchestra.research_genai_fallback_to_router err=%s",
                    redact_secrets(str(exc), config=self._config),
                )

        if self._router is not None:
            resp = await self._router.complete(
                [
                    ChatMessage(
                        role="system",
                        content=(
                            "Conduct concise technical pre-implementation research. "
                            "List concrete architecture decisions, constraints, and risks."
                        ),
                    ),
                    ChatMessage(role="user", content=goal),
                ],
                profile=TaskProfile.REASONING,
            )
            return resp.text, f"llm_router:{resp.provider}"

        raise RuntimeError("Neither google-genai Interactions API nor LLMRouter is configured.")

    async def _run_cdp_fallback(self, goal: str) -> ResearchArtifact:
        if self._browser is None:
            raise RuntimeError("BrowserHarness CDP fallback is unavailable.")
        raw_snap: Any = await self._browser.dom_snapshot()
        snap = raw_snap.output if hasattr(raw_snap, "output") else raw_snap
        if not isinstance(snap, dict):
            raise RuntimeError("BrowserHarness CDP snapshot returned invalid payload.")
        url = str(snap.get("url") or "")
        title = str(snap.get("title") or "")
        excerpt = str(snap.get("excerpt") or snap.get("text") or "").strip()
        if not excerpt:
            raise RuntimeError("BrowserHarness CDP snapshot returned empty excerpt.")
        summary = f"CDP reference ({title or url}): {excerpt}"[:_MAX_RESEARCH_SUMMARY_CHARS]
        sources = (url,) if url else ()
        return ResearchArtifact(
            goal=goal,
            summary=summary,
            backend="browser_cdp",
            sources=sources,
        )

    async def run_research(
        self,
        goal: str,
        *,
        workspace_root: Path,
        timeout_s: float = 60.0,
        allow_cdp_fallback: bool = False,
    ) -> ResearchArtifact:
        """Execute research via configured backend order with bounded error reporting."""
        del workspace_root
        mode = self._config.orchestra_research_backend.strip().lower()
        failures: list[str] = []

        if mode in {"auto", "cli"}:
            try:
                cli_res = await self._run_cli(goal, timeout_s=timeout_s)
                if cli_res is not None:
                    return cli_res
                if mode == "cli":
                    failures.append("cli: gemini-api executable not found on PATH")
            except Exception as exc:
                failures.append(f"cli: {redact_secrets(str(exc), config=self._config)}")
                if mode == "cli":
                    raise OrchestraResearchError("; ".join(failures)) from exc

        if mode in {"auto", "sdk", "router"}:
            try:
                summary, backend_tag = await self._default_sdk_or_router(goal, timeout_s=timeout_s)
                if summary.strip():
                    return ResearchArtifact(
                        goal=goal,
                        summary=summary.strip()[:_MAX_RESEARCH_SUMMARY_CHARS],
                        backend=backend_tag,
                    )
                failures.append("sdk: empty research summary")
            except Exception as exc:
                failures.append(f"sdk: {redact_secrets(str(exc), config=self._config)}")
                if mode in {"sdk", "router"}:
                    raise OrchestraResearchError("; ".join(failures)) from exc

        if allow_cdp_fallback or mode == "cdp":
            try:
                return await self._run_cdp_fallback(goal)
            except Exception as exc:
                failures.append(f"cdp: {redact_secrets(str(exc), config=self._config)}")

        detail = "; ".join(failures) if failures else "No research backend succeeded."
        raise OrchestraResearchError(detail)
