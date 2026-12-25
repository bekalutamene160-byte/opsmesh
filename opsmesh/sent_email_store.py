"""
OPSMESH Sent Email Store — durable log of every email the agent sent.

This is the source of truth for the Activity / Outbox tab. The SendingSpecialist
logs every send attempt here (sent, skipped, failed, unknown) so the operator
can see exactly what was sent, to whom, and when -- without parsing run payloads.

Architecture:
  - SentEmailStoreProtocol: the interface (save, list, get_by_lead, get_by_run)
  - InMemorySentEmailStore: for dev/test (single-process, shared via app.state)
  - The DB-backed version will be added to adapters/db/ when Postgres is configured

This store is SHARED between the API and the in-process worker (passed into
both via app.state), so sends logged by the worker are immediately visible
to the API's /api/v1/activity endpoint.
"""

from __future__ import annotations

from typing import Optional, Protocol

from opsmesh.models import SentEmail


class SentEmailStoreProtocol(Protocol):
    """The interface every sent-email store must implement."""

    async def save(self, email: SentEmail) -> None:
        """Persist a sent-email record."""
        ...

    async def list_recent(
        self, workspace_id: str, limit: int = 50, offset: int = 0
    ) -> tuple[list[SentEmail], int]:
        """List recent sent emails, newest first. Returns (emails, total)."""
        ...

    async def get_by_lead(
        self, workspace_id: str, lead_id: str
    ) -> list[SentEmail]:
        """Get all sent emails for a specific lead."""
        ...

    async def get_by_run(
        self, workspace_id: str, run_id: str
    ) -> list[SentEmail]:
        """Get all sent emails for a specific run."""
        ...

    async def get_by_message_id(self, provider_message_id: str) -> Optional[SentEmail]:
        """Find the sent-email record for a provider message id.

        OpsMesh 2.3: used by the Resend delivery webhook to map an inbound
        event (data.email_id) onto the email OpsMesh sent. Returns None when
        no record matches (e.g. the email was sent outside OpsMesh).
        """
        ...

    async def update_delivery_status(
        self,
        record_id: str,
        status: str,
        last_event_at: Optional["object"] = None,
    ) -> bool:
        """Advance a record's delivery status (OpsMesh 2.3 webhooks).

        Returns True when the record was found and updated. The caller
        (ResendWebhookProcessor) is responsible for precedence — this is a
        blind write of the caller's decision.
        """
        ...


class InMemorySentEmailStore:
    """In-memory sent-email store (dev/test/single-process deployments).

    Thread-safe for asyncio (single-threaded event loop). Stores emails
    in a list, sorted newest-first on read.
    """

    def __init__(self) -> None:
        self._emails: list[SentEmail] = []

    async def save(self, email: SentEmail) -> None:
        self._emails.append(email)

    async def list_recent(
        self, workspace_id: str, limit: int = 50, offset: int = 0
    ) -> tuple[list[SentEmail], int]:
        ws_emails = [e for e in self._emails if e.workspace_id == workspace_id]
        ws_emails.sort(key=lambda e: e.sent_at, reverse=True)
        total = len(ws_emails)
        page = ws_emails[offset : offset + limit]
        return page, total

    async def get_by_lead(
        self, workspace_id: str, lead_id: str
    ) -> list[SentEmail]:
        result = [
            e
            for e in self._emails
            if e.workspace_id == workspace_id and e.lead_id == lead_id
        ]
        result.sort(key=lambda e: e.sent_at, reverse=True)
        return result

    async def get_by_run(
        self, workspace_id: str, run_id: str
    ) -> list[SentEmail]:
        result = [
            e
            for e in self._emails
            if e.workspace_id == workspace_id and e.run_id == run_id
        ]
        result.sort(key=lambda e: e.sent_at, reverse=True)
        return result

    async def get_by_message_id(self, provider_message_id: str) -> Optional[SentEmail]:
        # Message ids are globally unique at the provider — scan every
        # workspace (an event does not carry our workspace concept).
        for e in reversed(self._emails):
            if e.provider_message_id == provider_message_id:
                return e
        return None

    async def update_delivery_status(
        self,
        record_id: str,
        status: str,
        last_event_at: Optional[object] = None,
    ) -> bool:
        for e in self._emails:
            if e.id == record_id:
                e.status = status
                if last_event_at is not None:
                    e.last_event_at = last_event_at
                return True
        return False


__all__ = ["SentEmailStoreProtocol", "InMemorySentEmailStore"]
