"""Shared storage primitives for JSONL store collaborators."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from tenon.session.persistence.locking import PathLock


@dataclass(frozen=True)
class JsonlStorageContext:
    """Explicit path, locking, clock, and permission helpers for JSONL services."""

    directory: Path
    lock_for: Callable[[str | Path], PathLock]
    path: Callable[[str], Path]
    now: Callable[[], str]
    chmod_private: Callable[[Path], None]
    private_dir: Callable[[], None]


__all__ = ["JsonlStorageContext"]
