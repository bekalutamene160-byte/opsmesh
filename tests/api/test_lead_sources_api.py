"""OpsMesh 2.0 API tests — the Lead Sources integration.

Covers the full management surface and the public ingest hook:
  - create / list / get / rename / enable / disable / delete
  - public hook: accept, dedup (submission_id), unknown token 404,
    disabled source 410, honeypot, validation 422s, company-required rule
  - token rotation (old URL dies, new one works)
  - per-source delivery stats (accepted / duplicate / rejected)
  - lead attribution (source=webhook, source_ref=<source name>)
  - the portal "Send test lead" button endpoint
"""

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


def _create(client, name="Website contact form", kind="form"):
    r = client.post("/api/v1/lead-sources", json={"name": name, "kind": kind})
    assert r.status_code == 201, r.text
    return r.json()


def _ingest(client, token, payload):
    return client.post(f"/api/v1/hooks/lead/{token}", json=payload)


# ---------------------------------------------------------------------------
# Management CRUD
# ---------------------------------------------------------------------------


def test_create_returns_201_with_token_and_stats(client):
    src = _create(client)
    assert len(src["token"]) == 32  # 16 bytes of entropy, hex-encoded
    assert src["enabled"] is True
    assert src["kind"] == "form"
    assert src["accepted"] == 0 and src["last_event_at"] is None


def test_create_validates_kind(client):
    r = client.post("/api/v1/lead-sources", json={"name": "X", "kind": "bogus"})
    assert r.status_code == 422


def test_create_rejects_blank_name(client):
    r = client.post("/api/v1/lead-sources", json={"name": "   "})
    # name passes pydantic min_length but the blank strip is caught server-side
    assert r.status_code in (422,)


def test_list_and_get(client):
    _create(client, "A form")
    r = client.get("/api/v1/lead-sources")
    assert r.status_code == 200
    assert r.json()["total"] >= 1
    sid = r.json()["sources"][0]["id"]
    r = client.get(f"/api/v1/lead-sources/{sid}")
    assert r.status_code == 200
    assert r.json()["name"] == "A form"


def test_get_unknown_returns_404(client):
    assert client.get("/api/v1/lead-sources/lsrc_nope").status_code == 404


def test_rename_and_toggle(client):
    src = _create(client, "Old name")
    r = client.patch(f"/api/v1/lead-sources/{src['id']}", json={"name": "New name"})
    assert r.json()["name"] == "New name"
    r = client.patch(f"/api/v1/lead-sources/{src['id']}", json={"enabled": False})
    assert r.json()["enabled"] is False


def test_delete_removes_and_404s_after(client):
    src = _create(client, "Temp")
    assert client.delete(f"/api/v1/lead-sources/{src['id']}").status_code == 200
    assert client.get(f"/api/v1/lead-sources/{src['id']}").status_code == 404


# ---------------------------------------------------------------------------
# Public ingest hook
# ---------------------------------------------------------------------------


def test_ingest_accepts_and_creates_lead(client):
    src = _create(client)
    r = _ingest(client, src["token"], {
        "company": "Acme Corp", "contact_email": "founder@acme-corp.com",
        "submission_id": "sub-1",
    })
    assert r.status_code == 202
    assert r.json()["status"] == "accepted"
    assert r.json()["lead_id"]

    lead = client.get(f"/api/v1/leads/{r.json()['lead_id']}").json()
    assert lead["source"] == "webhook"
    assert lead["source_ref"] == "Website contact form"


def test_ingest_dedups_on_submission_id(client):
    src = _create(client)
    payload = {"company": "Acme", "contact_email": "a@acme-corp.com",
               "submission_id": "sub-dup"}
    first = _ingest(client, src["token"], payload)
    assert first.json()["status"] == "accepted"
    second = _ingest(client, src["token"], payload)
    assert second.status_code == 202
    assert second.json()["status"] == "duplicate"
    assert second.json()["submission_id"] == "sub-dup"


def test_unknown_token_returns_404(client):
    r = _ingest(client, "f" * 32, {"company": "X", "contact_email": "a@b.com"})
    assert r.status_code == 404


def test_disabled_source_returns_410(client):
    src = _create(client)
    client.patch(f"/api/v1/lead-sources/{src['id']}", json={"enabled": False})
    r = _ingest(client, src["token"], {"company": "X", "contact_email": "a@b.com"})
    assert r.status_code == 410


def test_honeypot_silently_drops(client):
    src = _create(client)
    r = _ingest(client, src["token"], {
        "company": "Bot Inc", "contact_email": "bot@bots-inc.com",
        "website_hp": "http://spam.example",
    })
    assert r.status_code == 202
    assert r.json() == {"status": "accepted"}  # vague — no lead_id
    assert "lead_id" not in r.json()
    # rejected counter ticks (bot traffic is visible in source stats)
    s = client.get(f"/api/v1/lead-sources/{src['id']}").json()
    assert s["rejected"] == 1


