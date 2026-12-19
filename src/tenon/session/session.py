"""Stateful session facade composed from focused session collaborators."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

from tenon.core.context import budget, diagnostics, preflight
from tenon.core.context.contracts import ContextTransformer
from tenon.core.contracts.events import AgentEvent
from tenon.core.contracts.hooks import HookDiagnostic, LifecycleHook
from tenon.core.contracts.hooks import LifecycleHookEvent as LifecycleHookEvent
from tenon.core.contracts.messages import Message
from tenon.core.contracts.ports import ApprovalPolicy
from tenon.core.orchestration.config import AgentLoopConfig
from tenon.core.orchestration.loop import DEFAULT_RECURSION_LIMIT
from tenon.session import compaction_runtime, constants, eventing, lifecycle
from tenon.session.compaction import CompactionPolicyConfig
from tenon.session.compaction.summarizer import Summarizer
from tenon.session.contracts import SessionCloser
from tenon.session.events.bus import EventBus, Subscriber
from tenon.session.persistence import models
from tenon.session.run_coordinator import SessionRunCoordinator
from tenon.session.runtime.state import CommitStatus, RunOutcome, SessionBudgetState


class AgentSession:
    """Public facade for one stateful agent conversation."""

    def __init__(
        self,
        config: AgentLoopConfig,
        bus: EventBus,
        *,
        store: models.SessionStore | None = None,
        session_id: str | None = None,
        recursion_limit: int = DEFAULT_RECURSION_LIMIT,
        tool_timeout: float | None = None,
        confirmation_timeout: float | None = None,
        previous_session_id: str | None = None,
        summarizer: Summarizer | None = None,
        context_window: int | None = None,
        compact_budget: int | None = None,
        compaction_policy: CompactionPolicyConfig | None = None,
        defer_persistence: bool = False,
        persistence_options: dict[str, Any] | None = None,
        runtime_closer: SessionCloser | None = None,
        transform_context: ContextTransformer | None = None,
        policy: ApprovalPolicy | None = None,
        lifecycle_hooks: tuple[LifecycleHook, ...] | None = None,
    ) -> None:
        self._lifecycle_hooks = tuple(lifecycle_hooks) if lifecycle_hooks is not None else None
        self._config = eventing.bind_lifecycle_hooks(config, self._lifecycle_hooks)
        self._policy, self._bus = policy, bus
        self._recursion_limit, self._tool_timeout = recursion_limit, tool_timeout
        self._session_id = session_id or str(uuid.uuid4())
        self._previous_session_id = previous_session_id
        self._context_window = lifecycle.resolve_context_window(self._config, context_window)
        self._budget_state, self._transform_context = SessionBudgetState(), transform_context
        self._compaction_policy = lifecycle.resolve_compaction_policy(
            compaction_policy, compact_budget
        )
        parts = lifecycle.build_session_parts(
            session_id=self._session_id,
            bus=bus,
            store=store,
            defer_persistence=defer_persistence,
            persistence_options=persistence_options,
            confirmation_timeout=confirmation_timeout,
            summarizer=summarizer,
            compaction_policy=self._compaction_policy,
            budget_state=self._budget_state,
            runtime_closer=runtime_closer,
            get_config=lambda: self._config,
            get_context_window=lambda: self._context_window,
            get_hooks=lambda: eventing.resolve_lifecycle_hooks(self._lifecycle_hooks, self._config),
            get_conversation=lambda: compaction_runtime.CompactionConversation(
                self._history, self._summary, self._summary_entry_id, self._prev_details
            ),
            apply_compaction=self._apply_compaction_result,
        )
        self._persistence, self._event_dispatcher = parts.persistence, parts.event_dispatcher
        self._runtime, self._compaction = parts.runtime, parts.compaction
        self._close_controller = parts.close_controller
        self._run_coordinator = SessionRunCoordinator(self)
        restored = self._persistence.load()
        self._history, self._summary = restored.history, restored.summary
        self._summary_entry_id, self._prev_details = restored.summary_entry_id, restored.details
        self._last_input_tokens: int | None = restored.context_tokens
        self._bus.subscribe(self._on_internal_event)

    def _apply_compaction_result(self, result: Any) -> None:
        self._summary, self._summary_entry_id = result.summary, result.summary_entry_id
        self._prev_details, self._history = result.details, result.kept_history

    def _on_internal_event(self, event: AgentEvent) -> None:
        self._last_input_tokens = lifecycle.record_internal_event(
            event,
            self._budget_state,
            self.model_id,
            self._last_input_tokens,
            self._runtime.record_usage,
        )

    def _emit(self, event: AgentEvent, run_id: str | None) -> None:
        self._event_dispatcher.emit(event, run_id)

    @property
    def _current_task(self) -> asyncio.Task[None] | None:
        return self._runtime.current_task

    @_current_task.setter
    def _current_task(self, task: asyncio.Task[None] | None) -> None:
        self._runtime.current_task = task

    @property
    def _closed(self) -> bool:
        return self._close_controller.closed

    @property
    def lifecycle_hook_diagnostics(self) -> list[HookDiagnostic]:
        return lifecycle.hook_diagnostics(self._runtime, self._event_dispatcher)

    @property
    def subagent_records(self) -> list[models.SubagentRunRecord]:
        return self._persistence.subagent_records

    @property
    def session_id(self) -> str:
        return self._session_id

    @property
    def history(self) -> list[Message]:
        return list(self._history)

    @property
    def usage(self) -> models.UsageStats:
        return self._persistence.usage

    @property
    def committed_usage(self) -> models.UsageStats:
        return self._persistence.usage

    @property
    def run_usage(self) -> models.UsageStats:
        return self._runtime.turn_usage

    @property
    def context_budget(self) -> budget.ContextBudgetSnapshot | None:
        return self._budget_state.latest_estimate

    @property
    def context_diagnostics(self) -> diagnostics.ContextDiagnostics:
        return self._budget_state.diagnostics

    @property
    def recovery_report(self) -> models.SessionRecoveryReport:
        return self._persistence.recovery_report

    @property
    def model_id(self) -> str | None:
        return lifecycle.model_id_of(self._config)

    @property
    def context_preflight(self) -> preflight.ContextPreflightResult | None:
        return self._budget_state.latest_preflight

    @property
    def last_actual_usage(self) -> models.UsageStats | None:
        return self._budget_state.latest_actual_usage

    @property
    def is_persisted(self) -> bool:
        return self._persistence.persisted

    @property
    def is_running(self) -> bool:
        return self._runtime.active_run_id is not None

    @property
    def active_run_id(self) -> str | None:
        return self._runtime.active_run_id

    @property
    def context_tokens(self) -> int | None:
        return self._last_input_tokens

    @property
    def context_window(self) -> int:
        return self._context_window

    @property
    def policy(self) -> ApprovalPolicy | None:
        return self._policy

    @property
    def summary(self) -> str | None:
        return self._summary

    @property
    def last_failure(self) -> dict[str, Any] | None:
        failure = self._runtime.last_failure
        return dict(failure) if failure is not None else None

    @property
    def last_outcome(self) -> RunOutcome | None:
        return self._runtime.last_outcome

    def subscribe(self, fn: Subscriber) -> Callable[[], None]:
        return self._bus.subscribe(fn)

    def ensure_persisted(self) -> None:
        self._persistence.ensure_persisted()

    def update_persistence_options(self, **options: Any) -> None:
        self._persistence.update_options(**options)

    async def run(
        self, text: str, recursion_limit: int | None = None, *, policy: ApprovalPolicy | None = None
    ) -> None:
        return await self._run_coordinator.run(text, recursion_limit, policy)

    async def compact(
        self,
        *,
        trigger: lifecycle.CompactionTrigger = "manual",
        budget_snapshot: budget.ContextBudgetSnapshot | None = None,
    ) -> bool:
        return await self._compaction.compact(trigger=trigger, budget_snapshot=budget_snapshot)

    async def retry(self) -> None:
        await lifecycle.retry_last_failure(self._runtime, self._emit, self.run)

    def abort(self) -> None:
        self._runtime.abort()

    async def wait_for_idle(self, timeout: float | None = None) -> bool:
        return await self._runtime.wait_for_idle(timeout)

    async def cancel_and_wait(self, timeout: float | None = None) -> bool:
        return await self._runtime.cancel_and_wait(timeout)

    async def close(self) -> None:
        await self._close_controller.close()

    def close_sync(self) -> asyncio.Task[None] | None:
        return lifecycle.close_coro_sync(self.close)

    def steer(self, text: str) -> None:
        self._runtime.inject(text)

    def respond_approval(self, request_id: str, approved: bool) -> None:
        self._runtime.respond_approval(request_id, approved)

    def followup(self, text: str, recursion_limit: int | None = None) -> Awaitable[None]:
        return self.run(text, recursion_limit=recursion_limit)

    def replace_config(
        self, config: AgentLoopConfig, *, policy: ApprovalPolicy | None = None
    ) -> None:
        self._config, self._policy = config, self._policy if policy is None else policy
        self._context_window = lifecycle.resolve_updated_window(config, self._context_window)
        self._budget_state.reset_for_model(self.model_id)

    def set_context_window(self, context_window: int) -> None:
        self._context_window = lifecycle.resolve_context_window(self._config, context_window)
        self._budget_state.reset_for_model(self.model_id)

    def run_sync(self, text: str) -> None:
        lifecycle.run_coro_sync(lambda: self.run(text))

    def _rollback(self, before_ids: set[str]) -> None:
        self._history = lifecycle.rollback_history(self._history, before_ids)

    def _rollback_status(self) -> CommitStatus:
        return lifecycle.rollback_status(self._runtime.cleanup_uncertain)

    _friendly_error = staticmethod(lifecycle.friendly_error)


COMPACTION_RESERVE_TOKENS = constants.COMPACTION_RESERVE_TOKENS
DEFAULT_CONTEXT_WINDOW = constants.DEFAULT_CONTEXT_WINDOW
SUMMARY_ID_PREFIX = constants.SUMMARY_ID_PREFIX
SUMMARY_PREFIX = constants.SUMMARY_PREFIX
__all__ = [
    "AgentSession",
    "COMPACTION_RESERVE_TOKENS",
    "DEFAULT_CONTEXT_WINDOW",
    "SUMMARY_ID_PREFIX",
    "SUMMARY_PREFIX",
]
