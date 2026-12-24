"""OpsMesh 2.2 API tests — email admin routes (status + real test send).

Covers:
  - GET /api/v1/email/status: mock defaults, masked recipient, guidance
  - POST /api/v1/email/test: simulated provider report
  - kill switch ON → 409 blocked with guidance
  - demo-mode relay guard with a REAL provider (403s unless the recipient
    matches OPSMESH_EMAIL_TEST_RECIPIENT)
  - real provider failure surfaces the precise provider error (502)
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from opsmesh.api.app import create_app
from opsmesh.config import get_settings


@pytest.fixture
def app():
    return create_app(webhook_secret="test-secret")


@pytest.fixture
def client(app):
    return TestClient(app)


def _reset_settings_cache():
    get_settings.cache_clear()


# ---------------------------------------------------------------------------
# GET /api/v1/email/status
# ---------------------------------------------------------------------------

def test_status_reports_mock_configuration(client):
    r = client.get("/api/v1/email/status")
    assert r.status_code == 200
    data = r.json()
    assert data["provider_requested"] == "mock"
    assert data["provider_effective"] == "mock"
    assert data["real_delivery"] is False
    assert data["simulated"] is True
    assert data["kill_switch"] is True  # safe default
    # Guidance must tell the operator exactly how to enable real email.
    joined = " ".join(data["guidance"])
    assert "OPSMESH_EMAIL_KILL_SWITCH=false" in joined
    assert "smtp" in joined.lower()
    assert "resend" in joined.lower()


def test_status_masks_the_test_recipient(monkeypatch, client):
    monkeypatch.setenv("OPSMESH_EMAIL_TEST_RECIPIENT", "someone@example.com")
    _reset_settings_cache()
    try:
        r = client.get("/api/v1/email/status")
        assert r.status_code == 200
        masked = r.json()["test_recipient"]
        assert "someone@example.com" not in masked
        assert masked.endswith("@example.com")
        assert masked.startswith("so***")
    finally:
        monkeypatch.delenv("OPSMESH_EMAIL_TEST_RECIPIENT", raising=False)
        _reset_settings_cache()


def test_status_never_leaks_secrets(monkeypatch, client):
    monkeypatch.setenv("OPSMESH_EMAIL_API_KEY", "re_ SUPER_SECRET_KEY")
    monkeypatch.setenv("OPSMESH_SMTP_PASSWORD", "hunter2-secret")
    _reset_settings_cache()
    try:
        r = client.get("/api/v1/email/status")
        body = r.text
        assert "SUPER_SECRET_KEY" not in body
        assert "hunter2-secret" not in body
        assert r.json()["resend_api_key_set"] is True
    finally:
        monkeypatch.delenv("OPSMESH_EMAIL_API_KEY", raising=False)
        monkeypatch.delenv("OPSMESH_SMTP_PASSWORD", raising=False)
        _reset_settings_cache()


# ---------------------------------------------------------------------------
# POST /api/v1/email/test
# ---------------------------------------------------------------------------

def test_send_with_kill_switch_on_returns_409_with_guidance(client):
    # kill switch defaults to True — the safest posture
    r = client.post("/api/v1/email/test", json={"to": "ops@example.com"})
    assert r.status_code == 409
    data = r.json()
    assert data["status"] == "blocked"
    assert "KILL_SWITCH" in data["reason"]
    assert data["guidance"]


def test_send_with_mock_provider_reports_simulated(monkeypatch, client):
    monkeypatch.setenv("OPSMESH_EMAIL_KILL_SWITCH", "false")
    _reset_settings_cache()
    try:
        r = client.post("/api/v1/email/test", json={"to": "ops@example.com"})
        assert r.status_code == 200
        data = r.json()
        assert data["status"] == "simulated"
        assert data["provider"] == "mock"
        # guidance explains how to get REAL delivery
        assert any("OPSMESH_EMAIL_PROVIDER" in g for g in data["guidance"])
    finally:
        monkeypatch.delenv("OPSMESH_EMAIL_KILL_SWITCH", raising=False)
        _reset_settings_cache()


def test_send_validates_the_recipient_address(client):
    r = client.post("/api/v1/email/test", json={"to": "not-an-email"})
    assert r.status_code == 422


def _wire_real_unreachable_smtp(monkeypatch):
    """Point the email admin route at a REAL SMTP provider that instantly
    refuses connections (127.0.0.1:9 — discard port, always closed)."""
    from opsmesh.adapters.email.smtp import SMTPEmailProvider
    from opsmesh.api.routes import email_admin

    email_admin.configure_email_admin_routes(
        email_provider=SMTPEmailProvider(host="127.0.0.1", port=9, use_tls="none",
                                         timeout=1.0),
        sent_email_store=None,
    )


def test_demo_guard_blocks_real_test_send_without_test_recipient(monkeypatch, client):
    monkeypatch.setenv("OPSMESH_EMAIL_KILL_SWITCH", "false")
    # demo mode is the default access mode; no test recipient set
    _reset_settings_cache()
    _wire_real_unreachable_smtp(monkeypatch)
    try:
        r = client.post("/api/v1/email/test", json={"to": "ops@example.com"})
        assert r.status_code == 403
        data = r.json()
        assert data["status"] == "blocked"
        assert "OPSMESH_EMAIL_TEST_RECIPIENT" in data["reason"]
    finally:
        monkeypatch.delenv("OPSMESH_EMAIL_KILL_SWITCH", raising=False)
        _reset_settings_cache()
        # restore the app-wired (mock) provider for other tests
        from opsmesh.api.routes import email_admin
        email_admin.configure_email_admin_routes(
            email_provider=None, sent_email_store=None)


def test_demo_guard_blocks_test_send_to_non_test_recipient(monkeypatch, client):
    monkeypatch.setenv("OPSMESH_EMAIL_KILL_SWITCH", "false")
    monkeypatch.setenv("OPSMESH_EMAIL_TEST_RECIPIENT", "owner@example.com")
    _reset_settings_cache()
    _wire_real_unreachable_smtp(monkeypatch)
    try:
        r = client.post("/api/v1/email/test", json={"to": "stranger@example.com"})
        assert r.status_code == 403
        assert "owner@example.com" in r.json()["reason"]
    finally:
        monkeypatch.delenv("OPSMESH_EMAIL_KILL_SWITCH", raising=False)
        monkeypatch.delenv("OPSMESH_EMAIL_TEST_RECIPIENT", raising=False)
        _reset_settings_cache()
        from opsmesh.api.routes import email_admin
        email_admin.configure_email_admin_routes(
            email_provider=None, sent_email_store=None)


def test_real_provider_failure_returns_precise_502(monkeypatch, client):
    """The exact provider error must reach the operator — no generic 500s."""
    monkeypatch.setenv("OPSMESH_EMAIL_KILL_SWITCH", "false")
    monkeypatch.setenv("OPSMESH_EMAIL_TEST_RECIPIENT", "owner@example.com")
    _reset_settings_cache()
    _wire_real_unreachable_smtp(monkeypatch)
    try:
        r = client.post("/api/v1/email/test", json={"to": "owner@example.com"})
        assert r.status_code == 502
        data = r.json()
        assert data["status"] == "failed"
        assert data["provider"] == "smtp"
        # the error names the host and port so the operator can fix it
        assert "127.0.0.1:9" in data["error"]
        assert data["guidance"]
    finally:
        monkeypatch.delenv("OPSMESH_EMAIL_KILL_SWITCH", raising=False)
        monkeypatch.delenv("OPSMESH_EMAIL_TEST_RECIPIENT", raising=False)
        _reset_settings_cache()
        from opsmesh.api.routes import email_admin
        email_admin.configure_email_admin_routes(
            email_provider=None, sent_email_store=None)
