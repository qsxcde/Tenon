"""Metadata projection helpers for the in-memory session backend."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from tenon.core.contracts.messages import Message
from tenon.session.persistence.codec import _derive_title
from tenon.session.persistence.models import SessionRef


def append_model_change(
    sessions: dict[str, SessionRef],
    session_id: str,
    *,
    model: str = "",
    effort: str = "",
) -> None:
    if session_id not in sessions:
        raise ValueError(f"会话不存在: {session_id}")
    ref = sessions[session_id]
    sessions[session_id] = replace(ref, model=model or ref.model, effort=effort or ref.effort)


def set_meta(
    sessions: dict[str, SessionRef],
    meta: dict[str, dict[str, Any]],
    session_id: str,
    key: str,
    value: Any,
) -> None:
    if session_id not in sessions:
        raise ValueError(f"会话不存在: {session_id}")
    meta.setdefault(session_id, {})[key] = value


def get_meta(meta: dict[str, dict[str, Any]], session_id: str, key: str) -> Any | None:
    return meta.get(session_id, {}).get(key)


def ref_with_title(
    sessions: dict[str, SessionRef],
    messages: dict[str, list[Message]],
    meta: dict[str, dict[str, Any]],
    session_id: str,
) -> SessionRef:
    """返回带派生标题的 SessionRef(get/list 时派生,create 时为空)。"""
    base = sessions[session_id]
    metadata = meta.get(session_id, {})
    name = metadata.get("name")
    archived = metadata.get("archived")
    if type(archived) is not bool:
        archived = base.archived
    first_user = next((m.content for m in messages[session_id] if m.role == "user"), "")
    return SessionRef(
        id=base.id,
        timestamp=base.timestamp,
        cwd=base.cwd,
        last_activity_at=base.last_activity_at or base.timestamp,
        parent_session=base.parent_session,
        model=base.model,
        effort=base.effort,
        title=_derive_title(name or "", first_user),
        status=base.status,
        archived=archived,
    )


__all__ = ["append_model_change", "get_meta", "ref_with_title", "set_meta"]
