"""
OPSMESH Resend Email Provider — real email sending + status retrieval.

Architecture:
  Implements the EmailProvider Protocol using httpx.
  Resend's API:
    POST /emails — send email, returns { id, ... }
    GET  /emails/{id} — retrieve email status

  MockEmailProvider remains the default for CI. This adapter is used when
  OPSMESH_EMAIL_PROVIDER=resend + OPSMESH_EMAIL_API_KEY is set.

Reconciliation:
  Resend supports GET /emails/{id} which returns the email's current status.
  This enables the EmailSendReconciler to resolve SEND_UNKNOWN runs:
    - delivered/sent → confirmed_sent → SENT
    - bounced/failed → confirmed_failed → FAILED
    - queued/pending → unknown → retry (max 5)

  Verified: Resend API returns one of: queued, sent, delivered, bounced,
  failed. We map these to our EmailStatus enum.
"""

from __future__ import annotations

import asyncio
from typing import Optional

import httpx

from opsmesh.adapters.email.base import (
    EmailMessage,
    EmailProvider,
    EmailSendResult,
    EmailStatus,
)
from opsmesh.models import utcnow


RESEND_BASE_URL = "https://api.resend.com"

# Map Resend status to our EmailStatus
STATUS_MAP = {
    "queued": "unknown",       # still processing → unknown (retry)
    "sent": "confirmed_sent",  # provider confirmed acceptance
    "delivered": "confirmed_sent",  # confirmed delivered
    "bounced": "confirmed_failed",  # delivery failed
    "failed": "confirmed_failed",   # send failed
    "cancelled": "confirmed_failed",
}


