from __future__ import annotations

from collections import defaultdict, deque
from typing import Any

import pytest

from backend.application.agents.coder import Coder
from backend.application.agents.planner import Planner
from backend.application.agents.reviewer import Reviewer
from backend.application.orchestrator import Orchestrator
from backend.domain.errors import LLMError
from backend.domain.models import ApprovalStatus, Event, LLMResponse, LLMToolCall, TaskStatus
from backend.infrastructure.sqlite_store import SqliteStore
from backend.infrastructure.tools import ToolRegistry


def _role(messages: list[dict[str, Any]]) -> str:
    system = messages[0].get("content", "") if messages else ""
    if "Planner" in system:
        return "planner"
    if "Coder" in system:
        return "coder"
    if "Reviewer" in system:
        return "reviewer"
    return "unknown"


class FakeLLM:
    def __init__(self, script: dict[str, list[LLMResponse]]) -> None:
        self.script: dict[str, deque[LLMResponse]] = {k: deque(v) for k, v in script.items()}
        self.calls: dict[str, int] = defaultdict(int)

    async def complete(self, messages, tools=None) -> LLMResponse:
        role = _role(messages)
        self.calls[role] += 1
        if not self.script.get(role):
            raise LLMError(f"脚本用尽: {role} 第 {self.calls[role]} 次调用")
        return self.script[role].popleft()


def build_orchestrator(tmp_path, script, *, db_path=None, max_steps: int = 6):
    db = db_path or (tmp_path / "agent.sqlite")
    store = SqliteStore(db)
    llm = FakeLLM(script)
    executor = ToolRegistry(default_command_timeout=5)
    orch = Orchestrator(
        store=store,
        llm=llm,
        executor=executor,
        planner=Planner(llm),
        coder=Coder(llm, executor, max_steps=max_steps),
        reviewer=Reviewer(llm),
        max_review_rounds=2,
    )
    workspace = tmp_path / "repo"
    workspace.mkdir(exist_ok=True)
    session = orch.create_session(str(workspace), "测试会话")
    return orch, session, workspace, store


PLAN = LLMResponse(content='{"subtasks":[{"title":"写文件","instruction":"创建 hello.txt"}]}')


@pytest.mark.asyncio
async def test_autonomous_plan_code_review_flow(tmp_path):
    script = {
        "planner": [PLAN],
        "coder": [
            LLMResponse(tool_calls=[LLMToolCall("c1", "write_file", {"path": "hello.txt", "content": "hello"})]),
            LLMResponse(content="已创建 hello.txt"),
        ],
        "reviewer": [LLMResponse(content='{"approved": true, "feedback": "改动符合目标"}')],
    }
    orch, session, workspace, store = build_orchestrator(tmp_path, script)
    task = await orch.start_task(session.id, "创建 hello.txt")

    assert task.status == TaskStatus.DONE
    assert task.error == ""
    assert (workspace / "hello.txt").read_text() == "hello"
    assert len(task.plan) == 1
    types = [e.type for e in store.list_events(session.id)]
    assert "plan.created" in types
    assert "tool.called" in types
    assert "tool.result" in types
    assert "task.completed" in types


@pytest.mark.asyncio
async def test_dangerous_command_parks_and_resumes_after_approval(tmp_path):
    victim = None
    script = {
        "planner": [PLAN],
        "coder": [
            LLMResponse(tool_calls=[LLMToolCall("c1", "run_command", {"command": "rm victim.txt"})]),
            LLMResponse(content="已删除 victim.txt"),
        ],
        "reviewer": [LLMResponse(content='{"approved": true, "feedback": "通过"}')],
    }
    orch, session, workspace, store = build_orchestrator(tmp_path, script)
    victim = workspace / "victim.txt"
    victim.write_text("x")

    task = await orch.start_task(session.id, "删除 victim.txt")
    assert task.status == TaskStatus.WAITING_APPROVAL
    assert victim.exists()
    approvals = orch.list_approvals(session.id, ApprovalStatus.PENDING)
    assert len(approvals) == 1
    assert approvals[0].tool_name == "run_command"

    task = await orch.resolve_approval(approvals[0].id, True)
    assert task.status == TaskStatus.DONE
    assert not victim.exists()
    assert "已删除" in task.final_answer
    resolved = orch.list_approvals(session.id, ApprovalStatus.APPROVED)
    assert len(resolved) == 1


