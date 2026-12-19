"""会话快照恢复、过期保护和状态同步。"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from tenon.app.errors.reporting import report_unexpected_error
from tenon.app.session_recovery import format_recovery_report
from tenon.core.context.diagnostics import ContextDiagnostics
from tenon.core.contracts.events import AgentEvent, EventType

from ..app_state import TuiAppState
from ..state.model import TuiModel


@dataclass(frozen=True)
class RestoreCost:
    message_count: int
    text_chars: int
    tool_output_bytes: int

    @property
    def requires_background(self) -> bool:
        return (
            self.message_count > 1000
            or self.text_chars > 100_000
            or self.tool_output_bytes > 1_000_000
        )


def compute_restore_cost(history: list[Any]) -> RestoreCost:
    """估算会话历史恢复开销，以决定是否切到后台线程物化。"""
    text_chars = 0
    tool_output_bytes = 0
    for message in history:
        content = str(getattr(message, "content", "") or "")
        text_chars += len(content)
        if str(getattr(message, "role", "")) == "tool":
            tool_output_bytes += len(content.encode("utf-8"))
    return RestoreCost(len(history), text_chars, tool_output_bytes)


class SessionRestorer:
    """负责当前会话快照恢复、技能刷新与上下文状态同步。"""

    def __init__(
        self,
        state: TuiAppState,
        *,
        track_task: Callable[[asyncio.Task[Any]], asyncio.Task[Any]],
        schedule_render: Callable[[], None],
    ) -> None:
        self._state = state
        self._track_task = track_task
        self._schedule_render = schedule_render

    @staticmethod
    def restore_cost(history: list[Any]) -> RestoreCost:
        return compute_restore_cost(history)

    def hydrate_current_session(self) -> None:
        state = self._state
        self.refresh_skills()
        session = state.manager.current
        if session is None:
            state.model.hydrate_history([])
            self.sync_context_status()
            return
        session_id = getattr(session, "session_id", None)
        state.model.apply(
            AgentEvent(EventType.RESTORE_STARTED, metadata={"session_id": session_id})
        )
        history = list(getattr(session, "history", []) or [])
        summary = getattr(session, "summary", None)
        subagent_records = list(getattr(session, "subagent_records", []) or [])
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            state.model.hydrate_history(
                history,
                summary=summary,
                subagent_records=subagent_records,
            )
        else:
            if compute_restore_cost(history).requires_background:
                if state.restore_task is not None and not state.restore_task.done():
                    state.restore_task.cancel()
                state.restore_task = self._track_task(
                    loop.create_task(self.restore_large_session(session))
                )
                self.sync_context_status()
                return
            state.model.hydrate_history(
                history,
                summary=summary,
                subagent_records=subagent_records,
            )
        self.sync_context_status()
        self.show_recovery_report(session, include_healthy=False)
        state.model.apply(
            AgentEvent(EventType.RESTORE_FINISHED, metadata={"session_id": session_id})
        )

    async def restore_large_session(self, session: Any) -> None:
        state = self._state
        target_id = getattr(session, "session_id", None)

        def load_snapshot() -> tuple[list[Any], str | None, list[Any]]:
            return (
                list(getattr(session, "history", []) or []),
                getattr(session, "summary", None),
                list(getattr(session, "subagent_records", []) or []),
            )

        def build_model(snapshot: tuple[list[Any], str | None, list[Any]]) -> TuiModel:
            history, summary, subagent_records = snapshot
            restored = TuiModel()
            restored.hydrate_history(history, summary, subagent_records=subagent_records)
            return restored

        try:
            snapshot = await asyncio.to_thread(load_snapshot)
            restored = await asyncio.to_thread(build_model, snapshot)
        except asyncio.CancelledError:
            return
        except Exception as exc:
            if (
                state.manager.current is session
                and getattr(session, "session_id", None) == target_id
            ):
                message = report_unexpected_error("恢复会话", exc)
                state.model.apply(
                    AgentEvent(
                        EventType.RESTORE_FINISHED,
                        metadata={
                            "session_id": target_id,
                            "success": False,
                            "error_code": "restore_failed",
                            "error_message": message,
                        },
                    )
                )
                state.model.append_info(message)
                self._schedule_render()
            return
        if (
            state.manager.current is not session
            or getattr(session, "session_id", None) != target_id
        ):
            return
        state.model.adopt_restored_projection(restored)
        state.model.status.subagent_counts = dict(restored.status.subagent_counts)
        state.model.running = restored.running
        state.model.activity_visible = restored.activity_visible
        state.model.activity_frame = restored.activity_frame
        self.sync_context_status()
        self.show_recovery_report(session, include_healthy=False)
        state.model.apply(
            AgentEvent(
                EventType.RESTORE_FINISHED,
                metadata={"session_id": target_id, "message_count": len(snapshot[0])},
            )
        )
        self._schedule_render()

    def show_recovery_report(self, session: Any, *, include_healthy: bool) -> None:
        report = getattr(session, "recovery_report", None)
        if report is None:
            return
        message = format_recovery_report(report, include_healthy=include_healthy)
        if message:
            self._state.model.append_info(message)

    def refresh_skills(self) -> None:
        state = self._state
        if state.refresh_skills_callback is None:
            return
        try:
            skills, diagnostics = state.refresh_skills_callback()
        except OSError as exc:
            state.skill_diagnostics = [f"skill_reload_failed: {exc}"]
            return
        state.skills = list(skills)
        state.skill_diagnostics = list(diagnostics)
        state.skills_by_name = {skill.name: skill for skill in state.skills}

    def sync_context_status(self) -> None:
        state = self._state
        session = state.manager.current
        if session is None:
            state.model.status.context_tokens = None
            state.model.status.context_window = None
            state.model.set_context_status(None, None)
            state.model.set_context_diagnostics(ContextDiagnostics.empty())
            return
        tokens = getattr(session, "context_tokens", None)
        window = getattr(session, "context_window", None)
        state.model.status.context_tokens = tokens
        state.model.status.context_window = window
        state.model.set_context_status(tokens, window)
        diagnostics = getattr(session, "context_diagnostics", None)
        if isinstance(diagnostics, ContextDiagnostics):
            state.model.set_context_diagnostics(diagnostics)
