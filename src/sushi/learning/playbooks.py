"""Curated Windows playbook library with dry-run self-test and Vision self-repair."""

from __future__ import annotations

import base64
import copy
import hmac
import inspect
import json
import logging
import re
import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, Protocol

from sushi.body.safety import SafetyTier
from sushi.body.vision_grounding import (
    CapturedFrame,
    VisionGroundingError,
    VisionPrivacyBlockedError,
    VisionTarget,
    is_sensitive_window_title,
)
from sushi.core.redaction import redact_secrets
from sushi.learning.skill_scanner import MAX_DESCRIPTION_CHARS, SkillScanner
from sushi.verification.checks import run_deterministic_checks
from sushi.verification.evidence import capture_evidence
from sushi.verification.models import VerificationSpec, VerificationStatus
from sushi.verification.pipeline import AttemptOutcome, VerificationPipeline

if TYPE_CHECKING:
    from sushi.core.memory import MemoryStore

logger = logging.getLogger(__name__)

RED_REPAIR_TTL_SECONDS = 120
DEFAULT_CATALOG_DIR = Path(__file__).resolve().parent / "playbook_catalog"
_SELECTOR_KEYS = frozenset(
    {"control_type", "name", "automation_id", "class_name", "xpath", "css"}
)
_SLUG_NORMALIZE_RE = re.compile(r"[^a-z0-9]+")


class PlaybookError(RuntimeError):
    """Base structured error raised by the playbook library."""

    def __init__(self, error_code: str, message: str) -> None:
        self.error_code = error_code
        self.message = message
        super().__init__(f"[{error_code}] {message}")


class PlaybookNotFoundError(PlaybookError):
    """Raised when a requested playbook ID does not exist in the catalog."""

    def __init__(self, playbook_id: str) -> None:
        super().__init__("PLAYBOOK_NOT_FOUND", f"Unknown playbook '{playbook_id}'.")


class PlaybookRepairError(PlaybookError):
    """Raised fail-closed when a repair proposal cannot be applied or verified."""

    def __init__(self, message: str) -> None:
        super().__init__("PLAYBOOK_REPAIR_REJECTED", message)


class VisionGrounderProtocol(Protocol):
    """Structural interface compatible with `VisionGroundingEngine.ground_target`."""

    async def ground_target(
        self,
        instruction: str,
        *,
        frame: CapturedFrame | None = None,
        hwnd: int | None = None,
        window_title: str = "",
        monitor_id: int = 1,
    ) -> tuple[VisionTarget, CapturedFrame] | VisionTarget: ...


SelectorResolver = Callable[
    ["PlaybookDefinition", "PlaybookStep"],
    Awaitable[bool | Mapping[str, Any]] | bool | Mapping[str, Any],
]
ApprovalVerifier = Callable[["PlaybookRepairProposal", str | None], bool]


def _default_now() -> datetime:
    return datetime.now(UTC)


def _format_iso(dt: datetime) -> str:
    return dt.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _parse_iso(raw: str) -> datetime:
    cleaned = raw.strip()
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    parsed = datetime.fromisoformat(cleaned)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _normalize_playbook_id(raw_id: str) -> str:
    slug = _SLUG_NORMALIZE_RE.sub("-", raw_id.strip().lower()).strip("-")
    return slug


def _normalize_risk_tier(raw_tier: str) -> str:
    """Normalize tier to playbook vocabulary (`green|amber|red`) via `SafetyTier`."""
    tier = SafetyTier.normalize(raw_tier)
    if tier == SafetyTier.GREEN:
        return "green"
    if tier == SafetyTier.RED:
        return "red"
    return "amber"


def _detect_image_mime(image_bytes: bytes) -> Literal["image/png", "image/jpeg"]:
    if image_bytes.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    return "image/png"


def _frame_from_bytes(image_bytes: bytes, *, window_title: str) -> CapturedFrame:
    mime_type = _detect_image_mime(image_bytes)
    width = 1
    height = 1
    if mime_type == "image/png" and len(image_bytes) >= 24 and image_bytes[12:16] == b"IHDR":
        width = max(1, int.from_bytes(image_bytes[16:20], "big"))
        height = max(1, int.from_bytes(image_bytes[20:24], "big"))
    return CapturedFrame(
        mime_type=mime_type,
        data_b64=base64.b64encode(image_bytes).decode("ascii"),
        width=width,
        height=height,
        left=0,
        top=0,
        capture_width=width,
        capture_height=height,
        dpi_scale=1.0,
        monitor_id=1,
        window_title=window_title,
        hwnd=0,
    )


