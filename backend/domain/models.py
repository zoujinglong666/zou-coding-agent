from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import StrEnum
from typing import Any


class TaskStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    WAITING_APPROVAL = "waiting_approval"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"


class ApprovalStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"


class RiskLevel(StrEnum):
    SAFE = "safe"
    CONFIRM = "confirm"
    FORBIDDEN = "forbidden"


class AgentRole(StrEnum):
    PLANNER = "planner"
    CODER = "coder"
    REVIEWER = "reviewer"


class EventType(StrEnum):
    SESSION_CREATED = "session.created"
    TASK_STARTED = "task.started"
    PLAN_CREATED = "plan.created"
    AGENT_MESSAGE = "agent.message"
    TOOL_CALLED = "tool.called"
    TOOL_RESULT = "tool.result"
    APPROVAL_REQUESTED = "approval.requested"
    APPROVAL_RESOLVED = "approval.resolved"
    TASK_COMPLETED = "task.completed"
    TASK_FAILED = "task.failed"
    ERROR = "error"


@dataclass(slots=True)
class Session:
    id: str
    workspace_path: str
    title: str
    created_at: str


@dataclass(slots=True)
class SubTask:
    title: str
    instruction: str
    status: str = "pending"
    result: str = ""


@dataclass(slots=True)
class Task:
    id: str
    session_id: str
    goal: str
    status: TaskStatus = TaskStatus.PENDING
    plan: list[SubTask] = field(default_factory=list)
    runtime: dict[str, Any] = field(default_factory=dict)
    final_answer: str = ""
    error: str = ""
    created_at: str = ""
    updated_at: str = ""


@dataclass(slots=True)
class LLMToolCall:
    id: str
    name: str
    arguments: dict[str, Any]

    def to_openai_dict(self) -> dict[str, Any]:
        import json

        return {
            "id": self.id,
            "type": "function",
            "function": {"name": self.name, "arguments": json.dumps(self.arguments, ensure_ascii=False)},
        }


@dataclass(slots=True)
class LLMResponse:
    content: str = ""
    tool_calls: list[LLMToolCall] = field(default_factory=list)
    model: str = ""

    def to_assistant_message(self) -> dict[str, Any]:
        msg: dict[str, Any] = {"role": "assistant", "content": self.content or ""}
        if self.tool_calls:
            msg["tool_calls"] = [c.to_openai_dict() for c in self.tool_calls]
        return msg


@dataclass(slots=True)
class ToolResult:
    ok: bool
    output: str = ""
    error: str = ""
    risk: RiskLevel = RiskLevel.SAFE

    def to_text(self) -> str:
        if self.ok:
            return self.output or "(空输出)"
        return f"ERROR: {self.error}"


@dataclass(slots=True)
class Approval:
    id: str
    session_id: str
    task_id: str
    tool_name: str
    arguments: dict[str, Any]
    reason: str
    status: ApprovalStatus = ApprovalStatus.PENDING
    created_at: str = ""
    resolved_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["status"] = str(self.status)
        return d


@dataclass(slots=True)
class Event:
    id: int
    session_id: str
    task_id: str
    type: str
    payload: dict[str, Any]
    created_at: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def serialize_plan(plan: list[SubTask]) -> list[dict[str, Any]]:
    return [asdict(s) for s in plan]
