"""Event mapping and phase transitions collaborator for the session runtime."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace

from tenon.core.contracts.events import (
    SUBAGENT_EVENT_TYPES,
    AgentEvent,
    EventType,
)
from tenon.session.persistence.models import UsageStats
from tenon.session.runtime.event_mapper import EventMapper, SideEffectObserver
from tenon.session.runtime.state import CommitStatus, RunOutcome, RunPhase, RunState


class RuntimeEventPublisher:
    """Translate core events and advance the runtime state machine."""

    def __init__(
        self,
        *,
        get_state: Callable[[], RunState],
        side_effects: SideEffectObserver,
        event_handler: Callable[[AgentEvent, str], None] | None,
    ) -> None:
        self._get_state = get_state
        self._side_effects = side_effects
        self._event_handler = event_handler

    def handle_event(self, event: AgentEvent, run_id: str) -> None:
        state = self._get_state()
        if state.phase is RunPhase.IDLE or state.run_id != run_id:
            return
        for item in EventMapper.map_agent_event(event):
            is_subagent_event = self._is_correlated_subagent_event(item, run_id)
            if item.run_id is not None and item.run_id != run_id and not is_subagent_event:
                continue
            metadata = dict(item.metadata or {})
            metadata.setdefault("run_id", item.run_id or run_id)
            if is_subagent_event and item.parent_sequence is None:
                parent_sequence = state.next_sequence()
                metadata["parent_sequence"] = parent_sequence
                item = replace(item, parent_sequence=parent_sequence)
            item = replace(item, metadata=metadata, run_id=item.run_id or run_id)
            if is_subagent_event:
                if self._event_handler is not None:
                    self._event_handler(item, run_id)
                continue
            self.observe_event(item)
            metadata = dict(item.metadata or {})
            metadata.setdefault("phase", state.phase.value)
            metadata["sequence"] = state.next_sequence()
            item = replace(item, metadata=metadata, phase=state.phase.value)
            if item.type in {EventType.ERROR, EventType.ABORTED}:
                continue
            if self._event_handler is not None:
                self._event_handler(item, run_id)

    @staticmethod
    def _is_correlated_subagent_event(event: AgentEvent, parent_run_id: str) -> bool:
        if event.type not in SUBAGENT_EVENT_TYPES:
            return False
        metadata = dict(event.metadata or {})
        linked_parent = event.parent_run_id or metadata.get("parent_run_id")
        return str(linked_parent or "") == str(parent_run_id)

    def observe_event(self, event: AgentEvent) -> None:
        self._side_effects.observe(event)
        self._advance_phase(event)

    def _advance_phase(self, event: AgentEvent) -> None:
        state = self._get_state()
        target: RunPhase | None = None
        if event.type == EventType.MESSAGE_START:
            target = RunPhase.MODEL_WAIT
        elif event.type in {EventType.TOOL_EXECUTION_START, EventType.TOOL_STARTED}:
            target = RunPhase.TOOL_RUNNING
        elif event.type == EventType.CONFIRMATION_REQUESTED:
            target = RunPhase.AWAITING_CONFIRMATION
        elif event.type == EventType.ERROR:
            target = RunPhase.FAILED
        elif event.type == EventType.ABORTED:
            target = RunPhase.CANCELLED
        elif event.type == EventType.TURN_END and (event.metadata or {}).get("tool_results"):
            target = RunPhase.CONTINUING
        if target is None or state.phase is RunPhase.IDLE:
            return
        try:
            state.transition(target)
        except ValueError:
            if state.phase in {
                RunPhase.COMPLETED,
                RunPhase.FAILED,
                RunPhase.CANCELLED,
                RunPhase.FINALIZING,
            }:
                return
            raise


def accumulate_usage(current: UsageStats, payload: dict[str, object]) -> UsageStats:
    return UsageStats(
        input_tokens=current.input_tokens + int(str(payload.get("input_tokens", 0) or 0)),
        output_tokens=current.output_tokens + int(str(payload.get("output_tokens", 0) or 0)),
        reasoning_tokens=current.reasoning_tokens
        + int(str(payload.get("reasoning_tokens", 0) or 0)),
        cached_tokens=current.cached_tokens + int(str(payload.get("cached_tokens", 0) or 0)),
    )


def resolve_finish_outcome(
    state: RunState,
    outcome: RunPhase | RunOutcome | None,
) -> tuple[RunOutcome, RunPhase | None]:
    if isinstance(outcome, RunOutcome):
        return outcome, outcome.phase
    return RunOutcome(run_id=state.run_id or "", phase=outcome or state.phase), outcome


def idle_outcome(state: RunState, last_outcome: RunOutcome | None) -> RunOutcome:
    if last_outcome is not None:
        return last_outcome
    return RunOutcome(
        run_id=state.run_id or "",
        phase=RunPhase.COMPLETED,
        commit_status=CommitStatus.NOT_ATTEMPTED,
    )


__all__ = [
    "RuntimeEventPublisher",
    "accumulate_usage",
    "idle_outcome",
    "resolve_finish_outcome",
]
