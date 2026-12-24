"""OpsMesh 2.2.1 regression: boot on a database created by an older version.

The bug (user-reported, 2026-12-25): ``_init_sqlite_schema`` ran the guarded
column ALTERs AFTER the schema script. The schema script contains
``CREATE INDEX IF NOT EXISTS idx_leads_source_ref ON leads(source_ref)``;
on a local ``opsmesh.db`` created before that column existed, the index
creation aborted the ENTIRE script with::

    sqlite3.OperationalError: no such column: source_ref
    ERROR: Application startup failed. Exiting.

The fix: the ALTER migrations run BEFORE the schema script. These tests pin
that ordering by booting against a Stage-B-vintage database (missing
lead_type / website / source_submission_id / source_ref / notes / score),
a 2.1-vintage database, and a fresh database — every path must boot cleanly
and be idempotent (a second boot must also succeed).
"""

from __future__ import annotations

import sqlite3

import aiosqlite

from opsmesh.adapters.db.connection import init_db


# The `leads` table as an early (Stage B) OPSMESH created it — only the
# original columns. Missing: website, lead_type, notes, score,
# source_submission_id, source_ref, disposition_reason.
LEADS_TABLE_STAGE_B = """
CREATE TABLE IF NOT EXISTS leads (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    workspace_id TEXT NOT NULL,
    lead_id TEXT NOT NULL,
    company_name TEXT,
    contact_email TEXT,
    contact_name TEXT,
    phone TEXT,
    source TEXT NOT NULL,
    disposition TEXT NOT NULL DEFAULT 'new',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""

# The `leads` table as 2.1 created it: has everything except notes/score.
LEADS_TABLE_2_1 = """
CREATE TABLE IF NOT EXISTS leads (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    workspace_id TEXT NOT NULL,
    lead_id TEXT NOT NULL,
    company_name TEXT,
    contact_email TEXT,
    contact_name TEXT,
    phone TEXT,
    website TEXT,
    lead_type TEXT NOT NULL DEFAULT 'company',
    source TEXT NOT NULL,
    source_submission_id TEXT,
    source_ref TEXT,
    disposition TEXT NOT NULL DEFAULT 'new',
    disposition_reason TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(workspace_id, source_submission_id)
);
"""


def _make_db(path: str, vintage: str) -> None:
    """Create a DB whose `leads` table has the given vintage's shape."""
    sql = LEADS_TABLE_STAGE_B if vintage == "stage_b" else LEADS_TABLE_2_1
    with sqlite3.connect(path) as conn:
        conn.execute(sql)
        if vintage == "stage_b":
            conn.execute(
                "INSERT INTO leads (workspace_id, lead_id, company_name,"
                " contact_email, source, disposition, created_at, updated_at)"
                " VALUES ('ws_default', 'lead_old_1', 'Acme Ltd',"
                " 'founder@acme.example', 'manual', 'new',"
                " '2026-11-01T00:00:00+00:00', '2026-11-01T00:00:00+00:00')"
            )
        else:
            conn.execute(
                "INSERT INTO leads (workspace_id, lead_id, company_name,"
                " contact_email, source, source_submission_id, source_ref,"
                " disposition, created_at, updated_at)"
                " VALUES ('ws_default', 'lead_old_1', 'Acme Ltd',"
                " 'founder@acme.example', 'webhook', 'sub_001', 'src_001',"
                " 'new', '2026-11-01T00:00:00+00:00', '2026-11-01T00:00:00+00:00')"
            )
        conn.commit()


async def _columns_and_indexes(db_path: str, table: str = "leads"):
    async with aiosqlite.connect(db_path) as conn:
        cur = await conn.execute(f"PRAGMA table_info({table})")
        columns = {row[1] for row in await cur.fetchall()}
        cur = await conn.execute(f"PRAGMA index_list({table})")
        indexes = {row[1] for row in await cur.fetchall()}
    return columns, indexes


class TestBootMigration:
    """Boot (init_db) must succeed on every database vintage."""

    async def test_boot_on_stage_b_database(self, tmp_path) -> None:
        """The exact user failure class: old DB missing source_ref (and more)."""
        db = str(tmp_path / "stageb.db")
        _make_db(db, vintage="stage_b")

        # Before the fix this raised:
        #   sqlite3.OperationalError: no such column: source_ref
        await init_db(database_path=db)

        columns, indexes = await _columns_and_indexes(db)
        expected = {
            "website", "lead_type", "notes", "score",
            "source_submission_id", "source_ref", "disposition_reason",
        }
        assert expected <= columns
        assert "idx_leads_source_ref" in indexes

        # The pre-existing row survives the migration untouched.
        async with aiosqlite.connect(db) as conn:
            cur = await conn.execute("SELECT COUNT(*) FROM leads")
            assert (await cur.fetchone())[0] == 1

    async def test_boot_on_2_1_database(self, tmp_path) -> None:
        """2.1-vintage DB (has source_ref, lacks notes/score)."""
        db = str(tmp_path / "v21.db")
        _make_db(db, vintage="2_1")

        await init_db(database_path=db)

        columns, _ = await _columns_and_indexes(db)
        assert {"source_ref", "notes", "score"} <= columns

    async def test_boot_on_fresh_database(self, tmp_path) -> None:
        """Brand-new DB: ALTERs are skipped (no table yet), schema creates all."""
        db = str(tmp_path / "fresh.db")

        await init_db(database_path=db)

        columns, indexes = await _columns_and_indexes(db)
        assert {"source_ref", "notes", "score"} <= columns
        assert "idx_leads_source_ref" in indexes

    async def test_boot_is_idempotent(self, tmp_path) -> None:
        """Second boot on a migrated DB must also succeed (duplicate-column
        ALTERs swallowed, CREATE IF NOT EXISTS no-ops)."""
        db = str(tmp_path / "twice.db")
        _make_db(db, vintage="stage_b")

        await init_db(database_path=db)  # migrate
        await init_db(database_path=db)  # re-boot — must not raise

        columns, _ = await _columns_and_indexes(db)
        assert {"source_ref", "notes", "score"} <= columns

    async def test_migrated_row_readable_with_new_columns(self, tmp_path) -> None:
        """A LeadStore-shaped SELECT on the migrated old row (including the
        added columns) must work — proves the migration output matches the
        new schema, not just that boot did not crash."""
        db = str(tmp_path / "rw.db")
        _make_db(db, vintage="stage_b")

        await init_db(database_path=db)

        async with aiosqlite.connect(db) as conn:
            cur = await conn.execute(
                "SELECT lead_id, company_name, lead_type, website,"
                " source_submission_id, source_ref, notes, score"
                " FROM leads WHERE workspace_id = 'ws_default'"
            )
            row = await cur.fetchone()
        assert row is not None
        assert row[0] == "lead_old_1"
        assert row[1] == "Acme Ltd"
        # Columns added by migration: NULL for the pre-existing row.
        assert row[2] == "company"      # lead_type (with its DEFAULT)
        assert row[3] is None           # website
        assert row[4] is None           # source_submission_id
        assert row[5] is None           # source_ref
        assert row[6] is None           # notes
        assert row[7] is None           # score


__all__ = ["TestBootMigration"]
