"""
OpsMesh 2.2 — Email admin routes: delivery status + real test send.

GET  /api/v1/email/status  — what is the email subsystem doing right now?
POST /api/v1/email/test     — send a REAL test email through the configured
                              provider and report the exact provider result.

Why these exist:
  Operators kept seeing runs die with a truncated "Demo mode requires
  OPSMESH_EMAIL_TEST_RECIPIENT..." error and had no way to answer "is my
  email actually wired up?" without SSH-ing into logs. These endpoints make
  the email configuration inspectable and testable from the portal, with
  precise, actionable guidance for every misconfiguration state.

Security:
  - POST /test is rate-limited (slowapi) — it can send real email.
  - In single_user_demo mode (the default, unauthenticated), the test send
    is restricted to the configured OPSMESH_EMAIL_TEST_RECIPIENT so the
    public demo can never be abused as an open relay.
  - Secrets (API keys, SMTP passwords) are NEVER returned — only booleans.
"""

import secrets as _secrets
from typing import Optional

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, EmailStr, Field

from opsmesh.api.rate_limit import limiter
from opsmesh.config import get_settings, is_demo_mode

# NOTE: this module must NOT use `from __future__ import annotations`.
# slowapi's @limiter.limit decorator + FastAPI body binding breaks with
# postponed annotations (the body model is misread as a query param and
# every request 422s). Same convention as routes/leads.py.

router = APIRouter(prefix="/api/v1/email", tags=["email"])

# Test sends cost real quota — keep it tight.
EMAIL_TEST_LIMIT = "5/minute"

# Module-level references — set by configure_email_admin_routes()
_email_provider = None
_sent_email_store = None


def configure_email_admin_routes(email_provider=None, sent_email_store=None) -> None:
    """Wire the real providers/stores into these routes (called by app.py)."""
    global _email_provider, _sent_email_store
    _email_provider = email_provider
    _sent_email_store = sent_email_store


def _mask(addr: str) -> str:
    """Mask an email address for safe display (ab***@domain.tld)."""
    if not addr or "@" not in addr:
        return ""
    local, domain = addr.split("@", 1)
    if len(local) <= 2:
        return local[0] + "***@" + domain
    return local[:2] + "***@" + domain


def _provider_kind(provider) -> str:
    if provider is None:
        return "none"
    name = type(provider).__name__
    if name == "ResendEmailProvider":
        return "resend"
    if name == "SMTPEmailProvider":
        return "smtp"
    if name == "MockEmailProvider":
        return "mock"
    return name


def _real_delivery(provider) -> bool:
    return bool(getattr(provider, "REAL_DELIVERY", False))


def _guidance(settings, provider) -> list[str]:
    """Precise, actionable next steps for the current configuration."""
    steps: list[str] = []
    kind = _provider_kind(provider)
    if not settings.email_kill_switch:
        pass
    else:
        steps.append(
            "Set OPSMESH_EMAIL_KILL_SWITCH=false to enable real sends "
            "(it is ON right now — all real email is blocked)."
        )

    if kind == "mock":
        if settings.email_provider == "mock":
            steps.append(
                "Email is SIMULATED (mock provider). For REAL delivery pick one: "
                "OPSMESH_EMAIL_PROVIDER=smtp with OPSMESH_SMTP_HOST/USER/PASSWORD "
                "(Gmail app password or Brevo), or OPSMESH_EMAIL_PROVIDER=resend "
                "with OPSMESH_EMAIL_API_KEY."
            )
        else:
            steps.append(
                f"Email provider was requested as '{settings.email_provider}' but its "
                "credentials are missing, so it fell back to the safe mock. Set the "
                "missing env var to enable REAL delivery."
            )
    elif kind == "smtp":
        steps.append(
            "SMTP provider is configured. Send a test (POST /api/v1/email/test) "
            "to verify credentials and deliverability end to end."
        )
    elif kind == "resend":
        steps.append(
            "Resend provider is configured. Send a test to verify the API key and "
            "the sender identity (OPSMESH_WORKSPACE_SENDER_IDENTITY)."
        )

    if is_demo_mode(settings):
        if not settings.email_test_recipient:
            steps.append(
                "Demo mode restricts real sends to OPSMESH_EMAIL_TEST_RECIPIENT "
                "(currently empty). Set it to your own inbox to test real delivery."
            )
        else:
            steps.append(
                f"Demo mode restricts real sends to {_mask(settings.email_test_recipient)} "
                "(OPSMESH_EMAIL_TEST_RECIPIENT). To send to ANY recipient, switch "
                "OPSMESH_ACCESS_MODE=multi_user with OAuth, or run a private deployment."
            )
    if not getattr(settings, "resend_webhook_secret", ""):
        steps.append(
            "Optional: add OPSMESH_RESEND_WEBHOOK_SECRET (from Resend dashboard → "
            "Webhooks → endpoint https://<your-host>/api/v1/webhooks/resend) to "
            "track delivered/opened/bounced live in the Activity tab."
        )
    return steps


