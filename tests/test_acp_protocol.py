from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
HARNESS_ROOT = "/Applications/CodeBuddy CN.app/Contents/Resources/app/extensions/genie/harness/node_modules/@tencent-ai/agent-harness"


@pytest.mark.skipif(shutil.which("node") is None, reason="node is required")
@pytest.mark.skipif(not Path(HARNESS_ROOT).is_dir(), reason="CodeBuddy harness client package not installed")
def test_acp_adapter_full_turn_with_real_codebuddy_client(tmp_path):
    workspace = tmp_path / "work"
    shutil.copytree(ROOT / "mock_project", workspace)
    subprocess.run(["git", "init", "-q"], cwd=workspace, check=True)
    subprocess.run(["git", "config", "user.email", "demo@example.com"], cwd=workspace, check=True)
    subprocess.run(["git", "config", "user.name", "Demo"], cwd=workspace, check=True)
    subprocess.run(["git", "add", "."], cwd=workspace, check=True)
    subprocess.run(["git", "commit", "-qm", "init"], cwd=workspace, check=True)

    env = {
        **os.environ,
        "PYTHONPATH": str(ROOT),
        "ZOU_AGENT_TEST_DB": str(tmp_path / "acp-demo.sqlite"),
        "ZOU_AGENT_ACP_LOG": str(tmp_path / "acp.log"),
    }
    proc = subprocess.run(
        ["node", str(ROOT / "scripts" / "acp_client_check.mjs"), str(workspace)],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=90,
    )
    assert proc.returncode == 0, f"ACP 协议检查失败:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    result = json.loads(proc.stdout.strip().splitlines()[-1])
    assert result["ok"] is True
    assert result["stopReason"] == "end_turn"
    assert result["ack"]["_meta"]["codebuddy.ai/requestId"]
    assert "state_update" in result["updateTypes"]
    assert "agent_message_chunk" in result["updateTypes"]
    assert "tool_call_update" in result["updateTypes"]
    assert result["toolUpdates"] >= 5
    assert len(result["permissionRequests"]) == 1
    assert result["permissionRequests"][0]["title"] == "需要确认：run_command"
    assert "allow_once" in result["permissionRequests"][0]["options"]
    assert "已清理 stale_tmp.txt" in result["agentText"]

    calc = (workspace / "calculator.py").read_text(encoding="utf-8")
    assert "ValueError" in calc
    assert not (workspace / "stale_tmp.txt").exists()
    tests = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "tests/test_calculator.py"],
        cwd=workspace,
        capture_output=True,
        text=True,
    )
    assert tests.returncode == 0, tests.stdout + tests.stderr
