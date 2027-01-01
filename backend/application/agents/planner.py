from __future__ import annotations

import json
import re

from backend.application import prompts
from backend.application.ports import LLMClient
from backend.domain.models import SubTask


_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL)


def _extract_json(text: str) -> dict:
    text = (text or "").strip()
    m = _FENCE_RE.search(text)
    if m:
        text = m.group(1).strip()
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end == -1 or end <= start:
        raise ValueError("no json object")
    return json.loads(text[start : end + 1])


class Planner:
    def __init__(self, llm: LLMClient) -> None:
        self._llm = llm

    async def plan(self, goal: str, workspace: str) -> list[SubTask]:
        messages = [
            {"role": "system", "content": prompts.PLANNER_SYSTEM},
            {"role": "user", "content": prompts.PLANNER_USER.format(workspace=workspace, goal=goal)},
        ]
        resp = await self._llm.complete(messages, tools=None)
        try:
            data = _extract_json(resp.content)
            raw = data.get("subtasks") or []
            subtasks: list[SubTask] = []
            for item in raw:
                if not isinstance(item, dict):
                    continue
                title = str(item.get("title") or "").strip()
                instruction = str(item.get("instruction") or "").strip()
                if title or instruction:
                    subtasks.append(SubTask(title=title or "子任务", instruction=instruction or title))
            if subtasks:
                return subtasks[:6]
        except Exception:
            pass
        return [SubTask(title="完成用户目标", instruction=goal)]
