"""Transcript 的共享状态容器与布局缓存/视口物化引擎。"""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

from ..presentation.primitives import Component, RichLine
from .transcript_index import TranscriptLayoutIndex


@dataclass
class TranscriptState:
    """``Transcript`` 与布局/渐进渲染协作者显式共享的滚动与缓存状态。"""

    cache_capacity: int
    cache_line_capacity: int
    max_width_variants: int
    layout_index_store: TranscriptLayoutIndex
    blocks: list[Component] = field(default_factory=list)
    follow: bool = True
    scroll_top: int = 0
    line_blocks: list[Component | None] = field(default_factory=list)
    new_output_count: int = 0
    visible_range: tuple[int, int] = (0, 0)
    overscan: int = 2
    layout_index: list[tuple[int, int, Component]] = field(default_factory=list)
    range_starts: list[int] = field(default_factory=list)
    overscan_range: tuple[int, int] = (0, 0)
    anchor: tuple[int, int] | None = None
    restore_anchor: bool = False
    last_width: int | None = None
    last_block_count: int = 0
    last_total: int = 0
    layout_cache: OrderedDict[tuple[int, int, int], list[RichLine]] = field(
        default_factory=OrderedDict
    )
    cache_hits: int = 0
    cache_misses: int = 0
    layout_stats: dict[str, int] = field(
        default_factory=lambda: {
            "blocks_inspected": 0,
            "blocks_materialized": 0,
            "index_updates": 0,
        }
    )


