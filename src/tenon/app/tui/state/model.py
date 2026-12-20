"""TUI 事件投影模型：把 AgentEvent 映射为消息块、运行态与统计。"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import replace
from typing import Any

from tenon.core.context.diagnostics import ContextDiagnostics
from tenon.core.contracts.events import AgentEvent

from ..presentation.blocks import (
    ActivityBlock,
    SubagentBlock,
    ToolCallBlock,
    UserBlock,
)
from ..presentation.primitives import RichLine, _visible_user_content
from ..presentation.status import StatusBar
from .model_events import ModelEventRouter
from .model_history import hydrate_history as _hydrate_history
from .model_state import ModelState
from .model_subagents import SubagentProjector
from .model_tools import ToolProjector
from .runtime import RuntimeReducer, RuntimeSnapshot
from .transcript import Transcript

_PROGRESSIVE_BLOCK_THRESHOLD = 32
_PROGRESSIVE_BODY_THRESHOLD = 4096


class TuiModel:
    """「事件 → 组件状态」的纯映射(design D3)。"""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._state = ModelState(
            transcript=Transcript(),
            status=StatusBar(clock=clock),
            clock=clock,
            runtime_reducer=RuntimeReducer(clock=clock),
        )
        self._subagents = SubagentProjector(self._state)
        self._tools = ToolProjector(self._state, cancel_subagents=self._subagents.cancel_active)
        self._events = ModelEventRouter(self._state, self._subagents, self._tools)

    @property
    def transcript(self) -> Transcript:
        return self._state.transcript

    @property
    def status(self) -> StatusBar:
        return self._state.status

    @property
    def running(self) -> bool:
        return self._state.running

    @running.setter
    def running(self, value: bool) -> None:
        self._state.running = value

    @property
    def activity_visible(self) -> bool:
        return self._state.activity_visible

    @activity_visible.setter
    def activity_visible(self, value: bool) -> None:
        self._state.activity_visible = value

    @property
    def activity_frame(self) -> int:
        return self._state.activity_frame

    @activity_frame.setter
    def activity_frame(self, value: int) -> None:
        self._state.activity_frame = value

    @property
    def runtime(self) -> RuntimeSnapshot:
        return self._state.runtime

    @runtime.setter
    def runtime(self, value: RuntimeSnapshot) -> None:
        self._state.runtime = value

    @property
    def context_diagnostics(self) -> ContextDiagnostics:
        return self._state.context_diagnostics

    @property
    def render_stats(self) -> dict[str, int | float]:
        return self._state.render_stats

    @property
    def output_stats(self) -> dict[str, int]:
        return self._state.output_stats

    @property
    def subagent_blocks(self) -> list[SubagentBlock]:
        return self._subagents.subagent_blocks

    @property
    def _pending_tools(self) -> list[ToolCallBlock]:
        return self._state.pending_tools

    @property
    def _pending_user_prompts(self) -> list[str]:
        return self._state.pending_user_prompts

    def adopt_restored_projection(self, restored: TuiModel) -> None:
        """Atomically swap transcript and block indices from an off-thread restore."""
        src, dst = restored._state, self._state
        dst.transcript = src.transcript
        dst.assistant = src.assistant
        dst.pending_tools = src.pending_tools
        dst.pending_tools_by_id = src.pending_tools_by_id
        dst.tool_blocks_by_id = src.tool_blocks_by_id
        dst.subagent_blocks_by_id = src.subagent_blocks_by_id
        dst.subagent_evicted_ids = src.subagent_evicted_ids

    def apply(self, event: AgentEvent) -> None:
        self._events.apply(event)

    def hydrate_subagent_records(self, records: list[Any]) -> None:
        self._subagents.hydrate_subagent_records(records)

    def hydrate_history(
        self,
        history: list[Any],
        summary: str | None = None,
        *,
        subagent_records: list[Any] | None = None,
    ) -> None:
        _hydrate_history(
            self._state,
            history,
            summary,
            subagent_records=subagent_records,
            reset_subagents=self._subagents.reset,
            hydrate_subagents=self._subagents.hydrate_subagent_records,
            append_tool_block=self._tools.append_tool_block,
        )

    def render(self, width: int, height: int) -> list[RichLine]:
        started = self._state.clock()
        transient = ActivityBlock(self.activity_frame) if self.activity_visible else None
        lines = self.transcript.render(width, height, transient=transient)
        self._update_render_stats(started)
        return lines

    async def render_progressive(
        self, width: int, height: int, *, is_current: Callable[[], bool] | None = None
    ) -> list[RichLine]:
        started = self._state.clock()
        transient = ActivityBlock(self.activity_frame) if self.activity_visible else None
        lines = await self.transcript.render_progressive(
            width, height, transient=transient, is_current=is_current
        )
        self._update_render_stats(started)
        return lines

    def _update_render_stats(self, started: float) -> None:
        self.status.new_output_count = self.transcript.new_output_count
        self.render_stats["cache_hits"] = self.transcript.cache_hits
        self.render_stats["cache_misses"] = self.transcript.cache_misses
        self.render_stats["frames"] = int(self.render_stats["frames"]) + 1
        self.render_stats["last_render_ms"] = round((self._state.clock() - started) * 1000, 3)

    def render_requires_cooperation(self) -> bool:
        if self.transcript.block_count > _PROGRESSIVE_BLOCK_THRESHOLD:
            return True
        return any(
            int(getattr(block, "body_length", 0)) > _PROGRESSIVE_BODY_THRESHOLD
            for block in self.transcript.iter_blocks()
        )

    def advance_activity(self) -> None:
        if self.activity_visible:
            self.activity_frame += 1

    @property
    def status_clock_active(self) -> bool:
        return self.status.status_clock_active

    def refresh_status_clock(self, now: float | None = None) -> bool:
        return self.status.refresh_status_clock(self._state.clock() if now is None else now)

    def performance_snapshot(self) -> dict[str, int | float]:
        start, end = self.transcript.visible_range
        return {
            "event_count": self._state.event_count,
            "block_count": self.transcript.block_count,
            "visible_rows": max(0, end - start),
            "visible_start": start,
            "visible_end": end,
            "cache_entries": self.transcript.cache_entries,
            "cache_rows": self.transcript.cache_rows,
            "cache_hits": self.transcript.cache_hits,
            "cache_misses": self.transcript.cache_misses,
            "blocks_inspected": self.transcript.layout_stats["blocks_inspected"],
            "blocks_materialized": self.transcript.layout_stats["blocks_materialized"],
            "index_updates": self.transcript.layout_stats["index_updates"],
            "frames": int(self.render_stats["frames"]),
        }

    def set_context_status(
        self, tokens: int | None, window: int | None, *, stale: bool = False
    ) -> None:
        self.runtime = replace(
            self.runtime, context_tokens=tokens, context_window=window, context_stale=stale
        )
        self.status.apply_snapshot(self.runtime, now=self._state.clock())

    def set_context_diagnostics(self, diagnostics: ContextDiagnostics) -> None:
        self._state.context_diagnostics = diagnostics

    def append_info(self, text: str) -> None:
        self._state.append_info(text)

    def append_pending_user(self, text: str) -> None:
        content = _visible_user_content(text)
        self.transcript.append(UserBlock(content))
        self._state.pending_user_prompts.append(content)
        self.running = True
        self.activity_visible = True
        self.activity_frame = 0
        self.status.set_task_status("planning", message="准备任务")

    def clear_pending_user(self, text: str) -> bool:
        content = _visible_user_content(text)
        try:
            self._state.pending_user_prompts.remove(content)
        except ValueError:
            return False
        if not self._state.pending_user_prompts:
            self.running = False
            self.activity_visible = False
            if self.status.task_phase == "planning":
                self.status.set_task_status("")
        return True

    def _find_output_block(self, call_id: str | None) -> ToolCallBlock | None:
        candidates = [
            b for b in self.transcript.blocks if isinstance(b, ToolCallBlock) and b.output_buffer
        ]
        if call_id:
            candidates = [b for b in candidates if b.call_id == call_id]
        return candidates[-1] if candidates else None

    def page_output(self, delta: int, call_id: str | None = None) -> bool:
        block = self._find_output_block(call_id)
        if block is None or block.output_buffer is None:
            return False
        changed = (
            block.output_buffer.next_page() if delta > 0 else block.output_buffer.previous_page()
        )
        if changed:
            block.touch()
        return changed

    def export_output(self, path: str, call_id: str | None = None) -> str:
        block = self._find_output_block(call_id)
        if block is None or block.output_buffer is None:
            raise ValueError("没有可导出的工具输出")
        return str(block.output_buffer.export(path))
