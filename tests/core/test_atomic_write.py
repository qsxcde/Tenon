"""原子文本写入的行为测试(离线,全部走 tmp_path)。"""

from __future__ import annotations

import os
import sys

import pytest

from tenon.common.atomic_write import atomic_write_text


def test_writes_text_and_replaces_existing_file(tmp_path):
    target = tmp_path / "index.json"
    target.write_text("old", encoding="utf-8")

    atomic_write_text(target, "new\n")

    assert target.read_text(encoding="utf-8") == "new\n"


def test_creates_missing_parent_directory(tmp_path):
    target = tmp_path / "nested" / "deep" / "index.json"

    atomic_write_text(target, "payload\n")

    assert target.read_text(encoding="utf-8") == "payload\n"


def test_applies_private_mode_on_posix(tmp_path):
    if sys.platform == "win32":  # pragma: no cover - 平台分支
        pytest.skip("POSIX 权限语义")
    target = tmp_path / "index.json"

    atomic_write_text(target, "payload\n", mode=0o600)

    assert target.stat().st_mode & 0o777 == 0o600


def test_leaves_no_temporary_file_behind(tmp_path):
    target = tmp_path / "index.json"

    atomic_write_text(target, "payload\n", fsync=False)

    leftovers = [path.name for path in tmp_path.iterdir() if path.suffix == ".tmp"]
    assert leftovers == []


def test_failure_removes_temporary_file(tmp_path, monkeypatch):
    target = tmp_path / "index.json"
    target.write_text("keep", encoding="utf-8")

    def _boom(src, dst):
        raise OSError("replace failed")

    monkeypatch.setattr(os, "replace", _boom)

    with pytest.raises(OSError):
        atomic_write_text(target, "payload\n")

    assert target.read_text(encoding="utf-8") == "keep"
    assert [path.name for path in tmp_path.iterdir() if path.suffix == ".tmp"] == []
