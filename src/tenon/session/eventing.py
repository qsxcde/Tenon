"""Event correlation and lifecycle hook dispatch collaborator for sessions."""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import Callable
from dataclasses import is_dataclass, replace
from typing import Any

from tenon.core.contracts.events import AgentEvent
from tenon.core.contracts.hooks import (
    HookDiagnostic,
    HookFailureStage,
    HookPhase,
    HookScope,
    LifecycleHook,
    LifecycleHookEvent,
    classify_session_event,
    make_hook_diagnostic,
    session_event_phase,
)
from tenon.session.events.bus import EventBus


def bind_lifecycle_hooks(
    config: Any,
    lifecycle_hooks: tuple[LifecycleHook, ...] | None,
) -> Any:
    """Attach explicit lifecycle hooks to a materialized loop config copy."""
    if lifecycle_hooks is None:
        return config
    if not is_dataclass(config):
        # Lazy 配置代理：访问 model 触发惰性物化后再取真实配置。
        _ = config.model
        config = getattr(config, "_real", None)
    if config is None:  # pragma: no cover - defensive lazy-config guard
        raise TypeError("lifecycle hooks require a materialized AgentLoopConfig")
    return replace(config, lifecycle_hooks=lifecycle_hooks)


def resolve_lifecycle_hooks(
    explicit: tuple[LifecycleHook, ...] | None,
    config: Any,
) -> tuple[LifecycleHook, ...]:
    """Return explicit session hooks when set, otherwise those configured on the loop."""
    if explicit is not None:
        return explicit
    return tuple(getattr(config, "lifecycle_hooks", ()))


class SessionEventDispatcher:
    """Normalize session events, notify observers/hooks, and publish to the bus."""

    def __init__(
        self,
        *,
        session_id: str,
        bus: EventBus,
        next_sequence: Callable[[], int],
        get_hooks: Callable[[], tuple[LifecycleHook, ...]],
        observe_subagent_event: Callable[[AgentEvent, str | None], None] | None = None,
        record_subagent_diagnostic: Callable[[str], None] | None = None,
    ) -> None:
        self._session_id = session_id
        self._bus = bus
        self._next_sequence = next_sequence
        self._get_hooks = get_hooks
        self._observe_subagent_event = observe_subagent_event
        self._record_subagent_diagnostic = record_subagent_diagnostic
        self._lifecycle_hook_tasks: set[asyncio.Task[Any]] = set()
        self._lifecycle_hook_diagnostics: list[HookDiagnostic] = []

    @property
    def hook_diagnostics(self) -> list[HookDiagnostic]:
        """Return a snapshot of lifecycle hook failures observed by this dispatcher."""
        return list(self._lifecycle_hook_diagnostics)

    @property
    def has_pending_hook_tasks(self) -> bool:
        """Return whether any async lifecycle hook task is still active."""
        return bool(self._lifecycle_hook_tasks)

    def on_run_event(self, event: AgentEvent, run_id: str) -> None:
        self.emit(event, run_id)

    def emit(self, event: AgentEvent, run_id: str | None) -> None:
        metadata = dict(event.metadata or {})
        metadata.setdefault("session_id", self._session_id)
        if run_id is not None:
            metadata.setdefault("run_id", run_id)
            if "sequence" not in metadata:
                metadata["sequence"] = self._next_sequence()
        normalized = replace(
            event,
            metadata=metadata,
            session_id=event.session_id or self._session_id,
            run_id=event.run_id or run_id,
            tool_call_id=event.tool_call_id or metadata.get("tool_call_id"),
            operation_id=event.operation_id or metadata.get("operation_id"),
            phase=event.phase or metadata.get("phase"),
            elapsed_ms=event.elapsed_ms or metadata.get("elapsed_ms"),
            error_code=event.error_code or metadata.get("error_code"),
            retryable=(
                event.retryable if event.retryable is not None else metadata.get("retryable")
            ),
            cleanup_uncertain=(
                event.cleanup_uncertain
                if event.cleanup_uncertain is not None
                else metadata.get("cleanup_uncertain")
            ),
            cleanup_status=event.cleanup_status or metadata.get("cleanup_status"),
            side_effect_state=event.side_effect_state or metadata.get("side_effect_state"),
            status=event.status or metadata.get("status"),
            tool_name=event.tool_name or metadata.get("tool_name"),
            queue_position=(
                event.queue_position
                if event.queue_position is not None
                else metadata.get("queue_position")
            ),
        )
        if self._observe_subagent_event is not None:
            try:
                self._observe_subagent_event(normalized, run_id)
            except Exception as exc:  # noqa: BLE001 - persistence is observer-only
                if self._record_subagent_diagnostic is not None:
                    self._record_subagent_diagnostic(f"事件观察失败: {exc}")
        self._notify_lifecycle_hooks(normalized)
        self._bus.emit(normalized)

    def _notify_lifecycle_hooks(self, event: AgentEvent) -> None:
        try:
            lifecycle = classify_session_event(event)
        except Exception as exc:  # noqa: BLE001 - observer snapshot is isolated
            self._record_lifecycle_hook_failure(
                event,
                exc,
                stage="snapshot",
                scope="session",
                phase=session_event_phase(event),
            )
            return
        for hook in self._get_hooks():
            try:
                result = hook(lifecycle)
            except Exception as exc:  # noqa: BLE001 - isolated observer
                self._record_lifecycle_hook_failure(
                    event,
                    exc,
                    stage="invoke",
                    hook=hook,
                    lifecycle=lifecycle,
                )
                continue
            if inspect.isawaitable(result):
                task = asyncio.ensure_future(result)
                self._lifecycle_hook_tasks.add(task)
                task.add_done_callback(
                    lambda completed: self._finish_lifecycle_hook(completed, event, lifecycle, hook)
                )

    def _finish_lifecycle_hook(
        self,
        task: asyncio.Future[Any],
        event: AgentEvent,
        lifecycle: LifecycleHookEvent,
        hook: LifecycleHook,
    ) -> None:
        self._lifecycle_hook_tasks.discard(task)
        if task.cancelled():
            return
        exception = task.exception()
        if exception is not None:
            self._record_lifecycle_hook_failure(
                event,
                exception,
                stage="await",
                hook=hook,
                lifecycle=lifecycle,
            )

    def _record_lifecycle_hook_failure(
        self,
        event: AgentEvent,
        exception: BaseException,
        *,
        stage: HookFailureStage,
        hook: LifecycleHook | None = None,
        lifecycle: LifecycleHookEvent | None = None,
        scope: HookScope | None = None,
        phase: HookPhase | None = None,
    ) -> None:
        self._lifecycle_hook_diagnostics.append(
            make_hook_diagnostic(
                event,
                exception,
                stage=stage,
                hook=hook,
                scope=lifecycle.scope if lifecycle is not None else scope,
                phase=lifecycle.phase if lifecycle is not None else phase,
            )
        )

    async def drain_lifecycle_hooks(self) -> None:
        tasks = tuple(self._lifecycle_hook_tasks)
        current = asyncio.current_task()
        if current is not None and current.cancelling():
            for task in tasks:
                if not task.done():
                    task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)


__all__ = ["SessionEventDispatcher", "bind_lifecycle_hooks", "resolve_lifecycle_hooks"]
