"""流式 SSE 处理与 OpenAI-compatible 响应组装。"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncIterator, Callable
from typing import Any

import httpx

from tenon.ai.errors import classify_provider_error
from tenon.ai.model.types import (
    ChatMessage,
    ChatResponse,
    StreamEvent,
    ToolCall,
    ToolDefinition,
)
from tenon.ai.transport.retry import retry_delay
from tenon.ai.transport.sse import SSEParser


async def generate_streaming(
    stream_fn: Callable[
        [list[ChatMessage], list[ToolDefinition] | None], AsyncIterator[StreamEvent]
    ],
    messages: list[ChatMessage],
    tools: list[ToolDefinition] | None,
    *,
    model: str,
) -> ChatResponse:
    """将流式事件聚合为单次 ``ChatResponse``。"""
    parser = SSEParser()
    content_parts: list[str] = []
    usage: dict[str, Any] | None = None
    finish_reason: str | None = None
    async for event in stream_fn(messages, tools):
        if event.type == "content":
            content_parts.append(event.text)
        elif event.type == "tool_call_arg":
            parser.feed(
                json.dumps(
                    {
                        "choices": [
                            {
                                "delta": {
                                    "tool_calls": [
                                        {
                                            "index": event.tool_index or 0,
                                            "function": {
                                                "name": event.tool_name,
                                                "arguments": event.arg_delta,
                                            },
                                            "id": event.tool_id,
                                        }
                                    ]
                                }
                            }
                        ]
                    }
                )
            )
        elif event.type == "usage":
            usage = event.usage
        elif event.type == "finish":
            finish_reason = event.finish_reason
    tool_calls = [
        ToolCall(
            id=tc.get("id") or uuid.uuid4().hex,
            name=tc["name"],
            arguments=tc["arguments"],
        )
        for tc in parser.assembled_tool_calls()
    ]
    return ChatResponse(
        content="".join(content_parts),
        tool_calls=tool_calls,
        usage=usage,
        finish_reason=finish_reason,
        model=model,
    )


async def stream_sse(
    *,
    attempt_fn: Callable[[dict[str, Any], SSEParser], AsyncIterator[StreamEvent]],
    body: dict[str, Any],
    max_retries: int,
    provider: str | None,
    model: str,
) -> AsyncIterator[StreamEvent]:
    """流式读取 SSE 帧，首帧前失败时按策略重试。"""
    parser = SSEParser()
    yielded = False
    for attempt in range(max_retries + 1):
        try:
            async for event in attempt_fn(body, parser):
                yielded = True
                yield event
            return
        except Exception as exc:  # noqa: BLE001 - retry then re-raise original
            classified = classify_provider_error(exc, provider=provider, model=model)
            if yielded or not classified.retryable or attempt == max_retries:
                raise classified from exc
            await asyncio.sleep(retry_delay(attempt, retry_after=classified.retry_after))


async def stream_attempt(
    *,
    get_client: Callable[[], httpx.AsyncClient],
    endpoint: str,
    headers: dict[str, str],
    body: dict[str, Any],
    timeout: httpx.Timeout,
    parser: SSEParser,
) -> AsyncIterator[StreamEvent]:
    buffer: list[str] = []
    async with get_client().stream(
        "POST",
        endpoint,
        headers=headers,
        json=body,
        timeout=timeout,
    ) as resp:
        if not resp.is_success:
            await resp.aread()
        resp.raise_for_status()
        async for line in resp.aiter_lines():
            if not line.startswith("data:"):
                if line == "" and buffer:
                    for event in from_frame("\n".join(buffer), parser):
                        yield event
                    buffer = []
                continue
            payload = line[len("data:") :].lstrip(" ")
            if payload == "[DONE]":
                if buffer:
                    for event in from_frame("\n".join(buffer), parser):
                        yield event
                return
            if buffer:
                try:
                    json.loads("\n".join(buffer))
                except json.JSONDecodeError:
                    pass
                else:
                    for event in from_frame("\n".join(buffer), parser):
                        yield event
                    buffer = []
            buffer.append(payload)
        if buffer:
            for event in from_frame("\n".join(buffer), parser):
                yield event


def from_frame(data: str, parser: SSEParser) -> list[StreamEvent]:
    """将一个已拼接的 SSE data 帧交给通用解析器。"""
    data = data.strip()
    return [] if not data or data == "[DONE]" else parser.feed(data)


__all__ = ["from_frame", "generate_streaming", "stream_attempt", "stream_sse"]
