"""OpsMesh 2.3 INTEGRATION test — the full Resend email loop, proven.

This is the test version of the reported incident ("it says sent but nothing
arrived"). It runs the REAL server stack — FastAPI app + in-process worker +
SQLite database + ResendEmailProvider making REAL HTTP calls — against a
local fake Resend API (a threaded HTTP server), and drives the exact user
journey:

  1. POST /api/v1/leads with contact_email == OPSMESH_EMAIL_TEST_RECIPIENT
  2. the in-process worker runs research → qualify → draft → critic
  3. the human approves Gate 2 (POST /approvals/{id}/decision)
  4. SendingSpecialist → ToolGateway → ResendEmailProvider.send() →
     HTTP POST to the fake Resend → message_id recorded
  5. the run reaches SENT with email_delivery == "real_sent"
  6. the fake Resend's receipt is asserted (from/to/subject actually sent)
  7. a SIGNED email.delivered webhook → the SentEmail status advances to
     "delivered" in the Activity feed
  8. a SIGNED email.opened webhook → status "opened" + relationship memory

If this test is green, the "says sent but didn't arrive" class of bug is
impossible to reintroduce silently: every hop is asserted.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from opsmesh.config import get_settings

WEBHOOK_SECRET = "whsec_" + base64.b64encode(b"e2e-signing-key").decode()


class _FakeResendHandler(BaseHTTPRequestHandler):
    """Minimal Resend API: POST /emails accepts and returns a message id."""

    def log_message(self, *args):  # silence
        pass

    def do_POST(self):  # noqa: N802 — stdlib BaseHTTPRequestHandler API
        length = int(self.headers.get("content-length", 0))
        body = self.rfile.read(length)
        if self.path == "/emails":
            assert self.headers.get("Authorization", "").startswith("Bearer re_")
            payload = json.loads(body)
            self.server.received_emails.append(payload)
            message_id = f"e2e-{secrets.token_hex(8)}"
            self.server.message_ids.append(message_id)
            out = json.dumps({"id": message_id}).encode()
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)
        else:
            self.send_response(404)
            self.end_headers()


@pytest.fixture
def fake_resend():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _FakeResendHandler)
    server.received_emails = []
    server.message_ids = []
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server
    server.shutdown()
    thread.join(timeout=5)


def _svix_headers(body: bytes) -> dict:
    ts = int(time.time())
    svix_id = f"msg_{secrets.token_hex(6)}"
    key = base64.b64decode(WEBHOOK_SECRET.split("whsec_", 1)[-1])
    signed = f"{svix_id}.{ts}.".encode() + body
    sig = "v1," + base64.b64encode(
        hmac.new(key, signed, hashlib.sha256).digest()
    ).decode()
    return {
        "svix-id": svix_id,
        "svix-timestamp": str(ts),
        "svix-signature": sig,
        "content-type": "application/json",
    }


def _wait_for(predicate, timeout=45.0, interval=0.3, desc="condition"):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        last = predicate()
        if last:
            return last
        time.sleep(interval)
    raise AssertionError(f"timed out waiting for {desc}; last={last!r}")


@pytest.mark.asyncio
async def test_full_resend_loop(fake_resend, tmp_path, monkeypatch):
    # --- environment: the EXACT .env the docs prescribe (fake API URL) ---
    monkeypatch.setenv("OPSMESH_EMAIL_PROVIDER", "resend")
    monkeypatch.setenv("OPSMESH_EMAIL_API_KEY", "re_e2e_fake_key")
    monkeypatch.setenv("OPSMESH_EMAIL_KILL_SWITCH", "false")
    monkeypatch.setenv("OPSMESH_EMAIL_TEST_RECIPIENT", "owner@example.org")
    monkeypatch.setenv("OPSMESH_WORKSPACE_SENDER_IDENTITY", "OpsMesh <onboarding@resend.dev>")
    monkeypatch.setenv("OPSMESH_RESEND_BASE_URL", f"http://127.0.0.1:{fake_resend.server_address[1]}")
    monkeypatch.setenv("OPSMESH_RESEND_WEBHOOK_SECRET", WEBHOOK_SECRET)
    monkeypatch.setenv("OPSMESH_DATABASE_PATH", str(tmp_path / "e2e.db"))
    # everything else stays mock (LLM/research/CRM) — no external services.
    get_settings.cache_clear()

    from fastapi.testclient import TestClient

    from opsmesh.api.app import create_app

    app = create_app(webhook_secret="test-secret")
    with TestClient(app) as client:  # context manager runs the lifespan (worker)
        # Deterministic mock LLM (the documented seed.py pattern — same as
        # tests/integration/test_lead_sources_e2e.py): a JSON default response
        # so research parses and reports sufficient evidence.
        sup = app.state.worker.supervisor
        sup.specialists["researching"].llm.set_default_response(json.dumps({
            "summary": "Company operates in its stated industry with an "
                       "active web presence.",
            "sufficient_for_qualification": True,
        }))

        # 1. create the lead (contact_email MUST equal the test recipient —
        #    this is the demo-mode guard the docs explain)
        r = client.post("/api/v1/leads", json={
            "lead_type": "company",
            "company": "E2E Resend Co",
            "contact_email": "owner@example.org",
            "industry": "Software",
        })
        assert r.status_code in (200, 201), r.text
        lead_id = r.json()["lead_id"]

        # 2. wait for Gate 1/Gate 2 (research → qualify → draft → critic)
        def _run():
            rr = client.get("/api/v1/runs", params={"limit": 50})
            for run in rr.json().get("runs", []):
                if run["lead_id"] == lead_id:
                    return run
            return None

        def _pending():
            rr = client.get("/api/v1/approvals", params={"status": "pending"})
            return rr.json().get("approvals", [])

        run = _wait_for(lambda: _run() or None, desc="run to exist")

        # Gate 1 (evidence review) may pause the run — approve it if present.
        gate1 = _wait_for(
            lambda: next((a for a in _pending() if a["kind"] == "evidence_review"), None),
            timeout=30, desc="gate1-or-skip",
        ) if any(a["kind"] == "evidence_review" for a in _pending()) else None
        if gate1 is None:
            # keep polling briefly in case it appears late
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                gate1 = next((a for a in _pending() if a["kind"] == "evidence_review"), None)
                if gate1:
                    break
                if _run()["state"] == "awaiting_approval":
                    break
                time.sleep(0.3)  # noqa: ASYNC251 — sync TestClient polling loop
        if gate1:
            rr = client.post(
                f"/api/v1/approvals/{gate1['id']}/decision",
                json={"decision": "proceed_with_limitations"},
            )
            assert rr.status_code == 200, rr.text

        run = _wait_for(
            lambda: _run() if _run()["state"] == "awaiting_approval" else None,
            desc="awaiting_approval",
        )
        assert run["state"] == "awaiting_approval"

        # 3. human approves Gate 2
        r = client.get("/api/v1/approvals", params={"status": "pending"})
        approvals = r.json().get("approvals", [])
        target = next(a for a in approvals if a["run_id"] == run["run_id"])
        r = client.post(
            f"/api/v1/approvals/{target['id']}/decision",
            json={"decision": "approve", "note": "e2e"},
        )
        assert r.status_code == 200, r.text

        # 4. the run completes to SENT with an HONEST real_sent delivery
        run = _wait_for(
            lambda: _run() if _run()["state"] == "sent" else None,
            desc="run to reach sent",
        )
        assert run["email_delivery"] == "real_sent", run
        detail = client.get(f"/api/v1/runs/{run['run_id']}").json()
        assert detail["email_message_id"].startswith("e2e-"), detail

        # 5. the fake Resend actually received the email, correctly addressed
        assert len(fake_resend.received_emails) == 1
        sent = fake_resend.received_emails[0]
        assert sent["to"] == "owner@example.org"
        assert sent["from"] == "OpsMesh <onboarding@resend.dev>"
        assert sent["subject"]

        # 6. Activity tab shows the send, status "sent"
        r = client.get("/api/v1/activity/emails", params={"limit": 10})
        ours = [e for e in r.json()["emails"] if e["run_id"] == run["run_id"]]
        assert ours and ours[0]["status"] == "sent"
        assert ours[0]["provider_message_id"] == detail["email_message_id"]

        # 7. SIGNED email.delivered webhook → status advances to "delivered"
        message_id = detail["email_message_id"]
        event = {
            "type": "email.delivered",
            "created_at": "2026-12-25T00:00:00.000Z",
            "data": {
                "email_id": message_id,
                "from": sent["from"],
                "to": [sent["to"]],
                "subject": sent["subject"],
                "created_at": "2026-12-25T00:00:00.000Z",
            },
        }
        body = json.dumps(event).encode()
        r = client.post("/api/v1/webhooks/resend", content=body, headers=_svix_headers(body))
        assert r.status_code == 200, r.text
        assert r.json()["status"] == "processed"

        r = client.get("/api/v1/activity/emails", params={"limit": 10})
        ours = [e for e in r.json()["emails"] if e["run_id"] == run["run_id"]]
        assert ours[0]["status"] == "delivered", ours[0]

        # 8. SIGNED email.opened webhook → "opened" + engagement memory
        event["type"] = "email.opened"
        body = json.dumps(event).encode()
        r = client.post("/api/v1/webhooks/resend", content=body, headers=_svix_headers(body))
        assert r.status_code == 200
        assert r.json()["email_status"] == "opened"

        r = client.get("/api/v1/activity/emails", params={"limit": 10})
        ours = [e for e in r.json()["emails"] if e["run_id"] == run["run_id"]]
        assert ours[0]["status"] == "opened"

        r = client.get(f"/api/v1/leads/{lead_id}/memory")
        records = r.json().get("records", [])
        assert any("opened" in (rec.get("content") or "") for rec in records)

        # 9. lead disposition reached "contacted" — the funnel is intact
        r = client.get(f"/api/v1/leads/{lead_id}")
        assert r.json()["disposition"] == "contacted"

    get_settings.cache_clear()
