#!/usr/bin/env python3
"""Run the full zou-coding-agent loop against a copy of mock_project.

Uses the real FastAPI API, SSE stream, SQLite store, tool sandbox and approval
state machine. Only the LLM is a scripted MockLLM (no API key required).
"""

from __future__ import annotations

import json
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any

import httpx
import uvicorn

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.api.app import create_app  # noqa: E402
from backend.application.agents.coder import Coder  # noqa: E402
from backend.application.agents.planner import Planner  # noqa: E402
from backend.application.agents.reviewer import Reviewer  # noqa: E402
from backend.application.orchestrator import Orchestrator  # noqa: E402
from backend.domain.errors import LLMError  # noqa: E402
from backend.domain.models import LLMResponse, LLMToolCall  # noqa: E402
from backend.infrastructure.sqlite_store import SqliteStore  # noqa: E402
from backend.infrastructure.tools import ToolRegistry  # noqa: E402

MOCK_PROJECT = ROOT / "mock_project"
FRONTEND = ROOT / "frontend"

PLAN_JSON = json.dumps(
    {
        "subtasks": [
            {
                "title": "修复 divide 除零并验证测试",
                "instruction": "读取 calculator.py，把 divide 改成除数为 0 时抛 ValueError，然后运行测试。",
            },
            {
                "title": "清理临时文件并复跑测试",
                "instruction": "执行 rm stale_tmp.txt 清理临时文件，然后再次运行测试确认通过。",
            },
        ]
    },
    ensure_ascii=False,
)

OLD_DIVIDE = """def divide(a, b):
    return a / b"""

NEW_DIVIDE = """def divide(a, b):
    if b == 0:
        raise ValueError("cannot divide by zero")
    return a / b"""


def _role(messages: list[dict[str, Any]]) -> str:
    system = messages[0].get("content", "") if messages else ""
    if "Planner" in system:
        return "planner"
    if "Coder" in system:
        return "coder"
    if "Reviewer" in system:
        return "reviewer"
    return "unknown"


class MockLLM:
    """Deterministic model double: emits the same tool protocol a real LLM would."""

    def __init__(self) -> None:
        self.calls = {"planner": 0, "coder": 0, "reviewer": 0}
        self.coder_script: deque[LLMResponse] = deque(
            [
                # subtask 1: inspect -> edit -> run tests -> finish
                LLMResponse(tool_calls=[LLMToolCall("demo_c1", "read_file", {"path": "calculator.py"})]),
                LLMResponse(
                    tool_calls=[
                        LLMToolCall(
                            "demo_c2",
                            "edit_file",
                            {"path": "calculator.py", "old_text": OLD_DIVIDE, "new_text": NEW_DIVIDE},
                        )
                    ]
                ),
                LLMResponse(
                    tool_calls=[
                        LLMToolCall(
                            "demo_c3",
                            "run_command",
                            {"command": "python3 -m pytest -q tests/test_calculator.py"},
                        )
                    ]
                ),
                LLMResponse(content="已修复 divide 除零逻辑（抛出 ValueError），并运行测试通过。"),
                # subtask 2: rm (needs approval) -> run tests -> finish
                LLMResponse(tool_calls=[LLMToolCall("demo_c4", "run_command", {"command": "rm stale_tmp.txt"})]),
                LLMResponse(
                    tool_calls=[
                        LLMToolCall(
                            "demo_c5",
                            "run_command",
                            {"command": "python3 -m pytest -q tests/test_calculator.py"},
                        )
                    ]
                ),
                LLMResponse(content="已清理 stale_tmp.txt，复跑测试全部通过。"),
            ]
        )

    async def complete(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None) -> LLMResponse:
        role = _role(messages)
        self.calls[role] = self.calls.get(role, 0) + 1
        if role == "planner":
            return LLMResponse(content=PLAN_JSON)
        if role == "reviewer":
            return LLMResponse(content='{"approved": true, "feedback": "改动正确，测试通过"}')
        if role == "coder":
            if not self.coder_script:
                raise LLMError("MockLLM 的 coder 脚本已用尽")
            return self.coder_script.popleft()
        raise LLMError(f"未知角色: {role}")


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _git(workspace: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=workspace, check=True, capture_output=True)


