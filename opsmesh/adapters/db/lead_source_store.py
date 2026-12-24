"""
OPSMESH Lead Source Store — persistence for user-created inbound lead sources.

OpsMesh 2.0 (Lead Sources integration): each row is a "connector" the operator
creates in the Integrations portal (e.g., "Website contact form", "Zapier ->
Facebook Lead Ads"). It carries:

  - the ingest token (32 hex chars, embedded in the public hook URL), and
  - per-source delivery stats (accepted / duplicate / suppressed / rejected,
    last_event_at) so the portal can show source health, and
  - an enabled flag (disabled sources reject ingest with 410 Gone).

Architecture:
  - InMemoryLeadSourceStore  — tests + dev (no DB configured)
  - SqliteLeadSourceStore   — SQLite / Postgres via the unified connection
    (same adapter pattern as DatabaseLeadStore: ? placeholders, which the
    Postgres adapter rewrites to $1, $2, ...)

Both implement the same LeadSourceStore Protocol. The factory
create_lead_source_store() picks the right one from the configured backend,
mirroring create_lead_store().
"""

from __future__ import annotations

from typing import Literal, Optional, Protocol

from opsmesh.adapters.db.connection import get_connection, get_db_backend
from opsmesh.models import LeadSourceConfig, utcnow

# Outcome labels for record_event(). They map 1:1 to the counter columns.
EventOutcome = Literal["accepted", "duplicate", "suppressed", "rejected"]


# ---------------------------------------------------------------------------
# LeadSourceStore Protocol
# ---------------------------------------------------------------------------


class LeadSourceStore(Protocol):
    """The lead-source persistence contract."""

    async def save(self, source: LeadSourceConfig) -> None:
        """Insert or update a lead source (upsert by id)."""
        ...

    async def get(self, workspace_id: str, source_id: str) -> Optional[LeadSourceConfig]:
        """Fetch one source. None if not found OR cross-workspace."""
        ...

    async def list_sources(self, workspace_id: str) -> list[LeadSourceConfig]:
        """List a workspace's sources, newest first."""
        ...

    async def find_by_token(self, token: str) -> Optional[LeadSourceConfig]:
        """Resolve a public ingest token -> its source config.

        Token lookups cross workspace boundaries BY DESIGN (the hook URL
        carries no workspace context); the resulting config itself carries
        the workspace_id, which is how the ingest stays workspace-bound.
        """
        ...

    async def delete(self, workspace_id: str, source_id: str) -> bool:
        """Delete a source. Returns True if it existed (and was deleted)."""
        ...

    async def record_event(
        self, workspace_id: str, source_id: str, outcome: EventOutcome
    ) -> None:
        """Increment one delivery counter + set last_event_at.

        Called on EVERY ingest attempt (accepted / duplicate / suppressed /
        rejected) so the portal's per-source stats are always current.
        """
        ...


# ---------------------------------------------------------------------------
# InMemoryLeadSourceStore — tests + dev
# ---------------------------------------------------------------------------


class InMemoryLeadSourceStore:
    """In-memory store. Same contract as the DB-backed store."""

    def __init__(self) -> None:
        self._sources: dict[str, LeadSourceConfig] = {}
        self._by_token: dict[str, str] = {}  # token -> source_id

    async def save(self, source: LeadSourceConfig) -> None:
        source.updated_at = utcnow()
        # Drop stale token mappings for this source id so ROTATION actually
        # revokes the old token (save() would otherwise only add the new
        # mapping and leave the old token resolvable — audit found this).
        stale = [
            tok for tok, sid in self._by_token.items()
            if sid == source.id and tok != source.token
        ]
        for tok in stale:
            self._by_token.pop(tok, None)
        self._sources[source.id] = source
        self._by_token[source.token] = source.id

    async def get(self, workspace_id: str, source_id: str) -> Optional[LeadSourceConfig]:
        s = self._sources.get(source_id)
        if s is None or s.workspace_id != workspace_id:
            return None
        return s

    async def list_sources(self, workspace_id: str) -> list[LeadSourceConfig]:
        items = [s for s in self._sources.values() if s.workspace_id == workspace_id]
        items.sort(key=lambda s: s.created_at, reverse=True)
        return items

    async def find_by_token(self, token: str) -> Optional[LeadSourceConfig]:
        sid = self._by_token.get(token)
        if sid is None:
            return None
        return self._sources.get(sid)

    async def delete(self, workspace_id: str, source_id: str) -> bool:
        s = self._sources.get(source_id)
        if s is None or s.workspace_id != workspace_id:
            return False
        self._by_token.pop(s.token, None)
        del self._sources[source_id]
        return True

    async def record_event(
        self, workspace_id: str, source_id: str, outcome: EventOutcome
    ) -> None:
        s = self._sources.get(source_id)
        if s is None or s.workspace_id != workspace_id:
            return
        setattr(s, outcome, getattr(s, outcome, 0) + 1)
        s.last_event_at = utcnow()
        s.updated_at = utcnow()


# ---------------------------------------------------------------------------
# SqliteLeadSourceStore — SQLite + Postgres (unified connection)
# ---------------------------------------------------------------------------

_COLS = (
    "id, workspace_id, name, kind, token, enabled, accepted, duplicate, "
    "suppressed, rejected, last_event_at, created_at, updated_at"
)


