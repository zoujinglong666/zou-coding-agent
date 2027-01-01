from __future__ import annotations

import json
from typing import Any

import httpx

from backend.domain.errors import LLMError
from backend.domain.models import LLMResponse, LLMToolCall


class OpenAICompatClient:
    """Minimal OpenAI-compatible /chat/completions client."""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str,
        timeout_seconds: float = 120.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._base_url = (base_url or "").rstrip("/")
        self._api_key = api_key or ""
        self._model = model or ""
        self._timeout = timeout_seconds
        self._transport = transport

    @property
    def model(self) -> str:
        return self._model

    async def complete(
        self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None
    ) -> LLMResponse:
        if not self._base_url:
            raise LLMError("未配置 ZOU_AGENT_LLM_BASE_URL")
        if not self._model:
            raise LLMError("未配置 ZOU_AGENT_LLM_MODEL")
        payload: dict[str, Any] = {
            "model": self._model,
            "messages": messages,
            "temperature": 0.2,
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"
        headers = {"Content-Type": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"

        try:
            async with httpx.AsyncClient(timeout=self._timeout, transport=self._transport) as client:
                resp = await client.post(f"{self._base_url}/chat/completions", json=payload, headers=headers)
        except httpx.TimeoutException as exc:
            raise LLMError(f"模型请求超时（>{self._timeout:.0f}s）") from exc
        except httpx.HTTPError as exc:
            raise LLMError(f"模型请求失败：{exc}") from exc

        if resp.status_code == 402:
            raise LLMError("模型账户余额不足（HTTP 402），请充值或更换 ZOU_AGENT_LLM_API_KEY")
        if resp.status_code == 429:
            raise LLMError("模型请求被限流（HTTP 429），请稍后重试")
        if resp.status_code >= 400:
            body = resp.text[:300]
            raise LLMError(f"模型接口返回 HTTP {resp.status_code}: {body}")

        try:
            data = resp.json()
            message = data["choices"][0]["message"]
        except Exception as exc:
            raise LLMError(f"模型响应格式异常：{resp.text[:300]}") from exc

        content = str(message.get("content") or "")
        tool_calls: list[LLMToolCall] = []
        for idx, raw in enumerate(message.get("tool_calls") or []):
            fn = raw.get("function") or {}
            raw_args = fn.get("arguments") or "{}"
            if isinstance(raw_args, str):
                try:
                    args = json.loads(raw_args)
                except Exception:
                    args = {"_raw_arguments": raw_args}
            elif isinstance(raw_args, dict):
                args = raw_args
            else:
                args = {}
            if not isinstance(args, dict):
                args = {"value": args}
            tool_calls.append(
                LLMToolCall(
                    id=str(raw.get("id") or f"call_{idx}"),
                    name=str(fn.get("name") or ""),
                    arguments=args,
                )
            )
        return LLMResponse(content=content, tool_calls=tool_calls, model=str(data.get("model") or self._model))
