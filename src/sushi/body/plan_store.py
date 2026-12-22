"""In-memory editable multi-step plan store for DRIVE & Orchestra confirmation (Phase 8 #14)."""

from __future__ import annotations

import threading
import uuid
from collections import OrderedDict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal

MAX_PLANS = 50
MAX_STEPS_PER_PLAN = 30
VALID_TIERS = frozenset({"green", "yellow", "red"})
PlanKind = Literal["drive", "orchestra"]
PlanStatus = Literal["draft", "approved", "cancelled"]


class PlanError(ValueError):
    """Raised on invalid plan transitions or step mutations."""


@dataclass(frozen=True, slots=True)
class PlanStep:
    """Single editable step displayed before multi-step DRIVE or Orchestra runs."""

    step_id: str
    title: str
    detail: str = ""
    tier: str = "yellow"
    tool_name: str = ""

    def to_dict(self) -> dict[str, str]:
        return {
            "step_id": self.step_id,
            "title": self.title,
            "detail": self.detail,
            "tier": self.tier,
            "tool_name": self.tool_name,
        }


@dataclass(slots=True)
class EditablePlan:
    """Draft/finalized multi-step plan awaiting user reorder/delete/confirm."""

    plan_id: str
    kind: PlanKind
    title: str
    session_id: str
    status: PlanStatus
    steps: list[PlanStep]
    created_at: str
    updated_at: str
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def has_red_step(self) -> bool:
        """True if any remaining step carries Red-tier risk."""
        return any(step.tier == "red" for step in self.steps)

    def to_dict(self) -> dict[str, Any]:
        return {
            "plan_id": self.plan_id,
            "kind": self.kind,
            "title": self.title,
            "session_id": self.session_id,
            "status": self.status,
            "has_red_step": self.has_red_step,
            "steps": [step.to_dict() for step in self.steps],
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "metadata": dict(self.metadata),
        }


def _clean_text(raw: Any, max_len: int) -> str:
    text = str(raw or "").replace("\r", " ").replace("\n", " ").strip()
    return text[:max_len]


def _normalize_step(raw: PlanStep | Mapping[str, Any], index: int) -> PlanStep:
    if isinstance(raw, PlanStep):
        sid = _clean_text(raw.step_id, 64) or f"step-{index + 1}"
        title = _clean_text(raw.title, 200) or f"Step {index + 1}"
        tier = raw.tier.strip().lower() if raw.tier else "yellow"
        return PlanStep(
            step_id=sid,
            title=title,
            detail=_clean_text(raw.detail, 400),
            tier=tier if tier in VALID_TIERS else "red",
            tool_name=_clean_text(raw.tool_name, 80),
        )
    sid = _clean_text(raw.get("step_id"), 64) or f"step-{index + 1}"
    title = _clean_text(raw.get("title"), 200) or f"Step {index + 1}"
    tier_raw = str(raw.get("tier") or "yellow").strip().lower()
    # Unknown tier fails closed to red
    tier = tier_raw if tier_raw in VALID_TIERS else "red"
    return PlanStep(
        step_id=sid,
        title=title,
        detail=_clean_text(raw.get("detail"), 400),
        tier=tier,
        tool_name=_clean_text(raw.get("tool_name"), 80),
    )


def default_orchestra_plan_steps(goal: str) -> list[dict[str, str]]:
    """Build default interactive preview steps for an Orchestra run."""
    short = _clean_text(goal, 80) or "project goal"
    return [
        {"step_id": "research", "title": f"Research context for: {short}", "tier": "green"},
        {"step_id": "scaffold", "title": "Scaffold spec & plan files", "tier": "yellow"},
        {"step_id": "build", "title": "Apply workspace code edits", "tier": "yellow"},
        {"step_id": "visual_qa", "title": "Capture & run visual QA check", "tier": "green"},
    ]


