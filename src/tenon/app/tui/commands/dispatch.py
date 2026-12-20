"""TUI 斜杠命令分派及异常隔离。"""

from __future__ import annotations

from collections.abc import Callable

from tenon.app.errors.reporting import report_unexpected_error

from ..app_state import TuiAppState
from .parser import Command


class TuiCommandDispatcher:
    """按命令名查表分派斜杠命令，并将未预期异常隔离为提示信息。"""

    def __init__(
        self,
        state: TuiAppState,
        *,
        handlers: dict[str, Callable[[Command], None]],
        schedule_render: Callable[[], None],
    ) -> None:
        self._state = state
        self._handlers = handlers
        self._schedule_render = schedule_render

    def dispatch(self, cmd: Command) -> None:
        handler = self._handlers.get(cmd.name)
        if handler is None:
            self._state.model.append_info(f"未知命令: /{cmd.name}")
        else:
            try:
                handler(cmd)
            except Exception as exc:
                self._state.model.append_info(report_unexpected_error("命令执行", exc))
        self._schedule_render()
