"""OpsMesh 2.4 EmailNotifier — approval-request emails with signed links.

Reuses the SAME email provider stack the outreach pipeline uses
(Resend by default, SMTP when configured, mock otherwise), so there is no
new dependency and no second set of credentials to manage.

What it sends (best-effort, never fatal):
  - approval_requested (Gate 1 / Gate 2): "Draft ready for your approval"
    with a SIGNED one-click link that opens the public decision page —
    no sign-in required (see opsmesh/approval_links.py for the signature
    scheme and why it is safe for email).

Fail-soft contract: a notification failure (bad key, network down) must
never break the pipeline — the approval still exists in the dashboard.
Every failure is logged with a short reason.
"""

from __future__ import annotations

import asyncio
import hashlib
from typing import Optional

import structlog

from opsmesh.adapters.email.base import EmailMessage
from opsmesh.adapters.notifier.base import Notifier, NotificationResult
from opsmesh.models import utcnow

logger = structlog.get_logger("opsmesh.notifier")

# Cap subject/body fragments so a notification can never exceed sane size.
_SUBJECT_CAP = 200
_BODY_CAP = 2000


class EmailNotifier:
    """Sends internal notifications through the configured email provider."""

    def __init__(self, email_provider, recipient: str = "", base_url: str = ""):
        self.email_provider = email_provider
        # Where the notification goes — the workspace owner by default.
        self.recipient = recipient
        # Public base URL of THIS deployment (for signed approval links).
        # Empty → links fall back to a relative path note; the dashboard
        # remains the authoritative surface.
        self.base_url = base_url.rstrip("/") if base_url else ""

    async def send(
        self,
        to: str,
        subject: str,
        body: str,
        kind: str,
    ) -> NotificationResult:
        recipient = to or self.recipient
        if not recipient:
            logger.info("notifier.skipped_no_recipient", kind=kind)
            return NotificationResult(notification_id="not_sent", channel="email")

        msg = EmailMessage(
            to=recipient,
            from_=_sender_identity(),
            subject=subject[:_SUBJECT_CAP],
            body=body[:_BODY_CAP],
            # EmailMessage.approval_id is a required AUDIT-TRAIL field with
            # a strict pattern. Notifications are NOT gated sends — they
            # are informational — so synthesize a stable, well-formed
            # marker tied to the notification kind.
            approval_id=_audit_marker(kind),
        )
        try:
            result = await self.email_provider.send(msg)
            logger.info(
                "notifier.sent",
                kind=kind,
                to=recipient,
                message_id=result.message_id,
            )
            return NotificationResult(notification_id=result.message_id or "sent")
        except Exception as exc:  # fail-soft: never break the pipeline
            logger.warning(
                "notifier.failed",
                kind=kind,
                to=recipient,
                error=f"{type(exc).__name__}: {exc}"[:200],
            )
            return NotificationResult(notification_id="failed")

    async def send_approval_request(
        self,
        *,
        approval_id: str,
        kind: str,               # "gate1" | "gate2"
        run_id: str,
        lead_company: str = "",
        recipient_email: str = "",
        draft_subject: str = "",
        draft_body: str = "",
        expires_at=None,
        approve_url: str = "",
        dashboard_url: str = "",
    ) -> NotificationResult:
        """The approval-request email: subject, the draft, and one-click
        signed links (approve / open full review) that work without
        signing in to the platform."""
        from opsmesh.approval_links import sign_approval_token

        gate_label = "Evidence review (Gate 1)" if kind == "gate1" else "Email approval (Gate 2)"
        who = lead_company or "a new lead"
        subject = (
            f"[OpsMesh] {'Approval needed' if kind == 'gate2' else 'Review needed'}: "
            f"{lead_company or 'new lead'}"
        )

        token = sign_approval_token(approval_id)
        link = self._link(f"/ui/approve.html?approval={approval_id}&token={token}")
        dash = dashboard_url or self._link(f"/ui/approvals.html?id={approval_id}")

        body_lines = [
            f"{gate_label} is waiting for your decision.",
            "",
            f"Run:     {run_id}",
            f"Lead:    {who}",
        ]
        if recipient_email:
            body_lines.append(f"To:      {recipient_email}")
        if draft_subject:
            body_lines.append("")
            body_lines.append(f"Subject: {draft_subject}")
        if draft_body:
            body_lines.append("")
            body_lines.append("--- Draft ---")
            body_lines.append(draft_body[:_BODY_CAP])
            body_lines.append("-------------")
        if expires_at is not None:
            body_lines.append("")
            body_lines.append(f"Expires: {expires_at:%Y-%m-%d %H:%M} UTC")
        body_lines += [
            "",
            "Open the decision page (no sign-in needed):",
            link,
            "",
            f"Or review everything in the dashboard: {dash}",
            "",
            "— OpsMesh",
        ]

        return await self.send(
            to=self.recipient,
            subject=subject,
            body="\n".join(body_lines),
            kind="approval_requested",
        )

    def _link(self, path: str) -> str:
        if self.base_url:
            return self.base_url + path
        # No public base URL configured: still return the relative path so
        # the operator sees the shape; the dashboard link stays primary.
        return path


def _sender_identity() -> str:
    try:
        from opsmesh.config import get_settings
        return get_settings().workspace_sender_identity
    except Exception:
        return "OpsMesh <onboarding@resend.dev>"


def _audit_marker(kind: str) -> str:
    """A deterministic ap_XXXX id for the EmailMessage audit field.

    The field requires exactly `ap_` + 12 hex chars. We derive it from the
    notification kind so it is stable and clearly not a real approval id
    (notifications never authorize anything — see module docstring).
    """
    digest = hashlib.sha256(f"notify:{kind}".encode()).hexdigest()[:12]
    return f"ap_{digest}"


def create_notifier(email_provider=None, settings=None) -> Notifier:
    """Factory: EmailNotifier when a real email provider + notification
    recipient are configured; MockNotifier otherwise (CI / not-yet-set-up).

    Reads:
      - OPSMESH_NOTIFY_EMAIL_TO   — where approval emails go (workspace owner)
      - OPSMESH_PUBLIC_BASE_URL   — https://your-host (for signed links)
    """
    from opsmesh.adapters.notifier.mock import MockNotifier

    settings = settings or _settings()
    recipient = getattr(settings, "notify_email_to", "") or ""
    base_url = getattr(settings, "public_base_url", "") or ""
    provider = email_provider

    if provider is None:
        try:
            from opsmesh.adapters.provider_factory import create_email_provider
            provider = create_email_provider(settings)
        except Exception:
            provider = None

    # A real notification needs BOTH a real provider and a destination.
    provider_is_real = provider is not None and getattr(provider, "REAL_DELIVERY", False)
    if provider_is_real and recipient:
        return EmailNotifier(provider, recipient=recipient, base_url=base_url)
    return MockNotifier()


def _settings():
    from opsmesh.config import get_settings
    return get_settings()


__all__ = ["EmailNotifier", "create_notifier"]
