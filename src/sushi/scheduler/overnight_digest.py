"""Bounded opt-in overnight TODO processor and Morning Digest runner."""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sushi.body.path_jail import PathJailViolation, resolve_jailed_relative_path
from sushi.body.safety import ExecutionRequest, SafetyError, SafetyGate, SafetyTier
from sushi.core.config import SushiConfig
from sushi.core.context_packer import RepoDigestPacker, WebDigestExtractor
from sushi.core.memory import MemoryStore, MorningDigestRecord, OvernightTodoRecord
from sushi.core.redaction import redact_secrets
from sushi.core.router import ChatMessage, LLMRouter, TaskProfile
from sushi.verification.evidence import sanitize_untrusted_text

logger = logging.getLogger(__name__)

ALLOWED_OVERNIGHT_KINDS: frozenset[str] = frozenset({"read", "research", "draft"})
_DESTRUCTIVE_PATTERN = re.compile(
    r"\b(?:rm\s+-rf|del\s+/f|format\b|mkfs\b|drop\s+table|truncate\s+table|"
    r"shutdown\b|reboot\b|delete\s+all|powershell\s+-enc|cmd\s+/c)\b",
    re.IGNORECASE,
)


class OvernightTodoBlockedError(SafetyError):
    """Raised when an overnight TODO violates bounded read/research/draft policy."""

    def __init__(self, error_code: str, message: str) -> None:
        super().__init__(error_code, message)


