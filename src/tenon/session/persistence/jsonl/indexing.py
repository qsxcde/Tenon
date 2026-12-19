"""Index-facing collaborator for the JSONL file store."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from tenon.session.persistence.codec import _derive_title
from tenon.session.persistence.index import SessionIndex
from tenon.session.persistence.jsonl.context import JsonlStorageContext
from tenon.session.persistence.models import SessionQuery, SessionRef

ScanResult = tuple[dict[str, Any], str, str, str, str, str, bool]


class JsonlIndexer:
    """Connect the JSONL store to its rebuildable metadata index."""

    def __init__(
        self,
        ctx: JsonlStorageContext,
        index: SessionIndex,
        *,
        build_index: Callable[[Path], dict[str, Any]],
        read_valid_index: Callable[[Path], dict[str, Any] | None],
        write_index: Callable[[Path, dict[str, Any]], None],
        scan: Callable[[Path], ScanResult],
        source_fingerprint: Callable[[Path], dict[str, int]] | None = None,
    ) -> None:
        self._ctx = ctx
        self._index = index
        self._build_index_hook = build_index
        self._read_valid_index_hook = read_valid_index
        self._write_index_hook = write_index
        self._scan = scan
        self._source_fingerprint_hook = source_fingerprint or self.source_fingerprint

    def index_path(self, path: Path) -> Path:
        return self._index._index_path(path)

    def source_fingerprint(self, path: Path) -> dict[str, int]:
        return self._index._source_fingerprint(path)

    def new_index(self, path: Path, header: dict[str, Any]) -> dict[str, Any]:
        return self._index.new_index(path, header, source_fingerprint=self._source_fingerprint_hook)

    def build_index(self, path: Path) -> dict[str, Any]:
        return self._index.build(path, source_fingerprint=self._source_fingerprint_hook)

    def apply_index_record(
        self,
        index: dict[str, Any],
        path: Path,
        record: dict[str, Any],
    ) -> dict[str, Any]:
        return self._index.apply_record(
            index,
            path,
            record,
            source_fingerprint=self._source_fingerprint_hook,
        )

    def apply_index_record_detached(
        self,
        index: dict[str, Any],
        path: Path,
        record: dict[str, Any],
    ) -> dict[str, Any]:
        """Apply one record without refreshing the source fingerprint."""
        return self._index.apply_record(
            index,
            path,
            record,
            source_fingerprint=lambda _path: dict(index.get("source") or {}),
        )

    def read_valid_index(self, path: Path) -> dict[str, Any] | None:
        return self._index.read_valid(path, source_fingerprint=self._source_fingerprint_hook)

    def write_index(self, path: Path, index: dict[str, Any]) -> None:
        self._index._write_index(path, index)

    def refresh_index_source(self, path: Path, index: dict[str, Any]) -> dict[str, Any]:
        """Stamp one index with the current on-disk source fingerprint."""
        index["source"] = self._source_fingerprint_hook(path)
        return index

    def invalidate_index(self, path: Path) -> None:
        self._index.invalidate(path)

    def safe_write_index(self, path: Path, index: dict[str, Any]) -> None:
        try:
            self._write_index_hook(path, index)
        except Exception:
            self.invalidate_index(path)

    def index_for_read(self, path: Path) -> dict[str, Any] | None:
        with self._ctx.lock_for(path):
            index = self._read_valid_index_hook(path)
            if index is not None:
                return index
            try:
                index = self._build_index_hook(path)
            except Exception:
                return None
            self.safe_write_index(path, index)
            return index

    def ref_from_index(self, index: dict[str, Any], session_id: str) -> SessionRef:
        return self._index.ref_from_index(index, session_id)

    def get(self, session_id: str) -> SessionRef | None:
        path = self._ctx.path(session_id)
        if not path.exists() or path.is_symlink():
            return None
        index = self.index_for_read(path)
        if index is not None:
            return self.ref_from_index(index, session_id)
        header, first_user, last_name, model, effort, last_activity_at, archived = self._scan(path)
        return SessionRef(
            id=header.get("id", session_id),
            timestamp=header.get("timestamp", ""),
            cwd=header.get("cwd", ""),
            last_activity_at=(
                last_activity_at or header.get("lastActivityAt") or header.get("timestamp", "")
            ),
            parent_session=header.get("parentSession"),
            model=model,
            effort=effort,
            title=_derive_title(last_name, first_user),
            status="idle",
            archived=archived,
        )

    def list(self, query: SessionQuery | None = None) -> list[SessionRef]:
        if not self._ctx.directory.exists():
            return []
        refs: list[SessionRef] = []
        effective_query = query or SessionQuery()
        for path in self._ctx.directory.glob("*.jsonl"):
            try:
                ref = self.get(path.stem)
            except ValueError:
                continue
            if ref is not None and effective_query.matches(ref):
                refs.append(ref)
        refs.sort(key=lambda ref: (ref.last_activity_at or ref.timestamp, ref.id))
        return refs


__all__ = ["JsonlIndexer", "ScanResult"]
