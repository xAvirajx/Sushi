"""Phase 7 FastAPI router: Day Journal, Playbooks, Local File Search, and Task Inbox."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any, Literal, cast

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from sushi.core.config import SushiConfig
from sushi.core.day_journal import DayJournalService
from sushi.core.local_file_index import LocalFileIndex, LocalFileIndexError
from sushi.core.task_inbox import BackgroundTaskInbox, TaskSource
from sushi.learning.playbooks import (
    PlaybookError,
    PlaybookLibrary,
    PlaybookNotFoundError,
    PlaybookRepairError,
)
from sushi.server.auth import is_strict_local_device_request


class JournalTogglePayload(BaseModel):
    """Toggle opt-in Day Journal capture."""

    enabled: bool


class JournalMilestonePayload(BaseModel):
    """Record an explicit Day Journal milestone entry."""

    title: str = Field(min_length=1, max_length=240)
    summary: str = Field(default="", max_length=2000)
    app_name: str = Field(default="", max_length=120)


class PlaybookProposalDecisionPayload(BaseModel):
    """Approve or deny a pending Red playbook repair proposal."""

    approved: bool
    approval_token: str | None = Field(default=None, max_length=256)


class FileRootCreatePayload(BaseModel):
    """Register a consent-scoped allowlisted folder for local file search."""

    path: str = Field(min_length=1, max_length=1024)
    label: str | None = Field(default=None, max_length=120)
    consent_granted: bool = False


class FileAskPayload(BaseModel):
    """Grounded natural-language question over indexed local files."""

    question: str = Field(min_length=1, max_length=1000)
    limit: int = Field(default=5, ge=1, le=25)


class FileDraftHandoffPayload(BaseModel):
    """Stage a draft-only email handoff referencing allowlisted local files."""

    file_paths: list[str] = Field(default_factory=list, max_length=20)
    to: str = Field(min_length=1, max_length=320)
    subject: str = Field(default="", max_length=300)
    body: str = Field(default="", max_length=8000)
    account_id: str | None = Field(default=None, max_length=120)


class TaskDelegationPayload(BaseModel):
    """Track an ephemeral voice/background delegation card in Task Inbox."""

    title: str = Field(min_length=1, max_length=120)
    source: Literal["orchestra", "roster", "inbox", "cron"] = "roster"
    status: Literal["running", "waiting", "paused", "done", "failed", "queued", "locked"] = (
        "running"
    )
    detail: str = Field(default="", max_length=240)


def create_phase7_router(
    *,
    config: SushiConfig,
    require_cookie_auth: Callable[[Request], None],
    day_journal: DayJournalService,
    playbook_library: PlaybookLibrary,
    local_file_index: LocalFileIndex,
    task_inbox: BackgroundTaskInbox,
    get_inbox_service: Callable[[], Any | None],
) -> APIRouter:
    """Create the authenticated Phase 7 API router."""
    auth_deps = [Depends(require_cookie_auth)]
    router = APIRouter(tags=["phase7"], dependencies=auth_deps)

    def _require_local_device(request: Request, action: str) -> None:
        if not is_strict_local_device_request(request, allowed_ports=(config.port,)):
            raise HTTPException(
                status_code=403,
                detail=f"{action} is restricted to the local device.",
            )

    def _find_proposal(proposal_id: str) -> Any | None:
        for item in playbook_library.list_proposals(include_resolved=True):
            if item.proposal_id == proposal_id:
                return item
        return None

    # ── 1. Day Journal (#6) ──────────────────────────────────────────────

    @router.get("/api/journal/status")
    async def journal_status() -> JSONResponse:
        enabled = await day_journal.async_is_enabled()
        return JSONResponse({"enabled": enabled})

    @router.post("/api/journal/toggle")
    async def journal_toggle(payload: JournalTogglePayload) -> JSONResponse:
        enabled = await day_journal.async_set_enabled(payload.enabled)
        return JSONResponse({"enabled": enabled})

    @router.get("/api/journal/entries")
    async def journal_entries(
        limit: int = Query(default=30, ge=1, le=200),
        kind: str | None = Query(default=None),
    ) -> JSONResponse:
        clean_kind = (kind or "").strip() or None
        enabled = await day_journal.async_is_enabled()
        try:
            entries = await day_journal.async_list_entries(kind=clean_kind, limit=limit)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return JSONResponse(
            {
                "enabled": enabled,
                "entries": [entry.to_dict() for entry in entries],
            }
        )

    @router.get("/api/journal/recall")
    async def journal_recall(
        q: str = Query(default="", max_length=500),
        limit: int = Query(default=10, ge=1, le=100),
    ) -> JSONResponse:
        try:
            result = await day_journal.async_recall(q, limit=limit)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return JSONResponse(result.to_dict())

    @router.post("/api/journal/milestone")
    async def journal_milestone(payload: JournalMilestonePayload) -> JSONResponse:
        try:
            entry = await day_journal.async_record_milestone(
                title=payload.title.strip(),
                summary=payload.summary,
                app_name=payload.app_name.strip(),
                explicit=True,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return JSONResponse({"entry": entry.to_dict() if entry is not None else None})

    @router.post("/api/journal/sync-outbound")
    async def journal_sync_outbound() -> JSONResponse:
        synced = await day_journal.async_sync_from_outbound_log()
        return JSONResponse({"synced": synced})

    @router.delete("/api/journal/entries/{entry_id}")
    async def journal_delete_entry(entry_id: int) -> JSONResponse:
        deleted = await day_journal.async_delete_entry(entry_id)
        return JSONResponse({"deleted": deleted})

    @router.delete("/api/journal/entries")
    async def journal_clear_entries() -> JSONResponse:
        cleared = await day_journal.async_clear()
        return JSONResponse({"cleared": cleared})

    # ── 2. Playbooks (#8) ────────────────────────────────────────────────

    @router.get("/api/playbooks")
    async def list_playbooks() -> JSONResponse:
        playbooks = await asyncio.to_thread(playbook_library.list_playbooks)
        proposals = await asyncio.to_thread(playbook_library.list_proposals)
        return JSONResponse(
            {
                "playbooks": [pb.to_dict() for pb in playbooks],
                "proposals": [prop.to_dict() for prop in proposals],
            }
        )

    @router.post("/api/playbooks/{playbook_id}/enable")
    async def enable_playbook(playbook_id: str) -> JSONResponse:
        try:
            result = await playbook_library.enable_playbook(playbook_id)
        except PlaybookNotFoundError as exc:
            raise HTTPException(status_code=404, detail=exc.message) from exc
        except PlaybookError as exc:
            raise HTTPException(status_code=400, detail=exc.message) from exc
        return JSONResponse(result.to_dict())

    @router.post("/api/playbooks/{playbook_id}/disable")
    async def disable_playbook(playbook_id: str) -> JSONResponse:
        try:
            playbook = await asyncio.to_thread(playbook_library.disable_playbook, playbook_id)
        except PlaybookNotFoundError as exc:
            raise HTTPException(status_code=404, detail=exc.message) from exc
        except PlaybookError as exc:
            raise HTTPException(status_code=400, detail=exc.message) from exc
        return JSONResponse({"playbook": playbook.to_dict()})

    @router.post("/api/playbooks/{playbook_id}/self-test")
    async def self_test_playbook(playbook_id: str) -> JSONResponse:
        try:
            result = await playbook_library.self_test(playbook_id)
        except PlaybookNotFoundError as exc:
            raise HTTPException(status_code=404, detail=exc.message) from exc
        except PlaybookError as exc:
            raise HTTPException(status_code=400, detail=exc.message) from exc
        return JSONResponse(result.to_dict())

    @router.post("/api/playbooks/proposals/{proposal_id}/decide")
    async def decide_playbook_proposal(
        proposal_id: str,
        payload: PlaybookProposalDecisionPayload,
        request: Request,
    ) -> JSONResponse:
        _require_local_device(request, "Playbook repair approval")
        existing = await asyncio.to_thread(_find_proposal, proposal_id)
        if existing is None:
            raise HTTPException(
                status_code=404,
                detail=f"Unknown repair proposal '{proposal_id}'.",
            )
        try:
            proposal = await asyncio.to_thread(
                playbook_library.apply_repair_proposal,
                proposal_id,
                approved=payload.approved,
                approval_token=payload.approval_token,
            )
            return JSONResponse({"proposal": proposal.to_dict()})
        except PlaybookRepairError as exc:
            updated = await asyncio.to_thread(_find_proposal, proposal_id)
            msg = exc.message
            lower_msg = msg.lower()
            if (
                not payload.approved
                and updated is not None
                and updated.status == "denied"
                and "denied;" in lower_msg
            ):
                return JSONResponse({"proposal": updated.to_dict()})
            if "expired" in lower_msg or "not pending" in lower_msg:
                raise HTTPException(status_code=409, detail=msg) from exc
            if "unknown repair proposal" in lower_msg:
                raise HTTPException(status_code=404, detail=msg) from exc
            raise HTTPException(status_code=403, detail=msg) from exc
        except PlaybookNotFoundError as exc:
            raise HTTPException(status_code=404, detail=exc.message) from exc
        except PlaybookError as exc:
            raise HTTPException(status_code=400, detail=exc.message) from exc

    @router.get("/api/playbooks/{playbook_id}/skill")
    async def playbook_skill_markdown(playbook_id: str) -> JSONResponse:
        try:
            markdown = await asyncio.to_thread(playbook_library.render_skill_markdown, playbook_id)
        except PlaybookNotFoundError as exc:
            raise HTTPException(status_code=404, detail=exc.message) from exc
        except PlaybookError as exc:
            raise HTTPException(status_code=400, detail=exc.message) from exc
        resolved_pb = await asyncio.to_thread(playbook_library.get_playbook, playbook_id)
        return JSONResponse({"playbook_id": resolved_pb.id, "markdown": markdown})

    # ── 3. Local File Ask & Search (#10) ─────────────────────────────────

    @router.get("/api/files/roots")
    async def list_file_roots() -> JSONResponse:
        roots = await asyncio.to_thread(local_file_index.list_allowed_roots)
        return JSONResponse({"roots": [root.to_dict() for root in roots]})

    @router.post("/api/files/roots")
    async def add_file_root(payload: FileRootCreatePayload, request: Request) -> JSONResponse:
        _require_local_device(request, "Adding a local search folder")
        try:
            root = await asyncio.to_thread(
                local_file_index.add_allowed_root,
                payload.path,
                label=payload.label,
                consent_granted=payload.consent_granted,
            )
        except LocalFileIndexError as exc:
            raise HTTPException(status_code=400, detail=exc.message) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return JSONResponse({"root": root.to_dict()})

    @router.delete("/api/files/roots/{root_id}")
    async def remove_file_root(root_id: str) -> JSONResponse:
        deleted = await asyncio.to_thread(local_file_index.remove_allowed_root, root_id)
        return JSONResponse({"deleted": deleted})

    @router.post("/api/files/index")
    async def index_local_files() -> JSONResponse:
        try:
            stats = await local_file_index.async_index_all()
        except LocalFileIndexError as exc:
            raise HTTPException(status_code=400, detail=exc.message) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return JSONResponse(stats.to_dict())

    @router.get("/api/files/search")
    async def search_local_files(
        q: str = Query(default="", max_length=500),
        limit: int = Query(default=10, ge=1, le=100),
    ) -> JSONResponse:
        try:
            hits = await local_file_index.async_search(q, limit=limit)
        except LocalFileIndexError as exc:
            raise HTTPException(status_code=400, detail=exc.message) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return JSONResponse({"query": q, "hits": [hit.to_dict() for hit in hits]})

    @router.post("/api/files/ask")
    async def ask_local_files(payload: FileAskPayload) -> JSONResponse:
        try:
            result = await local_file_index.async_ask(payload.question, limit=payload.limit)
        except LocalFileIndexError as exc:
            raise HTTPException(status_code=400, detail=exc.message) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return JSONResponse(result.to_dict())

    @router.post("/api/files/draft-handoff")
    async def draft_file_handoff(payload: FileDraftHandoffPayload) -> JSONResponse:
        inbox_service = get_inbox_service()
        try:
            result = await local_file_index.async_draft_handoff(
                inbox_service,
                file_paths=payload.file_paths,
                to=payload.to,
                subject=payload.subject,
                body=payload.body,
                account_id=payload.account_id,
            )
        except LocalFileIndexError as exc:
            raise HTTPException(status_code=400, detail=exc.message) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return JSONResponse(result.to_dict())

    # ── 4. Background Task Inbox (#11) ───────────────────────────────────

    @router.get("/api/task-inbox")
    async def get_task_inbox(
        limit: int = Query(default=12, ge=1, le=100),
        include_completed: bool = Query(default=False),
        source: str | None = Query(default=None),
    ) -> JSONResponse:
        clean_source = (source or "").strip().lower() or None
        try:
            snap = await task_inbox.snapshot(
                limit=limit,
                include_completed=include_completed,
                source=cast(TaskSource | None, clean_source),
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return JSONResponse(snap.to_dict())

    @router.post("/api/task-inbox/delegations")
    async def create_task_delegation(payload: TaskDelegationPayload) -> JSONResponse:
        try:
            card = await asyncio.to_thread(
                task_inbox.track_voice_delegation,
                payload.title.strip(),
                source=payload.source,
                status=payload.status,
                detail=payload.detail,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return JSONResponse({"card": card.to_dict()})

    return router
