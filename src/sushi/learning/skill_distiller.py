"""Approval-gated runtime SKILL.md distiller triggered on multi-step Verification PASS."""

from __future__ import annotations

import inspect
import logging
import re
import subprocess
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sushi.body.path_jail import is_symlink_or_junction
from sushi.body.safety import SafetyGate
from sushi.core.config import SecurityPolicyError, SushiConfig
from sushi.core.memory import ApprovalError, MemoryStore, SkillDraftRecord
from sushi.core.redaction import redact_secrets, scrub_child_env
from sushi.learning.skill_loader import DEFAULT_LOCKFILE_PATH, upsert_skill_lockfile_entry
from sushi.learning.skill_scanner import MAX_DESCRIPTION_CHARS, SkillScanner

logger = logging.getLogger(__name__)

_SLUG_CLEAN_RE = re.compile(r"[^a-z0-9]+")
_VALID_SKILL_NAME_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


@dataclass(frozen=True, slots=True)
class DistillationCandidate:
    """Verified multi-step or repeated workflow eligible for procedural skill drafting."""

    task_id: str
    session_id: str
    goal: str
    tool_calls: tuple[str, ...]
    steps_summary: str
    repetition_count: int = 1


def _slugify_goal(goal: str) -> str:
    tokens = _SLUG_CLEAN_RE.sub("-", goal.lower()).strip("-")
    parts = [p for p in tokens.split("-") if p][:5]
    slug = "-".join(parts) or "learned-workflow"
    return slug[:48].strip("-")


def _default_git_commit(file_path: Path, message: str) -> None:
    repo_root = file_path.parent
    for parent in file_path.parents:
        if (parent / ".git").exists():
            repo_root = parent
            break
    else:
        return
    env = scrub_child_env()
    rel_path = file_path.relative_to(repo_root).as_posix()
    subprocess.run(
        ["git", "-C", str(repo_root), "add", "--", rel_path],
        env=env,
        shell=False,
        capture_output=True,
        text=True,
        timeout=15.0,
        check=False,
    )
    subprocess.run(
        ["git", "-C", str(repo_root), "commit", "-m", message, "--", rel_path],
        env=env,
        shell=False,
        capture_output=True,
        text=True,
        timeout=15.0,
        check=False,
    )