def test_bad_email_returns_422_and_counts_rejected(client):
    src = _create(client)
    r = _ingest(client, src["token"], {"company": "X", "contact_email": "not-an-email"})
    assert r.status_code == 422
    s = client.get(f"/api/v1/lead-sources/{src['id']}").json()
    assert s["rejected"] == 1


def test_company_required_for_company_leads(client):
    src = _create(client)
    r = _ingest(client, src["token"], {"contact_email": "a@b.com"})
    assert r.status_code == 422
    # but individual leads don't need a company
    r = _ingest(client, src["token"], {
        "contact_email": "a@b.com", "lead_type": "individual", "notes": "hi"})
    assert r.status_code == 202


def test_invalid_json_returns_400_and_counts(client):
    src = _create(client)
    r = client.post(f"/api/v1/hooks/lead/{src['token']}", content=b"not json",
                    headers={"Content-Type": "application/json"})
    assert r.status_code == 400
    s = client.get(f"/api/v1/lead-sources/{src['id']}").json()
    assert s["rejected"] == 1


def test_stats_track_all_outcomes_and_last_event(client):
    src = _create(client)
    _ingest(client, src["token"], {"company": "A", "contact_email": "a@acme-corp.com",
                                    "submission_id": "s1"})
    _ingest(client, src["token"], {"company": "A", "contact_email": "a@acme-corp.com",
                                    "submission_id": "s1"})      # duplicate
    _ingest(client, src["token"], {"company": "B", "contact_email": "bad"})  # rejected
    s = client.get(f"/api/v1/lead-sources/{src['id']}").json()
    assert s["accepted"] == 1
    assert s["duplicate"] == 1
    assert s["rejected"] == 1
    assert s["last_event_at"] is not None


# ---------------------------------------------------------------------------
# Rotation + portal test button
# ---------------------------------------------------------------------------


def test_rotate_revokes_old_token(client):
    src = _create(client)
    old = src["token"]
    r = client.post(f"/api/v1/lead-sources/{src['id']}/rotate")
    assert r.status_code == 200
    new = r.json()["token"]
    assert new != old
    # old URL is dead; new URL works
    assert _ingest(client, old, {"company": "X", "contact_email": "a@b.com"}).status_code == 404
    assert _ingest(client, new, {"company": "X", "contact_email": "a@b.com"}).status_code == 202


def test_test_button_creates_lead_through_real_path(client):
    src = _create(client, "My form")
    r = client.post(f"/api/v1/lead-sources/{src['id']}/test")
    assert r.status_code == 202
    body = r.json()
    assert body["status"] == "accepted"
    assert body["lead_id"]
    assert body["source"] == "My form"
    # the test lead really exists and is attributed
    lead = client.get(f"/api/v1/leads/{body['lead_id']}").json()
    assert lead["source_ref"] == "My form"
    # and it counted as an accepted delivery
    s = client.get(f"/api/v1/lead-sources/{src['id']}").json()
    assert s["accepted"] == 1


def test_test_button_refuses_disabled_source(client):
    src = _create(client)
    client.patch(f"/api/v1/lead-sources/{src['id']}", json={"enabled": False})
    r = client.post(f"/api/v1/lead-sources/{src['id']}/test")
    assert r.status_code == 409


# ---------------------------------------------------------------------------
# Repeated create_app does not stack routes (the P2-1 idempotency guard)
# ---------------------------------------------------------------------------


def _iter_app_paths(app) -> list[str]:
    """Collect every route path an app serves, across starlette versions.

    starlette <= 0.4x flattens included routers into app.routes, so
    [r.path for r in app.routes] sees every endpoint directly. starlette
    1.x wraps each included router in an _IncludedRouter object (no .path)
    that keeps the original APIRouter — the paths are still served, just
    nested. Walk both shapes so the duplicate-route assertion holds on
    every fastapi/starlette combination the project supports.
    """
    paths: list[str] = []
    for r in app.routes:
        path = getattr(r, "path", None)
        if path is not None:
            paths.append(path)
            continue
        # starlette 1.x: _IncludedRouter.original_router.routes
        inner = getattr(r, "original_router", None)
        if inner is not None:
            for ir in getattr(inner, "routes", []):
                ip = getattr(ir, "path", None)
                if ip is not None:
                    paths.append(ip)
    return paths


def test_repeated_create_app_no_duplicate_routes():
    app1 = create_app(webhook_secret="s")
    app2 = create_app(webhook_secret="s")
    paths = [p for p in _iter_app_paths(app2) if p.startswith("/api/v1/hooks/lead")]
    assert len(paths) == 1, f"expected exactly one ingest route, found {paths}"
