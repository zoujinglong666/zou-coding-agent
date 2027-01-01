"""Agent Client Protocol (ACP v2 / agent-harness) adapter over stdio.

Allows CodeBuddy IDE (or any ACP v2 client) to use zou-coding-agent as its
underlying coding agent. Depends on the application layer only.
"""

from __future__ import annotations

import asyncio
import json
import sys
import time
from dataclasses import dataclass, field
from typing import Any
from uuid import uuid4

from backend.application.orchestrator import Orchestrator
from backend.domain.errors import DomainError

PROTOCOL_VERSION = 1

_TOOL_KIND = {
    "read_file": "read",
    "list_dir": "read",
    "search_files": "read",
    "write_file": "edit",
    "edit_file": "edit",
    "run_command": "execute",
    "git_diff": "execute",
}


@dataclass
class _Turn:
    task_id: str
    acp_session_id: str
    request_id: str
    runner: asyncio.Task | None = None
    watcher: asyncio.Task | None = None
    cancelled: bool = False


@dataclass
class _AcpSession:
    acp_id: str
    backend_session_id: str
    cwd: str
    history: list[tuple[str, str]] = field(default_factory=list)
    active_turn: _Turn | None = None
    closed: bool = False


class AcpHarnessServer:
    def __init__(self, orchestrator: Orchestrator, *, log_path: str | None = None) -> None:
        self._orchestrator = orchestrator
        self._sessions: dict[str, _AcpSession] = {}
        self._pending_client: dict[Any, asyncio.Future] = {}
        self._next_client_id = 1000
        self._write_lock = asyncio.Lock()
        self._log_lock = asyncio.Lock()
        self._log_path = log_path
        self._tasks: set[asyncio.Task] = set()

    # ---------------- transport ----------------

    async def _log(self, text: str) -> None:
        if not self._log_path:
            return
        try:
            async with self._log_lock:
                with open(self._log_path, "a", encoding="utf-8") as fh:
                    fh.write(f"{time.strftime('%H:%M:%S')} {text}\n")
        except OSError:
            pass

    async def _send(self, payload: dict[str, Any]) -> None:
        line = json.dumps(payload, ensure_ascii=False, default=str)
        async with self._write_lock:
            sys.stdout.write(line + "\n")
            sys.stdout.flush()

    async def _respond(self, req_id: Any, result: Any) -> None:
        await self._send({"jsonrpc": "2.0", "id": req_id, "result": result})

    async def _respond_error(self, req_id: Any, code: int, message: str, data: Any = None) -> None:
        error: dict[str, Any] = {"code": code, "message": message}
        if data is not None:
            error["data"] = data
        await self._send({"jsonrpc": "2.0", "id": req_id, "error": error})

    async def _notify(self, method: str, params: dict[str, Any]) -> None:
        await self._send({"jsonrpc": "2.0", "method": method, "params": params})

    async def _update(self, acp_session_id: str, update: dict[str, Any]) -> None:
        await self._notify("session/update", {"sessionId": acp_session_id, "update": update})

    async def _request_client(self, method: str, params: dict[str, Any], timeout: float | None = None) -> Any:
        request_id = self._next_client_id
        self._next_client_id += 1
        loop = asyncio.get_running_loop()
        fut: asyncio.Future = loop.create_future()
        self._pending_client[request_id] = fut
        await self._send({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params})
        try:
            if timeout is None:
                return await fut
            return await asyncio.wait_for(fut, timeout=timeout)
        finally:
            self._pending_client.pop(request_id, None)

    async def _spawn(self, coro) -> asyncio.Task:
        task = asyncio.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    async def run(self) -> None:
        loop = asyncio.get_running_loop()
        while True:
            raw = await loop.run_in_executor(None, sys.stdin.readline)
            if raw == "":
                break
            raw = raw.strip()
            if not raw:
                continue
            try:
                msg = json.loads(raw)
            except Exception:
                await self._respond_error(None, -32700, "Parse error")
                continue
            if not isinstance(msg, dict):
                continue
            await self._log("IN " + json.dumps(msg, ensure_ascii=False)[:2000])
            if "method" not in msg and "id" in msg:
                fut = self._pending_client.pop(msg["id"], None)
                if fut is not None and not fut.done():
                    if "error" in msg:
                        fut.set_result({"outcome": {"outcome": "cancelled"}})
                    else:
                        fut.set_result(msg.get("result"))
                continue
            if "id" not in msg:
                await self._handle_notification(msg)
            else:
                await self._spawn(self._handle_request(msg))
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)

    # ---------------- dispatch ----------------

    async def _handle_notification(self, msg: dict[str, Any]) -> None:
        method = msg.get("method")
        params = msg.get("params") or {}
        if method == "initialized":
            return
        if method == "session/cancel":
            session = self._sessions.get(str(params.get("sessionId") or ""))
            if session and session.active_turn:
                session.active_turn.cancelled = True
                runner = session.active_turn.runner
                if runner and not runner.done():
                    runner.cancel()
            return
        if method == "$/cancel_request":
            target = params.get("requestId")
            fut = self._pending_client.pop(target, None)
            if fut and not fut.done():
                fut.set_result({"outcome": {"outcome": "cancelled"}})

    async def _handle_request(self, msg: dict[str, Any]) -> None:
        req_id = msg.get("id")
        method = msg.get("method")
        params = msg.get("params") or {}
        try:
            if method == "initialize":
                await self._respond(req_id, self._initialize_result())
            elif method == "session/new":
                await self._respond(req_id, self._new_session(params))
            elif method == "session/resume":
                await self._respond(req_id, self._resume_session(params))
            elif method == "session/close":
                await self._respond(req_id, self._close_session(params))
            elif method == "session/list":
                await self._respond(req_id, {"sessions": []})
            elif method == "session/set_config_option":
                await self._respond(req_id, {"configOptions": []})
            elif method == "session/prompt":
                await self._respond(req_id, await self._prompt(params))
            else:
                # Harness extension methods used during IDE bootstrap.
                if method in {"account/provision", "account/refresh", "account/status", "product/provision", "product/read", "auth/status"}:
                    await self._respond(req_id, {})
                else:
                    await self._respond_error(req_id, -32601, f"Method not found: {method}")
        except Exception as exc:  # noqa: BLE001
            await self._log(f"ERROR method={method} err={exc!r}")
            await self._respond_error(req_id, -32603, str(exc))

    def _initialize_result(self) -> dict[str, Any]:
        return {
            "protocolVersion": PROTOCOL_VERSION,
            "serverInfo": {"name": "zou-coding-agent", "version": "0.1.0"},
            "capabilities": {"agent": {"session": {"prompt": {}}}},
            "authMethods": [],
        }

    # ---------------- session methods ----------------

    def _new_session(self, params: dict[str, Any]) -> dict[str, Any]:
        cwd = str(params.get("cwd") or "").strip()
        if not cwd:
            raise DomainError("session/new 缺少 cwd")
        backend = self._orchestrator.create_session(cwd, title="CodeBuddy")
        acp_id = f"acp-{uuid4().hex[:12]}"
        self._sessions[acp_id] = _AcpSession(acp_id=acp_id, backend_session_id=backend.id, cwd=backend.workspace_path)
        return {"sessionId": acp_id, "configOptions": []}

    def _resume_session(self, params: dict[str, Any]) -> dict[str, Any]:
        acp_id = str(params.get("sessionId") or "")
        existing = self._sessions.get(acp_id)
        if existing is None:
            return self._new_session(params)
        existing.closed = False
        return {"sessionId": existing.acp_id, "configOptions": []}

    def _close_session(self, params: dict[str, Any]) -> dict[str, Any]:
        acp_id = str(params.get("sessionId") or "")
        session = self._sessions.get(acp_id)
        if session is not None:
            session.closed = True
            if session.active_turn and session.active_turn.runner and not session.active_turn.runner.done():
                session.active_turn.runner.cancel()
        return {}

    async def _prompt(self, params: dict[str, Any]) -> dict[str, Any]:
        acp_id = str(params.get("sessionId") or "")
        session = self._sessions.get(acp_id)
        if session is None:
            raise DomainError(f"session 不存在: {acp_id}")
        if session.active_turn is not None:
            raise DomainError("session busy: 当前轮次还在执行")
        text = _extract_prompt_text(params.get("prompt") or [])
        if not text:
            raise DomainError("prompt 为空")
        goal = self._with_history(session, text)
        task = self._orchestrator.create_task(session.backend_session_id, goal)
        request_id = f"req-{uuid4().hex[:10]}"
        turn = _Turn(task_id=task.id, acp_session_id=acp_id, request_id=request_id)
        session.active_turn = turn
        await self._spawn(self._run_turn(session, turn, text))
        return {
            "messageId": f"user-{uuid4().hex[:10]}",
            "_meta": {"codebuddy.ai/requestId": request_id, "codebuddy.ai/rootRequestId": request_id},
        }

    def _with_history(self, session: _AcpSession, text: str) -> str:
        if not session.history:
            return text
        lines = ["之前对话摘要（仅作上下文参考）："]
        for prev_goal, prev_answer in session.history[-2:]:
            lines.append(f"用户：{prev_goal[:300]}")
            lines.append(f"助手：{prev_answer[:500]}")
        lines.append("")
        lines.append(f"当前请求：{text}")
        return "\n".join(lines)

    # ---------------- turn runner ----------------

    async def _run_turn(self, session: _AcpSession, turn: _Turn, user_text: str) -> None:
        acp_id = session.acp_id
        await self._update(acp_id, {"sessionUpdate": "state_update", "state": "running"})
        runner = asyncio.create_task(self._orchestrator.run_task(turn.task_id))
        turn.runner = runner
        last_event_id = 0
        open_tool_calls: list[tuple[str, str, str]] = []
        stop_reason: str | None = None
        final_text = ""
        try:
            while True:
                if turn.cancelled:
                    if turn.runner is not None and not turn.runner.done():
                        turn.runner.cancel()
                    stop_reason = "cancelled"
                    break
                events = self._orchestrator.list_events(session.backend_session_id, after_id=last_event_id, limit=200)
                for ev in events:
                    last_event_id = ev.id
                    if ev.task_id != turn.task_id:
                        continue
                    etype = ev.type
                    payload = ev.payload or {}
                    if etype == "plan.created":
                        plan = payload.get("plan") or []
                        if plan:
                            lines = [f"{i + 1}. {item.get('title', '')}：{item.get('instruction', '')}" for i, item in enumerate(plan)]
                            await self._agent_message(acp_id, "已生成计划：\n" + "\n".join(lines))
                    elif etype == "tool.called":
                        tool = str(payload.get("tool") or "tool")
                        call_id = f"tool-{ev.id}"
                        open_tool_calls.append((tool, call_id, str(payload.get("arguments") or {})))
                        await self._update(
                            acp_id,
                            {
                                "sessionUpdate": "tool_call_update",
                                "toolCallId": call_id,
                                "name": tool,
                                "title": f"{tool} {_short_args(payload.get('arguments'))}",
                                "kind": _TOOL_KIND.get(tool, "other"),
                                "status": "in_progress",
                                "rawInput": payload.get("arguments") or {},
                            },
                        )
                    elif etype == "tool.result":
                        tool = str(payload.get("tool") or "tool")
                        call_id = _pop_open_call(open_tool_calls, tool) or f"tool-{ev.id}"
                        status = "completed" if payload.get("ok") else "failed"
                        text = str(payload.get("output") or payload.get("error") or "")
                        await self._update(
                            acp_id,
                            {
                                "sessionUpdate": "tool_call_update",
                                "toolCallId": call_id,
                                "status": status,
                                "content": [{"type": "content", "content": {"type": "text", "text": text[:4000]}}],
                            },
                        )
                    elif etype == "approval.requested":
                        await self._update(acp_id, {"sessionUpdate": "state_update", "state": "requires_action"})
                        approved = await self._ask_permission(acp_id, payload)
                        await self._update(acp_id, {"sessionUpdate": "state_update", "state": "running"})
                        if turn.cancelled:
                            await self._spawn(self._orchestrator.resolve_approval(str(payload.get("id")), False))
                        else:
                            turn.runner = await self._spawn(
                                self._orchestrator.resolve_approval(str(payload.get("id")), approved)
                            )
                    elif etype == "agent.message":
                        role = str(payload.get("role") or "")
                        content = str(payload.get("content") or "")
                        if content and role in {"coder", "reviewer"}:
                            prefix = "审查意见：" if role == "reviewer" else ""
                            await self._agent_message(acp_id, prefix + content)
                    elif etype == "task.completed":
                        final_text = str(payload.get("answer") or "")
                        await self._agent_message(acp_id, final_text)
                        stop_reason = "end_turn"
                        break
                    elif etype == "task.failed":
                        final_text = str(payload.get("error") or "任务失败")
                        await self._agent_message(acp_id, "任务失败：" + final_text)
                        stop_reason = "error"
                        break
                if stop_reason is not None:
                    break
                if turn.runner is not None and turn.runner.done():
                    runner = turn.runner
                    task = self._orchestrator.get_task(turn.task_id)
                    if task.status in {"waiting_approval", "pending", "running"}:
                        # Parked waiting for the reverse permission response / resolution task.
                        await asyncio.sleep(0.1)
                        continue
                    if task.status == "cancelled":
                        stop_reason = "cancelled"
                    elif task.status == "failed":
                        await self._agent_message(acp_id, "任务失败：" + (task.error or "未知错误"))
                        stop_reason = "error"
                    elif task.status == "done":
                        await self._agent_message(acp_id, task.final_answer)
                        stop_reason = "end_turn"
                    else:
                        stop_reason = "error"
                    break
                await asyncio.sleep(0.1)
        finally:
            current_runner = turn.runner or runner
            if not current_runner.done():
                current_runner.cancel()
            task = self._orchestrator.get_task(turn.task_id)
            if task.status == "cancelled" or stop_reason == "cancelled":
                if task.status != "cancelled":
                    self._orchestrator.mark_cancelled(turn.task_id)
                stop_reason = "cancelled"
            if stop_reason is None:
                stop_reason = "error"
            if stop_reason == "end_turn":
                session.history.append((user_text, final_text or task.final_answer))
            session.active_turn = None
            await self._update(acp_id, {"sessionUpdate": "state_update", "state": "idle", "stopReason": stop_reason})

    async def _agent_message(self, acp_id: str, text: str) -> None:
        await self._update(
            acp_id,
            {
                "sessionUpdate": "agent_message_chunk",
                "messageId": f"msg-{uuid4().hex[:10]}",
                "content": {"type": "text", "text": text},
            },
        )

    async def _ask_permission(self, acp_id: str, approval: dict[str, Any]) -> bool:
        if not self._pending_client and not self._could_ask_client():
            # Client never registered a permission handler; default client returns cancelled.
            pass
        params = {
            "sessionId": acp_id,
            "title": f"需要确认：{approval.get('tool_name', '')}",
            "description": str(approval.get("reason") or ""),
            "options": [
                {"optionId": "allow_once", "name": "允许本次执行", "kind": "allow_once"},
                {"optionId": "reject_once", "name": "拒绝", "kind": "reject_once"},
            ],
        }
        try:
            result = await self._request_client("session/request_permission", params)
        except Exception:
            return False
        outcome = result.get("outcome") if isinstance(result, dict) else None
        if isinstance(outcome, dict) and outcome.get("outcome") == "selected":
            option_id = str(outcome.get("optionId") or "")
            return option_id.startswith("allow")
        return False

    def _could_ask_client(self) -> bool:
        # We cannot know the client's handlers; always attempt the reverse request and
        # let the client answer "cancelled" when it has no handler.
        return True


