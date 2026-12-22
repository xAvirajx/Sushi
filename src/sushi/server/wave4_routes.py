"""Phase 8 (Wave 4) FastAPI router: mobile live-state, editable plans, NL schedule & speaker."""

from __future__ import annotations

import base64
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from sushi.body.fast_path import FastPathRouter
from sushi.body.plan_store import EditablePlanStore, PlanError
from sushi.body.safety import ApprovalDeniedError, ApprovalTimeoutError
from sushi.core.config import SushiConfig
from sushi.core.memory import MemoryStore
from sushi.scheduler.nl_schedule import parse_nl_schedule
from sushi.server.auth import is_mobile_client_request, is_strict_local_device_request
from sushi.voice.speaker_profile import SpeakerProfileVerifier

MAX_ENROLL_PCM_BYTES = 16_000 * 2 * 10  # 10 s @ 16 kHz mono int16


class PlanStepPayload(BaseModel):
    """Single step item for creating an editable plan card."""

    step_id: str = Field(default="", max_length=64)
    title: str = Field(min_length=1, max_length=200)
    detail: str = Field(default="", max_length=400)
    tier: Literal["green", "yellow", "red"] = "yellow"
    tool_name: str = Field(default="", max_length=80)


class PlanCreatePayload(BaseModel):
    """Create a draft editable plan for DRIVE or Orchestra."""

    kind: Literal["drive", "orchestra"]
    title: str = Field(min_length=1, max_length=180)
    session_id: str = Field(default="default", max_length=128)
    steps: list[PlanStepPayload] = Field(min_length=1, max_length=30)
    metadata: dict[str, Any] = Field(default_factory=dict)


class PlanStepsUpdatePayload(BaseModel):
    """Atomically reorder/delete steps in a draft plan."""

    ordered_step_ids: list[str] = Field(max_length=30)


class NLSchedulePayload(BaseModel):
    """Natural-language schedule request from the bar."""

    text: str = Field(min_length=1, max_length=400)
    session_id: str = Field(default="bar", max_length=128)


class SpeakerTogglePayload(BaseModel):
    """Enable/disable local speaker verification and optionally tune threshold."""

    enabled: bool
    threshold: float | None = Field(default=None, ge=0.50, le=0.99)


class SpeakerEnrollPayload(BaseModel):
    """Base64-encoded 16 kHz mono int16 PCM samples for local voiceprint enrollment."""

    samples_pcm_b64: list[str] = Field(min_length=1, max_length=5)
    label: str = Field(default="owner", max_length=64)
    threshold: float | None = Field(default=None, ge=0.50, le=0.99)
    enable: bool = True


