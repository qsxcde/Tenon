"""Public manager for resident session lifecycles."""

from __future__ import annotations

import asyncio
import builtins
import inspect
from collections.abc import Callable, Iterable
from dataclasses import is_dataclass
from typing import Any

from tenon.core.contracts.hooks import LifecycleHook
from tenon.core.contracts.hooks import LifecycleHookEvent as LifecycleHookEvent
from tenon.core.contracts.ports import AgentTool, ApprovalPolicy
from tenon.core.orchestration.config import AgentLoopConfig
from tenon.session.compaction import CompactionPolicyConfig
from tenon.session.compaction.summarizer import Summarizer
from tenon.session.contracts import SessionCloser
from tenon.session.events.bus import Subscriber
from tenon.session.lifecycle import close_coro_sync, resolve_context_window
from tenon.session.manager.archive import SessionManagerArchiveService
from tenon.session.manager.operations import SessionLifecycleService
from tenon.session.manager.registry import SessionRegistry
from tenon.session.manager.state import SessionManagerState
from tenon.session.persistence.models import (
    SessionQuery,
    SessionRecoveryReport,
    SessionRef,
    SessionStore,
)
from tenon.session.session import AgentSession


class SessionManager:
    """Manage one active session and a bounded resident-session registry."""

    def __init__(
        self,
        config: AgentLoopConfig,
        store: SessionStore | None = None,
        *,
        model: str = "",
        effort: str = "",
        recursion_limit: int = 50,
        tool_timeout: float | None = None,
        confirmation_timeout: float | None = None,
        summarizer: Summarizer | None = None,
        context_window: int | None = None,
        compact_budget: int | None = None,
        compaction_policy: CompactionPolicyConfig | None = None,
        runtime_closer: SessionCloser | None = None,
        policy: ApprovalPolicy | None = None,
        session_config_factory: Callable[[SessionRef], AgentLoopConfig] | None = None,
        lifecycle_hooks: Iterable[LifecycleHook] | None = None,
        max_resident_sessions: int = 32,
    ) -> None:
        if type(max_resident_sessions) is not int or max_resident_sessions < 1:
            raise ValueError("max_resident_sessions must be positive")
        if lifecycle_hooks is not None:
            hooks = tuple(lifecycle_hooks)
        elif is_dataclass(config):
            hooks = tuple(config.lifecycle_hooks)
        else:
            hooks = ()
        self._state = SessionManagerState(
            config=config,
            policy=policy,
            store=store,
            model=model,
            effort=effort,
            recursion_limit=recursion_limit,
            tool_timeout=tool_timeout,
            confirmation_timeout=confirmation_timeout,
            summarizer=summarizer,
            context_window=resolve_context_window(config, context_window),
            compact_budget=compact_budget,
            compaction_policy=compaction_policy,
            runtime_closer=runtime_closer,
            session_config_factory=session_config_factory,
            lifecycle_hooks=hooks,
            max_resident_sessions=max_resident_sessions,
        )
        self._registry = SessionRegistry(self._state)
        self._archive = SessionManagerArchiveService(self._state)
        self._ops = SessionLifecycleService(self._state, self._registry)

    @property
    def _config(self) -> AgentLoopConfig:
        return self._state.config

    @property
    def _summarizer(self) -> Summarizer | None:
        return self._state.summarizer

    @property
    def _sessions(self) -> dict[str, AgentSession]:
        return self._state.sessions

    @property
    def _current_id(self) -> str | None:
        return self._state.current_id

    @property
    def _runtime_closer(self) -> SessionCloser | None:
        return self._state.runtime_closer

    @_runtime_closer.setter
    def _runtime_closer(self, value: SessionCloser | None) -> None:
        self._state.runtime_closer = value

    @property
    def _closed(self) -> bool:
        return self._state.closed

    @property
    def current(self) -> AgentSession | None:
        return self._registry.current

    @property
    def tools(self) -> list[AgentTool]:
        return list(getattr(self._state.config, "tools", []))

    @property
    def tool_capabilities(self) -> Any:
        return getattr(self._state.config, "tool_capabilities", None)

    def _halt_current(self) -> None:
        self._registry.halt_current()

    async def _halt_current_and_wait(self, timeout: float | None = None) -> bool:
        return await self._registry.halt_current_and_wait(timeout)

    def subscribe(self, fn: Subscriber) -> Callable[[], None]:
        unsubs: list[Callable[[], None]] = []
        current = self.current
        if current is not None:
            unsubs.append(current.subscribe(fn))
        self._state.subscribers.append((fn, unsubs))

        def unsubscribe() -> None:
            for cancel in unsubs:
                cancel()
            self._state.subscribers.remove((fn, unsubs))

        return unsubscribe

    def create(self, *, parent_session: str | None = None) -> AgentSession:
        return self._ops.create(parent_session=parent_session)

    async def create_async(self, *, parent_session: str | None = None) -> AgentSession:
        return await self._ops.create_async(parent_session=parent_session)

    def switch(self, session_id: str) -> AgentSession:
        return self._ops.switch(session_id)

    async def switch_async(self, session_id: str) -> AgentSession:
        return await self._ops.switch_async(session_id)

    def recovery_report(self, session_id: str) -> SessionRecoveryReport:
        return self._ops.recovery_report(session_id)

    def continue_recent(self) -> AgentSession:
        return self._ops.continue_recent()

    async def continue_recent_async(self) -> AgentSession:
        return await self._ops.continue_recent_async()

    def rename(self, session_id: str, title: str) -> str:
        return self._ops.rename(session_id, title)

    def fork(self, session_id: str, message_id: str | None = None) -> AgentSession:
        return self._ops.fork(session_id, message_id)

    async def fork_async(self, session_id: str, message_id: str | None = None) -> AgentSession:
        return await self._ops.fork_async(session_id, message_id)

    def replace_config(
        self,
        config: AgentLoopConfig,
        *,
        model: str = "",
        effort: str = "",
        context_window: int | None = None,
        policy: ApprovalPolicy | None = None,
    ) -> None:
        self._ops.replace_config(
            config, model=model, effort=effort, context_window=context_window, policy=policy
        )

    async def replace_config_async(
        self,
        config: AgentLoopConfig,
        *,
        model: str = "",
        effort: str = "",
        context_window: int | None = None,
        policy: ApprovalPolicy | None = None,
    ) -> None:
        await self._ops.replace_config_async(
            config, model=model, effort=effort, context_window=context_window, policy=policy
        )

    def dispose(self, session_id: str) -> None:
        self._ops.dispose(session_id)

    def list(self, query: SessionQuery | None = None) -> list[SessionRef]:
        return self._ops.list(query)

    def archive(self, session_id: str) -> str:
        return self._archive.archive(session_id)

    def unarchive(self, session_id: str) -> str:
        return self._archive.unarchive(session_id)

    def archive_many(self, session_ids: builtins.list[str]) -> dict[str, str]:
        return self._archive.archive_many(session_ids)

    def unarchive_many(self, session_ids: builtins.list[str]) -> dict[str, str]:
        return self._archive.unarchive_many(session_ids)

    def delete(self, session_id: str, *, confirmed: bool = False) -> str:
        return self._archive.delete(session_id, confirmed=confirmed)

    def delete_many(
        self, session_ids: builtins.list[str], *, confirmed: bool = False
    ) -> dict[str, str]:
        return self._archive.delete_many(session_ids, confirmed=confirmed)

    async def close(self) -> None:
        if self._state.close_task is None:
            self._state.closed = True
            self._state.close_task = asyncio.create_task(self._close_resources())
        await asyncio.shield(self._state.close_task)

    async def _close_resources(self) -> None:
        for session in self._state.sessions.values():
            await self._wait_session(session)
        close_summarizer = getattr(self._state.summarizer, "aclose", None)
        if callable(close_summarizer):
            result = close_summarizer()
            if inspect.isawaitable(result):
                await result
        if self._state.runtime_closer is not None:
            result = self._state.runtime_closer()
            if inspect.isawaitable(result):
                await result

    @staticmethod
    async def _wait_session(session: AgentSession) -> None:
        cancel_and_wait = getattr(session, "cancel_and_wait", None)
        if callable(cancel_and_wait):
            result = cancel_and_wait()
            if inspect.isawaitable(result):
                await result
        else:
            session.abort()

    def close_sync(self) -> asyncio.Task[None] | None:
        return close_coro_sync(self.close)


__all__ = ["SessionManager"]
