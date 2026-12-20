"""Resident-session registry collaborator for ``SessionManager``."""

from __future__ import annotations

from collections.abc import Awaitable
from typing import Any

from tenon.session.events.bus import EventBus
from tenon.session.manager.state import SessionManagerState
from tenon.session.session import AgentSession


class SessionRegistry:
    """Adopt session shells and enforce the resident-session bound."""

    def __init__(self, state: SessionManagerState) -> None:
        self._state = state

    @property
    def current(self) -> AgentSession | None:
        if self._state.current_id is None:
            return None
        return self._state.sessions.get(self._state.current_id)

    def last_user_message_id(self, session_id: str) -> str:
        store = self._state.store
        if store is None:
            raise ValueError("分叉需要持久化会话(当前无会话存储)")
        messages = store.load_messages(session_id)
        for message in reversed(messages):
            if message.role == "user":
                return message.id
        raise ValueError("会话没有可分叉的用户消息")

    def halt_current(self) -> None:
        current = self.current
        if current is not None:
            current.abort()

    async def halt_current_and_wait(self, timeout: float | None = None) -> bool:
        """取消当前运行并等待其进入空闲态;返回是否在时限内收尾。"""
        current = self.current
        if current is None:
            return True
        cancel_and_wait = getattr(current, "cancel_and_wait", None)
        if callable(cancel_and_wait):
            return await _settled(cancel_and_wait(timeout))
        current.abort()
        wait_for_idle = getattr(current, "wait_for_idle", None)
        if callable(wait_for_idle):
            return await _settled(wait_for_idle(timeout))
        return True

    def adopt(
        self,
        session_id: str,
        *,
        previous_session_id: str | None = None,
        defer_persistence: bool = False,
        persistence_options: dict[str, Any] | None = None,
    ) -> AgentSession:
        state = self._state
        config = state.config
        context_window = state.context_window
        if state.store is not None and state.session_config_factory is not None:
            ref = state.store.get(session_id)
            if ref is not None and ref.model:
                config = state.session_config_factory(ref)
                model_window = getattr(getattr(config, "model", None), "context_window", None)
                if type(model_window) is int and model_window > 0:
                    context_window = model_window
                state.config, state.context_window = config, context_window
                state.model, state.effort = ref.model, ref.effort
        session = AgentSession(
            config,
            EventBus(),
            store=state.store,
            session_id=session_id,
            recursion_limit=state.recursion_limit,
            tool_timeout=state.tool_timeout,
            confirmation_timeout=state.confirmation_timeout,
            previous_session_id=previous_session_id,
            summarizer=state.summarizer,
            context_window=context_window,
            compact_budget=state.compact_budget,
            compaction_policy=state.compaction_policy,
            defer_persistence=defer_persistence,
            persistence_options=persistence_options,
            policy=state.policy,
            lifecycle_hooks=state.lifecycle_hooks or None,
        )
        for fn, unsubs in state.subscribers:
            for unsubscribe in unsubs:
                unsubscribe()
            unsubs.clear()
            unsubs.append(session.subscribe(fn))
        state.sessions[session_id] = session
        state.current_id = session_id
        self._touch_session(session_id)
        self._evict_idle_sessions()
        return session

    def _touch_session(self, session_id: str) -> None:
        self._state.access_counter += 1
        self._state.session_access[session_id] = self._state.access_counter

    def _evict_idle_sessions(self) -> None:
        state = self._state
        while len(state.sessions) > state.max_resident_sessions:
            candidates = [sid for sid in state.sessions if sid != state.current_id]
            if not candidates:
                return
            victim = min(candidates, key=lambda sid: state.session_access.get(sid, 0))
            state.sessions.pop(victim, None)
            state.session_access.pop(victim, None)


async def _settled(result: object) -> bool:
    """统一同步/异步返回值;未声明布尔结果的旧会话对象视为已收尾。"""
    if isinstance(result, Awaitable):
        result = await result
    return result if isinstance(result, bool) else True


__all__ = ["SessionRegistry"]
