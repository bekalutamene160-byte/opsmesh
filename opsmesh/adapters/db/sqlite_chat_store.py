"""OPSMESH SQLite Chat Store — durable website-chat conversations.

Backs the ``chat_messages`` table (created idempotently at startup). Same
synchronous-sqlite3 pattern as ``sqlite_activity_stores.py``.
"""

from __future__ import annotations

import sqlite3
from typing import Optional

from opsmesh.adapters.db.connection import get_db_path
from opsmesh.models import utcnow
from opsmesh.services.chatbot import ChatMessage


def _connect() -> sqlite3.Connection:
    db_path = get_db_path()
    if db_path is None:
        raise RuntimeError("Database not initialized — cannot use SQLite chat store")
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.row_factory = sqlite3.Row
    return conn


def _row_to_message(row: sqlite3.Row) -> ChatMessage:
    return ChatMessage(
        id=row["id"],
        workspace_id=row["workspace_id"],
        session_id=row["session_id"],
        role=row["role"],
        content=row["content"],
        lead_id=row["lead_id"],
        created_at=utcnow().fromisoformat(row["created_at"]),
    )


class SQLiteChatStore:
    """Durable chat conversation history backed by the ``chat_messages`` table."""

    async def append(self, message: ChatMessage) -> None:
        conn = _connect()
        try:
            conn.execute(
                """INSERT OR REPLACE INTO chat_messages
                   (id, workspace_id, session_id, role, content, lead_id, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (
                    message.id,
                    message.workspace_id,
                    message.session_id,
                    message.role,
                    message.content,
                    message.lead_id,
                    message.created_at.isoformat(),
                ),
            )
            conn.commit()
        finally:
            conn.close()

    async def history(
        self, workspace_id: str, session_id: str, limit: int = 40
    ) -> list[ChatMessage]:
        conn = _connect()
        try:
            rows = conn.execute(
                """SELECT * FROM chat_messages
                   WHERE workspace_id = ? AND session_id = ?
                   ORDER BY created_at ASC, id ASC""",
                (workspace_id, session_id),
            ).fetchall()
            return [_row_to_message(r) for r in rows[-limit:]]
        finally:
            conn.close()

    async def relink_lead(self, workspace_id: str, session_id: str, lead_id: str) -> int:
        """Attach a lead_id to every message of a session (post-handoff)."""
        conn = _connect()
        try:
            cur = conn.execute(
                """UPDATE chat_messages SET lead_id = ?
                   WHERE workspace_id = ? AND session_id = ?""",
                (lead_id, workspace_id, session_id),
            )
            conn.commit()
            return cur.rowcount
        finally:
            conn.close()

    async def conversations_for_lead(
        self, workspace_id: str, lead_id: str, limit: int = 100
    ) -> list[ChatMessage]:
        conn = _connect()
        try:
            rows = conn.execute(
                """SELECT * FROM chat_messages
                   WHERE workspace_id = ? AND lead_id = ?
                   ORDER BY created_at ASC, id ASC LIMIT ?""",
                (workspace_id, lead_id, limit),
            ).fetchall()
            return [_row_to_message(r) for r in rows]
        finally:
            conn.close()


__all__ = ["SQLiteChatStore"]
