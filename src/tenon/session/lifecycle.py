"""Lifecycle and sync-adapter helpers for ``AgentSession``."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Awaitable, Callable, Coroutine
from dataclasses import dataclass
from typing import Any

from tenon.core.contracts.events import AgentEvent, EventType
from tenon.core.contracts.hooks import HookDiagnostic, LifecycleHook
from tenon.core.contracts.messages import Message
from tenon.session.compaction import CompactionPolicyConfig
from tenon.session.compaction.summarizer import Summarizer
from tenon.session.compaction_runtime import (
    CompactionConversation,
    SessionCompactionController,
    resolve_compaction_policy,
)
from tenon.session.compaction_runtime_budget import (
    SessionCompactionBudget,
    resolve_context_window,
)
from tenon.session.compaction_runtime_events import (
    CompactionTrigger,
    record_internal_event,
)
from tenon.session.contracts import SessionCloser
from tenon.session.eventing import SessionEventDispatcher
from tenon.session.events.bus import EventBus
from tenon.session.persistence.models import SessionStore
from tenon.session.runtime.controller import SessionRuntime
from tenon.session.runtime.error_policy import friendly_error
from tenon.session.runtime.state import CommitStatus, SessionBudgetState
from tenon.session.session_persistence import SessionPersistence


class SessionCloseController:
    """Ensure session shutdown runs once and awaits runtime cleanup."""

    def __init__(
        self,
        *,
        cancel_and_wait: Callable[[], Awaitable[bool]],
        drain_subagent_records: Callable[[], Awaitable[None]] | None,
        runtime_closer: SessionCloser | None,
    ) -> None:
        self._cancel_and_wait = cancel_and_wait
        self._drain_subagent_records = drain_subagent_records
        self._runtime_closer = runtime_closer
        self._closed = False
        self._close_task: asyncio.Task[None] | None = None

    @property
    def closed(self) -> bool:
        return self._closed

    async def close(self) -> None:
        if self._close_task is None:
            self._closed = True
            self._close_task = asyncio.create_task(self._close_resources())
        await asyncio.shield(self._close_task)

    async def _close_resources(self) -> None:
        await self._cancel_and_wait()
        if self._drain_subagent_records is not None:
            await self._drain_subagent_records()
        if self._runtime_closer is not None:
            result = self._runtime_closer()
            if isinstance(result, Awaitable):
                await result


async def retry_last_failure(
    runtime: SessionRuntime,
    emit: Callable[[AgentEvent, str | None], None],
    run: Callable[[str], Awaitable[None]],
) -> None:
    """Re-run the prompt from the last retryable failure."""
    last_failure = runtime.last_failure
    if not last_failure or not last_failure.get("retryable"):
        raise ValueError("当前失败不可安全重试,请确认副作用后使用 /continue")
    prompt = str(last_failure.get("prompt") or "")
    emit(
        AgentEvent(
            EventType.RETRY_STARTED,
            payload={"prompt": prompt},
            metadata={"operation": "retry", "previous_error": last_failure.get("error")},
        ),
        runtime.active_run_id,
    )
    await run(prompt)


def close_coro_sync(
    factory: Callable[[], Coroutine[Any, Any, None]],
) -> asyncio.Task[None] | None:
    """Schedule ``factory()`` on the active loop or run it immediately."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        asyncio.run(factory())
        return None
    return asyncio.create_task(factory())


