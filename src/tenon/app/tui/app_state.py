"""TUI 应用级共享可变状态容器。

各协作者（生命周期、会话、命令、交互）通过显式持有 ``TuiAppState`` 共享状态，
替代 ``TuiAppHost`` 多重继承桩类，避免向 ``TuiApp`` 建立反向引用。
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from tenon.app.skills.models import Skill
from tenon.app.tasks.modes import TaskMode
from tenon.app.tasks.supervisor import TaskSupervisor

from .ports.admin import TuiAdminPort
from .ports.backend import TuiBackend
from .rendering.coordinator import TuiEventBuffer, TuiRenderCoordinator
from .state.model import TuiModel


@dataclass
class TuiAppState:
    """``TuiApp`` 与各协作者之间显式共享的运行时状态。"""

    model: TuiModel
    manager: Any
    backend: TuiBackend
    event_buffer: TuiEventBuffer
    render_coordinator: TuiRenderCoordinator
    # -- 组合根注入的装配数据与适配器 -------------------------------------
    rebuild_ports: Any = None
    rebuild_ports_async: Any = None
    candidates: dict[str, Any] = field(default_factory=dict)
    agents_sources: list[str] = field(default_factory=list)
    skills: list[Skill] = field(default_factory=list)
    skill_diagnostics: list[str] = field(default_factory=list)
    skills_by_name: dict[str, Skill] = field(default_factory=dict)
    mcp_diagnostics: list[str] = field(default_factory=list)
    save_key: Any = None
    configured_providers: set[str] = field(default_factory=set)
    refresh_skills_callback: Callable[[], tuple[list[Skill], list[str]]] | None = None
    package_action: Callable[[str, tuple[str, ...]], str] | None = None
    close_runtime: Callable[[], Any] | None = None
    resolve_model_capabilities: Callable[[str | None, str | None, str | None], Any] | None = None
    admin: TuiAdminPort | None = None
    # -- 任务与登录状态 ---------------------------------------------------
    task_mode: TaskMode = TaskMode.AUTO
    task_active: bool = False
    task_supervisor: TaskSupervisor | None = None
    login_pending: str | None = None
    pending_provider: str = ""
    # -- 输入建议与确认交互 -----------------------------------------------
    suggestions: list[str] = field(default_factory=list)
    suggestion_index: int = 0
    suggestion_kind: str = "command"
    suppress_next_suggestions: bool = False
    last_text: str = ""
    provider: str = ""
    pending_confirmation: dict[str, Any] | None = None
    # -- 异步任务与退出生命周期 -------------------------------------------
    restore_task: asyncio.Task[None] | None = None
    conversation_task: asyncio.Task[None] | None = None
    session_action_task: asyncio.Task[None] | None = None
    package_task: asyncio.Task[None] | None = None
    shutdown_task: asyncio.Task[None] | None = None
    background_tasks: set[asyncio.Task[Any]] = field(default_factory=set)
    unsubscribe: Callable[[], None] | None = None
    shutdown_started: bool = False
    shutdown_complete: bool = False
    accepting_input: bool = True
