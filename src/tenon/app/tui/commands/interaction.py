"""TUI 的补全、picker、登录输入与输入解析协调器。"""

from __future__ import annotations

from collections.abc import Callable

from ..app_state import TuiAppState
from .dispatch import TuiCommandDispatcher
from .fuzzy import fuzzy_rank
from .parser import Command, Literal, UnknownCommand, parse
from .registry import _COMMANDS
from .suggestions import _MAX_SUGGESTIONS, _SUGGESTION_WINDOW, TuiSuggestionRenderer

__all__ = ["_SUGGESTION_WINDOW", "TuiInteractionCoordinator"]

_PICKER_HINTS = {
    "provider": "/provider <name>: 切换模型提供方",
    "model": "/model <model[:effort]>: 切换模型(支持内联思考强度)",
    "effort": "/effort <level>: 切换思考强度",
    "login": "/login <provider>: 配置该 provider 的 API key 并切换",
    "sessions": "暂无历史会话(输入 /sessions new 新建)",
}


class TuiInteractionCoordinator:
    """负责输入解析、模糊补全、内联选择器与登录密钥提交流程。"""

    def __init__(
        self,
        state: TuiAppState,
        *,
        handlers: dict[str, Callable[[Command], None]],
        schedule_render: Callable[[], None],
        run_conversation: Callable[..., None],
        begin_login: Callable[[str], None],
        end_login: Callable[[], None],
        apply_config: Callable[..., bool],
        refresh_model_capabilities: Callable[[str | None, str, str], None],
    ) -> None:
        self._state = state
        self._schedule_render = schedule_render
        self._run_conversation = run_conversation
        self._begin_login = begin_login
        self._end_login = end_login
        self._apply_config = apply_config
        self._refresh_model_capabilities = refresh_model_capabilities
        self.dispatcher = TuiCommandDispatcher(
            state,
            handlers=handlers,
            schedule_render=schedule_render,
        )
        self.suggestion_renderer = TuiSuggestionRenderer(
            state,
            current_picker_value=self.current_picker_value,
        )

    # -- 模糊补全 / 选择器(T-45)------------------------------------------

    def suggestion_context(self, text: str) -> tuple[str, list[str]] | None:
        """返回 (查询前缀, 候选列表):命令名补全或 /provider 等选择器候选。"""
        if self._state.login_pending is not None:
            return None
        if not text.startswith("/"):
            return None
        name, sep, rest = text[1:].partition(" ")
        if sep == "":
            # 无空格:命令名补全(name 可为空 = 裸 "/" 全量)。
            if name in _COMMANDS:
                return name, [name]
            candidates = list(_COMMANDS)
            # Keep the long-standing /mod → /model picker affordance while
            # retaining the explicit /mode command.
            if name == "mod":
                candidates = [candidate for candidate in candidates if candidate != "mode"]
            return name, candidates
        if name in ("provider", "model", "effort", "login", "skills", "sessions"):
            # 有空格:选择器候选(rest 可为空 = 全量候选)。
            return rest, self.picker_candidates(name)
        return None

    def picker_candidates(self, name: str) -> list[str]:
        """picker 值候选:model 按当前 provider 过滤(组合根注入 provider→模型表);
        login 与 provider 同表(候选 = 全部 provider);skills 为已加载技能名。"""
        state = self._state
        if name == "model":
            by_provider = state.candidates.get("model", {})
            return list(by_provider.get(state.provider, []))
        if name == "login":
            return list(state.candidates.get("login", []) or state.candidates.get("provider", []))
        if name == "skills":
            return [s.name for s in state.skills]
        if name == "sessions":
            # 会话选择器候选 = 会话 id(唯一、切换用;展示串经 _value_label)。
            return [ref.id for ref in state.manager.list()]
        return list(state.candidates.get(name, []))

    def render_suggestions(self) -> None:
        self.suggestion_renderer.render()

    def on_input_changed(self, text: str) -> None:
        state = self._state
        state.last_text = text
        if state.suppress_next_suggestions:
            # 确认填入引发的异步变更通知:收起浮层、跳过本次计算(D1)。
            state.suppress_next_suggestions = False
            state.suggestions = []
            state.backend.set_suggestions([])
            return
        ctx = self.suggestion_context(text)
        state.suggestion_kind = "command" if " " not in text else "value"
        if ctx is None:
            state.suggestions = []
            state.backend.set_suggestions([])
            return
        prefix, candidates = ctx
        if not candidates:
            state.suggestions = []
            state.backend.set_suggestions([])
            return
        ranked = fuzzy_rank(prefix, candidates)
        state.suggestions = [name for name, _ in ranked][:_MAX_SUGGESTIONS]
        state.suggestion_index = 0
        self.suggestion_renderer.render()

    def on_suggestion_navigate(self, delta: int) -> None:
        state = self._state
        if not state.suggestions:
            return
        state.suggestion_index = (state.suggestion_index + delta) % len(state.suggestions)
        self.suggestion_renderer.render()

    def on_suggestion_confirm(self) -> None:
        state = self._state
        if not state.suggestions:
            return
        name = state.suggestions[state.suggestion_index]
        typed = state.last_text[1:].partition(" ")[0]
        state.suggestions = []
        state.backend.set_suggestions([])
        # 已输完整命令名(候选与输入一致)时直接执行:否则填入同名文本会让补全浮层
        # 重新激活,Enter 被反复消费为补全确认,无参命令永远无法提交。
        if state.suggestion_kind == "command" and typed == name:
            state.suppress_next_suggestions = True
            state.backend.set_input_text("")
            if _COMMANDS[name].picker:
                self.open_inline_picker(name)
            else:
                self.dispatcher.dispatch(Command(name, ()))
            self._schedule_render()
            return
        # picker 命令的命令名确认 → 进入内联选择(输入框填 "/kind " 弹候选浮层)。
        if state.suggestion_kind == "command" and _COMMANDS[name].picker:
            self.open_inline_picker(name)
            return
        # picker 命令的候选值确认 → 直接生效(不填回输入框)。
        cmd_name = state.last_text[1:].partition(" ")[0]
        spec = _COMMANDS.get(cmd_name)
        if state.suggestion_kind == "value" and spec is not None and spec.picker:
            state.suppress_next_suggestions = True
            state.backend.set_input_text("")
            if cmd_name == "login":
                # /login:选中 provider 即进入密钥输入态(不是配置切换)。
                self._begin_login(name)
            elif cmd_name == "sessions":
                # /sessions 值确认:切换到所选会话(订阅跟随既有,切换无感)。
                self.dispatcher.dispatch(Command("sessions", (name,)))
            elif self._apply_config(**self._picker_apply_kwargs(cmd_name, name)):
                if cmd_name == "provider":
                    state.provider = name
            self._schedule_render()
            return
        if state.suggestion_kind == "value" and cmd_name == "skills":
            # /skills 值候选确认:填入 "/skills <name>",再次 Enter 即加载。
            state.suppress_next_suggestions = True
            state.backend.set_input_text(f"/skills {name}")
            return
        # 置位后再填入:set_input_text 引发的异步变更通知将被抑制,浮层不重弹(D1)。
        state.suppress_next_suggestions = True
        state.backend.set_input_text(f"/{name}")

    # -- 内联选择(/provider /model /effort)--------------------------------

    def open_inline_picker(self, kind: str) -> None:
        """无参 picker 命令 → 输入框填 ``/kind `` 弹候选浮层。"""
        state = self._state
        if not self.picker_candidates(kind):
            state.model.append_info(_PICKER_HINTS[kind])
            self._schedule_render()
            return
        if kind == "login" and state.save_key is None:
            state.model.append_info("当前环境不支持保存密钥(未注入密钥保存器)")
            self._schedule_render()
            return
        if kind != "login" and kind != "sessions" and state.rebuild_ports is None:
            # sessions 是会话切换选择器,不依赖端口重建器(仅需会话存储)。
            state.model.append_info(_PICKER_HINTS[kind])
            self._schedule_render()
            return
        state.backend.set_input_text(f"/{kind} ")

    def _picker_apply_kwargs(self, kind: str, value: str) -> dict[str, str | None]:
        """值确认的热切换参数:model/effort 锁定当前 provider(候选按 provider 分表)。"""
        if kind == "provider":
            return {"provider": value}
        return {"provider": self._state.provider or None, kind: value}

    def current_picker_value(self) -> str:
        """值语境当前生效值(浮层 ✓ 标记):按输入中的命令名取状态栏/装配记录。"""
        state = self._state
        cmd_name = state.last_text[1:].partition(" ")[0]
        if cmd_name == "model":
            return state.model.status.model
        if cmd_name == "effort":
            return state.model.status.effort
        if cmd_name == "provider":
            return state.provider
        return ""

    # -- 输入 / 打断 / 退出 ------------------------------------------------

    def submit(self, text: str) -> None:
        """输入框提交:先经命令解析——命令就地执行,字面量发起对话。"""
        state = self._state
        if not state.accepting_input:
            return
        raw_text = text
        text = text.strip()
        if not text:
            return
        if state.model.running or state.task_active:
            # Keep the composer draft intact so a user can submit it after the
            # current run finishes, while making the reason actionable.
            state.backend.set_input_text(text)
            state.model.append_info("当前任务仍在运行，请等待或按 Esc 取消")
            self._schedule_render()
            return
        if state.login_pending is not None:
            self._submit_login_key(text)
            return
        # Preserve command-only whitespace to distinguish ``/name`` from ``/name   ``.
        command_text = raw_text.lstrip() if raw_text.lstrip().startswith("/") else text
        parsed = parse(command_text, _COMMANDS)
        if isinstance(parsed, Literal):
            self._run_conversation(parsed.text, mode=state.task_mode)
        elif isinstance(parsed, UnknownCommand):
            state.model.append_info(f"未知命令: /{parsed.name}(输入 /help 查看可用命令)")
            self._schedule_render()
        else:
            self.dispatcher.dispatch(parsed)

    def _submit_login_key(self, key: str) -> None:
        """登录态提交:经组合根注入的保存器写 .env + 热切换;空值提示停留。"""
        state = self._state
        provider = state.login_pending
        if provider is None:  # 理论不可达:submit 已按登录态分派
            return
        if not key:
            state.model.append_info("密钥不能为空")
            self._schedule_render()
            return
        if state.save_key is None:
            self._end_login()
            state.model.append_info("当前环境不支持保存密钥(未注入密钥保存器)")
            self._schedule_render()
            return
        try:
            new_model, new_effort = state.save_key(provider, key)
        except ValueError as exc:
            self._end_login()
            state.model.append_info(str(exc))
            self._schedule_render()
            return
        except OSError as exc:
            self._end_login()
            state.model.append_info(f"保存失败:{exc}")
            self._schedule_render()
            return
        self._end_login()
        state.model.status.model = new_model
        state.model.status.effort = new_effort
        self._refresh_model_capabilities(provider, new_model, new_effort)
        state.provider = provider
        state.configured_providers.add(provider)
        state.model.append_info(f"已保存 {provider.upper()}_API_KEY 并切换到 {provider}")
        self._schedule_render()
