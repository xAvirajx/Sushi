"""Correction learner (#3): turns user takeovers into Red-gated memory or skill proposals."""

from __future__ import annotations

import inspect
import logging
import secrets
import threading
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any

from sushi.core.config import SecurityPolicyError, SushiConfig
from sushi.core.memory import ApprovalRecord, MemoryStore
from sushi.core.redaction import redact_secrets
from sushi.learning.skill_distiller import DistillationCandidate, SkillDistiller
from sushi.safety.app_trust import AppTrustManager

logger = logging.getLogger(__name__)

CORRECTION_QUESTION = "Remember this for next time?"
_MAX_PENDING_PROMPTS = 20
_MAX_SUMMARY_CHARS = 360
_MAX_NOTE_CHARS = 480


def _clean_text(text: str, *, config: SushiConfig, max_chars: int) -> str:
    compact = " ".join(str(text or "").split())
    return redact_secrets(compact[:max_chars], config=config)


@dataclass(frozen=True, slots=True)
class CorrectionPrompt:
    """Bounded, redacted prompt generated after a user takeover/Double-Esc/Stop event."""

    prompt_id: str
    reason: str
    process_name: str
    window_title: str
    summary: str
    session_id: str
    question: str = CORRECTION_QUESTION
    status: str = "recording"  # recording|awaiting_decision|proposed_*|dismissed|rejected_scan
    manual_note: str = ""
    created_at: str = ""
    approval_request_id: str | None = None
    draft_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize for WebSocket events and HTTP responses."""
        return {
            "prompt_id": self.prompt_id,
            "reason": self.reason,
            "process_name": self.process_name,
            "window_title": self.window_title,
            "summary": self.summary,
            "session_id": self.session_id,
            "question": self.question,
            "status": self.status,
            "manual_note": self.manual_note,
            "created_at": self.created_at,
            "approval_request_id": self.approval_request_id,
            "draft_id": self.draft_id,
        }


class CorrectionLearner:
    """Hooks takeover/Double-Esc/Stop events and routes approved learnings via Red approval."""

    def __init__(
        self,
        *,
        config: SushiConfig,
        memory: MemoryStore,
        skill_distiller: SkillDistiller,
        app_trust: AppTrustManager | None = None,
        on_prompt: Callable[[dict[str, Any]], Awaitable[None] | None] | None = None,
        on_approval_event: Callable[[dict[str, Any]], Awaitable[None] | None] | None = None,
        max_prompts: int = _MAX_PENDING_PROMPTS,
    ) -> None:
        self._config = config
        self._memory = memory
        self._skill_distiller = skill_distiller
        self._app_trust = app_trust
        self._on_prompt = on_prompt
        self._on_approval_event = on_approval_event
        self._max_prompts = max(1, int(max_prompts))

        self._lock = threading.Lock()
        self._prompts: OrderedDict[str, CorrectionPrompt] = OrderedDict()
        self._active_prompt_id: str | None = None

    def _is_app_allowed(self, process_name: str, window_title: str) -> bool:
        if self._app_trust is None:
            return True
        if not process_name and not window_title:
            return True
        policy = self._app_trust.evaluate(process_name=process_name, window_title=window_title)
        return policy.capture_allowed and policy.act_allowed

    def _approval_dict(self, rec: ApprovalRecord) -> dict[str, Any]:
        return {
            "type": "approval_request",
            "request_id": rec.request_id,
            "session_id": rec.session_id,
            "tier": rec.tier,
            "action": rec.action,
            "summary": rec.summary,
            "details": rec.details,
            "status": rec.status,
            "expires_at": rec.expires_at,
        }

    async def _emit(
        self,
        callback: Callable[[dict[str, Any]], Awaitable[None] | None] | None,
        payload: dict[str, Any],
    ) -> None:
        if callback is None:
            return
        try:
            res = callback(payload)
            if inspect.isawaitable(res):
                await res
        except Exception as exc:
            logger.warning(
                "correction_learner.emit_failed type=%s err=%s", payload.get("type"), exc
            )

    def record_takeover(
        self,
        *,
        reason: str,
        process_name: str = "",
        window_title: str = "",
        action_summary: str = "",
        session_id: str = "default",
    ) -> CorrectionPrompt | None:
        """Record a takeover/Double-Esc/Stop event; skips blocked apps and deduplicates."""
        clean_proc = str(process_name or "").strip()
        clean_title = _clean_text(window_title, config=self._config, max_chars=180)
        if not self._is_app_allowed(clean_proc, clean_title):
            logger.debug(
                "correction_learner.skipped_trust_policy proc=%s reason=%s",
                clean_proc,
                reason,
            )
            return None

        clean_summary = _clean_text(
            action_summary or f"User stepped in ({reason}).",
            config=self._config,
            max_chars=_MAX_SUMMARY_CHARS,
        )
        clean_reason = str(reason or "takeover").strip()[:64]
        clean_session = str(session_id or "default").strip()[:128]

        with self._lock:
            if self._active_prompt_id and self._active_prompt_id in self._prompts:
                existing = self._prompts[self._active_prompt_id]
                if existing.status == "recording":
                    updated = replace(
                        existing,
                        reason=clean_reason,
                        process_name=clean_proc or existing.process_name,
                        window_title=clean_title or existing.window_title,
                        summary=clean_summary if action_summary else existing.summary,
                    )
                    self._prompts[existing.prompt_id] = updated
                    return updated

            prompt_id = f"corr-{secrets.token_hex(6)}"
            prompt = CorrectionPrompt(
                prompt_id=prompt_id,
                reason=clean_reason,
                process_name=clean_proc,
                window_title=clean_title,
                summary=clean_summary,
                session_id=clean_session,
                created_at=datetime.now(UTC).isoformat(),
                status="recording",
            )
            self._prompts[prompt_id] = prompt
            self._active_prompt_id = prompt_id
            while len(self._prompts) > self._max_prompts:
                self._prompts.popitem(last=False)
            return prompt

    async def complete_takeover(
        self,
        *,
        prompt_id: str | None = None,
        manual_note: str = "",
    ) -> CorrectionPrompt | None:
        """Finalize an active takeover and emit one 'Remember this for next time?' prompt."""
        clean_note = _clean_text(manual_note, config=self._config, max_chars=_MAX_NOTE_CHARS)
        with self._lock:
            target_id = prompt_id or self._active_prompt_id
            if not target_id or target_id not in self._prompts:
                return None
            existing = self._prompts[target_id]
            if existing.status != "recording":
                return existing
            merged_summary = existing.summary
            if clean_note and clean_note not in merged_summary:
                merged_summary = _clean_text(
                    f"{existing.summary} | Correction: {clean_note}",
                    config=self._config,
                    max_chars=_MAX_SUMMARY_CHARS,
                )
            updated = replace(
                existing,
                summary=merged_summary,
                manual_note=clean_note or existing.manual_note,
                status="awaiting_decision",
            )
            self._prompts[target_id] = updated
            if self._active_prompt_id == target_id:
                self._active_prompt_id = None

        await self._emit(
            self._on_prompt,
            {
                "type": "correction_learn_prompt",
                **updated.to_dict(),
            },
        )
        return updated

    def list_prompts(self, *, include_resolved: bool = False) -> list[dict[str, Any]]:
        """List pending correction prompts newest-first."""
        with self._lock:
            items = list(self._prompts.values())
        items.reverse()
        if not include_resolved:
            items = [p for p in items if p.status == "awaiting_decision"]
        return [p.to_dict() for p in items]

    def get_prompt(self, prompt_id: str) -> CorrectionPrompt | None:
        """Fetch a correction prompt by ID."""
        with self._lock:
            return self._prompts.get(prompt_id)

    async def decide(
        self,
        prompt_id: str,
        *,
        decision: str,
        note: str = "",
        goal: str = "",
        steps_summary: str = "",
    ) -> dict[str, Any]:
        """Route user choice through Red-gated MemoryStore or SkillDistiller, or dismiss."""
        clean_decision = str(decision or "").strip().lower()
        if clean_decision not in {"dismiss", "remember_memory", "remember_skill"}:
            raise ValueError(f"Unsupported correction decision '{decision}'.")

        with self._lock:
            prompt = self._prompts.get(prompt_id)
        if prompt is None:
            raise KeyError(f"Unknown correction prompt '{prompt_id}'.")

        if clean_decision == "dismiss":
            updated = replace(prompt, status="dismissed")
            with self._lock:
                self._prompts[prompt_id] = updated
            return {"ok": True, "status": "dismissed", "prompt": updated.to_dict()}

        if clean_decision == "remember_memory":
            if not self._config.memory_write_approval:
                raise SecurityPolicyError(
                    "SUSHI_MEMORY_WRITE_APPROVAL is permanently locked to true."
                )
            learning_text = _clean_text(
                note or prompt.manual_note or prompt.summary,
                config=self._config,
                max_chars=_MAX_NOTE_CHARS,
            )
            existing_memory, _user_md = self._memory.read_curated_memory()
            app_hint = f" ({prompt.process_name})" if prompt.process_name else ""
            bullet = f"- Correction{app_hint}: {learning_text}"
            new_content = (
                f"{existing_memory.rstrip()}\n{bullet}\n"
                if existing_memory.strip()
                else f"{bullet}\n"
            )
            approval = self._memory.propose_tier3_write(
                session_id=prompt.session_id,
                target_file="MEMORY.md",
                new_content=new_content,
                summary=f"Save correction learning{app_hint}: {learning_text[:100]}",
                ttl_seconds=self._config.approval_ttl_s,
            )
            approval_payload = self._approval_dict(approval)
            updated = replace(
                prompt,
                status="proposed_memory",
                manual_note=learning_text,
                approval_request_id=approval.request_id,
            )
            with self._lock:
                self._prompts[prompt_id] = updated
            await self._emit(self._on_approval_event, approval_payload)
            return {
                "ok": True,
                "target": "memory",
                "status": "pending_approval",
                "approval": approval_payload,
                "prompt": updated.to_dict(),
            }

        # remember_skill -> SkillDistiller -> SkillScanner -> Red approval
        if not self._config.skills_write_approval:
            raise SecurityPolicyError(
                "SUSHI_SKILLS_WRITE_APPROVAL is permanently locked to true."
            )
        safe_goal = _clean_text(
            goal or prompt.manual_note or prompt.summary or "learned correction",
            config=self._config,
            max_chars=180,
        )
        safe_steps = redact_secrets(
            str(steps_summary or prompt.manual_note or prompt.summary).strip(),
            config=self._config,
        )
        candidate = DistillationCandidate(
            task_id=prompt.prompt_id,
            session_id=prompt.session_id,
            goal=safe_goal,
            tool_calls=("user_correction", prompt.process_name or "desktop"),
            steps_summary=safe_steps,
            repetition_count=2,
        )
        skill_name, _desc, content_md = self._skill_distiller.draft_skill_markdown(candidate)
        draft = await self._skill_distiller.propose_custom_draft(
            skill_name=skill_name,
            content_md=content_md,
            session_id=prompt.session_id,
        )
        if not draft.scan_passed:
            updated = replace(prompt, status="rejected_scan", draft_id=draft.draft_id)
            with self._lock:
                self._prompts[prompt_id] = updated
            return {
                "ok": False,
                "target": "skill",
                "status": "rejected_scan",
                "scan_passed": False,
                "draft_id": draft.draft_id,
                "approval": None,
                "prompt": updated.to_dict(),
            }

        approval_info: dict[str, Any] | None = None
        if draft.approval_request_id:
            for pending_rec in self._memory.list_pending_approvals():
                if pending_rec.request_id == draft.approval_request_id:
                    approval_info = self._approval_dict(pending_rec)
                    break
        updated = replace(
            prompt,
            status="proposed_skill",
            draft_id=draft.draft_id,
            approval_request_id=draft.approval_request_id,
        )
        with self._lock:
            self._prompts[prompt_id] = updated
        return {
            "ok": True,
            "target": "skill",
            "status": "pending_approval",
            "scan_passed": True,
            "draft_id": draft.draft_id,
            "approval": approval_info,
            "prompt": updated.to_dict(),
        }