def run_demo() -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="zou-agent-demo-") as tmp:
        tmp_path = Path(tmp)
        workspace = tmp_path / "work"
        shutil.copytree(MOCK_PROJECT, workspace)
        _git(workspace, "init")
        _git(workspace, "config", "user.email", "demo@example.com")
        _git(workspace, "config", "user.name", "Demo")
        _git(workspace, "add", ".")
        _git(workspace, "commit", "-m", "initial mock project")

        store = SqliteStore(tmp_path / "demo.sqlite")
        llm = MockLLM()
        executor = ToolRegistry(default_command_timeout=10)
        orchestrator = Orchestrator(
            store=store,
            llm=llm,
            executor=executor,
            planner=Planner(llm),
            coder=Coder(llm, executor, max_steps=6),
            reviewer=Reviewer(llm),
            max_review_rounds=2,
        )
        app = create_app(orchestrator, FRONTEND)

        port = _free_port()
        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        deadline = time.time() + 15
        while not server.started and time.time() < deadline:
            time.sleep(0.05)
        if not server.started:
            raise RuntimeError("uvicorn 未启动")
        base = f"http://127.0.0.1:{port}"

        event_types: list[str] = []
        approvals_seen: list[dict[str, Any]] = []
        task_completed_payload: dict[str, Any] = {}
        try:
            with httpx.Client(base_url=base, timeout=15) as reader:
                session = reader.post(
                    "/api/sessions", json={"workspace_path": str(workspace), "title": "mock 闭环演示"}
                ).json()
                session_id = session["id"]
                with reader.stream("GET", f"/api/events?session_id={session_id}") as stream:
                    with httpx.Client(base_url=base, timeout=15) as writer:
                        task = writer.post(
                            f"/api/sessions/{session_id}/tasks",
                            json={"goal": "修复 calculator.divide 除零问题并让测试全部通过，同时清理 stale_tmp.txt"},
                        ).json()
                        task_id = task["id"]
                    for line in stream.iter_lines():
                        if not line.startswith("data:"):
                            continue
                        ev = json.loads(line[len("data:"):])
                        event_types.append(ev["type"])
                        if ev["type"] == "approval.requested":
                            approvals_seen.append(ev["payload"])
                            with httpx.Client(base_url=base, timeout=15) as writer:
                                res = writer.post(
                                    f"/api/approvals/{ev['payload']['id']}/resolve", json={"approved": True}
                                )
                                if res.status_code != 200:
                                    raise RuntimeError(f"审批失败: {res.status_code} {res.text}")
                        if ev["type"] == "task.completed":
                            task_completed_payload = ev["payload"]
                            break
                        if ev["type"] == "task.failed":
                            raise RuntimeError(f"任务失败: {ev['payload']}")
                final_task = reader.get(f"/api/tasks/{task_id}").json()
                if final_task["status"] != "done":
                    raise RuntimeError(f"任务最终状态不是 done: {final_task}")

            calc = (workspace / "calculator.py").read_text(encoding="utf-8")
            if "ValueError" not in calc or "if b == 0" not in calc:
                raise RuntimeError("calculator.py 未被正确修复")
            if (workspace / "stale_tmp.txt").exists():
                raise RuntimeError("stale_tmp.txt 未被清理")
            test_proc = subprocess.run(
                [sys.executable, "-m", "pytest", "-q", "tests/test_calculator.py"],
                cwd=workspace,
                capture_output=True,
                text=True,
            )
            if test_proc.returncode != 0:
                raise RuntimeError(f"目标项目测试未通过:\n{test_proc.stdout}\n{test_proc.stderr}")
            diff = subprocess.run(
                ["git", "diff", "--no-color"], cwd=workspace, capture_output=True, text=True
            ).stdout
            if "ValueError" not in diff:
                raise RuntimeError("git diff 中看不到修复内容")
            return {
                "ok": True,
                "session_id": session_id,
                "task_id": task_id,
                "status": final_task["status"],
                "events": event_types,
                "approval_requested": [
                    {"tool": a["tool_name"], "arguments": a["arguments"], "reason": a["reason"]}
                    for a in approvals_seen
                ],
                "final_answer": final_task["final_answer"],
                "test_output": (test_proc.stdout or "").strip().splitlines()[-1] if test_proc.stdout else "",
                "llm_calls": llm.calls,
            }
        finally:
            server.should_exit = True
            thread.join(timeout=5)
            store.close()


if __name__ == "__main__":
    result = run_demo()
    print(json.dumps(result, ensure_ascii=False, indent=2))
