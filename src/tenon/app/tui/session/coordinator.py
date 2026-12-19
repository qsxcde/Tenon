"""TUI 会话协调器。

通过显式组合聚合快照恢复、异步动作调度、会话命令与会话操作。
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

from ..app_state import TuiAppState
from ..commands.parser import Command
from .action_runner import SessionActionRunner
from .actions import SessionActionsController
from .commands import SessionCommandsController
from .restore import RestoreCost, SessionRestorer, compute_restore_cost

__all__ = ["RestoreCost", "TuiSessionCoordinator"]


class TuiSessionCoordinator:
    """组合各类会话协调协作者。"""

    def __init__(
        self,
        state: TuiAppState,
        *,
        track_task: Callable[[asyncio.Task[Any]], asyncio.Task[Any]],
        schedule_render: Callable[[], None],
        run_conversation: Callable[..., None],
        open_inline_picker: Callable[[str], None],
    ) -> None:
        self.restorer = SessionRestorer(
            state,
            track_task=track_task,
            schedule_render=schedule_render,
        )
        self.action_runner = SessionActionRunner(
            state,
            track_task=track_task,
            schedule_render=schedule_render,
            hydrate_current_session=self.restorer.hydrate_current_session,
        )
        self.actions = SessionActionsController(
            state,
            track_task=track_task,
            schedule_render=schedule_render,
            schedule_session_action=self.action_runner.schedule,
            hydrate_current_session=self.restorer.hydrate_current_session,
            run_conversation=run_conversation,
        )
        self.commands = SessionCommandsController(
            state,
            schedule_session_action=self.action_runner.schedule,
            hydrate_current_session=self.restorer.hydrate_current_session,
            open_inline_picker=open_inline_picker,
        )

    @staticmethod
    def _restore_cost(history: list[Any]) -> RestoreCost:
        return compute_restore_cost(history)

    def hydrate_current_session(self) -> None:
        self.restorer.hydrate_current_session()

    async def restore_large_session(self, session: Any) -> None:
        await self.restorer.restore_large_session(session)

    def refresh_skills(self) -> None:
        self.restorer.refresh_skills()

    def sync_context_status(self) -> None:
        self.restorer.sync_context_status()

    def schedule_session_action(self, method_name: str, message: Any, *args: Any) -> bool:
        return self.action_runner.schedule(method_name, message, *args)

    def cmd_name(self, cmd: Command) -> None:
        self.commands.cmd_name(cmd)

    def cmd_sessions(self, cmd: Command) -> None:
        self.commands.cmd_sessions(cmd)

    def cmd_tree(self, cmd: Command) -> None:
        self.commands.cmd_tree(cmd)

    def cmd_compact(self, cmd: Command) -> None:
        self.actions.cmd_compact(cmd)

    def cmd_output(self, cmd: Command) -> None:
        self.actions.cmd_output(cmd)

    def cmd_retry(self, cmd: Command) -> None:
        self.actions.cmd_retry(cmd)

    def cmd_continue(self, cmd: Command) -> None:
        self.actions.cmd_continue(cmd)

    def cmd_fork(self, cmd: Command) -> None:
        self.actions.cmd_fork(cmd)

    async def run_compact(self, session: Any) -> None:
        await self.actions.run_compact(session)

    async def run_retry(self, session: Any) -> None:
        await self.actions.run_retry(session)
