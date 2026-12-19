"""Mixin + Host 桩类零容忍契约：全仓已清零，禁止重新引入。

扫描 ``src/tenon/`` 的 AST：
- 禁止任何 ``host.py`` / ``*_host.py`` 桩文件；
- 禁止任何 ``*Mixin`` 类以及传递继承 ``*Host`` 桩类的水平切分基类。
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

pytestmark = pytest.mark.contract

SRC_ROOT = Path(__file__).resolve().parents[2] / "src" / "tenon"

#: Host 桩文件白名单已永久清零，禁止新增。
ALLOWED_HOST_FILES: frozenset[str] = frozenset()

#: 水平切分基类（*Mixin 或继承 *Host 的基类）白名单已永久清零，禁止新增。
ALLOWED_HORIZONTAL_BASES: frozenset[tuple[str, str]] = frozenset()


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
        if key[0] not in host_files and ("Mixin" in key[1] or _inherits_host(key))
    }
    return host_files, horizontal


def test_scan_has_content() -> None:
    """防止目录变动导致扫描空转。"""
    py_count = sum(1 for p in SRC_ROOT.rglob("*.py") if "__pycache__" not in str(p))
    assert py_count >= 200


def test_host_file_ratchet() -> None:
    """禁止新增 Host 桩文件。"""
    actual_hosts, _ = _scan_inventory()
    added = sorted(actual_hosts - ALLOWED_HOST_FILES)
    assert not added, f"检测到新增 Host 桩文件: {added}"


def test_horizontal_base_ratchet() -> None:
    """禁止新增 *Mixin 或继承 Host 的水平切分基类。"""
    _, actual_horizontal = _scan_inventory()
    added = sorted(actual_horizontal - ALLOWED_HORIZONTAL_BASES)
    assert not added, f"检测到新增 Mixin/Host 派生基类: {added}"
