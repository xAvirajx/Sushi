"""TDD tests for Phase 7 item #8: Playbook library, dry-run self-test & Vision self-repair."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from sushi.body.safety import SafetyTier
from sushi.body.vision_grounding import (
    CapturedFrame,
    VisionPrivacyBlockedError,
    VisionTarget,
)
from sushi.core.config import SushiConfig
from sushi.core.memory import MemoryStore
from sushi.core.router import RouterResponse
from sushi.learning.playbooks import (
    RED_REPAIR_TTL_SECONDS,
    PlaybookLibrary,
    PlaybookNotFoundError,
    PlaybookRepairError,
)
from sushi.learning.skill_scanner import SkillScanner
from sushi.verification.critic import CrossModelCritic
from sushi.verification.models import VerificationStatus
from sushi.verification.pipeline import VerificationPipeline

CATALOG_DIR = (
    Path(__file__).resolve().parents[1] / "src" / "sushi" / "learning" / "playbook_catalog"
)

# Minimal valid 1x1 PNG bytes for safe offline tests.
_TINY_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0"
    b"\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0\x00\x00\x00\x00IEND\xaeB`\x82"
)


class _FakeVisionGrounder:
    """Deterministic fake matching `VisionGroundingEngine.ground_target`."""

    def __init__(self, target: VisionTarget) -> None:
        self._target = target
        self.calls: list[dict[str, Any]] = []

    async def ground_target(
        self,
        instruction: str,
        *,
        frame: CapturedFrame | None = None,
        hwnd: int | None = None,
        window_title: str = "",
        monitor_id: int = 1,
    ) -> tuple[VisionTarget, CapturedFrame]:
        self.calls.append(
            {
                "instruction": instruction,
                "frame": frame,
                "hwnd": hwnd,
                "window_title": window_title,
                "monitor_id": monitor_id,
            }
        )
        out_frame = frame or CapturedFrame(
            mime_type="image/png",
            data_b64="",
            width=1280,
            height=720,
            left=0,
            top=0,
            capture_width=1280,
            capture_height=720,
            window_title=window_title,
        )
        return self._target, out_frame


class _FakeCriticRouter:
    """Independent non-Gemini router returning a deterministic PASS verdict JSON."""

    async def complete(self, *args: Any, **kwargs: Any) -> RouterResponse:
        del args, kwargs
        return RouterResponse(
            text=json.dumps(
                {
                    "verdict": "pass",
                    "confidence": 0.96,
                    "discrepancies": [],
                    "retry_hint": "",
                }
            ),
            provider="groq",
            model="qwen/qwen3.8-27b",
            latency_ms=1.0,
        )


def _sha256_dir(directory: Path) -> dict[str, str]:
    return {
        p.name: hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(directory.glob("*.json"))
    }


def _make_config(tmp_path: Path) -> SushiConfig:
    return SushiConfig(
        data_dir=tmp_path,
        skills_write_approval=True,
        memory_write_approval=True,
    )


def test_catalog_contains_four_curated_windows_playbooks_and_valid_skill_md() -> None:
    expected_files = {
        "excel_sort.json",
        "chrome_export.json",
        "whatsapp_file_send.json",
        "spotify_play.json",
    }
    assert expected_files.issubset({p.name for p in CATALOG_DIR.glob("*.json")})

    lib = PlaybookLibrary()
    playbooks = lib.list_playbooks()
    ids = {pb.id for pb in playbooks}
    assert {"excel-sort", "chrome-export", "whatsapp-file-send", "spotify-play"}.issubset(ids)

    wa = lib.get_playbook("whatsapp-file-send")
    assert wa.risk_tier == SafetyTier.RED.value

    scanner = SkillScanner()
    for pb in playbooks:
        assert pb.app
        assert pb.description
        assert pb.risk_tier in {"green", "amber", "red"}
        assert len(pb.steps) >= 2
        assert len(pb.verify_checks) >= 1
        for step in pb.steps:
            assert step.step_id
            assert step.action
            assert step.description
            assert isinstance(step.uia_selector, dict) and step.uia_selector
            assert step.vision_hint
            assert step.expected_state
        md = lib.render_skill_markdown(pb.id)
        scan = scanner.scan(
            md,
            expected_dir_name=pb.id,
            require_disable_model_invocation=True,
        )
        assert scan.passed, f"{pb.id} failed SkillScanner: {scan.findings}"


def test_get_playbook_accepts_underscore_alias_and_raises_for_unknown() -> None:
    lib = PlaybookLibrary()
    assert lib.get_playbook("excel_sort").id == "excel-sort"
    with pytest.raises(PlaybookNotFoundError):
        lib.get_playbook("nonexistent-playbook")


@pytest.mark.asyncio
async def test_enable_playbook_runs_dry_run_self_test_and_disable_works(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path)
    mem = MemoryStore(data_dir=cfg.data_dir)
    try:
        critic_router = _FakeCriticRouter()
        pipeline = VerificationPipeline(
            config=cfg,
            memory=mem,
            router=critic_router,  # type: ignore[arg-type]
            critic=CrossModelCritic(critic_router),  # type: ignore[arg-type]
        )
        lib = PlaybookLibrary(memory=mem, verification_pipeline=pipeline)

        enable_res = await lib.enable_playbook("spotify-play")
        assert enable_res.enabled is True
        assert enable_res.self_test.ok is True
        assert enable_res.self_test.dry_run is True
        assert enable_res.self_test.verification_status == VerificationStatus.PASSED.value
        assert lib.get_playbook("spotify-play").enabled is True

        disabled = lib.disable_playbook("spotify-play")
        assert disabled.enabled is False
        assert lib.get_playbook("spotify-play").enabled is False
    finally:
        mem.close()


@pytest.mark.asyncio
async def test_enable_playbook_stays_disabled_when_selector_misses() -> None:
    lib = PlaybookLibrary()

    def miss_all(_pb: Any, _step: Any) -> bool:
        return False

    res = await lib.enable_playbook("excel-sort", selector_resolver=miss_all)
    assert res.enabled is False
    assert res.self_test.ok is False
    assert res.self_test.status == "failed"
    assert lib.get_playbook("excel-sort").enabled is False


@pytest.mark.asyncio
async def test_vision_self_repair_proposes_red_pending_without_mutating_catalog(
    tmp_path: Path,
) -> None:
    before_hashes = _sha256_dir(CATALOG_DIR)
    cfg = _make_config(tmp_path)
    mem = MemoryStore(data_dir=cfg.data_dir)
    try:
        lib = PlaybookLibrary(memory=mem)
        original_pb = lib.get_playbook("excel-sort")
        missing_step_id = original_pb.steps[1].step_id

        grounder = _FakeVisionGrounder(
            VisionTarget(
                x=420,
                y=180,
                width=96,
                height=34,
                confidence=0.92,
                label="Sort button",
                monitor_id=1,
                dpi_scale=1.25,
            )
        )

        def resolver(_pb: Any, step: Any) -> bool:
            return step.step_id != missing_step_id

        result = await lib.self_test(
            "excel-sort",
            selector_resolver=resolver,
            vision_grounder=grounder,
            screenshot_bytes=_TINY_PNG,
        )
        assert result.ok is False
        assert result.dry_run is True
        assert result.status == "needs_repair"
        assert len(result.repair_proposals) == 1
        assert len(grounder.calls) == 1

        proposal = result.repair_proposals[0]
        assert proposal.status == "pending_red_approval"
        assert proposal.risk_tier == "red"
        assert proposal.red_ttl_seconds == RED_REPAIR_TTL_SECONDS
        assert proposal.step_id == missing_step_id
        assert proposal.proposed_selector["vision_repaired"] is True
        assert proposal.proposed_selector["vision_label"] == "Sort button"
        assert proposal.approval_request_id is not None
        assert proposal.skill_draft_id is not None

        # Persisted in MemoryStore pending approvals & skill_drafts as pending (never applied).
        pending_map = {a.request_id: a for a in mem.list_pending_approvals()}
        approval = pending_map.get(proposal.approval_request_id)
        assert approval is not None and approval.status == "pending" and approval.tier == "red"
        draft = mem.get_skill_draft(proposal.skill_draft_id)
        assert draft is not None and draft.status == "pending" and draft.scan_passed is True

        # Active playbook and shipped catalog files MUST remain untouched.
        assert (
            lib.get_playbook("excel-sort").steps[1].uia_selector
            == original_pb.steps[1].uia_selector
        )
        assert _sha256_dir(CATALOG_DIR) == before_hashes
        assert len(lib.list_proposals()) == 1
    finally:
        mem.close()


@pytest.mark.asyncio
async def test_apply_repair_proposal_is_fail_closed_and_updates_overlay_only(
    tmp_path: Path,
) -> None:
    before_hashes = _sha256_dir(CATALOG_DIR)
    cfg = _make_config(tmp_path)
    mem = MemoryStore(data_dir=cfg.data_dir)
    try:
        lib = PlaybookLibrary(memory=mem)
        original_pb = lib.get_playbook("chrome-export")
        target_step = original_pb.steps[0]
        grounder = _FakeVisionGrounder(
            VisionTarget(
                x=900,
                y=60,
                width=40,
                height=32,
                confidence=0.88,
                label="Bookmark Menu",
            )
        )
        res = await lib.self_test(
            "chrome-export",
            selector_resolver=lambda _pb, s: s.step_id != target_step.step_id,
            vision_grounder=grounder,
            screenshot_bytes=_TINY_PNG,
        )
        proposal = res.repair_proposals[0]

        # Wrong token fails closed without applying.
        with pytest.raises(PlaybookRepairError):
            lib.apply_repair_proposal(
                proposal.proposal_id,
                approved=True,
                approval_token="wrong-token",
            )
        assert lib.get_playbook("chrome-export").source == "catalog"

        # Valid explicit Red approval applies ONLY to overlay copy.
        applied = lib.apply_repair_proposal(
            proposal.proposal_id,
            approved=True,
            approval_token=proposal.approval_request_id,
        )
        assert applied.status == "applied"
        updated_pb = lib.get_playbook("chrome-export")
        assert updated_pb.source == "overlay"
        assert updated_pb.version == original_pb.version + 1
        assert updated_pb.steps[0].uia_selector["vision_repaired"] is True

        # Shipped JSON file on disk is still byte-for-byte unchanged.
        assert _sha256_dir(CATALOG_DIR) == before_hashes
        assert lib.list_proposals(include_resolved=False) == []
        assert len(lib.list_proposals(include_resolved=True)) == 1
    finally:
        mem.close()


@pytest.mark.asyncio
async def test_apply_repair_proposal_denied_and_ttl_expiry() -> None:
    clock = datetime(2026, 12, 19, 12, 0, 0, tzinfo=UTC)
    lib = PlaybookLibrary(now_fn=lambda: clock)
    grounder = _FakeVisionGrounder(
        VisionTarget(x=100, y=200, width=80, height=30, confidence=0.91, label="Play")
    )

    # Denied proposal cannot be applied later.
    res1 = await lib.self_test(
        "spotify-play",
        selector_resolver=lambda _pb, s: s.step_id != "click-play",
        vision_grounder=grounder,
        screenshot_bytes=_TINY_PNG,
    )
    prop1 = res1.repair_proposals[0]
    with pytest.raises(PlaybookRepairError):
        lib.apply_repair_proposal(prop1.proposal_id, approved=False)
    assert lib.list_proposals(include_resolved=True)[0].status == "denied"
    with pytest.raises(PlaybookRepairError):
        lib.apply_repair_proposal(prop1.proposal_id, approved=True)

    # Expired proposal after 120s TTL fails closed and marks expired.
    res2 = await lib.self_test(
        "spotify-play",
        selector_resolver=lambda _pb, s: s.step_id != "click-play",
        vision_grounder=grounder,
        screenshot_bytes=_TINY_PNG,
    )
    prop2 = res2.repair_proposals[0]
    clock = clock + timedelta(seconds=RED_REPAIR_TTL_SECONDS + 1)
    with pytest.raises(PlaybookRepairError):
        lib.apply_repair_proposal(prop2.proposal_id, approved=True)
    statuses = {p.proposal_id: p.status for p in lib.list_proposals(include_resolved=True)}
    assert statuses[prop2.proposal_id] == "expired"


@pytest.mark.asyncio
async def test_apply_repair_proposal_enforces_custom_approval_verifier() -> None:
    lib = PlaybookLibrary(
        approval_verifier=lambda _prop, token: token == "red-approved-secret-123"
    )
    grounder = _FakeVisionGrounder(
        VisionTarget(x=120, y=240, width=70, height=28, confidence=0.85, label="Attach")
    )
    res = await lib.self_test(
        "whatsapp-file-send",
        selector_resolver=lambda _pb, s: s.step_id != "click-attach",
        vision_grounder=grounder,
        screenshot_bytes=_TINY_PNG,
    )
    prop = res.repair_proposals[0]
    with pytest.raises(PlaybookRepairError):
        lib.apply_repair_proposal(prop.proposal_id, approved=True, approval_token="bad")
    with pytest.raises(PlaybookRepairError):
        lib.apply_repair_proposal(prop.proposal_id, approved=True, approval_token=None)
    applied = lib.apply_repair_proposal(
        prop.proposal_id,
        approved=True,
        approval_token="red-approved-secret-123",
    )
    assert applied.status == "applied"


@pytest.mark.asyncio
async def test_self_test_propagates_vision_privacy_block_fail_closed() -> None:
    class _PrivacyBlockedGrounder:
        async def ground_target(self, *args: Any, **kwargs: Any) -> Any:
            del args, kwargs
            raise VisionPrivacyBlockedError("Sensitive window blocked.")

    lib = PlaybookLibrary()
    with pytest.raises(VisionPrivacyBlockedError):
        await lib.self_test(
            "whatsapp-file-send",
            selector_resolver=lambda _pb, _s: False,
            vision_grounder=_PrivacyBlockedGrounder(),
            screenshot_bytes=_TINY_PNG,
        )
