"""OpsMesh 2.2 unit tests — SMTPEmailProvider (real email over stdlib SMTP).

The provider is verified against a FAKE smtplib SMTP client so no network is
touched: the tests prove MIME construction, STARTTLS/SSL/auth sequencing,
and that every failure mode surfaces a precise, actionable error.
"""

from __future__ import annotations

import asyncio
import smtplib
import textwrap

import pytest

from opsmesh.adapters.email.base import EmailMessage
from opsmesh.adapters.email.smtp import SMTPEmailProvider


def _msg(to="dest@example.com"):
    return EmailMessage(
        to=to,
        from_="OpsMesh <onboarding@resend.dev>",
        subject="Test subject",
        body=textwrap.dedent("""
            Hello,

            This is the body of the test email.

            Regards
        """).strip(),
        approval_id="ap_000000123456",
        idempotency_key="idem_test_1",
    )


class _FakeSMTP:
    """Fake smtplib.SMTP: records every call, never touches the network."""

    instances = []

    def __init__(self, host, port, timeout=None):
        self.host = host
        self.port = port
        self.timeout = timeout
        self.calls = []
        self.sent_messages = []
        self.raise_on_login = None
        self.entered = False
        _FakeSMTP.instances.append(self)

    def __enter__(self):
        self.entered = True
        self.calls.append("enter")
        return self

    def __exit__(self, *exc):
        self.calls.append("exit")
        return False

    def starttls(self):
        self.calls.append("starttls")

    def login(self, user, password):
        self.calls.append(f"login:{user}")
        if self.raise_on_login is not None:
            raise self.raise_on_login

    def send_message(self, mime):
        self.calls.append("send_message")
        self.sent_messages.append(mime)


@pytest.fixture(autouse=True)
def _reset_instances():
    _FakeSMTP.instances = []
    yield


def _run(coro):
    return asyncio.get_event_loop_policy().new_event_loop().run_until_complete(coro)


def test_send_starttls_with_auth_sequence(monkeypatch):
    monkeypatch.setattr(smtplib, "SMTP", _FakeSMTP)
    provider = SMTPEmailProvider(
        host="smtp.example.com", port=587,
        username="user@example.com", password="app-password",
        use_tls="starttls",
    )
    result = _run(provider.send(_msg()))
    smtp = _FakeSMTP.instances[0]
    # STARTTLS must happen BEFORE login (plaintext credentials otherwise).
    assert smtp.calls.index("starttls") < smtp.calls.index("login:user@example.com")
    assert "send_message" in smtp.calls
    assert "exit" in smtp.calls  # context manager closed cleanly
    # result carries a real message id
    assert result.status == "sent"
    assert result.message_id


def test_send_ssl_uses_smtp_ssl(monkeypatch):
    monkeypatch.setattr(smtplib, "SMTP_SSL", _FakeSMTP)
    provider = SMTPEmailProvider(host="smtp.example.com", port=465, use_tls="ssl")
    _run(provider.send(_msg()))
    smtp = _FakeSMTP.instances[0]
    assert smtp.port == 465
    assert "send_message" in smtp.calls
    assert "starttls" not in smtp.calls  # SSL wraps from the start


def test_send_builds_correct_mime_headers(monkeypatch):
    monkeypatch.setattr(smtplib, "SMTP", _FakeSMTP)
    provider = SMTPEmailProvider(host="smtp.example.com", port=25, use_tls="none")
    _run(provider.send(_msg()))
    mime = _FakeSMTP.instances[0].sent_messages[0]
    assert mime["Subject"] == "Test subject"
    assert mime["To"] == "dest@example.com"
    assert "onboarding@resend.dev" in mime["From"]
    assert mime["X-Approval-Id"] == "ap_000000123456"
    assert mime["X-Idempotency-Key"] == "idem_test_1"
    # the payload is base64-encoded by MIMEText — decode and verify the body
    decoded = mime.get_payload(decode=True).decode("utf-8")
    assert "This is the body" in decoded
    assert "Regards" in decoded


def test_auth_failure_raises_actionable_value_error(monkeypatch):
    monkeypatch.setattr(smtplib, "SMTP", _FakeSMTP)

    class _AuthErr(smtplib.SMTPAuthenticationError):
        def __init__(self):
            super().__init__(535, b"Authentication unsuccessful")

    def _failing_factory(host, port, timeout=None):
        fake = _FakeSMTP(host, port, timeout)
        fake.raise_on_login = _AuthErr()
        return fake

    monkeypatch.setattr(smtplib, "SMTP", _failing_factory)
    provider = SMTPEmailProvider(
        host="smtp.gmail.com", port=587,
        username="user@gmail.com", password="wrongpass", use_tls="starttls",
    )
    with pytest.raises(ValueError) as exc:
        _run(provider.send(_msg()))
    assert "535" in str(exc.value)
    assert "App Password" in str(exc.value)  # the Gmail-specific guidance


def test_connection_failure_names_host_and_port(monkeypatch):
    def _refused(host, port, timeout=None):
        raise OSError("Connection refused")

    monkeypatch.setattr(smtplib, "SMTP", _refused)
    provider = SMTPEmailProvider(host="smtp.example.com", port=2525, use_tls="none")
    with pytest.raises(ValueError) as exc:
        _run(provider.send(_msg()))
    assert "smtp.example.com:2525" in str(exc.value)


def test_invalid_tls_mode_rejected_at_construction():
    with pytest.raises(ValueError):
        SMTPEmailProvider(host="smtp.example.com", use_tls="bogus")


def test_get_status_reports_unknown_for_reconciliation():
    provider = SMTPEmailProvider(host="smtp.example.com")
    status = _run(provider.get_status("msg-1"))
    assert status.status == "unknown"
