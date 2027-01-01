"""Composition root for ACP stdio mode (used when CodeBuddy spawns our harness shim)."""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

from backend.api.acp_harness import run_acp_stdio
from backend.application.agents.coder import Coder
from backend.application.agents.planner import Planner
from backend.application.agents.reviewer import Reviewer
from backend.application.orchestrator import Orchestrator
from backend.config import Settings
from backend.infrastructure.llm_openai import OpenAICompatClient
from backend.infrastructure.sqlite_store import SqliteStore
from backend.infrastructure.tools import ToolRegistry

ROOT = Path(__file__).resolve().parent.parent


def build_orchestrator(settings: Settings | None = None):
    settings = settings or Settings.from_env(ROOT)
    store = SqliteStore(settings.db_path)
    llm = OpenAICompatClient(
        base_url=settings.llm_base_url,
        api_key=settings.llm_api_key,
        model=settings.llm_model,
        timeout_seconds=settings.llm_timeout_seconds,
    )
    executor = ToolRegistry(default_command_timeout=settings.command_timeout_seconds)
    orchestrator = Orchestrator(
        store=store,
        llm=llm,
        executor=executor,
        planner=Planner(llm),
        coder=Coder(llm, executor, max_steps=settings.coder_max_steps),
        reviewer=Reviewer(llm),
        max_review_rounds=settings.max_review_rounds,
    )
    return orchestrator, store


def main() -> None:
    log_path = os.getenv("ZOU_AGENT_ACP_LOG", str(ROOT / "agent_state" / "acp_harness.log"))
    orchestrator, store = build_orchestrator()
    try:
        asyncio.run(run_acp_stdio(orchestrator, log_path=log_path))
    except KeyboardInterrupt:
        pass
    finally:
        store.close()


if __name__ == "__main__":
    main()
