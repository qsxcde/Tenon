"""Shared mutable projection state for ``TuiModel`` collaborators."""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field

from tenon.core.context.diagnostics import ContextDiagnostics

from ..presentation.blocks import AssistantBlock, SubagentBlock, ToolCallBlock
from ..presentation.status import StatusBar
from .runtime import RuntimeReducer, RuntimeSnapshot
from .transcript import Transcript


@dataclass
class ModelState:
    """Explicit state shared across history, tool, subagent, and event projectors."""

    transcript: Transcript
    status: StatusBar
    clock: Callable[[], float]
    runtime_reducer: RuntimeReducer
    assistant: AssistantBlock | None = None
    pending_tools: list[ToolCallBlock] = field(default_factory=list)
    pending_tools_by_id: dict[str, ToolCallBlock] = field(default_factory=dict)
    tool_blocks_by_id: dict[str, ToolCallBlock] = field(default_factory=dict)
    result_event_ids: set[str] = field(default_factory=set)
    subagent_blocks_by_id: OrderedDict[str, SubagentBlock] = field(default_factory=OrderedDict)
    subagent_evicted_ids: set[str] = field(default_factory=set)
    pending_user_prompts: list[str] = field(default_factory=list)
    running: bool = False
    activity_visible: bool = False
    activity_frame: int = 0
    runtime: RuntimeSnapshot = field(default_factory=RuntimeSnapshot)
    context_diagnostics: ContextDiagnostics = field(default_factory=ContextDiagnostics.empty)
    render_stats: dict[str, int | float] = field(
        default_factory=lambda: {
            "frames": 0,
            "cache_hits": 0,
            "cache_misses": 0,
            "last_render_ms": 0.0,
        }
    )
    output_stats: dict[str, int] = field(
        default_factory=lambda: {"results": 0, "truncated": 0, "bytes": 0, "lines": 0}
    )
    event_count: int = 0

    def ensure_assistant(self) -> AssistantBlock:
        if self.assistant is None:
            self.assistant = AssistantBlock(clock=self.clock)
            self.transcript.append(self.assistant)
        return self.assistant

    def append_info(self, text: str) -> None:
        block = AssistantBlock(clock=self.clock)
        block.append_text(text)
        self.transcript.append(block)


__all__ = ["ModelState"]
