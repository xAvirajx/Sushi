"""Resumable Cross-App Orchestra state machine with single-flight, RSS & breaker guards."""

from __future__ import annotations

import asyncio
import inspect
import logging
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from typing import Any

from sushi.body.safety import SafetyGate, SafetyTier
from sushi.bridge import AntigravityBridge
from sushi.bridge.models import (
    DelegationMode,
    DelegationRequest,
)
from sushi.bridge.safety_guard import check_agy_rss_headroom, validate_workspace_paths
from sushi.channels.urgent_alerts import send_urgent_alert
from sushi.core.config import SushiConfig
from sushi.core.memory import MemoryStore, OrchestraRunRecord
from sushi.core.redaction import redact_secrets
from sushi.core.router import LLMRouter
from sushi.orchestra.models import (
    GrillQuestion,
    OrchestraBusyError,
    OrchestraInvalidStateError,
    OrchestraNotFoundError,
    OrchestraRequest,
    OrchestraRunState,
    OrchestraStage,
    ResearchBackendProtocol,
    VisualQaProtocol,
)
from sushi.orchestra.research import CompositeResearchBackend
from sushi.orchestra.scaffold import EDITABLE_BUILD_SCAFFOLD_FILES, WorkspaceScaffolder
from sushi.orchestra.visual_qa import CrossModelVisualQa
from sushi.verification.models import CriticUnavailableError

logger = logging.getLogger(__name__)

EventCallback = Callable[[dict[str, Any]], Awaitable[None] | None]
ScreenshotFn = Callable[[Path, str], Awaitable[Path]]


def _build_grill_questions(goal: str, research_summary: str) -> list[GrillQuestion]:
    short_goal = goal.strip()[:120]
    has_research = bool(research_summary.strip())
    return [
        GrillQuestion(
            key="scope",
            prompt=f"Confirm the MVP boundary for '{short_goal}' (what is explicitly in vs out)?",
            required=True,
        ),
        GrillQuestion(
            key="constraints",
            prompt=(
                "Confirm runtime/UX constraints based on research findings?"
                if has_research
                else "Confirm key runtime or UX constraints?"
            ),
            required=True,
        ),
        GrillQuestion(
            key="acceptance",
            prompt="What single visible outcome proves Visual QA should return PASS?",
            required=True,
        ),
    ]


def _record_to_state(rec: OrchestraRunRecord) -> OrchestraRunState:
    questions = [
        GrillQuestion(
            key=str(q.get("key") or f"q{idx}"),
            prompt=str(q.get("prompt") or ""),
            required=bool(q.get("required", True)),
        )
        for idx, q in enumerate(rec.grill_questions)
    ]
    return OrchestraRunState(
        run_id=rec.run_id,
        session_id=rec.session_id,
        goal=rec.goal,
        workspace_root=rec.workspace_root,
        stage=OrchestraStage(rec.stage),
        status=rec.status,
        attempt=rec.attempt,
        max_attempts=rec.max_attempts,
        research_summary=rec.research_summary,
        grill_questions=questions,
        grill_answers=dict(rec.grill_answers),
        scaffold_paths=list(rec.scaffold_paths),
        before_png_path=rec.before_png_path,
        after_png_path=rec.after_png_path,
        error_code=rec.error_code,
        created_at=rec.created_at,
        updated_at=rec.updated_at,
    )


async def _default_screenshot(run_dir: Path, label: str) -> Path:
    run_dir.mkdir(parents=True, exist_ok=True)
    target = run_dir / f"{label}.png"
    # Minimal valid 1x1 transparent PNG fallback when headless/no-CDP is active
    target.write_bytes(
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
        b"\x08\x06\x00\x00\x00\x1f\x15c4\x00\x00\x00\rIDATx\x9cc`\x00\x00\x00"
        b"\x02\x00\x01H\xaf\xa4q\x00\x00\x00\x00IEND\xaeB`\x82"
    )
    return target


