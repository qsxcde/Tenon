"""Budget views used by automatic session compaction."""

from __future__ import annotations

import inspect
from collections.abc import Callable
from dataclasses import replace
from typing import Any, Protocol

from tenon.core.context.budget import (
    ContextBudgetInput,
    ContextBudgetSnapshot,
    estimate_context_budget,
)
from tenon.core.contracts.messages import Message
from tenon.core.model.request import neutral_tool_definitions
from tenon.session.constants import (
    DEFAULT_CONTEXT_WINDOW,
    SUMMARY_ID_PREFIX,
    SUMMARY_PREFIX,
)


class BudgetEstimateRecorder(Protocol):
    def record_estimate(self, snapshot: ContextBudgetSnapshot) -> None: ...


class CompactionBudgetPolicy(Protocol):
    @property
    def compact_budget(self) -> int | None: ...


def resolve_context_window(config: Any, context_window: int | None) -> int:
    """Resolve the effective context window from an override or model spec."""
    if context_window is None:
        model_window = getattr(getattr(config, "model", None), "context_window", None)
        return (
            model_window
            if type(model_window) is int and model_window > 0
            else DEFAULT_CONTEXT_WINDOW
        )
    if type(context_window) is not int or context_window < 1:
        raise ValueError("context_window must be positive")
    return context_window


class SessionCompactionBudget:
    """Build model-visible budget snapshots without changing session state."""

    def __init__(
        self,
        *,
        get_config: Callable[[], Any],
        get_context_window: Callable[[], int],
        budget_state: BudgetEstimateRecorder,
        compaction_policy: CompactionBudgetPolicy,
    ) -> None:
        self._get_config = get_config
        self._get_context_window = get_context_window
        self._budget_state = budget_state
        self._compaction_policy = compaction_policy

    async def next_request_budget(
        self,
        *,
        history: list[Message],
        summary: str | None,
        summary_entry_id: str | None,
    ) -> ContextBudgetSnapshot | None:
        """Estimate the model-visible context after the latest committed turn."""
        messages = list(history)
        if summary is not None and summary_entry_id:
            messages.insert(
                0,
                Message(
                    role="user",
                    content=SUMMARY_PREFIX + summary,
                    id=f"{SUMMARY_ID_PREFIX}{summary_entry_id}",
                    parent_id=summary_entry_id,
                ),
            )
        return await self.describe_context_budget(messages)

    async def estimate_candidate(
        self,
        summary: str,
        kept: list[Message],
    ) -> ContextBudgetSnapshot:
        candidate = Message(
            role="user",
            content=SUMMARY_PREFIX + summary,
            id=f"{SUMMARY_ID_PREFIX}candidate",
        )
        result = await self.describe_context_budget([candidate, *kept])
        if result is None:
            raise ValueError("压缩候选预算不可用")
        return result

    async def describe_context_budget(
        self,
        messages: list[Message],
    ) -> ContextBudgetSnapshot | None:
        config = self._get_config()
        provider = getattr(config, "context_budget", None)
        if provider is None:
            provider = getattr(config.model, "describe_context_budget", None)
        if provider is None:
            result = self.fallback_context_budget(messages)
        else:
            describe = getattr(provider, "describe_context_budget", None)
            if describe is None and callable(provider):
                describe = provider
            if describe is None:
                raise TypeError("context budget provider lacks describe_context_budget")
            result = describe(list(messages), list(getattr(config, "tools", [])))
            if inspect.isawaitable(result):
                result = await result
            if not isinstance(result, ContextBudgetSnapshot):
                raise TypeError("context budget provider must return ContextBudgetSnapshot")
        if result is None:
            return None
        result = self.rebase_context_window(result)
        self._budget_state.record_estimate(result)
        return result

    def fallback_context_budget(self, messages: list[Message]) -> ContextBudgetSnapshot:
        config = self._get_config()
        context_window = self._get_context_window()
        model = config.model
        output_reserve = getattr(model, "output_reserve", 0)
        reserve_tokens = getattr(model, "reserve_tokens", 0)
        output_reserve = min(max(0, int(output_reserve)), context_window)
        reserve_tokens = min(
            max(0, int(reserve_tokens)),
            max(0, context_window - output_reserve),
        )
        definitions = neutral_tool_definitions(list(getattr(config, "tools", [])))
        return estimate_context_budget(
            ContextBudgetInput(
                context_window=context_window,
                output_reserve=output_reserve,
                reserve_tokens=reserve_tokens,
                system_prompt=str(getattr(model, "_system_prompt", "") or ""),
                tool_definitions=tuple(definition.as_dict() for definition in definitions),
                messages=tuple(messages),
                window_source="fallback",
            )
        )

    def rebase_context_window(
        self,
        snapshot: ContextBudgetSnapshot,
    ) -> ContextBudgetSnapshot:
        context_window = self._get_context_window()
        output_reserve = min(snapshot.output_reserve, context_window)
        reserve_tokens = min(
            snapshot.reserve_tokens,
            max(0, context_window - output_reserve),
        )
        input_budget = max(0, context_window - output_reserve - reserve_tokens)
        return replace(
            snapshot,
            context_window=context_window,
            output_reserve=output_reserve,
            reserve_tokens=reserve_tokens,
            input_budget=input_budget,
            headroom=input_budget - snapshot.input_tokens,
        )

    def manual_compaction_budget(self, decision: Any) -> int:
        explicit = self._compaction_policy.compact_budget
        if explicit is not None:
            return explicit
        if decision is not None and decision.target_budget > 0:
            return decision.target_budget
        return max(1, round(self._get_context_window() * 0.65))

    @staticmethod
    def fingerprint(
        snapshot: ContextBudgetSnapshot,
        *,
        summary_entry_id: str | None,
        history: list[Message],
    ) -> tuple[Any, ...]:
        return (
            summary_entry_id,
            tuple(message.id for message in history),
            snapshot.context_window,
            snapshot.output_reserve,
            snapshot.reserve_tokens,
            snapshot.input_tokens,
            snapshot.input_budget,
        )


__all__ = ["SessionCompactionBudget", "resolve_context_window"]