class EditablePlanStore:
    """Thread-safe bounded registry of draft plans pending user review."""

    def __init__(self, *, max_plans: int = MAX_PLANS) -> None:
        self._max_plans = max(5, int(max_plans))
        self._lock = threading.RLock()
        self._plans: OrderedDict[str, EditablePlan] = OrderedDict()

    def _get_draft_locked(self, plan_id: str) -> EditablePlan:
        plan = self._plans.get(plan_id)
        if plan is None:
            raise PlanError(f"Plan '{plan_id}' not found.")
        if plan.status != "draft":
            raise PlanError(f"Plan '{plan_id}' is already {plan.status} and cannot be edited.")
        return plan

    def create_plan(
        self,
        *,
        kind: PlanKind,
        title: str,
        steps: Sequence[PlanStep | Mapping[str, Any]],
        session_id: str = "default",
        metadata: Mapping[str, Any] | None = None,
        plan_id: str | None = None,
    ) -> EditablePlan:
        """Create and store a new draft plan ready for reorder/delete/confirm."""
        if kind not in ("drive", "orchestra"):
            raise PlanError(f"Unsupported plan kind '{kind}'.")
        if not steps:
            raise PlanError("Plan must contain at least one step.")
        if len(steps) > MAX_STEPS_PER_PLAN:
            raise PlanError(f"Plan cannot exceed {MAX_STEPS_PER_PLAN} steps.")

        norm_steps: list[PlanStep] = []
        seen_ids: set[str] = set()
        for idx, raw in enumerate(steps):
            step = _normalize_step(raw, idx)
            if step.step_id in seen_ids:
                raise PlanError(f"Duplicate step_id '{step.step_id}'.")
            seen_ids.add(step.step_id)
            norm_steps.append(step)

        now_iso = datetime.now(UTC).isoformat()
        pid = _clean_text(plan_id, 64) or f"plan-{uuid.uuid4().hex[:10]}"
        plan = EditablePlan(
            plan_id=pid,
            kind=kind,
            title=_clean_text(title, 180) or f"{kind.title()} Plan",
            session_id=_clean_text(session_id, 128) or "default",
            status="draft",
            steps=norm_steps,
            created_at=now_iso,
            updated_at=now_iso,
            metadata=dict(metadata or {}),
        )
        with self._lock:
            self._plans[pid] = plan
            self._plans.move_to_end(pid)
            while len(self._plans) > self._max_plans:
                self._plans.popitem(last=False)
            return plan

    def get_plan(self, plan_id: str) -> EditablePlan | None:
        with self._lock:
            return self._plans.get(plan_id)

    def list_pending(self, *, session_id: str | None = None) -> list[EditablePlan]:
        with self._lock:
            items = [p for p in self._plans.values() if p.status == "draft"]
            if session_id is not None:
                items = [p for p in items if p.session_id == session_id]
            return items

    def update_steps(self, plan_id: str, ordered_step_ids: Sequence[str]) -> EditablePlan:
        """Atomically reorder and/or delete draft steps; rejects injected or duplicate IDs."""
        with self._lock:
            plan = self._get_draft_locked(plan_id)
            by_id = {step.step_id: step for step in plan.steps}
            seen: set[str] = set()
            next_steps: list[PlanStep] = []
            for sid in ordered_step_ids:
                clean_id = str(sid or "").strip()
                if clean_id not in by_id:
                    raise PlanError(f"Unknown step_id '{clean_id}' cannot be added to plan.")
                if clean_id in seen:
                    raise PlanError(f"Duplicate step_id '{clean_id}' in reorder payload.")
                seen.add(clean_id)
                next_steps.append(by_id[clean_id])
            plan.steps = next_steps
            plan.updated_at = datetime.now(UTC).isoformat()
            return plan

    def delete_step(self, plan_id: str, step_id: str) -> EditablePlan:
        with self._lock:
            plan = self._get_draft_locked(plan_id)
            target = str(step_id or "").strip()
            remaining = [s for s in plan.steps if s.step_id != target]
            if len(remaining) == len(plan.steps):
                raise PlanError(f"Step '{target}' not found in plan '{plan_id}'.")
            plan.steps = remaining
            plan.updated_at = datetime.now(UTC).isoformat()
            return plan

    def move_step(
        self, plan_id: str, step_id: str, direction: Literal["up", "down"]
    ) -> EditablePlan:
        with self._lock:
            plan = self._get_draft_locked(plan_id)
            target = str(step_id or "").strip()
            idx = next((i for i, s in enumerate(plan.steps) if s.step_id == target), -1)
            if idx < 0:
                raise PlanError(f"Step '{target}' not found in plan '{plan_id}'.")
            swap_idx = idx - 1 if direction == "up" else idx + 1
            if 0 <= swap_idx < len(plan.steps):
                plan.steps[idx], plan.steps[swap_idx] = plan.steps[swap_idx], plan.steps[idx]
                plan.updated_at = datetime.now(UTC).isoformat()
            return plan

    def confirm_plan(self, plan_id: str) -> EditablePlan:
        with self._lock:
            plan = self._get_draft_locked(plan_id)
            if not plan.steps:
                raise PlanError("Cannot start a plan with zero remaining steps.")
            plan.status = "approved"
            plan.updated_at = datetime.now(UTC).isoformat()
            return plan

    def cancel_plan(self, plan_id: str) -> EditablePlan:
        with self._lock:
            plan = self._get_draft_locked(plan_id)
            plan.status = "cancelled"
            plan.updated_at = datetime.now(UTC).isoformat()
            return plan