def _default_selector_valid(selector: Mapping[str, Any]) -> bool:
    if not selector:
        return False
    return any(
        key in selector and str(selector[key]).strip() for key in _SELECTOR_KEYS
    )


@dataclass(frozen=True, slots=True)
class PlaybookStep:
    """Single UI automation step inside a curated or repaired playbook."""

    step_id: str
    action: str
    description: str
    uia_selector: dict[str, Any]
    vision_hint: str
    expected_state: str
    risk_tier: str = "green"

    def to_dict(self) -> dict[str, Any]:
        return {
            "step_id": self.step_id,
            "action": self.action,
            "description": self.description,
            "uia_selector": copy.deepcopy(self.uia_selector),
            "vision_hint": self.vision_hint,
            "expected_state": self.expected_state,
            "risk_tier": self.risk_tier,
        }


@dataclass(frozen=True, slots=True)
class PlaybookVerifyCheck:
    """Deterministic verification assertion associated with a playbook."""

    check_id: str
    description: str
    kind: str
    target: str = ""
    expected: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "check_id": self.check_id,
            "description": self.description,
            "kind": self.kind,
            "target": self.target,
            "expected": self.expected,
        }


@dataclass(frozen=True, slots=True)
class PlaybookDefinition:
    """Immutable view of a playbook with overlay and enablement metadata."""

    id: str
    name: str
    app: str
    description: str
    risk_tier: str
    steps: tuple[PlaybookStep, ...]
    verify_checks: tuple[PlaybookVerifyCheck, ...]
    enabled: bool = False
    source: str = "catalog"
    version: int = 1
    negative_trigger: str = "Don't use for unrelated apps or unapproved destructive actions."

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "app": self.app,
            "description": self.description,
            "risk_tier": self.risk_tier,
            "steps": [step.to_dict() for step in self.steps],
            "verify_checks": [chk.to_dict() for chk in self.verify_checks],
            "enabled": self.enabled,
            "source": self.source,
            "version": self.version,
            "negative_trigger": self.negative_trigger,
        }


@dataclass(frozen=True, slots=True)
class StepCheckOutcome:
    """Outcome of checking a single playbook step during dry-run self-test."""

    step_id: str
    selector_found: bool
    check_ok: bool
    message: str
    repaired_selector: dict[str, Any] | None = None
    proposal_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "step_id": self.step_id,
            "selector_found": self.selector_found,
            "check_ok": self.check_ok,
            "message": self.message,
            "repaired_selector": (
                copy.deepcopy(self.repaired_selector)
                if self.repaired_selector is not None
                else None
            ),
            "proposal_id": self.proposal_id,
        }


@dataclass(slots=True)
class PlaybookRepairProposal:
    """Red-tier pending repair proposal generated by Vision grounding (never auto-applied)."""

    proposal_id: str
    playbook_id: str
    step_id: str
    old_selector: dict[str, Any]
    proposed_selector: dict[str, Any]
    vision_hint: str
    confidence: float
    reason: str
    status: str = "pending_red_approval"
    risk_tier: str = "red"
    red_ttl_seconds: int = RED_REPAIR_TTL_SECONDS
    created_at: str = ""
    expires_at: str = ""
    resolved_at: str | None = None
    approval_request_id: str | None = None
    skill_draft_id: str | None = None
    scan_passed: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "proposal_id": self.proposal_id,
            "playbook_id": self.playbook_id,
            "step_id": self.step_id,
            "old_selector": copy.deepcopy(self.old_selector),
            "proposed_selector": copy.deepcopy(self.proposed_selector),
            "vision_hint": self.vision_hint,
            "confidence": self.confidence,
            "reason": self.reason,
            "status": self.status,
            "risk_tier": self.risk_tier,
            "red_ttl_seconds": self.red_ttl_seconds,
            "created_at": self.created_at,
            "expires_at": self.expires_at,
            "resolved_at": self.resolved_at,
            "approval_request_id": self.approval_request_id,
            "skill_draft_id": self.skill_draft_id,
            "scan_passed": self.scan_passed,
        }


@dataclass(frozen=True, slots=True)
class PlaybookSelfTestResult:
    """Aggregate outcome of running a safe dry-run self-test on a playbook."""

    playbook_id: str
    ok: bool
    dry_run: bool
    status: str
    step_outcomes: tuple[StepCheckOutcome, ...]
    repair_proposals: tuple[PlaybookRepairProposal, ...]
    verification_status: str
    verification_ok: bool
    failed_checks: tuple[str, ...]
    message: str
    checked_at: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "playbook_id": self.playbook_id,
            "ok": self.ok,
            "dry_run": self.dry_run,
            "status": self.status,
            "step_outcomes": [s.to_dict() for s in self.step_outcomes],
            "repair_proposals": [p.to_dict() for p in self.repair_proposals],
            "verification_status": self.verification_status,
            "verification_ok": self.verification_ok,
            "failed_checks": list(self.failed_checks),
            "message": self.message,
            "checked_at": self.checked_at,
        }


