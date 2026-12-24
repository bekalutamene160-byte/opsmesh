"""OpsMesh 2.2 regression tests — the demo-mode email guard regression.

The exact production incident this guards against (reported 2026-12-24, run
run_b7cfacdda453):
    a deployment with a REAL email provider selected, kill switch off, demo
    access mode, and no OPSMESH_EMAIL_TEST_RECIPIENT produced:

        {"status": "failed",
         "error": "Demo mode requires OPSMESH_EMAIL_TEST_RECIPIENT to be set"}

    → the supervisor transitioned the whole run to FAILED and the lead fell
    out of the funnel. The 2.2 contract:

      1. REAL provider + demo + missing test recipient → "skipped" with an
         actionable reason (run continues to CRM + SENT).
      2. REAL provider + demo + recipient mismatch → "skipped" with reason.
      3. MOCK provider + demo → plain "sent" (simulated) — the guard only
         protects against REAL delivery, a mock send never leaves the process.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta

import pytest

from opsmesh.adapters.email.smtp import SMTPEmailProvider
from opsmesh.config import Settings, get_settings
from opsmesh.models import DraftResult, RunRecord
from opsmesh.specialists import SendingSpecialist
from opsmesh.state_machine import State
from opsmesh.models import utcnow


def _run_in_state() -> RunRecord:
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
    """Minimal store spy capturing SentEmail records written by the specialist."""

    def __init__(self):
        self.saved = []

    async def save(self, email):
        self.saved.append(email)


def test_real_provider_demo_missing_recipient_skips_with_reason():
    sent_log = _CapLog()
    spec = SendingSpecialist(
        email_provider=SMTPEmailProvider(host="smtp.example.com", port=587),
        settings=_settings(),
        sent_email_store=sent_log,
    )
    result = _run(spec(_run_in_state()))
    assert result["status"] == "skipped"
    assert "OPSMESH_EMAIL_TEST_RECIPIENT" in result["reason"]
    assert result["message_id"] is None
    # the durable record says skipped_demo (visible in Activity + stats)
    assert sent_log.saved[0].status == "skipped_demo"


def test_real_provider_demo_recipient_mismatch_skips():
    spec = SendingSpecialist(
        email_provider=SMTPEmailProvider(host="smtp.example.com"),
        settings=_settings(email_test_recipient="owner@example.org"),
    )
    result = _run(spec(_run_in_state()))  # draft recipient: buyer@example.org
    assert result["status"] == "skipped"
    assert "owner@example.org" in result["reason"]


def test_real_provider_demo_matching_recipient_proceeds_to_send():
    """Same recipient + real provider → the send is attempted (fails offline
    with the provider's precise error, NOT the demo guard)."""
    spec = SendingSpecialist(
        email_provider=SMTPEmailProvider(host="smtp.example.com", port=9, timeout=1),
        settings=_settings(email_test_recipient="buyer@example.org"),
    )
    result = _run(spec(_run_in_state()))
    # connection fails → provider error surfaces; the demo guard did NOT fire
    assert result["status"] == "failed"
    assert "OPSMESH_EMAIL_TEST_RECIPIENT" not in result.get("error", "")
    assert "smtp.example.com" in result.get("error", "")


def test_mock_provider_demo_mode_is_simulated_send():
    """The reported incident's actual deployment state: mock provider,
    kill switch off, demo mode, no test recipient. The old code FAILED the
    run here; 2.2 records a clean simulated send instead."""
    from opsmesh.adapters.email.mock import MockEmailProvider

    sent_log = _CapLog()
    spec = SendingSpecialist(
        email_provider=MockEmailProvider(),  # no REAL_DELIVERY flag
        settings=_settings(),
        sent_email_store=sent_log,
    )
    result = _run(spec(_run_in_state()))
    assert result["status"] == "sent"
    assert result["simulated"] is True
    assert sent_log.saved[0].status == "sent"


def test_kill_switch_reason_is_actionable():
    spec = SendingSpecialist(
        email_provider=SMTPEmailProvider(host="smtp.example.com"),
        settings=_settings(email_kill_switch=True),
    )
    result = _run(spec(_run_in_state()))
    assert result["status"] == "skipped"
    assert "OPSMESH_EMAIL_KILL_SWITCH=true" in result["reason"]
    assert "false" in result["reason"]  # tells the operator how to enable real sends
