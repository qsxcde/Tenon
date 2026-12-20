"""TUI Transcript：块顺序、布局缓存、滚动与点击映射。"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from ..presentation.blocks import Component
from ..presentation.primitives import RichLine
from .transcript_index import TranscriptLayoutIndex
from .transcript_layout import TranscriptLayoutEngine, TranscriptState
from .transcript_progressive import render_progressive as _render_progressive


class Transcript(Component):
    """聊天区视口:有序子块 + 滚动状态(follow-end)+ 行→块映射(点击命中)。"""

    def __init__(self, *, cache_capacity: int = 512, max_width_variants: int = 3) -> None:
        super().__init__()
        capacity = max(1, int(cache_capacity))
        variants = max(1, int(max_width_variants))
        self._state = TranscriptState(
            cache_capacity=capacity,
            cache_line_capacity=max(64, capacity * 8),
            max_width_variants=variants,
            layout_index_store=TranscriptLayoutIndex(max_width_variants=max_width_variants),
        )
        self._layout = TranscriptLayoutEngine(self._state)

    @property
    def follow(self) -> bool:
        return self._state.follow

    @follow.setter
    def follow(self, value: bool) -> None:
        self._state.follow = value

    @property
    def visible_range(self) -> tuple[int, int]:
        return self._state.visible_range

    @property
    def overscan(self) -> int:
        return self._state.overscan

    @overscan.setter
    def overscan(self, value: int) -> None:
        self._state.overscan = value

    @property
    def overscan_range(self) -> tuple[int, int]:
        return self._state.overscan_range

    @property
    def layout_index(self) -> list[tuple[int, int, Component]]:
        return self._state.layout_index

    @property
    def cache_hits(self) -> int:
        return self._state.cache_hits

    @property
    def cache_misses(self) -> int:
        return self._state.cache_misses

    @property
    def cache_rows(self) -> int:
        return self._layout.cache_rows

    @property
    def layout_stats(self) -> dict[str, int]:
        return self._state.layout_stats

    @property
    def new_output_count(self) -> int:
        return self._state.new_output_count

    @property
    def blocks(self) -> list[Component]:
        return list(self._state.blocks)

    @property
    def block_count(self) -> int:
        return len(self._state.blocks)

    @property
    def cache_entries(self) -> int:
        return len(self._state.layout_cache)

    @property
    def cache_line_capacity(self) -> int:
        return self._state.cache_line_capacity

    def iter_blocks(self):
        return iter(self._state.blocks)

    def append(self, block: Component) -> None:
        self._state.blocks.append(block)
        self._state.layout_index_store.register(block)
        add_listener = getattr(block, "add_touch_listener", None)
        if add_listener is not None:
            add_listener(self._on_block_touched)

    def insert(self, index: int, block: Component) -> None:
        """在指定位置插入块，并同步布局索引中的顺序。"""
        state = self._state
        index = max(0, min(int(index), len(state.blocks)))
        state.blocks.insert(index, block)
        state.layout_index_store.insert(index, block)
        add_listener = getattr(block, "add_touch_listener", None)
        if add_listener is not None:
            add_listener(self._on_block_touched)
        state.layout_index = []
        state.range_starts = []
        state.line_blocks = []

    def _on_block_touched(self, block: Component) -> None:
        state = self._state
        state.layout_index_store.invalidate(block)
        token = state.layout_index_store.token_for(block)
        if token is not None:
            for key in list(state.layout_cache):
                if key[0] == token:
                    del state.layout_cache[key]
        if not state.follow and state.anchor is not None:
            state.restore_anchor = True

    def remove(self, block: Component) -> None:
        """移除一个块并清理其所有宽度/revision 布局缓存。"""
        state = self._state
        removed_index = state.blocks.index(block)
        state.blocks.remove(block)
        remove_listener = getattr(block, "remove_touch_listener", None)
        if remove_listener is not None:
            remove_listener(self._on_block_touched)
        token = state.layout_index_store.token_for(block)
        if state.anchor is not None and state.anchor[0] == token:
            neighbors = state.blocks[removed_index:] + state.blocks[:removed_index]
            replacement = next(
                (state.layout_index_store.token_for(item) for item in neighbors), None
            )
            state.anchor = (replacement, 0) if replacement is not None else None
            state.restore_anchor = state.anchor is not None and not state.follow
        state.layout_index_store.unregister(block)
        for key in list(state.layout_cache):
            if key[0] == token:
                del state.layout_cache[key]
        state.layout_index = []
        state.range_starts = []
        state.line_blocks = []

    def clear(self) -> None:
        """清空聊天区(/clear 命令):重置块与滚动状态。"""
        state = self._state
        for block in state.blocks:
            remove_listener = getattr(block, "remove_touch_listener", None)
            if remove_listener is not None:
                remove_listener(self._on_block_touched)
        state.blocks.clear()
        state.layout_index_store.clear()
        state.follow = True
        state.scroll_top = 0
        state.line_blocks = []
        state.layout_cache.clear()
        state.last_total = 0
        state.last_block_count = 0
        state.new_output_count = 0
        state.visible_range = (0, 0)
        state.layout_index = []
        state.range_starts = []
        state.overscan_range = (0, 0)
        state.anchor = None
        state.restore_anchor = False
        state.last_width = None
        state.layout_stats = {
            "blocks_inspected": 0,
            "blocks_materialized": 0,
            "index_updates": 0,
        }

    def block_at(self, relative_y: int) -> Component | None:
        if 0 <= relative_y < len(self._state.line_blocks):
            return self._state.line_blocks[relative_y]
        return None

    def scroll(self, delta: int) -> None:
        if delta > 0:
            self._state.follow = False
            self._state.restore_anchor = False
        self._state.scroll_top = max(0, self._state.scroll_top - delta)

    def scroll_to_bottom(self) -> None:
        self._state.follow = True
        self._state.scroll_top = 0
        self._state.new_output_count = 0
        self._state.restore_anchor = False

    def all_rich(self, width: int) -> list[RichLine]:
        return self._layout.rows(width)[0]

    def all_lines(self, width: int) -> list[str]:
        return list(self.iter_lines(width))

    def iter_lines(self, width: int):
        return self._layout.iter_lines(width)

    def render(self, width: int, height: int = 0, transient: Any = None) -> list[RichLine]:
        return self._layout.render(width, height, transient=transient)

    async def render_progressive(
        self,
        width: int,
        height: int,
        transient: Any = None,
        *,
        yield_every: int = 32,
        is_current: Callable[[], bool] | None = None,
    ) -> list[RichLine]:
        return await _render_progressive(
            self._state,
            self._layout,
            width,
            height,
            transient=transient,
            yield_every=yield_every,
            is_current=is_current,
        )
