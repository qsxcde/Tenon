"""Pure event metadata builders and internal-event routing for session compaction."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Literal

from tenon.core.context.budget import ContextBudgetSnapshot
from tenon.core.contracts.events import AgentEvent, EventType
from tenon.session.persistence.errors import PersistenceUncertainError
from tenon.session.runtime.state import SessionBudgetState

CompactionTrigger = Literal["manual", "auto"]


def compaction_started_metadata(
    trigger: CompactionTrigger,
    snapshot: ContextBudgetSnapshot | None,
    target_budget: int,
    reason: str,
) -> dict[str, Any]:
    return {
        "trigger": trigger,
        "reason": reason,
        "input_tokens": snapshot.input_tokens if snapshot else None,
        "input_budget": snapshot.input_budget if snapshot else None,
        "headroom": snapshot.headroom if snapshot else None,
        "target_budget": target_budget,
    }


def compaction_finished_metadata(
    trigger: CompactionTrigger,
    snapshot: ContextBudgetSnapshot | None,
    target_budget: int,
    result: Any,
) -> dict[str, Any]:
    return {
        "trigger": trigger,
        "status": result.status,
        "reason_code": result.reason_code,
        "reason": result.reason,
        "before_input_tokens": snapshot.input_tokens if snapshot else None,
        "after_input_tokens": result.after_input_tokens,
        "input_budget": snapshot.input_budget if snapshot else None,
        "target_budget": target_budget,
        "summarized_turns": result.summarized_turns,
        "kept_turns": result.kept_turns,
        "summary_entry_id": result.summary_entry_id,
        "summarized_entry_ids": list(result.summarized_entry_ids),
        "kept_entry_ids": list(result.kept_entry_ids),
    }


def emit_skipped_compaction(
    emit: Callable[[AgentEvent, str | None], None],
    active_run_id: str | None,
    trigger: CompactionTrigger,
    snapshot: ContextBudgetSnapshot,
    target_budget: int,
    reason_code: str,
    reason: str,
) -> bool:
    metadata = compaction_started_metadata(trigger, snapshot, target_budget, reason)
    emit(AgentEvent(EventType.COMPACTION_STARTED, metadata=metadata), active_run_id)
    emit(
        AgentEvent(
            EventType.COMPACTION_FINISHED,
            metadata={
                **metadata,
                "success": True,
                "status": "skipped",
                "compacted": False,
                "reason_code": reason_code,
                "reason": reason,
            },
        ),
        active_run_id,
    )
    return False


def emit_compaction_cancelled(
    emit: Callable[[AgentEvent, str | None], None],
    active_run_id: str | None,
    metadata: dict[str, Any],
    persistence_started: bool,
) -> bool:
    status = "persistence_uncertain" if persistence_started else "cancelled"
    extra: dict[str, Any] = {
        **metadata,
        "success": False,
        "status": status,
        "reason_code": status,
    }
    if persistence_started:
        extra["error_code"] = status
        extra["error_message"] = "压缩记录持久化结果不确定"
    emit(AgentEvent(EventType.COMPACTION_FINISHED, metadata=extra), active_run_id)
    return persistence_started


def emit_compaction_error(
    emit: Callable[[AgentEvent, str | None], None],
    active_run_id: str | None,
    *,
    trigger: CompactionTrigger,
    metadata: dict[str, Any],
    exc: Exception,
) -> None:
    if isinstance(exc, PersistenceUncertainError):
        error_code = "persistence_uncertain"
    elif isinstance(exc, ValueError):
        error_code = "compaction_unavailable"
    else:
        error_code = "compaction_failed"
    status = "persistence_uncertain" if error_code == "persistence_uncertain" else "failed"
    emit(
        AgentEvent(
            EventType.COMPACTION_FINISHED,
            metadata={
                **metadata,
                "success": False,
                "status": status,
                "error_code": error_code,
                "reason_code": error_code,
                "error_message": str(exc),
            },
        ),
        active_run_id,
    )
    emit(
        AgentEvent(
            EventType.ERROR,
            payload=str(exc),
            metadata={
                "error_code": error_code,
                "error_message": str(exc),
                "phase": "compaction",
                "post_commit": trigger == "auto",
            },
        ),
        active_run_id,
    )


def record_internal_event(
    event: AgentEvent,
    budget_state: SessionBudgetState,
    model_id: str | None,
    current_input_tokens: int | None,
    record_usage: Callable[[dict[str, Any]], None],
) -> int | None:
    """Update session budget diagnostics and turn usage from one bus event."""
    if event.type == EventType.CONTEXT_BUDGET:
        if isinstance(event.payload, ContextBudgetSnapshot):
            budget_state.record_estimate(event.payload, model_id=model_id)
    elif event.type == EventType.CONTEXT_PREFLIGHT:
        budget_state.record_preflight(event.payload)
    elif event.type == EventType.USAGE:
        payload: dict[str, Any] = event.payload or {}
        budget_state.record_actual_usage(payload)
        tokens = payload.get("input_tokens")
        if tokens:
            current_input_tokens = int(tokens)
        record_usage(payload)
    elif event.type == EventType.COMPACTION_FINISHED:
        budget_state.record_compaction(dict(event.metadata or {}))
    elif event.type == EventType.TOOL_RESULT:
        budget_state.record_tool_result(dict(event.metadata or {}))
    elif event.type == EventType.ERROR:
        budget_state.record_failure(dict(event.metadata or {}))
    return current_input_tokens


__all__ = [
    "CompactionTrigger",
    "compaction_finished_metadata",
    "compaction_started_metadata",
    "emit_compaction_cancelled",
    "emit_compaction_error",
    "emit_skipped_compaction",
    "record_internal_event",
]