@router.get("/status")
async def email_status():
    """Delivery configuration + the last send outcome, secrets masked."""
    settings = get_settings()
    provider = _email_provider
    kind = _provider_kind(provider)

    last_send = None
    sends = {"sent": 0, "failed": 0, "skipped": 0, "skipped_demo": 0, "unknown": 0}
    if _sent_email_store is not None:
        try:
            from opsmesh.config import resolve_bound_workspace

            ws = resolve_bound_workspace(settings)
        except RuntimeError:
            ws = "default"
        try:
            emails, _total = await _sent_email_store.list_recent(ws, limit=500)
            for e in emails:
                st = (getattr(e, "status", "") or "").lower()
                sends[st] = sends.get(st, 0) + 1
            if emails:
                e = emails[0]
                last_send = {
                    "status": e.status,
                    "recipient": _mask(e.recipient),
                    "subject": (e.subject or "")[:80],
                    "sent_at": e.sent_at.isoformat() if getattr(e, "sent_at", None) else None,
                }
        except Exception:
            pass  # stats are best-effort

    status = {
        "provider_requested": settings.email_provider,
        "provider_effective": kind,
        "real_delivery": _real_delivery(provider),
        "simulated": not _real_delivery(provider),
        "kill_switch": settings.email_kill_switch,
        "demo_mode": is_demo_mode(settings),
        "test_recipient": _mask(settings.email_test_recipient),
        "sender_identity": settings.workspace_sender_identity,
        # OpsMesh 2.3: is the Resend delivery-event webhook wired? When true,
        # delivered/opened/bounced events advance the email status in the
        # Activity tab and conclusively resolve SEND_UNKNOWN runs.
        "webhook_configured": bool(getattr(settings, "resend_webhook_secret", "")),
        "smtp": {
            "host": settings.smtp_host or "",
            "port": settings.smtp_port,
            "user": settings.smtp_user or "",
            "use_tls": settings.smtp_use_tls,
            "password_set": bool(settings.smtp_password),
        } if kind == "smtp" or settings.email_provider == "smtp" else None,
        "resend_api_key_set": bool(settings.email_api_key),
        "sends": sends,
        "last_send": last_send,
        "guidance": _guidance(settings, provider),
    }
    return status


class TestEmailRequest(BaseModel):
    to: EmailStr
    subject: str = Field(default="OpsMesh test email", max_length=200)
    body: str = Field(
        default=(
            "This is a real test email sent from your OpsMesh deployment.\n\n"
            "If you are reading this in your inbox, the email pipeline is fully "
            "operational: provider credentials, sender identity, and delivery are "
            "all working end to end."
        ),
        max_length=2000,
    )


@router.post("/test")
@limiter.limit(EMAIL_TEST_LIMIT)
async def send_test_email(req: TestEmailRequest, request: Request):
    """Send a REAL test email through the configured provider.

    Returns the exact provider response, or the exact provider error with
    actionable guidance. Never raises — errors are reported in-band.
    """
    settings = get_settings()
    provider = _email_provider
    kind = _provider_kind(provider)

    # 1. Kill switch — hard stop with guidance.
    if settings.email_kill_switch:
        return JSONResponse(
            status_code=409,
            content={
                "status": "blocked",
                "reason": "OPSMESH_EMAIL_KILL_SWITCH is ON — real sends are globally disabled.",
                "guidance": _guidance(settings, provider),
            },
        )

    # 2. Simulated provider — honest report, no network send.
    if not _real_delivery(provider):
        return {
            "status": "simulated",
            "provider": kind,
            "reason": (
                "The email provider is a mock — no real email can be sent in this "
                "state."
            ),
            "guidance": _guidance(settings, provider),
        }

    # 3. Demo-mode relay guard: unauthenticated demos may only send to the
    #    configured test recipient (prevents the public demo being used as
    #    an open relay through this endpoint).
    if is_demo_mode(settings):
        test_recipient = settings.email_test_recipient or ""
        bare_to = req.to.strip().lower()
        bare_tr = test_recipient.strip().lower()
        if not bare_tr:
            return JSONResponse(
                status_code=403,
                content={
                    "status": "blocked",
                    "reason": (
                        "Demo mode restricts real sends to OPSMESH_EMAIL_TEST_RECIPIENT, "
                        "which is not set. No email was sent."
                    ),
                    "guidance": _guidance(settings, provider),
                },
            )
        if bare_to != bare_tr:
            return JSONResponse(
                status_code=403,
                content={
                    "status": "blocked",
                    "reason": (
                        f"Demo mode only allows test sends to {test_recipient} "
                        f"(OPSMESH_EMAIL_TEST_RECIPIENT). Ask for {req.to} was refused."
                    ),
                    "guidance": _guidance(settings, provider),
                },
            )

    # 4. Real send through the actual provider (the SMTP or Resend code path).
    from opsmesh.adapters.email.base import EmailMessage

    approval_id = "ap_" + _secrets.token_hex(6)  # matches the audit pattern
    msg = EmailMessage(
        to=req.to,
        from_=settings.workspace_sender_identity,
        subject=req.subject,
        body=req.body,
        approval_id=approval_id,
        idempotency_key=f"idem_test_{_secrets.token_hex(8)}",
    )
    try:
        result = await provider.send(msg)
    except Exception as e:
        message = f"{type(e).__name__}: {e}"
        return JSONResponse(
            status_code=502,
            content={
                "status": "failed",
                "provider": kind,
                "error": message[:500],
                "to": req.to,
                "guidance": _guidance(settings, provider),
            },
        )

    # Log the successful test to the durable sent-email store (Activity tab).
    if _sent_email_store is not None:
        try:
            from opsmesh.models import SentEmail

            await _sent_email_store.save(SentEmail(
                workspace_id=_bound_workspace_or_default(settings),
                lead_id="",
                run_id="",
                recipient=req.to,
                from_address=settings.workspace_sender_identity,
                subject=req.subject,
                body=req.body[:2000],
                status="sent",
                provider_message_id=result.message_id,
                lead_type="company",
            ))
        except Exception:
            pass  # logging is best-effort

    return {
        "status": "sent",
        "provider": kind,
        "message_id": result.message_id,
        "to": req.to,
        "sent_at": result.sent_at.isoformat(),
    }


def _bound_workspace_or_default(settings) -> str:
    try:
        from opsmesh.config import resolve_bound_workspace

        return resolve_bound_workspace(settings)
    except RuntimeError:
        return "default"


__all__ = ["router", "configure_email_admin_routes"]