class SqliteLeadSourceStore:
    """DB-backed lead-source store (SQLite or Postgres via get_connection)."""

    async def save(self, source: LeadSourceConfig) -> None:
        source.updated_at = utcnow()
        async with get_connection() as conn:
            cursor = await conn.execute(
                "SELECT id FROM lead_sources WHERE id = ?", (source.id,)
            )
            existing = await cursor.fetchone()
            await cursor.close()

            if existing:
                await conn.execute(
                    """UPDATE lead_sources SET
                        workspace_id = ?, name = ?, kind = ?, token = ?,
                        enabled = ?, accepted = ?, duplicate = ?,
                        suppressed = ?, rejected = ?, last_event_at = ?,
                        created_at = ?, updated_at = ?
                       WHERE id = ?""",
                    (
                        source.workspace_id, source.name, source.kind, source.token,
                        1 if source.enabled else 0,
                        source.accepted, source.duplicate, source.suppressed,
                        source.rejected,
                        source.last_event_at.isoformat() if source.last_event_at else None,
                        source.created_at.isoformat(),
                        source.updated_at.isoformat(),
                        source.id,
                    ),
                )
            else:
                await conn.execute(
                    """INSERT INTO lead_sources (
                        id, workspace_id, name, kind, token, enabled,
                        accepted, duplicate, suppressed, rejected,
                        last_event_at, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        source.id, source.workspace_id, source.name, source.kind,
                        source.token, 1 if source.enabled else 0,
                        source.accepted, source.duplicate, source.suppressed,
                        source.rejected,
                        source.last_event_at.isoformat() if source.last_event_at else None,
                        source.created_at.isoformat(),
                        source.updated_at.isoformat(),
                    ),
                )
            await conn.commit()

    async def get(self, workspace_id: str, source_id: str) -> Optional[LeadSourceConfig]:
        async with get_connection() as conn:
            cursor = await conn.execute(
                f"SELECT {_COLS} FROM lead_sources "
                "WHERE id = ? AND workspace_id = ?",
                (source_id, workspace_id),
            )
            row = await cursor.fetchone()
            await cursor.close()
            if row is None:
                return None
            return _row_to_source(row)

    async def list_sources(self, workspace_id: str) -> list[LeadSourceConfig]:
        async with get_connection() as conn:
            cursor = await conn.execute(
                f"SELECT {_COLS} FROM lead_sources WHERE workspace_id = ? "
                "ORDER BY created_at DESC",
                (workspace_id,),
            )
            rows = await cursor.fetchall()
            await cursor.close()
            return [_row_to_source(r) for r in rows]

    async def find_by_token(self, token: str) -> Optional[LeadSourceConfig]:
        if not token:
            return None
        async with get_connection() as conn:
            cursor = await conn.execute(
                f"SELECT {_COLS} FROM lead_sources WHERE token = ?",
                (token,),
            )
            row = await cursor.fetchone()
            await cursor.close()
            if row is None:
                return None
            return _row_to_source(row)

    async def delete(self, workspace_id: str, source_id: str) -> bool:
        async with get_connection() as conn:
            cursor = await conn.execute(
                "DELETE FROM lead_sources WHERE id = ? AND workspace_id = ?",
                (source_id, workspace_id),
            )
            removed = cursor.rowcount if hasattr(cursor, "rowcount") else None
            await cursor.close()
            await conn.commit()
            return bool(removed)

    async def record_event(
        self, workspace_id: str, source_id: str, outcome: EventOutcome
    ) -> None:
        if outcome not in ("accepted", "duplicate", "suppressed", "rejected"):
            raise ValueError(f"Unknown event outcome: {outcome}")
        async with get_connection() as conn:
            await conn.execute(
                f"UPDATE lead_sources SET {outcome} = {outcome} + 1, "
                "last_event_at = ?, updated_at = ? "
                "WHERE id = ? AND workspace_id = ?",
                (
                    utcnow().isoformat(),
                    utcnow().isoformat(),
                    source_id,
                    workspace_id,
                ),
            )
            await conn.commit()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _row_to_source(row) -> LeadSourceConfig:
    """Convert a DB row (13 columns, _COLS order) to a LeadSourceConfig."""
    from datetime import datetime

    def _parse_dt(s):
        if not s:
            return None
        try:
            return datetime.fromisoformat(s)
        except (ValueError, TypeError):
            return None

    def _parse_dt_or_now(s):
        return _parse_dt(s) or utcnow()

    return LeadSourceConfig(
        id=row[0],
        workspace_id=row[1],
        name=row[2],
        kind=row[3] or "webhook",
        token=row[4],
        enabled=bool(row[5]),
        accepted=row[6] or 0,
        duplicate=row[7] or 0,
        suppressed=row[8] or 0,
        rejected=row[9] or 0,
        last_event_at=_parse_dt(row[10]),
        created_at=_parse_dt_or_now(row[11]),
        updated_at=_parse_dt_or_now(row[12]),
    )


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------


def create_lead_source_store() -> LeadSourceStore:
    """Return the right LeadSourceStore for the configured backend.

    - memory (dev/test): InMemoryLeadSourceStore
    - sqlite / postgres: SqliteLeadSourceStore
    """
    backend = get_db_backend()
    if backend == "memory":
        return InMemoryLeadSourceStore()
    return SqliteLeadSourceStore()


__all__ = [
    "LeadSourceStore",
    "InMemoryLeadSourceStore",
    "SqliteLeadSourceStore",
    "create_lead_source_store",
    "EventOutcome",
]
