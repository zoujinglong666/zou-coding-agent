"""Composition root for the zou-agent CLI."""

from __future__ import annotations

import os
import sys
from pathlib import Path

from backend.api.cli import run_cli
from backend.application.agents.coder import Coder
from backend.application.agents.planner import Planner
from backend.application.agents.reviewer import Reviewer
from backend.application.orchestrator import Orchestrator
from backend.config import Settings, _load_dotenv
from backend.infrastructure.llm_openai import OpenAICompatClient
from backend.infrastructure.sqlite_store import SqliteStore
from backend.infrastructure.tools import ToolRegistry

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _parse_workspace(argv: list[str]) -> str:
    for idx, arg in enumerate(argv):
        if arg in {"-C", "--workspace"} and idx + 1 < len(argv):
            return argv[idx + 1]
        if arg.startswith("--workspace="):
            return arg.split("=", 1)[1]
    return os.getcwd()


def build_cli_orchestrator(argv: list[str]):
    """Load config with precedence: env > workspace .env > ~/.zou-coding-agent/.env > repo .env."""
    workspace = Path(_parse_workspace(argv)).expanduser().resolve()
    _load_dotenv(workspace / ".env")
    _load_dotenv(Path.home() / ".zou-coding-agent" / ".env")
    explicit_db = os.environ.get("ZOU_AGENT_DB_PATH")
    settings = Settings.from_env(PROJECT_ROOT)
    if not explicit_db:
        state_dir = Path.home() / ".zou-coding-agent"
        state_dir.mkdir(parents=True, exist_ok=True)
        settings.db_path = str(state_dir / "agent.sqlite")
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


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    a = argv
    if "--version" in a:
        from backend.api.cli import VERSION

        print(f"zou-coding-agent {VERSION}")
        return 0
    if "--help" in a or "-h" in a:
        from backend.api.cli import _build_parser

        _build_parser().print_help()
        return 0
    orchestrator, store = build_cli_orchestrator(argv)
    try:
        return run_cli(orchestrator, argv)
    finally:
        store.close()


if __name__ == "__main__":
    raise SystemExit(main())
