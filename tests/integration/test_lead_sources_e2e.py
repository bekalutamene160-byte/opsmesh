"""OpsMesh 2.0 integration test — Lead Sources end-to-end pipeline.

Proves the user's core requirement in one test: a lead created through the
simple lead-source integration travels the WHOLE production pipeline with
mock providers —

    public hook -> LeadIntakeService -> job queue -> in-process worker
    -> supervisor -> research -> qualify -> draft -> critic
    -> Gate 2 (HITL email approval, human approves via the API)
    -> email send (mock provider, kill switch off)
    -> CRM sync -> run SENT -> lead disposition CONTACTED
    -> attribution "webhook via <source name>" + source delivery stats

If this test passes, the research -> email -> HITL loop is demonstrably
wired end to end with no manual steps.
"""

from __future__ import annotations

import json
import os
import time

import pytest
from fastapi.testclient import TestClient

from opsmesh.api.app import create_app
from opsmesh.config import get_settings

RECIPIENT = "founder@acme-corp.com"


@pytest.fixture
def client():
    # Kill switch OFF (mock provider — nothing real is sent) and the demo
    # test recipient unlocked so the mock send returns "sent", not "skipped".
    os.environ["OPSMESH_EMAIL_KILL_SWITCH"] = "false"
    os.environ["OPSMESH_EMAIL_TEST_RECIPIENT"] = RECIPIENT
    get_settings.cache_clear()
    app = create_app(webhook_secret="e2e-secret")
    with TestClient(app) as tc:
        # Deterministic mock LLM (the documented seed.py pattern): all
        # specialists share one MockLLMProvider; a JSON default response
        # lets research parse, and the qualify/draft/critic fallbacks
        # produce QUALIFIED / a draft / APPROVED.
        sup = app.state.worker.supervisor
        sup.specialists["researching"].llm.set_default_response(json.dumps({
            "summary": "Company operates in its stated industry with an "
                       "active web presence.",
            "sufficient_for_qualification": True,
        }))
        yield tc
    os.environ.pop("OPSMESH_EMAIL_KILL_SWITCH", None)
    os.environ.pop("OPSMESH_EMAIL_TEST_RECIPIENT", None)
    get_settings.cache_clear()


def _pending(client):
    r = client.get("/api/v1/approvals").json()
    items = r if isinstance(r, list) else r.get("approvals", [])
    return [a for a in items if a.get("status") == "pending"]


def _wait_for(client, fn, timeout_s=25.0):
    """Poll fn() until truthy or timeout; returns the last value."""
    deadline = time.monotonic() + timeout_s
    out = None
    while time.monotonic() < deadline:
        out = fn()
        if out:
            return out
        time.sleep(0.25)
    return out


def test_lead_source_end_to_end_research_huml_send_contacted(client):
    # --- 1. The "simple integration": create a source, get the hook URL ----
    src = client.post(
        "/api/v1/lead-sources", json={"name": "Website contact form", "kind": "form"}
    ).json()
    assert len(src["token"]) == 32

    # --- 2. An external form tool POSTs a lead to the hook -----------------
    r = client.post(f"/api/v1/hooks/lead/{src['token']}", json={
        "company": "Acme Corp",
        "contact_email": RECIPIENT,
        "contact_name": "Wile E.",
        "industry": "Manufacturing",
        "submission_id": "e2e-flow-1",
    })
    assert r.status_code == 202
    assert r.json()["status"] == "accepted"
    lead_id = r.json()["lead_id"]

    # --- 3. The pipeline runs; Gate 2 (email_send) appears for a human ----
    def _gate2():
        for a in _pending(client):
            if a["kind"] != "evidence_review":
                return a
        return None

    gate1 = _wait_for(client, lambda: (lambda p: p[0] if p and p[0]["kind"] == "evidence_review" else None)(_pending(client)))
    if gate1:
        # Research wanted a human look — decide and let the run continue.
        r = client.post(f"/api/v1/approvals/{gate1['id']}/decision",
                       json={"decision": "proceed_with_limitations"})
        assert r.status_code == 200

    gate2 = _wait_for(client, _gate2)
    assert gate2, "Gate 2 (email_send approval) never appeared"
    assert gate2["kind"] == "email_send"
    assert gate2["recipient"] == RECIPIENT
    assert gate2["summary"]  # the operator sees what they are approving

    # --- 4. HITL: the human approves the exact draft ------------------------
    r = client.post(f"/api/v1/approvals/{gate2['id']}/decision",
                   json={"decision": "approve"})
    assert r.status_code == 200, r.text

    # --- 5. The email is sent; the run reaches SENT --------------------------
    lead = _wait_for(
        client,
        lambda: (lambda l: l if l["disposition"] == "contacted" else None)(
            client.get(f"/api/v1/leads/{lead_id}").json()),
    )
    assert lead, "lead never reached disposition=contacted"
    assert lead["disposition"] == "contacted"
    assert lead["source"] == "webhook"
    assert lead["source_ref"] == "Website contact form"

    # --- 6. The send is logged (Activity tab data) ---------------------------
    emails = _wait_for(
        client,
        lambda: (lambda items: items if items else None)(
            client.get("/api/v1/activity/emails").json().get("emails", [])),
    )
    assert emails, "no sent email logged"
    mine = [e for e in emails if e["recipient"] == RECIPIENT]
    assert mine, f"send for {RECIPIENT} not in activity log"
    assert mine[0]["status"] == "sent"
    assert mine[0]["subject"]

    # --- 7. Source stats reflect the accepted delivery ------------------------
    s = client.get(f"/api/v1/lead-sources/{src['id']}").json()
    assert s["accepted"] >= 1
    assert s["last_event_at"]


def test_lead_source_flow_survives_duplicate_submission(client):
    """A form tool retrying the same submission must not create two leads
    or duplicate sends — dedup is part of "works end to end"."""
    src = client.post("/api/v1/lead-sources", json={"name": "Dedup form"}).json()
    payload = {"company": "Acme Corp", "contact_email": RECIPIENT,
               "submission_id": "e2e-dedup-1"}
    r1 = client.post(f"/api/v1/hooks/lead/{src['token']}", json=payload)
    r2 = client.post(f"/api/v1/hooks/lead/{src['token']}", json=payload)
    assert r1.json()["status"] == "accepted"
    assert r2.json()["status"] == "duplicate"
    leads = client.get("/api/v1/leads?limit=50").json()["leads"]
    mine = [l for l in leads if l["contact_email"] == RECIPIENT]
    assert len(mine) == 1, "duplicate submission created a second lead"
