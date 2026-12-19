"""Recovery reporting helper for the in-memory session backend."""

from __future__ import annotations

from tenon.core.contracts.messages import Message
from tenon.session.persistence.models import (
    RecoveryDiagnostic,
    SessionRecoveryReport,
    SessionRef,
)


def build_memory_recovery_report(
    sessions: dict[str, SessionRef],
    messages: dict[str, list[Message]],
    session_id: str,
) -> SessionRecoveryReport:
    """Build the same recovery report contract as the JSONL backend."""
    if not isinstance(session_id, str) or not session_id or "/" in session_id or "\\" in session_id:
        return SessionRecoveryReport(
            str(session_id),
            "unavailable",
            (
                RecoveryDiagnostic(
                    "invalid_session_id",
                    "会话 id 格式无效",
                    "未读取任何会话数据",
                    "请使用列表中的单组件会话 id",
                ),
            ),
        )
    if session_id not in sessions:
        return SessionRecoveryReport(
            session_id,
            "unavailable",
            (
                RecoveryDiagnostic(
                    "missing_session",
                    f"会话不存在: {session_id}",
                    "没有可恢复的数据",
                    "请检查会话 id，或新建会话",
                ),
            ),
        )
    return SessionRecoveryReport(
        session_id,
        "healthy",
        valid_message_count=len(messages.get(session_id, [])),
    )


__all__ = ["build_memory_recovery_report"]
