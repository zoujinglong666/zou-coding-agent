from __future__ import annotations

import json

import httpx
import pytest

from backend.domain.errors import LLMError
from backend.infrastructure.llm_openai import OpenAICompatClient


def _client(handler, *, base_url="https://api.deepseek.com", model="deepseek-chat"):
    return OpenAICompatClient(
        base_url=base_url,
        api_key="test-key",
        model=model,
        timeout_seconds=5,
        transport=httpx.MockTransport(handler),
    )


@pytest.mark.asyncio
async def test_text_completion_and_request_shape():
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["auth"] = request.headers.get("authorization")
        captured["payload"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "model": "deepseek-chat",
                "choices": [{"message": {"role": "assistant", "content": "你好"}}],
            },
        )

    client = _client(handler)
    resp = await client.complete([{"role": "user", "content": "hi"}])
    assert resp.content == "你好"
    assert resp.tool_calls == []
    assert captured["url"] == "https://api.deepseek.com/chat/completions"
    assert captured["auth"] == "Bearer test-key"
    assert captured["payload"]["model"] == "deepseek-chat"
    assert "tools" not in captured["payload"]


@pytest.mark.asyncio
async def test_tool_call_parsing():
    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        assert payload["tools"][0]["function"]["name"] == "read_file"
        assert "tool_choice" not in payload
        return httpx.Response(
            200,
            json={
                "model": "deepseek-chat",
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": "",
                            "tool_calls": [
                                {
                                    "id": "call_1",
                                    "type": "function",
                                    "function": {
                                        "name": "read_file",
                                        "arguments": json.dumps({"path": "calculator.py"}),
                                    },
                                }
                            ],
                        }
                    }
                ],
            },
        )

    client = _client(handler)
    tools = [
        {
            "type": "function",
            "function": {"name": "read_file", "parameters": {"type": "object", "properties": {}}},
        }
    ]
    resp = await client.complete([{"role": "user", "content": "read"}], tools=tools)
    assert len(resp.tool_calls) == 1
    call = resp.tool_calls[0]
    assert call.id == "call_1"
    assert call.name == "read_file"
    assert call.arguments == {"path": "calculator.py"}


@pytest.mark.asyncio
async def test_bad_tool_arguments_do_not_crash():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": "",
                            "tool_calls": [
                                {"id": "c", "function": {"name": "x", "arguments": "{not json"}}
                            ],
                        }
                    }
                ]
            },
        )

    resp = await _client(handler).complete([{"role": "user", "content": "x"}], tools=[{"type": "function"}])
    assert resp.tool_calls[0].arguments == {"_raw_arguments": "{not json"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status,keyword",
    [(402, "余额不足"), (429, "限流"), (401, "HTTP 401"), (500, "HTTP 500")],
)
async def test_http_error_statuses_are_classified(status, keyword):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, text="err")

    with pytest.raises(LLMError) as exc:
        await _client(handler).complete([{"role": "user", "content": "hi"}])
    assert keyword in str(exc.value)


@pytest.mark.asyncio
async def test_timeout_becomes_llm_error():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timeout", request=request)

    with pytest.raises(LLMError) as exc:
        await _client(handler).complete([{"role": "user", "content": "hi"}])
    assert "超时" in str(exc.value)


@pytest.mark.asyncio
async def test_missing_config_raises_llm_error():
    client = OpenAICompatClient(base_url="", api_key="", model="deepseek-chat")
    with pytest.raises(LLMError) as exc:
        await client.complete([{"role": "user", "content": "hi"}])
    assert "ZOU_AGENT_LLM_BASE_URL" in str(exc.value)

    client2 = OpenAICompatClient(base_url="https://api.deepseek.com", api_key="", model="")
    with pytest.raises(LLMError) as exc2:
        await client2.complete([{"role": "user", "content": "hi"}])
    assert "ZOU_AGENT_LLM_MODEL" in str(exc2.value)