@dataclass(frozen=True, slots=True)
class PlaybookEnableResult:
    """Result returned by `enable_playbook()` after dry-run self-test."""

    playbook: PlaybookDefinition
    enabled: bool
    self_test: PlaybookSelfTestResult

    def to_dict(self) -> dict[str, Any]:
        return {
            "playbook": self.playbook.to_dict(),
            "enabled": self.enabled,
            "self_test": self.self_test.to_dict(),
        }


def _load_playbook_json(path: Path) -> PlaybookDefinition:
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise PlaybookError("PLAYBOOK_SCHEMA_INVALID", f"Invalid JSON object in {path.name}.")

    pb_id = _normalize_playbook_id(str(raw.get("id") or path.stem))
    if not pb_id:
        raise PlaybookError("PLAYBOOK_SCHEMA_INVALID", f"Missing playbook id in {path.name}.")

    risk_tier = _normalize_risk_tier(str(raw.get("risk_tier") or "amber"))
    raw_steps = raw.get("steps")
    if not isinstance(raw_steps, list) or not raw_steps:
        raise PlaybookError("PLAYBOOK_SCHEMA_INVALID", f"Playbook '{pb_id}' requires steps.")

    steps: list[PlaybookStep] = []
    for item in raw_steps:
        if not isinstance(item, dict):
            raise PlaybookError(
                "PLAYBOOK_SCHEMA_INVALID", f"Invalid step entry in playbook '{pb_id}'."
            )
        selector = item.get("uia_selector")
        steps.append(
            PlaybookStep(
                step_id=str(item["step_id"]).strip(),
                action=str(item["action"]).strip(),
                description=str(item["description"]).strip(),
                uia_selector=dict(selector) if isinstance(selector, Mapping) else {},
                vision_hint=str(item.get("vision_hint") or "").strip(),
                expected_state=str(item.get("expected_state") or "").strip(),
                risk_tier=_normalize_risk_tier(str(item.get("risk_tier") or "green")),
            )
        )

    raw_checks = raw.get("verify_checks") or []
    verify_checks: list[PlaybookVerifyCheck] = []
    for chk in raw_checks:
        if not isinstance(chk, dict):
            continue
        verify_checks.append(
            PlaybookVerifyCheck(
                check_id=str(chk["check_id"]).strip(),
                description=str(chk.get("description") or "").strip(),
                kind=str(chk.get("kind") or "dry_run_safe").strip(),
                target=str(chk.get("target") or "").strip(),
                expected=str(chk.get("expected") or "").strip(),
            )
        )

    neg_trigger = str(
        raw.get("negative_trigger")
        or "Don't use for unrelated apps or unapproved destructive actions."
    ).strip()
    return PlaybookDefinition(
        id=pb_id,
        name=str(raw.get("name") or pb_id).strip(),
        app=str(raw.get("app") or "").strip(),
        description=str(raw.get("description") or "").strip(),
        risk_tier=risk_tier,
        steps=tuple(steps),
        verify_checks=tuple(verify_checks),
        enabled=False,
        source="catalog",
        version=max(1, int(raw.get("version") or 1)),
        negative_trigger=neg_trigger,
    )


def _render_playbook_markdown(playbook: PlaybookDefinition) -> str:
    desc = " ".join(redact_secrets(playbook.description).split())
    low_desc = desc.lower()
    if "don't use" not in low_desc and "do not use" not in low_desc:
        desc = f"{desc} {playbook.negative_trigger}".strip()
    if len(desc) >= MAX_DESCRIPTION_CHARS:
        desc = desc[: MAX_DESCRIPTION_CHARS - 4].rstrip() + "..."

    lines = [
        "---",
        f"name: {playbook.id}",
        "description: >-",
        f"  {desc}",
        "disable-model-invocation: true",
        "---",
        "",
        f"# {playbook.name}",
        "",
        f"- **App:** {playbook.app}",
        f"- **Risk Tier:** {playbook.risk_tier}",
        f"- **Source:** {playbook.source} (v{playbook.version})",
        "",
        "## Steps",
    ]
    for idx, step in enumerate(playbook.steps, start=1):
        selector_json = json.dumps(step.uia_selector, sort_keys=True)
        lines.extend(
            [
                f"{idx}. **{step.step_id}** (`{step.action}`, tier: `{step.risk_tier}`): "
                f"{step.description}",
                f"   - UIA selector: `{selector_json}`",
                f"   - Vision hint: {step.vision_hint}",
                f"   - Expected state: {step.expected_state}",
            ]
        )

    lines.extend(["", "## Verify Checks"])
    for chk in playbook.verify_checks:
        lines.append(
            f"- **{chk.check_id}** (`{chk.kind}`): {chk.description} "
            f"(target=`{chk.target}`, expected=`{chk.expected}`)"
        )
    return "\n".join(lines) + "\n"


