from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from backend.application.agents.coder import (
    Coder,
    CoderEvent,
    CoderPaused,
    pending_to_tool_call,
    tool_call_to_pending,
)
from backend.application.agents.planner import Planner
from backend.application.agents.reviewer import Reviewer
from backend.application.ports import LLMClient, SessionStore, ToolExecutor
from backend.domain.errors import DomainError, NotFound
from backend.domain.models import (
    AgentRole,
    Approval,
    ApprovalStatus,
    Event,
    EventType,
    Session,
    SubTask,
    Task,
    TaskStatus,
    ToolResult,
    serialize_plan,
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid4().hex[:12]}"


class Orchestrator:
    """Multi-agent state machine: plan -> coder -> review, with persistent approval pauses."""

    def __init__(
        self,
        *,
        store: SessionStore,
        llm: LLMClient,
        executor: ToolExecutor,
        planner: Planner,
        coder: Coder,
        reviewer: Reviewer,
        max_review_rounds: int = 2,
    ) -> None:
        self._store = store
        self._llm = llm
        self._executor = executor
        self._planner = planner
        self._coder = coder
        self._reviewer = reviewer
        self._max_review_rounds = max_review_rounds

    # ---------------- Queries ----------------

    def create_session(self, workspace_path: str, title: str = "") -> Session:
        root = Path(workspace_path).expanduser().resolve()
        if not root.is_dir():
            raise DomainError(f"工作区不存在或不是目录: {root}")
        session = Session(
            id=_new_id("ses"),
            workspace_path=str(root),
            title=title.strip() or root.name,
            created_at=_now(),
        )
        self._store.create_session(session)
        self._emit(session.id, "", EventType.SESSION_CREATED, {"workspace_path": session.workspace_path, "title": session.title})
        return session

    def list_sessions(self) -> list[Session]:
        return self._store.list_sessions()

    def get_session(self, session_id: str) -> Session:
        session = self._store.get_session(session_id)
        if session is None:
            raise NotFound(f"session 不存在: {session_id}")
        return session

    def list_tasks(self, session_id: str) -> list[Task]:
        return self._store.list_tasks(session_id)

    def get_task(self, task_id: str) -> Task:
        task = self._store.get_task(task_id)
        if task is None:
            raise NotFound(f"task 不存在: {task_id}")
        return task

    def list_events(self, session_id: str, after_id: int = 0, limit: int = 500) -> list[Event]:
        return self._store.list_events(session_id, after_id=after_id, limit=limit)

    def list_approvals(self, session_id: str, status: ApprovalStatus | None = None) -> list[Approval]:
        return self._store.list_approvals(session_id, status=status)

    # ---------------- Commands ----------------

    def create_task(self, session_id: str, goal: str) -> Task:
        session = self.get_session(session_id)
        goal = goal.strip()
        if not goal:
            raise DomainError("任务目标不能为空")
        task = Task(
            id=_new_id("task"),
            session_id=session.id,
            goal=goal,
            status=TaskStatus.PENDING,
            created_at=_now(),
            updated_at=_now(),
        )
        self._store.create_task(task)
        self._emit(session.id, task.id, EventType.TASK_STARTED, {"goal": goal})
        return task

    async def run_task(self, task_id: str) -> None:
        await self._run(task_id)

    async def start_task(self, session_id: str, goal: str) -> Task:
        task = self.create_task(session_id, goal)
        await self.run_task(task.id)
        return self.get_task(task.id)

    def mark_cancelled(self, task_id: str) -> None:
        """Best-effort cancellation: mark a non-terminal task as cancelled."""
        task = self._store.get_task(task_id)
        if task is None or task.status in {TaskStatus.DONE, TaskStatus.FAILED, TaskStatus.CANCELLED}:
            return
        task.status = TaskStatus.CANCELLED
        task.runtime.pop("pending", None)
        task.updated_at = _now()
        self._store.update_task(task)

    async def resolve_approval(self, approval_id: str, approved: bool) -> Task:
        approval = self._store.get_approval(approval_id)
        if approval is None:
            raise NotFound(f"approval 不存在: {approval_id}")
        if approval.status != ApprovalStatus.PENDING:
            raise DomainError(f"审批已处理: {approval.status}")
        task = self._store.get_task(approval.task_id)
        if task is None:
            raise NotFound(f"task 不存在: {approval.task_id}")
        pending = task.runtime.get("pending")
        if not pending or pending.get("approval_id") != approval.id:
            raise DomainError("任务没有对应的挂起操作，无法恢复")
        session = self.get_session(task.session_id)
        workspace = session.workspace_path

        status = ApprovalStatus.APPROVED if approved else ApprovalStatus.REJECTED
        self._store.resolve_approval(approval.id, status)
        self._emit(session.id, task.id, EventType.APPROVAL_RESOLVED, {"approval_id": approval.id, "approved": approved})

        call = pending_to_tool_call(pending["tool_call"])
        if approved:
            try:
                result = await self._executor.execute(call.name, call.arguments, workspace, approved=True)
            except DomainError as exc:
                result = ToolResult(ok=False, error=str(exc))
        else:
            result = ToolResult(
                ok=False,
                error="用户拒绝了该操作。请改用安全方案或跳过该步骤，并向用户说明需要人工处理的部分。",
            )
        self._emit(
            session.id,
            task.id,
            EventType.TOOL_RESULT,
            {"tool": call.name, "ok": result.ok, "output": result.output[:2000], "error": result.error},
        )
        messages = list(pending["messages"])
        messages.append(
            {"role": "tool", "tool_call_id": call.id, "name": call.name, "content": result.to_text()}
        )
        task.runtime.pop("pending", None)
        task.status = TaskStatus.RUNNING
        task.updated_at = _now()
        self._store.update_task(task)

        index = int(task.runtime.get("index", 0))
        emit = self._coder_emitter(session.id, task.id)
        try:
            coder_result = await self._coder.run_after_approval(messages, workspace, emit=emit)
        except CoderPaused as paused:
            self._park(task, paused, index)
            return self.get_task(task.id)
        except DomainError as exc:
            self._fail(task, str(exc))
            return self.get_task(task.id)

        if index < len(task.plan):
            subtask = task.plan[index]
            subtask.status = "done"
            subtask.result = coder_result.content
        task.runtime["index"] = index + 1
        task.updated_at = _now()
        self._store.update_task(task)
        self._emit(
            session.id,
            task.id,
            EventType.AGENT_MESSAGE,
            {"role": AgentRole.CODER.value, "content": coder_result.content},
        )
        await self._drive_safe(task.id)
        return self.get_task(task.id)

    # ---------------- Internal state machine ----------------

    async def _run(self, task_id: str) -> None:
        task = self._store.get_task(task_id)
        if task is None:
            return
        task.status = TaskStatus.RUNNING
        task.updated_at = _now()
        self._store.update_task(task)

        if not task.plan:
            session = self.get_session(task.session_id)
            try:
                plan = await self._planner.plan(task.goal, session.workspace_path)
            except DomainError as exc:
                self._fail(task, f"规划失败: {exc}")
                return
            task.plan = plan
            task.runtime.setdefault("index", 0)
            task.runtime.setdefault("review_round", 0)
            task.updated_at = _now()
            self._store.update_task(task)
            self._emit(
                session.id,
                task.id,
                EventType.PLAN_CREATED,
                {"plan": serialize_plan(plan)},
            )

        await self._drive_safe(task.id)

    async def _drive_safe(self, task_id: str) -> None:
        task = self._store.get_task(task_id)
        if task is None:
            return
        try:
            await self._drive(task)
        except DomainError as exc:
            self._fail(task, str(exc))
        except Exception as exc:  # noqa: BLE001 - surface unexpected failures to the user
            self._fail(task, f"内部错误: {exc}")

    async def _drive(self, task: Task) -> None:
        session = self.get_session(task.session_id)
        workspace = session.workspace_path
        emit = self._coder_emitter(session.id, task.id)

        while True:
            index = int(task.runtime.get("index", 0))
            if index < len(task.plan):
                subtask = task.plan[index]
                if subtask.status == "done":
                    task.runtime["index"] = index + 1
                    task.updated_at = _now()
                    self._store.update_task(task)
                    continue
                messages = self._coder.initial_messages(
                    task.goal,
                    index + 1,
                    len(task.plan),
                    subtask.title,
                    subtask.instruction,
                )
                try:
                    result = await self._coder.run(messages, workspace, emit=emit)
                except CoderPaused as paused:
                    self._park(task, paused, index)
                    return
                subtask.status = "done"
                subtask.result = result.content
                task.runtime["index"] = index + 1
                task.updated_at = _now()
                self._store.update_task(task)
                self._emit(
                    session.id,
                    task.id,
                    EventType.AGENT_MESSAGE,
                    {"role": AgentRole.CODER.value, "subtask": subtask.title, "content": result.content},
                )
                continue

            # All subtasks done -> Reviewer
            results_text = "\n".join(
                f"- [{s.status}] {s.title}: {s.result or '无结果'}" for s in task.plan
            )
            diff_text = ""
            try:
                diff_result = await self._executor.execute("git_diff", {}, workspace, approved=True)
                diff_text = diff_result.output if diff_result.ok else f"(获取 diff 失败: {diff_result.error})"
            except DomainError as exc:
                diff_text = f"(获取 diff 失败: {exc})"

            review = await self._reviewer.review(task.goal, results_text, diff_text[:12000])
            self._emit(
                session.id,
                task.id,
                EventType.AGENT_MESSAGE,
                {
                    "role": AgentRole.REVIEWER.value,
                    "approved": review.approved,
                    "content": review.feedback,
                },
            )
            review_round = int(task.runtime.get("review_round", 0))
            if review.approved or review_round >= self._max_review_rounds:
                last_result = next((s.result for s in reversed(task.plan) if s.result), "")
                task.status = TaskStatus.DONE
                task.final_answer = (
                    f"{last_result}\n\n审查结论：{review.feedback or ('通过' if review.approved else '未通过')}".strip()
                )
                task.updated_at = _now()
                self._store.update_task(task)
                self._emit(
                    session.id,
                    task.id,
                    EventType.TASK_COMPLETED,
                    {"answer": task.final_answer, "approved": review.approved},
                )
                return

            review_round += 1
            task.runtime["review_round"] = review_round
            task.plan.append(
                SubTask(
                    title=f"根据审查意见修改（第 {review_round} 轮）",
                    instruction=review.feedback or "修复审查发现的问题并重新验证。",
                )
            )
            task.updated_at = _now()
            self._store.update_task(task)

    def _park(self, task: Task, paused: CoderPaused, index: int) -> None:
        approval = Approval(
            id=_new_id("apr"),
            session_id=task.session_id,
            task_id=task.id,
            tool_name=paused.tool_call.name,
            arguments=paused.tool_call.arguments,
            reason=paused.reason,
            status=ApprovalStatus.PENDING,
            created_at=_now(),
        )
        self._store.create_approval(approval)
        task.runtime["pending"] = {
            "approval_id": approval.id,
            "subtask_index": index,
            "messages": paused.messages,
            "tool_call": tool_call_to_pending(paused.tool_call),
        }
        task.status = TaskStatus.WAITING_APPROVAL
        task.updated_at = _now()
        self._store.update_task(task)
        self._emit(task.session_id, task.id, EventType.APPROVAL_REQUESTED, approval.to_dict())

    def _fail(self, task: Task, error: str) -> None:
        task.status = TaskStatus.FAILED
        task.error = error
        task.updated_at = _now()
        self._store.update_task(task)
        self._emit(
            task.session_id,
            task.id,
            EventType.TASK_FAILED,
            {"error": error},
        )

    def _emit(self, session_id: str, task_id: str, etype: EventType, payload: dict[str, Any]) -> None:
        self._store.append_event(session_id, task_id, str(etype), payload)

    def _coder_emitter(self, session_id: str, task_id: str):
        def emit(event: CoderEvent) -> None:
            self._emit(session_id, task_id, event.type, event.payload)

        return emit
