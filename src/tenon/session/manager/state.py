"""Shared mutable state container for ``SessionManager`` collaborators."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from tenon.core.contracts.hooks import LifecycleHook
from tenon.core.contracts.ports import ApprovalPolicy
from tenon.core.orchestration.config import AgentLoopConfig

if TYPE_CHECKING:
    from tenon.session.compaction import CompactionPolicyConfig
    from tenon.session.compaction.summarizer import Summarizer
    from tenon.session.contracts import SessionCloser
    from tenon.session.events.bus import Subscriber
    from tenon.session.persistence.models import SessionRef, SessionStore
    from tenon.session.session import AgentSession


@dataclass
class SessionManagerState:
    """Explicit state shared across registry, archive, and lifecycle services."""

    config: AgentLoopConfig
    policy: ApprovalPolicy | None
    store: SessionStore | None
    model: str
    effort: str
    recursion_limit: int
    tool_timeout: float | None
    confirmation_timeout: float | None
    summarizer: Summarizer | None
    context_window: int
    compact_budget: int | None
    compaction_policy: CompactionPolicyConfig | None
    runtime_closer: SessionCloser | None
    session_config_factory: Callable[[SessionRef], AgentLoopConfig] | None
    lifecycle_hooks: tuple[LifecycleHook, ...]
    max_resident_sessions: int
    closed: bool = False
    close_task: asyncio.Task[None] | None = None
    sessions: dict[str, AgentSession] = field(default_factory=dict)
    session_access: dict[str, int] = field(default_factory=dict)
    access_counter: int = 0
    current_id: str | None = None
    subscribers: list[tuple[Subscriber, list[Callable[[], None]]]] = field(default_factory=list)


__all__ = ["SessionManagerState"]
