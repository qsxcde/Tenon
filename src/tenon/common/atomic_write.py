"""原子文本写入:临时文件 → (flush/fsync) → ``os.replace``。

本项目有三处替换式写文件(会话索引、checkpoint 索引、``~/.tenon/.env``),持久性
与权限语义必须一致;让每层各写一份"原子写"只会得到细节互相漂移的多份实现,因此
统一收敛到本模块。

分层约束:``common/`` 是叶子包,只允许 import 标准库;各业务层(app/core/session/
ai/tools)都可以依赖它,它不得反向依赖任何 ``tenon.*`` 业务层。契约测试
``tests/contracts/test_common_leaf.py`` 强制这一点。
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

__all__ = ["atomic_write_text"]


def atomic_write_text(
    path: Path,
    text: str,
    *,
    fsync: bool = True,
    mode: int | None = None,
) -> None:
    """Write ``text`` to ``path`` atomically, replacing any existing file.

    ``fsync=True`` flushes file contents to disk before the rename, so a crash
    leaves either the old file or the complete new one.  ``mode`` is applied to
    the temporary file on POSIX before the rename, which keeps the target's
    permission bits stable across replacements.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    temp = Path(temp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(text)
            stream.flush()
            if fsync:
                os.fsync(stream.fileno())
        if mode is not None and os.name != "nt":
            os.chmod(temp, mode)
        os.replace(temp, path)
    except BaseException:
        temp.unlink(missing_ok=True)
        raise
