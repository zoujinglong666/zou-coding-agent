"""End-to-end acceptance tests through the HTTP API, SSE, and static frontend."""

from __future__ import annotations

import json
import socket
import threading
import time
from collections import defaultdict, deque
from pathlib import Path
from typing import Any

import httpx
import pytest
import uvicorn
from fastapi.testclient import TestClient

from backend.api.app import create_app
from backend.application.agents.coder import Coder
from backend.application.agents.planner import Planner
from backend.application.agents.reviewer import Reviewer
from backend.application.orchestrator import Orchestrator
from backend.domain.errors import LLMError
from backend.domain.models import LLMResponse, LLMToolCall
from backend.infrastructure.sqlite_store import SqliteStore
from backend.infrastructure.tools import ToolRegistry

ROOT = Path(__file__).resolve().parent.parent
FRONTEND = ROOT / "frontend"


def _role(messages: list[dict[str, Any]]) -> str:
    system = messages[0].get("content", "") if messages else ""
    if "Planner" in system:
        return "planner"
    if "Coder" in system:
        return "coder"
    if "Reviewer" in system:
        return "reviewer"
    return "unknown"


class ScriptedLLM:
    def __init__(self, script: dict[str, list[LLMResponse]]) -> None:
        self.script = {k: deque(v) for k, v in script.items()}
        self.calls: dict[str, int] = defaultdict(int)

    async def complete(self, messages, tools=None) -> LLMResponse:
        role = _role(messages)
        self.calls[role] += 1
        if not self.script.get(role):
            raise LLMError(f"脚本用尽: {role} 第 {self.calls[role]} 次调用")
        return self.script[role].popleft()


def _app(tmp_path: Path, script: dict[str, list[LLMResponse]]):
    store = SqliteStore(tmp_path / "acceptance.sqlite")
    llm = ScriptedLLM(script)
    executor = ToolRegistry(default_command_timeout=5)
    orch = Orchestrator(
        store=store,
        llm=llm,
        executor=executor,
        planner=Planner(llm),
        coder=Coder(llm, executor, max_steps=4),
        reviewer=Reviewer(llm),
        max_review_rounds=1,
    )
    return create_app(orch, FRONTEND), orch


def _wait_task(client: TestClient, task_id: str, statuses: set[str], timeout: float = 10.0) -> dict[str, Any]:
    deadline = time.time() + timeout
    last: dict[str, Any] = {}
    while time.time() < deadline:
        res = client.get(f"/api/tasks/{task_id}")
        assert res.status_code == 200, res.text
        last = res.json()
        if last["status"] in statuses:
            return last
        time.sleep(0.05)
    raise AssertionError(f"任务 {task_id} 未在 {timeout}s 内进入 {statuses}，最后状态: {last}")


def _new_session(client: TestClient, workspace: Path, title: str = "") -> dict[str, Any]:
    res = client.post("/api/sessions", json={"workspace_path": str(workspace), "title": title})
    assert res.status_code == 200, res.text
    return res.json()


PLAN = LLMResponse(content='{"subtasks":[{"title":"写文件","instruction":"创建 hello.txt 写入 hello"}]}')


def test_static_frontend_and_health(tmp_path):
    app, _ = _app(tmp_path, {})
    with TestClient(app) as client:
        assert client.get("/api/health").json() == {"status": "ok"}
        index = client.get("/")
        assert index.status_code == 200
        assert "zou-coding-agent" in index.text
        assert 'src="/static/app.js"' in index.text
        js = client.get("/static/app.js")
        assert js.status_code == 200 and "EventSource" in js.text
        css = client.get("/static/styles.css")
        assert css.status_code == 200 and "--accent" in css.text


