"""TUI 组合根：装配会话管理、Package、登录和模型热切换。"""

from __future__ import annotations

from typing import Any

from tenon.core.context.preflight import ContextPreflightConfig
from tenon.tools.shared import ToolResourceLimits

from ..prompts import _workspace, agents_sources, skills_view
from ..runtime.extensions import RuntimeExtensions
from ..runtime.factory import close_runtime_for_config
from .candidates import (
    configured_providers,
    resolve_candidates,
    resolve_footer_info,
)
from .config import TuiConfigController


class TuiAssembler:
    """持有 TUI 装配状态，并提供视图所需的组合根回调。"""

    def __init__(
        self,
        cfg: Any = None,
        *,
        backend: Any = None,
        registry: Any = None,
        store: Any = None,
        reasoning_effort: str | None = None,
        provider: str | None = None,
        model: str | None = None,
        uncertain_budget_policy: str = "allow",
        context_preflight: ContextPreflightConfig | None = None,
        extensions: RuntimeExtensions | None = None,
        resource_limits: ToolResourceLimits | None = None,
        continue_recent: bool = False,
    ) -> None:
        from tenon.ai.catalog.registry import ModelRegistry
        from tenon.ai.catalog.store import ModelStore
        from tenon.app import config as app_config
        from tenon.app.config import CONFIG_DIR
        from tenon.app.skills.packages.manager import PackageManager

        self.cfg = cfg
        self.backend = backend
        self.registry = registry or ModelRegistry(ModelStore(app_config.CONFIG_MODELS_FILE))
        self.store = store
        self.reasoning_effort = reasoning_effort
        self.provider = provider
        self.model = model
        self.uncertain_budget_policy = uncertain_budget_policy
        self.context_preflight = context_preflight
        self.extensions = extensions
        self.resource_limits = resource_limits
        self.mcp_diagnostics: list[str] = []
        self.package_manager = PackageManager(CONFIG_DIR, _workspace(cfg))
        self.continue_recent = continue_recent
        self._config_controller = TuiConfigController(
            cfg=self.cfg,
            registry=self.registry,
            store=self.store,
            reasoning_effort=self.reasoning_effort,
            provider=self.provider,
            model=self.model,
            uncertain_budget_policy=self.uncertain_budget_policy,
            context_preflight=self.context_preflight,
            extensions=self.extensions,
            resource_limits=self.resource_limits,
            mcp_diagnostics=self.mcp_diagnostics,
            refresh_skills=self.refresh_skills,
        )

    @property
    def manager(self) -> Any:
        return self._config_controller.manager

    @manager.setter
    def manager(self, value: Any) -> None:
        self._config_controller.manager = value

    def rebuild_config(
        self,
        new_provider: str | None = None,
        new_model: str | None = None,
        new_effort: str | None = None,
    ) -> tuple[str, str]:
        return self._config_controller.rebuild_config(new_provider, new_model, new_effort)

    async def rebuild_config_async(
        self,
        new_provider: str | None = None,
        new_model: str | None = None,
        new_effort: str | None = None,
    ) -> tuple[str, str]:
        return await self._config_controller.rebuild_config_async(
            new_provider, new_model, new_effort
        )

    def save_key(self, provider: str, key: str) -> tuple[str, str]:
        from tenon.app import config as app_config

        app_config.write_env_key(provider, key, app_config.CONFIG_ENV_FILE)
        return self.rebuild_config(new_provider=provider)

    async def reload_runtime_async(self) -> tuple[str, str]:
        return await self.rebuild_config_async(None, None, None)

    async def set_context_window(self, tokens: int) -> tuple[int, str]:
        provider, model_id = self._config_controller.active_selection()
        if not provider:
            raise ValueError("无法确定当前 provider,请先用 /provider 选择")
        self._config_controller._write_context_window(provider, model_id, tokens)
        await self.rebuild_config_async(provider, model_id, self.reasoning_effort)
        from ..model.budget import resolve_context_budget_metadata

        budget = resolve_context_budget_metadata(
            self._config_controller.registry, self.cfg, provider, model_id
        )
        return budget.context_window, budget.window_source

    def refresh_skills(self) -> tuple[list[Any], list[str]]:
        """重读 Skill Registry，供 TUI 生命周期刷新。"""
        return skills_view(self.cfg)

    def package_action(self, action: str, args: tuple[str, ...]) -> str:
        """处理 TUI `/skills` Package 子命令。"""
        scope = "project" if "--project" in args else "user"
        values = tuple(value for value in args if value != "--project")
        if action in {"install", "update"}:
            if len(values) != 1:
                noun = "git-url|目录" if action == "install" else "package-id"
                raise ValueError(f"用法: /skills {action} <{noun}> [--project]")
            method = getattr(self.package_manager, action)
            record = method(values[0], scope=scope)
            verb = "安装" if action == "install" else "更新"
            return (
                f"已{verb} Package {record.package_id}@{record.version or 'unversioned'} ({scope})"
            )
        if action == "remove":
            if len(values) != 1:
                raise ValueError("用法: /skills remove <package-id> [--project]")
            self.package_manager.remove(values[0], scope=scope)
            return f"已删除 Package {values[0]} ({scope})"
        if action == "reload":
            self.package_manager.reload()
            self.rebuild_config()
            return f"已重新加载 Package Registry 与 Adapter ({scope})"
        if action == "list":
            list_scope = scope if "--project" in args else None
            records = self.package_manager.list(scope=list_scope)
            diagnostics = self.package_manager.diagnostics(scope=list_scope)
            lines = ["Package:"] if records else ["Package: (无)"]
            for record in records:
                count = sum(1 for path in record.skills_dir.rglob("SKILL.md") if path.is_file())
                revision = record.revision or record.version or "unversioned"
                lines.append(
                    f"  {record.package_id}@{revision} · {record.scope} · "
                    f"{count} skills · {record.status}"
                )
            if diagnostics:
                lines.append("诊断:")
                lines.extend(f"  {item.code}: {item.message}" for item in diagnostics)
            return "\n".join(lines)
        raise ValueError(f"未知 Package 操作: {action}")

    def build(self) -> Any:
        """创建 TuiApp；``continue_recent`` 时恢复最近会话，否则新建。"""
        from tenon.app import config as app_config
        from tenon.app.tui.adapters.textual.backend import TextualBackend
        from tenon.app.tui.application import TuiApp

        from .admin import TuiAdminService

        manager = self._config_controller.build_manager()
        if self.continue_recent:
            manager.continue_recent()
        else:
            manager.create()
        self.backend = self.backend or TextualBackend()
        footer = resolve_footer_info(
            self.cfg, self.provider, self.model, self.reasoning_effort, self.registry
        )
        admin = TuiAdminService(
            checkpoints_root=app_config.checkpoints_dir,
            reload_runtime=self.reload_runtime_async,
            subagent_runner=self._config_controller.ensure_subagent_runner,
            set_context_window=self.set_context_window,
            max_concurrency=lambda: getattr(self.cfg, "subagent_max_concurrency", 1),
        )
        return TuiApp(
            manager,
            self.backend,
            footer=footer,
            rebuild_ports=self.rebuild_config,
            rebuild_ports_async=self.rebuild_config_async,
            candidates=resolve_candidates(self.cfg, self.registry),
            agents_sources=agents_sources(self.cfg),
            skills=self.refresh_skills(),
            refresh_skills=self.refresh_skills,
            package_action=self.package_action,
            mcp_diagnostics=self.mcp_diagnostics,
            save_key=self.save_key,
            configured_providers=configured_providers(),
            close_runtime=lambda: close_runtime_for_config(manager._config),
            resolve_model_capabilities=self.resolve_model_capabilities,
            admin=admin,
        )

    def resolve_model_capabilities(
        self, provider: str | None, model: str | None, effort: str | None
    ) -> Any:
        """Resolve the immutable capability view for a newly selected model."""
        del effort
        from ..model.factory import resolve_model_capabilities

        return resolve_model_capabilities(self.registry, self.cfg, provider, model)


def create_tui_app(
    cfg: Any = None,
    *,
    backend: Any = None,
    registry: Any = None,
    store: Any = None,
    reasoning_effort: str | None = None,
    provider: str | None = None,
    model: str | None = None,
    uncertain_budget_policy: str = "allow",
    context_preflight: ContextPreflightConfig | None = None,
    extensions: RuntimeExtensions | None = None,
    resource_limits: ToolResourceLimits | None = None,
    continue_recent: bool = False,
) -> Any:
    """创建 TUI 应用，具体状态由 ``TuiAssembler`` 持有。"""
    return TuiAssembler(
        cfg,
        backend=backend,
        registry=registry,
        store=store,
        reasoning_effort=reasoning_effort,
        provider=provider,
        model=model,
        uncertain_budget_policy=uncertain_budget_policy,
        context_preflight=context_preflight,
        extensions=extensions,
        resource_limits=resource_limits,
        continue_recent=continue_recent,
    ).build()
