"""Stage B Phase 4 regression tests: durable SQLite activity stores.

Verifies that the sent_email, lead_history, and contact_policy stores persist
across store instances (simulating a process restart) when a SQLite DB is
configured.
"""

from __future__ import annotations

import os
import tempfile

import pytest

from opsmesh.adapters.db.connection import configure_backend, reset_db_state, init_db
from opsmesh.models import LeadHistoryEvent, SentEmail


@pytest.fixture
def sqlite_db(tmp_path, monkeypatch):
    """Configure a fresh SQLite backend for each test."""
    reset_db_state()
    db_path = str(tmp_path / "test_activity.db")
    configure_backend(database_path=db_path, database_url=None)
    # init_db is async — run it via asyncio.run (fresh loop per call).
    import asyncio
    asyncio.run(init_db(database_path=db_path, database_url=None))
    yield db_path
    reset_db_state()


class TestSQLiteSentEmailStore:
    @pytest.mark.asyncio
    async def test_sent_email_persists_across_instances(self, sqlite_db):
        """A sent-email saved by one store instance is visible to a fresh
        instance (simulating a process restart)."""
        from opsmesh.adapters.db.sqlite_activity_stores import SQLiteSentEmailStore

        # Instance 1 (the worker's specialist writes here).
        store1 = SQLiteSentEmailStore()
        email = SentEmail(
            workspace_id="ws_1", lead_id="lead_1", run_id="run_1",
            recipient="founder@acme.com", from_address="OpsMesh <onboarding@resend.dev>",
            subject="Hello", body="Body content", status="sent",
            provider_message_id="msg_001",
        )
        await store1.save(email)

        # Instance 2 (the API's Activity endpoint reads here after restart).
        store2 = SQLiteSentEmailStore()
        emails, total = await store2.list_recent("ws_1", limit=10)
        assert total == 1
        assert emails[0].recipient == "founder@acme.com"
        assert emails[0].subject == "Hello"

        # get_by_lead + get_by_run
        by_lead = await store2.get_by_lead("ws_1", "lead_1")
        assert len(by_lead) == 1
        by_run = await store2.get_by_run("ws_1", "run_1")
        assert len(by_run) == 1

    @pytest.mark.asyncio
    async def test_webhook_delivery_lifecycle(self, sqlite_db):
        """OpsMesh 2.3: get_by_message_id + update_delivery_status (the
        Resend delivery-webhook write path), persisted across instances."""
        from opsmesh.adapters.db.sqlite_activity_stores import SQLiteSentEmailStore
        from opsmesh.models import utcnow

        store = SQLiteSentEmailStore()
        email = SentEmail(
            workspace_id="ws_1", lead_id="lead_1", run_id="run_1",
            recipient="founder@acme.com",
            from_address="OpsMesh <onboarding@resend.dev>",
            subject="Hello", body="Body", status="sent",
            provider_message_id="resend-abc-123",
        )
        await store.save(email)

        # Webhook lookup by provider message id
        found = await store.get_by_message_id("resend-abc-123")
        assert found is not None
        assert found.lead_id == "lead_1"
        assert await store.get_by_message_id("no-such-id") is None

        # delivered event
        assert await store.update_delivery_status(
            found.id, "delivered", last_event_at=utcnow()
        ) is True
        assert await store.update_delivery_status("se_missing", "x") is False

        # opened event (advance), visible to a FRESH instance (durability)
        store2 = SQLiteSentEmailStore()
        found2 = await store2.get_by_message_id("resend-abc-123")
        assert found2.status == "delivered"
        assert found2.last_event_at is not None
        await store2.update_delivery_status(found2.id, "opened", last_event_at=utcnow())

        store3 = SQLiteSentEmailStore()
        final = await store3.get_by_message_id("resend-abc-123")
        assert final.status == "opened"
        assert final.last_event_at is not None

    @pytest.mark.asyncio
    async def test_pre_23_database_migrates_last_event_at(self, tmp_path, monkeypatch):
        """A database created by 2.2.x (no last_event_at column) must gain the
        column at startup via the guarded-ALTER migration, then accept
        webhook status updates."""
        import sqlite3

        from opsmesh.adapters.db.connection import (
            configure_backend, init_db, reset_db_state,
        )

        reset_db_state()
        db_path = str(tmp_path / "pre_23.db")
        # Simulate a 2.2 schema: sent_emails WITHOUT last_event_at.
        conn = sqlite3.connect(db_path)
        conn.execute(
            """CREATE TABLE sent_emails (
                id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL,
                lead_id TEXT NOT NULL, run_id TEXT NOT NULL,
                recipient TEXT NOT NULL, from_address TEXT NOT NULL,
                subject TEXT NOT NULL, body TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'sent',
                provider_message_id TEXT, lead_type TEXT NOT NULL DEFAULT 'company',
                sent_at TEXT NOT NULL)"""
        )
        conn.commit()
        conn.close()

        configure_backend(database_path=db_path, database_url=None)
        await init_db(database_path=db_path, database_url=None)
        try:
            from opsmesh.adapters.db.sqlite_activity_stores import SQLiteSentEmailStore

            store = SQLiteSentEmailStore()
            email = SentEmail(
                workspace_id="ws_1", lead_id="lead_1", run_id="run_1",
                recipient="founder@acme.com",
                from_address="OpsMesh <onboarding@resend.dev>",
                subject="Hello", body="Body", status="sent",
                provider_message_id="resend-old-1",
            )
            await store.save(email)
            found = await store.get_by_message_id("resend-old-1")
            assert found is not None
            assert await store.update_delivery_status(
                found.id, "delivered", last_event_at=None
            ) is True
        finally:
            reset_db_state()


class TestSQLiteLeadHistoryStore:
    @pytest.mark.asyncio
    async def test_history_persists_across_instances(self, sqlite_db):
        """A history event saved by one instance is visible to a fresh one."""
        from opsmesh.adapters.db.sqlite_activity_stores import SQLiteLeadHistoryStore

        store1 = SQLiteLeadHistoryStore()
        event = LeadHistoryEvent(
            workspace_id="ws_1", lead_id="lead_1", run_id="run_1",
            event_type="send", summary="Email sent: Hello -> founder@acme.com",
            detail="Body content preview",
        )
        await store1.save(event)

        store2 = SQLiteLeadHistoryStore()
        by_lead = await store2.list_by_lead("ws_1", "lead_1")
        assert len(by_lead) == 1
        assert by_lead[0].event_type == "send"
        assert "Email sent" in by_lead[0].summary

        recent, total = await store2.list_recent("ws_1", limit=10)
        assert total == 1


class TestSQLiteContactPolicyStore:
    def test_suppression_persists_across_instances(self, sqlite_db):
        """A suppressed email added by one instance is recognized by a fresh one."""
        from opsmesh.adapters.db.sqlite_activity_stores import SQLiteContactPolicyStore

        store1 = SQLiteContactPolicyStore()
        store1.add("ws_1", "bounced@acme.com", reason="hard_bounce")

        store2 = SQLiteContactPolicyStore()
        assert store2.is_suppressed("ws_1", "bounced@acme.com") is True
        assert store2.is_suppressed("ws_1", "ok@acme.com") is False
        # Case-insensitive.
        assert store2.is_suppressed("ws_1", "BOUNCED@acme.com") is True

        listed = store2.list_for_workspace("ws_1")
        assert len(listed) == 1
        assert listed[0]["reason"] == "hard_bounce"

        # Remove.
        assert store2.remove("ws_1", "bounced@acme.com") is True
        assert store2.is_suppressed("ws_1", "bounced@acme.com") is False
