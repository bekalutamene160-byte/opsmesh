"""OpsMesh 2.0 security tests — new public surfaces + regression guards.

Covers the new attack surface introduced by the chatbot + memory endpoints:
  - the slowapi body-model regression that broke POST /leads (root cause:
    lazy string annotations resolved against the wrapper's globals)
  - chat token timing-safe comparison
  - memory/forecast workspace isolation (cross-workspace is invisible)
  - rate limiting on the public chat endpoint
"""

from __future__ import annotations

import os
import time

import pytest
from fastapi.testclient import TestClient

from opsmesh.api.app import create_app
from opsmesh.config import get_settings

TOKEN = "pk_test_sec_123"


@pytest.fixture(autouse=True)
def clean_env():
    for var in ("OPSMESH_PUBLIC_TOKEN", "OPSMESH_CHATBOT_ENABLED"):
        os.environ.pop(var, None)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def app():
    os.environ["OPSMESH_PUBLIC_TOKEN"] = TOKEN
    get_settings.cache_clear()
    app = create_app(webhook_secret="test-secret")
    app.state.chat_service.llm.set_default_response("Mock chat reply.")
    return app


@pytest.fixture
def client(app):
    return TestClient(app)


# ---------------------------------------------------------------------------
# Regression: the 422 body-model bug (slowapi + lazy annotations)
# ---------------------------------------------------------------------------


def test_post_leads_body_model_parsed_as_body_not_query():
    """Regression guard for the P0 bug: POST /api/v1/leads returned 422
    because the CreateLeadRequest body model degraded to a query parameter
    under the @limiter.limit wrapper."""
    r = TestClient(create_app(webhook_secret="test-secret")).post(
        "/api/v1/leads",
        json={"company": "Acme Corp", "contact_email": "founder@acme.com"},
    )
    assert r.status_code == 201, r.text
    assert r.json()["lead_id"]


def test_post_simulate_body_model_parsed():
    r = TestClient(create_app(webhook_secret="test-secret")).post(
        "/api/v1/demo/simulate", json={}
    )
    assert r.status_code == 202, r.text


# ---------------------------------------------------------------------------
# Chat token security
# ---------------------------------------------------------------------------


def test_chat_token_is_compared_not_prefix_matched(client):
    # A token that merely STARTS with the real one must fail.
    r = client.post(
        "/api/v1/public/chat",
        headers={"Authorization": f"Bearer {TOKEN}xxxxx"},
        json={"session_id": "s", "message": "hi"},
    )
    assert r.status_code == 401


def test_chat_bearer_scheme_required(client):
    r = client.post(
        "/api/v1/public/chat",
        headers={"Authorization": f"Basic {TOKEN}"},
        json={"session_id": "s", "message": "hi"},
    )
    assert r.status_code == 401


def test_chat_status_leaks_no_token(client):
    body = client.get("/api/v1/public/chat/status").json()
    assert body == {"enabled": True}
    assert TOKEN not in str(body)


def test_chat_message_length_capped(client):
    r = client.post(
        "/api/v1/public/chat",
        headers={"Authorization": f"Bearer {TOKEN}"},
        json={"session_id": "s", "message": "x" * 5000},
    )
    assert r.status_code == 200  # accepted but truncated by the service cap
    # The service rejects over-length messages with a short safe reply.
    assert "shorter message" in r.json()["reply"]


def test_chat_rate_limited_after_threshold(client):
    """30/min per IP. Burst 31 requests; at least one must be throttled."""
    codes = []
    for i in range(31):
        r = client.post(
            "/api/v1/public/chat",
            headers={"Authorization": f"Bearer {TOKEN}"},
            json={"session_id": "s_rate", "message": "hi"},
        )
        codes.append(r.status_code)
        if r.status_code == 429:
            break
    assert 429 in codes, f"expected rate limiting, got codes: {set(codes)}"


# ---------------------------------------------------------------------------
# Memory + forecast isolation
# ---------------------------------------------------------------------------


def test_memory_is_workspace_scoped(client, app):
    """Records written for the bound demo workspace are not visible under a
    different workspace id (the store enforces the filter)."""
    import asyncio

    from opsmesh.memory import MemoryRecord

    async def _seed():
        await app.state.memory_service.store.save(
            MemoryRecord(workspace_id="default", lead_id="lead_x", content="secret fact")
        )

    asyncio.run(_seed())
    records_other = asyncio.run(
        app.state.memory_service.store.list_for_lead("ws_other", "lead_x")
    )
    assert records_other == []


def test_forecast_unknown_lead_404(client):
    r = client.get("/api/v1/leads/lead_missing_x/forecast")
    assert r.status_code == 404


def test_memory_delete_requires_existing_lead(client):
    r = client.delete("/api/v1/leads/lead_missing_x/memory")
    assert r.status_code == 404
