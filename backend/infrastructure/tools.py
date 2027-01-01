from __future__ import annotations

import asyncio
import fnmatch
import os
from pathlib import Path
from typing import Any

from backend.domain.errors import ApprovalRequired, ToolDenied
from backend.domain.models import RiskLevel, ToolResult
from backend.domain.policy import classify_command, relative_posix, resolve_in_workspace


def _fn(name: str, description: str, properties: dict[str, Any], required: list[str] | None = None) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": properties,
                "required": required or [],
            },
        },
    }


_TOOL_SCHEMAS: dict[str, dict[str, Any]] = {
    "read_file": _fn(
        "read_file",
        "读取工作区内文本文件内容",
        {
            "path": {"type": "string", "description": "相对工作区的文件路径"},
            "start_line": {"type": "integer", "description": "起始行，1 开始"},
            "end_line": {"type": "integer", "description": "结束行（含）"},
        },
        ["path"],
    ),
    "write_file": _fn(
        "write_file",
        "写入/覆盖工作区内文件（自动创建父目录）",
        {
            "path": {"type": "string", "description": "相对工作区的文件路径"},
            "content": {"type": "string", "description": "完整文件内容"},
        },
        ["path", "content"],
    ),
    "edit_file": _fn(
        "edit_file",
        "在工作区内文件中把一段唯一文本替换为新文本",
        {
            "path": {"type": "string"},
            "old_text": {"type": "string", "description": "必须精确匹配且只出现一次"},
            "new_text": {"type": "string"},
        },
        ["path", "old_text", "new_text"],
    ),
    "list_dir": _fn(
        "list_dir",
        "列出工作区内目录内容",
        {"path": {"type": "string", "description": "相对路径，默认 ."}},
    ),
    "search_files": _fn(
        "search_files",
        "在工作区文本文件中按子串搜索",
        {
            "pattern": {"type": "string", "description": "要搜索的子串"},
            "glob": {"type": "string", "description": "文件名 glob，默认 *"},
            "max_results": {"type": "integer", "description": "最多返回条数，默认 50"},
        },
        ["pattern"],
    ),
    "run_command": _fn(
        "run_command",
        "在工作区目录内执行 shell 命令；危险或未知命令会挂起等待用户确认",
        {
            "command": {"type": "string"},
            "timeout_seconds": {"type": "integer", "description": "超时秒数，默认 60"},
        },
        ["command"],
    ),
    "git_diff": _fn(
        "git_diff",
        "查看工作区当前未提交改动 diff",
        {"staged": {"type": "boolean", "description": "是否只看已暂存改动"}},
    ),
}

_CODER_TOOLS = list(_TOOL_SCHEMAS.keys())
_REVIEWER_TOOLS = ["read_file", "list_dir", "search_files", "git_diff", "run_command"]

_SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", ".pytest_cache", ".mypy_cache", ".ruff_cache"}
_MAX_OUTPUT = 8000
_MAX_SEARCH_FILE_BYTES = 1_000_000