class ResendEmailProvider:
    """
    Resend email provider. Implements EmailProvider Protocol.

    Uses httpx to call Resend's API.
    """

    # OpsMesh 2.2: SendingSpecialist + the demo-mode guard check this flag to
    # tell real-delivery providers apart from simulations (mock has no flag).
    REAL_DELIVERY = True

    def __init__(self, api_key: str, base_url: str = ""):
        self.api_key = api_key
        # OpsMesh 2.3: base_url override (tests/proxies). Empty → the real API.
        self.base_url = base_url or RESEND_BASE_URL
        self._client: Optional[httpx.AsyncClient] = None

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                base_url=self.base_url,
                headers={
                    "Authorization": f"Bearer {self.api_key}",
                    "Content-Type": "application/json",
                },
                timeout=httpx.Timeout(10.0, connect=10.0),
            )
        return self._client

    async def send(self, msg: EmailMessage) -> EmailSendResult:
        """Send an email via Resend. Returns the provider's message_id."""
        client = await self._get_client()

        payload = {
            "from": msg.from_,
            "to": msg.to,
            "subject": msg.subject,
            "text": msg.body,
        }

        # Add idempotency header if provided
        headers = {}
        if msg.idempotency_key:
            headers["Idempotency-Key"] = msg.idempotency_key

        try:
            response = await client.post("/emails", json=payload, headers=headers)
        except httpx.TimeoutException as e:
            # Ambiguous timeout — the request MAY have gone through. The
            # supervisor transitions the run to SEND_UNKNOWN (not FAILED) and
            # the reconciler resolves it via get_status().
            raise asyncio.TimeoutError(f"Resend request timed out: {e}") from e
        except httpx.HTTPError as e:
            # Connection-level failure — definitively NOT sent (the request
            # never reached Resend). TransientError lets the retry layer
            # re-send safely.
            from opsmesh.retry import TransientError
            raise TransientError(f"Resend connection error: {e}") from e

        if response.status_code == 429:
            from opsmesh.retry import RateLimitError
            retry_after = response.headers.get("retry-after")
            raise RateLimitError(
                "Resend rate limit exceeded",
                retry_after=float(retry_after) if retry_after else None,
            )

        if response.status_code >= 500:
            from opsmesh.retry import TransientError
            raise TransientError(
                f"Resend server error: {response.status_code}"
            )

        if response.status_code >= 400:
            raise ValueError(self._explain_send_error(response))

        data = response.json()
        message_id = data.get("id", "")

        if not message_id:
            raise ValueError("Resend returned no message_id")

        # Resend returns 200 with the message_id — the email is accepted
        # but may not be delivered yet (status='queued' or 'sent')
        return EmailSendResult(
            message_id=message_id,
            sent_at=utcnow(),
            status="sent",  # accepted by provider
        )

    @staticmethod
    def _explain_send_error(response: "httpx.Response") -> str:
        """Turn a Resend 4xx into an actionable, human-readable error.

        OpsMesh 2.3: Resend rejects requests with a JSON body shaped like
        {"name": "...", "message": "..."} — but the previous code surfaced
        only the raw HTTP status + truncated text, so operators saw
        'Resend API error: 403' with no clue that their sender identity
        was the problem. This helper extracts Resend's own message and
        appends the exact OpsMesh-side fix for the two most common cases:
          - 403 'You can only send testing emails to your own email address'
            (the resend.dev test sender can ONLY deliver to the account
            owner's address)
          - 403/422 unverified sender domain (the `from` address must be on
            a domain verified in the Resend dashboard)
        """
        name = ""
        message = ""
        try:
            body = response.json()
            name = str(body.get("name", "") or "")
            message = str(body.get("message", "") or "")
        except Exception:
            message = (response.text or "")[:200]

        low = message.lower()
        if "testing emails to your own email address" in low or (
            "own email address" in low
        ):
            return (
                f"Resend rejected the send ({response.status_code}): {message}. "
                "CAUSE: the sender identity is Resend's shared test sender "
                "(onboarding@resend.dev), which can ONLY deliver to the email "
                "address you signed up to Resend with — no other recipient. "
                "FIX: (a) for a local test, send to your own Resend account "
                "address and set OPSMESH_EMAIL_TEST_RECIPIENT to it, or "
                "(b) verify your own domain at https://resend.com/domains, "
                "then set OPSMESH_WORKSPACE_SENDER_IDENTITY="
                "'Your Name <you@yourdomain.com>' to send to anyone."
            )
        if ("verify" in low and "domain" in low) or "not verified" in low or (
            name == "verification_error"
        ):
            return (
                f"Resend rejected the send ({response.status_code}): {message}. "
                "CAUSE: the `from` address is not on a domain verified in your "
                "Resend account. FIX: add + verify the domain at "
                "https://resend.com/domains (DKIM/SPF records), then set "
                "OPSMESH_WORKSPACE_SENDER_IDENTITY to an address on that domain."
            )
        if "invalid" in low and ("api key" in low or "authorization" in low or name == "unauthorized"):
            return (
                f"Resend rejected the send ({response.status_code}): {message}. "
                "CAUSE: OPSMESH_EMAIL_API_KEY is wrong, expired, or missing the "
                "'re_' prefix. FIX: create a fresh key at "
                "https://resend.com/api-keys and update your .env, then restart."
            )
        detail = f"{name}: {message}" if name else message
        if not detail:
            detail = f"HTTP {response.status_code}"
        return f"Resend API error ({response.status_code}): {detail}"

    async def get_status(self, message_id: str) -> EmailStatus:
        """Query Resend for the status of a previously-sent email.

        Used by the EmailSendReconciler to resolve SEND_UNKNOWN runs.
        """
        client = await self._get_client()

        try:
            response = await client.get(f"/emails/{message_id}")
        except Exception:
            # Network error → unknown (don't fail)
            return EmailStatus(
                message_id=message_id,
                status="unknown",
                detail="Network error querying Resend",
            )

        if response.status_code == 404:
            return EmailStatus(
                message_id=message_id,
                status="unknown",
                detail="Email not found in Resend",
            )

        if response.status_code >= 500:
            return EmailStatus(
                message_id=message_id,
                status="unknown",
                detail=f"Resend server error: {response.status_code}",
            )

        if response.status_code >= 400:
            return EmailStatus(
                message_id=message_id,
                status="unknown",
                detail=f"Resend API error: {response.status_code}",
            )

        data = response.json()
        resend_status = data.get("status", "unknown")

        mapped = STATUS_MAP.get(resend_status, "unknown")

        return EmailStatus(
            message_id=message_id,
            status=mapped,
            detail=f"Resend status: {resend_status}",
        )

    async def close(self) -> None:
        if self._client is not None and not self._client.is_closed:
            await self._client.aclose()


__all__ = ["ResendEmailProvider"]
