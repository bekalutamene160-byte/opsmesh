"""
OPSMESH SMTP Email Provider — real email over any SMTP server (stdlib only).

Architecture:
  Implements the EmailProvider Protocol using Python's built-in smtplib +
  email.mime (no new dependency). Blocking socket work is pushed to a worker
  thread via asyncio.to_thread so the event loop is never blocked.

  This adapter exists so operators can send REAL email to REAL recipients
  with credentials they already have (Gmail app password, Brevo/Mailgun SMTP,
  a company relay) — no Resend account required. For a fully managed API,
  use OPSMESH_EMAIL_PROVIDER=resend.

Configuration (all OPSMESH_-prefixed, see config.py):
    OPSMESH_SMTP_HOST     e.g. smtp.gmail.com / smtp-relay.brevo.com
    OPSMESH_SMTP_PORT     default 587
    OPSMESH_SMTP_USER     e.g. you@gmail.com
    OPSMESH_SMTP_PASSWORD e.g. a 16-char Gmail App Password (NOT the login password)
    OPSMESH_SMTP_USE_TLS  "starttls" (default, port 587) | "ssl" (port 465) | "none"

  The From address comes from OPSMESH_WORKSPACE_SENDER_IDENTITY (same as the
  Resend provider) so the sender identity stays consistent across providers.

Reconciliation:
  SMTP has no delivery-status API, so get_status() returns "unknown" and the
  EmailSendReconciler treats SMTP sends as accepted-on-confirmation (the
  smtplib conversation itself is the confirmation).
"""

from __future__ import annotations

import asyncio
import logging
import smtplib
from email.mime.text import MIMEText
from email.utils import formatdate, make_msgid

from opsmesh.adapters.email.base import (
    EmailMessage,
    EmailSendResult,
    EmailStatus,
)
from opsmesh.models import utcnow

logger = logging.getLogger(__name__)

# Transient SMTP codes (4xx) worth retrying later.
_TRANSIENT_CODES = (421, 450, 451, 452, 454)


class SMTPEmailProvider:
    """Real email delivery over SMTP (Gmail, Brevo, Mailgun relay, etc.)."""

    # OpsMesh 2.2: SendingSpecialist + the demo-mode guard check this flag to
    # tell real-delivery providers apart from simulations (mock has no flag).
    REAL_DELIVERY = True

    def __init__(
        self,
        host: str,
        port: int = 587,
        username: str = "",
        password: str = "",
        use_tls: str = "starttls",  # "starttls" | "ssl" | "none"
        timeout: float = 15.0,
    ) -> None:
        self.host = host
        self.port = int(port)
        self.username = username
        self.password = password
        self.use_tls = (use_tls or "starttls").strip().lower()
        if self.use_tls not in ("starttls", "ssl", "none"):
            raise ValueError(
                f"OPSMESH_SMTP_USE_TLS must be starttls | ssl | none (got {use_tls!r})"
            )
        self.timeout = float(timeout)

    # ------------------------------------------------------------------
    # send()
    # ------------------------------------------------------------------
    async def send(self, msg: EmailMessage) -> EmailSendResult:
        """Send the email over SMTP. Raises on confirmed failure."""
        return await asyncio.to_thread(self._send_sync, msg)

    def _send_sync(self, msg: EmailMessage) -> EmailSendResult:
        mime = MIMEText(msg.body or " ", "plain", "utf-8")
        mime["Subject"] = msg.subject
        mime["From"] = msg.from_
        mime["To"] = msg.to
        mime["Date"] = formatdate(localtime=False)
        message_id = make_msgid(domain=self.host.split(".")[-2] if "." in self.host else "opsmesh.local")
        mime["Message-ID"] = message_id
        if msg.idempotency_key:
            mime["X-Idempotency-Key"] = msg.idempotency_key
        if msg.approval_id:
            mime["X-Approval-Id"] = msg.approval_id

        try:
            if self.use_tls == "ssl":
                smtp = smtplib.SMTP_SSL(self.host, self.port, timeout=self.timeout)
            else:
                smtp = smtplib.SMTP(self.host, self.port, timeout=self.timeout)

            with smtp:
                if self.use_tls == "starttls":
                    smtp.starttls()
                if self.username and self.password is not None:
                    smtp.login(self.username, self.password)
                smtp.send_message(mime)
        except smtplib.SMTPAuthenticationError as e:
            code, text = (e.smtp_code, e.smtp_error.decode(errors="replace") if e.smtp_error else "")
            raise ValueError(
                f"SMTP authentication failed ({code}) for user {self.username!r}: {text}. "
                "For Gmail use a 16-char App Password (Google Account → Security → "
                "2-Step Verification → App passwords), NOT your normal password."
            ) from e
        except smtplib.SMTPException as e:
            code = getattr(e, "smtp_code", None)
            if code in _TRANSIENT_CODES:
                from opsmesh.retry import TransientError
                raise TransientError(f"SMTP temporary failure {code}: {e}") from e
            raise ValueError(f"SMTP error {code}: {e}") from e
        except (TimeoutError, OSError) as e:
            # Connection refused / DNS failure / timeout — ambiguous or
            # transient; surface a precise, actionable message.
            raise ValueError(
                f"SMTP connection to {self.host}:{self.port} failed: {e}. "
                "Check the host, port, and that outbound SMTP is allowed."
            ) from e

        logger.info(
            "smtp.email_sent",
            extra={
                "component": "email",
                "host": self.host,
                "message_id": message_id,
                "to_count": 1,
            },
        )
        return EmailSendResult(
            message_id=message_id,
            sent_at=utcnow(),
            status="sent",  # the SMTP conversation itself is the confirmation
        )

    # ------------------------------------------------------------------
    # get_status() — used by EmailSendReconciler
    # ------------------------------------------------------------------
    async def get_status(self, message_id: str) -> EmailStatus:
        """SMTP has no delivery-status API — report unknown (retryable)."""
        return EmailStatus(
            message_id=message_id,
            status="unknown",
            detail="SMTP providers do not expose delivery status; treat as sent.",
        )

    async def close(self) -> None:
        # Each send opens a short-lived connection (thread-safe, simple).
        return None


__all__ = ["SMTPEmailProvider"]
