from __future__ import annotations

import pytest

from backend.domain.errors import ApprovalRequired
from backend.infrastructure.tools import ToolRegistry


@pytest.fixture
def registry():
    return ToolRegistry(default_command_timeout=10)


async def test_write_read_edit_roundtrip(tmp_path, registry):
    res = await registry.execute("write_file", {"path": "pkg/a.txt", "content": "hello world"}, str(tmp_path))
    assert res.ok
    res = await registry.execute("read_file", {"path": "pkg/a.txt"}, str(tmp_path))
    assert res.ok and "hello world" in res.output
    res = await registry.execute("edit_file", {"path": "pkg/a.txt", "old_text": "world", "new_text": "agent"}, str(tmp_path))
    assert res.ok
    assert (tmp_path / "pkg/a.txt").read_text() == "hello agent"


async def test_tools_reject_path_escape(tmp_path, registry):
    res = await registry.execute("read_file", {"path": "../etc/passwd"}, str(tmp_path))
    assert not res.ok
    res = await registry.execute("write_file", {"path": "/tmp/evil.txt", "content": "x"}, str(tmp_path))
    assert not res.ok


async def test_list_and_search(tmp_path, registry):
    (tmp_path / "src").mkdir()
    (tmp_path / "src/main.py").write_text("def add(a, b):\n    return a + b\n")
    res = await registry.execute("list_dir", {"path": "."}, str(tmp_path))
    assert res.ok and "src/" in res.output
    res = await registry.execute("search_files", {"pattern": "def add"}, str(tmp_path))
    assert res.ok and "src/main.py:1" in res.output


async def test_safe_command_runs(tmp_path, registry):
    (tmp_path / "x.txt").write_text("hi")
    res = await registry.execute("run_command", {"command": "ls"}, str(tmp_path))
    assert res.ok and "x.txt" in res.output


async def test_confirm_command_requires_approval(tmp_path, registry):
    (tmp_path / "victim.txt").write_text("hi")
    with pytest.raises(ApprovalRequired):
        await registry.execute("run_command", {"command": "rm victim.txt"}, str(tmp_path))
    assert (tmp_path / "victim.txt").exists()
    res = await registry.execute("run_command", {"command": "rm victim.txt"}, str(tmp_path), approved=True)
    assert res.ok
    assert not (tmp_path / "victim.txt").exists()


async def test_forbidden_command_never_runs(tmp_path, registry):
    res = await registry.execute("run_command", {"command": "sudo rm -rf /"}, str(tmp_path), approved=True)
    assert not res.ok
    assert "禁止" in res.error


async def test_command_timeout_is_reported(tmp_path, registry):
    res = await registry.execute(
        "run_command", {"command": "sleep 3", "timeout_seconds": 1}, str(tmp_path), approved=True
    )
    assert not res.ok
    assert "超时" in res.error


async def test_git_diff_handles_non_repo_and_modified_file(tmp_path, registry):
    res = await registry.execute("git_diff", {}, str(tmp_path))
    assert res.ok and "不是 git 仓库" in res.output

    import subprocess

    repo = tmp_path / "repo"
    repo.mkdir()
    def git(*args):
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)

    git("init")
    git("config", "user.email", "test@example.com")
    git("config", "user.name", "Test")
    (repo / "a.txt").write_text("v1")
    git("add", "a.txt")
    git("commit", "-m", "init")
    (repo / "a.txt").write_text("v2")
    res = await registry.execute("git_diff", {}, str(repo))
    assert res.ok and "+v2" in res.output and "-v1" in res.output
