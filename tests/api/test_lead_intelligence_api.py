"""OpsMesh 2.0 API tests — lead intelligence endpoints (memory + forecast).

Uses the in-memory store + mock providers (same pattern as test_phase4_api).
"""

from __future__ import annotations

import os

import pytest
from fastapi.testclient import TestClient

from opsmesh.api.app import create_app
from opsmesh.config import get_settings


@pytest.fixture(autouse=True)
def clean_env():
    for var in ("OPSMESH_PUBLIC_TOKEN", "OPSMESH_PRODUCTION_MODE"):
        os.environ.pop(var, None)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def app():
    return create_app(webhook_secret="test-secret")


@pytest.fixture
def client(app):
    return TestClient(app)


def _create_lead(client) -> str:
    r = client.post(
        "/api/v1/leads",
        json={"company": "Acme Corp", "contact_email": "founder@acme.com"},
    )
    assert r.status_code == 201, r.text
    return r.json()["lead_id"]


# ---------------------------------------------------------------------------
# Memory endpoints
# ---------------------------------------------------------------------------


def test_memory_endpoint_empty_for_new_lead(client):
    lead_id = _create_lead(client)
    r = client.get(f"/api/v1/leads/{lead_id}/memory")
    assert r.status_code == 200
    assert r.json() == {"lead_id": lead_id, "records": [], "total": 0}


def test_memory_404_for_unknown_lead(client):
    assert client.get("/api/v1/leads/lead_missing/memory").status_code == 404


def test_memory_records_visible_after_extraction(client, app):
    """After the in-process worker completes a run (mock providers auto-run),
    deterministic facts about the run should be retrievable from /memory."""
    lead_id = _create_lead(client)
    # Drive the worker synchronously: claim + process the queued job through
    # the app's in-process supervisor's memory service (mock pipeline).
    memory_service = app.state.memory_service
    store = app.state.store

    import asyncio

    async def _drive():
        # Simulate the worker finishing a run for this lead.
        from opsmesh.models import (
            DraftResult,
            QualificationResult,
            ResearchResult,
        )
        from opsmesh.state_machine import State

        run = None
        for r in store._runs.values():
            if r.lead_id == lead_id:
                run = r
                break
        assert run is not None
        run.research = ResearchResult(summary="Acme builds B2B software",
                                     sufficient_for_qualification=True)
        run.qualification = QualificationResult(
            status="QUALIFIED", score=0.75, reasoning="good fit")
        run.draft = DraftResult(subject="Hello from OpsMesh",
                                body="Hi!", recipient="founder@acme.com")
        run.state = State.SENT
        await store.save_checkpoint(run)
        await memory_service.extract_from_run(run)

    asyncio.run(_drive())

    r = client.get(f"/api/v1/leads/{lead_id}/memory")
    assert r.status_code == 200
    records = r.json()["records"]
    assert records, "expected memory records after a completed run"
    contents = " ".join(rec["content"] for rec in records)
    assert "Qualification: passed" in contents
    assert "Outreach email sent" in contents


def test_memory_delete_clears_records(client, app):
    lead_id = _create_lead(client)
    memory_service = app.state.memory_service
    from opsmesh.memory import MemoryRecord

    async def _seed():
        await memory_service.store.save(
            MemoryRecord(workspace_id="default", lead_id=lead_id,
                         content="Qualification: passed (score 80/100)")
        )

    import asyncio

    asyncio.run(_seed())
    assert client.get(f"/api/v1/leads/{lead_id}/memory").json()["total"] == 1

    r = client.delete(f"/api/v1/leads/{lead_id}/memory")
    assert r.status_code == 200
    assert r.json()["deleted"] == 1
    assert client.get(f"/api/v1/leads/{lead_id}/memory").json()["total"] == 0


# ---------------------------------------------------------------------------
# Forecast endpoint
# ---------------------------------------------------------------------------


def test_forecast_insufficient_data_for_fresh_lead(client):
    lead_id = _create_lead(client)
    r = client.get(f"/api/v1/leads/{lead_id}/forecast")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "insufficient_data"
    assert body["probability"] is None


def test_forecast_with_completed_run(client, app):
    lead_id = _create_lead(client)
    import asyncio

    async def _drive():
        from opsmesh.models import QualificationResult, ResearchResult
        from opsmesh.state_machine import State

        store = app.state.store
        run = next(r for r in store._runs.values() if r.lead_id == lead_id)
        run.research = ResearchResult(summary="s", sufficient_for_qualification=True)
        run.qualification = QualificationResult(
            status="QUALIFIED", score=0.85, reasoning="fit")
        run.state = State.QUALIFYING
        await store.save_checkpoint(run)

    asyncio.run(_drive())

    r = client.get(f"/api/v1/leads/{lead_id}/forecast")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"
    assert 0.02 <= body["probability"] <= 0.92
    assert body["expected_value"] is None
    assert body["rationale"], "rationale must be present and auditable"


def test_forecast_404_for_unknown_lead(client):
    assert client.get("/api/v1/leads/lead_missing/forecast").status_code == 404
