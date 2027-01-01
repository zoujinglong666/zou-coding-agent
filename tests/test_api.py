from __future__ import annotations

from fastapi.testclient import TestClient

from backend.api.app import create_app
from backend.application.agents.coder import Coder
from backend.application.agents.planner import Planner
from backend.application.agents.reviewer import Reviewer
from backend.application.orchestrator import Orchestrator
from backend.domain.errors import LLMError
from backend.domain.models import LLMResponse
from backend.infrastructure.sqlite_store import SqliteStore
from backend.infrastructure.tools import ToolRegistry


class IdleLLM:
    async def complete(self, messages, tools=None) -> LLMResponse:
        raise LLMError("测试环境不调用真实模型")


def build_client(tmp_path):
    store = SqliteStore(tmp_path / "t.sqlite")
    llm = IdleLLM()
    executor = ToolRegistry()
    orch = Orchestrator(
        store=store,
        llm=llm,
        executor=executor,
        planner=Planner(llm),
        coder=Coder(llm, executor, max_steps=2),
        reviewer=Reviewer(llm),
    )
    root = tmp_path.parent
    return TestClient(create_app(orch, root / "frontend")), orch


def test_health_and_session_crud(tmp_path):
    client, orch = build_client(tmp_path)
    repo = tmp_path / "repo"
    repo.mkdir()
    assert client.get("/api/health").json() == {"status": "ok"}

    res = client.post("/api/sessions", json={"workspace_path": str(repo), "title": "demo"})
    assert res.status_code == 200
    sid = res.json()["id"]
    sessions = client.get("/api/sessions").json()
    assert any(s["id"] == sid for s in sessions)

    res = client.post("/api/sessions", json={"workspace_path": str(tmp_path / "missing")})
    assert res.status_code == 400


def test_unknown_session_returns_404(tmp_path):
    client, _ = build_client(tmp_path)
    res = client.get("/api/sessions/ses_missing")
    assert res.status_code == 404
