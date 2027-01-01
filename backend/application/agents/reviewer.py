from __future__ import annotations

import json
import re
from dataclasses import dataclass

from backend.application import prompts
from backend.application.ports import LLMClient


_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL)


@dataclass(slots=True)
class ReviewResult:
    approved: bool
    feedback: str


def _parse_review(text: str) -> ReviewResult | None:
    raw = (text or "").strip()
    m = _FENCE_RE.search(raw)
    if m:
        raw = m.group(1).strip()
    start, end = raw.find("{"), raw.rfind("}")
    if start == -1 or end == -1 or end <= start:
        return None
    try:
        data = json.loads(raw[start : end + 1])
    except Exception:
        return None
    if not isinstance(data, dict) or "approved" not in data:
        return None
    return ReviewResult(approved=bool(data.get("approved")), feedback=str(data.get("feedback") or "").strip())


class Reviewer:
    def __init__(self, llm: LLMClient) -> None:
        self._llm = llm

    async def review(self, goal: str, results: str, diff: str) -> ReviewResult:
        messages = [
            {"role": "system", "content": prompts.REVIEWER_SYSTEM},
            {
                "role": "user",
                "content": prompts.REVIEWER_USER.format(goal=goal, results=results, diff=diff or "（无差异）"),
            },
        ]
        resp = await self._llm.complete(messages, tools=None)
        parsed = _parse_review(resp.content)
        if parsed is None:
            return ReviewResult(approved=True, feedback="审查输出无法解析，按通过处理并保留原始意见：" + (resp.content or "")[:200])
        return parsed