def run_coro_sync(factory: Callable[[], Coroutine[Any, Any, None]]) -> None:
    """Run ``factory()`` synchronously, using a daemon thread inside an active loop."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        asyncio.run(factory())
        return

    result: list[BaseException | None] = [None]

    def _run() -> None:
        try:
            asyncio.run(factory())
        except BaseException as exc:  # noqa: BLE001 - synchronous adapter rethrows
            result[0] = exc

    thread = threading.Thread(target=_run, daemon=True)
    thread.start()
    thread.join()
    if result[0] is not None:
        raise result[0]


def build_compaction_controller(
    *,
    summarizer: Summarizer | None,
    compaction_policy: CompactionPolicyConfig,
    budget_state: SessionBudgetState,
    get_config: Callable[[], Any],
    get_context_window: Callable[[], int],
    emit: Callable[[AgentEvent, str | None], None],
    get_active_run_id: Callable[[], str | None],
    append_compaction: Callable[[Any], Awaitable[str]],
    get_conversation: Callable[[], CompactionConversation],
    apply_compaction: Callable[[Any], None],
) -> SessionCompactionController:
    """Assemble the compaction budget view and controller with narrow callbacks."""
    budget = SessionCompactionBudget(
        get_config=get_config,
        get_context_window=get_context_window,
        budget_state=budget_state,
        compaction_policy=compaction_policy,
    )
    return SessionCompactionController(
        budget=budget,
        compaction_policy=compaction_policy,
        summarizer=summarizer,
        budget_state=budget_state,
        emit=emit,
        get_active_run_id=get_active_run_id,
        append_compaction=append_compaction,
        get_conversation=get_conversation,
        apply_compaction=apply_compaction,
    )


@dataclass(frozen=True)
class SessionParts:
    """Collaborators assembled for one ``AgentSession`` facade."""

    persistence: SessionPersistence
    event_dispatcher: SessionEventDispatcher
    runtime: SessionRuntime
    compaction: SessionCompactionController
    close_controller: SessionCloseController


def build_session_parts(
    *,
    session_id: str,
    bus: EventBus,
    store: SessionStore | None,
    defer_persistence: bool,
    persistence_options: dict[str, Any] | None,
    confirmation_timeout: float | None,
    summarizer: Summarizer | None,
    compaction_policy: CompactionPolicyConfig,
    budget_state: SessionBudgetState,
    runtime_closer: SessionCloser | None,
    get_config: Callable[[], Any],
    get_context_window: Callable[[], int],
    get_hooks: Callable[[], tuple[LifecycleHook, ...]],
    get_conversation: Callable[[], CompactionConversation],
    apply_compaction: Callable[[Any], None],
) -> SessionParts:
    """Wire persistence, event dispatch, runtime, compaction, and close controllers."""
    persistence = SessionPersistence(
        store,
        session_id,
        defer_persistence=defer_persistence,
        persistence_options=persistence_options,
    )
    runtime_holder: list[SessionRuntime] = []
    event_dispatcher = SessionEventDispatcher(
        session_id=session_id,
        bus=bus,
        next_sequence=lambda: runtime_holder[0].state.next_sequence(),
        get_hooks=get_hooks,
        observe_subagent_event=persistence.observe_subagent_event,
        record_subagent_diagnostic=persistence.record_subagent_diagnostic,
    )
    runtime = SessionRuntime(
        event_dispatcher.emit,
        event_dispatcher.on_run_event,
        session_id=session_id,
        confirmation_timeout=confirmation_timeout,
    )
    runtime_holder.append(runtime)
    compaction = build_compaction_controller(
        summarizer=summarizer,
        compaction_policy=compaction_policy,
        budget_state=budget_state,
        get_config=get_config,
        get_context_window=get_context_window,
        emit=event_dispatcher.emit,
        get_active_run_id=lambda: runtime.active_run_id,
        append_compaction=lambda entry: persistence.append_compaction_async(entry),
        get_conversation=get_conversation,
        apply_compaction=apply_compaction,
    )
    close_controller = SessionCloseController(
        cancel_and_wait=runtime.cancel_and_wait,
        drain_subagent_records=persistence.drain_subagent_records,
        runtime_closer=runtime_closer,
    )
    return SessionParts(
        persistence=persistence,
        event_dispatcher=event_dispatcher,
        runtime=runtime,
        compaction=compaction,
        close_controller=close_controller,
    )


def model_id_of(config: Any) -> str | None:
    """Return the configured model id for diagnostic labeling."""
    model = getattr(config, "model", None)
    value = getattr(model, "model_id", None) or getattr(model, "id", None)
    return str(value) if value else None


def resolve_updated_window(config: Any, current_window: int) -> int:
    """Update the effective context window when a new config declares one."""
    model_window = getattr(getattr(config, "model", None), "context_window", None)
    if type(model_window) is int and model_window > 0:
        return model_window
    return resolve_context_window(config, current_window)


def rollback_history(history: list[Message], before_ids: set[str]) -> list[Message]:
    return [message for message in history if message.id in before_ids]


def hook_diagnostics(
    runtime: SessionRuntime,
    dispatcher: SessionEventDispatcher,
) -> list[HookDiagnostic]:
    """Combine core runtime and session dispatcher lifecycle hook diagnostics."""
    return [*getattr(runtime, "hook_diagnostics", ()), *dispatcher.hook_diagnostics]


def rollback_status(cleanup_uncertain: bool) -> CommitStatus:
    return CommitStatus.UNCERTAIN if cleanup_uncertain else CommitStatus.ROLLED_BACK


__all__ = [
    "CompactionTrigger",
    "SessionCloseController",
    "SessionParts",
    "build_compaction_controller",
    "build_session_parts",
    "close_coro_sync",
    "friendly_error",
    "hook_diagnostics",
    "model_id_of",
    "record_internal_event",
    "resolve_compaction_policy",
    "resolve_context_window",
    "resolve_updated_window",
    "retry_last_failure",
    "rollback_history",
    "rollback_status",
    "run_coro_sync",
]
