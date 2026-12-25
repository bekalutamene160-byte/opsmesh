"""OpsMesh 2.3 regression tests — honest email delivery reporting.

The exact production incident these tests guard (reported 2026-12-25):
  "I tested it in the lead workflow, it says sent, but nothing arrived in
   my email."

The run state machine reached SENT on FOUR different silent paths where no
email ever left the process:
  1. kill switch ON (the default!)        → status "skipped"
  2. demo mode + empty test recipient     → status "skipped"
  3. demo mode + recipient mismatch       → status "skipped"
  4. provider fallback to mock (no key)   → status "sent" (simulated)

The 2.3 contract: the run STILL completes (the demo pipeline must not die),
but run.email_delivery records the truth, the runs API exposes it, and the
UI renders an honest badge. These tests pin all four paths + the real-send
path, at the specialist level AND through the supervisor's _apply_result.
"""

from __future__ import annotations

import asyncio

import pytest

from opsmesh.adapters.email.mock import MockEmailProvider
from opsmesh.adapters.email.resend import ResendEmailProvider
from opsmesh.config import Settings
from opsmesh.models import DraftResult, RunRecord
from opsmesh.specialists import SendingSpecialist
from opsmesh.state_machine import State
from opsmesh.supervisor import Supervisor


def _run_in_sending() -> RunRecord:
    run = RunRecord(workspace_id="ws_test", lead_id="lead_test", state=State.SENDING)
    run.draft = DraftResult(
        subject="Hi there",
        body="A short body.",
        recipient="buyer@example.org",
    )
    return run


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


def _settings(**over) -> Settings:
    base = dict(
        email_kill_switch=False,
        access_mode="single_user_demo",
        email_test_recipient="",
        workspace_sender_identity="OpsMesh <onboarding@resend.dev>",
    )
    base.update(over)
    return Settings(**base)


class _CapLog:
    def __init__(self):
        self.saved = []

    async def save(self, email):
        self.saved.append(email)


# ---------------------------------------------------------------------------
# Specialist level: the `delivery` code on every return path
# ---------------------------------------------------------------------------


class TestSpecialistDeliveryCodes:
    def test_kill_switch_reports_skipped_kill_switch(self):
        spec = SendingSpecialist(
            email_provider=ResendEmailProvider(api_key="re_test"),
            settings=_settings(email_kill_switch=True),
        )
        result = _run(spec(_run_in_sending()))
        assert result["status"] == "skipped"
        assert result["delivery"] == "skipped_kill_switch"
        assert "KILL_SWITCH" in result["reason"]

    def test_demo_missing_recipient_reports_skipped_demo(self):
        spec = SendingSpecialist(
            email_provider=ResendEmailProvider(api_key="re_test"),
            settings=_settings(),
        )
        result = _run(spec(_run_in_sending()))
        assert result["status"] == "skipped"
        assert result["delivery"] == "skipped_demo"

    def test_demo_recipient_mismatch_reports_skipped_demo(self):
        spec = SendingSpecialist(
            email_provider=ResendEmailProvider(api_key="re_test"),
            settings=_settings(email_test_recipient="owner@example.org"),
        )
        result = _run(spec(_run_in_sending()))  # recipient buyer@example.org
        assert result["status"] == "skipped"
        assert result["delivery"] == "skipped_demo"
        assert "owner@example.org" in result["reason"]

    def test_mock_provider_reports_simulated(self):
        spec = SendingSpecialist(
            email_provider=MockEmailProvider(),
            settings=_settings(),
        )
        result = _run(spec(_run_in_sending()))
        assert result["status"] == "sent"
        assert result["delivery"] == "simulated"
        assert "SIMULATED" in result["reason"]

    def test_real_provider_send_reports_real_sent(self):
        """Direct-path send with a REAL provider stub that succeeds."""
        from opsmesh.adapters.email.base import EmailSendResult

        class _OkRealProvider:
            REAL_DELIVERY = True

            async def send(self, msg):
                return EmailSendResult(message_id="resend-abc", status="sent")

        spec = SendingSpecialist(
            email_provider=_OkRealProvider(),
            # multi_user → no demo guard; kill switch off; no gateway → direct
            settings=_settings(access_mode="multi_user"),
        )
        result = _run(spec(_run_in_sending()))
        assert result["status"] == "sent"
        assert result["delivery"] == "real_sent"
        assert result["message_id"] == "resend-abc"

    def test_real_provider_failure_reports_failed_with_delivery_code(self):
        class _BoomRealProvider:
            REAL_DELIVERY = True

            async def send(self, msg):
                raise ValueError("Resend rejected the send (403): ...")

        spec = SendingSpecialist(
            email_provider=_BoomRealProvider(),
            settings=_settings(access_mode="multi_user"),
        )
        result = _run(spec(_run_in_sending()))
        assert result["status"] == "failed"
        assert result["delivery"] == "failed"


