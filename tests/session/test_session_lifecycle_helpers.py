"""Unit tests for standalone session lifecycle controllers and sync adapters."""

from __future__ import annotations

import asyncio

import pytest

from tenon.session.lifecycle import SessionCloseController, run_coro_sync

pytestmark = pytest.mark.unit


async def test_close_controller_runs_cleanup_once_across_concurrent_calls() -> None:
    calls: list[str] = []
    gate = asyncio.Event()

    async def cancel_and_wait() -> bool:
        calls.append("cancel")
        await gate.wait()
        return True

    async def drain() -> None:
        calls.append("drain")

    async def closer() -> None:
        calls.append("close")

    controller = SessionCloseController(
        cancel_and_wait=cancel_and_wait,
        drain_subagent_records=drain,
        runtime_closer=closer,
    )

    first = asyncio.create_task(controller.close())
    second = asyncio.create_task(controller.close())
    gate.set()
    await asyncio.gather(first, second)

    assert controller.closed
    assert calls == ["cancel", "drain", "close"]


def test_run_coro_sync_executes_without_running_loop() -> None:
    done: list[str] = []

    async def work() -> None:
        done.append("ok")

    run_coro_sync(work)
    assert done == ["ok"]


async def test_run_coro_sync_propagates_error_from_active_loop() -> None:
    async def boom() -> None:
        raise RuntimeError("sync boom")

    with pytest.raises(RuntimeError, match="sync boom"):
        run_coro_sync(boom)