@pytest.mark.asyncio
async def test_rejected_command_does_not_run(tmp_path):
    script = {
        "planner": [PLAN],
        "coder": [
            LLMResponse(tool_calls=[LLMToolCall("c1", "run_command", {"command": "rm victim.txt"})]),
            LLMResponse(content="已跳过删除操作"),
        ],
        "reviewer": [LLMResponse(content='{"approved": true, "feedback": "通过"}')],
    }
    orch, session, workspace, store = build_orchestrator(tmp_path, script)
    victim = workspace / "victim.txt"
    victim.write_text("x")

    task = await orch.start_task(session.id, "删除 victim.txt")
    assert task.status == TaskStatus.WAITING_APPROVAL
    approval = orch.list_approvals(session.id, ApprovalStatus.PENDING)[0]

    task = await orch.resolve_approval(approval.id, False)
    assert task.status == TaskStatus.DONE
    assert victim.exists()
    assert orch.list_approvals(session.id, ApprovalStatus.REJECTED)


@pytest.mark.asyncio
async def test_forbidden_command_is_rejected_to_model_without_approval(tmp_path):
    script = {
        "planner": [PLAN],
        "coder": [
            LLMResponse(tool_calls=[LLMToolCall("c1", "run_command", {"command": "sudo rm -rf /"})]),
            LLMResponse(content="命令被禁止，未执行"),
        ],
        "reviewer": [LLMResponse(content='{"approved": true, "feedback": "通过"}')],
    }
    orch, session, workspace, store = build_orchestrator(tmp_path, script)
    task = await orch.start_task(session.id, "危险命令")

    assert task.status == TaskStatus.DONE
    assert not orch.list_approvals(session.id)
    results = [e for e in store.list_events(session.id) if e.type == "tool.result"]
    assert results and results[0].payload["ok"] is False


@pytest.mark.asyncio
async def test_reviewer_rejection_triggers_fix_round(tmp_path):
    script = {
        "planner": [PLAN],
        "coder": [
            LLMResponse(tool_calls=[LLMToolCall("c1", "write_file", {"path": "a.txt", "content": "v1"})]),
            LLMResponse(content="第一次完成"),
            LLMResponse(tool_calls=[LLMToolCall("c2", "write_file", {"path": "a.txt", "content": "v2"})]),
            LLMResponse(content="已按审查意见修改"),
        ],
        "reviewer": [
            LLMResponse(content='{"approved": false, "feedback": "内容需要改成 v2"}'),
            LLMResponse(content='{"approved": true, "feedback": "通过"}'),
        ],
    }
    orch, session, workspace, store = build_orchestrator(tmp_path, script)
    task = await orch.start_task(session.id, "写 a.txt")

    assert task.status == TaskStatus.DONE
    assert (workspace / "a.txt").read_text() == "v2"
    assert len(task.plan) == 2
    assert "已按审查意见修改" in task.final_answer


@pytest.mark.asyncio
async def test_max_steps_stops_coder_loop(tmp_path):
    script = {
        "planner": [PLAN],
        "coder": [
            LLMResponse(tool_calls=[LLMToolCall("c1", "list_dir", {"path": "."})]),
            LLMResponse(tool_calls=[LLMToolCall("c2", "list_dir", {"path": "."})]),
        ],
        "reviewer": [LLMResponse(content='{"approved": true, "feedback": "通过"}')],
    }
    orch, session, workspace, store = build_orchestrator(tmp_path, script, max_steps=2)
    task = await orch.start_task(session.id, "一直调用工具")

    assert task.status == TaskStatus.DONE
    assert "最大工具调用步数" in task.final_answer


@pytest.mark.asyncio
async def test_pending_approval_survives_orchestrator_restart(tmp_path):
    db_path = tmp_path / "shared.sqlite"
    script1 = {
        "planner": [PLAN],
        "coder": [LLMResponse(tool_calls=[LLMToolCall("c1", "run_command", {"command": "rm victim.txt"})])],
        "reviewer": [],
    }
    orch1, session, workspace, store1 = build_orchestrator(tmp_path, script1, db_path=db_path)
    victim = workspace / "victim.txt"
    victim.write_text("x")

    task = await orch1.start_task(session.id, "删除 victim.txt")
    assert task.status == TaskStatus.WAITING_APPROVAL
    approval = orch1.list_approvals(session.id, ApprovalStatus.PENDING)[0]
    store1.close()

    # New process/store/orchestrator instance resumes from persisted state.
    script2 = {
        "coder": [LLMResponse(content="重启后已完成删除")],
        "reviewer": [LLMResponse(content='{"approved": true, "feedback": "通过"}')],
    }
    orch2, _, _, store2 = build_orchestrator(tmp_path, script2, db_path=db_path)
    resumed = await orch2.resolve_approval(approval.id, True)

    assert resumed.status == TaskStatus.DONE
    assert not victim.exists()
    assert "重启后已完成删除" in resumed.final_answer
    store2.close()