class ToolRegistry:
    def __init__(self, *, default_command_timeout: float = 60.0) -> None:
        self._default_command_timeout = default_command_timeout

    def tool_schemas(self, role: str) -> list[dict[str, Any]]:
        if role == "coder":
            names = _CODER_TOOLS
        elif role == "reviewer":
            names = _REVIEWER_TOOLS
        else:
            names = []
        return [_TOOL_SCHEMAS[n] for n in names if n in _TOOL_SCHEMAS]

    async def execute(
        self, name: str, arguments: dict[str, Any], workspace: str, *, approved: bool = False
    ) -> ToolResult:
        args = arguments if isinstance(arguments, dict) else {}
        try:
            if name == "read_file":
                return self._read_file(workspace, args)
            if name == "write_file":
                return self._write_file(workspace, args)
            if name == "edit_file":
                return self._edit_file(workspace, args)
            if name == "list_dir":
                return self._list_dir(workspace, args)
            if name == "search_files":
                return self._search_files(workspace, args)
            if name == "run_command":
                return await self._run_command(workspace, args, approved=approved)
            if name == "git_diff":
                return await self._git_diff(workspace, args)
            return ToolResult(ok=False, error=f"未知工具: {name}")
        except ToolDenied as exc:
            return ToolResult(ok=False, error=str(exc))
        except ApprovalRequired:
            raise
        except Exception as exc:  # noqa: BLE001
            return ToolResult(ok=False, error=f"工具执行失败: {exc}")

    # ---------------- file tools ----------------

    def _read_file(self, workspace: str, args: dict[str, Any]) -> ToolResult:
        path = resolve_in_workspace(workspace, str(args.get("path") or ""))
        if not path.is_file():
            return ToolResult(ok=False, error=f"文件不存在: {args.get('path')}")
        text = path.read_text(encoding="utf-8", errors="replace")
        lines = text.splitlines()
        start = max(1, int(args.get("start_line") or 1))
        end_raw = args.get("end_line")
        end = int(end_raw) if end_raw else len(lines)
        selected = lines[start - 1 : end]
        numbered = "\n".join(f"{i + start}: {line}" for i, line in enumerate(selected))
        rel = relative_posix(workspace, path)
        header = f"{rel} (lines {start}-{min(end, len(lines))} of {len(lines)})\n"
        return ToolResult(ok=True, output=_truncate(header + numbered))

    def _write_file(self, workspace: str, args: dict[str, Any]) -> ToolResult:
        path = resolve_in_workspace(workspace, str(args.get("path") or ""))
        content = str(args.get("content") if args.get("content") is not None else "")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        rel = relative_posix(workspace, path)
        return ToolResult(ok=True, output=f"已写入 {rel}（{len(content)} 字符）")

    def _edit_file(self, workspace: str, args: dict[str, Any]) -> ToolResult:
        path = resolve_in_workspace(workspace, str(args.get("path") or ""))
        if not path.is_file():
            return ToolResult(ok=False, error=f"文件不存在: {args.get('path')}")
        old_text = str(args.get("old_text") or "")
        new_text = str(args.get("new_text") if args.get("new_text") is not None else "")
        if not old_text:
            return ToolResult(ok=False, error="old_text 不能为空")
        text = path.read_text(encoding="utf-8", errors="replace")
        count = text.count(old_text)
        if count == 0:
            return ToolResult(ok=False, error="未找到 old_text，请先 read_file 确认精确内容")
        if count > 1:
            return ToolResult(ok=False, error=f"old_text 出现 {count} 次，请提供更多上下文使其唯一")
        path.write_text(text.replace(old_text, new_text, 1), encoding="utf-8")
        rel = relative_posix(workspace, path)
        return ToolResult(ok=True, output=f"已编辑 {rel}（替换 1 处）")

    def _list_dir(self, workspace: str, args: dict[str, Any]) -> ToolResult:
        path = resolve_in_workspace(workspace, str(args.get("path") or "."))
        if not path.is_dir():
            return ToolResult(ok=False, error=f"目录不存在: {args.get('path')}")
        entries = sorted(path.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
        lines = [f"{p.name}/" if p.is_dir() else p.name for p in entries[:300]]
        if len(entries) > 300:
            lines.append(f"...(共 {len(entries)} 项，已截断)")
        return ToolResult(ok=True, output="\n".join(lines) or "(空目录)")

    def _search_files(self, workspace: str, args: dict[str, Any]) -> ToolResult:
        root = resolve_in_workspace(workspace, ".")
        pattern = str(args.get("pattern") or "")
        if not pattern:
            return ToolResult(ok=False, error="pattern 不能为空")
        glob = str(args.get("glob") or "*")
        max_results = max(1, min(200, int(args.get("max_results") or 50)))
        hits: list[str] = []
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if d not in _SKIP_DIRS]
            for fn in filenames:
                if not fnmatch.fnmatch(fn, glob):
                    continue
                p = Path(dirpath) / fn
                try:
                    if p.stat().st_size > _MAX_SEARCH_FILE_BYTES:
                        continue
                    content = p.read_text(encoding="utf-8", errors="ignore")
                except OSError:
                    continue
                if pattern not in content:
                    continue
                rel = relative_posix(root, p)
                for i, line in enumerate(content.splitlines(), 1):
                    if pattern in line:
                        hits.append(f"{rel}:{i}: {line.strip()[:200]}")
                        if len(hits) >= max_results:
                            return ToolResult(ok=True, output="\n".join(hits))
        return ToolResult(ok=True, output="\n".join(hits) if hits else "(未找到匹配)")

    # ---------------- shell tools ----------------

    async def _run_command(self, workspace: str, args: dict[str, Any], *, approved: bool) -> ToolResult:
        command = str(args.get("command") or "").strip()
        risk, reason = classify_command(command)
        if risk == RiskLevel.FORBIDDEN:
            raise ToolDenied(f"命令被永久禁止：{reason}")
        if risk == RiskLevel.CONFIRM and not approved:
            raise ApprovalRequired("run_command", {"command": command}, reason)

        timeout = float(args.get("timeout_seconds") or self._default_command_timeout)
        timeout = max(1.0, min(timeout, 600.0))
        root = resolve_in_workspace(workspace, ".")
        proc = await asyncio.create_subprocess_shell(
            command,
            cwd=str(root),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            env={**os.environ, "GIT_PAGER": "cat"},
        )
        try:
            stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.communicate()
            return ToolResult(ok=False, error=f"命令超时（>{timeout:.0f}s）: {command}", risk=risk)
        output = (stdout or b"").decode("utf-8", errors="replace")
        code = proc.returncode or 0
        body = _truncate(output)
        if code == 0:
            return ToolResult(ok=True, output=body or "(命令执行成功，无输出)", risk=risk)
        return ToolResult(ok=False, output=body, error=f"命令退出码 {code}: {command}\n{body}", risk=risk)

    async def _git_diff(self, workspace: str, args: dict[str, Any]) -> ToolResult:
        cmd = ["git", "diff", "--no-color"]
        if args.get("staged"):
            cmd.insert(2, "--cached")
        root = resolve_in_workspace(workspace, ".")
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            cwd=str(root),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        stdout, _ = await proc.communicate()
        output = (stdout or b"").decode("utf-8", errors="replace")
        if proc.returncode != 0 and "not a git repository" in output.lower():
            return ToolResult(ok=True, output="(工作区不是 git 仓库，无 diff)")
        return ToolResult(ok=True, output=_truncate(output) if output.strip() else "(无未提交改动)")


def _truncate(text: str, limit: int = _MAX_OUTPUT) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n...(已截断，共 {len(text)} 字符)"
