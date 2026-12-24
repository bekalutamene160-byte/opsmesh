"""OPSMESH SQLite Memory Store — durable relationship memory.

Backs the ``lead_memory`` table (created by ``adapters/db/schema.py``, which
runs idempotently at startup for SQLite and Postgres deployments). Uses the
same synchronous-sqlite3 pattern as ``sqlite_activity_stores.py`` (single-row
inserts + simple indexed queries).

Dedup is enforced at the DB level: UNIQUE (workspace_id, lead_id, content_hash)
with INSERT OR IGNORE — the same fact recorded twice is skipped atomically,
even across processes (API + worker share the database).
"""

from __future__ import annotations

import sqlite3
from typing import Optional

from opsmesh.adapters.db.connection import get_db_path
from opsmesh.memory import MemoryKind, MemoryRecord
from opsmesh.models import utcnow


def _connect() -> sqlite3.Connection:
    db_path = get_db_path()
    if db_path is None:
        raise RuntimeError("Database not initialized — cannot use SQLite memory store")
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.row_factory = sqlite3.Row
    return conn


def _row_to_record(row: sqlite3.Row) -> MemoryRecord:
    return MemoryRecord(
        id=row["id"],
        workspace_id=row["workspace_id"],
        lead_id=row["lead_id"],
        run_id=row["run_id"],
        kind=MemoryKind(row["kind"]),
        source=row["source"],
        content=row["content"],
        confidence=row["confidence"],
        created_at=utcnow().fromisoformat(row["created_at"]),
    )


class SQLiteMemoryStore:
    """Durable memory records backed by the ``lead_memory`` table."""

    async def save(self, record: MemoryRecord) -> bool:
        conn = _connect()
        try:
            cur = conn.execute(
                """INSERT OR IGNORE INTO lead_memory
                   (id, workspace_id, lead_id, run_id, kind, source, content,
                    confidence, content_hash, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    record.id,
                    record.workspace_id,
                    record.lead_id,
                    record.run_id,
                    record.kind.value,
                    record.source,
                    record.content,
                    record.confidence,
                    record.content_hash,
                    record.created_at.isoformat(),
                ),
            )
            conn.commit()
            return cur.rowcount > 0  # False when deduplicated by the UNIQUE index
        finally:
            conn.close()

    async def list_for_lead(
        self, workspace_id: str, lead_id: str, limit: int = 20
    ) -> list[MemoryRecord]:
        conn = _connect()
        try:
            rows = conn.execute(
                """SELECT * FROM lead_memory
                   WHERE workspace_id = ? AND lead_id = ?
                   ORDER BY created_at DESC, id DESC
                   LIMIT ?""",
                (workspace_id, lead_id, limit),
            ).fetchall()
            return [_row_to_record(r) for r in rows]
        finally:
            conn.close()

    async def delete_for_lead(
        self, workspace_id: str, lead_id: str, record_id: Optional[str] = None
    ) -> int:
        conn = _connect()
        try:
            if record_id is not None:
                cur = conn.execute(
                    """DELETE FROM lead_memory
                       WHERE id = ? AND workspace_id = ? AND lead_id = ?""",
                    (record_id, workspace_id, lead_id),
                )
            else:
                cur = conn.execute(
                    """DELETE FROM lead_memory
                       WHERE workspace_id = ? AND lead_id = ?""",
                    (workspace_id, lead_id),
                )
            conn.commit()
            return cur.rowcount
        finally:
            conn.close()


__all__ = ["SQLiteMemoryStore"]
