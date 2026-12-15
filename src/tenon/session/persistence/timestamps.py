"""会话持久化共用的时间戳。

单点实现:会话 header、内存后端与 Subagent 记录都用同一个毫秒精度 ISO
本地时间,保证同秒创建的对象在列表排序中有稳定次序。
"""

from __future__ import annotations

import time

__all__ = ["now_iso"]


def now_iso() -> str:
    """ISO 本地时间(毫秒精度,保证同秒创建的会话列表排序稳定)。"""
    return (
        time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime())
        + f".{int(time.time() * 1000) % 1000:03d}"
    )
