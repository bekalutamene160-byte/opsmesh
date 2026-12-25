"""
OpsMesh 2.3 — Resend delivery-event webhook route.

POST /api/v1/webhooks/resend

Resend (via Svix) POSTs signed JSON events here as emails progress through
their lifecycle: accepted → delivered → opened/clicked, or bounced/complained.
The handler:

  1. Reads the RAW body (the signature is over the exact bytes — never
     re-serialized JSON; same contract as the lead webhook, Correction 14).
  2. Verifies the Svix signature (svix-id / svix-timestamp / svix-signature)
     with OPSMESH_RESEND_WEBHOOK_SECRET. Fail closed: an unverified event is
     a 401, and when the secret is not configured the endpoint is disabled.
  3. Deduplicates by svix-id (Resend retries keep the same id) with a
     bounded in-memory cache.
  4. Hands the verified event to ResendWebhookProcessor, which advances the
     sent-email status, writes the Activity timeline + relationship memory,
     and conclusively resolves SEND_UNKNOWN runs.
  5. Always answers 2xx quickly for verified deliveries (Resend retries
     non-2xx with backoff — we never want it to stop retrying on a store
     hiccup, so processing errors are reported in-band, not via 5xx).

SETUP (Resend dashboard → Webhooks):
  Endpoint URL:  https://<your-host>/api/v1/webhooks/resend
  Events:        email.sent, email.delivered, email.delivery_delayed,
                 email.opened, email.clicked, email.bounced,
                 email.complained, email.failed, email.suppressed
  Signing secret → OPSMESH_RESEND_WEBHOOK_SECRET (whsec_...)
"""

from __future__ import annotations

import json
from collections import OrderedDict
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from opsmesh.config import get_settings
from opsmesh.resend_webhooks import (
    ResendWebhookProcessor,
    extract_event,
    verify_svix_signature,
)

router = APIRouter(prefix="/api/v1/webhooks", tags=["webhooks"])

# Module-level references — set by configure_resend_webhook_route()
_processor: ResendWebhookProcessor | None = None

# Bounded seen-id cache (Resend at-least-once delivery → dedupe on svix-id).
# OrderedDict gives O(1) FIFO eviction; 10_000 entries is ample for a
# single-process deployment and caps memory even under event storms.
_MAX_SEEN = 10_000
_seen_ids: OrderedDict[str, None] = OrderedDict()


def configure_resend_webhook_route(
    sent_email_store: Any = None,
    history_store: Any = None,
    state_store: Any = None,
    memory_service: Any = None,
    default_workspace_id: str = "default",
) -> None:
    """Wire the shared stores into the processor (called by app.py)."""
    global _processor
    _processor = ResendWebhookProcessor(
        sent_email_store=sent_email_store,
        history_store=history_store,
        state_store=state_store,
        memory_service=memory_service,
        default_workspace_id=default_workspace_id,
    )


def _seen(svix_id: str) -> bool:
    """True if this svix-id was already processed; records it otherwise."""
    if svix_id in _seen_ids:
        return True
    _seen_ids[svix_id] = None
    while len(_seen_ids) > _MAX_SEEN:
        _seen_ids.popitem(last=False)
    return False


@router.post("/resend")
async def resend_webhook(request: Request):
    """Ingest + verify + apply ONE Resend delivery event."""
    settings = get_settings()
    secret = settings.resend_webhook_secret

    # Fail closed when the feature is not configured.
    if not secret:
        return JSONResponse(
            status_code=503,
            content={
                "status": "disabled",
                "reason": (
                    "OPSMESH_RESEND_WEBHOOK_SECRET is not configured. "
                    "Create a webhook in the Resend dashboard (Webhooks → "
                    "https://<your-host>/api/v1/webhooks/resend) and set the "
                    "signing secret to enable delivery events."
                ),
            },
        )

    raw = await request.body()

    ok, reason = verify_svix_signature(
        secret,
        request.headers.get("svix-id", ""),
        request.headers.get("svix-timestamp", ""),
        raw,
        request.headers.get("svix-signature", ""),
    )
    if not ok:
        return JSONResponse(
            status_code=401,
            content={"status": "rejected", "reason": f"invalid signature: {reason}"},
        )

    svix_id = request.headers.get("svix-id", "")
    if svix_id and _seen(svix_id):
        # At-least-once delivery: same event retried — already applied.
        return {"status": "duplicate", "svix_id": svix_id}

    try:
        payload = json.loads(raw)
    except Exception:
        return JSONResponse(
            status_code=400,
            content={"status": "ignored", "reason": "body is not valid JSON"},
        )

    if _processor is None:
        return JSONResponse(
            status_code=503,
            content={"status": "disabled", "reason": "stores not configured"},
        )

    # Never 5xx on processing errors: report in-band so Resend does not
    # retry forever on a permanent application-level issue.
    try:
        result = await _processor.process_event(payload)
    except Exception as e:
        return {
            "status": "error",
            "error": f"{type(e).__name__}: {e}",
        }

    event = extract_event(payload)
    return {
        "status": result.get("status", "ignored"),
        "event": event["type"] if event else None,
        **{k: v for k, v in result.items() if k != "status"},
    }


__all__ = ["router", "configure_resend_webhook_route"]
