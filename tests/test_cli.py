from __future__ import annotations

import asyncio
import io
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from backend.api.cli import run_cli  # noqa: E402
from backend.application.agents.coder import Coder  # noqa: E402
from backend.application.agents.planner import Planner  # noqa: E402
from backend.application.agents.reviewer import Reviewer  # noqa: E402
from backend.application.orchestrator import Orchestrator  # noqa: E402
from backend.infrastructure.sqlite_store import SqliteStore  # noqa: E402
from backend.infrastructure.tools import ToolRegistry  # noqa: E402
from demo_closed_loop import MockLLM  # noqa: E402

GOAL = "修复 calculator.divide 除零问题并让测试全部通过，同时清理 stale_tmp.txt"


class FakeTTY(io.StringIO):
    def isatty(self) -> bool:
        return True


def _prepare_workspace(tmp_path: Path) -> Path:
    workspace = tmp_path / "work"
    shutil.copytree(ROOT / "mock_project", workspace)
    subprocess.run(["git", "init", "-q"], cwd=workspace, check=True)
    subprocess.run(["git", "config", "user.email", "demo@example.com"], cwd=workspace, check=True)
    subprocess.run(["git", "config", "user.name", "Demo"], cwd=workspace, check=True)
    subprocess.run(["git", "add", "."], cwd=workspace, check=True)
    subprocess.run(["git", "commit", "-qm", "init"], cwd=workspace, check=True)
    return workspace


def _build_orchestrator(tmp_path: Path) -> Orchestrator:
    llm = MockLLM()
    executor = ToolRegistry(default_command_timeout=10)
    return Orchestrator(
        store=SqliteStore(tmp_path / "cli.sqlite"),
        llm=llm,
        executor=executor,
        planner=Planner(llm),
        coder=Coder(llm, executor, max_steps=6),
        reviewer=Reviewer(llm),
        max_review_rounds=2,
    )


def _run_cli(orch, tmp_path, workspace, argv, stdin_text=""):
    out = io.StringIO()
    code = run_cli(orch, ["-C", str(workspace), *argv], stdin=FakeTTY(stdin_text), stdout=out)
    return code, out.getvalue()


def test_cli_one_shot_with_approval_prompt(tmp_path):
    workspace = _prepare_workspace(tmp_path)
    orch = _build_orchestrator(tmp_path)
    code, text = _run_cli(orch, tmp_path, workspace, [GOAL], stdin_text="y\n")
    assert code == 0
    assert "[plan]" in text
    assert "[tool] read_file" in text
    assert "[confirm]" in text and "允许执行" in text
    assert "已批准" in text
    assert "[done]" in text
    assert "已清理 stale_tmp.txt" in text
    calc = (workspace / "calculator.py").read_text(encoding="utf-8")
    assert "ValueError" in calc
    assert not (workspace / "stale_tmp.txt").exists()
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "tests/test_calculator.py"],
        cwd=workspace,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_cli_approval_reject_does_not_run_command(tmp_path):
    workspace = _prepare_workspace(tmp_path)
    orch = _build_orchestrator(tmp_path)
    code, text = _run_cli(orch, tmp_path, workspace, [GOAL], stdin_text="n\n")
    assert code == 0
    assert "已拒绝" in text
    assert (workspace / "stale_tmp.txt").exists()
    assert "ValueError" in (workspace / "calculator.py").read_text(encoding="utf-8")


def test_cli_auto_approve_flag(tmp_path):
    workspace = _prepare_workspace(tmp_path)
    orch = _build_orchestrator(tmp_path)
    code, text = _run_cli(orch, tmp_path, workspace, ["-y", GOAL], stdin_text="")
    assert code == 0
    assert "自动批准" in text
    assert not (workspace / "stale_tmp.txt").exists()


def test_cli_non_tty_defaults_to_reject(tmp_path):
    workspace = _prepare_workspace(tmp_path)
    orch = _build_orchestrator(tmp_path)
    out = io.StringIO()
    code = run_cli(orch, ["-C", str(workspace), GOAL], stdin=io.StringIO("y\n"), stdout=out)
    assert code == 0
    assert "非交互环境，默认拒绝" in out.getvalue()
    assert (workspace / "stale_tmp.txt").exists()


def test_cli_interactive_repl_and_exit(tmp_path):
    workspace = _prepare_workspace(tmp_path)
    orch = _build_orchestrator(tmp_path)
    out = io.StringIO()
    code = run_cli(
        orch,
        ["-C", str(workspace)],
        stdin=FakeTTY("修复计算器除零问题\n/exit\n"),
        stdout=out,
    )
    assert code == 0
    text = out.getvalue()
    assert "交互模式" in text
    assert "[plan]" in text
    assert "[done]" in text


def test_cli_launcher_version_and_installer(tmp_path):
    launcher = ROOT / "bin" / "zou-agent"
    proc = subprocess.run(
        [sys.executable, str(launcher), "--version"], capture_output=True, text=True, timeout=30
    )
    assert proc.returncode == 0
    assert "zou-coding-agent" in proc.stdout

    bin_dir = tmp_path / "bin"
    install = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "install_cli.py"), "--bin-dir", str(bin_dir)],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert install.returncode == 0, install.stdout + install.stderr
    linked = bin_dir / "zou-agent"
    assert linked.is_symlink()
    assert linked.resolve() == launcher.resolve()

    ver = subprocess.run([str(linked), "--version"], capture_output=True, text=True, timeout=30)
    assert ver.returncode == 0
    assert "zou-coding-agent" in ver.stdout

    uninstall = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "install_cli.py"), "--bin-dir", str(bin_dir), "--uninstall"],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert uninstall.returncode == 0
    assert not linked.exists() and not linked.is_symlink()
