"""协作式 Transcript 视口准备函数。"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

from ..presentation.primitives import RichLine
from .transcript_layout import TranscriptLayoutEngine, TranscriptState


async def render_progressive(
    state: TranscriptState,
    layout: TranscriptLayoutEngine,
    width: int,
    height: int,
    transient: Any = None,
    *,
    yield_every: int = 32,
    is_current: Callable[[], bool] | None = None,
) -> list[RichLine]:
    """在可见窗口准备期间把控制权让回事件循环。"""
    height = max(0, height)
    width = max(1, width)
    yield_every = max(1, yield_every)
    if state.last_width != width and not state.follow:
        state.restore_anchor = True
    state.last_width = width
    if not state.follow and len(state.blocks) > state.last_block_count:
        state.new_output_count += len(state.blocks) - state.last_block_count
    transient_rendered = transient.render(width) if transient is not None else []
    state.layout_stats = {"blocks_inspected": 0, "blocks_materialized": 0, "index_updates": 0}
    before_updates = state.layout_index_store.update_count
    for _ in range(3):
        if is_current is not None and not is_current():
            return []
        persistent_total, total, start = layout.geometry(width, height, transient_rendered)
        window_start = max(0, start - state.overscan)
        window_end = min(total, start + height + state.overscan)
        entries = state.layout_index_store.entries_from(width, window_start, window_end)
        state.layout_stats["blocks_inspected"] += len(entries)
        changed = False
        for index, (record, block_start, block_end, _) in enumerate(entries, start=1):
            if block_end > window_start and block_start < window_end:
                if layout.cache_lookup(record.block, width) is None:
                    await _cache_block_progressive(state, layout, record.block, width, yield_every)
                    state.layout_stats["blocks_materialized"] += 1
                    changed = True
            if index % yield_every == 0:
                await asyncio.sleep(0)
                if is_current is not None and not is_current():
                    return []
        if not changed:
            break

    persistent_total, total, start = layout.geometry(width, height, transient_rendered)
    if is_current is not None and not is_current():
        return []
    state.last_total = total
    state.layout_stats["index_updates"] = state.layout_index_store.update_count - before_updates
    visible = layout.collect_visible(
        width, height, persistent_total, total, start, transient_rendered, transient
    )
    state.last_block_count = len(state.blocks)
    if state.follow:
        state.new_output_count = 0
    return visible


async def _cache_block_progressive(
    state: TranscriptState,
    layout: TranscriptLayoutEngine,
    block: Any,
    width: int,
    yield_every: int,
) -> list[RichLine]:
    """Render one visible block cooperatively when it supports chunking."""
    progressive = getattr(block, "render_progressive", None)
    if progressive is None:
        return layout.cache_block(block, width)
    revision = int(getattr(block, "revision", 0))
    rendered = await progressive(width, yield_every=yield_every)
    if revision == int(getattr(block, "revision", 0)):
        layout.cache_store(block, width, rendered)
    state.cache_misses += 1
    return rendered


__all__ = ["render_progressive"]