class OrchestraEngine:
    """Persistent SQLite-backed Cross-App Orchestra pipeline coordinator."""

    def __init__(
        self,
        *,
        config: SushiConfig,
        memory: MemoryStore,
        safety_gate: SafetyGate,
        bridge: AntigravityBridge,
        router: LLMRouter | None = None,
        research_backend: ResearchBackendProtocol | None = None,
        visual_qa: VisualQaProtocol | None = None,
        scaffolder: WorkspaceScaffolder | None = None,
        screenshot_fn: ScreenshotFn | None = None,
        on_event: EventCallback | None = None,
        rss_fn: Callable[[int], float] | None = None,
    ) -> None:
        self._config = config
        self._memory = memory
        self._safety_gate = safety_gate
        self._bridge = bridge
        self._router = router or LLMRouter(config)
        self._research: ResearchBackendProtocol = research_backend or CompositeResearchBackend(
            config=config,
            router=self._router,
        )
        self._visual_qa: VisualQaProtocol = visual_qa or CrossModelVisualQa(
            router=self._router,
            config=config,
        )
        self._scaffolder = scaffolder or WorkspaceScaffolder(safety_gate=safety_gate)
        self._screenshot_fn = screenshot_fn or _default_screenshot
        self._on_event = on_event
        self._rss_fn = rss_fn
        self._run_lock = asyncio.Lock()

    async def _emit(self, payload: dict[str, Any]) -> None:
        if self._on_event is None:
            return
        try:
            res = self._on_event(payload)
            if inspect.isawaitable(res):
                await res
        except Exception:
            logger.exception("orchestra.event_emit_failed type=%s", payload.get("type"))

    def get_run(self, run_id: str) -> OrchestraRunState:
        """Load persisted Orchestra run state from SQLite."""
        rec = self._memory.get_orchestra_run(run_id)
        if rec is None:
            raise OrchestraNotFoundError(run_id)
        return _record_to_state(rec)

    def list_runs(
        self, *, session_id: str | None = None, limit: int = 20
    ) -> list[OrchestraRunState]:
        """List recent Orchestra runs from SQLite."""
        records = self._memory.list_orchestra_runs(session_id=session_id, limit=limit)
        return [_record_to_state(r) for r in records]

    async def start_run(self, request: OrchestraRequest) -> OrchestraRunState:
        """Execute Stage 1 Deep Research and pause cleanly at `AWAITING_GRILL`."""
        if self._run_lock.locked():
            raise OrchestraBusyError()
        async with self._run_lock:
            ws_root, _ = validate_workspace_paths(request.workspace_root, ())
            max_attempts = min(
                int(request.max_attempts),
                int(self._config.orchestra_max_attempts),
            )
            rec = self._memory.create_orchestra_run(
                session_id=request.session_id,
                goal=request.goal,
                workspace_root=str(ws_root),
                stage=OrchestraStage.RESEARCH.value,
                status="running",
                attempt=1,
                max_attempts=max_attempts,
            )
            await self._emit(
                {
                    "type": "orchestra_stage_changed",
                    "run_id": rec.run_id,
                    "session_id": rec.session_id,
                    "stage": OrchestraStage.RESEARCH.value,
                    "attempt": 1,
                }
            )
            try:
                artifact = await self._research.run_research(
                    request.goal,
                    workspace_root=ws_root,
                    timeout_s=float(self._config.agy_timeout_s),
                    allow_cdp_fallback=request.allow_cdp_fallback,
                )
            except Exception as exc:
                err_msg = redact_secrets(str(exc), config=self._config)
                failed = self._memory.update_orchestra_run(
                    rec.run_id,
                    stage=OrchestraStage.FAILED.value,
                    status="failed",
                    error_code="ORCHESTRA_RESEARCH_FAILED",
                )
                self._memory.append_orchestra_step(
                    run_id=rec.run_id,
                    attempt=1,
                    stage=OrchestraStage.RESEARCH.value,
                    status="failed",
                    summary=err_msg,
                )
                assert failed is not None
                raise

            self._memory.append_orchestra_step(
                run_id=rec.run_id,
                attempt=1,
                stage=OrchestraStage.RESEARCH.value,
                status="ok",
                summary=f"[{artifact.backend}] {artifact.summary[:800]}",
            )
            questions = _build_grill_questions(request.goal, artifact.summary)
            paused = self._memory.update_orchestra_run(
                rec.run_id,
                stage=OrchestraStage.AWAITING_GRILL.value,
                status="paused",
                research_summary=artifact.summary,
                grill_questions=[q.model_dump() for q in questions],
            )
            assert paused is not None
            await self._emit(
                {
                    "type": "orchestra_stage_changed",
                    "run_id": paused.run_id,
                    "session_id": paused.session_id,
                    "stage": OrchestraStage.AWAITING_GRILL.value,
                    "attempt": paused.attempt,
                }
            )
            await self._emit(
                {
                    "type": "orchestra_grill_prompt",
                    "run_id": paused.run_id,
                    "session_id": paused.session_id,
                    "questions": [q.model_dump() for q in questions],
                    "research_summary": paused.research_summary[:1000],
                }
            )
            return _record_to_state(paused)

    async def resume_run(
        self,
        run_id: str,
        *,
        answers: Mapping[str, str],
        overwrite_existing: bool = False,
        critical: bool = False,
    ) -> OrchestraRunState:
        """Resume an `AWAITING_GRILL` run through SCAFFOLD -> BUILD -> VISUAL_QA."""
        if self._run_lock.locked():
            raise OrchestraBusyError()
        async with self._run_lock:
            rec = self._memory.get_orchestra_run(run_id)
            if rec is None:
                raise OrchestraNotFoundError(run_id)
            if rec.stage != OrchestraStage.AWAITING_GRILL.value:
                raise OrchestraInvalidStateError(
                    f"Orchestra run '{run_id}' is in stage '{rec.stage}', "
                    "expected 'awaiting_grill'."
                )

            ws_root, _ = validate_workspace_paths(Path(rec.workspace_root), ())
            clean_answers = {str(k): str(v) for k, v in answers.items()}
            rec = self._memory.update_orchestra_run(
                run_id,
                stage=OrchestraStage.SCAFFOLD.value,
                status="running",
                grill_answers=clean_answers,
                clear_error_code=True,
            ) or rec
            await self._emit(
                {
                    "type": "orchestra_stage_changed",
                    "run_id": run_id,
                    "session_id": rec.session_id,
                    "stage": OrchestraStage.SCAFFOLD.value,
                    "attempt": rec.attempt,
                }
            )

            current_stage = OrchestraStage.SCAFFOLD
            current_attempt = int(rec.attempt)
            try:
                scaffold_res = await self._scaffolder.scaffold_workspace(
                    workspace_root=ws_root,
                    goal=rec.goal,
                    research_summary=rec.research_summary,
                    grill_answers=clean_answers,
                    session_id=rec.session_id,
                    overwrite_existing=overwrite_existing,
                )
                rec = self._memory.update_orchestra_run(
                    run_id,
                    scaffold_paths=list(scaffold_res.scaffold_paths),
                ) or rec
                self._memory.append_orchestra_step(
                    run_id=run_id,
                    attempt=rec.attempt,
                    stage=OrchestraStage.SCAFFOLD.value,
                    status="ok",
                    summary=f"Scaffolded {len(scaffold_res.scaffold_paths)} path(s).",
                )

                current_stage = OrchestraStage.BUILD
                check_agy_rss_headroom(
                    self._config,
                    rss_fn=self._rss_fn,
                    label="Orchestra",
                )

                editable_targets = tuple(
                    Path(p)
                    for p in scaffold_res.scaffold_paths
                    if p in EDITABLE_BUILD_SCAFFOLD_FILES
                ) or tuple(Path(p) for p in EDITABLE_BUILD_SCAFFOLD_FILES)

                _, (run_art_dir,) = validate_workspace_paths(
                    ws_root, (Path(".sushi") / "orchestra" / run_id,)
                )
                before_path = await self._screenshot_fn(run_art_dir, "before")
                retry_hint = ""
                last_discrepancies: tuple[str, ...] = ()
                max_attempts = max(1, min(3, int(rec.max_attempts)))

                for attempt in range(1, max_attempts + 1):
                    current_attempt = attempt
                    current_stage = OrchestraStage.BUILD
                    rec = self._memory.update_orchestra_run(
                        run_id,
                        stage=OrchestraStage.BUILD.value,
                        status="running",
                        attempt=attempt,
                    ) or rec
                    await self._emit(
                        {
                            "type": "orchestra_stage_changed",
                            "run_id": run_id,
                            "session_id": rec.session_id,
                            "stage": OrchestraStage.BUILD.value,
                            "attempt": attempt,
                        }
                    )

                    plan_prompt = (
                        f"Plan implementation for goal: {rec.goal}\n"
                        f"Research: {rec.research_summary[:1200]}\n"
                        f"Grill decisions: {clean_answers}\n"
                        f"Tracked scaffold docs: {', '.join(scaffold_res.scaffold_paths)}"
                    )
                    plan_req = DelegationRequest(
                        prompt=plan_prompt,
                        workspace_root=ws_root,
                        mode=DelegationMode.PLAN,
                        target_paths=editable_targets,
                        session_id=rec.session_id,
                        critical=critical,
                        goal=rec.goal,
                        verify=False,
                    )
                    await self._bridge.delegate(plan_req)

                    build_prompt = (
                        f"Implement goal: {rec.goal}\n"
                        f"Follow scaffold specs ({', '.join(scaffold_res.scaffold_paths)})."
                    )
                    if retry_hint:
                        build_prompt += (
                            f"\nFix Visual QA discrepancy from prior attempt: {retry_hint}"
                        )

                    build_req = DelegationRequest(
                        prompt=build_prompt,
                        workspace_root=ws_root,
                        mode=DelegationMode.ACCEPT_EDITS,
                        target_paths=editable_targets,
                        session_id=rec.session_id,
                        critical=critical,
                        goal=rec.goal,
                        verify=False,
                    )
                    build_res = await self._bridge.delegate(build_req)
                    if not build_res.ok:
                        err_code = build_res.error_code or "ORCHESTRA_BUILD_FAILED"
                        self._memory.append_orchestra_step(
                            run_id=run_id,
                            attempt=attempt,
                            stage=OrchestraStage.BUILD.value,
                            status="failed",
                            summary=redact_secrets(
                                build_res.summary[:1000] or err_code, config=self._config
                            ),
                        )
                        failed_build = self._memory.update_orchestra_run(
                            run_id,
                            stage=OrchestraStage.FAILED.value,
                            status="failed",
                            error_code=err_code,
                            before_png_path=str(before_path),
                        )
                        assert failed_build is not None
                        await self._emit(
                            {
                                "type": "orchestra_failed",
                                "run_id": run_id,
                                "session_id": failed_build.session_id,
                                "attempt": attempt,
                                "error_code": err_code,
                            }
                        )
                        return _record_to_state(failed_build)

                    after_path = await self._screenshot_fn(run_art_dir, "after")
                    current_stage = OrchestraStage.VISUAL_QA
                    rec = self._memory.update_orchestra_run(
                        run_id,
                        stage=OrchestraStage.VISUAL_QA.value,
                        before_png_path=str(before_path),
                        after_png_path=str(after_path),
                    ) or rec
                    self._memory.append_orchestra_step(
                        run_id=run_id,
                        attempt=attempt,
                        stage=OrchestraStage.BUILD.value,
                        status="ok",
                        summary=build_res.summary[:1000] or "Antigravity build finished.",
                        artifact_path=str(after_path),
                    )
                    await self._emit(
                        {
                            "type": "orchestra_stage_changed",
                            "run_id": run_id,
                            "session_id": rec.session_id,
                            "stage": OrchestraStage.VISUAL_QA.value,
                            "attempt": attempt,
                        }
                    )

                    try:
                        verdict = await self._visual_qa.evaluate_visual_diff(
                            before_path,
                            after_path,
                            goal=rec.goal,
                            generator_provider="gemini",
                            generator_model=self._config.agy_model or self._config.primary_model,
                        )
                    except CriticUnavailableError as exc:
                        err_summary = redact_secrets(str(exc), config=self._config)
                        last_discrepancies = (err_summary,)
                        self._memory.append_orchestra_step(
                            run_id=run_id,
                            attempt=attempt,
                            stage=OrchestraStage.VISUAL_QA.value,
                            status="failed",
                            summary=err_summary,
                            artifact_path=str(after_path),
                        )
                        break

                    self._memory.append_orchestra_step(
                        run_id=run_id,
                        attempt=attempt,
                        stage=OrchestraStage.VISUAL_QA.value,
                        status=verdict.action.lower(),
                        summary=(
                            f"{verdict.action} "
                            f"({verdict.critic_provider}:{verdict.critic_model})"
                        ),
                        artifact_path=str(after_path),
                    )

                    if verdict.action == "PASS":
                        done = self._memory.update_orchestra_run(
                            run_id,
                            stage=OrchestraStage.COMPLETED.value,
                            status="completed",
                            attempt=attempt,
                            clear_error_code=True,
                        )
                        assert done is not None
                        await self._emit(
                            {
                                "type": "orchestra_completed",
                                "run_id": run_id,
                                "session_id": done.session_id,
                                "attempt": attempt,
                                "before_png_path": str(before_path),
                                "after_png_path": str(after_path),
                            }
                        )
                        return _record_to_state(done)

                    last_discrepancies = verdict.unmet_criteria
                    retry_hint = verdict.retry_hint
                    if build_res.safety_tier == SafetyTier.RED or verdict.action == "ESCALATE":
                        break

                # Circuit breaker tripped
                tripped = self._memory.update_orchestra_run(
                    run_id,
                    stage=OrchestraStage.CIRCUIT_OPEN.value,
                    status="circuit_open",
                    error_code="ORCHESTRA_CIRCUIT_OPEN",
                )
                assert tripped is not None
                await self._emit(
                    {
                        "type": "orchestra_circuit_open",
                        "run_id": run_id,
                        "session_id": tripped.session_id,
                        "attempt": tripped.attempt,
                        "discrepancies": list(last_discrepancies),
                    }
                )
                if critical:
                    await send_urgent_alert(
                        self._config,
                        title="Sushi Orchestra Circuit Open",
                        message=f"Run {run_id} halted after {tripped.attempt} attempt(s).",
                    )
                return _record_to_state(tripped)
            except asyncio.CancelledError:
                self._memory.update_orchestra_run(
                    run_id,
                    stage=OrchestraStage.FAILED.value,
                    status="failed",
                    error_code="ORCHESTRA_CANCELLED",
                )
                self._memory.append_orchestra_step(
                    run_id=run_id,
                    attempt=current_attempt,
                    stage=current_stage.value,
                    status="failed",
                    summary="Orchestra run cancelled.",
                )
                raise
            except Exception as exc:
                err_code = str(getattr(exc, "error_code", None) or type(exc).__name__)[:64]
                err_msg = redact_secrets(str(exc), config=self._config) or err_code
                self._memory.update_orchestra_run(
                    run_id,
                    stage=OrchestraStage.FAILED.value,
                    status="failed",
                    error_code=err_code,
                )
                self._memory.append_orchestra_step(
                    run_id=run_id,
                    attempt=current_attempt,
                    stage=current_stage.value,
                    status="failed",
                    summary=err_msg[:1000],
                )
                raise
