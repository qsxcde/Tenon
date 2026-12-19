"""app/tui/application.py:TuiApp——装配协调器、注册 backend 回调并管理顶层生命周期。

具体输入、命令、会话、任务和渲染职责由显式持有的协作者承接；本模块只保留
``TuiBackend`` 回调注册、事件桥接和顶层委托门面。

分层约束:本模块可 import session/core/backend,禁止 import 具体引擎。
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

from tenon.app.skills.models import Skill
from tenon.core.contracts.events import AgentEvent, EventType

from .app_state import TuiAppState
from .commands.interaction import (
    _SUGGESTION_WINDOW as _SUGGESTION_WINDOW,
)
from .ports.admin import TuiAdminPort
from .ports.backend import TuiBackend
from .presentation.blocks import SubagentBlock, ToolCallBlock, ToolGroupBlock
from .presentation.status import FooterInfo
from .rendering.coordinator import TuiEventBuffer, TuiRenderCoordinator
from .state.model import TuiModel
from .wiring import build_tui_controllers

#: 退出文档的兜底宽度(视口尺寸不可用时)。
_DEFAULT_EXIT_WIDTH = 120


class TuiApp:
    """把会话事件流驱动成组件渲染 + 输入/打断/退出的视图逻辑。"""

    @property
    def _activity_task(self) -> asyncio.Task[None] | None:
        """提供给测试和内部观测的活动任务视图。"""
        return self._render_coordinator.activity_task

    @property
    def _candidates(self) -> dict[str, Any]:
        return self._state.candidates

    @_candidates.setter
    def _candidates(self, value: dict[str, Any]) -> None:
        self._state.candidates = value

    def __init__(
        self,
        manager: Any,
        backend: TuiBackend,
        footer: FooterInfo | None = None,
        rebuild_ports: Any = None,
        rebuild_ports_async: Any = None,
        candidates: dict[str, Any] | None = None,
        agents_sources: list[str] | None = None,
        skills: tuple[list[Skill], list[str]] | None = None,
        mcp_diagnostics: list[str] | None = None,
        save_key: Any = None,
        configured_providers: set[str] | None = None,
        refresh_skills: Callable[[], tuple[list[Skill], list[str]]] | None = None,
        package_action: Callable[[str, tuple[str, ...]], str] | None = None,
        close_runtime: Callable[[], Any] | None = None,
        resolve_model_capabilities: Callable[[str | None, str | None, str | None], Any]
        | None = None,
        admin: TuiAdminPort | None = None,
    ) -> None:
        """初始化 TUI 共享状态、协作者和组合根注入的适配器。"""
        self.model = TuiModel()
        self.model.status.apply_footer(footer)
        self._manager = manager
        self._backend = backend
        self._rebuild_ports = rebuild_ports
        self._rebuild_ports_async = rebuild_ports_async
        self._save_key = save_key
        self._configured_providers = set(configured_providers or [])
        skill_list = list(skills[0]) if skills else []
        self._event_buffer = TuiEventBuffer(self._apply_event)
        self._render_coordinator = TuiRenderCoordinator(
            self.model,
            backend,
            sync_status=lambda: self._sessions.sync_context_status(),
            before_render=self._event_buffer_flush,
        )
        self._state = TuiAppState(
            model=self.model,
            manager=manager,
            backend=backend,
            event_buffer=self._event_buffer,
            render_coordinator=self._render_coordinator,
            rebuild_ports=rebuild_ports,
            rebuild_ports_async=rebuild_ports_async,
            candidates=candidates or {},
            agents_sources=agents_sources or [],
            skills=skill_list,
            skill_diagnostics=list(skills[1]) if skills else [],
            skills_by_name={skill.name: skill for skill in skill_list},
            mcp_diagnostics=list(mcp_diagnostics or []),
            save_key=save_key,
            configured_providers=self._configured_providers,
            refresh_skills_callback=refresh_skills,
            package_action=package_action,
            close_runtime=close_runtime,
            resolve_model_capabilities=resolve_model_capabilities,
            admin=admin,
            provider=footer.provider if footer is not None else "",
        )
        controllers = build_tui_controllers(
            self._state,
            stop_runtime_activity=self._stop_runtime_activity,
            transcript_width=self._transcript_width,
            schedule_render=lambda: self._schedule_render(),
            flush_render_now=lambda: self._flush_render_now(),
        )
        self._shutdown = controllers.shutdown
        self._conversation = controllers.conversation
        self._sessions = controllers.sessions
        self._commands = controllers.commands
        self._interaction = controllers.interaction
        self._hydrate_current_session()
        self._sessions.sync_context_status()
        self._state.unsubscribe = self._manager.subscribe(self._on_event)

    # -- 生命周期 ----------------------------------------------------------
    def start(self) -> None:
        """注册后端回调并进入事件循环(阻塞直到退出)。"""
        self._backend.on_submit(self._submit)
        self._backend.on_interrupt(self._interrupt)
        self._backend.on_quit(self._quit)
        self._backend.on_resize(self._render_coordinator.resize_debouncer.notify)
        self._backend.on_click(self._click)
        self._backend.on_input_changed(self._on_input_changed)
        self._backend.on_suggestion_navigate(self._on_suggestion_navigate)
        self._backend.on_suggestion_confirm(self._on_suggestion_confirm)
        self._backend.on_scroll(self._on_scroll)
        self._backend.on_confirmation_response(self._on_confirmation_response)
        self._backend.run()

    async def shutdown(self) -> None:
        """Stop TUI work, release runtime ownership, then leave the backend."""
        await self._shutdown.shutdown()

    def _click(self, row: int) -> None:
        """点击 transcript 某行:若命中工具块则切换折叠(design D4)。"""
        block = self.model.transcript.block_at(row)
        if isinstance(block, (ToolCallBlock, ToolGroupBlock, SubagentBlock)):
            block.toggle_expand()
            self._schedule_render()

    def _on_scroll(self, delta: int) -> None:
        """滚动输入(滚轮/PageUp/PageDown)→ transcript 视口移动(design T-47)。"""
        self.model.transcript.scroll(delta)
        self._schedule_render()

    # -- 事件 → 渲染 -------------------------------------------------------
    def _event_buffer_flush(self) -> None:
        self._event_buffer.flush()

    def _apply_event(self, event: AgentEvent) -> None:
        ev_type = getattr(event, "type", None)
        if ev_type == EventType.CONFIRMATION_REQUESTED:
            self._show_confirmation(dict(event.payload or {}))
        elif ev_type in (EventType.TURN_END, EventType.RUN_CANCELLED, EventType.ERROR):
            if self._state.pending_confirmation is not None:
                self._clear_confirmation()
        self.model.apply(event)
        self._sync_activity_timer()
        self._render_coordinator.sync_status_timer()

    def _on_event(self, event: Any) -> None:
        if self._state.shutdown_complete or self._state.shutdown_started:
            return
        if getattr(event, "type", None) in {
            EventType.TEXT_DELTA,
            EventType.AGENT_MESSAGE,
            EventType.TOOL_CALL,
            EventType.CONFIRMATION_REQUESTED,
            EventType.TURN_END,
            EventType.ERROR,
            EventType.RUN_CANCELLED,
        }:
            self._stop_activity_timer()
        self._event_buffer.push(event)
        self._schedule_render()

    def _stop_runtime_activity(self) -> None:
        self._stop_activity_timer()
        self._render_coordinator.stop_status_timer()
        self._render_coordinator.cancel_pending_render()
        self._clear_confirmation()

    def _sync_activity_timer(self) -> None:
        self._render_coordinator.sync_activity_timer()

    def _stop_activity_timer(self) -> None:
        self._render_coordinator.stop_activity_timer()

    def _schedule_render(self) -> None:
        self._render_coordinator.schedule_render()

    def _flush_render(self) -> None:
        self._render_coordinator.flush_render()

    def _flush_render_now(self) -> None:
        self._render_coordinator.flush_render_now()

    def _transcript_width(self) -> int:
        width, _ = self._backend.transcript_size()
        return width or _DEFAULT_EXIT_WIDTH

    def _submit(self, text: str) -> None:
        self._interaction.submit(text)

    def _interrupt(self) -> None:
        self._conversation.interrupt()

    def _quit(self) -> None:
        self._conversation.quit()

    def _on_input_changed(self, text: str) -> None:
        self._interaction.on_input_changed(text)

    def _on_suggestion_navigate(self, delta: int) -> None:
        self._interaction.on_suggestion_navigate(delta)

    def _on_suggestion_confirm(self) -> None:
        self._interaction.on_suggestion_confirm()

    def _render_suggestions(self) -> None:
        self._interaction.render_suggestions()

    def _on_confirmation_response(self, approved: bool) -> None:
        self._conversation.on_confirmation_response(approved)

    def _show_confirmation(self, payload: dict[str, Any]) -> None:
        self._conversation.show_confirmation(payload)

    def _clear_confirmation(self) -> None:
        self._conversation.clear_confirmation()

    def _apply_config(
        self,
        *,
        provider: str | None = None,
        model: str | None = None,
        effort: str | None = None,
    ) -> bool:
        return self._commands.apply_config(provider=provider, model=model, effort=effort)

    def _finish_config(self, model: str, effort: str) -> None:
        self._commands.finish_config(model, effort)

    def _hydrate_current_session(self) -> None:
        self._sessions.hydrate_current_session()

    async def _restore_large_session(self, session: Any) -> None:
        await self._sessions.restore_large_session(session)

    def _schedule_session_action(self, method_name: str, message: Any, *args: Any) -> bool:
        return self._sessions.schedule_session_action(method_name, message, *args)

    async def _run_compact(self, session: Any) -> None:
        await self._sessions.run_compact(session)

    async def _run_retry(self, session: Any) -> None:
        await self._sessions.run_retry(session)
