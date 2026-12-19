"""Unit tests for the standalone SessionEventDispatcher collaborator."""

from __future__ import annotations

import asyncio

import pytest

from tenon.core.contracts.events import AgentEvent, EventType
from tenon.core.contracts.hooks import LifecycleHookEvent
from tenon.session.eventing import SessionEventDispatcher
from tenon.session.events.bus import EventBus

pytestmark = pytest.mark.unit


def test_dispatcher_normalizes_event_metadata_and_sequence() -> None:
    bus = EventBus()
    published: list[AgentEvent] = []
    bus.subscribe(published.append)
    seq = iter([7, 8])
    dispatcher = SessionEventDispatcher(
        session_id="sess-1",
        bus=bus,
        next_sequence=lambda: next(seq),
        get_hooks=lambda: (),
    )

    dispatcher.emit(
        AgentEvent(EventType.MESSAGE_UPDATE, payload="hello", metadata={"tool_name": "read"}),
        run_id="run-1",
    )
    dispatcher.on_run_event(
        AgentEvent(EventType.MESSAGE_UPDATE, payload="world", metadata={"sequence": 99}),
        "run-2",
    )

    assert len(published) == 2
    first, second = published
    assert first.session_id == "sess-1"
    assert first.run_id == "run-1"
    assert first.tool_name == "read"
    assert first.metadata["sequence"] == 7
    assert second.run_id == "run-2"
    assert second.metadata["sequence"] == 99


def test_dispatcher_isolates_subagent_observer_and_hook_failures() -> None:
    bus = EventBus()
    published: list[AgentEvent] = []
    diagnostics: list[str] = []
    hook_calls: list[LifecycleHookEvent] = []
    bus.subscribe(published.append)

    def broken_observer(_event: AgentEvent, _run_id: str | None) -> None:
        raise RuntimeError("observer boom")

    def broken_hook(_event: LifecycleHookEvent) -> None:
        raise ValueError("hook boom")

    hooks = (broken_hook, hook_calls.append)
    dispatcher = SessionEventDispatcher(
        session_id="sess-2",
        bus=bus,
        next_sequence=lambda: 1,
        get_hooks=lambda: hooks,
        observe_subagent_event=broken_observer,
        record_subagent_diagnostic=diagnostics.append,
    )

    dispatcher.emit(AgentEvent(EventType.MESSAGE_UPDATE, payload="ok"), run_id="run-1")

    assert len(published) == 1
    assert diagnostics == ["事件观察失败: observer boom"]
    assert len(hook_calls) == 1
    assert len(dispatcher.hook_diagnostics) == 1
    assert dispatcher.hook_diagnostics[0].stage == "invoke"


async def test_dispatcher_drains_and_cancels_pending_async_hooks() -> None:
    started = asyncio.Event()
    cancelled = asyncio.Event()
    bus = EventBus()

    async def slow_hook(_event: LifecycleHookEvent) -> None:
        started.set()
        try:
            await asyncio.Future()
        finally:
            cancelled.set()

    dispatcher = SessionEventDispatcher(
        session_id="sess-3",
        bus=bus,
        next_sequence=lambda: 1,
        get_hooks=lambda: (slow_hook,),
    )
    dispatcher.emit(AgentEvent(EventType.MESSAGE_UPDATE, payload="wait"), run_id=None)
    await started.wait()
    assert dispatcher.has_pending_hook_tasks

    async def cancel_while_draining() -> None:
        current = asyncio.current_task()
        assert current is not None
        current.cancel()
        await dispatcher.drain_lifecycle_hooks()

    with pytest.raises(asyncio.CancelledError):
        await asyncio.create_task(cancel_while_draining())
    await asyncio.sleep(0)
    assert cancelled.is_set()
    assert not dispatcher.has_pending_hook_tasks
