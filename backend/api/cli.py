"""Interactive / one-shot terminal interface for zou-coding-agent.

Lives in the API (interface) layer: depends only on the application layer and
domain models. The composition root is backend/cli.py.
"""

from __future__ import annotations

import argparse
import asyncio
import io
import json
import sys
import time
from dataclasses import dataclass
from typing import Any, TextIO

from backend.application.orchestrator import Orchestrator
from backend.domain.errors import DomainError

VERSION = "0.1.0"


@dataclass
class _TurnState:
    runner: asyncio.Task | None = None
    cancelled: bool = False


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="zou-agent",
        description="多智能体自主编码 CLI：在任意仓库目录里让 Planner / Coder / Reviewer 协同完成任务。",
    )
    parser.add_argument("goal", nargs="*", help="任务目标；省略则进入交互式模式")
    parser.add_argument("-C", "--workspace", default="", help="工程目录（默认当前目录）")
    parser.add_argument(
        "-y",
        "--yes",
        action="store_true",
        help="自动批准需要确认的命令（谨慎使用）",
    )
    parser.add_argument("--version", action="version", version=f"zou-coding-agent {VERSION}")
    return parser


def run_cli(
    orchestrator: Orchestrator,
    argv: list[str] | None = None,
    *,
    cwd: str | None = None,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    workspace = args.workspace or cwd or ""
    out = stdout or sys.stdout
    inp = stdin or sys.stdin
    goal_text = " ".join(args.goal).strip()

    async def amain() -> int:
        try:
            session = orchestrator.create_session(workspace, title="CLI")
        except DomainError as exc:
            _print(out, f"[error] {exc}")
            return 1
        _print(out, f"zou-coding-agent · {session.workspace_path}")
        if goal_text:
            return await _run_turn(orchestrator, session, goal_text, out, inp, auto_approve=args.yes)
        _print(out, "交互模式：输入任务目标回车执行；输入 /exit 或 /quit 退出。")
        history: list[tuple[str, str]] = []
        while True:
            try:
                line = await asyncio.to_thread(inp.readline)
            except (KeyboardInterrupt, EOFError):
                return 0
            if line == "":
                return 0
            text = line.strip()
            if not text:
                continue
            if text in {"/exit", "/quit", "exit", "quit"}:
                return 0
            if text == "/help":
                _print(out, "命令：/exit 退出；直接输入目标开始任务。")
                continue
            goal = _with_history(history, text)
            code, answer = await _run_turn(
                orchestrator, session, goal, out, inp, auto_approve=args.yes, return_answer=True
            )
            if code == 0 and answer:
                history.append((text, answer))
            if code != 0:
                _print(out, "[hint] 本轮失败，可修正后重新输入目标。")

    return asyncio.run(amain())


def _with_history(history: list[tuple[str, str]], text: str) -> str:
    if not history:
        return text
    lines = ["之前对话摘要（仅作上下文参考）："]
    for prev_goal, prev_answer in history[-2:]:
        lines.append(f"用户：{prev_goal[:300]}")
        lines.append(f"助手：{prev_answer[:500]}")
    lines.append("")
    lines.append(f"当前请求：{text}")
    return "\n".join(lines)


async def _run_turn(
    orchestrator: Orchestrator,
    session,
    goal: str,
    out: TextIO,
    inp: TextIO,
    *,
    auto_approve: bool,
    return_answer: bool = False,
):
    task = orchestrator.create_task(session.id, goal)
    turn = _TurnState()
    turn.runner = asyncio.create_task(orchestrator.run_task(task.id))
    last_event_id = 0
    final_answer = ""
    exit_code = 1
    stop_reason: str | None = None
    try:
        while True:
            events = orchestrator.list_events(session.id, after_id=last_event_id, limit=200)
            for ev in events:
                last_event_id = ev.id
                if ev.task_id != task.id:
                    continue
                etype = ev.type
                payload = ev.payload or {}
                if etype == "plan.created":
                    plan = payload.get("plan") or []
                    if plan:
                        _print(out, "[plan]")
                        for idx, item in enumerate(plan, 1):
                            _print(out, f"  {idx}. {item.get('title', '')}：{item.get('instruction', '')}")
                elif etype == "tool.called":
                    tool = payload.get("tool", "tool")
                    _print(out, f"[tool] {tool} {_short_args(payload.get('arguments'))}")
                elif etype == "tool.result":
                    tool = payload.get("tool", "tool")
                    ok = payload.get("ok")
                    text = str(payload.get("output") or payload.get("error") or "")
                    status = "OK" if ok else "ERR"
                    _print(out, f"[{status}] {tool}: {_one_line(text, 240)}")
                elif etype == "approval.requested":
                    approved = await _ask_permission(out, inp, payload, auto_approve=auto_approve)
                    if turn.cancelled:
                        approved = False
                    turn.runner = asyncio.create_task(
                        orchestrator.resolve_approval(str(payload.get("id")), approved)
                    )
                elif etype == "agent.message":
                    role = str(payload.get("role") or "agent")
                    content = str(payload.get("content") or "")
                    if content:
                        prefix = "review" if role == "reviewer" else role
                        _print(out, f"[{prefix}] {content}")
                elif etype == "task.completed":
                    final_answer = str(payload.get("answer") or "")
                    stop_reason = "done"
                    exit_code = 0
                elif etype == "task.failed":
                    _print(out, f"[failed] {payload.get('error')}")
                    stop_reason = "failed"
                    exit_code = 1
            if stop_reason is not None:
                break
            if turn.runner is not None and turn.runner.done():
                current = orchestrator.get_task(task.id)
                if current.status in {"waiting_approval", "pending", "running"}:
                    await asyncio.sleep(0.05)
                    continue
                if current.status == "waiting_approval":
                    await asyncio.sleep(0.05)
                    continue
                if current.status == "done":
                    final_answer = current.final_answer
                    stop_reason = "done"
                    exit_code = 0
                elif current.status == "failed":
                    _print(out, f"[failed] {current.error}")
                    stop_reason = "failed"
                    exit_code = 1
                else:
                    stop_reason = "failed"
                    exit_code = 1
                break
            await asyncio.sleep(0.05)
    except KeyboardInterrupt:
        turn.cancelled = True
        if turn.runner is not None and not turn.runner.done():
            turn.runner.cancel()
        orchestrator.mark_cancelled(task.id)
        _print(out, "\n[cancelled] 任务已取消")
        stop_reason = "cancelled"
        exit_code = 130
    finally:
        if turn.runner is not None and not turn.runner.done():
            if stop_reason == "cancelled":
                turn.runner.cancel()
    if exit_code == 0:
        _print(out, "[done] " + (final_answer or orchestrator.get_task(task.id).final_answer))
    if return_answer:
        return exit_code, final_answer
    return exit_code


async def _ask_permission(out: TextIO, inp: TextIO, approval: dict[str, Any], *, auto_approve: bool) -> bool:
    tool = approval.get("tool_name", "")
    args = approval.get("arguments") or {}
    reason = str(approval.get("reason") or "")
    if auto_approve:
        _print(out, f"[confirm] {tool} {_short_args(args)} -> 已按 -y 自动批准（{reason}）")
        return True
    if not getattr(inp, "isatty", lambda: False)():
        # Non-interactive stdin: refuse rather than silently executing risky commands.
        _print(out, f"[confirm] {tool} {_short_args(args)} -> 非交互环境，默认拒绝（{reason}）")
        return False
    _print(out, f"[confirm] 需要确认：{reason}")
    _print(out, f"  {tool} {_short_args(args, 300)}")
    out.write("允许执行? [y/N] ")
    out.flush()
    try:
        answer = await asyncio.to_thread(inp.readline)
    except (KeyboardInterrupt, EOFError):
        answer = ""
    approved = answer.strip().lower() in {"y", "yes"}
    _print(out, "已批准" if approved else "已拒绝")
    return approved


def _short_args(arguments: Any, limit: int = 160) -> str:
    if not isinstance(arguments, dict):
        return ""
    if "command" in arguments:
        return str(arguments["command"])[:limit]
    if "path" in arguments:
        return str(arguments["path"])[:limit]
    return json.dumps(arguments, ensure_ascii=False)[:limit]


def _one_line(text: str, limit: int) -> str:
    compact = " ".join(text.split())
    if len(compact) > limit:
        return compact[:limit] + " ..."
    return compact


def _print(out: TextIO, text: str) -> None:
    out.write(text + "\n")
    out.flush()
