"""TUI 顶层协作者装配辅助。

把 ``TuiApp`` 各协作者与命令分派表的接线逻辑集中于此，避免 ``application.py``
随协作者数量膨胀。本模块只做依赖组装，不持有可变状态。
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from .app_state import TuiAppState
from .commands.coordinator import TuiCommandCoordinator
from .commands.interaction import TuiInteractionCoordinator
from .commands.parser import Command
from .lifecycle import TuiShutdownController
from .session.conversation import TuiConversationCoordinator
from .session.coordinator import TuiSessionCoordinator


@dataclass(frozen=True)
class TuiControllers:
    """``TuiApp`` 持有的顶层协作者集合。"""

    shutdown: TuiShutdownController
    conversation: TuiConversationCoordinator
    sessions: TuiSessionCoordinator
    commands: TuiCommandCoordinator
    interaction: TuiInteractionCoordinator


def build_command_handlers(
    commands: TuiCommandCoordinator,
    sessions: TuiSessionCoordinator,
    conversation: TuiConversationCoordinator,
) -> dict[str, Callable[[Command], None]]:
    """构造斜杠命令分派表（使用晚绑定 lambda 以便单测替换单个命令）。"""
    return {
        "help": lambda cmd: commands.cmd_help(cmd),
        "ask": lambda cmd: commands.cmd_ask(cmd),
        "plan": lambda cmd: commands.cmd_plan(cmd),
        "code": lambda cmd: commands.cmd_code(cmd),
        "mode": lambda cmd: commands.cmd_mode(cmd),
        "clear": lambda cmd: commands.cmd_clear(cmd),
        "status": lambda cmd: commands.cmd_status(cmd),
        "name": lambda cmd: sessions.cmd_name(cmd),
        "context": lambda cmd: commands.cmd_context(cmd),
        "context-window": lambda cmd: commands.cmd_context_window(cmd),
        "export": lambda cmd: commands.cmd_export(cmd),
        "undo": lambda cmd: commands.cmd_undo(cmd),
        "subagents": lambda cmd: commands.cmd_subagents(cmd),
        "tools": lambda cmd: commands.cmd_tools(cmd),
        "sessions": lambda cmd: sessions.cmd_sessions(cmd),
        "tree": lambda cmd: sessions.cmd_tree(cmd),
        "fork": lambda cmd: sessions.cmd_fork(cmd),
        "compact": lambda cmd: sessions.cmd_compact(cmd),
        "output": lambda cmd: sessions.cmd_output(cmd),
        "retry": lambda cmd: sessions.cmd_retry(cmd),
        "continue": lambda cmd: sessions.cmd_continue(cmd),
        "skills": lambda cmd: commands.cmd_skills(cmd),
        "mcp": lambda cmd: commands.cmd_mcp(cmd),
        "provider": lambda cmd: commands.cmd_provider(cmd),
        "login": lambda cmd: commands.cmd_login(cmd),
        "model": lambda cmd: commands.cmd_model(cmd),
        "effort": lambda cmd: commands.cmd_effort(cmd),
        "quit": lambda cmd: conversation.cmd_quit(cmd),
    }


def build_tui_controllers(
    state: TuiAppState,
    *,
    stop_runtime_activity: Callable[[], None],
    transcript_width: Callable[[], int],
    schedule_render: Callable[[], None],
    flush_render_now: Callable[[], None],
) -> TuiControllers:
    """实例化并连线 TUI 顶层协作者（单向依赖，无反向引用 ``TuiApp``）。"""
    shutdown = TuiShutdownController(
        state,
        stop_runtime_activity=stop_runtime_activity,
        transcript_width=transcript_width,
    )
    track_task: Callable[[asyncio.Task[Any]], asyncio.Task[Any]] = shutdown.track_task
    commands_ref: list[TuiCommandCoordinator] = []
    interaction_ref: list[TuiInteractionCoordinator] = []

    conversation = TuiConversationCoordinator(
        state,
        track_task=track_task,
        schedule_render=schedule_render,
        flush_render_now=flush_render_now,
        exit_app=shutdown.exit,
        end_login=lambda: commands_ref[0].end_login(),
    )
    sessions = TuiSessionCoordinator(
        state,
        track_task=track_task,
        schedule_render=schedule_render,
        run_conversation=conversation.run_conversation,
        open_inline_picker=lambda kind: interaction_ref[0].open_inline_picker(kind),
    )
    commands = TuiCommandCoordinator(
        state,
        track_task=track_task,
        schedule_render=schedule_render,
        transcript_width=transcript_width,
        refresh_skills=sessions.refresh_skills,
        run_conversation=conversation.run_conversation,
        open_inline_picker=lambda kind: interaction_ref[0].open_inline_picker(kind),
        picker_candidates=lambda name: interaction_ref[0].picker_candidates(name),
    )
    commands_ref.append(commands)
    interaction = TuiInteractionCoordinator(
        state,
        handlers=build_command_handlers(commands, sessions, conversation),
        schedule_render=schedule_render,
        run_conversation=conversation.run_conversation,
        begin_login=commands.begin_login,
        end_login=commands.end_login,
        apply_config=commands.apply_config,
        refresh_model_capabilities=commands.refresh_model_capabilities,
    )
    interaction_ref.append(interaction)
    return TuiControllers(
        shutdown=shutdown,
        conversation=conversation,
        sessions=sessions,
        commands=commands,
        interaction=interaction,
    )
