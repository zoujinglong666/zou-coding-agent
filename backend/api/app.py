from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from backend.api.schemas import CreateSessionBody, CreateTaskBody, ResolveApprovalBody
from backend.application.orchestrator import Orchestrator
from backend.domain.errors import DomainError, NotFound
from backend.domain.models import Approval, ApprovalStatus, Event, Session, Task


def _session_dict(s: Session) -> dict[str, Any]:
    return {"id": s.id, "workspace_path": s.workspace_path, "title": s.title, "created_at": s.created_at}


def _task_dict(t: Task) -> dict[str, Any]:
    return {
        "id": t.id,
        "session_id": t.session_id,
        "goal": t.goal,
        "status": str(t.status),
        "plan": [
            {"title": s.title, "instruction": s.instruction, "status": s.status, "result": s.result}
            for s in t.plan
        ],
        "final_answer": t.final_answer,
        "error": t.error,
        "created_at": t.created_at,
        "updated_at": t.updated_at,
    }


def _approval_dict(a: Approval) -> dict[str, Any]:
    return a.to_dict()


def _event_dict(e: Event) -> dict[str, Any]:
    return e.to_dict()


def create_app(orchestrator: Orchestrator, frontend_dir: str | Path) -> FastAPI:
    frontend = Path(frontend_dir).resolve()
    app = FastAPI(title="zou-coding-agent", version="0.1.0")
    background: set[asyncio.Task] = set()

    def _spawn(coro) -> None:
        task = asyncio.create_task(coro)
        background.add(task)
        task.add_done_callback(background.discard)

    @app.exception_handler(NotFound)
    async def _not_found(_request: Request, exc: NotFound):
        return JSONResponse(status_code=404, content={"detail": str(exc)})

    @app.exception_handler(DomainError)
    async def _domain_error(_request: Request, exc: DomainError):
        return JSONResponse(status_code=400, content={"detail": str(exc)})

    @app.get("/api/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/api/sessions")
    async def create_session(body: CreateSessionBody) -> dict[str, Any]:
        try:
            session = orchestrator.create_session(body.workspace_path, body.title)
        except DomainError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return _session_dict(session)

    @app.get("/api/sessions")
    async def list_sessions() -> list[dict[str, Any]]:
        return [_session_dict(s) for s in orchestrator.list_sessions()]

    @app.get("/api/sessions/{session_id}")
    async def get_session(session_id: str) -> dict[str, Any]:
        try:
            session = orchestrator.get_session(session_id)
        except NotFound as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return _session_dict(session)

    @app.get("/api/sessions/{session_id}/tasks")
    async def list_tasks(session_id: str) -> list[dict[str, Any]]:
        return [_task_dict(t) for t in orchestrator.list_tasks(session_id)]

    @app.post("/api/sessions/{session_id}/tasks")
    async def create_task(session_id: str, body: CreateTaskBody) -> dict[str, Any]:
        try:
            task = orchestrator.create_task(session_id, body.goal)
        except (NotFound, DomainError) as exc:
            code = 404 if isinstance(exc, NotFound) else 400
            raise HTTPException(status_code=code, detail=str(exc)) from exc
        _spawn(orchestrator.run_task(task.id))
        return _task_dict(task)

    @app.get("/api/tasks/{task_id}")
    async def get_task(task_id: str) -> dict[str, Any]:
        try:
            task = orchestrator.get_task(task_id)
        except NotFound as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return _task_dict(task)

    @app.get("/api/sessions/{session_id}/approvals")
    async def list_approvals(session_id: str, status: str | None = None) -> list[dict[str, Any]]:
        parsed: ApprovalStatus | None = None
        if status:
            try:
                parsed = ApprovalStatus(status)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=f"未知审批状态: {status}") from exc
        return [_approval_dict(a) for a in orchestrator.list_approvals(session_id, parsed)]

    @app.post("/api/approvals/{approval_id}/resolve")
    async def resolve_approval(approval_id: str, body: ResolveApprovalBody) -> dict[str, Any]:
        try:
            orchestrator_approval_check(approval_id)
        except NotFound as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        _spawn(orchestrator.resolve_approval(approval_id, body.approved))
        return {"ok": True, "approval_id": approval_id, "approved": body.approved}

    def orchestrator_approval_check(approval_id: str) -> None:
        found = False
        for session in orchestrator.list_sessions():
            for approval in orchestrator.list_approvals(session.id):
                if approval.id == approval_id:
                    if approval.status != ApprovalStatus.PENDING:
                        raise DomainError(f"审批已处理: {approval.status}")
                    found = True
                    break
        if not found:
            raise NotFound(f"approval 不存在: {approval_id}")

    @app.get("/api/events")
    async def events(
        session_id: str = Query(min_length=1), after_id: int = Query(default=0, ge=0)
    ) -> StreamingResponse:
        async def stream():
            last = after_id
            idle = 0
            while True:
                batch = orchestrator.list_events(session_id, after_id=last, limit=200)
                if batch:
                    idle = 0
                    for ev in batch:
                        last = ev.id
                        data = json.dumps(_event_dict(ev), ensure_ascii=False, default=str)
                        yield f"id: {ev.id}\ndata: {data}\n\n"
                else:
                    idle += 1
                    if idle >= 30:
                        idle = 0
                        yield ": heartbeat\n\n"
                await asyncio.sleep(0.4)

        return StreamingResponse(
            stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    if frontend.is_dir():
        app.mount("/static", StaticFiles(directory=str(frontend)), name="static")

        @app.get("/")
        async def index() -> FileResponse:
            return FileResponse(str(frontend / "index.html"))

    return app
