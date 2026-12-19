"""TUI 选择器候选与底部状态栏信息解析辅助函数。"""

from __future__ import annotations

from pathlib import Path
from typing import Any


def configured_providers() -> set[str]:
    """返回已配置非空 key 的 provider 集。"""
    from tenon.app import config as app_config

    return app_config.configured_providers(app_config.CONFIG_ENV_FILE)


def model_candidates(registry: Any, provider: str) -> list[str]:
    """模型候选:为有窗口档位的模型追加 ``model:<window>`` 变体。"""
    from ..model.window import window_presets_for

    options: list[str] = []
    available = registry.available(provider)
    for model_id in available:
        options.append(model_id)
        options.extend(
            f"{model_id}:{label}" for label, _ in window_presets_for(available[model_id])
        )
    return options


def resolve_candidates(cfg: Any = None, registry: Any = None) -> dict[str, Any]:
    """解析 provider、model、effort 选择器候选。"""
    from tenon.ai.catalog.registry import ModelRegistry
    from tenon.ai.catalog.store import ModelStore
    from tenon.ai.providers import PROVIDERS
    from tenon.app import config as app_config

    reg = registry or ModelRegistry(ModelStore(app_config.CONFIG_MODELS_FILE))
    providers = sorted(PROVIDERS)
    models = {
        provider: sorted(model_candidates(reg, provider))
        for provider in providers
        if reg.available(provider)
    }
    return {
        "provider": providers,
        "login": providers,
        "model": models,
        "effort": ["low", "medium", "high"],
    }


def resolve_footer_info(
    cfg: Any,
    provider: str | None,
    model: str | None,
    reasoning_effort: str | None,
    registry: Any = None,
) -> Any:
    """解析底部状态栏所需的 model、effort、provider 和 cwd。"""
    from tenon.app.composition.model.factory import (
        _resolve_model_effort,
        resolve_model_capabilities,
    )
    from tenon.app.config import Settings
    from tenon.app.tui.presentation.status import FooterInfo

    model_id, effort = _resolve_model_effort(cfg, provider, model, reasoning_effort)
    resolved_provider = provider or getattr(cfg, "llm_provider", None) or Settings().llm_provider
    cwd = getattr(cfg, "cwd", None) if cfg is not None else None
    return FooterInfo(
        model=model_id,
        effort=effort,
        provider=resolved_provider,
        cwd=str(Path(cwd or Path.cwd()).expanduser().resolve()),
        capabilities=resolve_model_capabilities(registry, cfg, provider, model),
    )


__all__ = [
    "configured_providers",
    "model_candidates",
    "resolve_candidates",
    "resolve_footer_info",
]
