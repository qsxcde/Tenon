"""TUI 退出生命周期：任务跟踪、延迟关闭与资源收尾。"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

from ..app_state import TuiAppState


class TuiShutdownController:
    """在 backend 回调与事件循环之间安全地收尾 TUI 资源。"""

    def __init__(
        self,
        state: TuiAppState,
        *,
        stop_runtime_activity: Callable[[], None],
        transcript_width: Callable[[], int],
    ) -> None:
        self._state = state
        self._stop_runtime_activity = stop_runtime_activity
        self._transcript_width = transcript_width

    def exit(self) -> None:
        """Schedule async shutdown from the synchronous backend callback."""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            asyncio.run(self.shutdown())
            return
        if not self._state.shutdown_complete and self._state.shutdown_task is None:
            self._state.shutdown_task = self.track_task(loop.create_task(self.shutdown()))

    def track_task(self, task: asyncio.Task[Any]) -> asyncio.Task[Any]:
        """Register a TUI-owned task so shutdown can await or cancel it."""
        self._state.background_tasks.add(task)

        def consume_done(done: asyncio.Task[Any]) -> None:
            self._state.background_tasks.discard(done)
            if done.cancelled():
                return
            try:
                done.exception()
            except BaseException:
                # Retrieving the exception prevents asyncio's orphan-task
                # warning; task bodies render their own operational errors.
                pass

        task.add_done_callback(consume_done)
        return task

    async def shutdown(self) -> None:
        """Stop TUI work, release runtime ownership, then leave the backend."""
        if self._state.shutdown_complete or self._state.shutdown_started:
            return
        self._state.shutdown_started = True
        self._state.accepting_input = False
        self._stop_runtime_activity()

        tasks = self._collect_shutdown_tasks()
        await self._cancel_tasks(tasks)
        self._release_subscription()
        await self._close_owned_runtime()
        self._finish_shutdown()

    def _collect_shutdown_tasks(self) -> list[asyncio.Task[Any]]:
        tasks = self._pending_tasks()
        current = asyncio.current_task()
        for task in tuple(self._state.background_tasks):
            if task is not current and not task.done() and task not in tasks:
                tasks.append(task)
        return tasks

    def _pending_tasks(self) -> list[asyncio.Task[Any]]:
        """返回需在关闭时等待退出的前台任务。"""
        return [
            task
            for task in (
                self._state.restore_task,
                self._state.conversation_task,
                self._state.session_action_task,
                self._state.package_task,
            )
            if task is not None and not task.done()
        ]

    async def _cancel_tasks(self, tasks: list[asyncio.Task[Any]]) -> None:
        if self._state.task_supervisor is not None:
            self._state.task_supervisor.cancel()
        for task in tasks:
            task.cancel()
        if tasks:
            try:
                await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), timeout=1.0)
            except TimeoutError:
                # 忽略拒绝退出的任务；资源收尾由后面的 close 边界兜底。
                pass

    def _release_subscription(self) -> None:
        if self._state.unsubscribe is None:
            return
        unsubscribe, self._state.unsubscribe = self._state.unsubscribe, None
        try:
            unsubscribe()
        except (ValueError, KeyError):
            pass

    async def _close_owned_runtime(self) -> None:
        manager_close = getattr(self._state.manager, "close", None)
        if callable(manager_close):
            result = manager_close()
            if hasattr(result, "__await__"):
                # The manager owns model/MCP/tool resources. Its async close
                # is the authoritative wait boundary; proceeding after a
                # timeout would allow the TUI to exit while work still holds
                # those resources.
                await result
        elif self._state.close_runtime is not None:
            result = self._state.close_runtime()
            if hasattr(result, "__await__"):
                await result

    def _finish_shutdown(self) -> None:
        self._state.event_buffer.flush()
        width = self._transcript_width()
        self._state.backend.exit_document(self._state.model.transcript.iter_lines(width))
        self._state.shutdown_complete = True


__all__ = ["TuiShutdownController"]