class OvernightDigestRunner:
    """Opt-in bounded overnight TODO runner writing structured Morning Digests to SQLite/UI."""

    def __init__(
        self,
        *,
        config: SushiConfig,
        memory: MemoryStore,
        safety_gate: SafetyGate,
        router: LLMRouter | None = None,
        workspace_root: Path | None = None,
        broadcast_fn: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
        max_todos_per_run: int | None = None,
        max_wall_seconds: float = 120.0,
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self._config = config
        self._memory = memory
        self._safety_gate = safety_gate
        self._router = router
        self._workspace_root = (workspace_root or Path.cwd()).resolve()
        self._broadcast = broadcast_fn
        self._max_todos = max(1, max_todos_per_run or config.overnight_max_todos)
        self._max_wall_seconds = max(5.0, float(max_wall_seconds))
        self._now = now_fn or (lambda: datetime.now(UTC))
        self._repo_packer = RepoDigestPacker(max_total_chars=16_000, config=config)
        self._web_extractor = WebDigestExtractor(max_chars=12_000, config=config)

    async def run_once(self, *, force: bool = False) -> MorningDigestRecord | None:
        """Process queued overnight TODOs within bounds and persist a Morning Digest."""
        if not self._config.overnight_digest_enabled and not force:
            logger.debug("overnight_digest.skipped_disabled")
            return None

        queued = self._memory.list_overnight_todos(status="queued", limit=self._max_todos)
        started = time.monotonic()
        completed_count = 0
        failed_count = 0
        blocked_count = 0
        items: list[dict[str, Any]] = []

        for todo in queued:
            if (time.monotonic() - started) >= self._max_wall_seconds:
                logger.info("overnight_digest.wall_budget_reached")
                break

            self._memory.update_overnight_todo_status(todo.todo_id, "running")
            try:
                summary = await self._execute_bounded_todo(todo)
                self._memory.update_overnight_todo_status(
                    todo.todo_id,
                    "completed",
                    result_summary=summary,
                )
                completed_count += 1
                items.append(
                    {
                        "todo_id": todo.todo_id,
                        "title": todo.title,
                        "kind": todo.kind,
                        "status": "completed",
                        "summary": summary,
                    }
                )
            except (OvernightTodoBlockedError, SafetyError, PathJailViolation) as exc:
                err_code = getattr(exc, "error_code", "POLICY_BLOCKED")
                safe_msg = sanitize_untrusted_text(redact_secrets(str(exc), config=self._config))
                self._memory.update_overnight_todo_status(
                    todo.todo_id,
                    "blocked",
                    result_summary=safe_msg,
                    error_code=err_code,
                )
                blocked_count += 1
                items.append(
                    {
                        "todo_id": todo.todo_id,
                        "title": todo.title,
                        "kind": todo.kind,
                        "status": "blocked",
                        "error_code": err_code,
                        "summary": safe_msg,
                    }
                )
            except Exception as exc:
                safe_msg = sanitize_untrusted_text(redact_secrets(str(exc), config=self._config))
                self._memory.update_overnight_todo_status(
                    todo.todo_id,
                    "failed",
                    result_summary=safe_msg,
                    error_code=type(exc).__name__,
                )
                failed_count += 1
                items.append(
                    {
                        "todo_id": todo.todo_id,
                        "title": todo.title,
                        "kind": todo.kind,
                        "status": "failed",
                        "error_code": type(exc).__name__,
                        "summary": safe_msg,
                    }
                )

        now_dt = self._now()
        digest_date = now_dt.date().isoformat()
        md = self._format_digest_markdown(
            digest_date=digest_date,
            completed_count=completed_count,
            failed_count=failed_count,
            blocked_count=blocked_count,
            items=items,
        )
        record = self._memory.save_morning_digest(
            digest_date=digest_date,
            summary_markdown=md,
            completed_count=completed_count,
            failed_count=failed_count,
            blocked_count=blocked_count,
            items=items,
        )
        if self._broadcast is not None:
            await self._broadcast(
                {
                    "type": "morning_digest",
                    "digest_id": record.digest_id,
                    "digest_date": record.digest_date,
                    "summary_markdown": record.summary_markdown,
                    "completed_count": record.completed_count,
                    "failed_count": record.failed_count,
                    "blocked_count": record.blocked_count,
                    "items": record.items,
                    "created_at": record.created_at,
                }
            )
        return record

    async def _execute_bounded_todo(self, todo: OvernightTodoRecord) -> str:
        if todo.kind not in ALLOWED_OVERNIGHT_KINDS:
            raise OvernightTodoBlockedError(
                "DISALLOWED_TODO_KIND",
                f"Kind '{todo.kind}' is not allowed in overnight runner.",
            )
        if _DESTRUCTIVE_PATTERN.search(todo.prompt) or _DESTRUCTIVE_PATTERN.search(
            todo.target_path_or_url
        ):
            raise OvernightTodoBlockedError(
                "DESTRUCTIVE_INTENT_BLOCKED",
                "Overnight runner rejects destructive or shell-like instructions.",
            )

        req = ExecutionRequest(
            tool_name=f"overnight_{todo.kind}",
            tier_level=0,
            args={
                "todo_id": todo.todo_id,
                "kind": todo.kind,
                "target": todo.target_path_or_url,
                "shell": False,
            },
            session_id="overnight_digest",
            source="overnight_runner",
            summary=f"Overnight {todo.kind}: {todo.title}",
        )
        if self._safety_gate.classify(req) == SafetyTier.RED:
            raise OvernightTodoBlockedError(
                "SAFETY_GATE_RED_BLOCKED",
                "Overnight runner cannot execute Red-tier actions unattended.",
            )

        async def _run() -> str:
            context_text = await self._gather_read_context(todo)
            if todo.kind == "read":
                return context_text or f"Read completed for '{todo.title}'."
            return await self._synthesize_with_router(todo, context_text)

        result = await self._safety_gate.gate_and_execute(req, _run)
        if not result.ok:
            raise OvernightTodoBlockedError(
                result.error_code or "SAFETY_GATE_DENIED",
                "SafetyGate denied overnight TODO execution.",
            )
        return str(result.output or "").strip()

    async def _gather_read_context(self, todo: OvernightTodoRecord) -> str:
        target = todo.target_path_or_url.strip()
        if not target:
            return ""
        if target.lower().startswith(("http://", "https://")):
            web = await self._web_extractor.extract(target)
            return f"[{web.title or web.url}]\n{web.text[:2400]}"

        jailed, _, _ = resolve_jailed_relative_path(self._workspace_root, target)
        if jailed.is_dir():
            digest = self._repo_packer.pack(jailed)
            return digest.to_prompt_block()[:2400]
        if jailed.is_file():
            raw = jailed.read_text(encoding="utf-8", errors="replace")[:2400]
            return redact_secrets(raw, config=self._config)
        raise FileNotFoundError(f"Target not found in workspace: {target}")

    async def _synthesize_with_router(self, todo: OvernightTodoRecord, context_text: str) -> str:
        if self._router is None:
            base = f"[{todo.kind.upper()}] {todo.title}: {todo.prompt}"
            return f"{base}\n{context_text[:600]}".strip()

        user_prompt = (
            f"Task ({todo.kind}): {todo.title}\n"
            f"Instructions: {todo.prompt}\n"
        )
        if context_text:
            user_prompt += f"\nContext:\n{context_text}\n"
        resp = await self._router.complete(
            [
                ChatMessage(
                    role="system",
                    content=(
                        "You are Sushi's bounded overnight assistant. "
                        "Produce a concise, read-only research or draft summary. "
                        "Never propose destructive shell commands."
                    ),
                ),
                ChatMessage(role="user", content=user_prompt),
            ],
            profile=TaskProfile.FAST,
            max_tokens=512,
        )
        return resp.text.strip()

    @staticmethod
    def _format_digest_markdown(
        *,
        digest_date: str,
        completed_count: int,
        failed_count: int,
        blocked_count: int,
        items: list[dict[str, Any]],
    ) -> str:
        lines = [
            f"# Overnight Digest ({digest_date})",
            f"- Completed: {completed_count} | Blocked: {blocked_count} | Failed: {failed_count}",
        ]
        if not items:
            lines.append("- No queued overnight TODOs.")
            return "\n".join(lines)

        lines.append("")
        for item in items:
            title = sanitize_untrusted_text(str(item.get("title", "")))
            kind = str(item.get("kind", ""))
            status = str(item.get("status", ""))
            summary = sanitize_untrusted_text(str(item.get("summary", "")))[:280]
            lines.append(f"- **[{status.upper()}]** ({kind}) {title}: {summary}")
        return "\n".join(lines)
