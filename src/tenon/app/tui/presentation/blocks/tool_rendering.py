"""工具调用块的纯摘要与意图差异渲染辅助函数。"""

from __future__ import annotations

import difflib
import re
from typing import Any

from ..output import OutputMetadata
from ..primitives import RichLine, _cell_width, _seg, _truncate
from ..theme import DIFF_ADD, DIFF_CONTEXT, DIFF_REMOVE, DIM, TEXT

_MAX_ARG_SUMMARY = 60
_SUMMARY_SCAN_CHARS = _MAX_ARG_SUMMARY * 4


def tool_path(args: dict[str, Any]) -> str:
    return str(args.get("file_path") or args.get("path") or "")


def first_nonempty_line(result: str) -> str:
    """Find a bounded summary line without materializing all output lines."""
    start = 0
    while start < len(result):
        newline = result.find("\n", start)
        carriage = result.find("\r", start)
        ends = [position for position in (newline, carriage) if position >= 0]
        end = min(ends) if ends else len(result)
        candidate = result[start : min(end, start + _SUMMARY_SCAN_CHARS)].strip()
        if candidate:
            return candidate
        if end >= len(result):
            break
        start = end + 1
    return ""


def summarize_result(name: str, result: str) -> str | None:
    first = first_nonempty_line(result)
    if not first:
        return None
    if name == "bash":
        match = re.search(r"退出码:\s*(\d+).*?耗时\s*([\d.]+)s", result)
        if match:
            return f"exit {match.group(1)} · {match.group(2)}s"
    elif name == "write":
        match = re.search(r"已写入 .*?\((\d+)\s*字节\)", result)
        if match:
            return f"{match.group(1)} B"
    elif name == "edit":
        match = re.search(r"已替换\s*(\d+)\s*处", result)
        if match:
            return f"{match.group(1)} 处"
    return _truncate(first, _MAX_ARG_SUMMARY)


def structured_output_suffix(metadata: OutputMetadata, argument_path: str) -> str:
    """Show structured facts without parsing or copying result text."""
    if metadata.source == "legacy" or metadata.completeness is None:
        return ""
    facts: list[str] = []
    if metadata.path and metadata.path != argument_path:
        facts.append(metadata.path)
    if metadata.range_start is not None or metadata.range_end is not None:
        start = metadata.range_start if metadata.range_start is not None else "?"
        end = metadata.range_end if metadata.range_end is not None else "?"
        facts.append(f"lines {start}-{end}")
    if metadata.total_bytes is not None:
        shown = metadata.shown_bytes if metadata.shown_bytes is not None else "?"
        facts.append(f"{shown}/{metadata.total_bytes} B")
    if metadata.change_summary:
        facts.append(metadata.change_summary)
    if metadata.continuation:
        facts.append("可继续")
    return f" · {' · '.join(facts)}" if facts else ""


def render_intent_diff(name: str, args: dict[str, Any], width: int) -> list[RichLine]:
    if name == "edit":
        before = str(args.get("old_string", "")).splitlines()
        after = str(args.get("new_string", "")).splitlines()
    elif name == "write":
        before = []
        after = str(args.get("content", "")).splitlines()
    else:
        return []
    lines: list[RichLine] = [[_seg("intent diff", fg=DIM)]]
    emitted = 0
    matcher = difflib.SequenceMatcher(a=before, b=after)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        entries: list[tuple[str, str, str]] = []
        if tag == "equal":
            entries.extend((" ", value, DIFF_CONTEXT) for value in before[i1:i2])
        else:
            entries.extend(("-", value, DIFF_REMOVE) for value in before[i1:i2])
            entries.extend(("+", value, DIFF_ADD) for value in after[j1:j2])
        for marker, value, bg in entries:
            if emitted >= 80:
                lines.append([_seg("… 差异内容已截断", fg=DIM)])
                return lines
            text = f"{marker} {_truncate(value, max(1, width - 2))}"
            rendered = _seg(text, fg=TEXT, bg=bg)
            padding = " " * max(0, width - _cell_width(text))
            lines.append([rendered, _seg(padding, bg=bg)] if padding else [rendered])
            emitted += 1
    return lines
