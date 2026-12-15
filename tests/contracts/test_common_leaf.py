"""common/ 叶子包契约:只允许标准库导入,模块准入需显式登记。

``common/`` 是各业务层都可依赖的工具包,一旦它 import 了某个 ``tenon.*`` 层,
依赖方向就会出现反向边,分层矩阵随之失效。准入条件:被 ≥2 层使用、零状态。
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

import pytest

COMMON_ROOT = Path(__file__).resolve().parents[2] / "src" / "tenon" / "common"

#: 允许出现在 common/ 的模块(新增前先确认准入条件并在此登记)。
ALLOWED_MODULES = {"__init__", "atomic_write"}

PY_FILES = sorted(p for p in COMMON_ROOT.rglob("*.py") if "__pycache__" not in str(p))


def _rel(path: Path) -> str:
    return path.relative_to(COMMON_ROOT).as_posix()


def _top_level_imports(tree: ast.Module) -> list[tuple[int, str]]:
    """绝对 import 的顶层模块名;相对导入记为 ``"."``(叶子包不允许)。"""
    names: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.extend((node.lineno, alias.name.split(".")[0]) for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                names.append((node.lineno, "."))
            elif node.module:
                names.append((node.lineno, node.module.split(".")[0]))
    return names


def test_scan_has_content() -> None:
    """扫描到 common/ 下的模块(防空转:目录改名后规则静默失效)。"""
    assert len(PY_FILES) >= 2
    assert COMMON_ROOT / "atomic_write.py" in PY_FILES


@pytest.mark.parametrize("path", PY_FILES, ids=_rel)
def test_common_imports_only_stdlib(path: Path) -> None:
    """common/ 只允许标准库(尤其不得 import 任何 ``tenon.*`` 业务层)。"""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    violations = [
        f"第 {lineno} 行 import {name}"
        for lineno, name in _top_level_imports(tree)
        if name not in sys.stdlib_module_names
    ]
    assert not violations, f"{_rel(path)} 违反叶子包约束: {violations}"


def test_common_module_whitelist() -> None:
    """新增 common/ 模块需先确认准入条件并登记,避免退化为杂物间。"""
    extra = {path.stem for path in PY_FILES} - ALLOWED_MODULES
    assert not extra, f"common/ 出现未登记模块: {sorted(extra)}"
