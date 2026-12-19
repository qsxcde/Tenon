"""Lifecycle observation collaborator for the provider-neutral core Agent."""

from __future__ import annotations

import asyncio
import inspect
from typing import Any, cast

from tenon.core.contracts.events import AgentEvent
from tenon.core.contracts.hooks import (
    HookDiagnostic,
    HookFailureStage,
    HookPhase,
    HookScope,
    LifecycleHook,
    LifecycleHookEvent,
    classify_core_event,
    core_event_scope_phase,
    make_hook_diagnostic,
)


class AgentHookObserver:
    """Dispatch core lifecycle Hooks without coupling them to Agent control."""

    def __init__(
        self,
        *,
        lifecycle_hooks: tuple[LifecycleHook, ...],
        listener_errors: list[tuple[AgentEvent, Exception]],
        listener_tasks: set[asyncio.Future[Any]],
    ) -> None:
        self._lifecycle_hooks = lifecycle_hooks
        self._listener_errors = listener_errors
        self._listener_tasks = listener_tasks
        self._hook_diagnostics: list[HookDiagnostic] = []

    @property
    def diagnostics(self) -> list[HookDiagnostic]:
        """Return structured Hook failures collected during this Agent's runs."""
        return list(self._hook_diagnostics)

    def notify(self, event: AgentEvent) -> None:
        try:
            lifecycle = classify_core_event(event)
        except Exception as exc:  # noqa: BLE001 - observer snapshot is isolated
            lifecycle_mapping = core_event_scope_phase(event.type)
            scope, phase = lifecycle_mapping or (None, None)
            self._record_hook_failure(event, exc, stage="snapshot", scope=scope, phase=phase)
            return
        if lifecycle is None:
            return
        for hook in self._lifecycle_hooks:
            try:
                result = hook(lifecycle)
            except Exception as exc:  # noqa: BLE001 - observers are isolated
                self._record_hook_failure(
                    event,
                    exc,
                    stage="invoke",
                    hook=hook,
                    lifecycle=lifecycle,
                )
                continue
            if inspect.isawaitable(result):
                task = asyncio.ensure_future(result)
                self._listener_tasks.add(task)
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
        self._listener_tasks.discard(task)
        if task.cancelled():
            return
        exception = task.exception()
        if exception is not None:
            self._record_hook_failure(
                event,
                # ``Future.exception()`` 静态上是 ``BaseException``;历史行为就按
                # ``Exception`` 记录诊断,cancelled 路径已在上面短路,此处仅对齐类型。
                cast(Exception, exception),
                stage="await",
                hook=hook,
                lifecycle=lifecycle,
            )

    def _record_hook_failure(
        self,
        event: AgentEvent,
        exception: Exception,
        *,
        stage: HookFailureStage,
        hook: LifecycleHook | None = None,
        lifecycle: LifecycleHookEvent | None = None,
        scope: HookScope | None = None,
        phase: HookPhase | None = None,
    ) -> None:
        self._hook_diagnostics.append(
            make_hook_diagnostic(
                event,
                exception,
                stage=stage,
                hook=hook,
                scope=lifecycle.scope if lifecycle is not None else scope,
                phase=lifecycle.phase if lifecycle is not None else phase,
            )
        )
        # Keep the pre-existing compatibility surface populated as well.
        self._listener_errors.append((event, exception))


__all__ = ["AgentHookObserver"]
