"""TUI 模型的事件到显示块路由协作者。"""

from __future__ import annotations

from typing import Any

from tenon.core.contracts.events import SUBAGENT_EVENT_TYPES, AgentEvent, EventType

from ..presentation.blocks import ErrorBlock, UserBlock
from ..presentation.primitives import _visible_user_content
from .model_state import ModelState
from .model_subagents import SubagentProjector
from .model_tools import ToolProjector
from .runtime import RuntimePhase


def _token_label(value: Any) -> str:
    """Format optional token metadata for compact TUI diagnostics."""
    if value is None:
        return "—"
    try:
        return f"{int(value):,}"
    except (TypeError, ValueError):
        return "—"


class ModelEventRouter:
    """维护运行态、活动提示、工具块和助手块的事件投影。"""

    def __init__(
        self,
        state: ModelState,
        subagents: SubagentProjector,
        tools: ToolProjector,
    ) -> None:
        self._state = state
        self._subagents = subagents
        self._tools = tools

    def apply(self, event: AgentEvent) -> None:
        state = self._state
        state.event_count += 1
        if event.type in SUBAGENT_EVENT_TYPES:
            self._subagents.apply_event(event)
            return
        state.runtime = state.runtime_reducer.apply(state.runtime, event)
        state.status.apply_snapshot(state.runtime, now=state.clock())
        self._subagents.sync_counts()
        state.running = state.runtime.phase in {
            RuntimePhase.WAITING_MODEL,
            RuntimePhase.STREAMING,
            RuntimePhase.TOOL_RUNNING,
            RuntimePhase.AWAITING_CONFIRMATION,
            RuntimePhase.COMPACTING,
            RuntimePhase.CANCELLING,
            RuntimePhase.RESTORING,
        }
        handler = {
            EventType.SESSION_STARTED: self._apply_session_started,
            EventType.THINKING_DELTA: self._apply_thinking,
            EventType.TEXT_DELTA: self._apply_text,
            EventType.AGENT_MESSAGE: self._apply_agent_message,
            EventType.TOOL_CALL: self._tools.apply_tool_call,
            EventType.TOOL_QUEUED: self._tools.apply_tool_lifecycle,
            EventType.TOOL_STARTED: self._tools.apply_tool_lifecycle,
            EventType.TOOL_PROGRESS: self._tools.apply_tool_lifecycle,
            EventType.TOOL_FINISHED: self._tools.apply_tool_lifecycle,
            EventType.TOOL_RESULT: self._tools.apply_tool_result,
            EventType.CONFIRMATION_REQUESTED: self._tools.apply_confirmation,
            EventType.COMPACTION_FINISHED: self._apply_compaction_finished,
            EventType.TURN_END: self._apply_turn_end,
            EventType.ERROR: self._apply_error,
            EventType.RUN_CANCELLED: self._tools.apply_cancelled,
        }.get(event.type)
        if handler is not None:
            handler(event)

    def _apply_session_started(self, event: AgentEvent) -> None:
        state = self._state
        content = _visible_user_content(str(event.payload))
        if content in state.pending_user_prompts:
            state.pending_user_prompts.remove(content)
        else:
            state.transcript.append(UserBlock(content))
        state.assistant = None
        state.pending_tools.clear()
        state.pending_tools_by_id.clear()
        state.tool_blocks_by_id.clear()
        state.result_event_ids.clear()
        state.running = True
        state.activity_visible = True
        state.activity_frame = 0

    def _apply_thinking(self, event: AgentEvent) -> None:
        self._state.ensure_assistant().append_thinking(str(event.payload or ""))
        self._state.activity_visible = True

    def _apply_text(self, event: AgentEvent) -> None:
        self._state.ensure_assistant().append_text(str(event.payload or ""))
        self._state.activity_visible = False

    def _apply_agent_message(self, event: AgentEvent) -> None:
        assistant = self._state.ensure_assistant()
        if not assistant.body:
            assistant.append_text(str(event.payload or ""))
        self._state.activity_visible = False

    def _apply_compaction_finished(self, event: AgentEvent) -> None:
        metadata = event.metadata or {}
        if metadata.get("trigger") != "auto":
            return
        status = str(metadata.get("status") or "failed")
        reason = str(metadata.get("reason_code") or metadata.get("error_code") or "")
        if status == "compacted":
            self._state.append_info(
                "自动压缩完成:"
                f"{_token_label(metadata.get('before_input_tokens'))} → "
                f"{_token_label(metadata.get('after_input_tokens'))} token,"
                f"目标 {_token_label(metadata.get('target_budget'))};"
                f"摘要 {metadata.get('summarized_turns', 0)} 轮,"
                f"保留 {metadata.get('kept_turns', 0)} 轮"
            )
        elif status == "skipped":
            self._state.append_info(f"自动压缩跳过:{reason or '无需压缩'}")
        elif status == "cancelled":
            self._state.append_info("自动压缩已取消")
        elif status == "persistence_uncertain":
            self._state.append_info("自动压缩持久化结果不确定")
        else:
            self._state.append_info(f"自动压缩失败:{reason or '未知原因'}")

    def _apply_turn_end(self, event: AgentEvent) -> None:
        if self._state.assistant is not None:
            self._state.assistant.finalize()
        self._state.running = False
        self._state.assistant = None
        self._state.activity_visible = False

    def _apply_error(self, event: AgentEvent) -> None:
        self._state.transcript.append(ErrorBlock(str(event.payload or "发生错误")))
        self._state.running = False
        self._state.activity_visible = False


__all__ = ["ModelEventRouter"]
