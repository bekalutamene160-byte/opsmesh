"""OpsMesh 2.4 tests — signed public approval links + email notifier.

Covers:
  1. approval_links: sign/verify round-trip, tamper rejection, wrong-id rejection
  2. public approval API: token-gated GET view, decision POST (approve via
     email link end-to-end: approval created → link opens → decision lands →
     run re-enqueued), bad-token 403, already-decided 409, invalid decision 422
  3. EmailNotifier: sends through the provider with the signed link in the
     body; fail-soft on provider error
  4. Supervisor wiring: creating a Gate 2 approval triggers the notifier
"""

from __future__ import annotations

import pytest

from opsmesh.adapters.notifier.email import EmailNotifier
from opsmesh.adapters.notifier.mock import MockNotifier
from opsmesh.approval_links import sign_approval_token, verify_approval_token


# ---------------------------------------------------------------------------
# 1. Link signing
# ---------------------------------------------------------------------------


class TestApprovalLinkSigning:
    def test_sign_verify_roundtrip(self):
        token = sign_approval_token("ap_abc123")
        assert token and len(token) >= 30
        assert verify_approval_token("ap_abc123", token) is True

    def test_tampered_token_rejected(self):
        token = sign_approval_token("ap_abc123")
        bad = ("x" if token[0] != "x" else "y") + token[1:]
        assert verify_approval_token("ap_abc123", bad) is False

    def test_token_bound_to_approval_id(self):
        token = sign_approval_token("ap_abc123")
        # The same token does not authorize a different approval
        assert verify_approval_token("ap_other999", token) is False

    def test_empty_inputs_rejected(self):
        assert verify_approval_token("", "whatever") is False
        assert verify_approval_token("ap_abc", "") is False


# ---------------------------------------------------------------------------
# 2. Public approval API (through the app)
# ---------------------------------------------------------------------------


def _make_app():
    from opsmesh.api.app import create_app
    return create_app(webhook_secret="test-secret")


def _drive_to_gate2(client, app=None):
    """Create a lead via the API and wait (poll) until a Gate 2 approval
    exists. Uses the documented deterministic-mock pattern (same as
    tests/integration/test_resend_e2e.py): give the mock LLM a JSON default
    response so research reports sufficient evidence."""
    import json
    import time

    # Deterministic mock LLM: research parses and finds sufficient evidence
    # (the seed.py / e2e pattern — without this the mock raises on unknown
    # prompt hashes and the run fails before drafting).
    sup = app.state.worker.supervisor
    sup.specialists["researching"].llm.set_default_response(json.dumps({
        "summary": "Company operates in its stated industry with an active web presence.",
        "sufficient_for_qualification": True,
    }))

    r = client.post("/api/v1/leads", json={
        "company": "Link Test Corp",
        "contact_email": "founder@linktest.io",
        "industry": "Software",
    })
    assert r.status_code == 201, r.text
    deadline = time.time() + 45
    while time.time() < deadline:
        approvals = client.get("/api/v1/approvals").json().get("approvals", [])
        for a in approvals:
            if a["kind"] == "email_send":
                return a
        # Gate 1 may pause first — approve it so the run proceeds.
        for a in approvals:
            if a["kind"] == "evidence_review":
                client.post(
                    f"/api/v1/approvals/{a['id']}/decision",
                    json={"decision": "proceed_with_limitations"},
                )
                break
        time.sleep(0.3)
    pytest.fail("pipeline never reached Gate 2 (no email_send approval)")


class TestPublicApprovalAPI:
    def test_full_email_link_flow(self):
        """The exact user journey: approval created → signed link opens the
        decision page data → approve → 200 → approval consumed (dashboard
        sees it decided; a second decision attempt 409s)."""
        from fastapi.testclient import TestClient

        app = _make_app()
        with TestClient(app) as client:
            approval = _drive_to_gate2(client, app)
            aid = approval["id"]
            token = sign_approval_token(aid)

            # 1. The email link opens a limited view (no auth header)
            view = client.get(f"/api/v1/public/approval/{aid}?token={token}")
            assert view.status_code == 200, view.text
            body = view.json()
            assert body["approval_id"] == aid
            assert body["kind"] == "email_send"
            assert body["to"] == "founder@linktest.io"
            assert body["subject"], "draft subject missing from the view"
            assert "body_preview" in body

            # 2. Approve via the link (no auth header)
            dec = client.post(
                f"/api/v1/public/approval/{aid}/decision",
                json={"token": token, "decision": "approve"},
            )
            assert dec.status_code == 200, dec.text
            assert dec.json()["decision"] == "approve"
            assert dec.json()["decided_by"].startswith("email_link:")

            # 3. The dashboard sees the same decision
            dash_view = client.get(f"/api/v1/approvals/{aid}").json()
            assert dash_view["status"] in ("approved",)
            assert dash_view["decided_by"].startswith("email_link:")

            # 4. One-use: deciding again is a 409
            again = client.post(
                f"/api/v1/public/approval/{aid}/decision",
                json={"token": token, "decision": "approve"},
            )
            assert again.status_code == 409

    def test_bad_token_is_403(self):
        from fastapi.testclient import TestClient

        app = _make_app()
        with TestClient(app) as client:
            approval = _drive_to_gate2(client, app)
            aid = approval["id"]

            r = client.get(f"/api/v1/public/approval/{aid}?token=not-the-token")
            assert r.status_code == 403

            r2 = client.post(
                f"/api/v1/public/approval/{aid}/decision",
                json={"token": "not-the-token", "decision": "approve"},
            )
            assert r2.status_code == 403

    def test_unknown_approval_is_404(self):
        from fastapi.testclient import TestClient

        app = _make_app()
        with TestClient(app) as client:
            token = sign_approval_token("ap_doesnotexist")
            r = client.get(f"/api/v1/public/approval/ap_doesnotexist?token={token}")
            assert r.status_code == 404

    def test_invalid_decision_is_422(self):
        from fastapi.testclient import TestClient

        app = _make_app()
        with TestClient(app) as client:
            approval = _drive_to_gate2(client, app)
            aid = approval["id"]
            token = sign_approval_token(aid)
            r = client.post(
                f"/api/v1/public/approval/{aid}/decision",
                json={"token": token, "decision": "definitely-not-a-decision"},
            )
            assert r.status_code == 422