def test_full_http_flow_task_to_completion(tmp_path):
    script = {
        "planner": [PLAN],
        "coder": [
            LLMResponse(tool_calls=[LLMToolCall("c1", "write_file", {"path": "hello.txt", "content": "hello"})]),
            LLMResponse(content="已创建 hello.txt"),
        ],
        "reviewer": [LLMResponse(content='{"approved": true, "feedback": "通过"}')],
    }
    app, orch = _app(tmp_path, script)
    workspace = tmp_path / "repo"
    workspace.mkdir()
    with TestClient(app) as client:
        session = _new_session(client, workspace, "验收会话")
        assert session["title"] == "验收会话"
        assert session["workspace_path"] == str(workspace.resolve())

        res = client.post(f"/api/sessions/{session['id']}/tasks", json={"goal": "创建 hello.txt"})
        assert res.status_code == 200, res.text
        task = _wait_task(client, res.json()["id"], {"done", "failed"})
        assert task["status"] == "done", task
        assert task["error"] == ""
        assert (workspace / "hello.txt").read_text() == "hello"
        assert len(task["plan"]) == 1
        assert "已创建 hello.txt" in task["final_answer"]

        tasks = client.get(f"/api/sessions/{session['id']}/tasks").json()
        assert [t["id"] for t in tasks] == [task["id"]]
        assert client.get(f"/api/sessions/{session['id']}/approvals").json() == []
        assert client.get(f"/api/sessions/{session['id']}/approvals?status=pending").json() == []
        assert client.get(f"/api/sessions/{session['id']}/approvals?status=bogus").status_code == 400


def test_approval_flow_via_http_approve_and_reject(tmp_path):
    script = {
        "planner": [PLAN, PLAN],
        "coder": [
            LLMResponse(tool_calls=[LLMToolCall("c1", "run_command", {"command": "rm victim.txt"})]),
            LLMResponse(content="已删除 victim.txt"),
            LLMResponse(tool_calls=[LLMToolCall("c2", "run_command", {"command": "rm victim2.txt"})]),
            LLMResponse(content="已跳过删除 victim2.txt"),
        ],
        "reviewer": [
            LLMResponse(content='{"approved": true, "feedback": "通过"}'),
            LLMResponse(content='{"approved": true, "feedback": "通过"}'),
        ],
    }
    app, orch = _app(tmp_path, script)
    workspace = tmp_path / "repo"
    workspace.mkdir()
    victim = workspace / "victim.txt"
    victim.write_text("x")
    victim2 = workspace / "victim2.txt"
    victim2.write_text("y")

    with TestClient(app) as client:
        session = _new_session(client, workspace)

        # --- approve ---
        task = client.post(f"/api/sessions/{session['id']}/tasks", json={"goal": "删除 victim.txt"}).json()
        waiting = _wait_task(client, task["id"], {"waiting_approval", "done", "failed"})
        assert waiting["status"] == "waiting_approval"
        assert victim.exists()
        pending = client.get(f"/api/sessions/{session['id']}/approvals?status=pending").json()
        assert len(pending) == 1
        assert pending[0]["tool_name"] == "run_command"
        assert pending[0]["arguments"] == {"command": "rm victim.txt"}

        res = client.post(f"/api/approvals/{pending[0]['id']}/resolve", json={"approved": True})
        assert res.status_code == 200
        done = _wait_task(client, task["id"], {"done", "failed"})
        assert done["status"] == "done", done
        assert not victim.exists()
        assert "已删除" in done["final_answer"]
        assert client.get(f"/api/sessions/{session['id']}/approvals?status=approved").json()[0]["id"] == pending[0]["id"]

        # resolving again is rejected
        again = client.post(f"/api/approvals/{pending[0]['id']}/resolve", json={"approved": True})
        assert again.status_code == 400

        # --- reject ---
        task2 = client.post(f"/api/sessions/{session['id']}/tasks", json={"goal": "删除 victim2.txt"}).json()
        waiting2 = _wait_task(client, task2["id"], {"waiting_approval", "done", "failed"})
        assert waiting2["status"] == "waiting_approval"
        pending2 = client.get(f"/api/sessions/{session['id']}/approvals?status=pending").json()
        assert len(pending2) == 1
        res = client.post(f"/api/approvals/{pending2[0]['id']}/resolve", json={"approved": False})
        assert res.status_code == 200
        done2 = _wait_task(client, task2["id"], {"done", "failed"})
        assert done2["status"] == "done", done2
        assert victim2.exists()
        assert "已跳过" in done2["final_answer"]


