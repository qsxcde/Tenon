"""Lifecycle operations service delegated by ``SessionManager``."""

from __future__ import annotations

import uuid
from dataclasses import replace

from tenon.core.contracts.ports import ApprovalPolicy
from tenon.core.orchestration.config import AgentLoopConfig
from tenon.session.manager.registry import SessionRegistry
from tenon.session.manager.state import SessionManagerState
from tenon.session.persistence.codec import normalize_title
from tenon.session.persistence.errors import SessionRecoveryError
from tenon.session.persistence.models import (
    RecoveryDiagnostic,
    SessionQuery,
    SessionRecoveryReport,
    SessionRef,
    SessionStore,
)
from tenon.session.runtime.state import RunPhase
from tenon.session.session import AgentSession


class SessionLifecycleService:
    """Create, switch, fork, configure, list, and dispose resident sessions."""

    def __init__(self, state: SessionManagerState, registry: SessionRegistry) -> None:
        self._state = state
        self._registry = registry

    def create(self, *, parent_session: str | None = None) -> AgentSession:
        self._registry.halt_current()
        return self._registry.adopt(
            str(uuid.uuid4()),
            defer_persistence=True,
            persistence_options={
                "parent_session": parent_session,
                "model": self._state.model,
                "effort": self._state.effort,
            },
        )

    async def create_async(self, *, parent_session: str | None = None) -> AgentSession:
        await self._registry.halt_current_and_wait()
        return self._registry.adopt(
            str(uuid.uuid4()),
            defer_persistence=True,
            persistence_options={
                "parent_session": parent_session,
                "model": self._state.model,
                "effort": self._state.effort,
            },
        )

    def switch(self, session_id: str) -> AgentSession:
        self._registry.halt_current()
        self._ensure_session_exists(session_id)
        return self._registry.adopt(session_id)

    async def switch_async(self, session_id: str) -> AgentSession:
        await self._registry.halt_current_and_wait()
        self._ensure_session_exists(session_id)
        return self._registry.adopt(session_id)

    def recovery_report(self, session_id: str) -> SessionRecoveryReport:
        """Inspect one persisted session without switching or running it."""
        if self._state.store is None:
            return SessionRecoveryReport(
                session_id,
                "unavailable",
                (
                    RecoveryDiagnostic(
                        "persistence_unavailable",
                        "当前未配置会话存储",
                        "无法读取恢复数据",
                        "请使用已配置持久化的运行方式，或新建会话",
                    ),
                ),
            )
        reporter = getattr(self._state.store, "recovery_report", None)
        if not callable(reporter):
            return SessionRecoveryReport(session_id, "healthy")
        return reporter(session_id)

    def _ensure_session_exists(self, session_id: str) -> None:
        if self._state.store is None:
            return
        try:
            exists = self._state.store.get(session_id)
        except (OSError, ValueError) as exc:
            report = self.recovery_report(session_id)
            if not report.can_continue:
                raise SessionRecoveryError(report) from exc
            raise
        if exists is None:
            raise ValueError(f"会话不存在: {session_id}")

    def continue_recent(self) -> AgentSession:
        refs = self.list()
        return self.create() if not refs else self.switch(refs[-1].id)

    def rename(self, session_id: str, title: str) -> str:
        """Persist a bounded display title without changing session activity."""
        normalized = normalize_title(title)
        if not normalized:
            raise ValueError("标题不能为空")
        store = self._state.store
        if store is None:
            raise ValueError("设置会话标题需要持久化会话")
        if store.get(session_id) is None:
            session = self._state.sessions.get(session_id)
            ensure_persisted = getattr(session, "ensure_persisted", None)
            if not callable(ensure_persisted):
                raise ValueError(f"会话不存在: {session_id}")
            ensure_persisted()
            if store.get(session_id) is None:
                raise ValueError(f"会话不存在: {session_id}")
        store.set_meta(session_id, "name", normalized)
        ref = store.get(session_id)
        if ref is None:  # pragma: no cover - store contract guarantees the session
            raise ValueError(f"会话不存在: {session_id}")
        return ref.title

    async def continue_recent_async(self) -> AgentSession:
        refs = self.list()
        return await self.create_async() if not refs else await self.switch_async(refs[-1].id)

    def fork(self, session_id: str, message_id: str | None = None) -> AgentSession:
        store = self._ensure_fork_source(session_id)
        message_id = message_id or self._registry.last_user_message_id(session_id)
        self._registry.halt_current()
        new_id = str(uuid.uuid4())
        store.fork(session_id, message_id, new_id)
        return self._registry.adopt(new_id, previous_session_id=session_id)

    async def fork_async(self, session_id: str, message_id: str | None = None) -> AgentSession:
        store = self._ensure_fork_source(session_id)
        message_id = message_id or self._registry.last_user_message_id(session_id)
        await self._registry.halt_current_and_wait()
        new_id = str(uuid.uuid4())
        store.fork(session_id, message_id, new_id)
        return self._registry.adopt(new_id, previous_session_id=session_id)

    def _ensure_fork_source(self, session_id: str) -> SessionStore:
        if self._state.store is None:
            raise ValueError("分叉需要持久化会话(当前无会话存储)")
        if self._state.store.get(session_id) is None:
            raise ValueError(f"会话不存在: {session_id}")
        return self._state.store

    def replace_config(
        self,
        config: AgentLoopConfig,
        *,
        model: str = "",
        effort: str = "",
        context_window: int | None = None,
        policy: ApprovalPolicy | None = None,
    ) -> None:
        state = self._state
        self._registry.halt_current()
        state.config = config
        if policy is not None:
            state.policy = policy
        state.model, state.effort = model, effort
        context_window = self._config_context_window(config, context_window)
        if context_window is not None:
            if type(context_window) is not int or context_window < 1:
                raise ValueError("context_window must be positive")
            state.context_window = context_window
        for session in state.sessions.values():
            session.replace_config(config, policy=policy)
            if context_window is not None:
                session.set_context_window(context_window)
            session.update_persistence_options(model=model, effort=effort)
        if state.store is not None and state.current_id is not None and self._can_write_model():
            state.store.append_model_change(state.current_id, model=model, effort=effort)

    @staticmethod
    def _config_context_window(
        config: AgentLoopConfig,
        context_window: int | None,
    ) -> int | None:
        if context_window is not None:
            return context_window
        value = getattr(getattr(config, "model", None), "context_window", None)
        return value if type(value) is int and value > 0 else None

    def _can_write_model(self) -> bool:
        current = self._registry.current
        return bool(
            self._state.store is not None
            and self._state.current_id is not None
            and current is not None
            and current.is_persisted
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
        await self._registry.halt_current_and_wait()
        self.replace_config(
            config,
            model=model,
            effort=effort,
            context_window=context_window,
            policy=policy,
        )

    def dispose(self, session_id: str) -> None:
        session = self._state.sessions.pop(session_id, None)
        self._state.session_access.pop(session_id, None)
        if session is not None:
            session.abort()
        if self._state.current_id == session_id:
            self._state.current_id = None

    def list(self, query: SessionQuery | None = None) -> list[SessionRef]:
        """List persisted sessions and overlay status for resident sessions."""
        if self._state.store is None:
            return []
        storage_query = query.without_status() if query is not None else None
        refs = self._state.store.list(storage_query)
        result: list[SessionRef] = []
        for ref in refs:
            session = self._state.sessions.get(ref.id)
            enriched = replace(ref, status=self._runtime_status(session))
            if query is None or query.matches(enriched):
                result.append(enriched)
        return result

    @staticmethod
    def _runtime_status(session: AgentSession | None) -> str:
        if session is None:
            return "idle"
        if session.is_running:
            return "running"
        phase = getattr(session.last_outcome, "phase", None)
        if phase in {RunPhase.COMPLETED, RunPhase.FAILED, RunPhase.CANCELLED}:
            return phase.value
        return "idle"


__all__ = ["SessionLifecycleService"]
