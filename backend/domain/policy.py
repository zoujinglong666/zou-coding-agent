from __future__ import annotations

import re
import shlex
from pathlib import Path, PurePosixPath

from .errors import ToolDenied
from .models import RiskLevel


# ---------------- Path guard ----------------

def resolve_in_workspace(workspace: str | Path, requested: str) -> Path:
    """Resolve a user/model supplied path, refusing anything outside the workspace."""
    root = Path(workspace).expanduser().resolve()
    if not root.is_dir():
        raise ToolDenied(f"工作区不存在或不是目录: {root}")
    raw = (requested or ".").strip()
    if raw.startswith("~"):
        raise ToolDenied(f"不允许访问工作区外的路径: {requested}")
    candidate = Path(raw)
    if not candidate.is_absolute():
        candidate = root / candidate
    resolved = candidate.resolve()
    try:
        resolved.relative_to(root)
    except ValueError as exc:
        raise ToolDenied(f"路径越界（工作区之外）: {requested}") from exc
    return resolved


def relative_posix(workspace: str | Path, target: Path) -> str:
    root = Path(workspace).expanduser().resolve()
    return PurePosixPath(target.resolve().relative_to(root)).as_posix()


# ---------------- Command policy ----------------

_FORBIDDEN_PATTERNS = [
    re.compile(r"(^|[;&|]\s*)sudo\b"),
    re.compile(r"(^|[;&|]\s*)(shutdown|reboot|halt|poweroff)\b"),
    re.compile(r"(^|[;&|]\s*)mkfs(\.\w+)?\b"),
    re.compile(r"(^|[;&|]\s*)dd\s+.*\bof=/dev/"),
    re.compile(r"\brm\s+(-[a-zA-Z]*r[a-zA-Z]*f|-[a-zA-Z]*f[a-zA-Z]*r)(\s+/\s*|\s+/\*|\s+~)"),
    re.compile(r"(curl|wget)[^|;&]*\|\s*(ba)?sh\b"),
    re.compile(r":\s*\(\s*\)\s*\{"),
    re.compile(r"(^|[;&|]\s*)chown\s+root\b"),
]

_SAFE_COMMANDS = {
    "ls", "pwd", "cat", "head", "tail", "find", "grep", "rg", "wc", "tree",
    "git", "echo", "which", "python", "python3", "pytest", "node", "npm", "pnpm",
    "yarn", "go", "cargo", "make", "diff", "stat", "file",
}

_SAFE_GIT_SUBCOMMANDS = {
    "status", "diff", "log", "show", "branch", "rev-parse", "ls-files", "blame", "describe",
}

_SAFE_NPM_SUBCOMMANDS = {"test", "run", "ls", "list", "--version", "-v"}
_SAFE_PNPM_SUBCOMMANDS = {"test", "run", "list", "ls", "--version", "-v"}
_SAFE_YARN_SUBCOMMANDS = {"test", "run", "list", "--version", "-v"}

_SHELL_META = re.compile(r"[;&|`$<>]")
_OUTSIDE_HINT = re.compile(r"(^|\s)(/|~|\.\./|\.\.\s|\.\.$)")


def classify_command(command: str) -> tuple[RiskLevel, str]:
    """Return (risk, reason). Forbidden commands can never run, even with approval."""
    cmd = (command or "").strip()
    if not cmd:
        return RiskLevel.FORBIDDEN, "空命令"
    for pat in _FORBIDDEN_PATTERNS:
        if pat.search(cmd):
            return RiskLevel.FORBIDDEN, "命令命中永久禁止规则（系统级/破坏性操作）"

    if _SHELL_META.search(cmd):
        return RiskLevel.CONFIRM, "命令包含 shell 重定向/串联/管道等复杂写法，需确认"

    if _OUTSIDE_HINT.search(cmd):
        return RiskLevel.CONFIRM, "命令包含绝对路径、上级目录或 home 路径，可能访问工作区之外，需确认"

    try:
        parts = shlex.split(cmd)
    except ValueError:
        return RiskLevel.CONFIRM, "命令无法安全解析，需确认"
    if not parts:
        return RiskLevel.FORBIDDEN, "空命令"

    head = parts[0]
    if head not in _SAFE_COMMANDS:
        return RiskLevel.CONFIRM, f"命令 `{head}` 不在安全白名单内，需确认"

    if head == "git":
        sub = parts[1] if len(parts) > 1 else ""
        if sub not in _SAFE_GIT_SUBCOMMANDS:
            return RiskLevel.CONFIRM, f"git 子命令 `{sub or '(空)'}` 可能改写历史或远端，需确认"
        return RiskLevel.SAFE, "只读 git 命令"

    if head in {"npm", "pnpm", "yarn"}:
        sub = parts[1] if len(parts) > 1 else ""
        allowed = {"npm": _SAFE_NPM_SUBCOMMANDS, "pnpm": _SAFE_PNPM_SUBCOMMANDS, "yarn": _SAFE_YARN_SUBCOMMANDS}[head]
        if sub not in allowed:
            return RiskLevel.CONFIRM, f"`{head} {sub or ''}` 可能安装依赖或修改环境，需确认"
        return RiskLevel.SAFE, "项目测试/运行脚本"

    if head in {"python", "python3"}:
        if len(parts) >= 3 and parts[1] == "-m" and parts[2] in {"pytest", "unittest", "compileall", "json.tool"}:
            return RiskLevel.SAFE, "标准库模块/测试运行"
        return RiskLevel.CONFIRM, "直接运行 Python 脚本可能改动文件或访问外部，需确认"

    return RiskLevel.SAFE, "安全白名单命令"
