"""TuiShutdownController 的退出生命周期单元测试（无 Textual 依赖）。"""

from __future__ import annotations

import asyncio
from typing import Any

from tenon.app.tui.app_state import TuiAppState
from tenon.app.tui.lifecycle.shutdown import TuiShutdownController


class _Transcript:
    def __init__(self) -> None:
        self.iter_widths: list[int] = []

    def iter_lines(self, width: int) -> list[str]:
        self.iter_widths.append(width)
        return ["exit-doc"]


class _Model:
    def __init__(self) -> None:
        self.transcript = _Transcript()


class _Buffer:
    def __init__(self) -> None:
        self.flushes = 0

    def flush(self) -> None:
        self.flushes += 1


class _Backend:
    width = 90

    def __init__(self) -> None:
        self.exit_documents: list[str] | None = None

    def transcript_size(self) -> tuple[int, int]:
        return self.width, 24

    def exit_document(self, lines: list[str]) -> None:
        self.exit_documents = lines


class _Manager:
    def __init__(self, *, async_close: bool = True) -> None:
        self.closed = 0
        self.unsubscribed = 0
        self._async_close = async_close

    def subscribe(self, _fn: Any) -> Any:
        def unsubscribe() -> None:
            raise ValueError("already gone")

        return unsubscribe

    def close(self) -> Any:
        self.closed += 1
        if not self._async_close:
            return None

        async def _close() -> None:
            return None

        return _close()


class _Harness:
    def __init__(self, manager: Any, *, close_runtime: Any = None) -> None:
        self.state = TuiAppState(
            model=_Model(),  # type: ignore[arg-type]
            manager=manager,
            backend=_Backend(),  # type: ignore[arg-type]
            event_buffer=_Buffer(),  # type: ignore[arg-type]
            render_coordinator=None,  # type: ignore[arg-type]
            close_runtime=close_runtime,
        )
        self.state.unsubscribe = manager.subscribe(self)
        self.activity_stopped = 0
        self.controller = TuiShutdownController(
            self.state,
            stop_runtime_activity=self._stop_runtime_activity,
            transcript_width=self._transcript_width,
        )

    def _stop_runtime_activity(self) -> None:
        self.activity_stopped += 1

    def _transcript_width(self) -> int:
        width, _ = self.state.backend.transcript_size()
        return width


async def test_shutdown_cancels_tasks_and_writes_exit_document():
    harness = _Harness(_Manager())
    stuck = asyncio.create_task(asyncio.sleep(30))
    harness.state.conversation_task = stuck
    harness.controller.track_task(stuck)

    await harness.controller.shutdown()

    assert stuck.cancelled()
    assert harness.state.shutdown_complete is True
    assert harness.state.accepting_input is False
    assert harness.activity_stopped == 1
    assert harness.state.event_buffer.flushes == 1  # type: ignore[attr-defined]
    assert harness.state.manager.closed == 1
    assert harness.state.backend.exit_documents == ["exit-doc"]  # type: ignore[attr-defined]
    assert harness.state.model.transcript.iter_widths == [90]  # type: ignore[attr-defined]


async def test_shutdown_is_idempotent_and_tolerates_unsubscribe_errors():
    harness = _Harness(_Manager())
    await harness.controller.shutdown()
    await harness.controller.shutdown()  # 第二次为空操作
    assert harness.state.manager.closed == 1


async def test_shutdown_falls_back_to_close_runtime_when_manager_has_no_close():
    class _Bare:
        closed: bool = False

        def subscribe(self, _fn: Any) -> Any:
            return lambda: None

    runtime_closed = []
    bare = _Bare()
    harness = _Harness(bare, close_runtime=lambda: runtime_closed.append(True))
    harness.state.unsubscribe = None
    await harness.controller.shutdown()
    assert runtime_closed == [True]


async def test_shutdown_waits_for_sync_manager_close_without_await():
    manager = _Manager(async_close=False)
    harness = _Harness(manager)
    await harness.controller.shutdown()
    assert manager.closed == 1


async def test_track_task_consumes_exception_without_warning():
    harness = _Harness(_Manager())

    async def _boom() -> None:
        raise RuntimeError("boom")

    task = harness.controller.track_task(asyncio.create_task(_boom()))
    await asyncio.sleep(0)  # 让任务完成并触达 done 回调
    await asyncio.sleep(0)
    assert task not in harness.state.background_tasks  # done callback 已清理
    assert task.done()


def test_exit_without_running_loop_uses_asyncio_run(monkeypatch):
    harness = _Harness(_Manager())
    calls: list[bool] = []

    def _fake_run(coro: Any) -> None:
        calls.append(True)
        coro.close()

    monkeypatch.setattr(asyncio, "run", _fake_run)
    harness.controller.exit()
    assert calls == [True]


async def test_exit_schedules_shutdown_on_running_loop():
    harness = _Harness(_Manager())
    harness.controller.exit()
    assert harness.state.shutdown_task is not None
    await harness.state.shutdown_task
    assert harness.state.shutdown_complete is True


async def test_exit_is_noop_after_shutdown_complete():
    harness = _Harness(_Manager())
    harness.state.shutdown_complete = True
    harness.controller.exit()
    assert harness.state.shutdown_task is None


async def test_shutdown_cancels_task_supervisor():
    class _Supervisor:
        cancelled = 0

        def cancel(self) -> None:
            self.cancelled += 1

    harness = _Harness(_Manager())
    harness.state.task_supervisor = _Supervisor()  # type: ignore[assignment]
    await harness.controller.shutdown()
    assert harness.state.task_supervisor.cancelled == 1  # type: ignore[union-attr]


async def test_shutdown_awaits_async_close_runtime_without_manager_close():
    class _Bare:
        def subscribe(self, _fn: Any) -> Any:
            return lambda: None

    closed: list[bool] = []

    async def _close_runtime() -> None:
        closed.append(True)

    harness = _Harness(_Bare(), close_runtime=_close_runtime)
    harness.state.unsubscribe = None
    await harness.controller.shutdown()
    assert closed == [True]


async def test_shutdown_times_out_on_task_ignoring_cancellation():
    harness = _Harness(_Manager())

    async def _stubborn() -> None:
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            await asyncio.sleep(30)  # 拒绝退出

    harness.state.conversation_task = asyncio.create_task(_stubborn())
    await asyncio.sleep(0)
    await harness.controller.shutdown()
    harness.state.conversation_task.cancel()
