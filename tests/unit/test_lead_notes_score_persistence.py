"""OpsMesh 2.2 regression test — Lead notes + score persistence.

Bug: the SQL LeadStore (SQLite AND Postgres paths) never wrote the `notes`
or `score` columns, so on any DB-backed deployment the qualification score
and the lead's free-form context were silently lost on every save. The
Leads table showed "--" for scores and research/drafting lost the notes.
"""

from __future__ import annotations

import pytest

from opsmesh.adapters.db.connection import configure_backend, init_db
from opsmesh.adapters.db.lead_store import create_lead_store
from opsmesh.models import Lead, LeadSource, LeadDisposition


@pytest.fixture
async def sqlite_lead_store(tmp_path):
    configure_backend(database_path=str(tmp_path / "leads.db"), database_url=None)
    await init_db()
    yield create_lead_store()
    configure_backend(database_path="", database_url="")


async def test_notes_and_score_survive_save_and_reload(sqlite_lead_store):
    lead = Lead(
        workspace_id="ws_persist",
        company="Persist Co",
        contact_email="ops@persistco.example",
        notes="Wants pricing for 500 units next quarter.",
        score=82,
        source=LeadSource.WEBHOOK,
        disposition=LeadDisposition.QUALIFIED,
    )
    await sqlite_lead_store.save(lead)

    fetched = await sqlite_lead_store.get("ws_persist", lead.id)
    assert fetched.notes == "Wants pricing for 500 units next quarter."
    assert fetched.score == 82
    assert fetched.disposition == LeadDisposition.QUALIFIED


async def test_score_update_after_qualification_roundtrips(sqlite_lead_store):
    lead = Lead(
        workspace_id="ws_persist",
        company="Score Co",
        contact_email="founder@scoreco.example",
        source=LeadSource.MANUAL,
    )
    await sqlite_lead_store.save(lead)

    # qualification runs later: score + notes appear on the same record
    fetched = await sqlite_lead_store.get("ws_persist", lead.id)
    fetched.score = 75
    fetched.notes = "Qualified via demo pipeline."
    await sqlite_lead_store.save(fetched)

    reloaded = await sqlite_lead_store.get("ws_persist", lead.id)
    assert reloaded.score == 75
    assert reloaded.notes == "Qualified via demo pipeline."


async def test_list_and_find_by_submission_return_notes_and_score(sqlite_lead_store):
    lead = Lead(
        workspace_id="ws_persist",
        company="List Co",
        contact_email="ops@listco.example",
        notes="Listed for stats.",
        score=64,
        source=LeadSource.WEBHOOK,
        source_submission_id="sub-persist-1",
    )
    await sqlite_lead_store.save(lead)

    leads, total = await sqlite_lead_store.list_leads("ws_persist", limit=10)
    assert total == 1
    assert leads[0].notes == "Listed for stats."
    assert leads[0].score == 64

    found = await sqlite_lead_store.find_by_submission("ws_persist", "sub-persist-1")
    assert found is not None
    assert found.score == 64
    assert found.notes == "Listed for stats."
