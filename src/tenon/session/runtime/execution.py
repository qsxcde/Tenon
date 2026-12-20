"""Agent execution bridge collaborator for the session runtime controller."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Callable
from dataclasses import fields, replace
from typing import Any

from tenon.core import Agent, AgentContext, ToolDecision
from tenon.core.context.contracts import BeforeToolCall, ContextTransformer
from tenon.core.contracts.events import AgentEvent, EventType
from tenon.core.contracts.hooks import HookDiagnostic
from tenon.core.contracts.messages import Message
from tenon.core.contracts.ports import ApprovalPolicy, ApprovalResult
from tenon.core.orchestration.config import AgentLoopConfig
from tenon.session.runtime.confirmation import ConfirmationCoordinator

AgentFactory = Callable[[AgentContext, AgentLoopConfig, int], Agent]


class TurnExecutor:
    """Create and run one core Agent without inheriting runtime state."""

    def __init__(
        self,
        *,
        agent_factory: AgentFactory,
        session_id: str | None,
        confirmation_timeout: float | None,
        confirmation: ConfirmationCoordinator,
        inject_queue: asyncio.Queue[str],
        handle_event: Callable[[AgentEvent, str], None],
        hook_diagnostics: list[HookDiagnostic],
        get_active_run_id: Callable[[], str | None],
        set_agent: Callable[[Agent | None], None],
        set_current_task: Callable[[asyncio.Task[None] | None], None],
    ) -> None:
        self._agent_factory = agent_factory
        self._session_id = session_id
        self._confirmation_timeout = confirmation_timeout
        self._confirmation = confirmation
        self._inject_queue = inject_queue
        self._handle_event = handle_event
        self._hook_diagnostics = hook_diagnostics
        self._get_active_run_id = get_active_run_id
        self._set_agent = set_agent
        self._set_current_task = set_current_task

    async def execute(
        self,
        config: AgentLoopConfig,
        text: str,
        *,
        history: list[Message],
        recursion_limit: int,
        tool_timeout: float | None,
        policy: ApprovalPolicy | None = None,
        transform_context: ContextTransformer | None = None,
    ) -> list[Message]:
        run_id = self._get_active_run_id()
        if run_id is None:
            raise RuntimeError("run must be started before execution")
        self._set_current_task(asyncio.current_task())
        pending_steer = self._take_pending_steer()
        agent_config = self._build_agent_config(
            config,
            run_id,
            tool_timeout,
            policy,
            transform_context,
        )
        context = AgentContext(messages=list(history), tools=list(agent_config.tools))
        agent = self._agent_factory(context, agent_config, recursion_limit)
        self._set_agent(agent)
        set_run_id = getattr(agent, "set_run_id", None)
        if callable(set_run_id):
            set_run_id(run_id)
        for steer in pending_steer:
            agent.steer(steer)
        agent.subscribe(lambda event: self._handle_event(event, run_id))
        try:
            return await agent.prompt(text)
        finally:
            for diagnostic in getattr(agent, "hook_diagnostics", ()):
                if diagnostic.session_id is None:
                    diagnostic = replace(diagnostic, session_id=self._session_id)
                self._hook_diagnostics.append(diagnostic)

    def _take_pending_steer(self) -> list[str]:
        pending: list[str] = []
        while not self._inject_queue.empty():
            pending.append(self._inject_queue.get_nowait())
        return pending

    def _build_agent_config(
        self,
        config: AgentLoopConfig,
        run_id: str,
        tool_timeout: float | None,
        policy: ApprovalPolicy | None,
        transform_context: ContextTransformer | None,
    ) -> AgentLoopConfig:
        values = {item.name: getattr(config, item.name) for item in fields(AgentLoopConfig)}
        values.update(
            {
                "tools": self._bind_run_tools(values["tools"], run_id),
                "before_tool_calls": self._before_tool_calls_factory(
                    run_id, policy, values["before_tool_calls"]
                ),
                "tool_timeout": (
                    tool_timeout if tool_timeout is not None else values["tool_timeout"]
                ),
                "transform_context": transform_context or values["transform_context"],
            }
        )
        return AgentLoopConfig(**values)

    @staticmethod
    def _bind_run_tools(tools: list[Any], run_id: str) -> list[Any]:
        bound: list[Any] = []
        for tool in tools:
            binder = getattr(tool, "bind_parent_run_id", None)
            bound.append(binder(run_id) if callable(binder) else tool)
        return bound

    def _before_tool_calls_factory(
        self,
        run_id: str,
        policy: ApprovalPolicy | None,
        extensions: tuple[BeforeToolCall, ...],
    ) -> tuple[BeforeToolCall, ...]:
        """扩展钩子在前,安全策略门禁固定位于链尾(对改参后的调用判定)。"""

        async def policy_gate(call, _context):
            if policy is None:
                return ToolDecision.allow()
            decision = policy.decide(call.name, call.args)
            if decision.action == "allow":
                return ToolDecision.allow(decision.reason, warning=decision.warning)
            if decision.action == "deny":
                return ToolDecision.block(decision.reason)
            request_id = str(uuid.uuid4())
            self._confirmation.register(request_id, timeout=self._confirmation_timeout)
            self._handle_event(
                AgentEvent(
                    EventType.CONFIRMATION_REQUESTED,
                    payload={
                        "request_id": request_id,
                        "tool_call_id": call.id,
                        "tool": call.name,
                        "args": call.args,
                        "reason": decision.reason,
                    },
                ),
                run_id,
            )
            approved = await self._confirmation.wait(
                request_id,
                timeout=self._confirmation_timeout,
            )
            return ApprovalResult.from_response(approved).to_tool_decision()

        return (*extensions, policy_gate)


__all__ = ["AgentFactory", "TurnExecutor"]
