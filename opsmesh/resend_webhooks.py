"""
OpsMesh 2.3 — Resend delivery webhooks: closing the feedback loop.

WHY THIS EXISTS
  Before 2.3, OpsMesh's knowledge of an email ended at "Resend accepted the
  request" (POST /emails → 200). Whether the email actually LANDED, was
  opened, or BOUNCED was invisible unless a run timed out into SEND_UNKNOWN
  and the reconciler polled GET /emails/{id}. That is a polling-shaped hole
  in an event-driven system.

  Resend emits signed webhooks (delivered via Svix) for every stage of an
  email's life: accepted, delivered, opened, clicked, bounced, complained,
  suppressed. OpsMesh 2.3 ingests them, turning the Activity tab into a
  live delivery feed and giving the agent ENGAGEMENT signals it can act on
  (a lead who opened the outreach email 3 times is a different lead than
  one whose address bounced).

ARCHITECTURE
  1. VERIFICATION (this module, verify_svix_signature)
     Resend signs every delivery with the Svix scheme:
       - headers: svix-id, svix-timestamp, svix-signature
       - signed content: "{svix-id}.{svix-timestamp}.{raw body}"
       - key: the whsec_... signing secret (base64-decoded after the prefix)
       - signature: base64 HMAC-SHA256, prefixed "v1,"; multiple
         space-separated signatures may be present (key rotation) — any
         match is valid
       - replay window: reject deliveries older than 5 minutes
     Verification is on the RAW bytes (never re-serialized JSON) with a
     constant-time comparison, mirroring the existing webhook contract
     (Correction 14).

  2. PROCESSING (ResendWebhookProcessor)
     Events are mapped to SentEmail status transitions with a precedence
     ladder (a "delivered" event arriving AFTER "opened" must not downgrade
     the status). Engagement events (opened/clicked) and failure events
     (bounced/complained) also write relationship memory, so the agent
     remembers how the lead responded.

  3. CONCLUSIVE SEND_UNKNOWN RESOLUTION
     A run sitting in SEND_UNKNOWN (ambiguous send timeout) is resolved the
     moment the provider's OWN event stream proves the outcome:
       email.sent / email.delivered            → run transitions to SENT
       email.bounced / email.failed /
       email.suppressed                        → run transitions to FAILED
     This is exactly the reconciler's evidence standard (Correction 3:
     only CONCLUSIVE provider evidence resolves ambiguity) — the webhook
     simply delivers the evidence faster than a 60s poll.

  4. IDEMPOTENCY
     Resend delivers at-least-once (retries keep the SAME svix-id). The
     route keeps a bounded seen-id cache, and every downstream effect is
     idempotent on its own (status ladder never downgrades, memory saves
     dedupe by content hash, history events are keyed to status changes).

USAGE
    from opsmesh.resend_webhooks import verify_svix_signature, ResendWebhookProcessor

    ok, reason = verify_svix_signature(secret, svix_id, svix_timestamp,
                                       raw_body, svix_signature)
    processor = ResendWebhookProcessor(
        sent_email_store=..., history_store=..., state_store=...,
        memory_service=...,
    )
    result = await processor.process_event(payload_dict)
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import time
from dataclasses import dataclass
from typing import Any

from opsmesh.models import SentEmail, utcnow

# ---------------------------------------------------------------------------
# Svix signature verification (Resend's webhook signing scheme)
# ---------------------------------------------------------------------------

# Reject deliveries older than this (Svix's own tolerance) to block replays.
SVIX_TOLERANCE_SECONDS = 300


def verify_svix_signature(
    secret: str,
    svix_id: str,
    svix_timestamp: str,
    body: bytes,
    svix_signature: str,
    *,
    tolerance_seconds: int = SVIX_TOLERANCE_SECONDS,
    now: float | None = None,
) -> tuple[bool, str]:
    """Verify a Resend/Svix webhook signature over the RAW body bytes.

    Returns (ok, reason). Never raises — a malformed anything is a failed
    verification (fail closed).

    The signing secret from the Resend dashboard starts with "whsec_"; the
    bytes after the prefix are base64. Some operators paste the secret
    without the prefix or with a custom plain string — we fall back to
    using the raw secret bytes as the HMAC key in that case.
    """
    if not secret:
        return False, "webhook secret is not configured"
    if not svix_id or not svix_timestamp or not svix_signature:
        return False, "missing svix headers (svix-id, svix-timestamp, svix-signature)"
    if not isinstance(body, bytes | bytearray):  # noqa: UP038 — clearer than X|Y here
        return False, "body must be raw bytes"

    # Replay window: reject stale or far-future timestamps.
    try:
        ts = int(svix_timestamp)
    except (TypeError, ValueError):
        return False, "svix-timestamp is not an integer"
    now = time.time() if now is None else now
    if abs(now - ts) > tolerance_seconds:
        return False, (
            f"svix-timestamp outside the {tolerance_seconds}s tolerance window"
        )

    # Derive the HMAC key: whsec_<base64> → decoded bytes; plain string → raw.
    key_part = secret.split("whsec_", 1)[-1] if secret.startswith("whsec_") else secret
    try:
        key = base64.b64decode(key_part, validate=True)
        if not key:
            raise ValueError("empty key")
    except Exception:
        key = secret.encode("utf-8")

    signed_content = (
        f"{svix_id}.{svix_timestamp}.".encode() + bytes(body)
    )
    expected = base64.b64encode(
        hmac.new(key, signed_content, hashlib.sha256).digest()
    ).decode("ascii")

    # svix-signature may carry multiple space-separated "v1,<sig>" values
    # (key rotation); any single match is valid.
    for candidate in (svix_signature or "").split():
        if candidate.startswith("v1,"):
            if hmac.compare_digest(candidate[len("v1,"):], expected):
                return True, "ok"
    return False, "signature mismatch"


# ---------------------------------------------------------------------------
# Event model: what each Resend event MEANS to OpsMesh
# ---------------------------------------------------------------------------

# Monotonic status ladder for the SentEmail record. An event may only
# ADVANCE the status (out-of-order deliveries must not downgrade: "opened"
# already recorded, then "delivered" arrives late).
STATUS_PRECEDENCE: dict[str, int] = {
    "sent": 1,
    "delivery_delayed": 2,
    "delivered": 3,
    "clicked": 4,
    "opened": 4,       # click implies open; either is the engagement tier
    "suppressed": 5,
    "bounced": 6,
    "complained": 7,   # spam complaint — the most serious terminal signal
}


@dataclass(frozen=True)
class EventSpec:
    """How one Resend event maps onto OpsMesh state."""

    sent_email_status: str | None      # None = do not touch the record
    # Conclusive evidence for a run stuck in SEND_UNKNOWN:
    #   "sent_confirmation" → transition to SENT
    #   "failure"           → transition to FAILED
    #   None                → no resolution (not conclusive either way)
    send_unknown_resolution: str | None = None
    # Relationship-memory content for engagement signals (None = no memory).
    memory_content: str | None = None
    # Human summary for the lead's Activity timeline.
    history_summary: str = ""


EVENT_SPECS: dict[str, EventSpec] = {
    "email.sent": EventSpec(
        sent_email_status="sent",
        send_unknown_resolution="sent_confirmation",
        history_summary="Email accepted by Resend for delivery",
    ),
    "email.delivered": EventSpec(
        sent_email_status="delivered",
        send_unknown_resolution="sent_confirmation",
        history_summary="Email DELIVERED to the recipient's inbox (webhook)",
    ),
    "email.delivery_delayed": EventSpec(
        sent_email_status="delivery_delayed",
        history_summary="Delivery temporarily delayed (soft bounce) — Resend retries",
    ),
    "email.opened": EventSpec(
        sent_email_status="opened",
        memory_content="Engagement: opened our outreach email",
        history_summary="Recipient OPENED the email (webhook)",
    ),
    "email.clicked": EventSpec(
        sent_email_status="clicked",
        memory_content="Engagement: clicked a link in our outreach email",
        history_summary="Recipient CLICKED a link in the email (webhook)",
    ),
    "email.bounced": EventSpec(
        sent_email_status="bounced",
        send_unknown_resolution="failure",
        memory_content="Deliverability: last outreach email bounced",
        history_summary="Email BOUNCED — the address may be invalid (webhook)",
    ),
    "email.complained": EventSpec(
        sent_email_status="complained",
        memory_content="Deliverability: recipient marked our email as spam",
        history_summary="Recipient marked the email as SPAM (webhook)",
    ),
    "email.failed": EventSpec(
        sent_email_status="failed",
        send_unknown_resolution="failure",
        history_summary="Email FAILED to send — provider error (webhook)",
    ),
    "email.suppressed": EventSpec(
        sent_email_status="suppressed",
        send_unknown_resolution="failure",
        history_summary="Recipient is on Resend's suppression list (webhook)",
    ),
}


def extract_event(payload: dict) -> dict | None:
    """Return the event's {type, data} or None if the payload is malformed."""
    if not isinstance(payload, dict):
        return None
    etype = payload.get("type")
    data = payload.get("data")
    if not isinstance(etype, str) or not isinstance(data, dict):
        return None
    return {"type": etype, "data": data}