# ---------------------------------------------------------------------------
# Supervisor level: _apply_result maps delivery codes onto the run record
# ---------------------------------------------------------------------------


class TestSupervisorHonesty:
    def _supervisor(self, store):
        return Supervisor(specialists={}, store=store)

    @pytest.mark.asyncio
    async def test_skipped_kill_switch_records_delivery_on_run(self, fresh_store):
        run = _run_in_sending()
        await fresh_store.save_checkpoint(run)
        sup = self._supervisor(fresh_store)
        sup._apply_result(run, "sending", {
            "status": "skipped",
            "message_id": "mock_x",
            "delivery": "skipped_kill_switch",
            "reason": "OPSMESH_EMAIL_KILL_SWITCH=true",
        })
        assert run.email_delivery == "skipped_kill_switch"
        assert run.email_delivery_detail == "OPSMESH_EMAIL_KILL_SWITCH=true"
        # pipeline still completes: CRM_UPDATING → SENT
        assert run.state == State.CRM_UPDATING

    @pytest.mark.asyncio
    async def test_simulated_send_records_simulated_on_run(self, fresh_store):
        run = _run_in_sending()
        await fresh_store.save_checkpoint(run)
        sup = self._supervisor(fresh_store)
        sup._apply_result(run, "sending", {
            "status": "sent",
            "message_id": "mock_x",
            "delivery": "simulated",
            "simulated": True,
        })
        assert run.email_delivery == "simulated"
        assert run.state == State.CRM_UPDATING

    @pytest.mark.asyncio
    async def test_real_send_records_real_sent_on_run(self, fresh_store):
        run = _run_in_sending()
        await fresh_store.save_checkpoint(run)
        sup = self._supervisor(fresh_store)
        sup._apply_result(run, "sending", {
            "status": "sent",
            "message_id": "resend-abc",
            "delivery": "real_sent",
        })
        assert run.email_delivery == "real_sent"
        assert run.email_message_id == "resend-abc"

    @pytest.mark.asyncio
    async def test_legacy_result_without_delivery_still_transitions(self, fresh_store):
        """Back-compat: a pre-2.3 specialist result (no `delivery` key) must
        not break the supervisor — email_delivery simply stays None."""
        run = _run_in_sending()
        await fresh_store.save_checkpoint(run)
        sup = self._supervisor(fresh_store)
        sup._apply_result(run, "sending", {"status": "sent", "message_id": "x"})
        assert run.email_delivery is None
        assert run.state == State.CRM_UPDATING

    @pytest.mark.asyncio
    async def test_unknown_timeout_records_unknown_on_run(self, fresh_store):
        run = _run_in_sending()
        await fresh_store.save_checkpoint(run)
        sup = self._supervisor(fresh_store)
        sup._apply_result(run, "sending", {
            "status": "unknown", "delivery": "unknown", "error": "Send timed out",
        })
        assert run.email_delivery == "unknown"
        assert run.state == State.SEND_UNKNOWN


# ---------------------------------------------------------------------------
# API level: the runs endpoint exposes the honest fields
# ---------------------------------------------------------------------------


class TestRunsApiExposure:
    def test_list_and_detail_expose_email_delivery(self):
        from fastapi.testclient import TestClient

        from opsmesh.api.app import create_app
        from opsmesh.api.routes.runs import configure_runs_route
        from opsmesh.state_store import InMemoryStateStore

        store = InMemoryStateStore()
        run = _run_in_sending()
        # The demo-mode app binds every request to workspace "default" —
        # seed the run there so the list endpoint can see it.
        run.workspace_id = "default"
        run.email_delivery = "skipped_kill_switch"
        run.email_delivery_detail = "OPSMESH_EMAIL_KILL_SWITCH=true"

        async def _seed():
            await store.save_checkpoint(run)

        asyncio.new_event_loop().run_until_complete(_seed())

        # Create the app FIRST (it wires its own store into the routes), then
        # point the runs route at the seeded store.
        app = create_app(webhook_secret="test-secret")
        configure_runs_route(store)
        client = TestClient(app)

        # demo mode → workspace default; the run is visible in /runs
        r = client.get("/api/v1/runs", params={"limit": 50})
        assert r.status_code == 200
        matches = [x for x in r.json()["runs"] if x["run_id"] == run.run_id]
        assert matches, "seeded run not listed"
        assert matches[0]["email_delivery"] == "skipped_kill_switch"
        assert "KILL_SWITCH" in matches[0]["email_delivery_detail"]

        r2 = client.get(f"/api/v1/runs/{run.run_id}")
        assert r2.status_code == 200
        assert r2.json()["email_delivery"] == "skipped_kill_switch"
        assert r2.json()["email_message_id"] is None