def test_llm_failure_marks_task_failed_and_is_reported(tmp_path):
    app, orch = _app(tmp_path, {})
    workspace = tmp_path / "repo"
    workspace.mkdir()
    with TestClient(app) as client:
        session = _new_session(client, workspace)
        task = client.post(f"/api/sessions/{session['id']}/tasks", json={"goal": "任何目标"}).json()
        failed = _wait_task(client, task["id"], {"failed", "done"})
        assert failed["status"] == "failed"
        assert "规划失败" in failed["error"]
        failed_events = [e for e in orch.list_events(session["id"]) if e.type == "task.failed"]
        assert failed_events and "规划失败" in failed_events[0].payload["error"]


def test_validation_errors(tmp_path):
    app, _ = _app(tmp_path, {})
    workspace = tmp_path / "repo"
    workspace.mkdir()
    with TestClient(app) as client:
        assert client.post("/api/sessions", json={"workspace_path": str(tmp_path / "missing")}).status_code == 400
        session = _new_session(client, workspace)
        assert client.post(f"/api/sessions/{session['id']}/tasks", json={"goal": ""}).status_code == 422
        assert client.post(f"/api/sessions/{session['id']}/tasks", json={"goal": "   "}).status_code == 400
        assert client.post("/api/sessions/ses_nope/tasks", json={"goal": "x"}).status_code == 404
        assert client.get("/api/sessions/ses_nope").status_code == 404
        assert client.get("/api/tasks/task_nope").status_code == 404
        assert client.post("/api/approvals/apr_nope/resolve", json={"approved": True}).status_code == 404


def test_task_status_default_and_session_listing(tmp_path):
    app, _ = _app(tmp_path, {})
    workspace = tmp_path / "repo"
    workspace.mkdir()
    with TestClient(app) as client:
        s1 = _new_session(client, workspace, "")
        assert s1["title"] == workspace.name
        s2 = _new_session(client, workspace, "第二个")
        ids = [s["id"] for s in client.get("/api/sessions").json()]
        assert s1["id"] in ids and s2["id"] in ids
        assert client.get("/api/health").status_code == 200


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def test_sse_streams_live_events_over_real_http(tmp_path):
    script = {
        "planner": [PLAN],
        "coder": [
            LLMResponse(tool_calls=[LLMToolCall("c1", "write_file", {"path": "hello.txt", "content": "hello"})]),
            LLMResponse(content="已创建 hello.txt"),
        ],
        "reviewer": [LLMResponse(content='{"approved": true, "feedback": "通过"}')],
    }
    app, _ = _app(tmp_path, script)
    workspace = tmp_path / "repo"
    workspace.mkdir()
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 10
    while not server.started and time.time() < deadline:
        time.sleep(0.05)
    assert server.started, "uvicorn 未启动"
    base = f"http://127.0.0.1:{port}"
    try:
        with httpx.Client(base_url=base, timeout=10) as client:
            res = client.post("/api/sessions", json={"workspace_path": str(workspace), "title": "sse"})
            assert res.status_code == 200, res.text
            session_id = res.json()["id"]

            seen_types: list[str] = []
            with client.stream("GET", f"/api/events?session_id={session_id}") as stream:
                assert stream.status_code == 200
                assert stream.headers["content-type"].startswith("text/event-stream")
                with httpx.Client(base_url=base, timeout=10) as writer:
                    task_res = writer.post(
                        f"/api/sessions/{session_id}/tasks", json={"goal": "创建 hello.txt"}
                    )
                    assert task_res.status_code == 200, task_res.text
                for line in stream.iter_lines():
                    if not line.startswith("data:"):
                        continue
                    payload = json.loads(line[len("data:"):].strip())
                    seen_types.append(payload["type"])
                    if payload["type"] in {"task.completed", "task.failed"}:
                        break
            assert "task.completed" in seen_types, seen_types
            for expected in ["session.created", "task.started", "plan.created", "tool.called", "tool.result"]:
                assert expected in seen_types, f"缺少事件 {expected}: {seen_types}"
            assert (workspace / "hello.txt").read_text() == "hello"
    finally:
        server.should_exit = True
        thread.join(timeout=5)
