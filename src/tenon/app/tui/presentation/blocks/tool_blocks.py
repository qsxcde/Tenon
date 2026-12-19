"""工具调用摘要和结果块。"""

from __future__ import annotations

from typing import Any

from tenon.core.contracts.messages import ToolOutputMetadata

from ..output import OutputBuffer, OutputMetadata
from ..primitives import Component, RichLine, _seg, _wrap_rich
from ..theme import ACCENT, DIM, ERROR, SUCCESS, TOOL_OUTPUT, WARNING
from .tool_lifecycle import ToolLifecycleState
from .tool_rendering import (
    render_intent_diff,
    structured_output_suffix,
    summarize_result,
    tool_path,
)


class ToolCallBlock(Component):
    """Codex 风格工具摘要与可展开的执行结果/意图差异。"""

    def __init__(self, name: str, args: dict[str, Any], call_id: str | None = None) -> None:
        super().__init__()
        self.name = name
        self.args = args
        self.call_id = call_id
        self.expanded = False
        #: 所属的连续调用分组;仅用于成员判定,分组折叠由 group_collapsed 驱动。
        self.group: Component | None = None
        self.group_collapsed = False
        self._lifecycle = ToolLifecycleState(self.touch)

    @property
    def status(self) -> str:
        return self._lifecycle.status

    @property
    def execution_status(self) -> str:
        return self._lifecycle.execution_status

    @property
    def result(self) -> str:
        return self._lifecycle.result

    @result.setter
    def result(self, value: str) -> None:
        self._lifecycle.result = value

    @property
    def awaiting(self) -> bool:
        return self._lifecycle.awaiting

    @property
    def rejected(self) -> bool:
        return self._lifecycle.rejected

    @property
    def output_buffer(self) -> OutputBuffer | None:
        return self._lifecycle.output_buffer

    @property
    def cleanup_status(self) -> str:
        return self._lifecycle.cleanup_status

    @property
    def elapsed_ms(self) -> int | None:
        return self._lifecycle.elapsed_ms

    @property
    def queue_position(self) -> int | None:
        return self._lifecycle.queue_position

    @property
    def error_code(self) -> str | None:
        return self._lifecycle.error_code

    @property
    def progress_text(self) -> str:
        return self._lifecycle.progress_text

    def set_execution_status(
        self,
        status: str,
        *,
        cleanup_status: str | None = None,
        cleanup_uncertain: bool = False,
        elapsed_ms: int | None = None,
        queue_position: int | None = None,
        error_code: str | None = None,
        progress_text: str | None = None,
    ) -> None:
        self._lifecycle.set_execution_status(
            status,
            cleanup_status=cleanup_status,
            cleanup_uncertain=cleanup_uncertain,
            elapsed_ms=elapsed_ms,
            queue_position=queue_position,
            error_code=error_code,
            progress_text=progress_text,
        )

    def set_queued(self, *, queue_position: int | None = None) -> None:
        self._lifecycle.set_queued(queue_position=queue_position)

    def set_awaiting(self, *, elapsed_ms: int | None = None, error_code: str | None = None) -> None:
        self._lifecycle.set_awaiting(elapsed_ms=elapsed_ms, error_code=error_code)

    def set_cancelled(
        self,
        *,
        cleanup_status: str | None = None,
        cleanup_uncertain: bool = False,
        elapsed_ms: int | None = None,
    ) -> None:
        self._lifecycle.set_cancelled(
            cleanup_status=cleanup_status,
            cleanup_uncertain=cleanup_uncertain,
            elapsed_ms=elapsed_ms,
        )

    def set_rejected(self, result: str = "") -> None:
        self._lifecycle.set_rejected(result)

    def set_result(
        self,
        result: str,
        error: bool = False,
        execution_status: str | None = None,
        output_metadata: ToolOutputMetadata | OutputMetadata | dict[str, Any] | None = None,
        *,
        cleanup_status: str | None = None,
        cleanup_uncertain: bool = False,
        elapsed_ms: int | None = None,
        error_code: str | None = None,
    ) -> None:
        self._lifecycle.set_result(
            result,
            error=error,
            execution_status=execution_status,
            output_metadata=output_metadata,
            cleanup_status=cleanup_status,
            cleanup_uncertain=cleanup_uncertain,
            elapsed_ms=elapsed_ms,
            error_code=error_code,
        )

    def toggle_expand(self) -> None:
        self.expanded = not self.expanded
        self.touch()

    def _summary(self) -> str:
        path = tool_path(self.args)
        pending = {
            "read": f"Reading {path}",
            "edit": f"Editing {path}",
            "write": f"Writing {path}",
            "bash": "Running command",
        }
        completed = {
            "read": f"Read {path}",
            "edit": self._edit_summary(path),
            "write": self._write_summary(path),
        }
        if self.status == "pending":
            if self.execution_status == "queued":
                return pending.get(self.name, f"Queued {self.name}")
            return pending.get(self.name, f"Running {self.name}")
        if self.status == "error":
            labels = {
                "invalid_arguments": "Invalid arguments",
                "timed_out": "Timed out",
                "cancelled": "Cancelled",
                "cleanup_uncertain": "Cleanup uncertain",
                "rejected": "Rejected",
            }
            return f"{labels.get(self.execution_status, 'Failed')} {self.name}" + (
                self._diagnostic_suffix()
            )
        if self.name == "bash":
            output = self.output_buffer.metadata if self.output_buffer is not None else None
            result = (
                None
                if output is not None and output.source != "legacy" and output.exit_code is not None
                else summarize_result(self.name, self.result)
            )
            if output is not None and output.exit_code is not None:
                duration = (
                    f" · {output.duration_ms / 1000:.1f}s" if output.duration_ms is not None else ""
                )
                result = f"exit {output.exit_code}{duration}"
            suffix = ""
            if self.output_buffer is not None and (
                self.output_buffer.truncated or self.output_buffer.metadata.total_bytes > 4000
            ):
                suffix = f" · {self.output_buffer.diagnostic}"
            return f"Ran command ({result or 'completed'}{suffix})" + self._diagnostic_suffix()
        summary = completed.get(self.name, f"Ran {self.name}")
        if self.output_buffer is not None and (
            self.output_buffer.truncated or self.execution_status == "unknown"
        ):
            summary += f" · {self.output_buffer.diagnostic}"
        elif self.output_buffer is not None:
            summary += structured_output_suffix(self.output_buffer.metadata, path)
        return summary + self._diagnostic_suffix()

    def _diagnostic_suffix(self) -> str:
        diagnostics: list[str] = []
        if self.cleanup_status in {"failed", "uncertain", "unsupported"}:
            diagnostics.append("cleanup uncertain")
        if self.elapsed_ms is not None and not (
            self.output_buffer is not None and self.output_buffer.metadata.duration_ms is not None
        ):
            elapsed = (
                f"{self.elapsed_ms / 1000:.1f}s"
                if self.elapsed_ms >= 1000
                else f"{self.elapsed_ms}ms"
            )
            diagnostics.append(elapsed)
        if self.progress_text and self.status == "pending":
            diagnostics.append(self.progress_text)
        return f" · {' · '.join(diagnostics)}" if diagnostics else ""

    def _edit_summary(self, path: str) -> str:
        old = str(self.args.get("old_string", "")).splitlines()
        new = str(self.args.get("new_string", "")).splitlines()
        return f"Edited {path} (+{len(new)} -{len(old)})"

    def _write_summary(self, path: str) -> str:
        additions = len(str(self.args.get("content", "")).splitlines())
        return f"Wrote {path} (+{additions})"

    def render(self, width: int) -> list[RichLine]:
        if self.group_collapsed:
            return []
        icon, icon_tag = {"pending": ("·", WARNING), "done": ("✓", SUCCESS), "error": ("✗", ERROR)}[
            self.status
        ]
        if self.rejected:
            summary, summary_tag = f"Rejected {self.name}", ERROR
        elif self.awaiting:
            summary, summary_tag = f"Awaiting confirmation: {self._summary()}", WARNING
        else:
            summary = self._summary()
            summary_tag = (
                WARNING
                if self.cleanup_status in {"failed", "uncertain", "unsupported"}
                else ERROR
                if self.status == "error"
                else ACCENT
            )
        lines: list[RichLine] = [
            [
                _seg("▼" if self.expanded else "▶", fg=DIM),
                _seg(" "),
                _seg(icon, fg=icon_tag),
                _seg(" "),
                _seg(summary, fg=summary_tag),
            ]
        ]
        if self.expanded:
            if self.name in {"edit", "write"} and self.status == "done":
                lines.extend(render_intent_diff(self.name, self.args, width))
            if self.result:
                if self.output_buffer is not None:
                    if (
                        self.output_buffer.truncated
                        or self.output_buffer.metadata.total_bytes > 4000
                    ):
                        lines.append([_seg(self.output_buffer.diagnostic, fg=DIM)])
                    lines.extend(
                        _wrap_rich(
                            "\n".join(self.output_buffer.current_page), width, fg=TOOL_OUTPUT
                        )
                    )
                else:
                    lines.extend(_wrap_rich(self.result, width, fg=TOOL_OUTPUT))
        return lines
