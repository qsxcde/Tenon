"""TUI 组合根的模型配置和 SessionManager 生命周期协作者。"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from tenon.core.context.preflight import ContextPreflightConfig
from tenon.tools.shared import ToolResourceLimits

from ..model import selection as model_selection
from ..model.factory import _resolve_context_window, _resolve_model_effort
from ..runtime.extensions import RuntimeExtensions
from ..runtime.factory import (
    _LazyConfig,
    _LazySummarizer,
    close_runtime_for_config,
    close_runtime_for_config_async,
    create_agent_config,
    policy_for_config,
)
from ..session.factory import create_agent_session, create_session_manager
from .context_window import write_context_window

# 热切换等待上限:超过后中止切换并提示,避免被不可取消的工具永久阻塞。
_HALT_TIMEOUT_SECONDS = 10.0


class TuiConfigController:
    """持有 TUI 配置装配、模型热切换与 SessionManager 生命周期逻辑。"""

    def __init__(
        self,
        *,
        cfg: Any,
        registry: Any,
        store: Any,
        reasoning_effort: str | None,
        provider: str | None,
        model: str | None,
        uncertain_budget_policy: str,
        context_preflight: ContextPreflightConfig | None,
        extensions: RuntimeExtensions | None,
        resource_limits: ToolResourceLimits | None,
        mcp_diagnostics: list[str],
        refresh_skills: Callable[[], tuple[list[Any], list[str]]],
    ) -> None:
        self.cfg = cfg
        self.registry = registry
        self.store = store
        self.reasoning_effort = reasoning_effort
        self.provider = provider
        self.model = model
        self.uncertain_budget_policy = uncertain_budget_policy
        self.context_preflight = context_preflight
        self.extensions = extensions
        self.resource_limits = resource_limits
        self.mcp_diagnostics = mcp_diagnostics
        self.refresh_skills = refresh_skills
        self.manager: Any = None
        self.subagent_runner: Any = None

    def ensure_subagent_runner(self) -> Any:
        if self.subagent_runner is None:
            from ..subagent.factory import create_subagent_runner

            self.subagent_runner = create_subagent_runner(
                self.create_child_session,
                max_concurrency=getattr(self.cfg, "subagent_max_concurrency", 1),
            )
        return self.subagent_runner

    def create_child_session(self, request: Any) -> Any:
        from ..subagent.profiles import allowed_tool_names_for, prompt_for

        return create_agent_session(
            self.cfg,
            registry=self.registry,
            store=None,
            reasoning_effort=self.reasoning_effort,
            provider=self.provider,
            model=self.model,
            approval_mode="interactive",
            uncertain_budget_policy=self.uncertain_budget_policy,
            context_preflight=self.context_preflight,
            extensions=self.extensions,
            resource_limits=self.resource_limits,
            enable_subagents=False,
            allowed_tool_names=allowed_tool_names_for(request.profile),
            system_prompt_suffix=prompt_for(request.profile),
        )

    def build_summarizer(self) -> Any:
        from ..model.factory import LlmSummarizer

        return LlmSummarizer(
            model_selection.create_llm(
                cfg=self.cfg,
                registry=self.registry,
                reasoning_effort=self.reasoning_effort,
                provider=self.provider,
                model=self.model,
            )
        )

    def _create_config(
        self,
        *,
        provider: str | None,
        model: str | None,
        effort: str | None,
        mcp_diagnostics: list[str] | None = None,
    ) -> Any:
        extra: dict[str, Any] = {}
        if mcp_diagnostics is not None:
            extra["mcp_diagnostics"] = mcp_diagnostics
        return create_agent_config(
            self.cfg,
            registry=self.registry,
            reasoning_effort=effort,
            provider=provider,
            model=model,
            approval_mode="interactive",
            uncertain_budget_policy=self.uncertain_budget_policy,
            context_preflight=self.context_preflight,
            extensions=self.extensions,
            resource_limits=self.resource_limits,
            subagent_runner=self.ensure_subagent_runner(),
            **extra,
        )

    def _build_config(self) -> Any:
        return self._create_config(
            provider=self.provider,
            model=self.model,
            effort=self.reasoning_effort,
            mcp_diagnostics=self.mcp_diagnostics,
        )

    def restore_session_config(self, ref: Any) -> Any:
        """根据持久化会话头重建模型和工具端口。"""
        provider = self.target_provider(ref.model, None) or self.provider
        return self._create_config(
            provider=provider,
            model=ref.model,
            effort=ref.effort or self.reasoning_effort,
            mcp_diagnostics=self.mcp_diagnostics,
        )

    def build_manager(self) -> Any:
        self.manager = create_session_manager(
            self.cfg,
            registry=self.registry,
            store=self.store,
            reasoning_effort=self.reasoning_effort,
            provider=self.provider,
            model=self.model,
            approval_mode="interactive",
            summarizer=_LazySummarizer(self.build_summarizer),
            config=_LazyConfig(self._build_config),
            context_window=_resolve_context_window(
                self.registry, self.cfg, self.provider, self.model
            ),
            mcp_diagnostics=self.mcp_diagnostics,
            session_config_factory=self.restore_session_config,
            uncertain_budget_policy=self.uncertain_budget_policy,
            context_preflight=self.context_preflight,
            extensions=self.extensions,
            resource_limits=self.resource_limits,
            subagent_runner=self.ensure_subagent_runner(),
        )
        return self.manager

    def target_provider(self, new_model: str | None, new_provider: str | None) -> str | None:
        if new_provider or not new_model or self.registry is None:
            return new_provider
        base = model_selection.split_model_pattern(new_model)[0]
        owners = [
            provider
            for provider in self.registry.catalog_providers()
            if base in self.registry.available(provider)
        ]
        return owners[0] if len(owners) == 1 else None

    def _new_config(self, provider: str | None, model: str | None, effort: str | None) -> Any:
        return self._create_config(
            provider=provider or None,
            model=model or None,
            effort=effort or self.reasoning_effort,
        )

    def _resolved_selection(
        self, provider: str | None, model: str | None, effort: str | None
    ) -> tuple[str, str]:
        return _resolve_model_effort(self.cfg, provider, model, effort or self.reasoning_effort)

    def rebuild_config(
        self,
        new_provider: str | None = None,
        new_model: str | None = None,
        new_effort: str | None = None,
    ) -> tuple[str, str]:
        """重建模型/工具配置并更新 SessionManager。"""
        if self.manager is None:
            raise RuntimeError("TUI 尚未完成 SessionManager 装配")
        provider = self.target_provider(new_model, new_provider)
        self.apply_selection_window(provider, new_model)
        old_config = self.manager._config
        self.manager._halt_current()
        config = self._new_config(provider, new_model, new_effort)
        close_runtime_for_config(old_config)
        model_id, effort = self._resolved_selection(provider, new_model, new_effort)
        self.manager.replace_config(
            config,
            model=model_id,
            effort=effort,
            policy=policy_for_config(config),
            context_window=_resolve_context_window(
                self.registry, self.cfg, provider, new_model or model_id
            ),
        )
        self.refresh_skills()
        return model_id, effort

    async def rebuild_config_async(
        self,
        new_provider: str | None = None,
        new_model: str | None = None,
        new_effort: str | None = None,
    ) -> tuple[str, str]:
        """等待旧回合和资源所有者结束后重建端口。"""
        if self.manager is None:
            raise RuntimeError("TUI 尚未完成 SessionManager 装配")
        provider = self.target_provider(new_model, new_provider)
        self.apply_selection_window(provider, new_model)
        if not await self.manager._halt_current_and_wait(_HALT_TIMEOUT_SECONDS):
            raise ValueError(
                f"当前运行未在 {_HALT_TIMEOUT_SECONDS:.0f}s 内收尾,已中止切换,请稍后重试"
            )
        old_config = self.manager._config
        config = self._new_config(provider, new_model, new_effort)
        await close_runtime_for_config_async(old_config)
        model_id, effort = self._resolved_selection(provider, new_model, new_effort)
        await self.manager.replace_config_async(
            config,
            model=model_id,
            effort=effort,
            policy=policy_for_config(config),
            context_window=_resolve_context_window(
                self.registry, self.cfg, provider, new_model or model_id
            ),
        )
        self.refresh_skills()
        return model_id, effort

    def apply_selection_window(self, provider: str | None, new_model: str | None) -> None:
        """切换模型前应用选择串里的 ``:window`` 后缀;非法值在此阶段直接失败。"""
        if not new_model:
            return
        pattern = model_selection.parse_model_pattern(new_model)
        if pattern.context_window is None:
            return
        if not provider:
            raise ValueError("无法确定目标 provider,请先用 /provider 选择")
        self._write_context_window(provider, pattern.base, pattern.context_window)

    def _write_context_window(self, provider: str, model_id: str, tokens: int) -> None:
        """写入覆盖并刷新注册表,上限校验与整条元数据保留在共用实现里。"""
        from tenon.app import config as app_config

        self.registry = write_context_window(
            self.registry,
            provider,
            model_id,
            tokens,
            app_config.CONFIG_MODELS_FILE,
        )

    def active_selection(self) -> tuple[str | None, str]:
        """解析当前生效的 provider 与模型 id(缺省回落到配置默认值)。"""
        provider = self.provider
        model_id, _ = _resolve_model_effort(self.cfg, provider, self.model, self.reasoning_effort)
        if not provider:
            provider = self.target_provider(model_id, None)
        return provider, model_id


__all__ = ["TuiConfigController"]
