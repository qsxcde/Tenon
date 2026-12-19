"""Public JSONL file-backed session store facade."""

from __future__ import annotations

import builtins
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from tenon.core.contracts.messages import Message
from tenon.session.persistence.index import SessionIndex
from tenon.session.persistence.jsonl.context import JsonlStorageContext
from tenon.session.persistence.jsonl.forking import JsonlForker
from tenon.session.persistence.jsonl.indexing import JsonlIndexer, ScanResult
from tenon.session.persistence.jsonl.reading import JsonlReader
from tenon.session.persistence.jsonl.recovery import JsonlRecoveryInspector
from tenon.session.persistence.jsonl.writing import JsonlWriter
from tenon.session.persistence.locking import path_lock
from tenon.session.persistence.models import (
    CompactionEntry,
    CompactionState,
    SessionQuery,
    SessionRecoveryReport,
    SessionRef,
    SubagentRunRecord,
    UsageStats,
)
from tenon.session.persistence.timestamps import now_iso


class JsonFileStore:
    """Store sessions as append-only JSONL files with a derived index."""

    def __init__(self, directory: str | Path) -> None:
        self._directory = Path(directory)
        self._lock_for = path_lock
        self._index = SessionIndex(
            self._directory,
            lambda path: self._iter_entries(path),
            self._lock_for,
            self._private_dir,
        )
        ctx = JsonlStorageContext(
            directory=self._directory,
            lock_for=self._lock_for,
            path=self._path,
            now=self._now,
            chmod_private=self._chmod_private,
            private_dir=self._private_dir,
        )
        self._indexer = JsonlIndexer(
            ctx,
            self._index,
            build_index=lambda path: self._build_index(path),
            read_valid_index=lambda path: self._read_valid_index(path),
            write_index=lambda path, index: self._write_index(path, index),
            scan=lambda path: self._scan(path),
            source_fingerprint=lambda path: self._source_fingerprint(path),
        )
        self._reader = JsonlReader(
            ctx,
            self._indexer,
            iter_entries=lambda path: self._iter_entries(path),
        )
        self._writer = JsonlWriter(
            ctx,
            self._indexer,
            build_index=lambda path: self._build_index(path),
            read_valid_index=lambda path: self._read_valid_index(path),
            append_message=lambda sid, message: self.append_message(sid, message),
            append_usage=lambda sid, usage: self.append_usage(sid, usage),
            set_meta=lambda sid, key, value: self.set_meta(sid, key, value),
        )
        self._recovery = JsonlRecoveryInspector(
            ctx,
            self._indexer,
            read_valid_index=lambda path: self._read_valid_index(path),
        )
        self._forker = JsonlForker(
            ctx,
            self._indexer,
            iter_entries=lambda path: self._iter_entries(path),
            build_index=lambda path: self._build_index(path),
        )

    def _path(self, session_id: str) -> Path:
        return self._directory / f"{session_id}.jsonl"

    @staticmethod
    def _now() -> str:
        return _now()

    @staticmethod
    def _chmod_private(path: Path) -> None:
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass

    def _private_dir(self) -> None:
        try:
            os.chmod(self._directory, 0o700)
        except OSError:
            pass

    def _iter_entries(self, path: Path) -> Iterator[dict[str, Any]]:
        return self._reader.iter_entries(path)

    def _scan(self, path: Path) -> ScanResult:
        return self._reader.scan(path)

    def _build_index(self, path: Path) -> dict[str, Any]:
        return self._indexer.build_index(path)

    def _read_valid_index(self, path: Path) -> dict[str, Any] | None:
        return self._indexer.read_valid_index(path)

    def _write_index(self, path: Path, index: dict[str, Any]) -> None:
        self._indexer.write_index(path, index)

    def _source_fingerprint(self, path: Path) -> dict[str, int]:
        return self._indexer.source_fingerprint(path)

    def get(self, session_id: str) -> SessionRef | None:
        return self._indexer.get(session_id)

    def list(self, query: SessionQuery | None = None) -> builtins.list[SessionRef]:
        return self._indexer.list(query)

    def load_messages(self, session_id: str) -> builtins.list[Message]:
        return self._reader.load_messages(session_id)

    def load_subagent_records(self, session_id: str) -> builtins.list[SubagentRunRecord]:
        return self._reader.load_subagent_records(session_id)

    def load_context(self, session_id: str) -> CompactionState:
        return self._reader.load_context(session_id)

    def get_meta(self, session_id: str, key: str) -> Any | None:
        return self._reader.get_meta(session_id, key)

    def load_usage(self, session_id: str) -> UsageStats:
        return self._reader.load_usage(session_id)

    def create(
        self,
        session_id: str,
        *,
        parent_session: str | None = None,
        cwd: str | None = None,
        model: str | None = None,
        effort: str | None = None,
    ) -> SessionRef:
        return self._writer.create(
            session_id, parent_session=parent_session, cwd=cwd, model=model, effort=effort
        )

    def append_message(self, session_id: str, message: Message) -> None:
        self._writer.append_message(session_id, message)

    def commit_turn(
        self,
        session_id: str,
        messages: builtins.list[Message],
        usage: UsageStats,
        *,
        context_tokens: int | None,
    ) -> None:
        self._writer.commit_turn(session_id, messages, usage, context_tokens=context_tokens)

    def append_compaction(self, session_id: str, entry: CompactionEntry) -> str:
        return self._writer.append_compaction(session_id, entry)

    def append_subagent_record(self, session_id: str, record: SubagentRunRecord) -> None:
        self._writer.append_subagent_record(session_id, record)

    def append_model_change(self, session_id: str, *, model: str = "", effort: str = "") -> None:
        self._writer.append_model_change(session_id, model=model, effort=effort)

    def set_meta(self, session_id: str, key: str, value: Any) -> None:
        self._writer.set_meta(session_id, key, value)

    def archive(self, session_id: str, *, archived: bool = True) -> None:
        self._writer.archive(session_id, archived=archived)

    def delete(self, session_id: str) -> None:
        self._writer.delete(session_id)

    def append_usage(self, session_id: str, usage: dict[str, int]) -> None:
        self._writer.append_usage(session_id, usage)

    def recovery_report(self, session_id: str) -> SessionRecoveryReport:
        return self._recovery.recovery_report(session_id)

    def fork(self, session_id: str, target_message_id: str, new_session_id: str) -> SessionRef:
        return self._forker.fork(session_id, target_message_id, new_session_id)


def _now() -> str:
    """Compatibility clock seam used by persistence contract tests."""
    return now_iso()


__all__ = ["JsonFileStore"]
