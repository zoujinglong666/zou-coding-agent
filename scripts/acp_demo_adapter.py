#!/usr/bin/env python3
"""Run the ACP stdio adapter with the scripted demo MockLLM (no API key needed)."""

from __future__ import annotations

import asyncio
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from backend.api.acp_harness import run_acp_stdio  # noqa: E402
from backend.application.agents.coder import Coder  # noqa: E402
from backend.application.agents.planner import Planner  # noqa: E402
from backend.application.agents.reviewer import Reviewer  # noqa: E402
from backend.application.orchestrator import Orchestrator  # noqa: E402
from backend.infrastructure.sqlite_store import SqliteStore  # noqa: E402
from backend.infrastructure.tools import ToolRegistry  # noqa: E402
from demo_closed_loop import MockLLM  # noqa: E402


def main() -> None:
    tmp = tempfile.mkdtemp(prefix="zou-acp-demo-")
    db_path = os.getenv("ZOU_AGENT_TEST_DB", os.path.join(tmp, "demo.sqlite"))
    store = SqliteStore(db_path)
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
    log_path = os.getenv("ZOU_AGENT_ACP_LOG", os.path.join(tmp, "acp.log"))
    try:
        asyncio.run(run_acp_stdio(orchestrator, log_path=log_path))
    finally:
        store.close()


if __name__ == "__main__":
    main()
