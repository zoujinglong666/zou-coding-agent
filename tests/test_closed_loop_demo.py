from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_mock_project_closed_loop_demo():
    proc = subprocess.run(
        [sys.executable, "-X", "utf8", str(ROOT / "scripts" / "demo_closed_loop.py")],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 0, f"demo 失败:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    result = json.loads(proc.stdout)
    assert result["ok"] is True
    assert result["status"] == "done"
    assert result["llm_calls"] == {"planner": 1, "coder": 7, "reviewer": 1}

    events = result["events"]
    for expected in [
        "session.created",
        "task.started",
        "plan.created",
        "tool.called",
        "tool.result",
        "approval.requested",
        "approval.resolved",
        "agent.message",
        "task.completed",
    ]:
        assert expected in events, f"缺少事件 {expected}: {events}"

    approvals = result["approval_requested"]
    assert len(approvals) == 1
    assert approvals[0]["tool"] == "run_command"
    assert approvals[0]["arguments"] == {"command": "rm stale_tmp.txt"}
    assert "passed" in result["test_output"]
    assert "审查结论" in result["final_answer"]