class TranscriptLayoutEngine:
    """管理块布局缓存、锚点恢复与可见窗口物化。"""

    def __init__(self, state: TranscriptState) -> None:
        self._state = state

    @property
    def cache_rows(self) -> int:
        """Return the number of cached RichLine rows without exposing content."""
        return sum(len(lines) for lines in self._state.layout_cache.values())

    def cache_key(self, block: Any, width: int) -> tuple[int, int, int]:
        token = self._state.layout_index_store.token_for(block)
        if token is None:
            raise ValueError("block is not registered in transcript")
        return token, width, int(getattr(block, "revision", 0))

    def cache_lookup(self, block: Any, width: int) -> list[RichLine] | None:
        state = self._state
        key = self.cache_key(block, width)
        if key not in state.layout_cache:
            return None
        rendered = state.layout_cache.pop(key)
        state.layout_cache[key] = rendered
        state.cache_hits += 1
        return rendered

    def cache_store(self, block: Any, width: int, rendered: list[RichLine]) -> None:
        state = self._state
        key = self.cache_key(block, width)
        for old_key in list(state.layout_cache):
            if old_key[0] == key[0] and old_key[2] != key[2]:
                del state.layout_cache[old_key]
        state.layout_cache.pop(key, None)
        state.layout_cache[key] = rendered
        same_revision = [item for item in state.layout_cache if item[0] == key[0]]
        while len(same_revision) > state.max_width_variants:
            state.layout_cache.pop(same_revision.pop(0), None)
        while len(state.layout_cache) > state.cache_capacity:
            state.layout_cache.popitem(last=False)
        while self.cache_rows > state.cache_line_capacity and len(state.layout_cache) > 1:
            state.layout_cache.popitem(last=False)
        state.layout_index_store.measure(block, width, rendered, key[2])

    def render_cached(self, block: Any, width: int) -> list[RichLine]:
        rendered = self.cache_lookup(block, width)
        if rendered is not None:
            return rendered
        rendered = block.render(width)
        self.cache_store(block, width, rendered)
        self._state.cache_misses += 1
        return rendered

    def cache_block(self, block: Any, width: int) -> list[RichLine]:
        return self.render_cached(block, width)

    def rows(self, width: int, transient: Any = None) -> tuple[list[RichLine], list[Any]]:
        """构造完整内容行与点击映射；退出路径允许有界之外的物化。"""
        state = self._state
        rows: list[RichLine] = []
        owners: list[Any] = []
        cursor = 0
        first = True
        state.layout_index = []
        state.range_starts = []
        for block in state.blocks:
            rendered = self.render_cached(block, width)
            if not rendered:
                continue
            if not first:
                rows.append([])
                owners.append(None)
                cursor += 1
            first = False
            start = cursor
            rows.extend(rendered)
            owners.extend([block] * len(rendered))
            cursor += len(rendered)
            state.layout_index.append((start, cursor, block))
            state.range_starts.append(start)
        if transient is not None:
            rendered = transient.render(width)
            if rows:
                rows.append([])
                owners.append(None)
            rows.extend(rendered)
            owners.extend([None] * len(rendered))
        return rows, owners

    def iter_lines(self, width: int) -> Iterator[str]:
        """按顶层块逐行生成完整退出文档，避免先构造超大 list。"""
        first = True
        for block in self._state.blocks:
            rendered = self.render_cached(block, width)
            if not rendered:
                continue
            if not first:
                yield ""
            first = False
            for line in rendered:
                yield "".join(span.text for span in line)

    def geometry(
        self, width: int, height: int, transient_rendered: list[RichLine]
    ) -> tuple[int, int, int]:
        state = self._state
        persistent_total = state.layout_index_store.total_rows(width)
        transient_height = max(1, len(transient_rendered)) if transient_rendered else 0
        total = persistent_total
        if transient_height:
            total += (1 if persistent_total else 0) + transient_height
        if not state.follow and state.scroll_top >= max(0, total - height):
            state.follow = True
        anchored = self.restore_anchor_start(width, height, total)
        if anchored is not None:
            start = anchored
        else:
            start = (
                max(0, total - height)
                if state.follow
                else min(state.scroll_top, max(0, total - height))
            )
        state.scroll_top = start
        return persistent_total, total, start

    def collect_visible(
        self,
        width: int,
        height: int,
        persistent_total: int,
        total: int,
        start: int,
        transient_rendered: list[RichLine],
        transient: Any,
    ) -> list[RichLine]:
        state = self._state
        visible_end = start + height
        entries = state.layout_index_store.entries_from(width, start, visible_end)
        visible_pairs: list[tuple[int, RichLine, Component | None]] = []
        state.layout_index = []
        state.range_starts = []
        for record, block_start, block_end, has_separator in entries:
            rendered = self.cache_lookup(record.block, width)
            if rendered is None:
                continue
            state.layout_index.append((block_start, block_end, record.block))
            state.range_starts.append(block_start)
            if has_separator:
                separator = block_start - 1
                if start <= separator < visible_end:
                    visible_pairs.append((separator, [], None))
            for index, line in enumerate(rendered, start=block_start):
                if start <= index < visible_end:
                    visible_pairs.append((index, line, record.block))
        if transient is not None and transient_rendered:
            transient_start = persistent_total + (1 if persistent_total else 0)
            separator = transient_start - 1
            if start <= separator < visible_end and persistent_total:
                visible_pairs.append((separator, [], None))
            for index, line in enumerate(transient_rendered, start=transient_start):
                if start <= index < visible_end:
                    visible_pairs.append((index, line, None))
        visible_pairs.sort(key=lambda item: item[0])
        visible = [line for _, line, _ in visible_pairs]
        state.line_blocks = [owner for _, _, owner in visible_pairs]
        state.visible_range = (start, min(total, start + len(visible)))
        state.overscan_range = (
            max(0, start - state.overscan),
            min(total, start + height + state.overscan),
        )
        self.capture_anchor(width)
        return visible

    def render(self, width: int, height: int = 0, transient: Any = None) -> list[RichLine]:
        """只物化视口及 overscan 范围内的块，维护行到块映射。"""
        state = self._state
        height = max(0, height)
        width = max(1, width)
        if state.last_width != width and not state.follow:
            state.restore_anchor = True
        state.last_width = width
        if not state.follow and len(state.blocks) > state.last_block_count:
            state.new_output_count += len(state.blocks) - state.last_block_count
        transient_rendered = transient.render(width) if transient is not None else []
        state.layout_stats = {"blocks_inspected": 0, "blocks_materialized": 0, "index_updates": 0}
        before_updates = state.layout_index_store.update_count
        for _ in range(3):
            persistent_total, total, start = self.geometry(width, height, transient_rendered)
            window_start = max(0, start - state.overscan)
            window_end = min(total, start + height + state.overscan)
            entries = state.layout_index_store.entries_from(width, window_start, window_end)
            state.layout_stats["blocks_inspected"] += len(entries)
            changed = False
            for record, block_start, block_end, _ in entries:
                if block_end <= window_start or block_start >= window_end:
                    continue
                if self.cache_lookup(record.block, width) is None:
                    self.cache_block(record.block, width)
                    state.layout_stats["blocks_materialized"] += 1
                    changed = True
            if not changed:
                break
        persistent_total, total, start = self.geometry(width, height, transient_rendered)
        state.last_total = total
        state.layout_stats["index_updates"] = state.layout_index_store.update_count - before_updates
        visible = self.collect_visible(
            width, height, persistent_total, total, start, transient_rendered, transient
        )
        state.last_block_count = len(state.blocks)
        if state.follow:
            state.new_output_count = 0
        return visible

    def restore_anchor_start(self, width: int, height: int, total: int) -> int | None:
        state = self._state
        if state.follow or not state.restore_anchor or state.anchor is None:
            return None
        token, local_row = state.anchor
        position = state.layout_index_store.position(width, token)
        if position is None:
            state.restore_anchor = False
            return None
        block_start, block_height, _ = position
        if block_height <= local_row:
            state.restore_anchor = False
            return None
        state.restore_anchor = False
        return max(0, min(block_start + local_row, max(0, total - height)))

    def capture_anchor(self, width: int) -> None:
        state = self._state
        if state.follow:
            state.anchor = None
            return
        for relative_row, block in enumerate(state.line_blocks):
            if block is None:
                continue
            token = state.layout_index_store.token_for(block)
            if token is None:
                continue
            absolute_row = state.visible_range[0] + relative_row
            mapped = state.layout_index_store.block_at(width, absolute_row)
            local_row = mapped[1] if mapped is not None and mapped[0] is block else 0
            state.anchor = (token, local_row)
            return
        state.anchor = None


__all__ = ["TranscriptLayoutEngine", "TranscriptState"]
