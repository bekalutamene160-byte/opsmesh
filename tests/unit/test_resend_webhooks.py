"""OpsMesh 2.3 unit tests — Resend delivery webhooks.

Covers the three layers of opsmesh/resend_webhooks.py + the route:

  1. Svix signature verification:
     - valid signature (whsec_ base64 key)
     - plain-string secret fallback
     - tampered body / wrong secret / missing headers → rejected
     - stale timestamp (replay) → rejected
     - multiple space-separated v1, signatures (key rotation) → any match ok
     - constant-time behavior is delegated to hmac.compare_digest (not tested
       directly — it is stdlib).

  2. ResendWebhookProcessor:
     - email.delivered advances the SentEmail status + writes history
     - precedence ladder: 'delivered' after 'opened' does NOT downgrade
     - duplicate event → no second history write
     - email.opened writes relationship memory (engagement)
     - email.bounced → memory + status
     - unknown email_id → "unknown_email" (no crash)
     - unhandled event type (contact.created) → "ignored"
     - SEND_UNKNOWN resolution: delivered → run SENT; bounced → run FAILED
     - runs with a different email_message_id are untouched

  3. POST /api/v1/webhooks/resend route:
     - secret not configured → 503 (fail closed)
     - bad signature → 401
     - valid signed delivery → 200 + processed
     - same svix-id retried → 200 duplicate (dedupe)
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time

import pytest

from opsmesh.config import get_settings
from opsmesh.lead_history_store import InMemoryLeadHistoryStore
from opsmesh.memory import InMemoryMemoryStore, MemoryService
from opsmesh.models import RunRecord, SentEmail, utcnow
from opsmesh.resend_webhooks import (
    EVENT_SPECS,
    ResendWebhookProcessor,
    verify_svix_signature,
)
from opsmesh.sent_email_store import InMemorySentEmailStore
from opsmesh.state_machine import State
from opsmesh.state_store import InMemoryStateStore

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

SECRET_B64 = "whsec_" + base64.b64encode(b"test-signing-key-32-bytes-xxxxx").decode()


def _sign(secret: str, svix_id: str, ts: int, body: bytes) -> str:
    key_part = secret.split("whsec_", 1)[-1]
    key = base64.b64decode(key_part)
    signed = f"{svix_id}.{ts}.".encode() + body
    return "v1," + base64.b64encode(hmac.new(key, signed, hashlib.sha256).digest()).decode()


def _event(etype: str, email_id: str = "resend-123") -> dict:
    return {
        "type": etype,
        "created_at": utcnow().isoformat(),
        "data": {
            "email_id": email_id,
            "from": "OpsMesh <onboarding@resend.dev>",
            "to": ["buyer@example.org"],
            "subject": "Hi there",
            "created_at": utcnow().isoformat(),
        },
    }


@pytest.fixture
def sent_store():
    return InMemorySentEmailStore()


@pytest.fixture
def history_store():
    return InMemoryLeadHistoryStore()


@pytest.fixture
def state_store():
    return InMemoryStateStore()


@pytest.fixture
def memory_service():
    return MemoryService(InMemoryMemoryStore())


@pytest.fixture
def processor(sent_store, history_store, state_store, memory_service):
    return ResendWebhookProcessor(
        sent_email_store=sent_store,
        history_store=history_store,
        state_store=state_store,
        memory_service=memory_service,
        default_workspace_id="ws_test",
    )


async def _seed_sent_email(sent_store, status="sent") -> SentEmail:
    email = SentEmail(
        workspace_id="ws_test",
        lead_id="lead_1",
        run_id="run_1",
        recipient="buyer@example.org",
        from_address="OpsMesh <onboarding@resend.dev>",
        subject="Hi there",
        body="Body",
        status=status,
        provider_message_id="resend-123",
    )
    await sent_store.save(email)
    return email


# ---------------------------------------------------------------------------
# 1. Signature verification
# ---------------------------------------------------------------------------


class TestSvixVerification:
    def test_valid_signature_passes(self):
        body = json.dumps(_event("email.delivered")).encode()
        ts = int(time.time())
        sig = _sign(SECRET_B64, "msg_1", ts, body)
        ok, reason = verify_svix_signature(
            SECRET_B64, "msg_1", str(ts), body, sig
        )
        assert ok, reason
        assert reason == "ok"

    def test_tampered_body_rejected(self):
        body = json.dumps(_event("email.delivered")).encode()
        ts = int(time.time())
        sig = _sign(SECRET_B64, "msg_1", ts, body)
        ok, reason = verify_svix_signature(
            SECRET_B64, "msg_1", str(ts), body + b"x", sig
        )
        assert not ok
        assert "mismatch" in reason

    def test_wrong_secret_rejected(self):
        body = json.dumps(_event("email.delivered")).encode()
        ts = int(time.time())
        sig = _sign(SECRET_B64, "msg_1", ts, body)
        other = "whsec_" + base64.b64encode(b"another-key").decode()
        ok, _ = verify_svix_signature(other, "msg_1", str(ts), body, sig)
        assert not ok

    def test_stale_timestamp_rejected(self):
        body = json.dumps(_event("email.delivered")).encode()
        old_ts = int(time.time()) - 3600
        sig = _sign(SECRET_B64, "msg_1", old_ts, body)
        ok, reason = verify_svix_signature(
            SECRET_B64, "msg_1", str(old_ts), body, sig
        )
        assert not ok
        assert "tolerance" in reason

    def test_multiple_v1_signatures_any_match(self):
        body = json.dumps(_event("email.delivered")).encode()
        ts = int(time.time())
        good = _sign(SECRET_B64, "msg_1", ts, body)
        bad = "v1," + base64.b64encode(b"not-a-real-signature").decode()
        ok, _ = verify_svix_signature(
            SECRET_B64, "msg_1", str(ts), body, f"{bad} {good}"
        )
        assert ok

    def test_plain_secret_fallback(self):
        # An operator pasted a plain string (no whsec_ prefix) — the raw
        # bytes of the whole string are the HMAC key.
        plain = "my-plain-secret"
        body = json.dumps(_event("email.delivered")).encode()
        ts = int(time.time())
        signed = f"msg_1.{ts}.".encode() + body
        sig = "v1," + base64.b64encode(
            hmac.new(plain.encode(), signed, hashlib.sha256).digest()
        ).decode()
        ok, _ = verify_svix_signature(plain, "msg_1", str(ts), body, sig)
        assert ok

    def test_missing_headers_rejected(self):
        body = b"{}"
        ok, reason = verify_svix_signature(SECRET_B64, "", "1", body, "v1,abc")
        assert not ok
        assert "missing" in reason

    def test_empty_secret_rejected(self):
        ok, reason = verify_svix_signature("", "i", "1", b"{}", "v1,abc")
        assert not ok
        assert "not configured" in reason

    def test_bad_timestamp_rejected(self):
        ok, reason = verify_svix_signature(
            SECRET_B64, "i", "not-a-number", b"{}", "v1,abc"
        )
        assert not ok


# ---------------------------------------------------------------------------
# 2. Processor
# ---------------------------------------------------------------------------


class TestProcessor:
    @pytest.mark.asyncio
    async def test_delivered_advances_status_and_writes_history(
        self, processor, sent_store, history_store
    ):
        await _seed_sent_email(sent_store)
        report = await processor.process_event(_event("email.delivered"))
        assert report["status"] == "processed"
        assert report["email_status"] == "delivered"
        assert report["status_changed"] is True

        record = await sent_store.get_by_message_id("resend-123")
        assert record.status == "delivered"
        assert record.last_event_at is not None

        events, _ = await history_store.list_recent("ws_test", limit=10)
        assert any("DELIVERED" in e.summary for e in events)

    @pytest.mark.asyncio
    async def test_precedence_no_downgrade(
        self, processor, sent_store, history_store
    ):
        """'opened' then a late 'delivered' — status must stay 'opened'."""
        await _seed_sent_email(sent_store)
        await processor.process_event(_event("email.opened"))
        await processor.process_event(_event("email.delivered"))
        record = await sent_store.get_by_message_id("resend-123")
        assert record.status == "opened"

    @pytest.mark.asyncio
    async def test_duplicate_event_writes_history_once(
        self, processor, sent_store, history_store
    ):
        await _seed_sent_email(sent_store)
        await processor.process_event(_event("email.delivered"))
        await processor.process_event(_event("email.delivered"))
        events, _ = await history_store.list_recent("ws_test", limit=10)
        delivered = [e for e in events if "DELIVERED" in e.summary]
        assert len(delivered) == 1

    @pytest.mark.asyncio
    async def test_opened_writes_engagement_memory(
        self, processor, sent_store, memory_service
    ):
        await _seed_sent_email(sent_store)
        await processor.process_event(_event("email.opened"))
        records = await memory_service.list_for_lead("ws_test", "lead_1")
        assert any("opened" in r.content for r in records)
        assert any(r.source == "resend_webhook" for r in records)

    @pytest.mark.asyncio
    async def test_bounced_writes_deliverability_memory(
        self, processor, sent_store, memory_service
    ):
        await _seed_sent_email(sent_store)
        await processor.process_event(_event("email.bounced"))
        records = await memory_service.list_for_lead("ws_test", "lead_1")
        assert any("bounced" in r.content for r in records)

    @pytest.mark.asyncio
    async def test_unknown_email_id_is_not_an_error(self, processor):
        report = await processor.process_event(_event("email.delivered", email_id="nope"))
        assert report["status"] == "unknown_email"

    @pytest.mark.asyncio
    async def test_unhandled_event_type_ignored(self, processor, sent_store):
        await _seed_sent_email(sent_store)
        report = await processor.process_event(_event("contact.created"))
        assert report["status"] == "ignored"
        record = await sent_store.get_by_message_id("resend-123")
        assert record.status == "sent"  # untouched

    @pytest.mark.asyncio
    async def test_malformed_payload_ignored(self, processor):
        assert (await processor.process_event({}))["status"] == "ignored"
        assert (await processor.process_event({"type": "x"}))["status"] == "ignored"

    @pytest.mark.asyncio
    async def test_send_unknown_resolved_to_sent_on_delivered(
        self, processor, sent_store, state_store
    ):
        await _seed_sent_email(sent_store)
        run = RunRecord(
            workspace_id="ws_test", lead_id="lead_1", state=State.SENDING
        )
        run.state = State.SEND_UNKNOWN
        run.email_message_id = "resend-123"
        await state_store.save_checkpoint(run)

        report = await processor.process_event(_event("email.delivered"))
        assert report["resolved_run"] is True
        loaded = await state_store.load_latest(run.run_id, "ws_test")
        assert loaded.state == State.SENT
        assert loaded.email_delivery == "real_sent"

    @pytest.mark.asyncio
    async def test_send_unknown_resolved_to_failed_on_bounced(
        self, processor, sent_store, state_store
    ):
        await _seed_sent_email(sent_store)
        run = RunRecord(
            workspace_id="ws_test", lead_id="lead_1", state=State.SENDING
        )
        run.state = State.SEND_UNKNOWN
        run.email_message_id = "resend-123"
        await state_store.save_checkpoint(run)

        report = await processor.process_event(_event("email.bounced"))
        assert report["resolved_run"] is True
        loaded = await state_store.load_latest(run.run_id, "ws_test")
        assert loaded.state == State.FAILED
        assert loaded.email_delivery == "failed"
        assert "webhook" in (loaded.last_error or "")

    @pytest.mark.asyncio
    async def test_send_unknown_other_run_untouched(
        self, processor, sent_store, state_store
    ):
        """A SEND_UNKNOWN run with a DIFFERENT message id is not resolved."""
        await _seed_sent_email(sent_store)
        run = RunRecord(
            workspace_id="ws_test", lead_id="lead_1", state=State.SENDING
        )
        run.state = State.SEND_UNKNOWN
        run.email_message_id = "some-other-id"
        await state_store.save_checkpoint(run)

        report = await processor.process_event(_event("email.delivered"))
        assert report["resolved_run"] is False
        loaded = await state_store.load_latest(run.run_id, "ws_test")
        assert loaded.state == State.SEND_UNKNOWN

    def test_all_email_events_have_specs(self):
        for etype in (
            "email.sent", "email.delivered", "email.delivery_delayed",
            "email.opened", "email.clicked", "email.bounced",
            "email.complained", "email.failed", "email.suppressed",
        ):
            assert etype in EVENT_SPECS, f"missing spec for {etype}"

    def test_precedence_ladder_orders_correctly(self):
        from opsmesh.resend_webhooks import STATUS_PRECEDENCE as P
        assert P["sent"] < P["delivered"] <= P["opened"] == P["clicked"] < P["bounced"] < P["complained"]


# ---------------------------------------------------------------------------
# 3. Route (via the FastAPI app, signature-verified end to end)
# ---------------------------------------------------------------------------


class TestResendWebhookRoute:
    @pytest.fixture
    def client(self):
        from fastapi.testclient import TestClient

        from opsmesh.api.app import create_app

        app = create_app(webhook_secret="test-secret")
        return TestClient(app)

    def _post(self, client, payload: dict, *, secret: str = SECRET_B64,
              svix_id: str = "msg_route", ts: int | None = None, sig: str | None = None):
        body = json.dumps(payload).encode()
        ts = int(time.time()) if ts is None else ts
        headers = {
            "svix-id": svix_id,
            "svix-timestamp": str(ts),
            "svix-signature": sig or _sign(secret, svix_id, ts, body),
            "content-type": "application/json",
        }
        return client.post("/api/v1/webhooks/resend", content=body, headers=headers)

    def test_secret_not_configured_is_503(self, client, monkeypatch):
        monkeypatch.delenv("OPSMESH_RESEND_WEBHOOK_SECRET", raising=False)
        get_settings.cache_clear()
        try:
            r = self._post(client, _event("email.delivered"))
            assert r.status_code == 503
            assert r.json()["status"] == "disabled"
        finally:
            get_settings.cache_clear()

    def test_bad_signature_is_401(self, client, monkeypatch):
        monkeypatch.setenv("OPSMESH_RESEND_WEBHOOK_SECRET", SECRET_B64)
        get_settings.cache_clear()
        try:
            r = self._post(client, _event("email.delivered"), sig="v1,AAAA")
            assert r.status_code == 401
            assert "invalid signature" in r.json()["reason"]
        finally:
            monkeypatch.delenv("OPSMESH_RESEND_WEBHOOK_SECRET", raising=False)
            get_settings.cache_clear()

    def test_valid_delivery_is_processed(self, client, monkeypatch):
        monkeypatch.setenv("OPSMESH_RESEND_WEBHOOK_SECRET", SECRET_B64)
        get_settings.cache_clear()
        try:
            # Seed the route's shared processor with a record for this email.
            from opsmesh.api.routes.resend_webhook import _processor

            sent = InMemorySentEmailStore()
            sent._emails.append(SentEmail(
                workspace_id="default",
                lead_id="lead_x",
                run_id="run_x",
                recipient="buyer@example.org",
                from_address="OpsMesh <onboarding@resend.dev>",
                subject="Hi",
                body="B",
                status="sent",
                provider_message_id="route-123",
            ))
            _processor.sent_email_store = sent

            r = self._post(client, _event("email.delivered", email_id="route-123"))
            assert r.status_code == 200
            data = r.json()
            assert data["status"] == "processed"
            assert data["email_status"] == "delivered"
            assert sent._emails[0].status == "delivered"
        finally:
            monkeypatch.delenv("OPSMESH_RESEND_WEBHOOK_SECRET", raising=False)
            get_settings.cache_clear()

    def test_duplicate_svix_id_short_circuits(self, client, monkeypatch):
        monkeypatch.setenv("OPSMESH_RESEND_WEBHOOK_SECRET", SECRET_B64)
        get_settings.cache_clear()
        try:
            payload = _event("contact.created")  # ignored events still count as seen
            r1 = self._post(client, payload, svix_id="dup-1")
            assert r1.status_code == 200
            r2 = self._post(client, payload, svix_id="dup-1")
            assert r2.status_code == 200
            assert r2.json()["status"] == "duplicate"
        finally:
            monkeypatch.delenv("OPSMESH_RESEND_WEBHOOK_SECRET", raising=False)
            get_settings.cache_clear()

    def test_invalid_json_is_400(self, client, monkeypatch):
        monkeypatch.setenv("OPSMESH_RESEND_WEBHOOK_SECRET", SECRET_B64)
        get_settings.cache_clear()
        try:
            body = b"not-json{{"
            ts = int(time.time())
            headers = {
                "svix-id": "msg_bad",
                "svix-timestamp": str(ts),
                "svix-signature": _sign(SECRET_B64, "msg_bad", ts, body),
                "content-type": "application/json",
            }
            r = client.post("/api/v1/webhooks/resend", content=body, headers=headers)
            assert r.status_code == 400
        finally:
            monkeypatch.delenv("OPSMESH_RESEND_WEBHOOK_SECRET", raising=False)
            get_settings.cache_clear()