class SkillDistiller:
    """Drafts `agentskills.io` SKILL.md files behind static scan + Red `skills.write_approval`."""

    def __init__(
        self,
        *,
        config: SushiConfig,
        memory: MemoryStore,
        safety_gate: SafetyGate | None = None,
        skills_dir: Path | None = None,
        scanner: SkillScanner | None = None,
        lockfile_path: Path | None = None,
        git_commit_fn: Callable[[Path, str], None] | None = None,
        on_draft_proposed: Callable[[dict[str, Any]], Awaitable[None] | None] | None = None,
    ) -> None:
        self._config = config
        self._memory = memory
        self._safety_gate = safety_gate
        self._skills_dir = skills_dir or Path("skills") / "learned"
        self._scanner = scanner or SkillScanner()
        self._lockfile_path: Path | None = (
            lockfile_path
            if lockfile_path is not None
            else (DEFAULT_LOCKFILE_PATH if skills_dir is None else None)
        )
        self._explicit_lockfile = lockfile_path is not None
        self._git_commit_fn = git_commit_fn or _default_git_commit
        self._on_draft_proposed = on_draft_proposed

    def should_distill(self, candidate: DistillationCandidate) -> bool:
        """Return True only for novel multi-step (`>= 2` tools) or repeated (`>= 2`) tasks."""
        if not candidate.goal.strip():
            return False
        if len(candidate.tool_calls) >= 2:
            return True
        return candidate.repetition_count >= 2

    def draft_skill_markdown(
        self,
        candidate: DistillationCandidate,
    ) -> tuple[str, str, str]:
        """Return `(skill_name, description, content_md)` compliant with `agentskills.io`."""
        skill_name = _slugify_goal(candidate.goal)
        clean_goal = " ".join(redact_secrets(candidate.goal, config=self._config).split())
        raw_desc = (
            f"Use when repeating workflow: {clean_goal[:180]}. "
            "Don't use for single-step queries or unrelated tasks."
        )
        if len(raw_desc) >= MAX_DESCRIPTION_CHARS:
            raw_desc = raw_desc[: MAX_DESCRIPTION_CHARS - 4] + "..."

        tools_list = ", ".join(candidate.tool_calls) if candidate.tool_calls else "verified-steps"
        safe_summary = redact_secrets(candidate.steps_summary.strip(), config=self._config)
        content_md = (
            "---\n"
            f"name: {skill_name}\n"
            f"description: >-\n  {raw_desc}\n"
            "disable-model-invocation: true\n"
            "---\n\n"
            f"# {skill_name}\n\n"
            f"## Goal\n{clean_goal}\n\n"
            f"## Observed Tools\n{tools_list}\n\n"
            f"## Procedure\n{safe_summary or 'Execute verified workflow steps.'}\n"
        )
        return skill_name, raw_desc, content_md

    async def _emit_proposed(self, draft: SkillDraftRecord) -> None:
        if self._on_draft_proposed is None:
            return
        payload: dict[str, Any] = {
            "type": "skill_draft_proposed",
            "draft_id": draft.draft_id,
            "request_id": draft.approval_request_id,
            "skill_name": draft.skill_name,
            "description": draft.description,
            "scan_passed": draft.scan_passed,
        }
        try:
            res = self._on_draft_proposed(payload)
            if inspect.isawaitable(res):
                await res
        except Exception:
            logger.exception("skill_distiller.emit_failed draft_id=%s", draft.draft_id)

    def _validate_target_path(self, skill_name: str) -> Path:
        if not _VALID_SKILL_NAME_RE.fullmatch(skill_name) or len(skill_name) > 64:
            raise ApprovalError(
                f"Invalid skill name '{skill_name}': must be lowercase [a-z0-9-] slug."
            )
        if is_symlink_or_junction(self._skills_dir):
            raise ApprovalError(f"Skills root '{self._skills_dir}' cannot be a symlink/junction.")
        base_dir = self._skills_dir.resolve()
        unres_dir = self._skills_dir / skill_name
        if is_symlink_or_junction(unres_dir):
            raise ApprovalError(f"Skill directory '{unres_dir}' cannot be a symlink/junction.")
        unres_file = unres_dir / "SKILL.md"
        if is_symlink_or_junction(unres_file):
            raise ApprovalError(f"Skill file '{unres_file}' cannot be a symlink/junction.")
        target_path = unres_file.resolve()
        if not target_path.is_relative_to(base_dir):
            raise ApprovalError(f"Skill path '{target_path}' escapes '{base_dir}'.")
        return target_path

    async def propose_custom_draft(
        self,
        *,
        skill_name: str,
        content_md: str,
        session_id: str,
    ) -> SkillDraftRecord:
        """Scan a proposed SKILL.md draft and queue a Red approval card if safe."""
        if not self._config.skills_write_approval:
            raise SecurityPolicyError(
                "SUSHI_SKILLS_WRITE_APPROVAL is permanently locked to true."
            )
        target_path = self._validate_target_path(skill_name)
        scan = self._scanner.scan(
            content_md,
            expected_dir_name=skill_name,
            require_disable_model_invocation=True,
        )
        findings_dicts = [
            {
                "rule_id": f.rule_id,
                "severity": f.severity,
                "message": f.message,
                "line": f.line,
            }
            for f in scan.findings
        ]

        if not scan.passed:
            rejected = self._memory.save_skill_draft(
                skill_name=skill_name,
                skill_path=str(target_path),
                description=scan.description or "Rejected skill draft",
                content_md=content_md,
                scan_passed=False,
                scan_findings=findings_dicts,
                approval_request_id=None,
                status="rejected_scan",
            )
            self._memory.log_audit(
                "skill_draft_rejected_scan",
                "skill_distiller",
                {
                    "draft_id": rejected.draft_id,
                    "skill_name": skill_name,
                    "findings": findings_dicts,
                },
            )
            return rejected

        approval = self._memory.create_pending_approval(
            session_id=session_id,
            tier="red",
            action="skill_write",
            summary=f"Approve new learned skill '{skill_name}'",
            details={
                "skill_name": skill_name,
                "skill_path": str(target_path),
                "description": scan.description,
                "scan_passed": True,
            },
            ttl_seconds=self._config.approval_ttl_s,
        )
        draft = self._memory.save_skill_draft(
            skill_name=skill_name,
            skill_path=str(target_path),
            description=scan.description,
            content_md=content_md,
            scan_passed=True,
            scan_findings=(),
            approval_request_id=approval.request_id,
            status="pending",
        )
        if self._safety_gate is not None and self._safety_gate._on_approval_request is not None:
            try:
                res = self._safety_gate._on_approval_request(
                    {
                        "type": "approval_request",
                        "request_id": approval.request_id,
                        "session_id": approval.session_id,
                        "tier": approval.tier,
                        "action": approval.action,
                        "summary": approval.summary,
                        "details": approval.details,
                        "expires_at": approval.expires_at,
                    }
                )
                if inspect.isawaitable(res):
                    await res
            except Exception:
                logger.exception("skill_distiller.approval_emit_failed draft_id=%s", draft.draft_id)
        await self._emit_proposed(draft)
        return draft

    async def propose_from_verification_pass(
        self,
        candidate: DistillationCandidate,
    ) -> SkillDraftRecord | None:
        """Evaluate Stage 3 PASS candidate; draft, scan, and queue Red approval if eligible."""
        if not self.should_distill(candidate):
            return None
        skill_name, _desc, content_md = self.draft_skill_markdown(candidate)
        return await self.propose_custom_draft(
            skill_name=skill_name,
            content_md=content_md,
            session_id=candidate.session_id,
        )

    def resolve_draft_approval(
        self,
        draft_id: str,
        *,
        decision: str,
        allow_overwrite: bool = False,
    ) -> SkillDraftRecord:
        """Apply approved draft to disk + Git audit trail, or mark denied fail-closed."""
        if not self._config.skills_write_approval:
            raise SecurityPolicyError(
                "SUSHI_SKILLS_WRITE_APPROVAL is permanently locked to true."
            )
        draft = self._memory.get_skill_draft(draft_id)
        if draft is None:
            raise ApprovalError(f"Unknown skill draft '{draft_id}'.")
        if not draft.scan_passed or draft.status == "rejected_scan":
            raise ApprovalError(f"Skill draft '{draft_id}' failed static security scan.")
        if draft.approval_request_id is None:
            raise ApprovalError(f"Skill draft '{draft_id}' has no approval request.")

        if decision.strip().lower() == "approve":
            target_path = self._validate_target_path(draft.skill_name)
            if not allow_overwrite and target_path.exists():
                raise ApprovalError(
                    f"Skill '{draft.skill_name}' already exists; "
                    "overwriting requires allow_overwrite=True."
                )

        resolved = self._memory.resolve_approval(draft.approval_request_id, decision=decision)
        if resolved.status != "approved":
            updated = self._memory.update_skill_draft_status(draft_id, status="denied")
            assert updated is not None
            return updated

        # Defense-in-depth re-scan & path/symlink jail before writing
        re_scan = self._scanner.scan(
            draft.content_md,
            expected_dir_name=draft.skill_name,
            require_disable_model_invocation=True,
        )
        if not re_scan.passed:
            self._memory.update_skill_draft_status(draft_id, status="rejected_scan")
            raise ApprovalError(f"Skill draft '{draft_id}' failed pre-write security re-scan.")

        target_path = self._validate_target_path(draft.skill_name)
        if not allow_overwrite and target_path.exists():
            raise ApprovalError(
                f"Skill '{draft.skill_name}' already exists; "
                "overwriting requires allow_overwrite=True."
            )

        target_path.parent.mkdir(parents=True, exist_ok=True)
        target_path.write_text(draft.content_md, encoding="utf-8")
        if self._lockfile_path is not None and (
            self._explicit_lockfile
            or (
                self._lockfile_path.is_file()
                and target_path.resolve().is_relative_to(
                    self._lockfile_path.parent.resolve()
                )
            )
        ):
            upsert_skill_lockfile_entry(
                self._lockfile_path,
                skill_dir=target_path.parent,
                repo_root=self._lockfile_path.parent,
                source="local",
                source_type="learned",
                commit="local",
                ast10_tier="red",
            )
        try:
            self._git_commit_fn(
                target_path, f"chore(skills): approve learned skill {draft.skill_name}"
            )
        except Exception as exc:
            logger.warning("skill_distiller.git_audit_failed err=%s", exc)

        updated = self._memory.update_skill_draft_status(draft_id, status="approved")
        assert updated is not None
        self._memory.log_audit(
            "skill_draft_approved",
            "skill_distiller",
            {"draft_id": draft_id, "skill_name": draft.skill_name, "path": str(target_path)},
        )
        return updated