# ---------------------------------------------------------------------------
# 3. EmailNotifier behavior
# ---------------------------------------------------------------------------


class _FakeProvider:
    """Records sends; optionally raises."""
    REAL_DELIVERY = True

    def __init__(self, fail=False):
        self.sent = []
        self.fail = fail

    async def send(self, msg):
        if self.fail:
            raise RuntimeError("provider down")
        self.sent.append(msg)
        from opsmesh.adapters.email.base import EmailSendResult
        return EmailSendResult(message_id="mid_123", status="sent")


class TestEmailNotifier:
    async def test_approval_email_contains_signed_link(self):
        provider = _FakeProvider()
        n = EmailNotifier(provider, recipient="owner@corp.com", base_url="https://op.example.com")
        await n.send_approval_request(
            approval_id="ap_abc123",
            kind="gate2",
            run_id="run_1",
            lead_company="Acme",
            recipient_email="founder@acme.io",
            draft_subject="Quick idea",
            draft_body="Hello there",
        )
        assert len(provider.sent) == 1
        msg = provider.sent[0]
        assert msg.to == "owner@corp.com"
        assert "Acme" in msg.subject
        token = sign_approval_token("ap_abc123")
        assert token in msg.body, "signed link token must be in the email body"
        assert "https://op.example.com/ui/approve.html?approval=ap_abc123" in msg.body
        assert "Quick idea" in msg.body

    async def test_fail_soft_on_provider_error(self):
        provider = _FakeProvider(fail=True)
        n = EmailNotifier(provider, recipient="owner@corp.com")
        result = await n.send_approval_request(
            approval_id="ap_x", kind="gate2", run_id="run_1",
        )
        # Must NOT raise — the pipeline continues either way
        assert result.notification_id == "failed"

    async def test_no_recipient_is_a_noop(self):
        provider = _FakeProvider()
        n = EmailNotifier(provider, recipient="")
        await n.send_approval_request(
            approval_id="ap_y", kind="gate1", run_id="run_2",
        )
        assert provider.sent == []


# ---------------------------------------------------------------------------
# 4. Supervisor wiring — Gate 2 creation notifies
# ---------------------------------------------------------------------------


class TestSupervisorNotificationWiring:
    async def test_gate2_creation_sends_notification(self):
        """End-to-end: run the pipeline with a recording notifier attached;
        reaching Gate 2 must send exactly one approval email."""
        import asyncio
        import json
        from opsmesh.job_queue import InMemoryJobQueue
        from opsmesh.specialists import build_specialists
        from opsmesh.state_machine import State
        from opsmesh.state_store import InMemoryStateStore
        from opsmesh.supervisor import Supervisor
        from opsmesh.models import Job
        from opsmesh.approval_store import InMemoryApprovalStore
        from opsmesh.approval_gate import ApprovalGate
        from opsmesh.config import get_settings

        provider = _FakeProvider()
        notifier = EmailNotifier(provider, recipient="owner@corp.com")

        store = InMemoryStateStore()
        queue = InMemoryJobQueue()
        approval_store = InMemoryApprovalStore()
        gate = ApprovalGate(store=store, approval_store=approval_store)

        from opsmesh.adapters.llm.mock import MockLLMProvider
        from opsmesh.adapters.research.mock import MockResearchProvider
        mock_llm = MockLLMProvider()
        # Deterministic mock LLM (same pattern as the e2e suite) so research
        # parses and reports sufficient evidence.
        mock_llm.set_default_response(json.dumps({
            "summary": "Company operates in its stated industry with an active web presence.",
            "sufficient_for_qualification": True,
        }))
        specialists = build_specialists(
            llm=mock_llm,
            settings=get_settings(),
            research=MockResearchProvider(),
        )

        sup = Supervisor(
            specialists=specialists,
            store=store,
            approvals=gate,
            notifier=notifier,
        )

        # Seed a run at NEW (mock specialists walk it to AWAITING_APPROVAL)
        from opsmesh.models import RunRecord, Lead, utcnow
        from datetime import timedelta
        lead = Lead(
            workspace_id="ws_test",
            lead_id="lead_t1",
            lead_type="company",
            company_name="Notify Corp",
            contact_email="ceo@notify.io",
            industry="Software",
            source="manual",
        )
        run = RunRecord(
            workspace_id="ws_test",
            run_id="run_t1",
            lead_id="lead_t1",
            state=State.NEW,
            expires_at=utcnow() + timedelta(hours=1),
        )
        await store.save_checkpoint(run)
        job = Job(job_id="job_t1", workspace_id="ws_test", run_id="run_t1")
        await queue.enqueue("ws_test", "run_t1")

        # Drive the supervisor until the run pauses at the gate.
        deadline = asyncio.get_event_loop().time() + 20
        while asyncio.get_event_loop().time() < deadline:
            run = await store.load_latest("run_t1", "ws_test")
            if run.state == State.AWAITING_APPROVAL:
                break
            await sup.run(job)
        assert run.state == State.AWAITING_APPROVAL, f"state was {run.state}"

        # The notifier fired exactly once for the Gate 2 approval
        assert len(provider.sent) == 1, provider.sent
        assert run.pending_approval_id in provider.sent[0].body