def create_wave4_router(
    *,
    config: SushiConfig,
    memory: MemoryStore,
    require_auth: Callable[[Request], None],
    plan_store: EditablePlanStore,
    speaker_verifier: SpeakerProfileVerifier,
    fast_path_router: FastPathRouter,
    get_presence_status: Callable[[], dict[str, Any]],
    get_live_steps: Callable[[], list[dict[str, Any]]],
    broadcast: Callable[[dict[str, Any]], Awaitable[None]],
    approval_to_event: Callable[..., dict[str, Any]],
) -> APIRouter:
    """Mount Phase 8 Wave 4 API routes behind existing authentication."""
    router = APIRouter(tags=["wave4"], dependencies=[Depends(require_auth)])

    def _require_local_device(request: Request, action: str) -> None:
        if not is_strict_local_device_request(request, allowed_ports=(config.port,)):
            raise HTTPException(
                status_code=403,
                detail=f"{action} is restricted to the local Windows PC.",
            )

    # --- #13 Mobile Live View Snapshot ---
    @router.get("/api/mobile/live-state")
    async def mobile_live_state() -> JSONResponse:
        now = datetime.now(UTC)
        approvals: list[dict[str, Any]] = []
        for rec in memory.list_pending_approvals():
            ev = approval_to_event(rec, browser_approve_allowed=False)
            expires_in_s = 0
            try:
                exp = datetime.fromisoformat(rec.expires_at)
                if exp.tzinfo is None:
                    exp = exp.replace(tzinfo=UTC)
                expires_in_s = max(0, int((exp - now).total_seconds()))
            except ValueError:
                expires_in_s = 0
            ev["expires_in_s"] = expires_in_s
            ev["browser_approve_allowed"] = False
            approvals.append(ev)
        pending_plans = [p.to_dict() for p in plan_store.list_pending()]
        return JSONResponse(
            {
                "presence": get_presence_status(),
                "approvals": approvals,
                "steps": get_live_steps()[-10:],
                "pending_plans": pending_plans[:3],
                "speaker_check": speaker_verifier.status(),
            }
        )

    # --- #14 Editable Plan Card ---
    @router.get("/api/plans/pending")
    async def list_pending_plans(session_id: str | None = None) -> JSONResponse:
        plans = [p.to_dict() for p in plan_store.list_pending(session_id=session_id)]
        return JSONResponse({"plans": plans})

    @router.post("/api/plans", status_code=201)
    async def create_plan(payload: PlanCreatePayload) -> JSONResponse:
        try:
            plan = plan_store.create_plan(
                kind=payload.kind,
                title=payload.title,
                session_id=payload.session_id,
                steps=[s.model_dump() for s in payload.steps],
                metadata=payload.metadata,
            )
        except PlanError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        data = plan.to_dict()
        await broadcast({"type": "plan_created", "plan": data})
        return JSONResponse(data, status_code=201)

    @router.post("/api/plans/{plan_id}/steps")
    async def update_plan_steps(plan_id: str, payload: PlanStepsUpdatePayload) -> JSONResponse:
        try:
            plan = plan_store.update_steps(plan_id, payload.ordered_step_ids)
        except PlanError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        data = plan.to_dict()
        await broadcast({"type": "plan_updated", "plan": data})
        return JSONResponse(data)

    @router.post("/api/plans/{plan_id}/confirm")
    async def confirm_plan(plan_id: str, request: Request) -> JSONResponse:
        plan = plan_store.get_plan(plan_id)
        if plan is None:
            raise HTTPException(status_code=404, detail=f"Plan '{plan_id}' not found.")
        if plan.has_red_step and is_mobile_client_request(request):
            raise HTTPException(
                status_code=403,
                detail=(
                    "RED_APPROVAL_MOBILE_FORBIDDEN: Plans containing Red steps must be "
                    "confirmed on the local PC."
                ),
            )
        try:
            confirmed = plan_store.confirm_plan(plan_id)
        except PlanError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        data = confirmed.to_dict()
        await broadcast({"type": "plan_confirmed", "plan": data})
        return JSONResponse(data)

    @router.post("/api/plans/{plan_id}/cancel")
    async def cancel_plan(plan_id: str) -> JSONResponse:
        try:
            cancelled = plan_store.cancel_plan(plan_id)
        except PlanError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        data = cancelled.to_dict()
        await broadcast({"type": "plan_cancelled", "plan": data})
        return JSONResponse(data)

    # --- #16 Natural-Language Scheduling ---
    @router.post("/api/schedule/nl")
    async def schedule_nl(payload: NLSchedulePayload) -> JSONResponse:
        parsed = parse_nl_schedule(payload.text)
        if parsed is None:
            raise HTTPException(
                status_code=400,
                detail="Could not recognize a scheduling phrase.",
            )
        try:
            fp_res = await fast_path_router.handle(
                payload.text, session_id=payload.session_id
            )
        except ApprovalDeniedError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except ApprovalTimeoutError as exc:
            raise HTTPException(status_code=408, detail=str(exc)) from exc
        return JSONResponse(
            {
                "matched": fp_res.matched,
                "intent": fp_res.intent,
                "tier": fp_res.tier.value,
                "reply": fp_res.reply,
                "data": fp_res.data,
            }
        )

    # --- #15 Local Speaker Profile Verification ---
    @router.get("/api/voice/speaker-profile")
    async def get_speaker_profile() -> JSONResponse:
        return JSONResponse(speaker_verifier.status())

    @router.post("/api/voice/speaker-profile/toggle")
    async def toggle_speaker_profile(
        payload: SpeakerTogglePayload, request: Request
    ) -> JSONResponse:
        _require_local_device(request, "Changing speaker verification")
        status = speaker_verifier.set_enabled(payload.enabled, threshold=payload.threshold)
        await broadcast({"type": "speaker_profile_updated", "speaker_check": status})
        return JSONResponse(status)

    @router.post("/api/voice/speaker-profile/enroll")
    async def enroll_speaker_profile(
        payload: SpeakerEnrollPayload, request: Request
    ) -> JSONResponse:
        _require_local_device(request, "Enrolling a speaker voiceprint")
        decoded_chunks: list[bytes] = []
        for raw_b64 in payload.samples_pcm_b64:
            if len(raw_b64) > (MAX_ENROLL_PCM_BYTES * 2):
                raise HTTPException(status_code=413, detail="Enrollment audio sample too large.")
            try:
                pcm = base64.b64decode(raw_b64, validate=True)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail="Invalid base64 PCM sample.") from exc
            if len(pcm) > MAX_ENROLL_PCM_BYTES:
                raise HTTPException(status_code=413, detail="Enrollment audio sample too large.")
            decoded_chunks.append(pcm)
        try:
            status = speaker_verifier.enroll(
                decoded_chunks,
                label=payload.label,
                threshold=payload.threshold,
            )
            if payload.enable:
                status = speaker_verifier.set_enabled(True, threshold=payload.threshold)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        await broadcast({"type": "speaker_profile_updated", "speaker_check": status})
        return JSONResponse(status)

    @router.delete("/api/voice/speaker-profile")
    async def delete_speaker_profile(request: Request) -> JSONResponse:
        _require_local_device(request, "Clearing speaker verification")
        existed = speaker_verifier.clear()
        status = speaker_verifier.status()
        await broadcast({"type": "speaker_profile_updated", "speaker_check": status})
        return JSONResponse({"cleared": existed, **status})

    return router
