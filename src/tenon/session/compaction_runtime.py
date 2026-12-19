"""Stateful compaction coordinator for ``AgentSession``."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from typing import Any

from tenon.core.context.budget import ContextBudgetSnapshot
from tenon.core.contracts.events import AgentEvent, EventType
from tenon.core.contracts.messages import Message
from tenon.session.compaction import (
    CompactionPolicyConfig,
    CompactionService,
    decide_auto_compaction,
)
from tenon.session.compaction.summarizer import Summarizer
from tenon.session.compaction_runtime_budget import SessionCompactionBudget
from tenon.session.compaction_runtime_events import (
    CompactionTrigger,
    compaction_finished_metadata,
    compaction_started_metadata,
    emit_compaction_cancelled,
    emit_compaction_error,
    emit_skipped_compaction,
)
from tenon.session.persistence.errors import (
    PersistenceCancellationUncertainError,
    PersistenceUncertainError,
)
from tenon.session.runtime.state import SessionBudgetState


@dataclass(frozen=True)
class CompactionConversation:
    """Read-only view of the session conversation state needed for compaction."""

    history: list[Message]
    summary: str | None
    summary_entry_id: str | None
    prev_details: dict[str, Any]


def resolve_compaction_policy(
    compaction_policy: CompactionPolicyConfig | None,
    compact_budget: int | None,
) -> CompactionPolicyConfig:
    if compaction_policy is None:
        return CompactionPolicyConfig(compact_budget=compact_budget)
    if compact_budget is not None:
        return replace(compaction_policy, compact_budget=compact_budget)
    return compaction_policy


class SessionCompactionController:
    """Own compaction serialization, cooldown fingerprints, and event emission."""

    def __init__(
        self,
        *,
        budget: SessionCompactionBudget,
        compaction_policy: CompactionPolicyConfig,
        summarizer: Summarizer | None,
        budget_state: SessionBudgetState,
        emit: Callable[[AgentEvent, str | None], None],
        get_active_run_id: Callable[[], str | None],
        append_compaction: Callable[[Any], Awaitable[str]],
        get_conversation: Callable[[], CompactionConversation],
        apply_compaction: Callable[[Any], None],
    ) -> None:
        self._budget = budget
        self._compaction_policy = compaction_policy
        self._summarizer = summarizer
        self._budget_state = budget_state
        self._emit = emit
        self._get_active_run_id = get_active_run_id
        self._append_compaction = append_compaction
        self._get_conversation = get_conversation
        self._apply_compaction = apply_compaction
        self._compaction_gate = asyncio.Lock()
        self._last_compaction_fingerprint: tuple[Any, ...] | None = None
        self._last_compaction_failure_fingerprint: tuple[Any, ...] | None = None
        self._pending_compaction_budget: ContextBudgetSnapshot | None = None

    @property
    def last_failure_fingerprint(self) -> tuple[Any, ...] | None:
        return self._last_compaction_failure_fingerprint

    async def compact(
        self,
        *,
        trigger: CompactionTrigger = "manual",
        budget_snapshot: ContextBudgetSnapshot | None = None,
    ) -> bool:
        """Run one serialized compaction and return whether history changed."""
        async with self._compaction_gate:
            snapshot = (
                await self._next_request_budget()
                if trigger == "auto"
                else budget_snapshot or await self._next_request_budget()
            )
            target = self._compaction_target(trigger, snapshot)
            if target is None:
                return False
            target_budget, reason = target
            return await self._execute_compaction(trigger, snapshot, target_budget, reason)

    async def maybe_auto_compact(self) -> bool:
        """Recompute the next request budget before considering auto compaction."""
        if not self._summarizer or not self._compaction_policy.enabled:
            return False
        snapshot = await self._next_request_budget()
        self._pending_compaction_budget = snapshot
        try:
            if not self.should_auto_compact():
                return False
            return await self.compact(trigger="auto")
        finally:
            self._pending_compaction_budget = None

    def should_auto_compact(self) -> bool:
        snapshot = self._pending_compaction_budget or self._budget_state.latest_estimate
        return bool(
            self._summarizer
            and snapshot is not None
            and decide_auto_compaction(snapshot, self._compaction_policy).should_compact
        )

    async def _next_request_budget(self) -> ContextBudgetSnapshot | None:
        state = self._get_conversation()
        return await self._budget.next_request_budget(
            history=state.history,
            summary=state.summary,
            summary_entry_id=state.summary_entry_id,
        )

    def _fingerprint(self, snapshot: ContextBudgetSnapshot) -> tuple[Any, ...]:
        state = self._get_conversation()
        return self._budget.fingerprint(
            snapshot,
            summary_entry_id=state.summary_entry_id,
            history=state.history,
        )

    def _compaction_target(
        self,
        trigger: CompactionTrigger,
        snapshot: ContextBudgetSnapshot | None,
    ) -> tuple[int, str] | None:
        decision = (
            decide_auto_compaction(snapshot, self._compaction_policy)
            if snapshot is not None
            else None
        )
        if trigger != "auto":
            return self._budget.manual_compaction_budget(decision), "manual compaction requested"
        if snapshot is None or decision is None or not decision.should_compact:
            return None
        fingerprint = self._fingerprint(snapshot)
        if fingerprint == self._last_compaction_fingerprint:
            emit_skipped_compaction(
                self._emit,
                self._get_active_run_id(),
                trigger,
                snapshot,
                decision.target_budget,
                "already_compacted",
                "the same context has already been compacted",
            )
            return None
        if fingerprint == self._last_compaction_failure_fingerprint:
            emit_skipped_compaction(
                self._emit,
                self._get_active_run_id(),
                trigger,
                snapshot,
                decision.target_budget,
                "cooldown",
                "automatic compaction is cooling down after a failure",
            )
            return None
        return decision.target_budget, decision.reason

    async def _execute_compaction(
        self,
        trigger: CompactionTrigger,
        snapshot: ContextBudgetSnapshot | None,
        target_budget: int,
        reason: str,
    ) -> bool:
        metadata = compaction_started_metadata(trigger, snapshot, target_budget, reason)
        self._emit(
            AgentEvent(EventType.COMPACTION_STARTED, metadata=metadata),
            self._get_active_run_id(),
        )
        persistence_started = False

        async def append_entry(entry: Any) -> str:
            nonlocal persistence_started
            persistence_started = True
            try:
                return await self._append_compaction(entry)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                raise PersistenceUncertainError("压缩记录持久化结果不确定") from exc

        try:
            result = await self._run_compaction_service(target_budget, trigger, append_entry)
        except asyncio.CancelledError:
            uncertain = emit_compaction_cancelled(
                self._emit, self._get_active_run_id(), metadata, persistence_started
            )
            if uncertain:
                raise PersistenceCancellationUncertainError("压缩记录持久化结果不确定")
            raise
        except Exception as exc:
            if trigger == "auto" and snapshot is not None:
                self._last_compaction_failure_fingerprint = self._fingerprint(snapshot)
            emit_compaction_error(
                self._emit, self._get_active_run_id(), trigger=trigger, metadata=metadata, exc=exc
            )
            raise
        return self._publish_compaction_result(trigger, snapshot, target_budget, result)

    async def _run_compaction_service(
        self,
        target_budget: int,
        trigger: CompactionTrigger,
        append_compaction: Any,
    ) -> Any:
        state = self._get_conversation()
        service = CompactionService(
            self._summarizer,
            target_budget,
            append_compaction,
            min_recent_turns=self._compaction_policy.min_recent_turns,
            candidate_budget=self._budget.estimate_candidate,
            enforce_target=(trigger == "auto" or self._compaction_policy.compact_budget is None),
        )
        return await service.compact(
            state.history,
            state.summary,
            state.summary_entry_id,
            state.prev_details,
            target_budget=target_budget,
        )

    def _publish_compaction_result(
        self,
        trigger: CompactionTrigger,
        snapshot: ContextBudgetSnapshot | None,
        target_budget: int,
        result: Any,
    ) -> bool:
        finished = compaction_finished_metadata(trigger, snapshot, target_budget, result)
        if result.status == "skipped":
            self._remember_compaction_fingerprint(trigger, snapshot)
            self._emit_compaction_finished({"success": True, **finished})
            return False
        self._apply_compaction(result)
        self._last_compaction_failure_fingerprint = None
        self._remember_compaction_fingerprint(trigger, snapshot)
        self._emit_compaction_finished({"success": True, **finished})
        return True

    def _remember_compaction_fingerprint(
        self,
        trigger: CompactionTrigger,
        snapshot: ContextBudgetSnapshot | None,
    ) -> None:
        if trigger == "auto" and snapshot is not None:
            self._last_compaction_fingerprint = self._fingerprint(snapshot)

    def _emit_compaction_finished(self, metadata: dict[str, Any]) -> None:
        self._emit(
            AgentEvent(EventType.COMPACTION_FINISHED, metadata=metadata),
            self._get_active_run_id(),
        )


__all__ = [
    "CompactionConversation",
    "SessionCompactionController",
    "resolve_compaction_policy",
]
