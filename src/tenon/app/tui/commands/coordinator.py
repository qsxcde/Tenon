"""TUI 通用命令分派与配置切换协作者。"""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import Callable
from typing import Any

from tenon.app.tasks.modes import TaskMode

from ..app_state import TuiAppState
from .admin import TuiAdminCommandCoordinator
from .parser import Command, help_text
from .registry import _COMMANDS
from .skills import TuiSkillCommandCoordinator
from .status import TuiStatusCommandCoordinator


class TuiCommandCoordinator:
    """分派非会话命令；状态、技能和维护命令由显式持有的协作者处理。"""

    def __init__(
        self,
        state: TuiAppState,
        *,
        track_task: Callable[[asyncio.Task[Any]], asyncio.Task[Any]],
        schedule_render: Callable[[], None],
        transcript_width: Callable[[], int],
        refresh_skills: Callable[[], None],
        run_conversation: Callable[..., None],
        open_inline_picker: Callable[[str], None],
        picker_candidates: Callable[[str], list[str]],
    ) -> None:
        self._state = state
        self._track_task = track_task
        self._schedule_render = schedule_render
        self._refresh_skills = refresh_skills
        self._run_conversation = run_conversation
        self._open_inline_picker = open_inline_picker
        self._picker_candidates = picker_candidates
        self.status = TuiStatusCommandCoordinator(state)
        self.skills = TuiSkillCommandCoordinator(
            state,
            track_task=track_task,
            schedule_render=schedule_render,
            refresh_skills=refresh_skills,
            transcript_width=transcript_width,
        )
        self.admin = TuiAdminCommandCoordinator(
            state,
            track_task=track_task,
            schedule_render=schedule_render,
            transcript_width=transcript_width,
            refresh_model_capabilities=self.refresh_model_capabilities,
        )

    def cmd_help(self, cmd: Command) -> None:
        self._state.model.append_info(help_text(_COMMANDS))

    def cmd_ask(self, cmd: Command) -> None:
        self._run_with_explicit_mode(cmd, TaskMode.ASK)

    def cmd_plan(self, cmd: Command) -> None:
        self._run_with_explicit_mode(cmd, TaskMode.PLAN)

    def cmd_code(self, cmd: Command) -> None:
        self._run_with_explicit_mode(cmd, TaskMode.CODE)

    def _run_with_explicit_mode(self, cmd: Command, mode: TaskMode) -> None:
        if not cmd.args:
            self._state.model.append_info(f"用法: /{mode.value} <消息>")
            return
        self._run_conversation(" ".join(cmd.args), mode=mode)

    def cmd_mode(self, cmd: Command) -> None:
        state = self._state
        if not cmd.args:
            state.model.append_info(f"当前模式: {state.task_mode.value}")
            return
        try:
            state.task_mode = TaskMode(cmd.args[0].lower())
        except ValueError:
            state.model.append_info("未知模式；可选 ask、plan、code、auto")
            return
        state.model.status.mode = state.task_mode.value
        state.model.append_info(f"已切换到 {state.task_mode.value} 模式")

    def cmd_clear(self, cmd: Command) -> None:
        self._state.model.transcript.clear()

    def cmd_status(self, cmd: Command) -> None:
        self.status.cmd_status(cmd)

    def cmd_context(self, cmd: Command) -> None:
        self.status.cmd_context(cmd)

    def cmd_skills(self, cmd: Command) -> None:
        self.skills.cmd_skills(cmd)

    def cmd_undo(self, cmd: Command) -> None:
        self.admin.cmd_undo(cmd)

    def cmd_export(self, cmd: Command) -> None:
        self.admin.cmd_export(cmd)

    def cmd_subagents(self, cmd: Command) -> None:
        self.admin.cmd_subagents(cmd)

    def cmd_context_window(self, cmd: Command) -> None:
        self.admin.cmd_context_window(cmd)

    def reload_mcp(self) -> None:
        self.admin.reload_mcp()

    def cmd_mcp(self, cmd: Command) -> None:
        state = self._state
        if cmd.args and cmd.args[0] in {"reload", "reconnect"}:
            self.reload_mcp()
            return
        grouped: dict[str, list[str]] = {}
        for tool in state.manager.tools:
            name = getattr(tool, "name", "")
            if name.startswith("mcp__"):
                _, server, tool_name = (*name.split("__", 2), "?")[:3]
                grouped.setdefault(server, []).append(tool_name)
        if not grouped and not state.mcp_diagnostics:
            state.model.append_info("MCP: (未配置 server)")
            return
        lines = ["MCP server:"]
        lines.extend(
            f"  {server}: {', '.join(sorted(tools))}" for server, tools in sorted(grouped.items())
        )
        if not grouped:
            lines.append("  (无已连接 server)")
        if state.mcp_diagnostics:
            lines.extend(["诊断:", *(f"  {message}" for message in state.mcp_diagnostics)])
        state.model.append_info("\n".join(lines))

    def cmd_tools(self, cmd: Command) -> None:
        names = [getattr(tool, "name", "") for tool in self._state.manager.tools]
        self._state.model.append_info(
            "可用工具: " + ", ".join(name for name in names if name)
            if any(names)
            else "可用工具: (无)"
        )

    def cmd_provider(self, cmd: Command) -> None:
        self._select_or_apply_config(cmd, "provider")

    def cmd_model(self, cmd: Command) -> None:
        self._select_or_apply_config(cmd, "model")

    def cmd_effort(self, cmd: Command) -> None:
        self._select_or_apply_config(cmd, "effort")

    def _select_or_apply_config(self, cmd: Command, field: str) -> None:
        if not cmd.args:
            self._open_inline_picker(field)
            return
        self.apply_config(**{field: cmd.args[0]})

    def cmd_login(self, cmd: Command) -> None:
        if not cmd.args:
            self._open_inline_picker("login")
            return
        provider = cmd.args[0]
        if provider not in self._picker_candidates("login"):
            self._state.model.append_info(f"未知 provider: {provider}")
            return
        self.begin_login(provider)

    def begin_login(self, provider: str) -> None:
        state = self._state
        if provider == "fake":
            state.model.append_info("fake 无需密钥")
            self._schedule_render()
            return
        state.login_pending, state.suggestions = provider, []
        state.backend.set_suggestions([])
        state.backend.set_input_mask(True)
        state.backend.set_input_placeholder(
            f"输入 {provider.upper()}_API_KEY,Enter 保存 / Esc 取消"
        )
        state.model.append_info(f"/login {provider}:请输入 API key(输入将隐藏)")
        self._schedule_render()

    def end_login(self) -> None:
        self._state.login_pending = None
        self._state.backend.set_input_mask(False)

    def apply_config(
        self, *, provider: str | None = None, model: str | None = None, effort: str | None = None
    ) -> bool:
        state = self._state
        if state.rebuild_ports is None:
            state.model.append_info("当前环境不支持热切换(未注入端口重建器)")
            return False
        try:
            state.pending_provider = provider if provider is not None else state.provider
            result = (state.rebuild_ports_async or state.rebuild_ports)(provider, model, effort)
            if inspect.isawaitable(result):
                self._track_task(
                    asyncio.get_running_loop().create_task(self._finish_async_config(result))
                )
                if state.model.running:
                    # 空闲时切换几乎瞬时完成,只在确实需要等旧回合收尾时提示。
                    state.model.append_info("正在等待当前运行收尾并切换配置...")
                self._schedule_render()
                return True
            new_model, new_effort = result
        except ValueError as exc:
            state.model.append_info(str(exc))
            return False
        self.finish_config(new_model, new_effort)
        return True

    async def _finish_async_config(self, result: Any) -> None:
        try:
            self.finish_config(*(await result))
        except ValueError as exc:
            self._state.model.append_info(str(exc))
        self._schedule_render()

    def finish_config(self, model: str, effort: str) -> None:
        state = self._state
        state.model.status.model, state.model.status.effort = model, effort
        state.provider = state.pending_provider or state.provider
        self.refresh_model_capabilities(state.provider, model, effort)
        self._refresh_skills()
        state.model.append_info("已切换配置")

    def refresh_model_capabilities(self, provider: str | None, model: str, effort: str) -> None:
        resolver = self._state.resolve_model_capabilities
        if callable(resolver):
            self._state.model.status.model_capabilities = resolver(provider, model, effort)
