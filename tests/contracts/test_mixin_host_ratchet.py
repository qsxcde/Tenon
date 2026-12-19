"""Mixin + Host 桩类存量棘轮契约：禁止新增，只准随重构减少。

参见 ``mixin-host-remediation-plan.md``。扫描 ``src/tenon/`` 的 AST：
- 登记现有 ``host.py`` / ``*_host.py`` 桩文件；
- 登记现有 ``*Mixin`` 类以及任何传递继承 ``*Host`` 桩类的水平切分基类（不含聚合类自身）；
- 新增条目或移除后未同步收敛白名单都会失败，确保债务严格单调下降。
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

pytestmark = pytest.mark.contract

SRC_ROOT = Path(__file__).resolve().parents[2] / "src" / "tenon"

#: 现有宿主聚合类（继承上述水平切分基类，但不属于待删除的 Mixin/Host 基类）。
AGGREGATE_CLASSES: frozenset[tuple[str, str]] = frozenset(
    {
        ("ai/transport/openai_compat.py", "OpenAICompatClient"),
        ("app/composition/tui/factory.py", "TuiAssembler"),
        ("app/tasks/supervisor.py", "TaskSupervisor"),
        ("app/tui/application.py", "TuiApp"),
        ("app/tui/presentation/blocks/tool_blocks.py", "ToolCallBlock"),
        ("app/tui/state/model.py", "TuiModel"),
        ("app/tui/state/transcript.py", "Transcript"),
        ("core/agent.py", "Agent"),
        ("session/manager/manager.py", "SessionManager"),
        ("session/persistence/jsonl/store.py", "JsonFileStore"),
        ("session/persistence/memory_store.py", "MemoryStore"),
        ("session/runtime/controller.py", "SessionRuntime"),
        ("session/session.py", "AgentSession"),
    }
)

#: 待消除的 Host 桩文件白名单（只准减少）。
ALLOWED_HOST_FILES: frozenset[str] = frozenset(
    {
        "ai/transport/host.py",
        "app/composition/tui/host.py",
        "app/tasks/host.py",
        "app/tui/commands/host.py",
        "app/tui/presentation/blocks/host.py",
        "app/tui/state/host.py",
        "app/tui/state/transcript_host.py",
        "core/host.py",
        "session/manager/host.py",
        "session/persistence/jsonl/host.py",
        "session/persistence/memory_host.py",
        "session/runtime/host.py",
    }
)

#: 待消除的水平切分基类白名单（只准减少）。
ALLOWED_HORIZONTAL_BASES: frozenset[tuple[str, str]] = frozenset(
    {
        ("ai/transport/streaming.py", "OpenAICompatStreamingMixin"),
        ("app/composition/tui/config.py", "TuiConfigMixin"),
        ("app/tasks/lifecycle.py", "TaskLifecycleMixin"),
        ("app/tui/commands/admin.py", "TuiAdminCommandCoordinator"),
        ("app/tui/commands/coordinator.py", "TuiCommandCoordinator"),
        ("app/tui/commands/dispatch.py", "TuiCommandDispatcher"),
        ("app/tui/commands/interaction.py", "TuiInteractionCoordinator"),
        ("app/tui/commands/skills.py", "TuiSkillCommandCoordinator"),
        ("app/tui/commands/status.py", "TuiStatusCommandCoordinator"),
        ("app/tui/commands/suggestions.py", "TuiSuggestionRenderMixin"),
        ("app/tui/lifecycle/shutdown.py", "TuiShutdownMixin"),
        ("app/tui/presentation/blocks/tool_lifecycle.py", "ToolLifecycleMixin"),
        ("app/tui/session/action_runner.py", "SessionActionRunnerMixin"),
        ("app/tui/session/actions.py", "SessionActionsMixin"),
        ("app/tui/session/commands.py", "SessionCommandsMixin"),
        ("app/tui/session/conversation.py", "TuiConversationCoordinator"),
        ("app/tui/session/coordinator.py", "TuiSessionCoordinator"),
        ("app/tui/session/restore.py", "SessionRestoreMixin"),
        ("app/tui/state/model_events.py", "ModelEventMixin"),
        ("app/tui/state/model_history.py", "ModelHistoryMixin"),
        ("app/tui/state/model_subagents.py", "SubagentEventMixin"),
        ("app/tui/state/model_tools.py", "ToolEventMixin"),
        ("app/tui/state/transcript_layout.py", "TranscriptLayoutMixin"),
        ("app/tui/state/transcript_progressive.py", "ProgressiveTranscriptMixin"),
        ("core/observation.py", "LifecycleHookObservationMixin"),
        ("session/manager/archive.py", "SessionManagerArchiveOperations"),
        ("session/manager/operations.py", "SessionManagerOperations"),
        ("session/manager/registry.py", "SessionManagerRegistry"),
        ("session/persistence/jsonl/forking.py", "JsonlForkingMixin"),
        ("session/persistence/jsonl/indexing.py", "JsonlIndexingMixin"),
        ("session/persistence/jsonl/reading.py", "JsonlReadingMixin"),
        ("session/persistence/jsonl/recovery.py", "JsonlRecoveryMixin"),
        ("session/persistence/jsonl/writing.py", "JsonlWritingMixin"),
        ("session/persistence/memory_metadata.py", "MemoryMetadataMixin"),
        ("session/persistence/memory_recovery.py", "MemoryRecoveryMixin"),
        ("session/runtime/event_lifecycle.py", "RuntimeEventMixin"),
        ("session/runtime/execution.py", "SessionExecutionMixin"),
    }
)


def _scan_inventory() -> tuple[set[str], set[tuple[str, str]]]:
    host_files: set[str] = set()
    host_class_names: set[str] = set()
    class_bases: dict[tuple[str, str], list[str]] = {}
    name_to_keys: dict[str, list[tuple[str, str]]] = {}

    for path in sorted(SRC_ROOT.rglob("*.py")):
        if "__pycache__" in str(path):
            continue
        rel = path.relative_to(SRC_ROOT).as_posix()
        is_host_file = path.name == "host.py" or path.name.endswith("_host.py")
        if is_host_file:
            host_files.add(rel)
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in tree.body:
            if not isinstance(node, ast.ClassDef):
                continue
            key = (rel, node.name)
            bases = [ast.unparse(base) for base in node.bases]
            class_bases[key] = bases
            name_to_keys.setdefault(node.name, []).append(key)
            if is_host_file:
                host_class_names.add(node.name)

    def _inherits_host(key: tuple[str, str], seen: set[tuple[str, str]] | None = None) -> bool:
        visited = seen if seen is not None else set()
        if key in visited:
            return False
        visited.add(key)
        for base in class_bases.get(key, ()):
            if base in host_class_names:
                return True
            if any(_inherits_host(target, visited) for target in name_to_keys.get(base, ())):
                return True
        return False

    horizontal = {
        key
        for key in class_bases
        if key not in AGGREGATE_CLASSES
        and key[0] not in host_files
        and ("Mixin" in key[1] or _inherits_host(key))
    }
    return host_files, horizontal


def test_scan_has_content() -> None:
    """防止目录变动导致扫描空转。"""
    py_count = sum(1 for p in SRC_ROOT.rglob("*.py") if "__pycache__" not in str(p))
    assert py_count >= 200


def test_host_file_ratchet() -> None:
    """禁止新增 Host 桩文件；删除后须同步移出白名单。"""
    actual_hosts, _ = _scan_inventory()
    added = sorted(actual_hosts - ALLOWED_HOST_FILES)
    stale = sorted(ALLOWED_HOST_FILES - actual_hosts)
    assert not added, f"检测到新增 Host 桩文件: {added}"
    assert not stale, f"以下 Host 桩文件已消除，请从 ALLOWED_HOST_FILES 移除: {stale}"


def test_horizontal_base_ratchet() -> None:
    """禁止新增 *Mixin 或继承 Host 的水平切分基类；消除后须同步移出白名单。"""
    _, actual_horizontal = _scan_inventory()
    added = sorted(actual_horizontal - ALLOWED_HORIZONTAL_BASES)
    stale = sorted(ALLOWED_HORIZONTAL_BASES - actual_horizontal)
    assert not added, f"检测到新增 Mixin/Host 派生基类: {added}"
    assert not stale, f"以下基类已消除，请从 ALLOWED_HORIZONTAL_BASES 移除: {stale}"
