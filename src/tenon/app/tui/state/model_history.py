"""TUI 模型的会话历史投影辅助函数。"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from ..presentation.blocks import AssistantBlock, ToolCallBlock, UserBlock
from ..presentation.primitives import _visible_user_content
from .model_state import ModelState


def hydrate_history(
    state: ModelState,
    history: list[Any],
    summary: str | None = None,
    *,
    subagent_records: list[Any] | None = None,
    reset_subagents: Callable[[], None],
    hydrate_subagents: Callable[[list[Any]], None],
    append_tool_block: Callable[[ToolCallBlock], None],
) -> None:
    """从会话快照重建 transcript，不写回会话，也不触发模型调用。"""
    reset_subagents()
    state.transcript.clear()
    state.running = False
    state.assistant = None
    state.pending_tools.clear()
    state.pending_tools_by_id.clear()
    state.tool_blocks_by_id.clear()
    state.result_event_ids.clear()
    state.pending_user_prompts.clear()
    state.activity_visible = False
    state.activity_frame = 0

    if summary:
        state.append_info(f"上下文摘要\n{summary}")

    for message in history:
        role = str(getattr(message, "role", ""))
        content = str(getattr(message, "content", "") or "")
        if role == "user":
            state.transcript.append(UserBlock(_visible_user_content(content)))
            state.assistant = None
        elif role == "assistant":
            _restore_assistant_message(state, message, content, append_tool_block)
        elif role == "tool":
            _restore_tool_result(state, message, content)

    hydrate_subagents(subagent_records or [])
    state.transcript.scroll_to_bottom()


def _restore_assistant_message(
    state: ModelState,
    message: Any,
    content: str,
    append_tool_block: Callable[[ToolCallBlock], None],
) -> None:
    if content:
        block = AssistantBlock(clock=state.clock)
        block.append_text(content)
        state.transcript.append(block)
    state.assistant = None
    for call in getattr(message, "tool_calls", None) or []:
        name, args, call_id = _tool_call_fields(call)
        tool_block = ToolCallBlock(name, args, call_id=call_id)
        append_tool_block(tool_block)
        state.pending_tools.append(tool_block)
        if tool_block.call_id:
            state.pending_tools_by_id[tool_block.call_id] = tool_block
            state.tool_blocks_by_id[tool_block.call_id] = tool_block


def _tool_call_fields(call: Any) -> tuple[str, dict[str, Any], str | None]:
    if isinstance(call, dict):
        name = str(call.get("name") or "?")
        args = call.get("args") or {}
        call_id = call.get("id")
    else:
        name = str(getattr(call, "name", "?") or "?")
        args = getattr(call, "args", {}) or {}
        call_id = getattr(call, "id", None)
    if not isinstance(args, dict):
        args = {}
    return name, args, str(call_id) if call_id else None


def _restore_tool_result(state: ModelState, message: Any, content: str) -> None:
    call_id = str(getattr(message, "tool_call_id", "") or "")
    block = state.pending_tools_by_id.pop(call_id, None) if call_id else None
    if block is None and state.pending_tools:
        block = state.pending_tools[0]
        if block.call_id:
            state.pending_tools_by_id.pop(block.call_id, None)
    if block is not None:
        state.pending_tools.remove(block)
        output = getattr(message, "tool_output", None)
        block.set_result(
            content,
            execution_status=("unknown" if output is None else "ok"),
            output_metadata=output.to_dict() if output is not None else None,
        )


__all__ = ["hydrate_history"]
