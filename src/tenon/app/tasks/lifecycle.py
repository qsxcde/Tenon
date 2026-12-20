"""任务监督器的 Agent 回合和验证修复生命周期协作者。"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

from .modes import TaskMode
from .results import TaskEvent, TaskPhase, TaskResult
from .verification.models import (
    TaskStatus,
    VerificationResult,
    WorkspaceDiff,
    WorkspaceSnapshot,
)
from .verification.workspace import VerificationCommandResolver, WorkspaceInspector


class TaskLifecycleRunner:
    """运行单个任务的状态机（规划 → 编辑 → 验证 → 有界修复），不持有宿主反向引用。"""

    def __init__(
        self,
        *,
        session: Any,
        inspector: WorkspaceInspector,
        resolver: VerificationCommandResolver,
        verify_command: str | None,
        configured_command: str | None,
        max_repairs: int,
        emit: Callable[[TaskEvent], None],
        terminal: Callable[..., TaskResult],
        capture_baseline: Callable[[TaskMode], Awaitable[WorkspaceSnapshot | None]],
        run_agent: Callable[[str, TaskMode], Awaitable[None]],
        verify: Callable[[str, str, int], Awaitable[VerificationResult]],
        fingerprint: Callable[[VerificationResult, WorkspaceDiff], str],
        repair_prompt: Callable[[VerificationResult, WorkspaceDiff], str],
        is_cancelled: Callable[[], bool],
        set_cancelled: Callable[[bool], None],
        set_active_task: Callable[[asyncio.Task[Any] | None], None],
        clear_child_task: Callable[[], None],
    ) -> None:
        self._session = session
        self._inspector = inspector
        self._resolver = resolver
        self._verify_command = verify_command
        self._configured_command = configured_command
        self._max_repairs = max_repairs
        self._emit = emit
        self._terminal = terminal
        self._capture_baseline = capture_baseline
        self._run_agent = run_agent
        self._verify = verify
        self._fingerprint = fingerprint
        self._repair_prompt = repair_prompt
        self._is_cancelled = is_cancelled
        self._set_cancelled = set_cancelled
        self._set_active_task = set_active_task
        self._clear_child_task = clear_child_task

    async def run(
        self,
        text: str,
        *,
        mode: TaskMode = TaskMode.AUTO,
        verify_command: str | None = None,
    ) -> TaskResult:
        self._set_active_task(asyncio.current_task())
        self._set_cancelled(False)
        mode = mode if isinstance(mode, TaskMode) else TaskMode(str(mode))
        self._emit(TaskEvent(TaskPhase.PLANNING, message="准备任务"))
        try:
            return await self._run_lifecycle(text, mode, verify_command)
        except asyncio.CancelledError:
            self._set_cancelled(True)
            return self._terminal(TaskStatus.CANCELLED, mode, "任务已取消")
        finally:
            self._set_active_task(None)
            self._clear_child_task()

    async def _run_lifecycle(
        self, text: str, mode: TaskMode, verify_command: str | None
    ) -> TaskResult:
        baseline = await self._capture_baseline(mode)
        await self._run_agent(text, mode)
        if self._is_cancelled():
            return self._terminal(TaskStatus.CANCELLED, mode, "任务已取消")
        if getattr(self._session, "last_failure", None):
            return self._terminal(TaskStatus.FAILED, mode, "Agent 回合失败")
        if baseline is None:
            return self._terminal(TaskStatus.NO_CHANGES, mode, "只读模式无需工作区验证")
        after = await asyncio.to_thread(self._inspector.capture)
        diff = self._inspector.compare(baseline, after)
        if not diff.has_changes:
            return self._terminal(TaskStatus.NO_CHANGES, mode, "工作区没有实际变更")
        return await self._verify_changes(baseline, diff, mode, verify_command)

    async def _verify_changes(
        self,
        baseline: WorkspaceSnapshot,
        diff: WorkspaceDiff,
        mode: TaskMode,
        verify_command: str | None,
    ) -> TaskResult:
        selected = self._resolver.resolve(
            verify_command if verify_command is not None else self._verify_command,
            configured=self._configured_command,
        )
        if selected is None:
            return self._terminal(
                TaskStatus.UNVERIFIED,
                mode,
                "检测不到验证命令，请提供显式验证命令",
                diff,
            )
        repairs = 0
        seen_failures: set[str] = set()
        latest_diff = diff
        while True:
            result = await self._verify(selected.command, selected.source, repairs + 1)
            after = await asyncio.to_thread(self._inspector.capture)
            latest_diff = self._inspector.compare(baseline, after)
            if result.status is TaskStatus.VERIFIED:
                self._emit(TaskEvent(TaskPhase.COMPLETED, result=result, attempt=repairs + 1))
                return TaskResult(
                    TaskStatus.VERIFIED,
                    mode,
                    latest_diff.changed_files,
                    result,
                    repairs,
                    "验证通过",
                )
            if result.status is TaskStatus.CANCELLED or self._is_cancelled():
                return TaskResult(
                    TaskStatus.CANCELLED,
                    mode,
                    latest_diff.changed_files,
                    result,
                    repairs,
                    "任务已取消",
                )
            fingerprint = self._fingerprint(result, latest_diff)
            if fingerprint in seen_failures or repairs >= self._max_repairs:
                self._emit(TaskEvent(TaskPhase.FAILED, result=result, attempt=repairs + 1))
                return TaskResult(
                    TaskStatus.FAILED,
                    mode,
                    latest_diff.changed_files,
                    result,
                    repairs,
                    "验证失败，已停止自动修复",
                )
            seen_failures.add(fingerprint)
            repairs += 1
            self._emit(
                TaskEvent(
                    TaskPhase.REPAIRING,
                    message="根据验证诊断修复",
                    command=selected.command,
                    attempt=repairs,
                    max_attempts=self._max_repairs,
                    result=result,
                )
            )
            await self._run_agent(self._repair_prompt(result, latest_diff), TaskMode.CODE)
            if self._is_cancelled():
                return TaskResult(
                    TaskStatus.CANCELLED,
                    mode,
                    latest_diff.changed_files,
                    result,
                    repairs,
                    "任务已取消",
                )


__all__ = ["TaskLifecycleRunner"]
