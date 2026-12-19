"""会话管理器异步生命周期调用。"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

from tenon.app.errors.reporting import report_unexpected_error
from tenon.app.session_recovery import format_recovery_report
from tenon.session.persistence.errors import SessionRecoveryError

from ..app_state import TuiAppState


class SessionActionRunner:
    """在 TUI 事件循环中串行调度管理器的异步生命周期操作。"""

    def __init__(
        self,
        state: TuiAppState,
        *,
        track_task: Callable[[asyncio.Task[Any]], asyncio.Task[Any]],
        schedule_render: Callable[[], None],
        hydrate_current_session: Callable[[], None],
    ) -> None:
        self._state = state
        self._track_task = track_task
        self._schedule_render = schedule_render
        self._hydrate_current_session = hydrate_current_session

    def schedule(
        self,
        method_name: str,
        message: Any,
        *args: Any,
    ) -> bool:
        """在 TUI 事件循环中优先使用管理器的异步生命周期 API。"""
        state = self._state
        method = getattr(state.manager, method_name, None)
        if not callable(method):
            return False
        task = state.session_action_task
        if task is not None and not task.done():
            state.model.append_info("正在等待上一个会话操作完成")
            self._schedule_render()
            return True
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return False

        async def run_action() -> None:
            try:
                session = await method(*args)
            except SessionRecoveryError as exc:
                state.model.append_info(format_recovery_report(exc.report))
            except ValueError as exc:
                state.model.append_info(str(exc))
            except Exception as exc:
                state.model.append_info(report_unexpected_error("会话操作", exc))
            else:
                self._hydrate_current_session()
                state.model.append_info(message(session))
            finally:
                state.session_action_task = None
                self._schedule_render()

        state.model.append_info("正在等待当前运行收尾并切换会话...")
        state.session_action_task = self._track_task(loop.create_task(run_action()))
        self._schedule_render()
        return True
