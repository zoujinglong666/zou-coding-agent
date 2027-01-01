from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Callable

from backend.application import prompts
from backend.application.ports import LLMClient, ToolExecutor
from backend.domain.errors import ApprovalRequired, DomainError
from backend.domain.models import EventType, LLMToolCall, ToolResult


@dataclass(slots=True)
class CoderResult:
    content: str


@dataclass(slots=True)
class CoderEvent:
    type: EventType
    payload: dict[str, Any]


EventSink = Callable[[CoderEvent], None]


class CoderPaused(Exception):
    """Raised when a tool call requires user approval; carries state to resume."""

    def __init__(
        self,
        *,
        tool_call: LLMToolCall,
        reason: str,
        messages: list[dict[str, Any]],
    ) -> None:
        super().__init__(reason)
        self.tool_call = tool_call
        self.reason = reason
        self.messages = messages


class Coder:
    def __init__(self, llm: LLMClient, executor: ToolExecutor, max_steps: int = 12) -> None:
        self._llm = llm
        self._executor = executor
        self._max_steps = max_steps

    def initial_messages(self, goal: str, subtask_index: int, total: int, title: str, instruction: str) -> list[dict[str, Any]]:
        return [
            {"role": "system", "content": prompts.CODER_SYSTEM},
            {
                "role": "user",
                "content": prompts.CODER_SUBTASK.format(
                    goal=goal, index=subtask_index, total=total, title=title, instruction=instruction
                ),
            },
        ]

    async def run(
        self,
        messages: list[dict[str, Any]],
        workspace: str,
        emit: EventSink | None = None,
    ) -> CoderResult:
        tools = self._executor.tool_schemas("coder")
        for _ in range(self._max_steps):
            resp = await self._llm.complete(messages, tools=tools)
            if not resp.tool_calls:
                content = (resp.content or "").strip()
                return CoderResult(content=content or "（模型未返回内容）")

            messages.append(resp.to_assistant_message())
            for call in resp.tool_calls:
                if emit:
                    emit(CoderEvent(EventType.TOOL_CALLED, {"tool": call.name, "arguments": call.arguments}))
                try:
                    result = await self._executor.execute(call.name, call.arguments, workspace)
                except ApprovalRequired as exc:
                    raise CoderPaused(tool_call=call, reason=exc.reason, messages=messages) from exc
                except DomainError as exc:
                    result = ToolResult(ok=False, error=str(exc))
                if emit:
                    emit(
                        CoderEvent(
                            EventType.TOOL_RESULT,
                            {
                                "tool": call.name,
                                "ok": result.ok,
                                "output": _truncate(result.output),
                                "error": result.error,
                            },
                        )
                    )
                messages.append(_tool_message(call, result))
        return CoderResult(content="已达到最大工具调用步数，当前子任务未能完成。")

    async def run_after_approval(
        self,
        messages: list[dict[str, Any]],
        workspace: str,
        emit: EventSink | None = None,
    ) -> CoderResult:
        return await self.run(messages, workspace, emit=emit)


def _tool_message(call: LLMToolCall, result: ToolResult) -> dict[str, Any]:
    return {
        "role": "tool",
        "tool_call_id": call.id,
        "name": call.name,
        "content": result.to_text(),
    }


def _truncate(text: str, limit: int = 4000) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n...(已截断，共 {len(text)} 字符)"


def tool_call_to_pending(call: LLMToolCall) -> dict[str, Any]:
    return {"id": call.id, "name": call.name, "arguments": call.arguments}


def pending_to_tool_call(data: dict[str, Any]) -> LLMToolCall:
    return LLMToolCall(
        id=str(data.get("id") or "call_resume"),
        name=str(data.get("name") or ""),
        arguments=dict(data.get("arguments") or {}),
    )


def dumps_args(args: dict[str, Any]) -> str:
    return json.dumps(args, ensure_ascii=False)