# ---------------------------------------------------------------------------
# Event processor
# ---------------------------------------------------------------------------


class ResendWebhookProcessor:
    """Applies verified Resend events to OpsMesh state.

    Dependencies are the SAME shared stores the API and in-process worker
    use (wired in app.py), so effects are immediately visible in the
    Activity tab, lead detail, and memory.
    """

    def __init__(
        self,
        sent_email_store: Any = None,
        history_store: Any = None,
        state_store: Any = None,
        memory_service: Any = None,
        default_workspace_id: str = "default",
    ) -> None:
        self.sent_email_store = sent_email_store
        self.history_store = history_store
        self.state_store = state_store
        self.memory_service = memory_service
        self.default_workspace_id = default_workspace_id

    async def process_event(self, payload: dict) -> dict:
        """Process ONE verified event. Never raises; returns a report dict.

        Return shapes:
          {"status": "ignored",        "reason": "unknown event type"}
          {"status": "unknown_email",  "reason": "no sent-email matches <id>"}
          {"status": "processed",      "email_status": ..., "resolved_run": bool, ...}
        """
        event = extract_event(payload)
        if event is None:
            return {"status": "ignored", "reason": "malformed payload"}

        etype = event["type"]
        data = event["data"]
        spec = EVENT_SPECS.get(etype)
        if spec is None:
            # Events we deliberately do not act on (inbound email, domain
            # lifecycle, contacts, topics...). Acknowledge so Resend stops
            # retrying, but change nothing.
            return {"status": "ignored", "reason": f"unhandled event type {etype!r}"}

        email_id = str(data.get("email_id") or "")
        if not email_id:
            return {"status": "ignored", "reason": "event has no email_id"}

        record = await self._find_sent_email(email_id)
        if record is None:
            # Not an error: events for emails sent outside OpsMesh (or sent
            # by an older deployment before the send log existed).
            return {
                "status": "unknown_email",
                "reason": f"no sent-email record matches email_id {email_id!r}",
            }

        report: dict[str, Any] = {
            "status": "processed",
            "event": etype,
            "lead_id": record.lead_id,
            "run_id": record.run_id,
        }

        # 1. Advance the SentEmail status up the precedence ladder.
        status_changed = False
        if spec.sent_email_status is not None:
            current_prec = STATUS_PRECEDENCE.get(record.status, 0)
            new_prec = STATUS_PRECEDENCE.get(spec.sent_email_status, 0)
            if new_prec > current_prec:
                await self._update_sent_email_status(
                    record, spec.sent_email_status
                )
                status_changed = True
        report["email_status"] = spec.sent_email_status or record.status
        report["status_changed"] = status_changed

        # 2. Activity timeline entry — only when the status actually moved
        #    (duplicate deliveries must not spam the timeline).
        if status_changed and self.history_store is not None:
            await self._write_history(record, spec, data)

        # 3. Relationship memory for engagement/deliverability signals.
        if spec.memory_content and self.memory_service is not None:
            await self._write_memory(record, spec.memory_content)

        # 4. Conclusive SEND_UNKNOWN resolution (Correction 3 standard).
        resolved_run = False
        if spec.send_unknown_resolution is not None:
            resolved_run = await self._resolve_send_unknown(
                record, email_id, spec
            )
        report["resolved_run"] = resolved_run

        return report

    # ------------------------------------------------------------------
    # Store helpers
    # ------------------------------------------------------------------

    async def _find_sent_email(self, email_id: str) -> SentEmail | None:
        if self.sent_email_store is None:
            return None
        getter = getattr(self.sent_email_store, "get_by_message_id", None)
        if callable(getter):
            return await getter(email_id)
        # Back-compat: stores without get_by_message_id scan recent records.
        lister = getattr(self.sent_email_store, "list_recent", None)
        if not callable(lister):
            return None
        for workspace in (self.default_workspace_id,):
            try:
                emails, _total = await lister(workspace, limit=500)
            except Exception:
                continue
            for e in emails:
                if e.provider_message_id == email_id:
                    return e
        return None

    async def _update_sent_email_status(
        self, record: SentEmail, new_status: str
    ) -> None:
        if self.sent_email_store is None:
            return
        updater = getattr(
            self.sent_email_store, "update_delivery_status", None
        )
        if callable(updater):
            await updater(record.id, new_status, last_event_at=utcnow())
            return
        # Fallback: mutate + save (works for every store implementing save).
        record.status = new_status
        record.last_event_at = utcnow()
        await self.sent_email_store.save(record)

    async def _write_history(
        self, record: SentEmail, spec: EventSpec, data: dict
    ) -> None:
        from opsmesh.models import LeadHistoryEvent

        try:
            await self.history_store.save(LeadHistoryEvent(
                workspace_id=record.workspace_id,
                lead_id=record.lead_id,
                run_id=record.run_id,
                event_type="email_event",
                summary=spec.history_summary or "Email delivery event",
                detail=(
                    f"resend event: {spec.history_summary}; "
                    f"email_id={data.get('email_id', '')}; "
                    f"to={(data.get('to') or [''])[0]}"
                )[:500],
            ))
        except Exception:
            pass  # the timeline is best-effort; delivery state already saved

    async def _write_memory(self, record: SentEmail, content: str) -> None:
        from opsmesh.memory import MemoryKind, MemoryRecord
        from opsmesh.models import utcnow as _utcnow  # noqa: F401  (clarity)

        try:
            store = getattr(self.memory_service, "store", None)
            if store is None:
                return
            await store.save(MemoryRecord(
                workspace_id=record.workspace_id,
                lead_id=record.lead_id,
                run_id=record.run_id,
                kind=MemoryKind.OBSERVATION,
                source="resend_webhook",
                content=content[:500],
            ))
        except Exception:
            pass  # memory is best-effort

    async def _resolve_send_unknown(
        self, record: SentEmail, email_id: str, spec: EventSpec
    ) -> bool:
        """Resolve a SEND_UNKNOWN run whose send produced this email_id.

        Mirrors the EmailSendReconciler's evidence standard exactly:
        CONCLUSIVE provider evidence (the event arrived) is the only thing
        that resolves the ambiguity. delivered/sent → SENT;
        bounced/failed/suppressed → FAILED.
        """
        if self.state_store is None:
            return False
        from opsmesh.state_machine import State, transition

        try:
            runs = await self.state_store.list_in_state(
                record.workspace_id, State.SEND_UNKNOWN.value, limit=100
            )
        except Exception:
            return False

        for run in runs:
            if run.email_message_id != email_id:
                continue
            try:
                if spec.send_unknown_resolution == "sent_confirmation":
                    run.state = transition(run.state, State.SENT)
                else:  # "failure"
                    run.state = transition(run.state, State.FAILED)
                    run.last_error = (
                        f"Email send confirmed failed via Resend webhook: "
                        f"{spec.history_summary}"
                    )
                run.email_delivery = (
                    "real_sent"
                    if spec.send_unknown_resolution == "sent_confirmation"
                    else "failed"
                )
                run.email_delivery_detail = (
                    f"Resolved by Resend webhook event: {spec.history_summary}"
                )
                await self.state_store.save_checkpoint(run)
                return True
            except Exception:
                # Illegal transition (already resolved by the reconciler?)
                # — a duplicate resolution attempt is a no-op.
                continue
        return False


__all__ = [
    "verify_svix_signature",
    "SVIX_TOLERANCE_SECONDS",
    "ResendWebhookProcessor",
    "EVENT_SPECS",
    "STATUS_PRECEDENCE",
    "extract_event",
]