def _extract_prompt_text(blocks: Any) -> str:
    if isinstance(blocks, str):
        return blocks.strip()
    if not isinstance(blocks, list):
        return ""
    parts: list[str] = []
    for block in blocks:
        if isinstance(block, dict):
            if block.get("type") == "text" and block.get("text"):
                parts.append(str(block["text"]))
            elif block.get("type") == "resource" and isinstance(block.get("resource"), dict):
                resource = block["resource"]
                if resource.get("text"):
                    parts.append(str(resource["text"]))
    return "\n".join(parts).strip()


def _pop_open_call(open_calls: list[tuple[str, str, str]], tool: str) -> str | None:
    for idx, (name, call_id, _args) in enumerate(open_calls):
        if name == tool:
            open_calls.pop(idx)
            return call_id
    if open_calls:
        return open_calls.pop(0)[1]
    return None


def _short_args(arguments: Any) -> str:
    if not isinstance(arguments, dict):
        return ""
    if "command" in arguments:
        return str(arguments["command"])[:120]
    if "path" in arguments:
        return str(arguments["path"])[:120]
    return json.dumps(arguments, ensure_ascii=False)[:120]


async def run_acp_stdio(orchestrator: Orchestrator, *, log_path: str | None = None) -> None:
    await AcpHarnessServer(orchestrator, log_path=log_path).run()