def _apply_step_selector(
    playbook: PlaybookDefinition,
    step_id: str,
    new_selector: dict[str, Any],
) -> PlaybookDefinition:
    updated_steps: list[PlaybookStep] = []
    replaced = False
    for step in playbook.steps:
        if step.step_id == step_id:
            updated_steps.append(replace(step, uia_selector=copy.deepcopy(new_selector)))
            replaced = True
        else:
            updated_steps.append(step)
    if not replaced:
        raise PlaybookRepairError(
            f"Step '{step_id}' no longer exists in playbook '{playbook.id}'."
        )
    return replace(
        playbook,
        steps=tuple(updated_steps),
        source="overlay",
        version=playbook.version + 1,
    )


class PlaybookLibrary:
    """Manages curated Windows playbooks, dry-run self-tests, and approval-gated repairs."""

    def __init__(
        self,
        *,
        catalog_dir: Path | None = None,
        memory: MemoryStore | None = None,
        scanner: SkillScanner | None = None,
        verification_pipeline: VerificationPipeline | None = None,
        vision_grounder: VisionGrounderProtocol | None = None,
        approval_verifier: ApprovalVerifier | None = None,
        require_approval_token: bool = False,
        red_ttl_seconds: int = RED_REPAIR_TTL_SECONDS,
        now_fn: Callable[[], datetime] | None = None,
        skills_write_approval: bool = True,
    ) -> None:
        self._catalog_dir = catalog_dir or DEFAULT_CATALOG_DIR
        self._memory = memory
        self._scanner = scanner or SkillScanner()
        self._verification_pipeline = verification_pipeline
        self._vision_grounder = vision_grounder
        self._approval_verifier = approval_verifier
        self._require_approval_token = require_approval_token
        self._red_ttl_seconds = max(1, int(red_ttl_seconds))
        self._now_fn = now_fn or _default_now
        self._skills_write_approval = bool(skills_write_approval)

        self._catalog: dict[str, PlaybookDefinition] = {}
        self._overlays: dict[str, PlaybookDefinition] = {}
        self._enabled: set[str] = set()
        self._proposals: dict[str, PlaybookRepairProposal] = {}
        self._load_catalog()

    def _load_catalog(self) -> None:
        if not self._catalog_dir.is_dir():
            logger.warning("playbooks.catalog_missing path=%s", self._catalog_dir)
            return
        for json_path in sorted(self._catalog_dir.glob("*.json")):
            pb = _load_playbook_json(json_path)
            self._catalog[pb.id] = pb

    def _resolve_id(self, playbook_id: str) -> str:
        norm = _normalize_playbook_id(playbook_id)
        if norm in self._overlays or norm in self._catalog:
            return norm
        raise PlaybookNotFoundError(playbook_id)

    def _effective_playbook(self, pb_id: str) -> PlaybookDefinition:
        base = self._overlays.get(pb_id) or self._catalog[pb_id]
        return replace(base, enabled=pb_id in self._enabled)

    def _expire_stale_proposals(self, now_dt: datetime | None = None) -> None:
        current = (now_dt or self._now_fn()).astimezone(UTC)
        for proposal in self._proposals.values():
            if proposal.status != "pending_red_approval":
                continue
            expires_dt = _parse_iso(proposal.expires_at)
            if current >= expires_dt:
                proposal.status = "expired"
                proposal.resolved_at = _format_iso(current)
                self._sync_memory_proposal_status(proposal, status="expired", expire_approval=True)

    def _sync_memory_proposal_status(
        self,
        proposal: PlaybookRepairProposal,
        *,
        status: str,
        expire_approval: bool = False,
        decision: str | None = None,
    ) -> None:
        if self._memory is None:
            return
        if proposal.approval_request_id is not None:
            try:
                if expire_approval:
                    self._memory.expire_approval(proposal.approval_request_id)
                elif decision is not None:
                    self._memory.resolve_approval(
                        proposal.approval_request_id, decision=decision
                    )
            except Exception as exc:
                logger.warning(
                    "playbooks.memory_approval_sync_failed proposal_id=%s err=%s",
                    proposal.proposal_id,
                    redact_secrets(str(exc)),
                )
        if proposal.skill_draft_id is not None:
            try:
                self._memory.update_skill_draft_status(proposal.skill_draft_id, status=status)
            except Exception as exc:
                logger.warning(
                    "playbooks.memory_draft_sync_failed proposal_id=%s err=%s",
                    proposal.proposal_id,
                    redact_secrets(str(exc)),
                )

    def list_playbooks(
        self,
        *,
        app: str | None = None,
        enabled_only: bool = False,
    ) -> list[PlaybookDefinition]:
        """List all catalog/overlay playbooks ordered by ID."""
        app_filter = app.strip().lower() if app else None
        results: list[PlaybookDefinition] = []
        for pb_id in sorted(self._catalog.keys() | self._overlays.keys()):
            pb = self._effective_playbook(pb_id)
            if enabled_only and not pb.enabled:
                continue
            if app_filter and app_filter not in pb.app.lower():
                continue
            results.append(pb)
        return results

    def get_playbook(self, playbook_id: str) -> PlaybookDefinition:
        """Return effective playbook (overlay if repaired, else shipped catalog copy)."""
        pb_id = self._resolve_id(playbook_id)
        return self._effective_playbook(pb_id)

    def disable_playbook(self, playbook_id: str) -> PlaybookDefinition:
        """Disable a playbook without mutating its catalog definition."""
        pb_id = self._resolve_id(playbook_id)
        self._enabled.discard(pb_id)
        return self._effective_playbook(pb_id)

    def render_skill_markdown(self, playbook_id: str) -> str:
        """Render an `agentskills.io`-compliant `SKILL.md` for the given playbook."""
        pb = self.get_playbook(playbook_id)
        return _render_playbook_markdown(pb)

    def list_proposals(
        self,
        *,
        include_resolved: bool = False,
        playbook_id: str | None = None,
    ) -> list[PlaybookRepairProposal]:
        """List Vision self-repair proposals after sweeping expired Red TTL items."""
        self._expire_stale_proposals()
        pb_filter = _normalize_playbook_id(playbook_id) if playbook_id else None
        items: list[PlaybookRepairProposal] = []
        for proposal in self._proposals.values():
            if pb_filter and proposal.playbook_id != pb_filter:
                continue
            if not include_resolved and proposal.status != "pending_red_approval":
                continue
            items.append(proposal)
        return sorted(items, key=lambda p: p.created_at)

    def _create_repair_proposal(
        self,
        playbook: PlaybookDefinition,
        step: PlaybookStep,
        target: VisionTarget,
        *,
        session_id: str,
        reason: str,
    ) -> PlaybookRepairProposal:
        now_dt = self._now_fn().astimezone(UTC)
        expires_dt = now_dt + timedelta(seconds=self._red_ttl_seconds)
        proposal_id = f"pb-repair-{uuid.uuid4().hex[:12]}"
        proposed_selector: dict[str, Any] = {
            **copy.deepcopy(step.uia_selector),
            "vision_repaired": True,
            "vision_label": redact_secrets(target.label),
            "vision_hint": redact_secrets(step.vision_hint),
            "bbox": {
                "x": int(target.x),
                "y": int(target.y),
                "width": int(target.width),
                "height": int(target.height),
            },
            "confidence": round(float(target.confidence), 4),
            "monitor_id": int(target.monitor_id),
            "dpi_scale": float(target.dpi_scale),
        }

        candidate_pb = _apply_step_selector(playbook, step.step_id, proposed_selector)
        candidate_md = _render_playbook_markdown(candidate_pb)
        scan = self._scanner.scan(
            candidate_md,
            expected_dir_name=playbook.id,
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

        approval_request_id: str | None = None
        skill_draft_id: str | None = None
        status = "pending_red_approval" if scan.passed else "rejected_scan"

        if self._memory is not None:
            if scan.passed:
                approval = self._memory.create_pending_approval(
                    session_id=session_id,
                    tier=SafetyTier.RED.value,
                    action="playbook_repair",
                    summary=(
                        f"Approve Vision repair for playbook '{playbook.id}' "
                        f"step '{step.step_id}'"
                    ),
                    details={
                        "proposal_id": proposal_id,
                        "playbook_id": playbook.id,
                        "step_id": step.step_id,
                        "proposed_selector": proposed_selector,
                        "confidence": round(float(target.confidence), 4),
                        "dry_run": True,
                    },
                    ttl_seconds=self._red_ttl_seconds,
                )
                approval_request_id = approval.request_id
            draft = self._memory.save_skill_draft(
                skill_name=playbook.id,
                skill_path=f"overlay://playbooks/{playbook.id}/SKILL.md",
                description=scan.description or playbook.description,
                content_md=candidate_md,
                scan_passed=scan.passed,
                scan_findings=findings_dicts,
                approval_request_id=approval_request_id,
                status="pending" if scan.passed else "rejected_scan",
            )
            skill_draft_id = draft.draft_id
            self._memory.log_audit(
                "playbook_repair_proposed" if scan.passed else "playbook_repair_rejected_scan",
                "playbooks",
                {
                    "proposal_id": proposal_id,
                    "playbook_id": playbook.id,
                    "step_id": step.step_id,
                    "scan_passed": scan.passed,
                },
            )

        proposal = PlaybookRepairProposal(
            proposal_id=proposal_id,
            playbook_id=playbook.id,
            step_id=step.step_id,
            old_selector=copy.deepcopy(step.uia_selector),
            proposed_selector=proposed_selector,
            vision_hint=step.vision_hint,
            confidence=round(float(target.confidence), 4),
            reason=redact_secrets(reason),
            status=status,
            risk_tier=SafetyTier.RED.value,
            red_ttl_seconds=self._red_ttl_seconds,
            created_at=_format_iso(now_dt),
            expires_at=_format_iso(expires_dt),
            approval_request_id=approval_request_id,
            skill_draft_id=skill_draft_id,
            scan_passed=scan.passed,
        )
        self._proposals[proposal_id] = proposal
        return proposal

    async def _invoke_selector_resolver(
        self,
        resolver: SelectorResolver | None,
        playbook: PlaybookDefinition,
        step: PlaybookStep,
    ) -> tuple[bool, str]:
        if resolver is None:
            ok = _default_selector_valid(step.uia_selector)
            msg = "UIA selector schema valid (dry-run)." if ok else "UIA selector missing keys."
            return ok, msg
        raw = resolver(playbook, step)
        if inspect.isawaitable(raw):
            raw = await raw
        if isinstance(raw, Mapping):
            ok = bool(raw.get("found", False))
            msg = str(raw.get("message") or ("Selector resolved." if ok else "Selector missed."))
            return ok, msg
        ok = bool(raw)
        return ok, ("Selector resolved." if ok else "Selector missed.")

    async def self_test(
        self,
        playbook_id: str,
        *,
        selector_resolver: SelectorResolver | None = None,
        verification_pipeline: VerificationPipeline | None = None,
        vision_grounder: VisionGrounderProtocol | None = None,
        screenshot_bytes: bytes | None = None,
        frame: CapturedFrame | None = None,
        session_id: str = "playbook-self-test",
    ) -> PlaybookSelfTestResult:
        """Run safe dry-run verification and queue Red Vision repair proposals on misses."""
        pb = self.get_playbook(playbook_id)
        eff_grounder = vision_grounder if vision_grounder is not None else self._vision_grounder
        eff_frame = frame
        if eff_frame is None and screenshot_bytes is not None:
            eff_frame = _frame_from_bytes(screenshot_bytes, window_title=pb.app)

        step_outcomes: list[StepCheckOutcome] = []
        proposals: list[PlaybookRepairProposal] = []
        missing_steps: list[str] = []

        for step in pb.steps:
            found, msg = await self._invoke_selector_resolver(selector_resolver, pb, step)
            if found:
                step_outcomes.append(
                    StepCheckOutcome(
                        step_id=step.step_id,
                        selector_found=True,
                        check_ok=True,
                        message=msg,
                    )
                )
                continue

            missing_steps.append(step.step_id)
            repaired_selector: dict[str, Any] | None = None
            proposal_id: str | None = None
            step_msg = msg

            if eff_grounder is not None and step.vision_hint:
                if is_sensitive_window_title(pb.app):
                    raise VisionPrivacyBlockedError(
                        f"Vision self-repair blocked for sensitive app '{pb.app}'."
                    )
                try:
                    grounded = await eff_grounder.ground_target(
                        step.vision_hint,
                        frame=eff_frame,
                        window_title=pb.app,
                    )
                    target = grounded[0] if isinstance(grounded, tuple) else grounded
                    proposal = self._create_repair_proposal(
                        pb,
                        step,
                        target,
                        session_id=session_id,
                        reason=f"UIA selector missed during dry-run self-test: {msg}",
                    )
                    proposals.append(proposal)
                    repaired_selector = proposal.proposed_selector
                    proposal_id = proposal.proposal_id
                    step_msg = (
                        f"UIA selector missed; Vision proposed Red repair '{proposal.proposal_id}' "
                        f"(confidence={proposal.confidence:.2f}, not auto-applied)."
                    )
                except VisionPrivacyBlockedError:
                    raise
                except VisionGroundingError as exc:
                    safe_err = redact_secrets(str(exc))
                    logger.warning(
                        "playbooks.vision_repair_failed playbook_id=%s step_id=%s err=%s",
                        pb.id,
                        step.step_id,
                        safe_err,
                    )
                    step_msg = f"UIA selector missed and Vision grounding failed: {safe_err}"

            step_outcomes.append(
                StepCheckOutcome(
                    step_id=step.step_id,
                    selector_found=False,
                    check_ok=False,
                    message=step_msg,
                    repaired_selector=repaired_selector,
                    proposal_id=proposal_id,
                )
            )

        summary_payload: dict[str, Any] = {
            "playbook_id": pb.id,
            "app": pb.app,
            "dry_run": True,
            "steps_checked": len(pb.steps),
            "missing_selectors": missing_steps,
            "proposals_created": [p.proposal_id for p in proposals],
        }
        all_selectors_ok = not missing_steps
        evidence = capture_evidence(
            attempt=1,
            exit_code=0 if all_selectors_ok else 1,
            stdout=json.dumps(summary_payload),
            uia_text="\n".join(f"{o.step_id}:found={o.selector_found}" for o in step_outcomes),
        )
        spec = VerificationSpec(
            task_id=f"playbook-selftest:{pb.id}",
            session_id=session_id,
            goal=f"Dry-run self-test playbook '{pb.name}' for {pb.app}",
            safety_tier=SafetyTier.normalize(pb.risk_tier),
            max_attempts=1,
            required_exit_code=0,
            require_non_empty_output=True,
            output_schema={
                "type": "object",
                "required": ["playbook_id", "dry_run", "steps_checked", "missing_selectors"],
            },
        )

        eff_pipeline = (
            verification_pipeline
            if verification_pipeline is not None
            else self._verification_pipeline
        )
        if eff_pipeline is not None:

            async def _dry_run_action(_attempt: int, _feedback: Any) -> AttemptOutcome:
                return AttemptOutcome(evidence=evidence, output_payload=summary_payload)

            ver_res = await eff_pipeline.run(spec, _dry_run_action)
            ver_ok = ver_res.ok
            ver_status = ver_res.status.value
            failed_checks = ver_res.deterministic.failed_checks
        else:
            det = run_deterministic_checks(spec, evidence, output_payload=summary_payload)
            ver_ok = det.ok
            ver_status = (
                VerificationStatus.PASSED.value if det.ok else VerificationStatus.FAILED.value
            )
            failed_checks = det.failed_checks

        overall_ok = all_selectors_ok and ver_ok and not proposals
        if overall_ok:
            status = "passed"
            message = f"Dry-run self-test passed for '{pb.id}' ({len(pb.steps)} steps)."
        elif proposals:
            status = "needs_repair"
            message = (
                f"Dry-run found {len(missing_steps)} missing selector(s); "
                f"queued {len(proposals)} pending Red repair proposal(s)."
            )
        else:
            status = "failed"
            message = f"Dry-run self-test failed for '{pb.id}'."

        return PlaybookSelfTestResult(
            playbook_id=pb.id,
            ok=overall_ok,
            dry_run=True,
            status=status,
            step_outcomes=tuple(step_outcomes),
            repair_proposals=tuple(proposals),
            verification_status=ver_status,
            verification_ok=ver_ok,
            failed_checks=failed_checks,
            message=message,
            checked_at=_format_iso(self._now_fn()),
        )

    async def enable_playbook(
        self,
        playbook_id: str,
        *,
        selector_resolver: SelectorResolver | None = None,
        verification_pipeline: VerificationPipeline | None = None,
        vision_grounder: VisionGrounderProtocol | None = None,
        screenshot_bytes: bytes | None = None,
        frame: CapturedFrame | None = None,
        session_id: str = "playbook-enable",
    ) -> PlaybookEnableResult:
        """Enable a playbook only after a passing safe dry-run self-test."""
        pb_id = self._resolve_id(playbook_id)
        test_res = await self.self_test(
            pb_id,
            selector_resolver=selector_resolver,
            verification_pipeline=verification_pipeline,
            vision_grounder=vision_grounder,
            screenshot_bytes=screenshot_bytes,
            frame=frame,
            session_id=session_id,
        )
        if test_res.ok:
            self._enabled.add(pb_id)
        else:
            self._enabled.discard(pb_id)
        return PlaybookEnableResult(
            playbook=self._effective_playbook(pb_id),
            enabled=pb_id in self._enabled,
            self_test=test_res,
        )

    def apply_repair_proposal(
        self,
        proposal_id: str,
        *,
        approved: bool,
        approval_token: str | None = None,
    ) -> PlaybookRepairProposal:
        """Fail-closed apply of a Red repair proposal to the in-memory overlay copy only."""
        if not self._skills_write_approval:
            raise PlaybookRepairError(
                "skills.write_approval is permanently locked to true."
            )
        proposal = self._proposals.get(proposal_id)
        if proposal is None:
            raise PlaybookRepairError(f"Unknown repair proposal '{proposal_id}'.")

        now_dt = self._now_fn().astimezone(UTC)
        self._expire_stale_proposals(now_dt)

        if proposal.status == "expired":
            raise PlaybookRepairError(
                f"Repair proposal '{proposal_id}' expired after "
                f"{proposal.red_ttl_seconds}s Red TTL."
            )
        if proposal.status != "pending_red_approval":
            raise PlaybookRepairError(
                f"Repair proposal '{proposal_id}' is not pending (status={proposal.status})."
            )
        if not proposal.scan_passed:
            raise PlaybookRepairError(
                f"Repair proposal '{proposal_id}' failed static SkillScanner checks."
            )

        if approved is not True:
            proposal.status = "denied"
            proposal.resolved_at = _format_iso(now_dt)
            self._sync_memory_proposal_status(proposal, status="denied", decision="deny")
            raise PlaybookRepairError(
                f"Repair proposal '{proposal_id}' denied; explicit Red approval required."
            )

        if self._approval_verifier is not None:
            if not bool(self._approval_verifier(proposal, approval_token)):
                raise PlaybookRepairError(
                    f"Repair proposal '{proposal_id}' failed approval verifier check."
                )
        elif self._require_approval_token and not (approval_token and approval_token.strip()):
            raise PlaybookRepairError(
                f"Repair proposal '{proposal_id}' requires a non-empty approval token."
            )

        if (
            proposal.approval_request_id is not None
            and approval_token is not None
            and not hmac.compare_digest(approval_token, proposal.approval_request_id)
        ):
            raise PlaybookRepairError(
                f"Invalid approval token for repair proposal '{proposal_id}'."
            )

        current_pb = self._effective_playbook(proposal.playbook_id)
        updated_pb = _apply_step_selector(
            current_pb, proposal.step_id, proposal.proposed_selector
        )
        re_scan = self._scanner.scan(
            _render_playbook_markdown(updated_pb),
            expected_dir_name=updated_pb.id,
            require_disable_model_invocation=True,
        )
        if not re_scan.passed:
            proposal.status = "rejected_scan"
            proposal.scan_passed = False
            proposal.resolved_at = _format_iso(now_dt)
            self._sync_memory_proposal_status(
                proposal, status="rejected_scan", decision="deny"
            )
            raise PlaybookRepairError(
                f"Repair proposal '{proposal_id}' failed pre-apply security re-scan."
            )

        if self._memory is not None and proposal.approval_request_id is not None:
            resolved = self._memory.resolve_approval(
                proposal.approval_request_id, decision="approve"
            )
            if resolved.status != "approved":
                proposal.status = (
                    "expired" if resolved.status == "expired" else "denied"
                )
                proposal.resolved_at = _format_iso(now_dt)
                self._sync_memory_proposal_status(proposal, status=proposal.status)
                raise PlaybookRepairError(
                    f"Approval '{proposal.approval_request_id}' not approved "
                    f"(status={resolved.status})."
                )

        # Apply ONLY to in-memory overlay copy; never overwrite shipped catalog JSON.
        self._overlays[updated_pb.id] = replace(updated_pb, enabled=False)
        proposal.status = "applied"
        proposal.resolved_at = _format_iso(now_dt)

        if self._memory is not None:
            if proposal.skill_draft_id is not None:
                try:
                    self._memory.update_skill_draft_status(
                        proposal.skill_draft_id, status="approved"
                    )
                except Exception as exc:
                    logger.warning(
                        "playbooks.memory_draft_approve_failed proposal_id=%s err=%s",
                        proposal.proposal_id,
                        redact_secrets(str(exc)),
                    )
            self._memory.log_audit(
                "playbook_repair_applied",
                "playbooks",
                {
                    "proposal_id": proposal.proposal_id,
                    "playbook_id": updated_pb.id,
                    "step_id": proposal.step_id,
                    "version": updated_pb.version,
                    "source": "overlay",
                },
            )
        return proposal
