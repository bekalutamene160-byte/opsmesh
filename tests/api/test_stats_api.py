"""OpsMesh 2.2 API tests — GET /api/v1/stats (real-data dashboard feed)."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from opsmesh.api.app import create_app


@pytest.fixture
def app():
    return create_app(webhook_secret="test-secret")


@pytest.fixture
def client(app):
    return TestClient(app)


def test_stats_shape_with_empty_workspace(client):
    r = client.get("/api/v1/stats")
    assert r.status_code == 200
    data = r.json()
    assert data["workspace_id"]
    assert data["generated_at"]
    # leads block
    leads = data["leads"]
    assert leads["total"] == 0
    assert leads["avg_score"] is None
    assert len(leads["per_day"]) == 14  # a full 14-day timeline, zero-filled
    assert all(day["count"] == 0 for day in leads["per_day"])
    # emails + runs + sources blocks
    assert data["emails"]["total"] == 0
    assert data["runs"]["total"] == 0
    assert data["sources"] == []


def test_stats_reflect_real_created_leads(client):
    for i in range(3):
        r = client.post("/api/v1/leads", json={
            "company": f"Stat Co {i}",
            "contact_email": f"ops{i}@statco.example",
            "industry": "Testing",
        })
        assert r.status_code == 201, r.text

    r = client.get("/api/v1/stats")
    assert r.status_code == 200
    data = r.json()

    assert data["leads"]["total"] >= 3
    # today's bucket counts the leads just created
    today = data["leads"]["per_day"][-1]
    assert today["count"] >= 3
    # manual source attribution
    by_source = data["leads"]["by_source"]
    assert "manual" in by_source or "web" in by_source
    # runs may exist too (in-process worker auto mode) — but never negative
    assert data["runs"]["total"] >= 0


def test_stats_sources_block_counts_created_sources(client):
    r = client.post("/api/v1/lead-sources", json={"name": "Stats form", "kind": "form"})
    assert r.status_code == 201
    token = r.json()["token"]

    ingest = client.post(f"/api/v1/hooks/lead/{token}", json={
        "company": "Hook Co",
        "contact_email": "buyer@hookco.example",
        "submission_id": "stats-001",
    })
    assert ingest.status_code == 202

    r = client.get("/api/v1/stats")
    assert r.status_code == 200
    sources = r.json()["sources"]
    assert any(s["name"] == "Stats form" and s["accepted"] >= 1 for s in sources)
